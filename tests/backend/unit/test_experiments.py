"""STEP 07 실험: 조건 고정(잠긴 평가셋·스냅샷) · 조건 불일치 차단 · 재실행 재현성 · 쌍 부트스트랩 비교 · Pareto · 승인 후 활성화·복원."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.application.experiments import paired_acceptance
from rag_studio.settings import Settings
from rag_studio.storage.models_data import EvaluationRow

pytestmark = pytest.mark.usefixtures("steady_clock")


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def save_version(client: TestClient, pid: str, spec: dict, note: str) -> str:
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    return client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={"note": note}).json()["data"]["id"]


def setup(client: TestClient, app) -> dict:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    base = plsvc.guided_template(embedder="hash")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=base)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    v1 = save_version(client, pid, base, "기본")
    narrow = copy.deepcopy(base)  # 검색 단계만 바꾼 후보(구축 레인 같음 → 같은 색인)
    for n in narrow["nodes"]:
        if n["id"] in ("bm25", "dense"):
            n["params"]["k"] = 2
        if n["id"] == "fuse":
            n["params"]["top"] = 2
    v2 = save_version(client, pid, narrow, "좁게")
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{v1}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    return {"pid": pid, "did": did, "v1": v1, "v2": v2, "base": base}


def test_experiment_end_to_end(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    r = client.post(f"/api/v1/projects/{pid}/experiments", json={"name": "검색 폭", "dataset_id": did})
    assert r.status_code == 409 and r.json()["error"]["code"] == "DATASET_NOT_FROZEN"  # 조건 고정: 잠긴 평가셋만
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    cases = client.get(f"/api/v1/projects/{pid}/datasets/{frozen}/cases").json()["data"]
    dev = [c for c in cases if c["review_status"] == "reviewed" and c["split"] == "dev"]
    eligible = sum(1 for c in dev if c["answerable"] and c["gold_locators"])
    assert 0 < eligible <= len(dev) < len(cases)
    exp = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "검색 폭", "dataset_id": frozen, "k": 3, "split": "dev"}
    ).json()["data"]
    eid = exp["id"]
    assert exp["fixed"]["dataset_version"] == 1 and exp["fixed"]["k"] == 3 and exp["primary_metric"] == "ndcg"
    base = f"/api/v1/projects/{pid}/experiments/{eid}"
    a = client.post(f"{base}/candidates", json={"version_id": x["v1"]}).json()["data"]
    b = client.post(f"{base}/candidates", json={"version_id": x["v2"]}).json()["data"]
    assert (a["label"], b["label"]) == ("A", "B")
    early = client.get(f"{base}/compare", params={"a": a["candidate_id"], "b": b["candidate_id"]})
    assert early.status_code == 409 and early.json()["error"]["code"] == "CANDIDATE_NOT_READY"
    dup = client.post(f"{base}/candidates", json={"version_id": x["v1"]})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "CANDIDATE_EXISTS"
    drain(app)

    sm = client.get(base).json()["data"]
    rows = {c["label"]: c for c in sm["candidates"]}
    assert exp["fixed"]["split"] == "dev"
    assert all(c["status"] == "succeeded" and c["executed"] == c["total"] == len(dev) for c in rows.values())
    assert rows["A"]["metrics"]["recall"]["eligible"] == eligible  # 실제 dev 문항 기준 분모
    result = client.get(f"/api/v1/projects/{pid}/evaluations/{rows['A']['evaluation_id']}/cases").json()["data"]
    assert {r["case_id"] for r in result} == {c["id"] for c in dev}  # test 문항 실행 0건
    assert sm["pareto"] and set(sm["pareto"]) <= {"A", "B"}

    # 재실행 재현성: 같은 조건으로 다시 실행하면 결정적 지표가 같다
    before = rows["A"]["metrics"]
    client.post(f"{base}/candidates/{a['candidate_id']}:rerun", json={})
    drain(app)
    again = {c["label"]: c for c in client.get(base).json()["data"]["candidates"]}
    assert again["A"]["runs"] == 2 and again["A"]["evaluation_id"] != rows["A"]["evaluation_id"]
    for m in ("recall", "hit", "precision", "mrr", "map", "ndcg"):
        assert again["A"]["metrics"][m]["value"] == before[m]["value"], m

    # 두 후보 차이에는 항상 95% 구간(seed 고정)
    cmp1 = client.get(f"{base}/compare", params={"a": again["A"]["id"], "b": again["B"]["id"]}).json()["data"]
    cmp2 = client.get(f"{base}/compare", params={"a": again["A"]["id"], "b": again["B"]["id"]}).json()["data"]
    assert cmp1 == cmp2
    assert cmp1["n"] == eligible and len(cmp1["ci95"]) == 2
    assert cmp1["ci95"][0] <= cmp1["diff"] <= cmp1["ci95"][1]
    assert sum(cmp1["counts"].values()) == eligible and cmp1["small_sample"] is True
    assert cmp1["verdict"]
    assert (
        client.get(
            f"{base}/compare", params={"a": a["candidate_id"], "b": b["candidate_id"], "metric": "x"}
        ).status_code
        == 422
    )

    # 승인 후에만 활성화, 이전 버전 즉시 복원
    nope = client.post(f"{base}/candidates/{b['candidate_id']}:activate", json={})
    assert nope.status_code == 409 and nope.json()["error"]["code"] == "CONFIRM_REQUIRED"
    act = client.post(f"{base}/candidates/{b['candidate_id']}:activate", json={"confirm": True}).json()["data"]
    assert act == {"active_version_id": x["v2"], "previous_version_id": x["v1"]}
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{act['previous_version_id']}:activate")
    assert client.get(base).json()["data"]["active_version_id"] == x["v1"]


def test_condition_mismatch_and_isolation(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    exp = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "e", "dataset_id": frozen, "split": "dev"}
    ).json()["data"]
    # 다른 스냅샷을 고정한 버전 → 조건 불일치로 거부
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 150}})
    drain(app)
    snaps = client.get(f"/api/v1/projects/{pid}/snapshots").json()["data"]
    other = next(s["id"] for s in snaps if s["id"] != exp["fixed"]["snapshot_id"])
    pinned = copy.deepcopy(x["base"])
    next(n for n in pinned["nodes"] if n["id"] == "src")["params"]["snapshot_id"] = other
    v3 = save_version(client, pid, pinned, "다른 스냅샷")
    r = client.post(f"/api/v1/projects/{pid}/experiments/{exp['id']}/candidates", json={"version_id": v3})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONDITION_MISMATCH"
    assert client.get(f"/api/v1/projects/{pid}/experiments/{exp['id']}").json()["data"]["candidates"] == []
    test_split = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "t", "dataset_id": frozen, "split": "test"}
    )
    assert test_split.json()["error"]["code"] == "FINAL_CONFIRM_REQUIRED"
    b = client.post("/api/v1/projects", json={"name": "B"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{b}/experiments/{exp['id']}").status_code == 404


def test_incomplete_candidates_cannot_be_compared_or_applied(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    exp = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "부분 실행", "dataset_id": frozen, "split": "dev"}
    )
    base = f"/api/v1/projects/{pid}/experiments/{exp.json()['data']['id']}"
    a = client.post(f"{base}/candidates", json={"version_id": x["v1"]}).json()["data"]
    b = client.post(f"{base}/candidates", json={"version_id": x["v2"]}).json()["data"]
    rows = client.get(base).json()["data"]["candidates"]
    b_job = next(c["job_id"] for c in rows if c["id"] == b["candidate_id"])
    assert client.post(f"/api/v1/jobs/{b_job}:cancel").is_success
    drain(app)
    cmp = client.get(f"{base}/compare", params={"a": a["candidate_id"], "b": b["candidate_id"]})
    assert cmp.status_code == 409 and cmp.json()["error"]["code"] == "CANDIDATE_INCOMPLETE"
    assert client.post(f"{base}/candidates/{b['candidate_id']}:activate", json={"confirm": True}).status_code == 409
    assert "B" not in client.get(base).json()["data"]["pareto"]


def test_candidates_scored_under_different_answer_rules_are_not_compared(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    exp = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "규칙", "dataset_id": frozen, "split": "dev"}
    )
    base = f"/api/v1/projects/{pid}/experiments/{exp.json()['data']['id']}"
    a, b = (client.post(f"{base}/candidates", json={"version_id": x[v]}).json()["data"] for v in ("v1", "v2"))
    drain(app)
    params = {"a": a["candidate_id"], "b": b["candidate_id"]}
    assert client.get(f"{base}/compare", params=params).is_success
    rows = client.get(base).json()["data"]
    assert rows["pareto"] and rows["mixed_answer_rules"] is None
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, rows["candidates"][0]["evaluation_id"])
        conditions = {**ev.preflight["conditions"], "answer_rules_version": "1"}
        ev.preflight = {**ev.preflight, "conditions": conditions}
    r = client.get(f"{base}/compare", params=params)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONDITION_MISMATCH"
    mixed = client.get(base).json()["data"]
    assert mixed["pareto"] == []
    assert mixed["mixed_answer_rules"] == [
        {"label": "A", "version": "1"},
        {"label": "B", "version": None},
    ]  # 검색만 잰 평가는 기록이 없다


def test_final_split_is_reserved_for_evaluation(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:split")
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    url = f"/api/v1/projects/{pid}/experiments"
    body = {"name": "최종 데이터 보호", "dataset_id": frozen}
    for extra in ({"split": "test", "confirm_final": True}, {}):
        r = client.post(url, json=body | extra)
        assert r.status_code == 409 and r.json()["error"]["code"] == "TEST_SPLIT_RESERVED"
    assert client.post(url, json=body | {"split": "dev"}).is_success


def test_acceptance_rejects_mean_gain_with_regression():
    policy = {"min_quality": 0.5, "max_regression_ratio": 0.0, "max_p95_ms": 50.0}
    baseline = {"q1": 0.8, "q2": 0.0}
    candidate = {"q1": 0.6, "q2": 1.0}
    result = paired_acceptance(policy, baseline, candidate, 10.0, 0)
    assert result["quality"] == 0.8 and result["worsened"] == 1
    assert result["passed"] is False
    assert paired_acceptance(policy | {"max_regression_ratio": 0.5}, baseline, candidate, 10.0, 0)["passed"]
    assert not paired_acceptance(policy, baseline, {"q2": 1.0}, 10.0, 0)["passed"]
    assert not paired_acceptance(policy, baseline, {"q1": 1.0, "q2": 1.0}, 51.0, 0)["passed"]
    assert not paired_acceptance(policy, baseline, {"q1": 1.0, "q2": 1.0}, 10.0, 1)["passed"]


def test_acceptance_blocks_candidate_activation(client: TestClient, app):
    x = setup(client, app)
    pid, did = x["pid"], x["did"]
    base = f"/api/v1/projects/{pid}"
    frozen = client.post(f"{base}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    body = {
        "name": "strict gate",
        "dataset_id": frozen,
        "split": "dev",
        "acceptance": {"min_quality": 1.0, "max_regression_ratio": 0.0, "max_p95_ms": 0.000001},
    }
    url = base + "/experiments"
    assert client.post(url, json=body | {"acceptance": {"min_quality": 1.1}}).status_code == 422
    experiment = client.post(url, json=body).json()["data"]
    url += f"/{experiment['id']}"
    a = client.post(f"{url}/candidates", json={"version_id": x["v1"]}).json()["data"]
    b = client.post(f"{url}/candidates", json={"version_id": x["v2"]}).json()["data"]
    drain(app)
    summary = client.get(url).json()["data"]
    assert summary["pareto"] == []
    assert all(not c["acceptance"]["passed"] for c in summary["candidates"])
    assert all(c["acceptance"]["baseline_id"] == a["evaluation_id"] for c in summary["candidates"])
    blocked = client.post(f"{url}/candidates/{b['candidate_id']}:activate", json={"confirm": True})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "ACCEPTANCE_BLOCKED"
    assert client.get(url).json()["data"]["active_version_id"] == x["v1"]
