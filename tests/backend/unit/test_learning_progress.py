"""v6 E07 개념별 진도·E08 새 문서 전이·A06 숙련도 비교·E03 수준별 설명. 처음 푼 결과만 세고, 역할로 짐작하지 않는다."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ToolRun

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


def project(client: TestClient, name: str = "학습") -> str:
    return client.post("/api/v1/projects", json={"name": name}).json()["data"]["id"]


def practice(app, pid: str, day: int, items: Sequence[tuple[str, str, str | None]], status: str = "succeeded") -> str:
    """items: (유형, 근거 문서, 처음 푼 결과 또는 None=안 풂). 틀린 문항은 한 번 더 풀어 맞힌 기록을 붙인다."""
    rid = jobs.new_id("tr")
    result = {
        "items": [
            {"id": f"q{i}", "type": kind, "difficulty": "easy", "question": f"문제 {i}"}
            for i, (kind, _, _) in enumerate(items)
        ],
        "answers": {
            f"q{i}": {
                "answer": "답",
                "evidence": [{"document_id": doc, "revision_id": "r", "char_start": 0, "char_end": 1}],
            }
            for i, (_, doc, _) in enumerate(items)
        },
    }
    attempts = []
    for i, (_, _, grade) in enumerate(items):
        if grade is None:
            continue
        attempts.append({"item": f"q{i}", "response": "x", "grade": grade, "tries": 1, "at": T0.isoformat()})
        if grade == "wrong":
            attempts.append({"item": f"q{i}", "response": "y", "grade": "right", "tries": 2, "at": T0.isoformat()})
    with app.state.db.session() as s:
        s.add(
            ToolRun(
                id=rid,
                project_id=pid,
                tool_id="practice",
                tool_version="1",
                status=status,
                run_mode="local",
                answer_rules_version="1",
                input={},
                result=result,
                attempts=attempts,
                created_at=T0 + timedelta(days=day),
            )
        )
        s.commit()
    return rid


def test_no_practice_means_no_judgement(app):
    client = TestClient(app)
    pid = project(client)
    d = client.get(f"/api/v1/projects/{pid}/learning-progress?self_report=expert").json()["data"]
    assert d["concepts"] == [] and d["overall"]["first_tries"] == 0 and d["overall"]["rate"] is None
    assert d["expertise"] == {
        "self_report": "expert",
        "observed": None,
        "verdict": "NOT_ENOUGH_EVIDENCE",
        "min_first_tries": 10,
        "role_used": False,
    }
    assert d["independent"] is False


def test_concept_progress_separates_progress_and_mastery_and_counts_first_try_only(app):
    client = TestClient(app)
    pid = project(client)
    # 사전: 정의 6문항 중 5문항 풂, 처음 정답 2(틀린 3은 다시 풀어 맞혔지만 세지 않음)
    practice(app, pid, 1, [("정의", "d1", g) for g in ("right", "right", "wrong", "wrong", "wrong", None)])
    # 사후: 새 문항 6개 모두 풂, 처음 정답 5
    practice(app, pid, 2, [("정의", "d1", g) for g in ("right",) * 5 + ("wrong",)])
    practice(app, pid, 3, [("정의", "d1", "right")], status="failed")  # 실패한 실행은 세지 않는다
    c = client.get(f"/api/v1/projects/{pid}/learning-progress").json()["data"]["concepts"]
    assert len(c) == 1 and c[0]["concept"] == "정의"
    assert c[0]["given"] == 12 and c[0]["attempted"] == 11 and c[0]["progress"] == round(11 / 12, 4)
    assert c[0]["pre"]["first_tries"] == 5 and c[0]["pre"]["rate"] == 0.4
    assert c[0]["post"]["first_tries"] == 6 and c[0]["mastery"] == round(5 / 6, 4)
    assert c[0]["change"] == round(5 / 6 - 0.4, 4)


def test_mastery_needs_unseen_items_and_needs_review_is_apart(app):
    client = TestClient(app)
    pid = project(client)
    practice(app, pid, 1, [("계산", "d1", "right"), ("계산", "d1", "NEEDS_REVIEW"), ("계산", "d1", "right")])
    d = client.get(f"/api/v1/projects/{pid}/learning-progress").json()["data"]
    c = d["concepts"][0]
    assert c["progress"] == 1.0 and c["mastery"] is None and c["change"] is None  # 사후 문항이 없으면 숙련 미측정
    assert c["pre"] == {"first_tries": 2, "right": 2, "rate": 1.0, "needs_review": 1, "small_sample": True}


def test_transfer_compares_new_and_seen_documents(app):
    client = TestClient(app)
    pid = project(client)
    practice(app, pid, 1, [("정의", "d1", "right"), ("정의", "d1", "right")])
    practice(app, pid, 2, [("정의", "d2", "wrong"), ("정의", "d1", "right"), ("정의", "d3", "right")])
    t = client.get(f"/api/v1/projects/{pid}/learning-progress").json()["data"]["transfer"]
    # 첫 문항(d1)은 앞서 본 문서가 없으니 새 문서, 두 번째 d1부터 본 문서. 두 번째 묶음의 d2·d3은 새 문서.
    assert t["new_documents"]["first_tries"] == 3 and t["new_documents"]["right"] == 2
    assert t["seen_documents"]["first_tries"] == 2 and t["seen_documents"]["rate"] == 1.0
    assert t["gap"] == round(2 / 3 - 1.0, 4)


def test_expertise_compares_self_report_with_results_not_role(app):
    client = TestClient(app)
    pid = project(client)
    practice(app, pid, 1, [("정의", "d1", "right")] * 7 + [("정의", "d1", "wrong")] * 3)  # 처음 정답률 0.7
    d = client.get(f"/api/v1/projects/{pid}/learning-progress?self_report=expert").json()["data"]["expertise"]
    assert d["observed"] == "intermediate" and d["verdict"] == "self_higher" and d["role_used"] is False
    d = client.get(f"/api/v1/projects/{pid}/learning-progress?self_report=beginner").json()["data"]["expertise"]
    assert d["verdict"] == "self_lower"
    d = client.get(f"/api/v1/projects/{pid}/learning-progress").json()["data"]["expertise"]
    assert d["verdict"] == "NOT_GIVEN" and d["observed"] == "intermediate"
    r = client.get(f"/api/v1/projects/{pid}/learning-progress?self_report=teacher")
    assert r.status_code == 422 and r.json()["error"]["code"] == "LEVEL_INVALID"


def test_other_projects_practice_is_not_counted(app):
    client = TestClient(app)
    pid, other = project(client), project(client, "다른")
    practice(app, pid, 1, [("정의", "d1", "right")] * 10)
    assert client.get(f"/api/v1/projects/{other}/learning-progress").json()["data"]["concepts"] == []
    assert client.get("/api/v1/projects/nope/learning-progress").status_code == 404


def test_explanation_follows_level(app):
    client = TestClient(app)
    base = client.get("/api/v1/glossary/top_k").json()["data"]
    beginner = client.get("/api/v1/glossary/top_k:explain?level=beginner").json()["data"]
    assert beginner["level"] == "beginner" and beginner["level_source"] == "asked"
    assert beginner["sections"] == {"short": base["short"], "analogy": base["analogy"]}
    assert beginner["en"] == {"short": base["en"]["short"], "analogy": base["en"]["analogy"]}
    expert = client.get("/api/v1/glossary/top_k:explain?level=expert").json()["data"]["sections"]
    assert set(expert) == {"short", "when_to_change", "related_terms"} and "analogy" not in expert
    every = client.get("/api/v1/glossary/top_k:explain").json()["data"]
    assert every["level_source"] == "default" and set(every["sections"]) == {
        "short",
        "analogy",
        "when_to_change",
        "related_terms",
    }
    assert client.get("/api/v1/glossary/top_k:explain?level=boss").status_code == 422
    assert client.get("/api/v1/glossary/no_such_term:explain").status_code == 404
    assert client.get("/api/v1/glossary/top_k").json()["data"] == base  # 기존 도움말은 그대로


def test_project_explanation_uses_observed_level(app):
    client = TestClient(app)
    pid = project(client)
    url = f"/api/v1/projects/{pid}/glossary/top_k:explain"
    assert client.get(url).json()["data"]["level_source"] == "default"  # 근거가 모자라면 짐작하지 않는다
    practice(app, pid, 1, [("정의", "d1", "right")] * 9 + [("정의", "d1", "wrong")])  # 0.9
    d = client.get(url).json()["data"]
    assert d["level"] == "expert" and d["level_source"] == "observed"
    assert client.get(url + "?level=beginner").json()["data"]["level_source"] == "asked"
