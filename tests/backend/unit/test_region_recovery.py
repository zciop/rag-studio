"""P3-04: 영역 감지, 로컬 우선 복구, 고른 영역만 읽기, 원본 대조, 승인 경로, 실행 모드 경계."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rag_studio.adapters import nemotron_vl, page_regions
from rag_studio.adapters.region_readers import FixtureReader, RegionImage, ollama_messages
from rag_studio.app import create_app
from rag_studio.application import budget, jobs, region_recovery
from rag_studio.domain import run_mode
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV, Provider, nebius_preset
from rag_studio.errors import DomainError
from rag_studio.runtime import recovered_text
from rag_studio.runtime.cell_evidence import sanitize_text
from rag_studio.settings import Settings

from .test_cell_review import SPEC
from .test_nemotron_vl_adapter import PRICE, TEST_KEY, Recorder, enabled_provider

_spec = importlib.util.spec_from_file_location(
    "studio_recovery_docs", Path(__file__).parents[3] / "scripts" / "studio_recovery_docs.py"
)
assert _spec and _spec.loader
docs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = docs
_spec.loader.exec_module(docs)


def regions(data: bytes) -> list[dict[str, Any]]:
    return [r for p in page_regions.analyze(data)["pages"] for r in p["regions"]]


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("text", []),
        ("ruled", [("table", "layout")]),
        ("borderless", [("table", "layout")]),
        ("continued", [("table", "layout"), ("table", "layout")]),
        ("columns", [("columns", "layout")]),
        ("scan", [("scan", "image")]),
        ("chart", [("chart", "image")]),
        ("formula", [("formula", "image")]),
        ("image", [("image", "image")]),
    ],
)
def test_each_loss_is_found_with_place_and_reason(kind: str, expected: list[tuple[str, str]]) -> None:
    for seed in ("t0", "t1", "t2"):
        found = regions(docs.document(kind, seed)["data"])
        assert [(r["kind"], r["need"]) for r in found] == expected, (kind, seed)
        for r in found:
            x0, y0, x1, y1 = r["bbox"]
            assert 0 <= x0 < x1 <= docs.WIDTH and 0 <= y0 < y1 <= docs.HEIGHT and r["reasons"]


@pytest.mark.parametrize("kind", ["ruled", "borderless", "continued"])
def test_tables_are_rebuilt_without_any_model(kind: str) -> None:
    doc = docs.document(kind, "t0")
    result = page_regions.recover(doc["data"])
    cells = [c for b in result.blocks for c in b.meta.get("cells", [])]
    assert len(cells) == 18 and all(c["verified"] for c in cells)
    for q in (x for x in doc["questions"] if x["answer"]):
        hits = [b for b in result.blocks if b.page == q["page"] and q["row"] in b.text and q["answer"] in b.text]
        assert len(hits) == 1
        assert f"({q['column']}): {q['answer']}" in hits[0].text
        assert doc["title"] in hits[0].text  # 어느 문서의 표인지 남는다
    assert "CONTINUES_FROM_PREVIOUS_PAGE" in str(regions(doc["data"])) or kind != "continued"


def test_columns_are_read_one_side_at_a_time() -> None:
    result = page_regions.recover(docs.document("columns", "t0")["data"])
    sides = [b.text for b in result.blocks if "depot" in b.text]
    assert len(sides) == 2 and all(t.count("depot") == 1 for t in sides)


def test_only_the_chosen_region_is_sent_and_other_text_stays() -> None:
    doc = docs.document("image", "t0")
    found = page_regions.analyze(doc["data"])
    seen: list[RegionImage] = []

    class Spy(FixtureReader):
        def read(self, region: RegionImage) -> Any:
            seen.append(region)
            return super().read(region)

    rid = found["pages"][0]["regions"][0]["id"]
    result, usage = region_recovery.restore(doc["data"], found, [rid], Spy({rid: doc["regions"][0]["output"]}))
    assert [r.id for r in seen] == [rid] and usage["calls"] == 1
    assert any("The review covers" in b.text for b in result.blocks)
    made = [b for b in result.blocks if b.meta.get("recovery", {}).get("reader") == "fixture"]
    assert made and all(b.meta["recovery"]["mode"] == "MOCK" for b in made)
    cells = [c for b in made for c in b.meta.get("cells", [])]
    assert cells and all(c["needs_human_review"] and not c["verified"] for c in cells)


def test_normal_document_and_local_regions_never_reach_a_reader() -> None:
    class Never(FixtureReader):
        def read(self, region: RegionImage) -> Any:
            raise AssertionError("부르면 안 된다")

    plain = docs.document("text", "t0")["data"]
    assert region_recovery.restore(plain, page_regions.analyze(plain), [], Never({}))[1]["calls"] == 0
    ruled = docs.document("ruled", "t0")["data"]
    found = page_regions.analyze(ruled)
    with pytest.raises(DomainError, match="모델 없이"):
        region_recovery.restore(ruled, found, [found["pages"][0]["regions"][0]["id"]], Never({}))


def test_empty_reply_keeps_the_original_text() -> None:
    doc = docs.document("chart", "t0")
    found = page_regions.analyze(doc["data"])
    rid = found["pages"][0]["regions"][0]["id"]
    before = page_regions.recover(doc["data"]).text
    result, usage = region_recovery.restore(
        doc["data"], found, [rid], FixtureReader({rid: {"blocks": [], "tables": []}})
    )
    assert result.text == before and usage["failed"] == [rid]


def test_sentence_with_a_number_missing_from_the_source_is_hidden() -> None:
    text = "Total was 1,200 units. Growth reached 35 percent."
    cells = recovered_text.sentence_cells(text, "Total 1200 units")
    assert [c["part"] for c in cells] == ["Growth reached 35 percent."]
    hidden = sanitize_text(text, cells)
    assert "1,200" in hidden and "35" not in hidden
    assert recovered_text.sentence_cells(text, "1,200 and 35") == []
    odd = "In 2031 we sold 77: details follow."
    assert "77" not in sanitize_text(odd, recovered_text.sentence_cells(odd, ""))


def test_same_text_from_page_reader_is_checked_too() -> None:
    reply = json.dumps({"blocks": [{"kind": "text", "text": "Sales were 512.", "citation": "x"}], "tables": []})
    assert nemotron_vl.parse_page_output(reply, page=1, page_text="Sales were 512.")[0].meta.get("cells") is None
    held = nemotron_vl.parse_page_output(reply, page=1, page_text="Sales were 215.")[0].meta["cells"][0]
    assert held["check"] == "text_number_missing" and held["needs_human_review"]


def test_ollama_request_carries_the_picture_in_its_own_field() -> None:
    system, user = ollama_messages(RegionImage("r", 1, "chart", b"png"))
    assert system["role"] == "system" and isinstance(user["content"], str) and len(user["images"]) == 1


# ---------------------------------------------------------------- 실행 모드


@pytest.mark.parametrize(
    ("mode", "nebius", "other", "local"),
    [
        (None, True, True, True),
        ("LOCAL", False, False, True),
        ("MOCK", False, False, True),
        ("REHEARSAL", False, True, True),
        ("LIVE", True, False, True),
        ("typo", False, False, True),
    ],
)
def test_run_mode_limits_which_provider_can_be_called(
    monkeypatch: pytest.MonkeyPatch, mode: str | None, nebius: bool, other: bool, local: bool
) -> None:
    monkeypatch.delenv(run_mode.ENV, raising=False)
    if mode:
        monkeypatch.setenv(run_mode.ENV, mode)
    router = Provider(id="router", kind="openai_compat", base_url="https://router.example/v1", api_key_env="K")
    ollama = Provider(id="ollama", kind="ollama", base_url="http://127.0.0.1:11434")
    assert [run_mode.allows(p) for p in (nebius_preset(), router, ollama)] == [nebius, other, local]
    assert [run_mode.of(p) for p in (nebius_preset(), router, ollama)] == ["LIVE", "REHEARSAL", "LOCAL"]


# ---------------------------------------------------------------- API


class Studio:
    def __init__(self, tmp_path: Path, url: str) -> None:
        self.app = create_app(
            Settings(data_dir=tmp_path / "d", database_url=url, static_dir=tmp_path / "x", run_worker=False)
        )
        self.client = TestClient(self.app)
        self.pid = self.client.post("/api/v1/projects", json={"name": "r"}).json()["data"]["id"]
        self.base = f"/api/v1/projects/{self.pid}"

    def work(self) -> None:
        jobs.run_pending(self.app.state.db, self.app.state.files)

    def add(self, doc: dict[str, Any]) -> str:
        r = self.client.post(f"{self.base}/sources", files={"files": (doc["name"], doc["data"], "application/pdf")})
        assert r.is_success, r.text
        self.work()
        rows = self.client.get(f"{self.base}/sources").json()["data"]
        return next(d["id"] for d in rows if d["name"] == doc["name"])

    def rev(self, did: str) -> dict[str, Any]:
        rows = self.client.get(f"{self.base}/sources").json()["data"]
        return next(d["current_revision"] for d in rows if d["id"] == did)

    def regions(self, did: str) -> dict[str, Any]:
        r = self.client.get(f"{self.base}/sources/{did}/revisions/{self.rev(did)['id']}/regions")
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def recover(self, did: str, **body: Any) -> Any:
        r = self.client.post(f"{self.base}/sources/{did}:recover", json=body)
        self.work()
        return r

    def index(self) -> None:
        assert self.client.post(f"{self.base}/snapshots", json={"chunk_config": {"max_chars": 1000}}).is_success
        self.work()
        assert self.client.put(f"{self.base}/pipelines/default/draft", json=SPEC).is_success
        assert self.client.post(f"{self.base}/indexes", json={}).is_success
        self.work()

    def ask(self, question: str) -> dict[str, Any]:
        r = self.client.post(f"{self.base}/query", json={"question": question})
        assert r.status_code == 200, r.text
        return r.json()["data"]


@pytest.fixture
def studio(tmp_path: Path, migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Studio:
    monkeypatch.delenv(run_mode.ENV, raising=False)
    monkeypatch.delenv(NEBIUS_API_KEY_ENV, raising=False)
    return Studio(tmp_path, migrated_url)


def fixture_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *made: dict[str, Any]) -> None:
    saved = {}
    for doc in made:
        ids = [r["id"] for r in regions(doc["data"]) if r["need"] == "image"]
        replies = dict(zip(ids, (r["output"] for r in doc["regions"]), strict=True))
        saved[hashlib.sha256(doc["data"]).hexdigest()] = replies
    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setenv(region_recovery.FIXTURES_ENV, str(path))


def test_local_recovery_makes_a_new_version_and_answers_from_the_table(studio: Studio) -> None:
    doc = docs.document("borderless", "t0")
    did = studio.add(doc)
    first = studio.rev(did)
    seen = studio.regions(did)
    assert seen["local"] == 1 and seen["image"] == 0
    assert "text" not in seen["pages"][0]["regions"][0]
    assert studio.recover(did, reader="layout").status_code == 202
    now = studio.rev(did)
    assert now["id"] != first["id"] and now["parser"] == "pdf.recovered" and now["sha256"] == first["sha256"]
    got = studio.regions(did)["pages"][0]["regions"][0]["recovered"]
    assert got == {"reader": "layout", "mode": "LOCAL", "verified": 18, "approved": 0, "held": 0}
    studio.index()
    q = doc["questions"][0]
    out = studio.ask(q["question"])
    assert q["answer"] in (out["run"]["answer"] or "")
    chain = studio.client.get(f"{studio.base}/runs/{out['run']['run_id']}/evidence").json()["data"]
    assert chain["items"][0]["parse"]["recovery"] == [
        {"region": "p1-table-1", "kind": None, "reader": "layout", "mode": "LOCAL"}
    ]


def test_scan_is_held_until_a_person_approves_it(
    studio: Studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = docs.document("scan", "t0")
    fixture_file(tmp_path, monkeypatch, doc)
    did = studio.add(doc)
    assert studio.recover(did, reader="fixture", regions=["p1-scan-1"]).status_code == 202
    got = studio.regions(did)["pages"][0]["regions"][0]["recovered"]
    assert got["mode"] == "MOCK" and got["held"] == 18 and got["verified"] == 0
    studio.index()
    q = doc["questions"][0]
    before = studio.ask(q["question"])["run"]
    assert before["answer_status"] == "abstained" and q["answer"] not in (before["answer"] or "")
    rev = studio.rev(did)["id"]
    url = f"{studio.base}/sources/{did}/revisions/{rev}/cells"
    items = [
        {"char_start": c["char_start"], "address": c["address"], "part": c["part"], "decision": "approve"}
        for c in studio.client.get(url).json()["data"]["items"]
    ]
    assert studio.client.post(f"{url}:review", json={"confirmed": True, "items": items}).status_code == 202
    studio.work()
    assert studio.regions(did)["pages"][0]["regions"][0]["recovered"]["approved"] == 18
    studio.index()
    assert q["answer"] in (studio.ask(q["question"])["run"]["answer"] or "")


def test_nothing_to_recover_and_bad_requests_change_nothing(studio: Studio) -> None:
    did = studio.add(docs.document("text", "t0"))
    before = studio.rev(did)["id"]
    assert studio.regions(did)["pages"][0]["risk"] == "none"
    assert studio.recover(did, reader="layout").json()["error"]["code"] == "RECOVERY_NOT_NEEDED"
    assert studio.recover(did, reader="nebius", regions=["p9-x-1"]).json()["error"]["code"] == "REGION_UNKNOWN"
    assert studio.rev(did)["id"] == before
    other = studio.client.post("/api/v1/projects", json={"name": "o"}).json()["data"]["id"]
    assert studio.client.get(f"/api/v1/projects/{other}/sources/{did}/revisions/{before}/regions").status_code == 404


def test_external_reader_is_blocked_without_settings_and_sends_nothing(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = Recorder({"blocks": [], "tables": []})
    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(calls))
    did = studio.add(docs.document("chart", "t0"))
    body = {"reader": "nebius", "regions": ["p1-chart-1"], "confirm_cost": True}
    seen = studio.client.post(f"{studio.base}/sources/{did}:recover-preview", json=body).json()["data"]
    assert seen["blocker"] and seen["external"]
    assert studio.recover(did, **body).status_code == 409
    assert calls.requests == []


def test_external_reader_needs_confirmation_and_sends_one_region(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = docs.document("chart", "t0")
    calls = Recorder(doc["regions"][0]["output"])
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(calls))
    c = studio.client
    c.patch("/api/v1/settings/budget", json={"app_limit": 50000})
    c.patch(studio.base, json={"budget_limit": 30000})
    c.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
    c.patch("/api/v1/settings/pricing", json={"items": [PRICE]})
    c.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    did = studio.add(doc)
    body = {"reader": "nebius", "regions": ["p1-chart-1"]}
    seen = c.post(f"{studio.base}/sources/{did}:recover-preview", json=body).json()["data"]
    assert seen["blocker"] is None and seen["calls"] == 1 and seen["cost_max"] > 0
    assert studio.recover(did, **body).json()["error"]["code"] == "COST_CONFIRM_REQUIRED"
    monkeypatch.setenv(run_mode.ENV, "LOCAL")
    assert studio.recover(did, **body, confirm_cost=True).json()["error"]["code"] == "RUN_MODE_BLOCKED"
    assert calls.requests == []
    monkeypatch.delenv(run_mode.ENV)
    assert studio.recover(did, **body, confirm_cost=True).status_code == 202
    assert len(calls.requests) == 1
    assert studio.regions(did)["pages"][0]["regions"][0]["recovered"]["mode"] == "LIVE"
    # 다시 읽어도 저장한 응답을 쓴다.
    assert c.post(f"{studio.base}/sources/{did}:recover-preview", json=body).json()["data"]["calls"] == 0
    assert studio.recover(did, **body).status_code == 202
    assert len(calls.requests) == 1
    with studio.app.state.db.session() as s:
        assert budget.unresolved_count(s) == 0


def test_personal_data_near_the_region_is_never_sent(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = Recorder({"blocks": [], "tables": []})
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(calls))
    page = docs.Page()
    page.text(60, 80, "Contact owner@example.com for the scanned table below.")
    page.image(60, 200, 400, 200, docs._table_picture(["Item", "2023"], [["Alpha", "10"]], "t"))
    did = studio.add({"name": "private.pdf", "data": docs.pdf([page])})
    body = {"reader": "nebius", "regions": ["p1-image-1"], "confirm_cost": True}
    seen = studio.client.post(f"{studio.base}/sources/{did}:recover-preview", json=body).json()["data"]
    assert seen["blocker"]["code"] == "PERSONAL_DATA" and seen["personal"] == {"이메일": 1}
    assert studio.recover(did, **body).json()["error"]["code"] == "PERSONAL_DATA"
    assert calls.requests == []


def _paid_reader(studio: Studio, monkeypatch: pytest.MonkeyPatch, calls: Recorder) -> tuple[str, dict[str, Any]]:
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(calls))
    c = studio.client
    c.patch("/api/v1/settings/budget", json={"app_limit": 50000})
    c.patch(studio.base, json={"budget_limit": 30000})
    c.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
    c.patch("/api/v1/settings/pricing", json={"items": [PRICE]})
    c.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    did = studio.add(docs.document("chart", "t0"))
    return did, {"reader": "nebius", "regions": ["p1-chart-1"], "confirm_cost": True}


def test_spent_budget_sends_nothing_and_local_recovery_still_works(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = Recorder({"blocks": [], "tables": []})
    did, body = _paid_reader(studio, monkeypatch, calls)
    studio.client.patch(studio.base, json={"budget_limit": 0.0001})
    seen = studio.client.post(f"{studio.base}/sources/{did}:recover-preview", json=body).json()["data"]
    assert seen["blocker"]["code"] == "BUDGET_EXCEEDED"
    assert studio.recover(did, **body).json()["error"]["code"] == "BUDGET_EXCEEDED"
    table = studio.add(docs.document("ruled", "t0"))
    assert studio.recover(table, reader="layout").status_code == 202
    assert studio.regions(table)["pages"][0]["regions"][0]["recovered"]["mode"] == "LOCAL"
    assert calls.requests == []


@pytest.mark.parametrize("change", ["cancel", "block", "spent"])
def test_change_after_approval_and_before_the_job_runs_sends_nothing(
    studio: Studio, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """승인한 뒤 작업이 시작되기 전에 취소하거나 전송을 막거나 한도를 줄이면 보내지 않고, 앞 개정본은 그대로 남는다."""
    calls = Recorder({"blocks": [], "tables": []})
    did, body = _paid_reader(studio, monkeypatch, calls)
    before = studio.rev(did)["id"]
    c = studio.client
    r = c.post(f"{studio.base}/sources/{did}:recover", json=body)
    assert r.status_code == 202
    job = r.json()["data"]["job_id"]
    if change == "cancel":
        assert c.post(f"/api/v1/jobs/{job}:cancel").is_success
    elif change == "block":
        c.patch("/api/v1/settings/security", json={"external_transfer": "block"})
    else:
        c.patch(studio.base, json={"budget_limit": 0.0001})
    studio.work()
    assert calls.requests == []
    assert studio.rev(did)["parse_status"] != "parsed"  # 읽지 못한 개정본을 성공으로 적지 않는다
    kept = c.get(f"{studio.base}/sources/{did}/revisions/{before}/regions")
    assert kept.status_code == 200 and not kept.json()["data"]["pages"][0]["regions"][0].get("recovered")
    with studio.app.state.db.session() as s:
        assert budget.unresolved_count(s) == 0


@pytest.mark.parametrize("ruled", [True, False])
@pytest.mark.parametrize(
    ("lines", "title", "unit"),
    [
        (["Sales by region", "(in millions)"], "Sales by region", "in millions"),
        (["Sales by region", "(Unit: thousand dollars)"], "Sales by region", "thousand dollars"),
        (["Sales by region (in thousands)"], "Sales by region (in thousands)", "in thousands"),
        (["Sales by region"], "Sales by region", None),
        (["Sales by region (audited)"], "Sales by region (audited)", None),
    ],
)
def test_unit_line_above_a_table_is_kept_as_the_unit(
    ruled: bool, lines: list[str], title: str, unit: str | None
) -> None:
    """표 위의 단위 줄을 표 제목으로 쓰면 제목도 단위도 잃는다."""
    page = docs.Page()
    for i, line in enumerate(lines):
        page.text(60, 85 + 15 * i, line)
    docs._grid(page, 60, 115, ["Item", "2024", "2025"], [["Sales", "200", "300"], ["Cost", "180", "270"]], ruled)
    rows = [b for b in page_regions.recover(docs.pdf([page])).blocks if b.text.startswith("시트 ")]
    assert all(b.text.startswith(f"시트 1쪽 표1 {title} / 행 ") for b in rows)
    assert [b.text.partition(" | ")[2] for b in rows if "/ 행 1 |" in b.text] == (
        [f"A1 (단위): (단위: {unit})"] if unit else []
    )
    cells = [c for b in rows for c in b.meta.get("cells", [])]
    assert len(cells) == 4 and {c["evidence_state"] for c in cells} == {"VERIFIED"}
