"""v6 교차 언어 진단을 v5 평가에 연결: 질문 언어 → 정답 근거 언어 방향별 지표.

- 방향별 n의 합 = 전체 n, 방향별 recall eligible 합 = 전체 eligible.
- 샘플 자료의 한국어 질문 → 영어 근거(q18)는 cross, 영어 질문 → 영어 근거(q17)는 same, 답 없는 문항은 근거 none.
- 감지 이름표(DETECTED)이며 번역·외부 호출은 0이다.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.application.language_breakdown import direction, evidence_language
from rag_studio.settings import Settings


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


def evaluated(client: TestClient, app) -> tuple[str, str, dict]:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=plsvc.guided_template(embedder="hash"))
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    r = client.post(f"/api/v1/projects/{pid}/evaluations", json={"dataset_id": did, "k": 5})
    assert r.status_code == 202, r.json()
    drain(app)
    eid = r.json()["data"]["evaluation_id"]
    return pid, eid, client.get(f"/api/v1/projects/{pid}/evaluations/{eid}").json()["data"]


def test_language_directions_sum_to_the_whole_evaluation(app):
    client = TestClient(app)
    pid, eid, summary = evaluated(client, app)
    r = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/breakdown?by=language")
    assert r.status_code == 200, r.json()
    data = r.json()["data"]
    assert data["labels"] == "DETECTED" and data["translation"] is False and data["external_calls"] == 0
    assert data["independent"] is False and data["language_rules_version"]
    groups = {(g["query_language"], g["evidence_language"]): g for g in data["groups"]}
    assert sum(g["n"] for g in data["groups"]) == data["n"] == summary["total"] == 20
    recall = summary["metrics"]["recall"]
    assert sum(g["metrics"]["recall"]["eligible"] for g in data["groups"]) == recall["eligible"]
    assert groups[("ko", "en")]["direction"] == "cross" and groups[("ko", "en")]["n"] == 1
    assert groups[("en", "en")]["direction"] == "same" and groups[("en", "en")]["n"] == 1
    assert groups[("ko", "none")]["direction"] == "undetermined" and groups[("ko", "none")]["n"] == 2
    assert groups[("ko", "ko")]["n"] == 16
    # 기존 유형별 표는 그대로다.
    by_type = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/breakdown").json()["data"]
    assert sum(t["n"] for t in by_type) == 20
    bad = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/breakdown?by=color")
    assert bad.status_code == 422


def test_language_breakdown_is_project_scoped(app):
    client = TestClient(app)
    pid, eid, _ = evaluated(client, app)
    other = client.post("/api/v1/projects", json={"name": "다른 프로젝트"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/evaluations/{eid}/breakdown?by=language").status_code == 404


def test_evidence_language_never_guesses():
    texts = {"r1": "직원은 매년 15일의 연차를 받는다.", "r2": "Employees pay 3,000 won per meal."}
    get = lambda rev: texts.get(rev, "")  # noqa: E731
    loc = lambda rev, end: {"revision_id": rev, "char_start": 0, "char_end": end}  # noqa: E731
    assert evidence_language([], get) == "none"
    assert evidence_language([loc("r1", 10)], get) == "ko"
    assert evidence_language([loc("r1", 10), loc("r2", 20)], get) == "mixed"
    assert evidence_language([loc("missing", 5)], lambda _: "") == "unknown"
    assert evidence_language([loc("r1", 999)], get) == "unknown"  # 범위가 원문을 넘으면 추측하지 않는다
    assert direction("ko", "en") == "cross" and direction("en", "en") == "same"
    assert direction("ko", "mixed") == "undetermined" and direction("unknown", "ko") == "undetermined"
