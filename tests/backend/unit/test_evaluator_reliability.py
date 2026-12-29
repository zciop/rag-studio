"""v6 D07 평가기 신뢰도: 자동 채점과 사람 판정의 일치도. 짝이 없으면 미측정, 일부(0.5)는 따로, 격리 404."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import evaluator_reliability as er
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.settings import Settings
from rag_studio.storage.models_data import CaseResultRow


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


def test_no_human_labels_is_unmeasured_not_zero(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    r = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/evaluator-reliability")
    assert r.status_code == 200, r.json()
    d = r.json()["data"]
    assert d["pairs"] == 0 and d["agreement"] is None and d["kappa"] is None and d["reliable"] is False
    assert d["no_human_verdict"] == d["total"] == 20 and d["external_calls"] == 0


def test_human_scores_against_auto_grades(app):
    client = TestClient(app)
    pid, eid = evaluated(client, app)
    cases = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/cases").json()["data"]
    with app.state.db.session() as s:
        rows = {r.id: r for r in s.query(CaseResultRow).filter(CaseResultRow.evaluation_id == eid)}
        auto = {crid: er.auto_verdict(r) for crid, r in rows.items()}
    judged = [c["id"] for c in cases if auto[c["id"]] is not None]
    assert len(judged) >= 6, auto
    # 사람: 처음 둘은 자동과 같게, 다음 하나는 반대로, 다음 하나는 0.5(일부)
    agree, flip, part = judged[:2], judged[2], judged[3]
    for crid in agree:
        client.put(
            f"/api/v1/projects/{pid}/evaluations/{eid}/cases/{crid}/human-score",
            json={"score": 1 if auto[crid] == "correct" else 0},
        )
    client.put(
        f"/api/v1/projects/{pid}/evaluations/{eid}/cases/{flip}/human-score",
        json={"score": 0 if auto[flip] == "correct" else 1},
    )
    client.put(f"/api/v1/projects/{pid}/evaluations/{eid}/cases/{part}/human-score", json={"score": 0.5})
    d = client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/evaluator-reliability").json()["data"]
    assert d["pairs"] == 3 and d["partial"] == 1 and d["agreement"] == round(2 / 3, 4)
    assert sum(sum(v.values()) for v in d["matrix"].values()) == 3
    assert d["reliable"] is False  # 짝 30개 미만
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/evaluations/{eid}/evaluator-reliability").status_code == 404
    assert client.get(f"/api/v1/projects/{pid}/evaluations/{eid}/evaluator-reliability?source=x").status_code == 422


def row(status: str | None, answerable: bool, grade: str | None, human: float | None) -> CaseResultRow:
    diag: dict[str, Any] = {"evaluated_input": {"answerable": answerable}, "answer_grade": grade}
    if human is not None:
        diag["human"] = {"score": human}
    return cast(CaseResultRow, SimpleNamespace(failed=False, answer_status=status, diagnosis=diag))


def test_kappa_and_error_rates_by_hand():
    rows = [row("answered", True, "right", 1)] * 20 + [row("answered", True, "wrong", 0)] * 8
    rows += [row("answered", True, "right", 0)] * 2 + [row("abstained", False, None, 1)] * 2
    d = er.report(rows)
    # 자동 맞음 22(사람 맞음 20·틀림 2), 자동 틀림 8(사람 틀림 8), 답 없는 문항 보류 2 → 자동 맞음·사람 맞음
    assert d["matrix"] == {"correct": {"correct": 22, "incorrect": 2}, "incorrect": {"correct": 0, "incorrect": 8}}
    assert d["pairs"] == 32 and d["agreement"] == round(30 / 32, 4)
    po, pa, ph = 30 / 32, 24 / 32, 22 / 32
    pe = pa * ph + (1 - pa) * (1 - ph)
    assert d["kappa"] == round((po - pe) / (1 - pe), 4)
    assert d["false_accept_rate"] == round(2 / 10, 4) and d["false_reject_rate"] == 0.0
    assert d["reliable"] is True
    assert er.report([row("answered", True, "mixed", 1)])["matrix"]["incorrect"]["correct"] == 1  # 값 섞임은 틀림
    assert er.kappa([(True, True), (True, True)]) is None  # 한쪽뿐이면 정의되지 않음
    assert er.auto_verdict(row("answered", True, None, None)) is None  # 견줄 정답 없음


# ---------------------------------------------------------------- D06 일반화(dev ↔ 잠근 test)


def test_generalization_pairs_dev_with_locked_test_only(app):
    client = TestClient(app)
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
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:split")
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").json()["data"]["frozen"]["id"]

    def run(**body) -> str:
        r = client.post(f"/api/v1/projects/{pid}/evaluations", json={"dataset_id": frozen, "version_id": vid, **body})
        assert r.status_code == 202, r.json()
        drain(app)
        return r.json()["data"]["evaluation_id"]

    dev, test = run(split="dev"), run(split="test", confirm_final=True)
    r = client.get(f"/api/v1/projects/{pid}/evaluations:generalization", params={"dev": dev, "test": test})
    assert r.status_code == 200, r.json()
    d = r.json()["data"]
    recall = next(m for m in d["metrics"] if m["metric"] == "recall")
    assert recall["dev"] is not None and recall["test"] is not None
    assert recall["gap"] == round(recall["dev"] - recall["test"], 4)
    assert (
        recall["small_sample"] is True and recall["overfit_risk"] is None
    )  # 예시 자료는 30문항 미만이라 판단하지 않는다
    assert d["external_calls"] == 0
    swapped = client.get(f"/api/v1/projects/{pid}/evaluations:generalization", params={"dev": test, "test": dev})
    assert swapped.status_code == 409 and "split" in swapped.json()["error"]["details"]["reasons"]
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert (
        client.get(
            f"/api/v1/projects/{other}/evaluations:generalization", params={"dev": dev, "test": test}
        ).status_code
        == 404
    )


def test_generalization_flags_large_gap_only_with_enough_cases(monkeypatch: pytest.MonkeyPatch):
    from rag_studio.application import generalization as g

    base = dict(target="v1", config_hash="h", snapshot_id="s", dataset_id="d", mode="answer", k=5, results={})
    evs = {
        "dev": SimpleNamespace(id="dev", split="dev", metrics=["recall", "mrr"], **base),
        "test": SimpleNamespace(id="test", split="test", metrics=["recall", "mrr"], **base),
    }
    vals = {
        "dev": {"recall": {"value": 0.9, "eligible": 40}, "mrr": {"value": 0.5, "eligible": 40}},
        "test": {"recall": {"value": 0.7, "eligible": 40}, "mrr": {"value": None, "eligible": 0}},
    }
    monkeypatch.setattr(g, "get_evaluation", lambda s, pid, eid: evs[eid])
    monkeypatch.setattr(g, "_values", lambda s, ev: vals[ev.id])
    d = g.report(cast(Any, None), "p", "dev", "test")
    by = {m["metric"]: m for m in d["metrics"]}
    assert by["recall"]["gap"] == 0.2 and by["recall"]["overfit_risk"] is True and d["overfit_risk"] is True
    assert by["mrr"]["gap"] is None and by["mrr"]["overfit_risk"] is None  # 미측정은 판단하지 않는다
