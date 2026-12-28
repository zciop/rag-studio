"""P3-01 공통 숫자 근거 정책: VERIFIED만 확정, REVIEW·CONFLICT·REJECTED·UNKNOWN은 답에 쓰지 않는다.

표와 숫자는 모두 합성이다. 여기서 나온 비율은 실제 모델 성능이 아니다. 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import query as query_svc
from rag_studio.runtime import answering, period_guard, table_answer, vl_table
from rag_studio.runtime import generate as gen
from rag_studio.runtime.answer_evidence import evidence_text
from rag_studio.runtime.engine import ChunkRecord
from rag_studio.settings import Settings

from .test_generation import Recorder, ollama_reply, spec_with
from .test_table_answer import corpus as sheet_corpus

HEADER = [["구분", "2024", "2025"]]
ROWS = [["매출", "200", "300"], ["영업이익", "20", "30"]]
TEXT = "(단위: 억원)\n구분 2024 2025\n매출 200 300\n영업이익 20 30"
ASK = "2025년 영업이익은 얼마인가요?"


def blocks(header: Any = HEADER, rows: Any = ROWS, text: str = TEXT, unit: str = "억원") -> dict[str, ChunkRecord]:
    made = vl_table.row_blocks(page=1, number=1, title="실적", unit=unit, header=header, rows=rows, page_text=text)
    return {f"c{i}": ChunkRecord(f"c{i}", t, {"document_id": "d", **m}) for i, (t, m) in enumerate(made)}


def states(chunks: dict[str, ChunkRecord]) -> dict[str, str]:
    return {c["value"]: c["evidence_state"] for r in chunks.values() for c in r.meta["cells"]}


def lookup(chunks: dict[str, ChunkRecord], question: str = ASK) -> table_answer.Answer | None:
    return table_answer.answer(question, list(chunks), chunks)


def art(chunks: dict[str, ChunkRecord]) -> Any:
    return SimpleNamespace(corpus=chunks, bm25={})


def generated(chunks: dict[str, ChunkRecord], text: str, question: str = ASK) -> gen.GenResult:
    """LLM 자리에 고정 답을 둔다. 내보낸 패키지와 Studio가 함께 쓰는 확인을 거친 결과."""
    evidence = [gen.EvidenceItem(cid, evidence_text(r)) for cid, r in chunks.items()]
    params = SimpleNamespace(reader_gate="off", tables=False)
    return answering.portable(
        question, evidence, params, lambda _: pytest.fail("판독기를 부르면 안 된다"),
        lambda: gen.parse_llm_answer(text, evidence), art=art(chunks),
    )  # fmt: skip


# ---------------------------------------------------------------- 셀 판정


def test_matching_value_period_and_unit_is_verified_and_cited():
    c = blocks()
    assert set(states(c).values()) == {"VERIFIED"}
    got = lookup(c)
    assert got is not None and got.text == "30" and got.unit == "억원"
    assert [x.address for x in got.cells] == ["C4"]


def test_swapped_year_headers_are_a_conflict_on_both_paths():
    """원문은 2024=20, 2025=30. 복구본이 연도만 바꾸면 어느 경로도 20을 2025년 값으로 확정하지 않는다."""
    c = blocks(header=[["구분", "2025", "2024"]])
    assert set(states(c).values()) == {"CONFLICT"}
    cell = next(x for r in c.values() for x in r.meta["cells"] if x["value"] == "20")
    assert cell["conflict"] == {"kind": "header_conflict", "read": "2025", "source": "2024"}
    assert lookup(c) is None
    assert generated(c, "2025년 영업이익은 20억원이다 [1].").status == "abstained"


def test_wrong_year_in_header_is_a_conflict():
    assert "CONFLICT" in states(blocks(header=[["구분", "2023", "2025"]])).values()


def test_year_that_the_text_layer_does_not_have_is_review():
    c = blocks(text="(단위: 억원)\n매출 200 300\n영업이익 20 30")
    assert set(states(c).values()) == {"REVIEW"}
    assert lookup(c) is None


@pytest.mark.parametrize("title", ["표 1. 2025년과 2024년 실적", "2024 and 2025 results of operations"])
def test_title_sentence_is_not_proof_of_column_order(title: str):
    c = blocks(text=f"{title}\n(단위: 억원)\n매출 200 300\n영업이익 20 30")
    assert set(states(c).values()) == {"REVIEW"}


def test_years_split_over_lines_are_read_in_order():
    split = "(단위: 억원)\n구분\n2024\n2025\n매출 200 300\n영업이익 20 30"
    assert set(states(blocks(text=split)).values()) == {"VERIFIED"}
    assert set(states(blocks(header=[["구분", "2025", "2024"]], text=split)).values()) == {"CONFLICT"}


def test_nearest_header_above_the_table_is_used():
    """한 쪽에 연도 순서가 다른 표가 둘 있으면 위쪽 표의 머리글을 빌려 쓰지 않는다."""
    two = "구분 2025 2024\n인원 9 8\n" + TEXT
    assert set(states(blocks(text=two)).values()) == {"VERIFIED"}
    assert set(states(blocks(header=[["구분", "2025", "2024"]], text=two)).values()) == {"CONFLICT"}


def test_swapped_row_labels_are_a_conflict():
    rows = [["매출", "20", "30"], ["영업이익", "200", "300"]]
    assert "VERIFIED" not in states(blocks(rows=rows)).values()


def test_row_label_that_starts_another_label_uses_its_own_line():
    text = "(단위: 억원)\n구분 2024 2025\n매출 총이익 50 60\n매출 200 300"
    good = blocks(rows=[["매출", "200", "300"], ["매출 총이익", "50", "60"]], text=text)
    assert set(states(good).values()) == {"VERIFIED"}
    bad = blocks(rows=[["매출", "50", "60"], ["매출 총이익", "200", "300"]], text=text)
    assert "VERIFIED" not in states(bad).values()


def test_one_letter_and_number_row_names_are_checked():
    text = "구분 2024 2025\n남 11 12\n여 21 22\n101 31 32"
    good = [["남", "11", "12"], ["여", "21", "22"], ["101", "31", "32"]]
    assert set(states(blocks(rows=good, text=text, unit="")).values()) == {"VERIFIED"}
    bad = [["여", "11", "12"], ["남", "21", "22"], ["101", "31", "32"]]
    got = states(blocks(rows=bad, text=text, unit=""))
    assert {got[v] for v in ("11", "12", "21", "22")}.isdisjoint({"VERIFIED"})


def test_swapped_column_names_are_a_conflict():
    text = "구분 매출 영업이익\n서울 200 20\n부산 300 30"
    rows = [["서울", "200", "20"], ["부산", "300", "30"]]
    assert set(states(blocks([["구분", "매출", "영업이익"]], rows, text, "")).values()) == {"VERIFIED"}
    assert set(states(blocks([["구분", "영업이익", "매출"]], rows, text, "")).values()) == {"CONFLICT"}


@pytest.mark.parametrize(
    ("printed", "read"), [("△20", "20"), ("(20)", "20"), ("-20", "20"), ("2.0", "20"), ("20", "△20")]
)
def test_sign_and_decimal_point_are_part_of_the_value(printed: str, read: str):
    text = f"구분 2024 2025\n영업이익 {printed} 30"
    got = states(blocks(rows=[["영업이익", read, "30"]], text=text, unit=""))
    assert got[read] == "CONFLICT" and got["30"] == "VERIFIED"
    same = states(blocks(rows=[["영업이익", printed, "30"]], text=text, unit=""))
    assert same[printed] == "VERIFIED"


@pytest.mark.parametrize("unit", ["백만원", "억 달러"])
def test_unit_or_currency_that_differs_from_the_page_is_a_conflict(unit: str):
    c = blocks(unit=unit)
    assert set(states(c).values()) == {"CONFLICT"} and lookup(c) is None


def test_missing_unit_is_review():
    assert set(states(blocks(unit="")).values()) == {"REVIEW"}


def test_scan_without_text_or_totals_is_unknown():
    c = blocks(text="")
    assert set(states(c).values()) == {"UNKNOWN"}
    assert all(not x["usable_as_evidence"] for r in c.values() for x in r.meta["cells"])
    assert lookup(c) is None
    assert not any("30" in evidence_text(r).split("| ", 1)[-1] for r in c.values())


def test_scan_total_proves_values_but_not_years():
    rows = [["서울", "100", "250"], ["부산", "50", "70"], ["합계", "150", "320"]]
    dated = blocks(rows=rows, text="")
    assert set(states(dated).values()) == {"REVIEW"}
    plain = blocks([["구분", "온라인", "매장"]], rows, "", "")
    assert set(states(plain).values()) == {"VERIFIED"}
    got = lookup(plain, "부산의 매장 값은?")
    assert got is not None and got.text == "70"


def test_wrong_total_is_a_conflict_and_broken_row_is_rejected():
    rows = [["서울", "100", "250"], ["부산", "50", "70"], ["합계", "150", "330"]]
    assert states(blocks([["구분", "온라인", "매장"]], rows, "", ""))["330"] == "CONFLICT"
    assert states(blocks(rows=[["서울", "250"]], text="", unit=""))["250"] == "REJECTED"


# ---------------------------------------------------------------- 생성형 답에도 같은 정책


@pytest.mark.parametrize(
    "text",
    [
        "2025년 영업이익은 30억원이다 [4].",
        "영업이익은 30억원으로 2024년 20억원보다 늘었다 [4].",
        "2025년 영업이익은 30억원으로 전년 20억원보다 늘었다 [4].",
        "2025년 매출은 300억원, 영업이익은 30억원이다 [3][4].",
    ],
)
def test_right_generated_answer_is_not_withheld(text: str):
    got = generated(blocks(), text)
    assert got.status == "answered" and got.answer


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("2025년 영업이익은 20억원이다 [4].", "period"),
        ("2025년 영업이익은 300억원이다 [3].", "cell"),
        ("2025년 영업이익은 30백만원이다 [4].", "unit"),
        ("2025년 영업이익은 30억 달러이다 [4].", "unit"),
        ("2025년 영업이익은 -30억원이다 [4].", "sign"),
    ],
)
def test_wrong_generated_number_is_withheld_with_both_values(text: str, kind: str):
    got = generated(blocks(), text)
    assert got.status == "abstained" and got.answer is None and got.citations == []
    guard = got.notes["number_guard"]
    assert guard["state"] == "CONFLICT" and guard["kind"] == kind
    assert guard["token"] and guard["expected"][0]["value"] == "30"


def test_generated_number_from_an_unconfirmed_cell_is_withheld():
    got = generated(blocks(text=""), "2025년 영업이익은 30억원이다 [4].")
    assert got.status == "abstained"
    assert got.notes["number_guard"]["state"] == "UNKNOWN"


def test_unrelated_generated_answers_pass():
    c = blocks()
    c["p"] = ChunkRecord("p", "휴가는 연 15일이다.", {"document_id": "d"})
    assert generated(c, "연 15일이다 [5].", "휴가는 며칠인가요?").status == "answered"
    assert generated(c, "직원은 15명이다 [5].", "2025년 직원 수는?").status == "answered"


def test_guard_does_not_call_or_change_abstained_and_error_results():
    c = blocks()
    for res in (gen.GenResult(None, [], "abstained"), gen.GenResult(None, [], "error", error={"code": "X"})):
        assert answering.stop_unverified_number(ASK, res, [], art(c), generated=True) is res


def test_period_guard_keeps_a_sentence_that_names_the_other_year():
    c = blocks(rows=[["매출", "2,000", "3,000"]], text="(단위: 억원)\n구분 2024 2025\n매출 2,000 3,000")
    ask = "2025년 매출은?"
    assert period_guard.wrong_period(ask, "매출은 3,000억원으로 2024년 2,000억원보다 늘었다.", list(c), c) is None
    assert period_guard.wrong_period(ask, "매출은 2,000억원이다.", list(c), c) is not None


def test_swapped_group_headers_are_a_conflict():
    text = "구분 상류 하류\n구분 오전 오후 오전 오후\n탁도 11 12 13 14"
    times = ["구분", "오전", "오후", "오전", "오후"]
    rows = [["탁도", "11", "12", "13", "14"]]
    good = blocks([["구분", "상류", "상류", "하류", "하류"], times], rows, text, "")
    assert set(states(good).values()) == {"VERIFIED"}
    bad = blocks([["구분", "하류", "하류", "상류", "상류"], times], rows, text, "")
    assert set(states(bad).values()) == {"CONFLICT"}


# ---------------------------------------------------------------- Studio API의 실제 호출 경로


@pytest.mark.parametrize(
    ("reply", "status"),
    [("2025년 영업이익은 30억원이다 [1].", "answered"), ("2025년 영업이익은 20억원이다 [1].", "abstained")],
)
def test_studio_llm_answer_goes_through_the_guard(
    tmp_path: Path, migrated_url: str, monkeypatch: pytest.MonkeyPatch, reply: str, status: str
):
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    client = TestClient(app)
    calls = Recorder(ollama_reply(reply))
    monkeypatch.setattr(query_svc, "TRANSPORT", calls.transport)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    for row in (["(단위: 억원)"], ["구분", "2024년", "2025년"], ["매출", 200, 300], ["영업이익", 20, 30]):
        sheet.append(row)
    data = io.BytesIO()
    book.save(data)

    base = f"/api/v1/projects/{client.post('/api/v1/projects', json={'name': 'P'}).json()['data']['id']}"
    client.post(f"{base}/sources", files={"files": ("실적.xlsx", data.getvalue())})
    jobs.run_pending(app.state.db, app.state.files)
    client.post(f"{base}/snapshots", json={"chunk_config": {"max_chars": 1000}})
    jobs.run_pending(app.state.db, app.state.files)
    spec = spec_with({"type": "answer.llm", "params": {"provider_id": "ollama", "model": "qwen", "evidence_k": 3}})
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    assert client.post(f"{base}/indexes", json={}).is_success
    jobs.run_pending(app.state.db, app.state.files)

    got = client.post(f"{base}/query", json={"question": ASK})
    assert got.status_code == 200, got.text
    run, notes = got.json()["data"]["run"], got.json()["data"]["generation"]
    assert run["answer_status"] == status, (run, notes)
    assert len(calls.calls) == 1  # 확인은 모델을 다시 부르지 않는다
    if status == "abstained":
        assert run["answer"] is None and run["citations"] == []
        assert notes["number_guard"]["kind"] == "period"
        assert notes["number_guard"]["expected"][0]["value"] == "30"
        assert "보류" in notes["reason"]
        for cell in (*notes["number_guard"]["cells"], *notes["number_guard"]["expected"]):
            where = cell["locator"]
            assert where["char_end"] > where["char_start"]
            blocks_url = f"{base}/sources/{where['document_id']}/revisions/{where['revision_id']}/blocks"
            assert client.get(blocks_url).is_success  # 보류한 칸에서 원본으로 갈 수 있다


# ---------------------------------------------------------------- 추출형: 다른 해의 문장만 뺀다


def _two_sections(first: str, second: str) -> tuple[dict[str, ChunkRecord], list[gen.EvidenceItem]]:
    """2025년과 2024년 구역에 같은 이름의 줄이 있는 표를 줄마다 나눈 근거."""
    lines = ["시트 표 / 행 1 | A1 (구분): 구분 | B1 (매출): 매출"]
    lines += ["시트 표 / 행 2 | A2 (구분): 2025년", f"시트 표 / 행 3 | A3 (구분): 서비스 | B3 (매출): {first}"]
    lines += ["시트 표 / 행 4 | A4 (구분): 2024년", f"시트 표 / 행 5 | A5 (구분): 서비스 | B5 (매출): {second}"]
    text = "\n\n".join(lines)
    c = {"c0": ChunkRecord("c0", text, {"document_id": "d", "document": "d.xlsx"})}
    return c, [gen.EvidenceItem("c0", text)]


def test_only_the_wrong_year_sentence_is_dropped():
    c, evidence = _two_sections("6,868", "864")
    ask = "2025년 서비스 매출은?"
    res = gen.extractive(ask, evidence, max_sentences=2, min_overlap=0.5)
    assert res.answer is not None and "6,868" in res.answer and "864" in res.answer.replace("6,868", "")
    out = answering.stop_unverified_number(ask, res, evidence, art(c), generated=False)
    assert out.status == "answered" and out.answer is not None
    assert "6,868" in out.answer and "864" not in out.answer.replace("6,868", "")
    assert out.citations == ["c0"] and out.support == {"c0": ["c0"]}
    assert out.notes["excluded_numbers"][0]["token"] == "864"


def test_answer_is_withheld_when_only_the_wrong_year_is_left():
    c, evidence = _two_sections("6,868", "864")
    wrong = "시트 표 / 행 5 | A5 (구분): 서비스 | B5 (매출): 864"
    res = gen.GenResult(wrong, ["c0"], "answered", sentences=[(1.0, wrong, "c0", "c0")])
    out = answering.stop_unverified_number("2025년 서비스 매출은?", res, evidence, art(c), generated=False)
    assert out.status == "abstained" and out.answer is None and out.notes["number_guard"]["token"] == "864"


def test_weaker_sentence_does_not_replace_the_wrong_one():
    """남는 문장이 질문과 덜 맞으면 다른 줄의 값으로 답하지 않고 보류한다."""
    c, evidence = _two_sections("6,868", "864")
    wrong, other = "서비스 매출은 864이다.", "서비스 6,868"
    res = gen.GenResult(
        f"{wrong} {other}", ["c0"], "answered", sentences=[(1.0, wrong, "c0", "c0"), (0.5, other, "c0", "c0")]
    )
    out = answering.stop_unverified_number("2025년 서비스 매출은?", res, evidence, art(c), generated=False)
    assert out.status == "abstained"


def test_number_already_in_the_question_is_not_a_claim():
    """'Section 106'처럼 질문이 말한 수는 답이 주장한 값이 아니다. 다른 해의 칸과 같아도 보류하지 않는다."""
    c = blocks(rows=[["매출", "106", "300"]], text="(단위: 억원)\n구분 2024 2025\n매출 106 300")
    said = "The Section 106 guarantee was signed during the year."
    assert period_guard.wrong_period("What was the Section 106 guarantee in 2025?", said, list(c), c) is None
    assert period_guard.wrong_period("2025년 매출은?", "매출은 106억원이다.", list(c), c) is not None


def test_years_and_numbers_listed_respectively_are_explained():
    c = sheet_corpus([["", "2021", "2020", "2019"], ["Free cash flow", 497, 533, 308]])
    said = "Free cash flow was $497 million in 2021, compared to $533 million and $308 million in 2020 and 2019, respectively."
    assert period_guard.wrong_period("What was free cash flow in 2020?", said, list(c), c) is None
    swapped = "Free cash flow was $308 million in 2019."
    assert period_guard.wrong_period("What was free cash flow in 2020?", swapped, list(c), c) is not None


def test_name_question_is_not_withheld_for_another_years_number():
    rows = [
        ["", "Trains", "Services", "Total"],
        ["Net balances at June 30, 2021", 410, 930, 1340],
        ["Net balances at June 30, 2022", 820, 510, 1330],
    ]
    c = sheet_corpus(rows)
    question = "In which segment was the net balances at June 30, 2021 the largest?"
    evidence = [gen.EvidenceItem(k, r.text) for k, r in c.items()]

    def guard(answer: str) -> gen.GenResult:
        return answering.stop_unverified_number(
            question, gen.GenResult(answer, list(c), "answered"), evidence, art(c), generated=False
        )

    kept = guard("Services had 510 and Trains 820 in the table.")
    assert kept.status == "answered" and kept.notes["excluded_numbers"][0]["kind"] == "period"
    assert guard("Trains was 820.").status == "abstained"  # 물은 해의 이름이 아니면 그대로 막는다


def _picked(chunks: dict[str, ChunkRecord], question: str, said: str, *, tables: bool = True) -> gen.GenResult:
    """추출형이 고른 문장 하나가 숫자 확인을 지난 결과."""
    cid = next(iter(chunks))
    chunks = {**chunks, "p": ChunkRecord("p", said, {**chunks[cid].meta, "cells": []})}
    res = gen.GenResult(said, ["p"], "answered", sentences=[(1.0, said, "p", "p")])
    items = [gen.EvidenceItem(k, r.text) for k, r in chunks.items()]
    return answering.stop_unverified_number(question, res, items, art(chunks), generated=False, tables=tables)


def test_asked_calculation_is_not_answered_with_a_raw_input_number():
    c = sheet_corpus([["", "2021", "2020"], ["Free cash flow", 497, 533]])
    ask = "What was the average restructuring charge for 2020 and 2021?"
    held = _picked(c, ask, "The restructuring charge was $12 million.")
    assert held.status == "abstained" and held.answer is None
    assert held.notes["uncomputed"] == "average" and "평균" in held.notes["reason"]
    # 문장이 물은 계산을 스스로 말하거나, 값 하나를 물었거나, 표 계산을 켜지 않았으면 그대로 둔다.
    assert _picked(c, ask, "The average restructuring charge was $12 million.").status == "answered"
    assert _picked(c, "What was the restructuring charge?", "It was $12 million.").status == "answered"
    assert _picked(c, ask, "The restructuring charge was $12 million.", tables=False).status == "answered"


# ---------------------------------------------------------------- 표 앞뒤에 글이 있는 청크


def joined(chunks: dict[str, ChunkRecord], before: str = "", after: str = "") -> dict[str, ChunkRecord]:
    """표의 행을 앞뒤 글과 함께 한 청크에 담는다. 짧은 표는 실제로 이렇게 나뉜다."""
    text = "\n\n".join([*([before] if before else []), *(r.text for r in chunks.values()), *([after] if after else [])])
    cells = [c for r in chunks.values() for c in r.meta["cells"]]
    return {"all": ChunkRecord("all", text, {"document_id": "d", "char_start": 0, "cells": cells})}


def test_last_cell_is_read_when_prose_follows_the_table():
    got = lookup(joined(blocks(), after="이 표는 분기마다 다시 확인한다."))
    assert got is not None and got.text == "30"


def test_held_cell_stops_the_answer_even_when_the_chunk_starts_with_a_heading():
    held = joined(blocks(text=""), before="실적 요약")
    assert table_answer.table_chunks(ASK, list(held), None, held) == ["all"]
    answer, withheld = table_answer.resolve(ASK, ["all"], held)
    assert answer is None and withheld is not None and withheld.cells


def test_reused_table_is_rebuilt_after_a_cell_is_approved_or_changed():
    held = joined(blocks(text=""))
    assert lookup(held) is None
    ready = joined(blocks())
    assert (got := lookup(ready)) is not None and got.text == "30"
    assert (again := lookup(ready)) is not None and again.text == "30"
    changed = joined(
        blocks(rows=[["매출", "200", "300"], ["영업이익", "20", "31"]], text=TEXT.replace("20 30", "20 31"))
    )
    assert (new := lookup(changed)) is not None and new.text == "31"
    assert lookup(held) is None
