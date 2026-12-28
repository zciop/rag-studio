"""17 실패 분석: 관찰과 가설을 나누고, 재현·실험·근거 사슬을 같은 실행 ID로 잇는다. 외부 호출 0회."""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from rag_studio.app import create_app
from rag_studio.application import failure_case, jobs
from rag_studio.runtime import failure_case as fc
from rag_studio.settings import Settings
from rag_studio.storage.models_data import EvaluationRow


def facts(**kw: Any) -> fc.Facts:
    base: dict[str, Any] = {
        "question": "2025년 클라우드 매출은?",
        "answerable": True,
        "reference": "30억원",
        "answer": "20",
        "status": "answered",
        "gold_total": 1,
        "gold_retrieved": 1,
        "gold_supplied": 1,
        "gold_text": "클라우드 매출 20 30",
        "cited_gold": True,
    }
    return fc.Facts(**{**base, **kw})


def causes(f: fc.Facts) -> list[str]:
    return [h["cause"] for h in fc.hypothesize(f, fc.observe(f))]


def cell(value: str, column: str = "2025", **kw: Any) -> dict[str, Any]:
    return {"address": "C3", "row": "클라우드 매출", "column": column, "value": value, **kw}


@pytest.mark.parametrize(
    ("change", "first"),
    [
        ({"error": "TIMEOUT", "status": None}, "system_error"),
        ({"gold_in_snapshot": False}, "no_data"),
        ({"gold_retrieved": 0, "gold_supplied": 0, "cited_gold": False}, "retrieval_miss"),
        ({"gold_cells": [cell("20")]}, "structure_loss"),
        ({"answer": "3000", "table": {"operation": "lookup", "cells": [cell("3000")]}}, "period_unit"),
        ({"table": {"operation": "lookup", "cells": [cell("20", "2024")]}, "used_gold_cells": 1}, "period_unit"),
        ({"table": {"operation": "lookup", "cells": [cell("20")]}, "used_gold_cells": 0}, "row_column"),
        ({"table": {"operation": "sum", "cells": [cell("20")]}, "used_gold_cells": 1}, "calculation"),
        ({"answer": None, "status": "abstained", "uncomputed": "sum"}, "calculation"),
        (
            {
                "answer": None,
                "status": "abstained",
                "guard": {"kind": "unverified", "state": "UNKNOWN", "cells": [cell("30")]},
            },
            "over_abstain",
        ),
        ({"answer": None, "status": "abstained"}, "over_abstain"),
        ({}, "generation_error"),
        ({"answerable": False, "reference": None, "gold_total": 0}, "generation_error"),
    ],
)
def test_each_failure_kind_is_a_hypothesis_backed_by_observations(change: dict[str, Any], first: str):
    f = facts(**change)
    seen = fc.observe(f)
    found = fc.hypothesize(f, seen)
    assert found[0]["cause"] == first
    codes = {o.code for o in seen}
    assert all(h["supports"] and set(h["supports"]) <= codes for h in found), "근거 관찰이 없는 가설은 만들지 않는다"


def test_right_or_unjudgeable_cases_have_no_hypothesis():
    assert causes(facts(answer="30 (단위: 억원)")) == []
    assert causes(facts(answerable=False, reference=None, status="abstained", answer=None, gold_total=0)) == []
    unknown = facts(reference=None)
    assert fc.outcome(unknown) == "unknown" and causes(unknown) == []
    assert fc.outcome(facts(human=1.0)) == "right", "사람 평가가 글자 대조보다 앞선다"


def test_reference_numbers_from_the_question_do_not_count():
    assert fc.matches("30", "2025년 매출은 30억원", "2025년 매출은?") is True
    assert fc.matches("2025", "2025년 매출은 30억원", "2025년 매출은?") is False
    assert fc.matches("클라우드 부문입니다", "클라우드", "") is True
    assert fc.matches("답", None) is None


# ---------------------------------------------------------------- 앱 흐름

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
QUESTION = "2025년 서울 매출과 부산 매출의 합계는?"


@pytest.fixture
def app(tmp_path: Path, migrated_url: str) -> Iterator[Any]:
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.fixture
def client(app: Any) -> TestClient:
    return TestClient(app)


def sales(client: TestClient, app: Any) -> tuple[str, str, dict[str, Any]]:
    """표 계산을 끈 구성으로 합계 문항 하나를 평가한다. 문장만 옮겨 답하므로 틀린다."""

    def drain() -> None:
        jobs.run_pending(app.state.db, app.state.files)

    book = Workbook()
    for row in (["구분", "2024", "2025"], ["서울 매출", 120, 130], ["부산 매출", 70, 90]):
        book.worksheets[0].append(row)
    data = io.BytesIO()
    book.save(data)
    pid = client.post("/api/v1/projects", json={"name": "실패 분석"}).json()["data"]["id"]
    base = f"/api/v1/projects/{pid}"
    client.post(f"{base}/sources", files={"files": ("매출.xlsx", data.getvalue(), XLSX)})
    drain()
    client.post(f"{base}/snapshots", json={})
    drain()
    spec = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "idx", "type": "index.bm25", "params": {}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 5}},
            {"id": "ans", "type": "answer.extractive", "params": {}},
        ],
        "edges": [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
        "lanes": {"offline": ["src", "idx"], "online": ["q", "bm25", "ans"]},
    }
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    client.post(f"{base}/indexes", json={})
    drain()
    vid = client.post(f"{base}/pipelines/default/versions", json={"note": "기준"}).json()["data"]["id"]
    did = client.post(f"{base}/datasets", json={"name": "표"}).json()["data"]["id"]
    csv = f"question,answerable,type,gold_doc,gold_quote\n{QUESTION},true,table,매출.xlsx,서울 매출\n"
    client.post(f"{base}/datasets/{did}:import", json={"format": "csv", "text": csv})
    for c in client.get(f"{base}/datasets/{did}/cases").json()["data"]:
        body = {"review_status": "reviewed", "reference_answer": "220"}
        r = client.patch(f"{base}/cases/{c['id']}", json=body)
        assert r.is_success, r.text
    r = client.post(f"{base}/evaluations", json={"dataset_id": did, "version_id": vid, "mode": "answer", "k": 5})
    assert r.status_code == 202, r.text
    drain()
    eid = r.json()["data"]["evaluation_id"]
    return base, eid, client.get(f"{base}/evaluations/{eid}/cases").json()["data"][0]


