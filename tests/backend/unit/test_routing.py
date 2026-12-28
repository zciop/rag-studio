"""P3-05: RAG 필요 여부, 구조·모델 선택과 이유, 개인정보·예산 차단, 과보류로 아낀 구성 거절."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs, routing
from rag_studio.runtime import route
from rag_studio.runtime.route import Traits
from rag_studio.settings import Settings


@pytest.mark.parametrize(
    ("question", "value"),
    [
        ("12 * 3", "36"),
        ("(1,200 + 300) / 4", "375"),
        ("0.1 + 0.2 = ?", "0.3"),
        ("3 × 4는 얼마야?", "12"),
        ("What is 10 - 25?", "-15"),
        ("1 / 3", "0.3333333333"),
        ("2024-12-28", None),
        ("010-1234-5678", None),
        ("2023 / 2024", "0.9995059289"),
        ("7 / 0", None),
        ("2024 매출 + 2025 매출", None),
        ("1,20 + 3", None),
        ("2 ** 9999", None),
        ("20% 할인", None),
        ("매출은 얼마야?", None),
    ],
)
def test_only_plain_arithmetic_is_calculated(question: str, value: str | None) -> None:
    assert route.calculate(question) == value


def test_rag_is_skipped_only_when_it_is_clear() -> None:
    t = Traits(documents=3, chunks=40, chars=50_000)
    assert route.need(t, "안녕하세요!")["instead"] == "chat"
    assert route.need(t, "3+4")["result"] == "7"
    assert route.need(t, "안녕하세요 매뉴얼의 정의는?")["needed"]
    assert route.need(t, None)["needed"]
    assert route.need(Traits(documents=1, chunks=2, chars=900), None)["instead"] == "read"
    sheets = Traits(documents=2, spreadsheets=2, chars=90_000, purpose="월별 매출 합계")
    assert route.need(sheets, None)["instead"] == "sheet"


def _status(t: Traits) -> dict[str, str]:
    return {r["id"]: r["status"] for r in route.architectures(t)}


def test_candidates_follow_the_sources_and_agentic_is_never_offered() -> None:
    plain = _status(Traits(documents=2, chunks=30))
    assert plain == {
        "basic": "ready",
        "hybrid": "ready",
        "sql": "not_needed",
        "corrective": "ready",
        "graph": "not_needed",
        "multimodal": "not_needed",
        "agentic": "unsupported",
    }
    rich = _status(Traits(documents=3, spreadsheets=1, references=4, image_regions=2))
    assert (rich["sql"], rich["graph"], rich["multimodal"], rich["agentic"]) == (
        "ready",
        "ready",
        "setup",
        "unsupported",
    )
    for task in ("general", "complex", "technical", "semantic"):
        for priority in ("balanced", "quality", "latency"):
            t = Traits(documents=3, references=4, task=task, priority=priority)
            chosen, why = route.pick(t, route.architectures(t))
            assert _status(t)[chosen] == "ready" and why


@pytest.mark.parametrize(
    ("traits", "expected"),
    [
        (Traits(documents=2, chunks=30), "hybrid"),
        (Traits(documents=2, chunks=9_000), "basic"),
        (Traits(documents=2, priority="latency"), "basic"),
        (Traits(documents=2, spreadsheets=2, purpose="매출 합계"), "sql"),
        (Traits(documents=3, references=2, task="complex", priority="quality"), "graph"),
        (Traits(documents=3, references=2, task="complex"), "hybrid"),
        (Traits(documents=3, task="technical", priority="quality"), "corrective"),
    ],
)
def test_recommendation(traits: Traits, expected: str) -> None:
    assert route.decide(traits)["recommended"] == expected


def test_local_model_comes_first_and_the_larger_one_is_only_offered() -> None:
    open_ = Traits(local_models=("small",), high_model="big", high_blockers=())
    easy = route.model(open_, "보증 기간은 몇 년이야?")
    assert easy["tier"] == "none" and not easy["upgrade"]["suggested"]
    hard = route.model(open_, "두 제품의 차이를 설명해 줘")
    assert (hard["tier"], hard["model"], hard["external"]) == ("local", "small", False)
    assert not hard["upgrade"]["suggested"]
    held = route.model(open_, "두 제품의 차이를 설명해 줘", held=True)["upgrade"]
    assert held["suggested"] and held["needs_consent"] and held["status"] == "available"
    unknown = route.model(Traits(high_model="big", high_blockers=()), "왜 그런가요?")
    assert unknown["reasons"][-1]["code"] == "LOCAL_UNKNOWN"


@pytest.mark.parametrize("blocker", ["EXTERNAL_BLOCKED", "BUDGET_ZERO", "BUDGET_EXCEEDED", "RUN_MODE_BLOCKED"])
def test_blocked_or_private_sources_never_suggest_an_external_model(blocker: str) -> None:
    ask = "두 제품의 차이를 설명해 줘"
    stopped = route.model(Traits(high_model="big", high_blockers=(blocker,)), ask, held=True)["upgrade"]
    assert stopped["status"] == "blocked" and not stopped["suggested"] and blocker in stopped["blockers"]
    private = route.model(Traits(high_model="big", high_blockers=(), personal=1), ask, held=True)["upgrade"]
    assert private["blockers"] == ["PERSONAL_DATA"] and not private["suggested"]


def test_saving_calls_by_holding_more_is_not_adopted() -> None:
    base = {"total": 10, "correct": 7, "wrong": 1, "abstained": 2, "unsupported": 0, "calls": 9}
    assert route.adoptable(base, base | {"calls": 2})["ok"] is True
    held = route.adoptable(base, base | {"calls": 0, "correct": 5, "abstained": 4})
    assert held["ok"] is False and {r["code"] for r in held["reasons"]} == {"LESS_ACCURATE", "MORE_ABSTAINED"}
    assert route.adoptable(base, base | {"wrong": 2, "abstained": 1})["ok"] is False
    assert route.adoptable({"total": 0}, {"total": 0})["ok"] is None


# ---------------------------------------------------------------- API


@pytest.fixture
def client(tmp_path: Path, migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    def tags(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "small:1b"}]})

    monkeypatch.setattr(routing, "TRANSPORT", httpx.MockTransport(tags))
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    c = TestClient(app)
    c.app_state = app.state  # type: ignore[attr-defined]
    return c


def _project(c: TestClient, files: dict[str, str]) -> str:
    pid = c.post("/api/v1/projects", json={"name": "r"}).json()["data"]["id"]
    for name, text in files.items():
        c.post(f"/api/v1/projects/{pid}/sources", files={"files": (name, text.encode(), "text/plain")})
    state: Any = c.app_state  # type: ignore[attr-defined]
    jobs.run_pending(state.db, state.files)
    assert c.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 500}}).is_success
    jobs.run_pending(state.db, state.files)
    return pid


def test_api_returns_specs_that_can_be_applied(client: TestClient) -> None:
    text = "관련 문서: b.md 참조: 설치 안내.\n" + "프린터 설치 순서와 점검 방법을 설명하는 문장입니다.\n" * 90
    pid = _project(client, {"a.md": "# A\n" + text, "b.md": "# B\n" + text})
    r = client.post(f"/api/v1/projects/{pid}/routing", json={"task": "complex", "priority": "quality"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    rows = {a["id"]: a for a in d["architectures"]}
    assert d["recommended"] == "graph" and d["rag"]["needed"] and d["measured"] is False
    assert rows["agentic"]["spec"] is None and rows["agentic"]["status"] == "unsupported"
    for name in ("basic", "hybrid", "corrective", "graph"):
        assert client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=rows[name]["spec"]).is_success
    assert d["model"]["upgrade"]["status"] == "blocked"
    ask = client.post(f"/api/v1/projects/{pid}/routing", json={"question": " 12*3 "}).json()["data"]
    assert ask["rag"]["result"] == "36"
    other = client.post("/api/v1/projects", json={"name": "o"}).json()["data"]["id"]
    assert client.post(f"/api/v1/projects/{other}/routing", json={"snapshot_id": d["snapshot_id"]}).status_code == 404
    assert client.post(f"/api/v1/projects/{pid}/routing", json={"run_id": "run_none"}).status_code == 404


def test_need_check_works_without_sources_and_stays_inside_the_project(client: TestClient) -> None:
    pid = client.post("/api/v1/projects", json={"name": "n"}).json()["data"]["id"]
    url = f"/api/v1/projects/{pid}/routing:need"
    assert client.post(url, json={"question": "1200 / 4 = ?"}).json()["data"]["rag"]["result"] == "300"
    assert client.post(url, json={"question": "2024년 매출은?"}).json()["data"]["rag"]["needed"] is True
    assert client.post(url, json={"question": ""}).status_code == 422
    assert client.post("/api/v1/projects/prj_none/routing:need", json={"question": "안녕"}).status_code == 404


def test_personal_data_in_sources_blocks_the_larger_model(client: TestClient) -> None:
    pid = _project(client, {"a.md": "담당자 연락처는 hong@example.com 입니다.\n" + "안내 문장입니다.\n" * 300})
    d = client.post(f"/api/v1/projects/{pid}/routing", json={"question": "왜 바뀌었는지 설명해 줘"}).json()["data"]
    assert d["traits"]["personal"] == 1
    assert "PERSONAL_DATA" in d["model"]["upgrade"]["blockers"]
    assert "hong@example.com" not in str(d)
