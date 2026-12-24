"""제품 계약(추가 전용 버전·지문 고정·실측 판정)과 기술·모델 목록(P0-01)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, inspect, select, update

from rag_studio.app import create_app
from rag_studio.application import capabilities, jobs, pipelines, project_archive
from rag_studio.runtime.nodes import REGISTRY
from rag_studio.settings import Settings
from rag_studio.storage.migrate import downgrade, upgrade
from rag_studio.storage.models_data import CaseResultRow, EvalCaseRow, EvaluationRow, Job, ProductContractRow

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def data(response):
    assert response.is_success, response.text
    return response.json()["data"]


def drain(app):
    jobs.run_pending(app.state.db, app.state.files)


def setup(client: TestClient, app) -> tuple[str, str, str]:
    """샘플 자료 + 추출형 답변 구성(적용) + 잠긴 평가셋."""
    pid = data(client.post("/api/v1/projects:sample"))["id"]
    base = f"/api/v1/projects/{pid}"
    drain(app)
    client.post(base + "/snapshots", json={})
    drain(app)
    spec = pipelines.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    data(client.put(base + "/pipelines/default/draft", json=spec))
    client.post(base + "/indexes", json={})
    drain(app)
    vid = data(client.post(base + "/pipelines/default/versions", json={}))["id"]
    data(client.post(base + f"/pipelines/default/versions/{vid}:activate"))
    did = data(client.post(base + "/datasets", json={"name": "공식"}))["id"]
    data(client.post(base + f"/datasets/{did}:import-sample"))
    for c in data(client.get(base + f"/datasets/{did}/cases")):
        client.patch(base + f"/cases/{c['id']}", json={"review_status": "reviewed"})
    data(client.post(base + f"/datasets/{did}:freeze"))
    return pid, data(client.get(base + "/snapshots"))[0]["id"], did


def body(sid: str | None, did: str | None, **over) -> dict:
    evaluation = {"dataset_id": did, "split": "dev", "mode": "answer", "k": 5} if did else None
    return {
        "base_seq": 0,
        "purpose": "직원이 사내 규정을 근거와 함께 확인한다",
        "users": "인사팀과 전 직원",
        "materials": "사내 규정 6개 문서",
        "snapshot_id": sid,
        "criteria": [
            {"metric": "citation_validity", "op": ">=", "target": 1},
            {"metric": "recall", "op": ">=", "target": 0.99999},
            {"metric": "latency_p95_ms", "op": "<=", "target": 600000},
        ],
        "evaluation": evaluation,
        **over,
    }


def run_eval(client: TestClient, app, pid: str, did: str, **over) -> str:
    payload = {"dataset_id": did, "split": "dev", "mode": "answer", "k": 5, **over}
    r = data(client.post(f"/api/v1/projects/{pid}/evaluations", json=payload))
    drain(app)
    return r["evaluation_id"]


def test_contract_versions_pins_and_measured_judgement(client: TestClient, app):
    pid, sid, did = setup(client, app)
    url = f"/api/v1/projects/{pid}/contract"
    assert data(client.get(url)) is None
    first = data(client.post(url, json=body(sid, did)))
    pin = first["content"]["evaluation"]["dataset"]
    assert first["seq"] == 1 and first["pins"] == {"valid": True, "problems": []}
    assert pin["cases"] == 20 and sum(pin["splits"].values()) == 20 and len(pin["digest"]) == 64
    # 평가를 실행하기 전에는 값을 지어내지 않는다
    assert first["judgement"]["evaluation_id"] is None
    assert first["judgement"]["counts"] == {"met": 0, "unmet": 0, "unmeasured": 3}

    # 조건이 다른 평가(k=3)는 계약 판정에 쓰지 않는다
    run_eval(client, app, pid, did, k=3)
    assert data(client.get(url))["judgement"]["evaluation_id"] is None
    eid = run_eval(client, app, pid, did)
    judged = data(client.get(url))["judgement"]
    report = data(client.get(f"/api/v1/projects/{pid}/evaluations/{eid}"))
    assert judged["evaluation_id"] == eid and judged["is_active_version"] is True
    for c in judged["criteria"][:2]:
        assert c["value"] == report["metrics"][c["metric"]]["value"]
        assert c["status"] == ("met" if c["value"] >= c["target"] else "unmet")
    assert judged["criteria"][2]["value"] == report["latency_ms"]["p95"]

    # 같은 내용은 버전을 늘리지 않고, 바뀐 내용은 새 버전이 된다. 이전 버전은 그대로 남는다
    assert data(client.post(url, json=body(sid, did, base_seq=1)))["seq"] == 1
    second = data(client.post(url, json=body(sid, did, base_seq=1, users="인사팀")))
    assert second["seq"] == 2
    history = data(client.get(url + "/versions"))
    assert [h["seq"] for h in history] == [2, 1]
    assert data(client.get(f"{url}/versions/{first['id']}"))["content"] == first["content"]
    stale = client.post(url, json=body(sid, did, base_seq=1, users="다른 창"))
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "CONTRACT_CHANGED")


def test_judgement_ignores_old_rules_cached_latency_and_metric_subsets(client: TestClient, app):
    pid, sid, did = setup(client, app)
    url = f"/api/v1/projects/{pid}/contract"
    data(client.post(url, json=body(sid, did)))
    old = run_eval(client, app, pid, did)
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, old)
        conditions = {k: v for k, v in ev.preflight["conditions"].items() if k != "answer_rules_version"}
        ev.preflight = {**ev.preflight, "conditions": conditions}
    assert data(client.get(url))["judgement"]["evaluation_id"] is None
    full = run_eval(client, app, pid, did)
    run_eval(client, app, pid, did, metrics=["recall"])
    run_eval(client, app, pid, did, execution_cache=True)
    judged = data(client.get(url))["judgement"]
    assert judged["evaluation_id"] == full and judged["counts"]["unmeasured"] == 0


def test_interrupted_evaluation_does_not_mix_answer_rules(client: TestClient, app):
    pid, _, did = setup(client, app)
    eid = run_eval(client, app, pid, did)
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, eid)
        ev.preflight = {**ev.preflight, "conditions": {**ev.preflight["conditions"], "answer_rules_version": "1"}}
        s.delete(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == eid)).first())
        job = s.get(Job, ev.job_id)
        job.status = "failed"
        jid = job.id
    assert client.post(f"/api/v1/jobs/{jid}:retry").is_success
    drain(app)
    with app.state.db.session() as s:
        assert "답변 규칙" in str(s.get(Job, s.get(EvaluationRow, eid).job_id).error)


def test_contract_detects_changed_official_cases(client: TestClient, app):
    pid, sid, did = setup(client, app)
    url = f"/api/v1/projects/{pid}/contract"
    data(client.post(url, json=body(sid, did)))
    run_eval(client, app, pid, did)
    with app.state.db.session() as s:
        case = s.scalars(select(EvalCaseRow).where(EvalCaseRow.dataset_id == did)).first()
        s.execute(update(EvalCaseRow).where(EvalCaseRow.id == case.id).values(seq=999))
    out = data(client.get(url))
    assert out["pins"] == {"valid": False, "problems": ["dataset"]}
    assert out["judgement"]["counts"]["unmeasured"] == 3


def test_contract_input_rules(client: TestClient, app):
    pid, sid, did = setup(client, app)
    url = f"/api/v1/projects/{pid}/contract"
    open_ds = next(d for d in data(client.get(f"/api/v1/projects/{pid}/datasets")) if not d["frozen"])["id"]

    def code(**over) -> str:
        r = client.post(url, json=body(over.pop("sid", sid), over.pop("did", did), **over))
        assert r.status_code == 422, r.text
        return r.json()["error"]["code"]

    crit = lambda **c: [{"metric": "recall", "op": ">=", "target": 0.5, **c}]  # noqa: E731
    assert code(did=open_ds) == "CONTRACT_DATASET_UNFROZEN"
    assert code(criteria=crit(metric="made_up")) == "VALIDATION_ERROR"
    assert code(criteria=crit(target=90)) == "VALIDATION_ERROR"
    assert code(criteria=crit() + crit()) == "VALIDATION_ERROR"
    assert code(purpose="  ") == "VALIDATION_ERROR"
    assert code(sid=None) == "VALIDATION_ERROR"
    retrieve = {"dataset_id": did, "split": "dev", "mode": "retrieve", "k": 5}
    assert code(criteria=crit(metric="citation_validity"), evaluation=retrieve) == "CONTRACT_METRIC_MODE"
    assert code(users="sk-" + "a1B2" * 12) == "CONTRACT_SECRET"
    assert data(client.get(url)) is None


def test_contract_is_isolated_by_project(client: TestClient, app):
    pid, sid, did = setup(client, app)
    row = data(client.post(f"/api/v1/projects/{pid}/contract", json=body(sid, did)))
    other = data(client.post("/api/v1/projects", json={"name": "다른 프로젝트"}))["id"]
    assert data(client.get(f"/api/v1/projects/{other}/contract")) is None
    assert client.get(f"/api/v1/projects/{other}/contract/versions/{row['id']}").status_code == 404
    assert client.post(f"/api/v1/projects/{other}/contract", json=body(sid, None)).status_code == 404
    assert client.get("/api/v1/projects/prj_missing/contract").status_code == 404


def test_contract_survives_backup_with_same_fingerprint(client: TestClient, app):
    pid, sid, did = setup(client, app)
    before = data(client.post(f"/api/v1/projects/{pid}/contract", json=body(sid, did)))
    eid = run_eval(client, app, pid, did)
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    after = data(client.get(f"/api/v1/projects/{new}/contract"))
    assert after["content_hash"] == before["content_hash"]
    assert after["pins"] == {"valid": True, "problems": []}
    assert after["content"]["snapshot"]["snapshot_id"] != sid
    assert after["judgement"]["evaluation_id"] not in (None, eid)


def test_backup_made_before_contracts_still_restores(client: TestClient, app):
    pid = data(client.post("/api/v1/projects", json={"name": "이전 백업"}))["id"]
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    old = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as z, zipfile.ZipFile(old, "w") as target:
        rows = json.loads(z.read("rows.json"))
        del rows["product_contracts"]
        encoded = project_archive.encode(rows)
        manifest = json.loads(z.read("manifest.json"))
        manifest["files"]["rows.json"] = project_archive.sha(encoded)
        del manifest["skipped"]
        for name in z.namelist():
            if name not in ("rows.json", "manifest.json"):
                target.writestr(name, z.read(name))
        target.writestr("rows.json", encoded)
        target.writestr("manifest.json", project_archive.encode(manifest))
    files = {"file": ("old.rsproj", old.getvalue())}
    new = data(client.post("/api/v1/projects:import", files=files))["project_id"]
    assert data(client.get(f"/api/v1/projects/{new}/contract")) is None


def test_migration_0022_keeps_existing_projects(db_url: str, tmp_path: Path):
    upgrade(db_url, "0021")
    from rag_studio.storage.db import Database, Project

    db = Database(db_url)
    try:
        assert not inspect(db.engine).has_table(ProductContractRow.__tablename__)
        with db.engine.begin() as c:
            c.execute(
                insert(Project).values(
                    id="prj_old",
                    name="기존",
                    modes=["build"],
                    language="ko",
                    budget_limit=0,
                    settings={},
                    is_sample=False,
                )
            )
        upgrade(db_url)
        with db.session() as s:
            s.add(ProductContractRow(id="pct_1", project_id="prj_old", seq=1, content={}, content_hash="0" * 64))
        downgrade(db_url, "0021")
        upgrade(db_url)
        with db.session() as s:
            assert s.scalars(select(Project.name).where(Project.id == "prj_old")).all() == ["기존"]
            assert s.scalars(select(ProductContractRow)).all() == []
    finally:
        db.engine.dispose()
        downgrade(db_url)


# ---------------------------------------------------------------- 기술·모델 목록


def test_capabilities_cover_every_node_with_real_evidence(client: TestClient):
    out = data(client.get("/api/v1/capabilities"))
    assert {t["id"] for t in out["techniques"]} == set(REGISTRY)
    for t in out["techniques"]:
        assert t["support"] in ("supported", "optional", "experimental") and t["license"]
        assert t["limits"]["ko"] and t["limits"]["en"]
        assert ("실험" in REGISTRY[t["id"]].label) == (t["support"] == "experimental") or t["id"] == "rerank.cross"
        texts = [(ROOT / e).read_text(encoding="utf-8") for e in t["evidence"]]
        assert texts and any(f'"{t["id"]}"' in x for x in texts), t["id"]
    assert not {x["id"] for x in out["not_supported"]} & set(REGISTRY)
    assert set(capabilities.catalog()["techniques"]) == set(REGISTRY)


def test_model_facts_separate_checked_state_from_unknown(client: TestClient):
    models = {m["id"]: m for m in data(client.get("/api/v1/capabilities"))["models"]}
    assert models["onnx.e5_small_q8"]["state"]["installed"] is False
    assert models["qwen2.5:3b"]["state"]["installed"] is None
    assert models["qwen2.5:3b"]["commercial_use"] is False
    assert models["nebius"]["support"] == "unverified"
    assert models["nebius"]["state"] == {"installed": None, "configured": False, "enabled": False}
    for m in models.values():
        assert m["license"] or m["commercial_use"] is None, m["id"]  # 라이선스를 모르면 사용 가능하다고 적지 않는다
        assert not (m["paid"] and m["support"] in ("supported", "optional"))
