"""실패 4태그 UI/API 배선: 평가 결과 → CaseObservation 어댑터 · 진단 API · 승인한 프리셋 재실행 · Before/After 영수증.

전부 로컬·무료(hash 임베딩, 추출형 답변) 경로라 유료 외부 호출은 0회다.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import failure_fix as ffsvc
from rag_studio.application import jobs
from rag_studio.runtime import failure_diagnose as fd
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


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def _row(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "case_id": "c1",
        "answer_status": "answered",
        "failed": False,
        "failure_reason": None,
        "cause": None,
        "values": {},
        "candidates": [],
        "diagnosis": {},
    }
    base.update(kw)
    return SimpleNamespace(**base)


def _loc(start: int, end: int, doc: str = "d1", rev: str = "r1") -> dict[str, Any]:
    return {"document_id": doc, "revision_id": rev, "page": None, "char_start": start, "char_end": end}


def _evaluated(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "question": "질문?",
        "answerable": True,
        "gold_locators": [_loc(0, 10)],
        "reference_answer": None,
        "qtype": "fact",
    }
    base.update(kw)
    return base


# ---------------------------------------------------------------- 어댑터(순수)


def test_adapter_maps_evaluation_outcome_to_four_tags():
    miss = ffsvc.observation_from_result(
        _row(
            candidates=[{"chunk_id": "c9", "rank": 1, "locator": _loc(50, 60)}],
            values={"recall": {"status": "scored", "value": 0.0}},
            cause="retrieval_miss",
        ),
        _case(),
        k=2,
    )
    assert miss.gold_ids == ["gold:0"] and miss.retrieved_ids == ["cand:c9"]
    assert fd.classify_case(miss).tag == "retrieval_miss"

    # 후보가 기대 근거와 1자 이상 겹치면 같은 gold ID로 매칭된다(Recall과 같은 규칙).
    hit_obs = ffsvc.observation_from_result(
        _row(
            candidates=[{"chunk_id": "c1", "rank": 1, "locator": _loc(2, 8)}],
            values={"recall": {"status": "scored", "value": 1.0}},
        ),
        _case(),
        k=2,
    )
    assert hit_obs.retrieved_ids == ["gold:0"]
    assert fd.classify_case(hit_obs).failed is False

    trap = ffsvc.observation_from_result(
        _row(answer_status="answered", values={"abstention_accuracy": {"status": "scored", "value": 0.0}}),
        _case(answerable=False, gold=[]),
        k=5,
    )
    assert trap.answerable is False and fd.classify_case(trap).tag == "unsupported_trap"

    table = ffsvc.observation_from_result(
        _row(
            answer_status="abstained",
            values={
                "recall": {"status": "scored", "value": 1.0},
                "abstention_accuracy": {"status": "scored", "value": 0.0},
            },
            candidates=[{"chunk_id": "c1", "rank": 1, "locator": _loc(1, 9)}],
            diagnosis={"evidence_dna": {"cells": {"total": 3, "needs_human_review": 1}}},
        ),
        _case(qtype="table"),
        k=5,
    )
    assert table.is_table is True and table.table_parse == "low_confidence"
    assert fd.classify_case(table).tag == "table_parse_broken"

    strict = ffsvc.observation_from_result(
        _row(
            answer_status="abstained",
            values={
                "recall": {"status": "scored", "value": 1.0},
                "abstention_accuracy": {"status": "scored", "value": 0.0},
            },
            candidates=[{"chunk_id": "c1", "rank": 1, "locator": _loc(1, 9)}],
            diagnosis={
                "evidence_dna": {
                    "gate": {"enabled": True, "scored": True, "open": False, "score": 0.71, "threshold": 1.026}
                }
            },
        ),
        _case(),
        k=5,
    )
    assert strict.gate_open is False and strict.gate_score == 0.71 and strict.gate_threshold == 1.026
    assert fd.classify_case(strict).tag == "threshold_too_strict"

    errored = ffsvc.observation_from_result(_row(failed=True, failure_reason="TIMEOUT"), _case(), k=5)
    diagnosis = fd.classify_case(errored)
    assert errored.answer_status == "error" and diagnosis.failed is True and diagnosis.tag is None


def _case(**kw: Any) -> Any:
    """evaluated_input 이 없는 예전 행에서 끌어올 문항 스냅샷."""
    evaluated = _evaluated(**{k: v for k, v in kw.items() if k != "gold"})
    if "gold" in kw:
        evaluated["gold_locators"] = kw["gold"]
    return SimpleNamespace(
        id="c1",
        question=evaluated["question"],
        answerable=evaluated["answerable"],
        gold_locators=evaluated["gold_locators"],
        reference_answer=None,
        qtype=evaluated["qtype"],
        group_id=None,
        split="dev",
        review_status="reviewed",
        seq=1,
    )


def test_unwired_preset_paths_are_reported_not_applied():
    spec = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {"tokenizer": "kiwi", "k1": 1.2, "b": 0.75}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 20}},
        ],
        "edges": [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"]],
        "lanes": {"offline": ["src", "bm25_idx"], "online": ["q", "bm25"]},
    }
    ok, nodes, blockers = ffsvc._applicability(spec, [{"path": "table_recovery.enabled", "to": True}])
    assert ok is False and nodes == [] and blockers == [{"code": "PRESET_NOT_WIRED", "path": "table_recovery.enabled"}]
    # Reader Gate는 이제 답변 노드의 설정이다. 답변 노드가 없으면 바꿀 단계가 없다고 알린다.
    ok, nodes, blockers = ffsvc._applicability(spec, [{"path": "reader_gate.enabled", "to": True}])
    assert ok is False and nodes == [] and blockers == [{"code": "NODE_MISSING", "path": "reader_gate.enabled"}]
    ok, nodes, blockers = ffsvc._applicability(spec, [{"path": "retrieve.k", "to": 40}])
    assert ok is True and nodes == ["bm25"] and blockers == []
    ok, nodes, blockers = ffsvc._applicability(spec, [{"path": "answer.evidence_k", "to": 10}])
    assert ok is False and blockers == [{"code": "NODE_MISSING", "path": "answer.evidence_k"}]
    ok, nodes, blockers = ffsvc._applicability(spec, [{"path": "retrieve.k", "to": 999}])
    assert ok is False and blockers == [{"code": "VALUE_OUT_OF_RANGE", "path": "retrieve.k"}]


# ---------------------------------------------------------------- API: 진단 → 재실행 → 영수증


def _setup_channel(client: TestClient, app) -> tuple[str, str, str]:
    """BM25 k=1 파이프라인 · 문서 2개 · 문항 1개. 정답 문서가 BM25 2위라 top-2 평가에서 검색 누락이 난다."""
    pid = client.post("/api/v1/projects", json={"name": "실패 4태그 E2E"}).json()["data"]["id"]
    docs = {
        "오답.md": "연차 휴가 연차 휴가 연차 휴가 안내문.",
        "휴가.md": "직원은 매년 15일의 연차 유급휴가를 받는다.",
    }
    for name, text in docs.items():
        r = client.post(
            f"/api/v1/projects/{pid}/sources",
            files={"files": (name, text.encode(), "text/markdown")},
        )
        assert r.is_success, r.text
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 200}})
    drain(app)
    spec = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {"tokenizer": "kiwi", "k1": 1.2, "b": 0.75}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 1}},
            {"id": "ans", "type": "answer.extractive", "params": {"evidence_k": 5}},
        ],
        "edges": [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
        "lanes": {"offline": ["src", "bm25_idx"], "online": ["q", "bm25", "ans"]},
    }
    r = client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    assert r.is_success, r.text
    r = client.post(f"/api/v1/projects/{pid}/indexes", json={})
    assert r.is_success, r.text
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={"note": "기준 k=1"}).json()["data"][
        "id"
    ]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    # 문항 1개만 정확히 넣기 위해 직접 생성한다(기대 근거는 원문 위치로 지정).
    cases = client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]
    assert cases == []
    csv = (
        "question,answerable,type,gold_doc,gold_quote\n"
        "연차 휴가 일수는?,true,fact,휴가.md,직원은 매년 15일의 연차 유급휴가를 받는다.\n"
    )
    imp = client.post(f"/api/v1/projects/{pid}/datasets/{did}:import", json={"format": "csv", "text": csv}).json()[
        "data"
    ]
    assert imp["added"] == 1, imp
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    return pid, did, vid


def _run_eval(client: TestClient, app, pid: str, **body: Any) -> dict[str, Any]:
    r = client.post(f"/api/v1/projects/{pid}/evaluations", json=body)
    assert r.status_code == 202, r.text
    eid = r.json()["data"]["evaluation_id"]
    drain(app)
    return client.get(f"/api/v1/projects/{pid}/evaluations/{eid}").json()["data"]


def test_table_recovery_fills_formulas_without_saved_results(client: TestClient, app):
    """결과가 저장되지 않은 수식 칸은 보류된다. 다시 읽기는 미리 보여 주고, 승인하면 새 자료 버전에서만 채운다."""
    import io

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.worksheets[0]
    for row in (
        ["구분", "1월", "2월", "합계"],
        ["서울 매출", 120, 130, "=B2+C2"],
        ["부산 매출", 70, 90, "=VLOOKUP(1,A1:B2,2)"],
    ):
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    pid = client.post("/api/v1/projects", json={"name": "표 다시 읽기"}).json()["data"]["id"]
    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    client.post(f"/api/v1/projects/{pid}/sources", files={"files": ("매출.xlsx", out.getvalue(), mime)})
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    spec = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 5}},
            {"id": "ans", "type": "answer.extractive", "params": {}},
        ],
        "edges": [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
        "lanes": {"offline": ["src", "bm25_idx"], "online": ["q", "bm25", "ans"]},
    }
    assert client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec).is_success
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    version = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={"note": "표"}).json()["data"]
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "표"}).json()["data"]["id"]
    csv = "question,answerable,type,gold_doc,gold_quote\n서울 매출 합계는?,true,table,매출.xlsx,서울 매출\n"
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import", json={"format": "csv", "text": csv})
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    ev = _run_eval(
        client, app, pid, dataset_id=did, version_id=version["id"], mode="answer", k=5, metrics=["abstention_accuracy"]
    )
    diag = client.get(f"/api/v1/projects/{pid}/evaluations/{ev['id']}/failure-diagnosis").json()["data"]
    assert diag["counts"]["table_parse_broken"] == 1, diag["cases"]

    url = f"/api/v1/projects/{pid}/evaluations/{ev['id']}/table-recovery"
    before = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    seen = client.post(url, json={}).json()["data"]
    (doc,) = seen["documents"]
    assert (doc["held"], doc["filled"]) == (2, 1) and seen["job_ids"] == []  # VLOOKUP은 계산하지 못해 그대로 보류
    assert doc["cells"][0]["address"].endswith("!D2") and "250 (직접 계산한 수식 결과)" in doc["cells"][0]["after"]
    assert client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0] == before  # 미리보기는 바꾸지 않는다

    assert len(client.post(url, json={"confirmed": True}).json()["data"]["job_ids"]) == 1
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    r = client.post(f"/api/v1/projects/{pid}/query", json={"question": "서울 매출 합계는?", "mode": "answer"}).json()
    assert r["data"]["run"]["answer_status"] == "answered" and "250" in r["data"]["run"]["answer"]
    assert r["data"]["evidence_dna"]["cells"]["unverified_used_in_answer"] == 0
    again = client.post(url, json={"confirmed": True})
    assert again.status_code == 400 and again.json()["error"]["code"] == "TABLE_RECOVERY_EMPTY"


def test_failure_fix_api_diagnose_rerun_and_receipt(client: TestClient, app):
    pid, did, vid = _setup_channel(client, app)
    before = _run_eval(client, app, pid, dataset_id=did, version_id=vid, mode="retrieve", k=2, metrics=["recall"])
    assert before["executed"] == before["total"] == 1, before
    assert before["metrics"]["recall"]["value"] == 0.0
    base = f"/api/v1/projects/{pid}/evaluations/{before['id']}"

    diag = client.get(f"{base}/failure-diagnosis").json()["data"]
    assert diag["total"] == 1 and diag["failed"] == 1
    assert diag["counts"]["retrieval_miss"] == 1
    assert diag["counts"]["table_parse_broken"] == 0
    assert diag["current_params"]["retrieve.k"] == 1
    assert diag["current_params"]["answer.evidence_k"] == 5
    item = next(x for x in diag["fix_plan"] if x["tag"] == "retrieval_miss")
    assert item["count"] == 1 and item["applicable"] is True
    assert item["target_nodes"] == ["bm25", "ans"]
    changes = {c["path"]: c for c in item["preset"]["changes"]}
    assert changes["retrieve.k"] == {"path": "retrieve.k", "from": 1, "from_known": True, "to": 11}
    assert changes["answer.evidence_k"] == {"path": "answer.evidence_k", "from": 5, "from_known": True, "to": 10}
    assert diag["latest_rerun"] is None

    # 승인 표시가 없으면 실행하지 않는다.
    r = client.post(f"{base}/failure-fix", json={"tag": "retrieval_miss"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "CONFIRM_REQUIRED"
    # 이 평가에 없는 태그는 거부한다.
    r = client.post(f"{base}/failure-fix", json={"tag": "unsupported_trap", "confirmed": True})
    assert r.status_code == 422

    r = client.post(f"{base}/failure-fix", json={"tag": "retrieval_miss", "confirmed": True})
    assert r.status_code == 202, r.text
    started = r.json()["data"]
    assert started["source_evaluation_id"] == before["id"] and started["version_seq"] == 2
    assert started["changes"] == item["preset"]["changes"]
    # 원래 활성 버전은 그대로다(새 버전은 비활성 후보).
    draft = client.get(f"/api/v1/projects/{pid}/pipelines/default/draft").json()["data"]
    assert draft["active_version_id"] == vid
    # 같은 평가의 재실행이 진행 중이면 중복 실행을 막는다.
    r2 = client.post(f"{base}/failure-fix", json={"tag": "retrieval_miss", "confirmed": True})
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "FIX_RERUN_IN_PROGRESS"
    drain(app)

    after_id = started["evaluation_id"]
    after = client.get(f"/api/v1/projects/{pid}/evaluations/{after_id}").json()["data"]
    assert after["executed"] == after["total"] == 1
    assert after["metrics"]["recall"]["value"] == 1.0
    assert after["conditions"]["k"] == 2 and after["conditions"]["dataset_id"] == did
    assert after["conditions"]["metrics"] == ["recall"] and after["conditions"]["mode"] == "retrieve"
    # 새 버전의 파라미터: bm25.k 1→11, ans.evidence_k 5→10
    new_v = client.get(f"/api/v1/projects/{pid}/pipelines/default/versions").json()["data"]
    created = next(v for v in new_v if v["id"] == started["version_id"])
    params = {n["id"]: n["params"] for n in created["spec"]["nodes"]}
    assert params["bm25"]["k"] == 11 and params["ans"]["evidence_k"] == 10
    assert params["bm25_idx"] == {"tokenizer": "kiwi", "k1": 1.2, "b": 0.75}

    rc = client.get(f"{base}/failure-receipt", params={"after": after_id})
    assert rc.status_code == 200, rc.text
    data = rc.json()["data"]
    rec = data["receipt"]
    assert rec["schema_version"] == "failure-diagnose-lite-receipt-v1"
    assert rec["same_question_set"] is True and rec["total"] == 1
    assert rec["before"] == {"run_id": before["id"], "passed": 0, "failed": 1}
    assert rec["after"] == {"run_id": after_id, "passed": 1, "failed": 0}
    assert rec["improved"] == 1 and rec["regressed"] == 0 and rec["net_delta"] == 1
    assert rec["tags"]["retrieval_miss"]["before"] == 1
    assert rec["tags"]["retrieval_miss"]["after"] == 0
    assert rec["tags"]["retrieval_miss"]["resolved"] == 1
    assert data["fix"]["tag"] == "retrieval_miss"
    assert data["before"]["counts"]["retrieval_miss"] == 1 and data["after"]["counts"]["retrieval_miss"] == 0

    # 원래 평가의 진단은 이제 완료된 최근 재실행을 가리킨다.
    diag2 = client.get(f"{base}/failure-diagnosis").json()["data"]
    assert diag2["latest_rerun"]["evaluation_id"] == after_id
    assert diag2["latest_rerun"]["status"] == "completed"


def test_receipt_rejects_unfinished_or_self(client: TestClient, app):
    pid, did, vid = _setup_channel(client, app)
    ev = _run_eval(client, app, pid, dataset_id=did, version_id=vid, mode="retrieve", k=2, metrics=["recall"])
    base = f"/api/v1/projects/{pid}/evaluations/{ev['id']}"
    r = client.get(f"{base}/failure-receipt", params={"after": ev["id"]})
    assert r.status_code == 422
    r = client.get(f"{base}/failure-receipt", params={"after": "eval_missing"})
    assert r.status_code == 404


def test_diagnosis_adapter_matches_runtime_classifier_on_real_rows(client: TestClient, app):
    """실제 평가 행에서 만든 CaseObservation을 runtime.diagnose_run에 넣어 결과가 결정론적인지 확인."""
    pid, did, vid = _setup_channel(client, app)
    ev = _run_eval(client, app, pid, dataset_id=did, version_id=vid, mode="retrieve", k=2, metrics=["recall"])
    base = f"/api/v1/projects/{pid}/evaluations/{ev['id']}"
    a = client.get(f"{base}/failure-diagnosis").json()["data"]
    b = client.get(f"{base}/failure-diagnosis").json()["data"]
    for key in ("counts", "total", "passed", "failed", "cases", "fix_plan", "current_params"):
        assert a[key] == b[key]
    assert a["cases"][0]["tag"] == "retrieval_miss"
