"""스캔 표의 칸을 사람이 승인하면 답에 쓰고, 승인 전과 충돌 칸은 그대로 막는다(P3-01 · 16 복구 비교).

VL 자리에는 정해 둔 표를 돌려주는 MockTransport를 둔다. 유료 호출은 0회다.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF
from PIL import Image

from rag_studio.app import create_app
from rag_studio.application import jobs, vision_parse
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV
from rag_studio.settings import Settings

from .test_nemotron_vl_adapter import OPTIONS_PDF, PRICE, TEST_KEY, Recorder, enabled_provider

TABLE = {
    "title": "부문별 매출",
    "unit": "억원",
    "label_columns": 1,
    "header_rows": [["구분", "2024", "2025"]],
    "rows": [["클라우드 매출", "20", "30"], ["광고 매출", "41", "57"]],
}
SPEC = {
    "schema_version": 1,
    "nodes": [
        {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
        {"id": "idx", "type": "index.bm25", "params": {}},
        {"id": "q", "type": "query.input", "params": {}},
        {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 20}},
        {"id": "ans", "type": "answer.extractive", "params": {"tables": True}},
    ],
    "edges": [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    "lanes": {"offline": ["src", "idx"], "online": ["q", "bm25", "ans"]},
}
ASK = "2025년 클라우드 매출은 얼마인가요?"


class Scan:
    """글자 층이 없는 PDF 한 쪽을 올리고 표로 읽은 프로젝트."""

    def __init__(
        self, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch, lines: list[str], table: Any = TABLE
    ) -> None:
        self.client, self.app = client, app
        monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
        self.calls = Recorder({"blocks": [], "tables": [table]})
        monkeypatch.setattr(vision_parse, "TRANSPORT", httpx.MockTransport(self.calls))
        self.pid = client.post("/api/v1/projects", json={"name": "scan"}).json()["data"]["id"]
        self.base = f"/api/v1/projects/{self.pid}"
        client.patch("/api/v1/settings/budget", json={"app_limit": 50000})
        client.patch(self.base, json={"budget_limit": 30000})
        client.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
        client.patch("/api/v1/settings/pricing", json={"items": [PRICE]})
        client.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
        client.post(f"{self.base}/sources", files={"files": ("scan.pdf", scan_pdf(lines), "application/pdf")})
        self.work()
        self.doc = client.get(f"{self.base}/sources").json()["data"][0]["id"]
        r = client.post(f"{self.base}/sources/{self.doc}:reparse", json={**OPTIONS_PDF, "pages": [1]})
        assert r.status_code == 202, r.text
        self.work()

    def work(self) -> None:
        jobs.run_pending(self.app.state.db, self.app.state.files)

    def current(self) -> dict[str, Any]:
        return self.client.get(f"{self.base}/sources").json()["data"][0]["current_revision"]

    def cells(self, rev: str | None = None) -> dict[str, Any]:
        r = self.client.get(f"{self.base}/sources/{self.doc}/revisions/{rev or self.current()['id']}/cells")
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def review(self, items: list[dict[str, Any]], *, rev: str | None = None, confirmed: bool = True) -> Any:
        url = f"{self.base}/sources/{self.doc}/revisions/{rev or self.current()['id']}/cells:review"
        return self.client.post(url, json={"confirmed": confirmed, "items": items})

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


def scan_pdf(lines: list[str]) -> bytes:
    """글이 없으면 그림만 든 쪽, 있으면 그 글을 글자 층으로 가진 쪽."""
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", size=11)
    if not lines:
        png = io.BytesIO()
        Image.new("RGB", (400, 300), "white").save(png, format="PNG")
        png.seek(0)
        doc.image(png, x=10, y=10, w=150)
    for line in lines:
        doc.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(doc.output())


def pick(item: dict[str, Any], decision: str = "approve") -> dict[str, Any]:
    return {k: item[k] for k in ("char_start", "address", "part")} | {"decision": decision}


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def test_scanned_cell_is_answered_only_after_a_person_approves_it(
    client: TestClient, app, monkeypatch: pytest.MonkeyPatch
):
    scan = Scan(client, app, monkeypatch, [])
    scan.index()
    before = scan.ask(ASK)
    assert before["run"]["answer_status"] == "abstained" and before["run"]["answer"] is None

    old = scan.current()
    seen = scan.cells()
    assert seen["counts"] == {"total": 4, "verified": 0, "open": 4, "conflict": 0, "rejected": 0, "approved": 0}
    cell = next(c for c in seen["items"] if c["value"] == "30")
    assert (cell["row"], cell["field"], cell["unit"]) == ("클라우드 매출", "2025", "(단위: 억원)")
    # 같은 행이나 열에 확인하지 않은 칸이 남으면 계산이 그 칸을 빠뜨린 것일 수 있어 계속 보류한다.
    r = scan.review([pick(c) for c in seen["items"] if c["value"] in ("20", "30", "57")])
    assert r.status_code == 202, r.text
    scan.work()

    now = scan.current()
    assert now["id"] != old["id"] and now["parse_status"] == "parsed" and now["sha256"] == old["sha256"]
    assert scan.cells(old["id"])["counts"]["open"] == 4, "이전 개정본은 그대로다"
    got = next(c for c in scan.cells()["items"] if c["value"] == "30")
    assert (got["evidence_state"], got["check"], got["group"]) == ("VERIFIED", "human_approved", "approved")
    assert got["review"]["base_revision_id"] == old["id"] and got["review"]["previous_state"] == "UNKNOWN"
    assert len(scan.calls.requests) == 1, "승인해도 모델을 다시 부르지 않는다"

    scan.index()
    after = scan.ask(ASK)
    assert after["run"]["answer_status"] == "answered" and after["run"]["answer"].startswith("30")
    table = after["generation"]["table"]
    assert table["cells"][0]["locator"]["revision_id"] == now["id"]
    dna = after["evidence_dna"]
    assert dna["cells"]["human_approved_used"] == 1 and "human_approved_used" in dna["notices"]
    assert scan.ask("2024년 광고 매출은 얼마인가요?")["run"]["answer"] is None, "승인하지 않은 칸은 계속 보류한다"


def test_rejected_cell_stays_out_and_cannot_be_reopened(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    scan = Scan(client, app, monkeypatch, [])
    items = scan.cells()["items"]
    assert scan.review([pick(items[0], "reject"), *(pick(c) for c in items[1:])]).status_code == 202
    scan.work()
    now = scan.cells()
    assert now["counts"]["approved"] == 3 and now["counts"]["rejected"] == 1
    assert scan.review([pick(items[0])]).json()["error"]["code"] == "REVIEW_NOT_ALLOWED"


def test_conflicting_cell_can_never_be_approved(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    """글자 층의 머리글은 2025, 2024 순서인데 표는 2024, 2025로 읽었다."""
    table = {**TABLE, "title": "", "unit": "", "rows": [["Cloud revenue", "20", "30"], ["Advertising", "41", "57"]]}
    table["header_rows"] = [["Segment", "2024", "2025"]]
    lines = ["Segment 2025 2024", "Cloud revenue 20 30", "Advertising 41 57"]
    scan = Scan(client, app, monkeypatch, lines, table)
    conflict = [c for c in scan.cells()["items"] if c["evidence_state"] == "CONFLICT"]
    assert conflict and all(not c["can_decide"] for c in conflict)
    r = scan.review([pick(conflict[0])])
    assert r.status_code == 409 and r.json()["error"]["code"] == "REVIEW_NOT_ALLOWED"
    assert scan.current()["seq"] == 2, "막힌 승인은 개정본을 만들지 않는다"


def test_review_needs_confirmation_current_revision_and_the_same_cell(
    client: TestClient, app, monkeypatch: pytest.MonkeyPatch
):
    scan = Scan(client, app, monkeypatch, [])
    old, cell = scan.current()["id"], scan.cells()["items"][0]
    assert scan.review([pick(cell)], confirmed=False).json()["error"]["code"] == "REVIEW_CONFIRM_REQUIRED"
    changed = {**pick(cell), "part": cell["part"].replace("20", "99")}
    assert scan.review([changed]).json()["error"]["code"] == "REVIEW_MISMATCH"
    assert scan.review([pick(cell), pick(cell)]).json()["error"]["code"] == "REVIEW_MISMATCH"
    assert scan.current()["id"] == old
    assert scan.review([pick(cell)]).status_code == 202
    scan.work()
    assert scan.review([pick(cell)], rev=old).json()["error"]["code"] == "REVISION_OUTDATED"
    other = client.post("/api/v1/projects", json={"name": "other"}).json()["data"]["id"]
    url = f"/api/v1/projects/{other}/sources/{scan.doc}/revisions/{old}/cells"
    assert client.get(url).status_code == 404


def test_reading_again_drops_old_approvals(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    scan = Scan(client, app, monkeypatch, [])
    assert scan.review([pick(scan.cells()["items"][0])]).status_code == 202
    scan.work()
    assert client.post(f"{scan.base}/sources/{scan.doc}:reparse", json=OPTIONS_PDF).status_code == 202
    scan.work()
    assert scan.cells()["counts"]["approved"] == 0
    assert "cell_reviews" not in scan.current()["parse_options"]