def test_wrong_answer_is_analysed_reproduced_and_tested(client: TestClient, app: Any):
    base, eid, case = sales(client, app)
    url = f"{base}/evaluations/{eid}/cases/{case['id']}"
    first = client.get(f"{url}/analysis").json()["data"]
    assert first["outcome"] == "wrong" and first["run_id"] == case["run_id"]
    assert {o["code"] for o in first["observations"]} >= {"gold_retrieved", "answer_matches"}
    assert first["hypotheses"] and {h["state"] for h in first["hypotheses"]} == {"untested"}
    assert first["verifications"] == [] and first["confirmed_cause"] is None

    again = client.post(f"{url}:reproduce")
    assert again.status_code == 200, again.text
    got = again.json()["data"]
    assert got["same_answer"] is True and got["same_evidence"] is True and got["run_id"] != case["run_id"]

    cause = next(h for h in first["hypotheses"] if any(e["id"] == "table_calc" for e in h["experiments"]))
    option = next(e for e in cause["experiments"] if e["id"] == "table_calc")
    assert option["blocked"] is None and option["changes"][0]["to"] is True
    body = {"cause": cause["cause"], "experiment": "table_calc"}
    assert client.post(f"{url}:experiment", json=body).status_code == 422, "바뀌는 값을 승인하지 않았다"
    r = client.post(f"{url}:experiment", json={**body, "confirmed": True})
    assert r.status_code == 202, r.text
    jobs.run_pending(app.state.db, app.state.files)

    after = client.get(f"{url}/analysis").json()["data"]
    done = after["verifications"][0]
    assert done["verdict"] == "supported" and done["case"] == {"before": "wrong", "after": "right"}
    assert (done["improved"], done["regressed"]) == (1, 0)
    assert done["before"]["wrong_rate"] == 1.0 and done["after"]["accuracy"] == 1.0
    assert done["before"]["cost"] == 0 and done["after"]["latency_ms"]["p50"] is not None
    assert next(h for h in after["hypotheses"] if h["cause"] == cause["cause"])["state"] == "supported"
    assert after["confirmed_cause"] is None, "실험이 맞아도 원인 확정은 사람이 한다"
    assert client.get(f"{base}/evaluations/{eid}/failure-diagnosis").json()["data"]["latest_rerun"] is None

    whole = client.get(f"{base}/evaluations/{eid}/failure-breakdown").json()["data"]
    assert whole["outcomes"]["wrong"] == 1 and sum(c["count"] for c in whole["causes"].values()) == 1

    ok = client.post(f"{url}/diagnosis", json={"confirmed_cause": cause["cause"]})
    assert ok.status_code == 200, ok.text
    assert client.get(f"{base}/evaluations/{eid}").status_code == 200, "새 원인 이름도 리포트 집계에 들어간다"


def test_test_split_is_never_used_for_experiments(client: TestClient, app: Any):
    base, eid, case = sales(client, app)
    with app.state.db.session() as s:
        s.get(EvaluationRow, eid).split = "test"
    url = f"{base}/evaluations/{eid}/cases/{case['id']}"
    seen = client.get(f"{url}/analysis").json()["data"]
    assert seen["split"] == "test"
    options = [(h["cause"], e) for h in seen["hypotheses"] for e in h["experiments"]]
    assert options and all(e["blocked"] == "TEST_SPLIT" for _, e in options)
    cause, option = options[0]
    r = client.post(f"{url}:experiment", json={"cause": cause, "experiment": option["id"], "confirmed": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "EXPERIMENT_BLOCKED"


def test_evidence_chain_follows_one_run_from_source_to_claim(client: TestClient, app: Any):
    base, eid, case = sales(client, app)
    got = client.get(f"{base}/runs/{case['run_id']}/evidence").json()["data"]
    assert got["run_id"] == case["run_id"] and got["focus"] == "cited"
    assert got["case"] == {"evaluation_id": eid, "case_result_id": case["id"]}
    item = got["items"][0]
    assert item["source"]["name"] == "매출.xlsx" and item["source"]["current"] is True
    assert item["parse"]["status"] == "parsed" and item["structure"]["cells"] > 0
    assert item["retrieval"]["bm25:retrieve.bm25"] == 1 and item["context"] == 1
    assert got["claims"][0]["support"][0]["locator"]["revision_id"] == item["source"]["revision_id"]
    other = client.post("/api/v1/projects", json={"name": "other"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/runs/{case['run_id']}/evidence").status_code == 404


def test_every_experiment_changes_only_online_settings():
    spec = {
        "nodes": [
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 5}},
            {"id": "ans", "type": "answer.extractive", "params": {}},
        ]
    }
    names = {n for v in fc.EXPERIMENTS.values() for n in v}
    paths = {c["path"] for n in names for c in failure_case.changes_of(n, spec)}
    assert paths == {"answer.tables", "answer.evidence_k", "answer.max_sentences", "retrieve.k"}
