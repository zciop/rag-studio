"""v6.1 수직 슬라이스: 실측 stage_timings · QUOTE VERIFIED · Reader Gate opt-in · Evidence DNA · 셀 근거 계약."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from rag_studio.adapters.parsers import parse as parse_source
from rag_studio.app import create_app
from rag_studio.application import evaluations, jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.runtime import answer_evidence, cell_evidence, engine, evidence_receipt, structured_xlsx
from rag_studio.runtime import generate as gen
from rag_studio.settings import Settings

EVIDENCE = [
    gen.EvidenceItem("c1", "직원은 매년 15일의 연차 유급휴가를 받는다. 신청은 하루 전까지 한다."),
    gen.EvidenceItem("c2", "출장비는 실비로 정산한다."),
]
TEXTS = {e.chunk_id: e.text for e in EVIDENCE}

# ---------------------------------------------------------------- 1. 단계별 실측 ms


def test_stage_timings_sums_engine_stages_and_marks_unmeasured_null():
    stages = [
        SimpleNamespace(name="q:query.input", latency_ms=0.5),
        SimpleNamespace(name="bm:retrieve.bm25", latency_ms=12.25),
        SimpleNamespace(name="de:retrieve.dense", latency_ms=8.5),
        SimpleNamespace(name="rr:rerank.lexical", latency_ms=3.0),
        SimpleNamespace(name="ans:answer.extractive", latency_ms=40.0),
    ]
    timings = evidence_receipt.stage_timings(stages, gate_ms=1.2346, verify_ms=None, format_ms=0.4)
    by = {t["key"]: t for t in timings}
    assert [t["key"] for t in timings] == list(evidence_receipt.TIMELINE_KEYS)
    assert by["retrieve"]["duration_ms"] == pytest.approx(0.5 + 12.25 + 8.5)
    assert by["retrieve"]["measured"] is True and by["retrieve"]["steps"] == 3
    assert by["rerank"]["duration_ms"] == 3.0
    assert by["gate"]["duration_ms"] == 1.235 and by["gate"]["source"] == "perf_counter"
    assert by["verify"] == {
        "key": "verify",
        "duration_ms": None,
        "measured": False,
        "source": "perf_counter",
        "steps": None,
    }
    assert by["format"]["duration_ms"] == 0.4
    assert evidence_receipt.timings_total(timings) == pytest.approx(0.5 + 12.25 + 8.5 + 3.0 + 1.235 + 0.4)


def test_stage_timings_without_rerank_are_null_not_zero():
    timings = evidence_receipt.stage_timings([SimpleNamespace(name="bm:retrieve.bm25", latency_ms=0.0)])
    by = {t["key"]: t for t in timings}
    assert by["retrieve"]["duration_ms"] == 0.0 and by["retrieve"]["measured"] is True
    assert by["rerank"]["duration_ms"] is None and by["rerank"]["measured"] is False  # 가짜 0 금지


# ---------------------------------------------------------------- 2. QUOTE VERIFIED


@pytest.mark.parametrize(
    ("chunk", "quote", "expected"),
    [
        ("직원은 매년 15일의 연차 유급휴가를 받는다.", "직원은 매년 15일의 연차 유급휴가를 받는다.", (0, 25)),
        ("직원은 매년  15일의\n연차 유급휴가를 받는다.", "매년 15일의 연차 유급휴가", (4, 20)),
        ("A B C", "X Y", None),
        ("abc", "", None),
    ],
)
def test_find_span_is_deterministic(chunk, quote, expected):
    span = evidence_receipt.find_span(chunk, quote)
    assert span == expected
    if span is not None:
        assert evidence_receipt.find_span(chunk, quote) == span  # 같은 입력 → 같은 출력


def test_verify_quotes_extractive_answer_is_verified_with_span():
    cits = [
        {"id": "c1", "chunk_id": "c1", "evidence_no": 1, "locator": {"page": 2}},
    ]
    q = evidence_receipt.verify_quotes(EVIDENCE[0].text, cits, TEXTS)
    assert q["quote_verified"] is True and q["verified"] == 1 and q["checked"] == 1
    entry = q["citations"][0]
    assert entry["quote_verified"] is True and entry["checked_sentences"] == 2 and entry["matched_sentences"] == 2
    span = entry["match_span"]
    assert span["chunk_id"] == "c1" and span["page"] == 2
    assert TEXTS["c1"][span["start"] : span["end"]] == entry["quote"]


def test_verify_quotes_llm_marker_and_paraphrase():
    cits = [{"id": "c1", "chunk_id": "c1", "evidence_no": 1, "locator": {"page": None}}]
    exact = evidence_receipt.verify_quotes("직원은 매년 15일의 연차 유급휴가를 받는다 [1].", cits, TEXTS)
    assert exact["quote_verified"] is True
    assert exact["citations"][0]["quote"] == "직원은 매년 15일의 연차 유급휴가를 받는다."
    paraphrase = evidence_receipt.verify_quotes("직원은 1년에 15일 쉰다 [1].", cits, TEXTS)
    assert paraphrase["quote_verified"] is False and paraphrase["unmatched_sentences"]
    wrong = evidence_receipt.verify_quotes("출장비는 실비로 정산한다 [1].", cits, TEXTS)  # 번호는 c1인데 내용은 c2
    assert wrong["quote_verified"] is False
    none = evidence_receipt.verify_quotes(None, cits, TEXTS)
    assert none["quote_verified"] is None and none["checked"] == 0


def test_verify_quotes_uses_support_members_for_parent_context():
    cits = [{"id": "c1", "chunk_id": "c1", "evidence_no": 1, "locator": {"page": None}}]
    texts = {"c1": "머리말", "m2": "직원은 매년 15일의 연차 유급휴가를 받는다."}
    q = evidence_receipt.verify_quotes(
        "직원은 매년 15일의 연차 유급휴가를 받는다.", cits, texts, support={"c1": ["c1", "m2"]}
    )
    assert q["quote_verified"] is True and q["citations"][0]["match_span"]["chunk_id"] == "m2"


# ---------------------------------------------------------------- 3. Reader Gate opt-in


def test_parse_gate_request_validates_options():
    assert evidence_receipt.parse_gate_request(None) is None
    assert evidence_receipt.parse_gate_request(False) is None
    assert evidence_receipt.parse_gate_request({"enabled": False}) is None
    on = evidence_receipt.parse_gate_request(True)
    assert on is not None
    assert on == {"language": "ko", "scores": None, "spans": None, "source": "none"}
    inj = evidence_receipt.parse_gate_request({"language": "en", "scores": [1, 2.5], "spans": [[0, 3], None]})
    assert inj is not None
    assert inj["language"] == "en" and inj["scores"] == [1.0, 2.5] and inj["source"] == "injected"
    with pytest.raises(ValueError, match="유한한 숫자"):
        evidence_receipt.parse_gate_request({"scores": ["high"]})
    with pytest.raises(ValueError, match="유한한 숫자"):
        evidence_receipt.parse_gate_request({"scores": [float("nan")]})
    with pytest.raises(ValueError, match="언어"):
        evidence_receipt.parse_gate_request({"language": "fr"})
    with pytest.raises(ValueError, match="spans"):
        evidence_receipt.parse_gate_request({"scores": [1.0], "spans": [[3, 1]]})
    with pytest.raises(ValueError, match="reader_gate"):
        evidence_receipt.parse_gate_request("on")


def test_reader_gate_without_scores_closes_with_reason():
    options = evidence_receipt.parse_gate_request(True)
    assert options is not None
    res, info = evidence_receipt.apply_reader_gate("연차는 며칠?", EVIDENCE, options)
    assert res.status == "abstained" and res.answer is None
    assert info["open"] is False and info["scored"] is False and "점수" in (info["reason"] or "")
    assert res.notes["kind"] == "reader_gate" and res.notes["reason"] == info["reason"]


def test_reader_gate_closed_below_threshold_and_open_above():
    policy = evidence_receipt.gate.policy_for("ko")
    question = "연차 휴가는 1년에 며칠인가요?"
    closed, info = evidence_receipt.apply_reader_gate(
        question,
        EVIDENCE,
        {"language": "ko", "scores": [policy.threshold - 0.5, 0.0], "spans": None, "source": "injected"},
    )
    assert closed.status == "abstained" and info["open"] is False
    assert info["reason"] == "독해 점수가 문턱보다 낮아 보류했어요" and closed.notes["reason"] == info["reason"]
    span_start = EVIDENCE[0].text.index("15일")
    opened, info2 = evidence_receipt.apply_reader_gate(
        question,
        EVIDENCE,
        {
            "language": "ko",
            "scores": [policy.threshold + 1.0, 0.0],
            "spans": [[span_start, span_start + 2], None],
            "source": "injected",
        },
    )
    assert opened.status == "answered" and info2["open"] is True and info2["best_index"] == 0
    assert "15일" in (opened.answer or "") and info2["reader_sentence"] is True
    assert opened.citations == ["c1"] and "c1" in opened.support


def test_reader_gate_scores_length_mismatch_is_value_error():
    with pytest.raises(ValueError, match="개수"):
        evidence_receipt.apply_reader_gate(
            "질문", EVIDENCE, {"language": "ko", "scores": [2.0], "spans": None, "source": "injected"}
        )


def test_gate_decision_only_for_llm_node():
    policy = evidence_receipt.gate.policy_for("en")
    is_open, info = evidence_receipt.gate_decision_only(
        {"language": "en", "scores": [policy.threshold, 1.0], "source": "injected"}, 2
    )
    assert is_open is True and info["open"] is True and info["score"] == policy.threshold  # 같으면 연다
    is_open2, info2 = evidence_receipt.gate_decision_only(
        {"language": "en", "scores": [policy.threshold - 1, 0.0], "source": "injected"}, 2
    )
    assert is_open2 is False and info2["reason"] == "독해 점수가 문턱보다 낮아 보류했어요"
    with pytest.raises(ValueError, match="개수"):
        evidence_receipt.gate_decision_only({"language": "en", "scores": [1.0], "source": "injected"}, 2)


# ---------------------------------------------------------------- 4. Evidence DNA


def test_build_evidence_dna_status_and_receipt_zero_cost():
    quote = {"quote_verified": True, "checked": 1, "verified": 1, "citations": []}
    cells = cell_evidence.summarize([])
    dna = evidence_receipt.build_evidence_dna(
        mode="answer",
        answer_status="answered",
        gate_info=None,
        quote=quote,
        cells=cells,
        abstain_reason=None,
        tokens_in=None,
        tokens_out=None,
        cost=None,
        llm_called=False,
        paid_call=False,
    )
    assert dna["status"] == "verified" and dna["quote_verified"] is True
    assert dna["gate"]["enabled"] is False and dna["human_review"]["required"] is False
    assert dna["tokens"] == {"input": 0, "output": 0, "measured": True, "llm_called": False}
    assert dna["cost"] == {"amount": 0.0, "measured": True, "paid_call": False}
    abst = evidence_receipt.build_evidence_dna(
        mode="answer",
        answer_status="abstained",
        gate_info=None,
        quote=evidence_receipt.verify_quotes(None, [], {}),
        cells=cells,
        abstain_reason="근거 부족",
        tokens_in=None,
        tokens_out=None,
        cost=None,
        llm_called=False,
        paid_call=False,
    )
    assert abst["status"] == "abstained" and abst["abstain_reason"] == "근거 부족"
    review = evidence_receipt.build_evidence_dna(
        mode="answer",
        answer_status="answered",
        gate_info=None,
        quote={"quote_verified": False, "checked": 1, "verified": 0, "citations": []},
        cells=cells,
        abstain_reason=None,
        tokens_in=50,
        tokens_out=9,
        cost=None,
        llm_called=True,
        paid_call=False,
    )
    assert review["status"] == "review_required" and review["human_review"] == {
        "required": True,
        "reasons": ["quote_unverified"],
    }
    assert review["tokens"]["input"] == 50 and review["cost"]["amount"] == 0.0 and review["cost"]["paid_call"] is False


# ---------------------------------------------------------------- 5. 셀 근거 계약·결정론 판정


def test_cell_evidence_judge_cell_rules():
    ok = cell_evidence.judge_cell(
        row=2, col=2, sheet="규정", value="120000", confidence=1.0, verified=True, field="금액"
    )
    assert ok["cell_ref"] == {"sheet": "규정", "row": 2, "col": 2, "address": "B2"}
    assert ok["needs_human_review"] is False and ok["usable_as_evidence"] is True and ok["reason"] is None
    low = cell_evidence.judge_cell(row=3, col=4, value="9", confidence=0.79, verified=True)
    assert (
        low["needs_human_review"] is True and low["usable_as_evidence"] is False and low["reason"] == "low_confidence"
    )
    missing = cell_evidence.judge_cell(row=3, col=4, value="9", confidence=None, verified=True)
    assert missing["reason"] == "no_confidence" and missing["needs_human_review"] is True
    unverified = cell_evidence.judge_cell(row=3, col=4, value="9", confidence=0.95, verified=False)
    assert unverified["reason"] == "unverified" and unverified["usable_as_evidence"] is False
    threshold = cell_evidence.judge_cell(row=1, col=1, value="x", confidence=0.8, verified=True)
    assert threshold["needs_human_review"] is False  # 0.8은 통과(미만만 보류)
    checked = cell_evidence.judge_cell(
        row=1, col=1, value="1,200", confidence=0.9, verified=False, source_text="합계 1200원"
    )
    assert checked["verified"] is True and checked["needs_human_review"] is False  # 같은 숫자가 원문에 있음
    with pytest.raises(ValueError, match="0~1"):
        cell_evidence.judge_cell(row=1, col=1, confidence=1.2, verified=True)
    with pytest.raises(ValueError, match="0~1"):
        cell_evidence.judge_cell(row=1, col=1, confidence=float("nan"), verified=True)


def test_cell_evidence_clips_long_header_and_value_instead_of_failing():
    """실제 공개 워크북(UCI Dry Bean)의 긴 머리글 글도 셀 계약 길이로 줄여 파싱을 깨지 않는다."""
    long_field = "Citation Request : " + "x" * 400
    ev = cell_evidence.judge_cell(row=1, col=1, value="v" * 5000, confidence=1.0, verified=True, field=long_field)
    assert len(ev["field"]) == 200 and ev["field"].endswith("…")
    assert len(ev["value"]) == 4000 and ev["value"].endswith("…")
    assert ev["needs_human_review"] is False


def test_cell_evidence_summarize_and_sanitize():
    cells = [
        cell_evidence.judge_cell(row=2, col=1, value="숙박", confidence=1.0, verified=True, used_in_answer=True),
        cell_evidence.judge_cell(row=2, col=2, value="60000", confidence=None, verified=False, used_in_answer=True),
    ]
    summary = cell_evidence.summarize(cells)
    assert summary["total"] == 2 and summary["verified"] == 1 and summary["needs_human_review"] == 1
    assert summary["unverified_used_in_answer"] == 0  # 보류 셀은 used_in_answer가 될 수 없다
    assert summary["review_items"][0]["address"] == "B2" and summary["review_items"][0]["reason"] == "unverified"
    text = "시트 규정 / 행 2 | A2 (품목): 숙박 | B2 (금액): 60000"
    parts = [{"part": "B2 (금액): 60000", "needs_human_review": True, "cell_ref": {"address": "B2"}}]
    assert (
        cell_evidence.sanitize_text(text, parts)
        == "시트 규정 / 행 2 | A2 (품목): 숙박 | B2 (금액): 검토 보류(사람 확인 필요)"
    )
    assert cell_evidence.sanitize_text(text, [{**parts[0], "needs_human_review": False}]) == text


def test_answer_evidence_collect_hides_review_cells_from_answer_evidence():
    cells = [{"part": "B2 (금액): 60000", "needs_human_review": True, "cell_ref": {"address": "B2"}}]
    meta = {"cells": cells}
    rec = engine.ChunkRecord(id="c1", text="시트 규정 / 행 2 | A2 (품목): 숙박 | B2 (금액): 60000", meta=meta)  # type: ignore[call-arg]
    art = SimpleNamespace(corpus={"c1": rec})
    cands = [SimpleNamespace(chunk_id="c1")]
    out = answer_evidence.collect(cands, art, [], 1)  # type: ignore[arg-type]
    assert "60000" not in out[0].text and "검토 보류" in out[0].text
    assert "60000" not in out[0].members[0][1]


def test_xlsx_parser_and_table_attach_cell_evidence():
    import io

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "규정"
    sheet.append(["품목", "금액", "수식"])
    sheet.append(["숙박", 120000, "=B2*2"])
    sheet.append(["식비", 30000, 3])
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    raw = buf.getvalue()
    parsed = parse_source("xlsx", raw)
    row2 = next(b for b in parsed.blocks if b.meta["row"] == 2)
    literal = next(c for c in row2.meta["cells"] if c["address"] == "B2")
    formula = next(c for c in row2.meta["cells"] if c["address"] == "C2")
    assert literal["confidence"] == 1.0 and literal["verified"] is True and literal["needs_human_review"] is False
    assert literal["cell_ref"]["row"] == 2 and literal["cell_ref"]["col"] == 2
    assert formula["verified"] is False and formula["needs_human_review"] is True and formula["confidence"] is None

    options = structured_xlsx.TableOptions.model_validate({"formulas": "cached"})
    listed = structured_xlsx.execute(
        raw, "규정", structured_xlsx.structured_csv.Query(operation="sum", column="금액"), options=options
    )
    kinds = {c["cell_ref"]["address"]: c for c in listed["cell_evidence"]}
    assert kinds["B2"]["confidence"] == 1.0 and kinds["B2"]["needs_human_review"] is False
    assert kinds["B3"]["needs_human_review"] is False and kinds["B3"]["verified"] is True
    assert listed["cell_evidence_summary"]["total"] == 2 and listed["cell_evidence_summary"]["needs_human_review"] == 0


def test_evaluations_evidence_receipt_aggregates_rows():
    rows = [
        SimpleNamespace(
            answer_status="answered",
            diagnosis={
                "evaluated_input": {"answerable": True},
                "evidence_dna": {
                    "status": "verified",
                    "quote_verified": True,
                    "gate": {"enabled": False, "open": None},
                    "cells": {"needs_human_review": 0, "unverified_used_in_answer": 0},
                    "human_review": {"required": False},
                    "tokens": {"input": 10, "output": 2},
                    "cost": {"amount": 0.0},
                },
            },
        ),
        SimpleNamespace(
            answer_status="abstained",
            diagnosis={
                "evaluated_input": {"answerable": False},
                "evidence_dna": {
                    "status": "abstained",
                    "quote_verified": None,
                    "gate": {"enabled": True, "open": False},
                    "cells": {"needs_human_review": 2, "unverified_used_in_answer": 0},
                    "human_review": {"required": False},
                    "tokens": {"input": 0, "output": 0},
                    "cost": {"amount": 0.0},
                },
            },
        ),
    ]
    out = evaluations.evidence_receipt(rows)  # type: ignore[arg-type]
    assert out["cases"] == 2 and out["status"] == {"verified": 1, "abstained": 1}
    assert out["quote"] == {"verified": 1, "unverified": 0, "not_checked": 1}
    assert out["gate"] == {"enabled": 1, "open": 0, "closed": 1}
    assert out["human_review"]["low_confidence_cells"] == 2
    assert out["traps"] == {"total": 1, "abstained": 1}
    assert out["tokens"] == {"input": 10, "output": 2} and out["cost"] == {"amount": 0.0}


# ---------------------------------------------------------------- 6. API 통합(실제 질의·평가 기록)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def _ready(client: TestClient, app) -> str:
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    docs = {
        "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 하루 전까지 신청한다.",
        "출장.md": "# 출장비\n출장비는 실비로 정산한다.",
    }
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", (n, t.encode())) for n, t in docs.items()])
    jobs.run_pending(app.state.db, app.state.files)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 200}})
    jobs.run_pending(app.state.db, app.state.files)
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    jobs.run_pending(app.state.db, app.state.files)
    return pid


def _q(client: TestClient, pid: str, question: str, **kw):
    return client.post(f"/api/v1/projects/{pid}/query", json={"question": question, **kw})


def test_query_returns_stage_timings_quote_verified_and_evidence_dna(client: TestClient, app):
    pid = _ready(client, app)
    r = _q(client, pid, "연차 휴가는 1년에 며칠인가요?").json()["data"]
    assert r["run"]["answer_status"] == "answered"
    timings = r["stage_timings"]
    assert [t["key"] for t in timings] == ["retrieve", "rerank", "gate", "verify", "format"]
    by = {t["key"]: t for t in timings}
    assert by["retrieve"]["measured"] is True and by["retrieve"]["duration_ms"] >= 0
    assert by["rerank"]["duration_ms"] is None and by["rerank"]["measured"] is False
    assert by["gate"]["duration_ms"] is None  # 기본 꺼짐 → 미측정
    assert by["verify"]["measured"] is True and by["verify"]["duration_ms"] >= 0
    assert by["format"]["measured"] is True and by["format"]["duration_ms"] >= 0
    qv = r["quote_verification"]
    assert r["quote_verified"] is True and qv["quote_verified"] is True
    entry = qv["citations"][0]
    span = entry["match_span"]
    loc = r["run"]["citations"][0]["locator"]
    text = client.get(
        f"/api/v1/projects/{pid}/sources/{loc['document_id']}/revisions/{loc['revision_id']}/text",
        params={"start": loc["char_start"], "end": loc["char_end"]},
    ).json()["data"]["text"]
    assert "15일" in text and entry["quote"] in r["run"]["answer"]
    assert span["chunk_id"] == r["run"]["citations"][0]["chunk_id"]
    assert text[span["start"] : span["end"]] == entry["quote"]  # match_span은 원문 청크 위치
    dna = r["evidence_dna"]
    assert dna["status"] == "verified" and dna["quote_verified"] is True
    assert dna["gate"]["enabled"] is False and dna["human_review"]["required"] is False
    assert dna["tokens"] == {"input": 0, "output": 0, "measured": True, "llm_called": False}
    assert dna["cost"] == {"amount": 0.0, "measured": True, "paid_call": False}
    assert dna["stage_total_ms"] == pytest.approx(sum(t["duration_ms"] for t in timings if t["measured"]))
    # 실행 기록(trace)에도 같은 영수증이 저장된다
    tr = client.get(f"/api/v1/projects/{pid}/traces/{r['run']['run_id']}").json()["data"]
    assert tr["stage_timings"] == timings and tr["evidence_dna"] == dna


def test_query_reader_gate_opt_in_closed_and_open(client: TestClient, app):
    pid = _ready(client, app)
    policy = evidence_receipt.gate.policy_for("ko")
    closed = _q(
        client,
        pid,
        "연차 휴가는 1년에 며칠인가요?",
        reader_gate={"enabled": True, "language": "ko", "scores": [policy.threshold - 1, 0.0]},
    ).json()["data"]
    assert closed["run"]["answer_status"] == "abstained" and closed["run"]["answer"] is None
    assert closed["evidence_dna"]["status"] == "abstained"
    assert closed["evidence_dna"]["gate"]["enabled"] is True and closed["evidence_dna"]["gate"]["open"] is False
    assert "문턱" in closed["evidence_dna"]["abstain_reason"]
    assert closed["stage_timings"][2]["measured"] is True and closed["stage_timings"][2]["key"] == "gate"
    assert closed["evidence_dna"]["tokens"]["input"] == 0 and closed["evidence_dna"]["cost"]["amount"] == 0.0

    opened = _q(
        client,
        pid,
        "연차 휴가는 1년에 며칠인가요?",
        reader_gate={"enabled": True, "language": "ko", "scores": [policy.threshold + 1, 0.0]},
    ).json()["data"]
    assert opened["run"]["answer_status"] == "answered" and "15일" in opened["run"]["answer"]
    assert opened["evidence_dna"]["gate"]["open"] is True and opened["evidence_dna"]["gate"]["best_index"] == 0
    assert opened["evidence_dna"]["gate"]["scored"] is True and opened["evidence_dna"]["gate"]["source"] == "injected"

    opened_span = _q(
        client,
        pid,
        "연차 휴가는 1년에 며칠인가요?",
        reader_gate={"enabled": True, "scores": [policy.threshold + 1, 0.0], "spans": [[0, 2], None]},
    ).json()["data"]
    assert opened_span["run"]["answer_status"] == "answered"
    assert opened_span["evidence_dna"]["gate"]["reader_sentence"] is True

    missing = _q(client, pid, "연차 휴가는 1년에 며칠인가요?", reader_gate=True).json()["data"]
    assert missing["run"]["answer_status"] == "abstained" and "점수" in missing["evidence_dna"]["abstain_reason"]

    bad = _q(client, pid, "연차 휴가는 1년에 며칠인가요?", reader_gate={"language": "xx"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"
    mismatch = _q(client, pid, "연차 휴가는 1년에 며칠인가요?", reader_gate={"scores": [1.0]})
    assert mismatch.status_code == 422


def test_query_retrieve_mode_has_unmeasured_answer_stages(client: TestClient, app):
    pid = _ready(client, app)
    r = _q(client, pid, "연차", mode="retrieve").json()["data"]
    by = {t["key"]: t for t in r["stage_timings"]}
    assert (
        by["retrieve"]["measured"] is True and by["verify"]["duration_ms"] is None and by["gate"]["duration_ms"] is None
    )
    assert r["quote_verified"] is None and r["evidence_dna"]["status"] == "retrieve_only"
    assert r["evidence_dna"]["tokens"]["input"] == 0


def test_dry_run_includes_stage_timings(client: TestClient, app):
    pid = _ready(client, app)
    draft = client.get(f"/api/v1/projects/{pid}/pipelines/default/draft").json()["data"]["spec"]
    out = client.post(
        f"/api/v1/projects/{pid}/pipelines/default:dry-run", json={"spec": draft, "question": "연차"}
    ).json()["data"]
    assert out["status"] == "ok"
    by = {t["key"]: t for t in out["stage_timings"]}
    assert by["retrieve"]["measured"] is True and by["format"]["duration_ms"] is None
    assert sum(1 for t in out["stage_timings"] if t["key"] == "gate" and t["measured"]) == 0
