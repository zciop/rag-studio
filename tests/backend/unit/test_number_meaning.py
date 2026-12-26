"""숫자 잠금의 의미 검증 — 값이 같아도 행·열·연도·단위가 다르면 통과하지 못하고, 판단할 수 없으면 REVIEW 다."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pytest

from rag_studio.runtime import number_copy_lock as ncl
from rag_studio.runtime import number_meaning as nm

GOLD = Path(__file__).parents[3] / "benchmarks" / "public_tables" / "gold_cells_sample.jsonl"
grid = ncl.registry_from_grid

BARE = grid([["Item", "Amount"], ["Sales", "100"], ["Profit", "200"]])  # 연도·단위가 없는 표
NAMED = grid([["Item", "2023"], ["Sales", "100"], ["Profit", "200"]], unit="달러")
KO = grid(
    [
        ["항목 (단위: 백만원)", "2023", "2022"],
        ["매출액", "1,576", "1,400"],
        ["매출원가", "900", "850"],
        ["영업이익", "300", "250"],
        ["영업이익률(%)", "19.0", "17.9"],
        ["직원 수(명)", "120", "115"],
    ]
)
EN = grid(
    [
        ["($ in millions)", "2023", "2022"],
        ["Revenue", "5,200", "4,800"],
        ["Cost of revenue", "3,100", "3,000"],
        ["Net income", "610", "540"],
        ["Gross margin (%)", "40.4", "37.5"],
    ]
)
REGION = grid(
    [
        ["지역", "매출", "매출", "영업이익", "영업이익"],
        ["", "2023", "2022", "2023", "2022"],
        ["서울", "50", "40", "9", "7"],
        ["부산", "30", "28", "4", "3"],
    ],
    unit="억원",
)
YEAR_ROWS = grid(
    [["연도", "매출", "영업이익"], ["2021", "1,210", "90"], ["2022", "1,400", "110"], ["2023", "1,576", "140"]],
    unit="백만원",
)
SECTIONS = grid(
    [["Item", "2023", "2022"], ["Current", "", ""], ["Tax", "10", "9"], ["Deferred", "", ""], ["Tax", "3", "2"]],
    unit="$",
)
QUARTERS = grid(
    [["구분", "2023년 1분기", "2023년 2분기"], ["매출", "100", "120"], ["순손익", "(30)", "△20"]], unit="억원"
)
TWO_LABELS = grid(
    [["Region", "Item", "2023"], ["Seoul", "Sales", "100"], ["", "Profit", "20"], ["Busan", "Sales", "70"]], unit="$"
)
FILING = grid(
    [["Item", "2023"], ["Sales", "$1,576"], ["EPS", "$2.30"]], title="Table 1. Income (in millions, except per share)"
)
NET = grid([["Item", "2023"], ["Net sales", "100"], ["Sales returns", "5"], ["Sales", "105"]], unit="$")


def _bind(cells: Any, text: str) -> dict[str, Any]:
    return ncl.bind(text, cells, allow_literals=["2024"])


# ------------------------------------------------------------ 나경님이 짚은 반례


@pytest.mark.parametrize("table", [BARE, NAMED])
@pytest.mark.parametrize("text", ["Sales {{cell:t1.r3.c2}}", "Sales 200", "Sales $200", "Profit was 100."])
def test_value_from_another_row_is_blocked(table: Any, text: str) -> None:
    out = _bind(table, text)
    assert out["status"] == "MISMATCH"
    assert out["warnings"][0]["kind"] == "row"


def test_counterexample_with_named_cell_ids() -> None:
    cells = {
        "sales": {"value": "100", "axes": {"rows": "Sales", "cols": "Amount", "year": 2023, "unit": "달러"}},
        "profit": {"value": "200", "axes": {"rows": "Profit", "cols": "Amount", "year": 2023, "unit": "달러"}},
    }
    assert _bind(cells, "Sales {{cell:profit}}")["status"] == "MISMATCH"
    assert _bind(cells, "Sales 200")["status"] == "MISMATCH"
    assert _bind(cells, "Sales {{cell:sales}}달러")["status"] == "BOUND"
    # 이름을 하나도 모르는 칸은 맞는지 틀린지 말할 수 없다
    assert _bind({"sales": "100", "profit": "200"}, "Sales {{cell:profit}}")["status"] == "REVIEW"
    assert _bind({"sales": "100", "profit": "200"}, "Sales 200")["status"] == "REVIEW"


# ------------------------------------------------------------ 칸의 네 이름


@pytest.mark.parametrize("missing", ["rows", "cols", "year", "unit"])
def test_any_blank_name_is_review(missing: str) -> None:
    axes = {"rows": "매출", "cols": "금액", "year": 2023, "unit": "백만원"}
    text = "2023년 매출은 {{cell:a}}백만원입니다."
    assert _bind({"a": {"value": "1,576", "axes": axes}}, text)["status"] == "BOUND"
    out = _bind({"a": {"value": "1,576", "axes": {**axes, missing: None}}}, text)
    kind = {"rows": "row", "cols": "column"}.get(missing, missing)
    assert out["status"] == (
        "UNBOUND_NUMBER" if missing == "year" else "REVIEW"
    )  # 연도를 모르면 2023 도 표에 없는 숫자다
    assert f"{kind}_blank" in out["checks"][0]["reasons"]


def test_cell_names_from_grid() -> None:
    def names(cell: ncl.LockedCell) -> dict[str, str]:
        assert cell.axes
        return cell.axes.names()

    assert names(KO["t1.r2.c2"]) == {"row": "매출액", "column": "2023", "year": "2023", "unit": "백만 KRW"}
    assert names(KO["t1.r5.c2"])["unit"] == "%"
    assert names(REGION["t1.r3.c4"]) == {"row": "서울", "column": "영업이익", "year": "2023", "unit": "억 KRW"}
    assert names(YEAR_ROWS["t1.r2.c2"]) == {"row": "2021", "column": "매출", "year": "2021", "unit": "백만 KRW"}
    assert names(BARE["t1.r2.c2"]) == {"row": "Sales", "column": "Amount", "year": "", "unit": ""}
    assert names(TWO_LABELS["t1.r2.c3"])["row"] == "Seoul / Sales"


def test_registry_survives_json_round_trip() -> None:
    raw = json.loads(json.dumps({cid: c.to_dict() for cid, c in KO.items()}, ensure_ascii=False))
    for text in ("2023년 매출은 1,576백만원입니다.", "2022년 매출은 1,576백만원입니다.", "매출은 1,576백만원입니다."):
        assert _bind(raw, text) == _bind(KO, text)


# ------------------------------------------------------------ 맞는 문장은 통과한다

CORRECT = [
    (NAMED, "2023 sales were {{cell:t1.r2.c2}} dollars."),
    (NAMED, "Sales were $100 and profit was $200."),
    (NAMED, "Sales: $100 / Profit: $200"),
    (NAMED, "{{cell:t1.r2.c1}} ${{cell:t1.r2.c2}}"),
    (KO, "2023년 매출은 {{cell:t1.r2.c2}}백만원입니다."),
    (KO, "2023년 매출액은 1,576백만 원이고, 영업이익은 300백만 원입니다."),
    (KO, "매출은 2023년에 1,576백만원, 2022년에 1,400백만원입니다."),
    (KO, "2023년 영업이익률은 {{cell:t1.r5.c2}}%입니다."),
    (KO, "2023년 직원 수는 120명입니다."),
    (KO, "표에 따르면 2023년 매출원가는 900백만원으로 집계됐습니다."),
    (KO, "2023년 매출은 1,576백만원, 전년은 1,400백만원입니다."),
    (KO, "매출 2023년 1,576백만원 / 2022년 1,400백만원"),
    (KO, "{{cell:t1.r1.c2}}년 매출은 {{cell:t1.r2.c2}}백만원"),
    (EN, "In 2023, revenue was $5,200 million and net income was $610 million."),
    (EN, "Net income in 2022 was {{cell:t1.r4.c3}} million dollars."),
    (EN, "Revenue was $5,200 million in 2023, compared with $4,800 million in 2022."),
    (EN, "The company reported revenue of $5,200 million in fiscal 2023."),
    (EN, "Cost of revenue was $3,100 million in 2023 and $3,000 million in 2022."),
    (EN, "Gross margin was 40.4 percent in 2023."),
    (EN, "FY2023 net income: $610 million"),
    (EN, "- Revenue (2023): $5,200 million\n- Net income (2023): $610 million"),
    (REGION, "서울의 2022년 영업이익은 7억 원, 부산은 3억 원입니다."),
    (REGION, "부산 매출은 2023년 30억원, 2022년 28억원이었습니다."),
    (YEAR_ROWS, "2022년 영업이익은 110백만원, 2021년은 90백만원입니다."),
    (SECTIONS, "Deferred tax was $3 in 2023 and $2 in 2022."),
    (QUARTERS, "2023년 1분기 매출은 100억원, 2분기는 120억원입니다."),
    (QUARTERS, "2023년 1분기 순손익은 (30)억원입니다."),
    (TWO_LABELS, "Busan sales in 2023 were $70."),
    (FILING, "Sales were $1,576 million in 2023."),
    (FILING, "EPS was $2.30 in 2023."),
    (NET, "Net sales were $100 in 2023."),
]


@pytest.mark.parametrize(("table", "text"), CORRECT)
def test_correct_sentence_is_bound(table: Any, text: str) -> None:
    out = _bind(table, text)
    assert (out["status"], out["warnings"]) == ("BOUND", [])


# ------------------------------------------------------------ 틀린 축이 드러난 문장은 MISMATCH

WRONG = [
    (KO, "2023년 매출은 {{cell:t1.r2.c3}}백만원입니다.", "year"),
    (KO, "2022년 매출은 1,576백만원입니다.", "year"),
    (KO, "2024년 매출은 1,576백만원입니다.", "year"),
    (KO, "2023년 매출은 1,400백만원, 전년은 1,576백만원입니다.", "year"),
    (KO, "{{cell:t1.r1.c3}}년 매출은 {{cell:t1.r2.c2}}백만원", "year"),
    (KO, "2023년 매출은 900백만원입니다.", "row"),
    (KO, "2023년 영업이익은 19.0%입니다.", "row"),
    (KO, "2023년 매출은 1,576억원입니다.", "unit"),
    (KO, "2023년 매출은 1,576원입니다.", "unit"),
    (KO, "2023년 매출은 1,576달러입니다.", "unit"),
    (KO, "2023년 영업이익률은 19.0%p입니다.", "unit"),
    (KO, "2023년 직원 수는 120백만원입니다.", "unit"),
    (EN, "Revenue was $5,200 billion in 2023.", "unit"),
    (EN, "Net income was €610 million in 2023.", "unit"),
    (EN, "Revenue was C$5,200 million in 2023.", "unit"),
    (EN, "In 2023, revenue was $610 million and net income was $5,200 million.", "row"),
    (EN, "Revenue was $5,200 million in 2023; the prior year it was $5,200 million.", "year"),
    (REGION, "2023년 서울의 매출은 30억원입니다.", "row"),
    (REGION, "2023년 서울의 매출은 9억원입니다.", "column"),
    (REGION, "서울의 2022년 영업이익은 3억 원, 부산은 7억 원입니다.", "row"),
    (YEAR_ROWS, "2022년 매출은 1,576백만원입니다.", "year"),
    (YEAR_ROWS, "2023년 매출은 140백만원입니다.", "column"),
    (SECTIONS, "Deferred tax was $10 in 2023.", "section"),
    (QUARTERS, "2023년 1분기 매출은 120억원입니다.", "column"),
    (FILING, "Sales were $1,576 in 2023.", "unit"),
    (FILING, "EPS was $2.30 million in 2023.", "unit"),
    (NET, "Sales were $100 in 2023.", "row"),
    (NET, "Net sales were $105 in 2023.", "row"),
]


@pytest.mark.parametrize(("table", "text", "axis"), WRONG)
def test_wrong_axis_is_mismatch(table: Any, text: str, axis: str) -> None:
    out = _bind(table, text)
    assert out["status"] == "MISMATCH"
    assert axis in {w["kind"] for w in out["warnings"] if w["code"] == "MISMATCH"}


# ------------------------------------------------------------ 판단할 수 없으면 통과시키지 않는다

UNSURE = [
    (NAMED, "Total sales were $100.", "unknown_words"),
    (NAMED, "Sales growth was $100.", "unknown_words"),
    (NAMED, "Sales were not $100.", "unknown_words"),
    (NAMED, "Sales were less than $100.", "unknown_words"),
    (NAMED, "Sales increased by $100.", "unknown_words"),
    (NAMED, "U.S. sales were $100.", "unknown_words"),
    (NAMED, "Excluding Korea, sales were $100.", "unknown_words"),
    (NAMED, "The value is $100.", "row_omitted"),
    (NAMED, "Were sales $100?", "question"),
    (NAMED, "Sales 100", "unit_omitted"),
    *((NAMED, f"Sales were {x}.", "qualified") for x in ("~$100", ">$100", "≥ $100", "$100+", "-$100", "($100)")),
    (NAMED, "Sales and profit were $200 and $100.", "row_many"),
    (KO, "2023년 국내 매출은 1,576백만원입니다.", "unknown_words"),
    (KO, "2023년 상반기 매출은 1,576백만원입니다.", "unknown_words"),
    (KO, "2023년 순매출은 1,576백만원입니다.", "row_omitted"),
    (KO, "2023년 매출은 약 1,576백만원입니다.", "unknown_words"),
    (KO, "2023년 매출은 1,576백만원이 아닙니다.", "unknown_words"),
    (KO, "2023년 매출은 1,576백만원 감소했습니다.", "unknown_words"),
    (KO, "2023년 매출은 1,576입니다.", "unit_omitted"),
    (KO, "매출은 1,576백만원입니다.", "several_cells"),
    (KO, "매출은 2023 입니다.", "year_or_value"),
    (REGION, "2023년 서울은 50억원입니다.", "column_omitted"),
    (REGION, "2023년 매출은 50억원입니다.", "row_omitted"),
    (SECTIONS, "Tax was $10 in 2023.", "section_omitted"),
    (QUARTERS, "2023년 1분기 순손익은 30억원입니다.", "sign_unclear"),
    (TWO_LABELS, "Profit was $20 in 2023.", "row_label_blank"),
    (grid([["Item", "2023", ""], ["Sales", "1", "2"]], unit="$"), "Sales were $2 in 2023.", "header_blank"),
    (grid([["Item", "2023"], ["Sales", "5"]], unit="백만원, %"), "Sales were 5 in 2023.", "unit_unclear"),
    (grid([["Item", "2023 vs 2022"], ["Sales", "5%"]]), "Sales were 5% in 2023.", "year_range"),
    (
        {
            **grid([["Item", "2023"], ["Sales", "100"]], page=1, unit="$"),
            **grid([["Item", "2023"], ["Sales", "250"]], page=2),
        },
        "Sales were $100 in 2023.",
        "several_cells",
    ),
]


@pytest.mark.parametrize(("table", "text", "reason"), UNSURE)
def test_undecidable_sentence_is_review(table: Any, text: str, reason: str) -> None:
    out = _bind(table, text)
    assert out["status"] == "REVIEW"
    assert reason in {r for c in out["checks"] for r in c["reasons"]}


# 뜻은 맞지만 지금 규칙으로는 확인하지 못해 멈추는 문장. 통과로 바뀌면 이 목록에서 옮긴다.
CORRECT_BUT_HELD = [
    (KO, "2023년 매출은 1,576백만원으로 증가했습니다."),
    (KO, "2023년 실적입니다. 매출은 1,576백만원입니다."),
    (KO, "매출은 1,400백만원에서 1,576백만원이 됐습니다."),
    (EN, "Revenue increased to $5,200 million in 2023 from $4,800 million in 2022."),
    (EN, "Revenue and net income were $5,200 million and $610 million in 2023, respectively."),
    (grid([["구분", "2023"], ["매출", "500"], ["직원 수", "120"]], unit="백만원"), "2023년 직원 수는 120명입니다."),
]


@pytest.mark.parametrize(("table", "text"), CORRECT_BUT_HELD)
def test_known_false_holds(table: Any, text: str) -> None:
    assert _bind(table, text)["status"] == "REVIEW"


# 문장은 맞지만 표가 연도나 단위를 말하지 않아 멈추는 경우. 이름을 채우면 통과한다
HELD_BY_BLANK = [
    (BARE, "Sales {{cell:t1.r2.c2}}", {"year", "unit"}),
    (BARE, "Sales: 100 / Profit: 200", {"year", "unit"}),
    (grid([["Region", "2023"], ["Seoul", "100"]]), "Seoul was 100 in 2023.", {"unit"}),
    (grid([["Item", "Budget"], ["Sales", "$100"]]), "Budget sales were $100.", {"year"}),
    (grid([["Sales", "$100"]], title="2023"), "Sales were $100 in 2023.", {"column"}),
]


@pytest.mark.parametrize(("table", "text", "blank"), HELD_BY_BLANK)
def test_correct_sentence_is_held_only_by_blank_names(table: Any, text: str, blank: set[str]) -> None:
    out = _bind(table, text)
    assert out["status"] == "REVIEW"
    assert {r for c in out["checks"] for r in c["reasons"]} == {f"{b}_blank" for b in blank}


def test_slot_pointing_at_a_label_cell_is_not_a_value() -> None:
    assert _bind(KO, "매출은 {{cell:t1.r1.c2}}입니다.")["status"] == "REVIEW"


def test_unverified_number_wins_over_meaning() -> None:
    out = _bind(KO, "2022년 매출은 1,576백만원, 영업이익은 9,999백만원입니다.")
    assert out["status"] == "UNBOUND_NUMBER"
    assert {w["code"] for w in out["warnings"]} == {"UNBOUND_NUMBER", "MISMATCH"}


def test_same_input_same_output() -> None:
    assert _bind(KO, WRONG[0][1]) == _bind(KO, WRONG[0][1])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("백만원", nm.Unit("KRW", 10**6)),
        ("단위: 천 달러", nm.Unit("USD", 10**3)),
        ("$ in millions", nm.Unit("USD", 10**6)),
        ("in thousands", nm.Unit(None, 10**3)),
        ("millions of dollars", nm.Unit("USD", 10**6)),
        ("%", nm.Unit("%", None)),
        ("매출", None),
        ("백만원, %", None),
    ],
)
def test_parse_unit(text: str, expected: nm.Unit | None) -> None:
    assert nm.parse_unit(text) == expected


# ------------------------------------------------------------ 실제 공개 표(정답지 72칸)


def _gold_tables() -> dict[str, dict[str, dict[str, Any]]]:
    units: dict[str, Any] = {"percent": "%", "percentage points": "%p", "thousands of households": "thousands"}
    tables: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for line in GOLD.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        in_title = set(re.findall(r"\b(?:19|20)\d{2}\b", row["table"]))
        tables[row["table"]][row["cell_id"].replace("/", ".")] = {
            "value": row["printed"].replace("^r", "").replace("*", ""),
            "page": row["pdf_page"],
            "table": 1,
            "axes": {
                "rows": row["row_label"],
                "cols": [re.sub(r"\s*\((?:thousands|±)\)", "", p.strip()) for p in row["column"].split("·")],
                "year": int(next(iter(in_title))) if len(in_title) == 1 else None,
                "unit": units.get(row["unit"], row["unit"]),
            },
        }
    return tables


def _gold_sentence(cell: dict[str, Any], slot: str) -> str:
    axes = nm.CellAxes.from_mapping(cell["axes"])
    unit = cell["axes"]["unit"]
    number = f"${slot}" if "dollars" in unit else slot
    number += {"%": "%", "%p": " percentage points", "thousands": " thousand", "millions of dollars": " million"}.get(
        unit, ""
    )
    when = f" in {axes.year}" if axes.year else ""
    return f"The {' '.join(reversed(axes.cols))} for {axes.rows[0]} was {number}{when}."


def test_real_tables_pass_right_cell_and_block_neighbours() -> None:
    right: Counter[str] = Counter()
    swapped: Counter[str] = Counter()
    for cells in _gold_tables().values():
        for cid, cell in cells.items():
            out = ncl.bind(_gold_sentence(cell, f"{{{{cell:{cid}}}}}"), cells)
            blank = [r for c in out["checks"] for r in c["reasons"]]
            right[out["status"] + (f":{','.join(blank)}" if blank else "")] += 1
            here = cid.rsplit(".", 2)[1:]
            for other in cells:
                there = other.rsplit(".", 2)[1:]
                if (here[0] == there[0]) != (here[1] == there[1]):  # 같은 행의 다른 열, 같은 열의 다른 행
                    swapped[ncl.bind(_gold_sentence(cell, f"{{{{cell:{other}}}}}"), cells)["status"]] += 1
    # 증감률 두 열은 제목의 연도가 둘(2022 and 2023)이라 연도 칸이 비고, 그래서 맞는 문장도 REVIEW 다
    assert right == {"BOUND": 62, "REVIEW:year_blank": 10}
    assert swapped == {"MISMATCH": 730, "UNBOUND_NUMBER": 30}
