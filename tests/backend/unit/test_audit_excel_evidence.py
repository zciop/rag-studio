"""2026-12-26 점검 회귀 시험: 엑셀 원문 누출(C1) · 수식 값 사라짐(C2) · 셀 찾기 속도 · 인용 표시 과장(1-4).

점검 때 63d93fd에서 재현한 상황을 그대로 옮겼다. 수식 결과는 Excel이 파일에 남기는 <v> 값을 직접 넣어 만든다.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.adapters.parsers import parse as parse_source
from rag_studio.app import create_app
from rag_studio.application import exports as xsvc
from rag_studio.application import failure_fix, jobs, pipelines, snapshots
from rag_studio.domain.evidence import CellEvidence
from rag_studio.runtime import cell_evidence, evidence_receipt
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ExportRow

from .test_xlsx_engine import sheet_of, with_cache


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def workbook(rows: list[list[Any]], cached: dict[str, str]) -> bytes:
    book, _ = sheet_of(rows)
    out = io.BytesIO()
    book.save(out)
    return with_cache(out.getvalue(), cached)


ROWS: list[list[Any]] = [["구분", "매출"], ["서울", 100], ["부산", 120], ["합계", "=SUM(B2:B3)"]]


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def ready(client: TestClient, app, raw: bytes, *, version: bool = False) -> str:
    spec = pipelines.guided_template(embedder="hash")
    if not version:
        spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
        spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
        spec["lanes"]["online"].append("ans")
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("매출.xlsx", raw))])
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 200}})
    drain(app)
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    if version:
        vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
        client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    return pid


def query(client: TestClient, pid: str, question: str) -> dict[str, Any]:
    return client.post(f"/api/v1/projects/{pid}/query", json={"question": question}).json()["data"]


# ---------------------------------------------------------------- C1. 원문 제외 내보내기


def built(client: TestClient, app, raw: bytes) -> tuple[str, Path, dict[str, Any]]:
    pid = ready(client, app, raw, version=True)
    xid = client.post(f"/api/v1/projects/{pid}/exports", json={"verify": False}).json()["data"]["export_id"]
    drain(app)
    with app.state.db.session() as s:
        root = xsvc.package_dir(app.state.files, s.get(ExportRow, xid))
    return xid, root, client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"]


def test_index_only_export_has_no_excel_cell_text(client: TestClient, app):
    raw = workbook([["이름", "연봉"], ["홍길동", 7300], ["김철수", 8800]], {})
    _, root, x = built(client, app, raw)
    assert x["status"] == "built", x["verification"]
    corpus = json.loads((root / "index" / "corpus.json").read_text(encoding="utf-8"))
    assert corpus and all(c["text"] == "" for c in corpus)
    dumped = json.dumps(corpus, ensure_ascii=False)
    for secret in ("홍길동", "7300", "연봉", "B2"):
        assert secret not in dumped, secret
    assert all(set(c["meta"]) <= xsvc.INDEX_ONLY_META for c in corpus)
    assert all(c["meta"]["char_end"] > c["meta"]["char_start"] for c in corpus)  # 인용 위치는 남는다


@pytest.mark.parametrize("leak", ["cell", "meta"])
def test_scan_catches_leaked_cells_and_unknown_meta(client: TestClient, app, leak: str):
    raw = workbook([["이름", "연봉"], ["홍길동", 7300]], {})
    xid, root, _ = built(client, app, raw)
    if leak == "cell":
        (root / "notes.txt").write_text("B2 (연봉): 7300", encoding="utf-8")  # 15자보다 짧아 문장 검사로는 못 찾는다
    else:
        path = root / "index" / "corpus.json"
        corpus = json.loads(path.read_text(encoding="utf-8"))
        corpus[0]["meta"]["title"] = "새로 생긴 메타"
        path.write_text(json.dumps(corpus, ensure_ascii=False), encoding="utf-8")
    with app.state.db.session() as s:
        found = {r["key"]: r for r in xsvc.scan_package(s, app.state.files, root, s.get(ExportRow, xid))}
    assert found["raw_text"]["status"] == "fail", found["raw_text"]


# ---------------------------------------------------------------- C2. 수식 셀


def cells_of(raw: bytes) -> dict[str, dict[str, Any]]:
    return {c["address"]: c for b in parse_source("xlsx", raw).blocks for c in b.meta["cells"]}


def test_formula_cells_are_judged_by_what_is_known():
    rows = [*ROWS, ["평균", "=AVERAGE(B2:B3)"], ["틀림", "=B2+1"], ["없음", "=B2*2"], ["외부", "=[1]다른!A1"]]
    cells = cells_of(workbook(rows, {"B4": "220", "B5": "110", "B6": "999", "B8": "5"}))
    assert cells["B2"]["value_basis"] == "literal" and cells["B2"]["verified"] is True
    # 다시 계산해 같았던 수식만 검증됨
    assert cells["B4"]["value_basis"] == "recalculated" and cells["B4"]["verified"] is True
    # 저장된 값이 다시 계산한 값과 다르거나, 결과가 없거나, 다른 파일을 가리키면 쓰지 않는다
    for ref in ("B6", "B7", "B8"):
        assert cells[ref]["needs_human_review"] is True and cells[ref]["usable_as_evidence"] is False, ref


def test_stored_formula_is_used_but_never_called_verified():
    # 지원하지 않는 함수라 다시 계산할 수 없지만 Excel이 저장한 값은 파일에 적혀 있다
    cell = cells_of(workbook([["구분", "매출"], ["서울", 100], ["보정", '=IF(B2>1,"x",2)']], {"B3": "77"}))["B3"]
    assert cell["value_basis"] == "stored_formula" and cell["usable_as_evidence"] is True
    assert cell["verified"] is False and cell["confidence"] is None and cell["needs_human_review"] is False
    with pytest.raises(ValueError, match="검증됨"):
        CellEvidence.model_validate(
            {
                "cell_ref": {"row": 1, "col": 1, "address": "A1"},
                "verified": True,
                "usable_as_evidence": True,
                "value_basis": "stored_formula",
            }
        )


def test_total_question_answers_with_the_stored_formula_value(client: TestClient, app):
    pid = ready(client, app, workbook(ROWS, {"B4": "220"}))
    r = query(client, pid, "합계 매출은 얼마인가요?")
    assert r["run"]["answer_status"] == "answered"
    assert "220 (저장된 수식 결과)" in r["run"]["answer"] and "검토 보류" not in r["run"]["answer"]
    assert r["evidence_dna"]["human_review"]["required"] is False


def test_question_about_a_withheld_cell_abstains(client: TestClient, app):
    pid = ready(client, app, workbook(ROWS, {"B4": "999"}))  # 저장된 합계가 실제 합과 다르다
    r = query(client, pid, "합계 매출은 얼마인가요?")
    assert r["run"]["answer_status"] == "abstained" and r["run"]["answer"] is None
    assert "B4 (매출)" in r["evidence_dna"]["abstain_reason"]
    assert r["evidence_dna"]["cells"]["review_in_answer"] == 1
    ok = query(client, pid, "서울 매출은 얼마인가요?")
    assert ok["run"]["answer_status"] == "answered" and "100" in ok["run"]["answer"]


def test_row_with_another_visible_answer_is_kept():
    row = "시트 매출 / 행 4 | A4 (구분): 합계 | B4 (매출): 검토 보류(사람 확인 필요) | C4 (담당자): 김하나"
    asked = {"합계", "매출", "담당자"}
    assert cell_evidence.withheld_answer(row, lambda text: any(w in text for w in asked)) == []
    assert cell_evidence.withheld_answer(row, lambda text: "합계" in text or "매출" in text) == [("B4", "매출")]


def test_indexes_built_before_the_fix_read_stored_results():
    old = {
        "address": "B4",
        "type": "f",
        "needs_human_review": True,
        "usable_as_evidence": False,
        "reason": "unverified",
        "part": "B4 (매출): 220 (저장된 수식 결과)",
    }
    assert cell_evidence.current_contract(old)["usable_as_evidence"] is True
    missing = old | {"part": "B4 (매출): 수식 계산값 미검증"}
    assert cell_evidence.current_contract(missing) == missing


def test_used_in_answer_counts_only_cells_shown_in_the_answer(client: TestClient, app):
    pid = ready(client, app, workbook([["구분", "매출"], ["서울", 100], ["부산", 120], ["대구", 130]], {}))
    r = query(client, pid, "서울 매출은 얼마인가요?")
    cells = r["evidence_dna"]["cells"]
    shown = r["run"]["answer"].count("): ")
    assert cells["used_in_answer"] == shown < cells["total"]


def test_formula_cells_alone_do_not_mean_a_broken_table():
    def row(cells: dict[str, int]) -> Any:
        return SimpleNamespace(diagnosis={"evidence_dna": {"cells": cells}})

    assert failure_fix._table_parse_of(row({"total": 9, "needs_human_review": 2, "review_in_answer": 0})) == "ok"
    broken = row({"total": 9, "needs_human_review": 2, "review_in_answer": 1})
    assert failure_fix._table_parse_of(broken) == "low_confidence"


# ---------------------------------------------------------------- 셀이 많은 엑셀


def test_cells_reach_every_overlapping_chunk_without_scanning_all_pairs(client: TestClient, app, monkeypatch):
    rows: list[list[Any]] = [["번호", "금액"], *([i, i * 7] for i in range(1, 400))]
    pid = ready(client, app, workbook(rows, {}))
    with app.state.db.session() as s:
        snap = snapshots.latest_regular(s, pid)
        assert snap is not None
        records = pipelines.corpus_of(s, snap, app.state.files)
        blocks = snapshots.read_blocks(app.state.files, pid, snap.revision_ids[0])
        for rec in records:
            want = {c["address"] for b in blocks for c in b["meta"]["cells"] if f"{c['part']}" in rec.text}
            assert want <= {c["address"] for c in rec.meta["cells"]}
        # 셀 5만 개 규모: 점검 때 2.4초(10만 개 9.8초)로 제곱으로 늘던 구간이다
        big = [
            {
                "locator": {"char_start": i * 10, "char_end": i * 10 + 9},
                "meta": {"cells": [{"address": f"A{i + 1}", "part": "x"}] * 10},
            }
            for i in range(20_000)
        ]
        monkeypatch.setattr(snapshots, "read_blocks", lambda *_: big)
        started = time.perf_counter()
        pipelines.corpus_of(s, snap, app.state.files)
        assert time.perf_counter() - started < 2


# ---------------------------------------------------------------- 1-4. 인용 표시

CITE = [{"id": "c1", "chunk_id": "c1", "evidence_no": 1, "locator": {"page": None}}]
TEXT = {"c1": "직원은 매년 15일의 연차 유급휴가를 받는다."}


def dna(quote: dict[str, Any]) -> dict[str, Any]:
    return evidence_receipt.build_evidence_dna(
        mode="answer",
        answer_status="answered",
        gate_info=None,
        quote=quote,
        cells=cell_evidence.summarize([]),
        abstain_reason=None,
        tokens_in=1,
        tokens_out=1,
        cost=None,
        llm_called=True,
        paid_call=False,
    )


def test_paraphrased_llm_answer_is_not_called_wrong():
    q = evidence_receipt.verify_quotes("연차는 1년에 15일이에요 [1].", CITE, TEXT, generated=True)
    assert q["quote_verified"] is False and q["quote_state"] == "paraphrased"  # 글자는 다르다
    out = dna(q)
    assert out["status"] == "unverified" and out["human_review"]["required"] is False
    assert out["notices"] == ["meaning_unchecked"]
    wrong = evidence_receipt.verify_quotes("연차는 해마다 25일이에요 [1].", CITE, TEXT, generated=True)
    assert wrong["quote_state"] == "numbers_missing" and dna(wrong)["human_review"]["required"] is True
    copied = evidence_receipt.verify_quotes("없는 문장이다.", CITE, TEXT)
    assert copied["quote_state"] == "mismatch" and dna(copied)["status"] == "review_required"


def test_text_read_by_a_vision_model_is_not_verified_against_the_original():
    q = evidence_receipt.verify_quotes(TEXT["c1"], CITE, TEXT, machine_read={"c1"})
    assert q["quote_state"] == "exact" and q["machine_read"] is True
    out = dna(q)
    assert out["status"] == "review_required" and out["human_review"]["reasons"] == ["machine_read_source"]


def test_machine_read_mark_reaches_the_chunk(client: TestClient, app, monkeypatch):
    pid = ready(client, app, workbook(ROWS, {"B4": "220"}))
    with app.state.db.session() as s:
        snap = snapshots.latest_regular(s, pid)
        assert snap is not None
        blocks = snapshots.read_blocks(app.state.files, pid, snap.revision_ids[0])
        read = [{**b, "meta": {"source": "nebius_nemotron_vl", "verified": False}} for b in blocks]
        monkeypatch.setattr(snapshots, "read_blocks", lambda *_: read)
        records = pipelines.corpus_of(s, snap, app.state.files)
    assert records and all(r.meta["machine_read"] == "nebius_nemotron_vl" for r in records)
