"""P3-01 숫자 근거의 경계 사례: 소계가 여럿인 표, 합쳐진 칸, 퍼센트 표시, 표에 없는 생성 숫자.

표와 숫자는 모두 지어낸 것이다. 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

from typing import Any

import pytest

from rag_studio.application import cell_review
from rag_studio.runtime import vl_table
from rag_studio.runtime.engine import ChunkRecord
from rag_studio.runtime.table_audit import audit_table

from .test_number_evidence_policy import ASK, blocks, generated, lookup, states

DATED = [["구분", "2024", "2025"]]
PLAIN = [["구분", "온라인", "매장"]]
REGIONS = [
    ["서울", "100", "110"],
    ["부산", "50", "60"],
    ["소계", "150", "170"],
    ["대구", "30", "40"],
    ["광주", "20", "25"],
    ["소계", "50", "65"],
    ["합계", "200", "235"],
]


def printed(rows: list[list[str]], head: str = "구분 2024 2025") -> str:
    return "\n".join([head, *(" ".join(x for x in r if x) for r in rows)])


def cell_states(chunks: dict[str, ChunkRecord]) -> dict[str, str]:
    """주소마다 근거 상태. 같은 값이 여러 칸에 있어도 섞이지 않는다."""
    return {c["address"]: c["evidence_state"] for r in chunks.values() for c in r.meta["cells"]}


# ---------------------------------------------------------------- 소계와 합계


def test_correct_table_with_two_subtotals_is_verified_from_text():
    assert set(cell_states(blocks(DATED, REGIONS, printed(REGIONS), "")).values()) == {"VERIFIED"}


def test_correct_scan_with_two_subtotals_adds_up():
    """글자층이 없어도 소계 둘과 합계가 모두 맞으면 어긋났다고 하지 않는다. CONFLICT는 사람도 승인할 수 없다."""
    c = blocks(PLAIN, REGIONS, "", "")
    assert set(cell_states(c).values()) == {"VERIFIED"}
    got = lookup(c, "부산의 매장 값은?")
    assert got is not None and got.text == "60"
    assert lookup(c, "소계의 매장 값은?") is None  # 소계가 둘이라 어느 것인지 알 수 없다


@pytest.mark.parametrize(("row", "col"), [(r, c) for r in range(7) for c in (1, 2)])
def test_any_misread_value_in_a_subtotal_scan_is_never_verified(row: int, col: int):
    bad = [list(r) for r in REGIONS]
    bad[row][col] = str(int(bad[row][col]) + 7)
    address = f"{'ABC'[col]}{row + 3}"  # 1행은 단위, 2행은 머리글
    assert cell_states(blocks(PLAIN, bad, "", ""))[address] != "VERIFIED"


def test_total_of_a_second_block_does_not_include_the_first():
    rows = [["Item", "2023"], ["A", "10"], ["B", "20"], ["Total", "30"], ["C", "5"], ["D", "6"], ["Total", "11"]]
    checks = [c for c in audit_table(rows)["checks"] if c["check"] == "total_sum"]
    assert [c["status"] for c in checks] == ["PASS", "PASS"]
    assert [t["address"] for t in checks[1]["evidence"]["terms"]] == ["B5", "B6"]


def test_swapped_subtotal_rows_are_not_verified():
    """이름이 같은 소계 두 줄을 바꿔 읽으면 줄의 순서로 가린다."""
    rows = [list(r) for r in REGIONS]
    rows[2], rows[5] = rows[5], rows[2]
    got = cell_states(blocks(DATED, rows, printed(REGIONS), ""))
    assert {got[a] for a in ("B5", "C5", "B8", "C8")} == {"CONFLICT"}
    assert got["B3"] == got["C9"] == "VERIFIED"


def test_subtotal_said_as_the_total_is_withheld():
    rows = [*REGIONS[:3], ["기타", "30", "40"], ["합계", "180", "210"]]
    c = blocks(DATED, rows, "(단위: 억원)\n" + printed(rows))
    ask = "2025년 합계는 얼마인가요?"
    assert generated(c, "2025년 합계는 210억원이다 [7].", ask).status == "answered"
    held = generated(c, "2025년 합계는 170억원이다 [5].", ask)
    assert held.status == "abstained" and held.notes["number_guard"]["kind"] == "cell"


# ---------------------------------------------------------------- 합쳐진 칸


def merged(rows: list[list[str]], text: str) -> dict[str, ChunkRecord]:
    made = vl_table.row_blocks(
        page=1, number=1, title="", unit="", header=[["권역", "지역", "2024", "2025"]], rows=rows, page_text=text,
        label_columns=2,
    )  # fmt: skip
    return {f"c{i}": ChunkRecord(f"c{i}", t, {"document_id": "d", **m}) for i, (t, m) in enumerate(made)}


AREA_TEXT = "권역 지역 2024 2025\n수도권 서울 100 110\n경기 50 60\n영남 부산 30 40\n대구 20 25"
AREAS = [
    ["수도권", "서울", "100", "110"],
    ["수도권", "경기", "50", "60"],
    ["영남", "부산", "30", "40"],
    ["영남", "대구", "20", "25"],
]


def test_merged_row_group_filled_the_right_way_is_verified():
    c = merged(AREAS, AREA_TEXT)
    assert set(cell_states(c).values()) == {"VERIFIED"}
    got = lookup(c, "2025년 수도권 경기는?")
    assert got is not None and got.text == "60"


def test_merged_row_group_with_the_wrong_owner_is_not_answered():
    """'경기'를 영남에 넣어 읽으면 값은 원문과 같아도 물은 행이 아니다."""
    rows = [list(r) for r in AREAS]
    rows[1][0] = "영남"
    c = merged(rows, AREA_TEXT)
    got = cell_states(c)
    assert got["C4"] == got["B4"] == "REVIEW"
    assert {got[a] for a in ("B3", "C3", "B5", "C5", "B6", "C6")} == {"VERIFIED"}
    assert lookup(c, "2025년 영남 경기는?") is None
    rows = [list(r) for r in AREAS]
    rows[2][0] = "수도권"  # 원문의 같은 줄에 '영남'이라고 적혀 있다
    got = cell_states(merged(rows, AREA_TEXT))
    assert got["B5"] == got["C5"] == "CONFLICT"


def test_merged_group_name_printed_in_the_middle_is_left_to_a_person():
    """가운데 맞춘 묶음 이름은 위 줄까지 덮는지 글자만으로 알 수 없다. 틀렸다고도 맞다고도 하지 않는다."""
    text = "권역 지역 2024 2025\n서울 100 110\n수도권 경기 50 60\n인천 30 40"
    rows = [["수도권", "서울", "100", "110"], ["수도권", "경기", "50", "60"], ["수도권", "인천", "30", "40"]]
    got = cell_states(merged(rows, text))
    assert got["B3"] == "REVIEW" and got["B4"] == got["B5"] == "VERIFIED"


def test_group_name_that_the_page_does_not_print_is_not_judged():
    text = "지역 2024 2025\n서울 100 110\n경기 50 60\n부산 30 40\n대구 20 25"
    assert set(cell_states(merged(AREAS, text)).values()) == {"VERIFIED"}


def test_merged_year_header_with_the_wrong_width_is_review():
    """'2024 | 2025' 아래 상·하반기가 되풀이되는데 한 해를 더 넓게 읽으면 같은 이름의 열이 둘 생긴다."""
    halves = ["구분", "상반기", "하반기", "상반기", "하반기"]
    text = "구분 2024 2025\n상반기 하반기 상반기 하반기\n매출 10 20 30 40"
    rows = [["매출", "10", "20", "30", "40"]]
    good = blocks([["구분", "2024", "2024", "2025", "2025"], halves], rows, text, "")
    assert set(cell_states(good).values()) == {"VERIFIED"}
    bad = cell_states(blocks([["구분", "2024", "2025", "2025", "2025"], halves], rows, text, ""))
    assert bad["C4"] == bad["E4"] == "REVIEW"


# ---------------------------------------------------------------- 퍼센트


@pytest.mark.parametrize(("page", "read"), [("30%", "30"), ("30", "30%"), ("30%p", "30%"), ("30 %", "30")])
def test_percent_sign_is_part_of_the_value(page: str, read: str):
    c = blocks(DATED, [["영업이익", "20", read]], f"(단위: 억원)\n구분 2024 2025\n영업이익 20 {page}")
    assert states(c)[read] == "CONFLICT" and states(c)["20"] == "VERIFIED"


@pytest.mark.parametrize(
    ("header", "row", "page"),
    [
        (["구분", "2024", "증감률"], ["매출", "200", "30"], "구분 2024 증감률\n매출 200 30%"),
        (["구분", "2024", "비중(%)"], ["매출", "200", "30%"], "구분 2024 비중(%)\n매출 200 30"),
        (["구분", "2024", "2025"], ["영업이익률", "20", "30"], "구분 2024 2025\n영업이익률 20% 30 %"),
        (["구분", "2024", "2025", ""], ["이익", "20", "30", "%"], "구분 2024 2025\n이익 20 30 %"),
    ],
)
def test_percent_named_by_the_row_or_column_is_not_a_conflict(header: list[str], row: list[str], page: str):
    assert "CONFLICT" not in states(blocks([header], [row], page, "")).values()


# ---------------------------------------------------------------- 생성한 답


def test_generated_number_that_is_nowhere_in_the_evidence_is_withheld():
    """표가 30억원이라고 정해 주는데 근거 어디에도 없는 수를 말하면 확정하지 않는다."""
    held = generated(blocks(), "2025년 영업이익은 35억원이다 [4].")
    assert held.status == "abstained" and held.answer is None
    guard = held.notes["number_guard"]
    assert guard["token"] == "35" and guard["expected"][0]["value"] == "30"


@pytest.mark.parametrize(
    "text",
    [
        "2025년 영업이익은 3,000백만원이다 [4].",
        "2025년 영업이익은 3십억원이다 [4].",
        "2025년 영업이익은 30억원으로 50% 늘었다 [4].",
        "2025년 영업이익은 30.0억원이다 [4].",
    ],
)
def test_same_value_in_another_scale_is_not_withheld(text: str):
    assert generated(blocks(), text).status == "answered"


def test_rounded_value_is_not_withheld():
    rows = [["매출", "1,204", "1,234"]]
    c = blocks(DATED, rows, "(단위: 억원)\n구분 2024 2025\n매출 1,204 1,234")
    ask = "2025년 매출은 얼마인가요?"
    assert generated(c, "2025년 매출은 약 1.2천억원이다 [3].", ask).status == "answered"
    assert generated(c, "2025년 매출은 약 1.3천억원이다 [3].", ask).status == "abstained"


def test_other_cell_is_not_excused_as_a_scale_when_the_table_names_no_unit():
    """단위 없는 표에서 30을 물었는데 다른 칸의 3을 '3천원'이라고 하면, 배수만 바꾼 30으로 보지 않는다."""
    rows = [["매출", "300", "30"], ["비용", "3", "5"]]
    c = blocks(DATED, rows, printed(rows), unit="")
    ask = "2025년 매출은 얼마인가요?"
    for wrong in ("3백원", "3천원", "3억원", "300만원"):
        assert generated(c, f"2025년 매출은 {wrong}이다 [3].", ask).status == "abstained", wrong
    assert generated(c, "2025년 매출은 30만원이다 [3].", ask).status == "answered"


def test_compound_korean_amount_is_one_number():
    c = blocks(DATED, [["매출", "9,000", "12,345"]], "(단위: 억원)\n구분 2024 2025\n매출 9,000 12,345")
    ask = "2025년 매출은 얼마인가요?"
    for good in ("1조 2,345억원", "1조2345억 원", "약 1.2조원", "약 12,300억원"):
        assert generated(c, f"2025년 매출은 {good}이다 [3].", ask).status == "answered", good
    for wrong in ("1조 2,445억원", "12,345조원", "약 1.4조원", "1조원"):
        assert generated(c, f"2025년 매출은 {wrong}이다 [3].", ask).status == "abstained", wrong


def test_other_quantities_in_the_answer_are_not_judged():
    assert generated(blocks(), "영업이익은 6개월 동안 늘었다 [4].").status == "answered"


def test_number_from_another_passage_is_not_withheld():
    c = blocks()
    c["p"] = ChunkRecord("p", "감사 뒤 2025년 영업이익은 35억원으로 고쳐 적었다.", {"document_id": "d"})
    assert generated(c, "2025년 영업이익은 35억원이다 [5].").status == "answered"


def test_percent_cell_said_as_money_is_withheld():
    rows = [["영업이익률", "20%", "30%"], ["매출", "200", "300"]]
    c = blocks(DATED, rows, "(단위: 억원)\n" + printed(rows))
    ask = "2025년 영업이익률은 얼마인가요?"
    assert generated(c, "2025년 영업이익률은 30%이다 [3].", ask).status == "answered"
    for wrong in ("2025년 영업이익률은 30억원이다 [3].", "2025년 영업이익률은 30%p이다 [3]."):
        held = generated(c, wrong, ask)
        assert held.status == "abstained" and held.notes["number_guard"]["kind"] == "unit", wrong


# ---------------------------------------------------------------- 사람이 볼 수 있는 칸


def test_unclear_owner_can_be_reviewed_but_a_different_owner_cannot():
    def open_cells(rows: list[list[str]]) -> list[Any]:
        return [
            c["address"] for r in merged(rows, AREA_TEXT).values() for c in r.meta["cells"] if cell_review.is_open(c)
        ]

    unclear, wrong = [list(r) for r in AREAS], [list(r) for r in AREAS]
    unclear[1][0], wrong[2][0] = "영남", "수도권"
    assert open_cells(unclear) == ["B4", "C4"]
    assert open_cells(wrong) == []
    assert ASK  # 공통 질문은 다른 시험과 같다
