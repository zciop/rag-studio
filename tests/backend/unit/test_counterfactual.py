"""v6 D04 반사실 실험: 같은 질문 개입 전후 전이 · 음성 대조군 · 교란 변수 기록 · 짝 불일치 거부 · 프로젝트 격리."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.settings import Settings
from rag_studio.storage.models_data import CaseResultRow, EvaluationRow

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
    narrow = copy.deepcopy(base)  # 개입: 검색 폭만 줄인다(구축 레인 같음 → 같은 색인)
    for n in narrow["nodes"]:
        if n["id"] in ("bm25", "dense"):
            n["params"]["k"] = 1
        if n["id"] == "fuse":
            n["params"]["top"] = 1
    v2 = save_version(client, pid, narrow, "좁게")
    same = save_version(client, pid, base, "기본과 같은 설정")  # 다른 버전, 같은 구성
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{v1}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]
    exp = client.post(
        f"/api/v1/projects/{pid}/experiments", json={"name": "반사실", "dataset_id": frozen, "split": "dev"}
    ).json()["data"]
    url = f"/api/v1/projects/{pid}/experiments/{exp['id']}"
    return {"pid": pid, "v1": v1, "v2": v2, "same": same, "url": url}


def add(client: TestClient, url: str, version_id: str) -> dict:
    r = client.post(f"{url}/candidates", json={"version_id": version_id})
    assert r.status_code == 202, r.text
    return r.json()["data"]


def test_report_needs_negative_control_before_it_counts(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    a = add(client, url, x["v1"])
    b = add(client, url, x["v2"])
    early = client.get(f"{url}/counterfactual")
    assert early.status_code == 409 and early.json()["error"]["code"] == "CANDIDATE_NOT_READY"
    drain(app)

    r = client.get(f"{url}/counterfactual")
    assert r.status_code == 200, r.text
    rep = r.json()["data"]
    assert rep["baseline"]["candidate_id"] == a["candidate_id"]
    assert rep["candidate"]["candidate_id"] == b["candidate_id"]
    p = rep["paired"]
    cases = client.get(f"/api/v1/projects/{x['pid']}/evaluations/{a['evaluation_id']}/cases").json()["data"]
    assert p["n"] == len(cases) > 0
    assert sum(p["transitions"].values()) == p["n"] == len(p["cases"])
    assert p["flipped"] == p["transitions"]["pass_fail"] + p["transitions"]["fail_pass"]
    assert p["pass_rate"]["delta"] == pytest.approx(
        (p["transitions"]["fail_pass"] - p["transitions"]["pass_fail"]) / p["n"]
    )
    # 검색 폭을 1로 줄인 개입은 실제로 결과를 바꾼다(전이 또는 점수 변화가 있다)
    assert p["metric"]["name"] == "ndcg" and p["metric"]["n"] > 0
    assert p["flipped"] > 0 or p["metric"]["changed_cases"] > 0
    assert p["metric"]["delta"] == pytest.approx(p["metric"]["candidate"] - p["metric"]["baseline"])
    # 대조군이 없으면 근거·적용 가능으로 표시하지 않는다
    assert rep["negative_control"] == {"run": False, "status": "missing", "arm": None}
    assert rep["verdict"]["evidence"] is False and rep["verdict"]["adoptable"] is False
    assert any("음성 대조군" in reason for reason in rep["verdict"]["reasons"])

    # 교란 변수: 개입(구성)만 다르고 고정 조건은 같다. 바뀐 파라미터가 개입 변수로 남는다
    conf = rep["confounders"]
    fields = {f["field"]: f for f in conf["fields"]}
    assert fields["config_hash"]["status"] == "differs" and fields["config_hash"]["role"] == "intervention"
    for name in ("snapshot_id", "case_set", "case_input_sha256", "k", "metric_def_version", "seed", "code_sha256"):
        assert fields[name]["status"] == "same", name
    assert fields["index_id"]["status"] == "same"  # 구축 레인이 같아 같은 색인
    assert conf["confounders"] == [] and conf["unknown"] == []
    assert conf["intervention"]["config_same"] is False
    assert {"bm25.params.k", "dense.params.k", "fuse.params.top"} <= set(conf["intervention"]["variables"])

    # 음성 대조군: 기준 A를 그대로 다시 실행 → 전이 0, 점수 차이 0
    client.post(f"{url}/candidates/{a['candidate_id']}:rerun", json={})
    drain(app)
    rep = client.get(f"{url}/counterfactual").json()["data"]
    nc = rep["negative_control"]
    assert nc["run"] is True and nc["status"] == "passed" and nc["arm"]["kind"] == "rerun"
    assert nc["flipped"] == 0 and nc["changed_cases"] == 0 and nc["metric_delta"] == 0
    assert nc["transitions"]["pass_fail"] == nc["transitions"]["fail_pass"] == 0
    assert sum(nc["transitions"].values()) == p["n"]
    assert nc["confounders"]["confounders"] == [] and nc["confounders"]["intervention"]["variables"] == []
    assert rep["verdict"]["controlled"] is True
    # 대조군이 깨끗해도 95% 구간이 0을 포함하면 근거로 세지 않는다(표본 작음 경고도 함께)
    significant = p["metric"]["significant"]
    assert rep["verdict"]["evidence"] is significant and rep["verdict"]["adoptable"] is significant
    assert rep["verdict"]["reasons"] == ([] if significant else [rep["verdict"]["reasons"][0]])
    assert significant or "차이를 확인하지 못했어요" in rep["verdict"]["reasons"][0]
    assert rep["verdict"]["warnings"] == (["표본이 작아요(채점 문항 30개 미만)"] if p["metric"]["small_sample"] else [])
    # 개입 쪽 보고는 대조군이 생겨도 같다(같은 평가 행을 다시 읽을 뿐)
    assert rep["paired"] == p
    # 기준 A는 그대로: 활성 버전은 바뀌지 않는다
    assert client.get(url).json()["data"]["active_version_id"] == x["v1"]


def test_same_config_version_is_a_negative_control(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    add(client, url, x["v1"])
    b = add(client, url, x["v2"])
    c = add(client, url, x["same"])
    drain(app)
    # 구성이 같은 후보를 개입으로 고르면 거부한다
    r = client.get(f"{url}/counterfactual", params={"candidate": c["candidate_id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "INTERVENTION_IS_CONTROL"
    # 구성이 다른 후보를 대조군으로 고르면 거부한다
    r = client.get(f"{url}/counterfactual", params={"control": b["candidate_id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "NOT_A_NEGATIVE_CONTROL"
    rep = client.get(f"{url}/counterfactual", params={"control": c["candidate_id"]}).json()["data"]
    nc = rep["negative_control"]
    assert nc["run"] is True and nc["arm"]["kind"] == "same_config_version"
    assert nc["status"] == "passed" and nc["flipped"] == 0 and nc["metric_delta"] == 0
    assert rep["candidate"]["candidate_id"] == b["candidate_id"]  # 개입 팔은 구성이 다른 B
    assert rep["verdict"]["controlled"] is True


def test_negative_control_that_moves_marks_report_not_evidence(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    a = add(client, url, x["v1"])
    add(client, url, x["v2"])
    drain(app)
    client.post(f"{url}/candidates/{a['candidate_id']}:rerun", json={})
    drain(app)
    rep = client.get(f"{url}/counterfactual").json()["data"]
    rerun_eval = rep["negative_control"]["arm"]["evaluation_id"]
    with app.state.db.session() as s:  # 대조군 실행에서 문항 하나의 결과가 바뀐 상황(측정 잡음)
        row = s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == rerun_eval)).first()
        assert row is not None
        row.failed = not row.failed
        values = dict(row.values)
        values["ndcg"] = {**values["ndcg"], "status": "failed", "value": 0.0} if not row.failed else values["ndcg"]
        row.values = values
        # 기록된 조건도 하나 달라졌다(예: 앱 코드가 바뀐 뒤 실행)
        ev = s.get(EvaluationRow, rerun_eval)
        assert ev is not None
        ev.preflight = {**ev.preflight, "reproduction": {**ev.preflight["reproduction"], "code_sha256": "other"}}
    rep = client.get(f"{url}/counterfactual").json()["data"]
    nc = rep["negative_control"]
    assert nc["run"] is True and nc["status"] == "failed" and nc["flipped"] == 1
    assert "code_sha256" in nc["confounders"]["confounders"]
    assert rep["verdict"]["controlled"] is False and rep["verdict"]["evidence"] is False
    reasons = rep["verdict"]["reasons"]
    assert any("음성 대조군에서도 결과가 바뀌었어요" in r for r in reasons)
    assert any("음성 대조군의 조건이 기준과 달라요: code_sha256" in r for r in reasons)


def test_unknown_conditions_are_not_guessed(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    add(client, url, x["v1"])
    b = add(client, url, x["v2"])
    drain(app)
    with app.state.db.session() as s:  # 옛 평가처럼 재현 기록이 없는 후보
        ev = s.get(EvaluationRow, b["evaluation_id"])
        assert ev is not None
        ev.preflight = {k: v for k, v in ev.preflight.items() if k != "reproduction"}
    rep = client.get(f"{url}/counterfactual").json()["data"]
    fields = {f["field"]: f for f in rep["confounders"]["fields"]}
    for name in ("seed", "code_sha256", "models", "environment_sha256"):
        assert fields[name]["status"] == "unknown" and fields[name]["candidate"] is None, name
        assert fields[name]["confounder"] is False
    assert set(rep["confounders"]["unknown"]) >= {"seed", "code_sha256", "models"}
    assert rep["verdict"]["controlled"] is False and rep["verdict"]["evidence"] is False
    assert any("기록이 없어 같은지 알 수 없는 조건" in r for r in rep["verdict"]["reasons"])


def test_mismatched_case_sets_or_snapshot_are_refused(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    add(client, url, x["v1"])
    b = add(client, url, x["v2"])
    drain(app)
    assert client.get(f"{url}/counterfactual").status_code == 200
    with app.state.db.session() as s:  # 후보가 문항 하나를 빼고 잰 경우
        ev = s.get(EvaluationRow, b["evaluation_id"])
        assert ev is not None
        dropped = ev.case_ids[-1]
        ev.case_ids = ev.case_ids[:-1]
        row = s.scalars(
            select(CaseResultRow).where(CaseResultRow.evaluation_id == ev.id, CaseResultRow.case_id == dropped)
        ).one()
        s.delete(row)
    r = client.get(f"{url}/counterfactual")
    assert r.status_code == 409 and r.json()["error"]["code"] == "COUNTERFACTUAL_UNPAIRED"
    assert "문항 집합이 달라요" in r.json()["error"]["details"]["reasons"]

    y = setup(client, app)
    add(client, y["url"], y["v1"])
    b2 = add(client, y["url"], y["v2"])
    drain(app)
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, b2["evaluation_id"])
        assert ev is not None
        ev.snapshot_id = "snap_other"
    r = client.get(f"{y['url']}/counterfactual")
    assert r.status_code == 409 and r.json()["error"]["code"] == "COUNTERFACTUAL_UNPAIRED"
    assert r.json()["error"]["details"]["reasons"] == ["스냅샷이 달라요"]


def test_requires_intervention_arm_and_is_project_scoped(client: TestClient, app):
    x = setup(client, app)
    url = x["url"]
    r = client.get(f"{url}/counterfactual")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_BASELINE"
    a = add(client, url, x["v1"])
    drain(app)
    r = client.get(f"{url}/counterfactual")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_INTERVENTION_ARM"
    assert client.get(f"{url}/counterfactual", params={"candidate": "cand_nope"}).status_code == 404
    assert client.get(f"{url}/counterfactual", params={"metric": "x"}).status_code == 422
    r = client.get(f"{url}/counterfactual", params={"candidate": a["candidate_id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INTERVENTION_IS_BASELINE"
    add(client, url, x["v2"])
    drain(app)
    assert client.get(f"{url}/counterfactual").status_code == 200
    r = client.get(f"{url}/counterfactual", params={"control": a["candidate_id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "CONTROL_IS_BASELINE"
    other = client.post("/api/v1/projects", json={"name": "B"}).json()["data"]["id"]
    leak = url.replace(f"/projects/{x['pid']}/", f"/projects/{other}/") + "/counterfactual"
    assert client.get(leak).status_code == 404
