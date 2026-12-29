"""v6 C05 문맥 줄이기·A08 효과 추정: 끝난 평가만 받고, 답변 품질·사람 시간은 재지 않았다고 표시하며, 격리 404."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import context_budget as cb
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.domain.schemas import Locator
from rag_studio.settings import Settings
from rag_studio.storage.models_data import CaseResultRow, EvaluationRow


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def evaluated(client: TestClient, app) -> tuple[str, str]:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    r = client.post(f"/api/v1/projects/{pid}/evaluations", json={"dataset_id": did, "mode": "answer", "k": 5})
    assert r.status_code == 202, r.json()
    drain(app)
    return pid, r.json()["data"]["evaluation_id"]


def loc(start: int, end: int, rev: str = "r1") -> Locator:
    return Locator(document_id="d1", revision_id=rev, char_start=start, char_end=end)


# ---------------------------------------------------------------- C05 문맥 줄이기


def test_pack_drops_overlap_keeps_first_and_budget():
    a, dup, b, c = loc(0, 100), loc(10, 100), loc(200, 300), loc(400, 500)
    assert cb.pack([a, dup, b, c], 1.0) == [a, b, c]  # 절반 넘게 겹친 후보만 뺀다
    assert cb.pack([a, b, c], 0.7) == [a, b]  # 300자의 70% = 210자 안에서 멈춘다
    assert cb.pack([loc(0, 500), b], 0.3) == [loc(0, 500)]  # 첫 후보는 예산을 넘어도 남긴다
    assert cb.pack([a, loc(0, 100, "r2")], 1.0) == [a, loc(0, 100, "r2")]  # 다른 리비전은 겹침이 아니다
    assert cb.pack([a, loc(60, 160)], 1.0) == [a, loc(60, 160)]  # 40자 겹침(40%)은 남긴다


def test_context_budget_report_on_finished_evaluation(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    full = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/context-budget?keep=1.0")
    assert full.status_code == 200, full.json()
    d = full.json()["data"]
    assert d["unit"] == "chars" and d["answer_quality"] == "NOT_MEASURED"
    assert d["cases"] + d["skipped"] == 20 and d["cases"] > 0
    assert d["verdict"] == "small_sample"  # 30문항 미만이면 판정하지 않는다
    assert d["packed_chars"] <= d["full_chars"] and d["reduction"] >= 0
    tight = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/context-budget?keep=0.3").json()["data"]
    assert tight["packed_chars"] < d["full_chars"] and tight["reduction"] > d["reduction"]
    assert tight["recall_drop"] == round(tight["full_recall"] - tight["packed_recall"], 4)
    assert tight["full_recall"] == d["full_recall"]  # 기준(전체 문맥)은 keep과 상관없다
    with app.state.db.session() as s:  # 저장하지 않는다
        assert s.get(EvaluationRow, eid).results is not None


def test_context_budget_rejects_bad_keep_unfinished_and_other_project(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    for bad in ("0.1", "1.5"):
        r = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/context-budget?keep={bad}")
        assert r.status_code == 422 and r.json()["error"]["code"] == "CONTEXT_KEEP_INVALID"
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/evaluations/{eid}/context-budget").status_code == 404
    with app.state.db.session() as s:
        s.get(EvaluationRow, eid).results = None
        s.commit()
    r = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/context-budget")
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONTEXT_EVAL_UNFINISHED"


# ---------------------------------------------------------------- A08 효과 추정


def test_impact_measured_only_without_manual_estimate(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    d = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/impact").json()["data"]
    assert d["estimate"] == {"state": "NOT_GIVEN"} and d["independent"] is False
    assert d["measured"]["cases"] + d["excluded"] == d["total_cases"] == 20
    assert d["measured"]["mean_seconds"] >= 0 and d["measured"]["p95_seconds"] >= d["measured"]["p50_seconds"]


def test_impact_estimate_is_labelled_and_excludes_failed(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    with app.state.db.session() as s:
        rows = list(s.query(CaseResultRow).filter(CaseResultRow.evaluation_id == eid).order_by(CaseResultRow.seq))
        for r in rows:
            r.latency_ms = 2000.0
        rows[0].failed, rows[1].latency_ms = True, None
        s.commit()
    d = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/impact?manual_minutes=5").json()["data"]
    assert d["excluded"] == 2 and d["measured"]["cases"] == 18 and d["measured"]["mean_seconds"] == 2.0
    assert d["estimate"] == {
        "state": "ESTIMATED",
        "manual_minutes": 5.0,
        "saved_seconds_per_question": 298.0,
        "saved_minutes_all": round(298 * 18 / 60, 1),
    }


def test_impact_without_any_timing_is_not_measured(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    with app.state.db.session() as s:
        for r in s.query(CaseResultRow).filter(CaseResultRow.evaluation_id == eid):
            r.latency_ms = None
        s.commit()
    d = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/impact?manual_minutes=3").json()["data"]
    assert d["measured"] is None and d["estimate"] == {"state": "NOT_MEASURED", "manual_minutes": 3.0}


def test_impact_rejects_bad_manual_and_other_project(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    for bad in ("0", "601", "-2"):
        r = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/impact?manual_minutes={bad}")
        assert r.status_code == 422 and r.json()["error"]["code"] == "IMPACT_MANUAL_INVALID"
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/evaluations/{eid}/impact").status_code == 404
