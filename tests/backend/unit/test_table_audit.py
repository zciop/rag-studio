"""표 내부 산술 항등식 감사(M26)와 잘린 표 알람(M28) — 오프라인·결정론."""

from __future__ import annotations

from decimal import Decimal

from rag_studio.runtime import table_audit as ta


def statuses(result: dict, check: str) -> list[str]:
    return [c["status"] for c in result["checks"] if c["check"] == check]


def checks_of(result: dict, check: str) -> list[dict]:
    return [c for c in result["checks"] if c["check"] == check]


# ---------------------------------------------------------------- 숫자 읽기


def test_parse_number_reads_table_conventions() -> None:
    assert ta.parse_number("1,200") == ta.Number(Decimal("1200"), False, 0, "1,200")
    paren = ta.parse_number("(1,234)")
    tri = ta.parse_number("△32")
    minus = ta.parse_number("−12.5")
    pct = ta.parse_number("25.5%")
    negative_dollar = ta.parse_number("-$1,234.50")
    assert paren is not None and paren.value == Decimal("-1234")
    assert tri is not None and tri.value == Decimal("-32")
    assert minus is not None and minus.value == Decimal("-12.5")
    assert pct is not None and pct.percent is True and pct.decimals == 1
    assert negative_dollar is not None and negative_dollar.value == Decimal("-1234.50")
    won = ta.parse_number("1,234원")
    footnote = ta.parse_number("1,234(a)")
    assert won is not None and won.value == Decimal("1234")
    assert footnote is not None and footnote.value == Decimal("1234")
    assert ta.parse_number("(in millions)") is None
    assert ta.parse_number("Total") is None
    assert ta.parse_number("") is None


def test_dash_as_zero_is_optional() -> None:
    rows = [["Item", "Amount"], ["A", "100"], ["B", "-"], ["Total", "100"]]
    zero = ta.audit_table(rows)
    assert statuses(zero, "total_sum") == ["PASS"]
    strict = ta.audit_table(rows, dash_as_zero=False)
    assert statuses(strict, "total_sum") == ["SKIPPED"]
    assert "숫자로 읽을 수 없는" in strict["checks"][0]["reason"]


# ---------------------------------------------------------------- ① 합계 행 = 세부 행 합


def test_total_sum_pass_with_evidence_and_formula() -> None:
    rows = [
        ["Item", "2023", "2022"],
        ["Sales", "1,200", "1,000"],
        ["Cost", "700", "650"],
        ["Total", "1,900", "1,650"],
    ]
    result = ta.audit_table(rows, name="income", page=4)
    total = checks_of(result, "total_sum")
    assert [c["status"] for c in total] == ["PASS", "PASS"]
    first = total[0]
    assert first["expected"] == "1900" and first["actual"] == "1900" and first["difference"] == "0"
    assert first["formula"] == "B2 + B3 = 1900; B4 = 1900; 차이 0"
    assert first["evidence"]["total_cell"]["address"] == "B4"
    assert [t["address"] for t in first["evidence"]["terms"]] == ["B2", "B3"]
    assert first["evidence"]["column_letter"] == "B"
    assert result["summary"]["status"] == "PASS"


def test_total_sum_mismatch_reports_difference_and_tolerance() -> None:
    rows = [
        ["Item", "2023"],
        ["Sales", "1,520"],
        ["Cost", "700"],
        ["Total", "2,320"],
    ]
    result = ta.audit_table(rows)
    check = checks_of(result, "total_sum")[0]
    assert check["status"] == "MISMATCH"
    assert check["expected"] == "2220" and check["actual"] == "2320" and check["difference"] == "100"
    assert check["tolerance"] == "1.5"  # 반올림 오차: 0.5 + 0.5 + 0.5
    assert result["summary"]["status"] == "MISMATCH"
    assert result["summary"]["mismatch"] == 1


def test_total_sum_tolerance_can_be_overridden() -> None:
    rows = [["Item", "2023"], ["Sales", "1,200.4"], ["Cost", "700.1"], ["Total", "1,900.0"]]
    # 1200.4 + 700.1 = 1900.5 vs 1900.0 → 차이 0.5, 기본 허용(0.05+0.05+0.05=0.15) 밖
    default = ta.audit_table(rows)
    assert default["checks"][0]["status"] == "MISMATCH"
    loose = ta.audit_table(rows, tolerance=Decimal("0.5"))
    assert loose["checks"][0]["status"] == "PASS" and loose["checks"][0]["tolerance"] == "0.5"


def test_named_total_is_only_checked_when_its_noun_matches() -> None:
    rows = [
        ["(In millions)", "2019", "2018"],
        ["Net sales", "1,200", "1,000"],
        ["Cost of sales", "700", "650"],
        ["Total assets", "4,000", "3,200"],  # 위 행들의 합이 아니라 다른 계정 합계
        ["Total operating expenses", "700", "650"],
    ]
    result = ta.audit_table(rows)
    total = checks_of(result, "total_sum")
    assert all(c["status"] == "SKIPPED" for c in total)
    assert any("Total assets" in (c.get("reason") or "") for c in total)


def test_subtotal_then_grand_total_uses_subtotal_as_a_term() -> None:
    rows = [
        ["구분", "2024", "2023"],
        ["매출", "600", "500"],
        ["비용", "400", "350"],
        ["소계", "1,000", "850"],
        ["기타", "100", "90"],
        ["합계", "1,100", "940"],
    ]
    result = ta.audit_table(rows)
    total = checks_of(result, "total_sum")
    assert [c["status"] for c in total] == ["PASS", "PASS", "PASS", "PASS"]
    grand = total[2]
    assert grand["evidence"]["total_cell"]["address"] == "B6"
    assert [t["address"] for t in grand["evidence"]["terms"]] == ["B4", "B5"]


def test_rate_columns_are_not_summed() -> None:
    rows = [
        ["Item", "2023", "2022", "Change (%)"],
        ["Sales", "1,200", "1,000", "20%"],
        ["Cost", "700", "650", "7.7%"],
        ["Total", "1,900", "1,650", "15.2%"],
    ]
    result = ta.audit_table(rows)
    total = checks_of(result, "total_sum")
    assert [c["status"] for c in total] == ["PASS", "PASS"]  # 증감률 열은 합계 검사에서 뺀다
    assert len(checks_of(result, "growth_rate")) == 3


def test_table_without_total_row_is_skipped_with_reason() -> None:
    result = ta.audit_table([["Item", "2023"], ["Sales", "1,200"]])
    total = checks_of(result, "total_sum")
    assert len(total) == 1 and total[0]["status"] == "SKIPPED"
    assert "합계 행" in total[0]["reason"]


# ---------------------------------------------------------------- ② 증감률 = (올해 − 작년) / 작년


def test_growth_rate_in_column_layout() -> None:
    rows = [
        ["구분", "2024년", "2023년", "증감률"],
        ["매출액", "1,500", "1,200", "25%"],
        ["영업이익", "300", "240", "25%"],
        ["합계", "1,800", "1,440", "25%"],
    ]
    result = ta.audit_table(rows)
    growth = checks_of(result, "growth_rate")
    assert [c["status"] for c in growth] == ["PASS", "PASS", "PASS"]
    first = growth[0]
    assert first["expected"] == "25" and first["actual"] == "25" and first["difference"] == "0"
    assert first["evidence"]["orientation"] == "columns"
    assert first["evidence"]["current"]["year"] == 2024 and first["evidence"]["prior"]["year"] == 2023
    assert first["evidence"]["current"]["address"] == "B2" and first["evidence"]["prior"]["address"] == "C2"
    assert first["evidence"]["rate"]["address"] == "D2"
    assert "× 100 = 25%" in first["formula"]


def test_growth_rate_default_tolerance_covers_rounding() -> None:
    rows = [["Item", "2023", "2022", "Change (%)"], ["Cost", "700", "650", "7.7%"]]
    result = ta.audit_table(rows)
    growth = checks_of(result, "growth_rate")[0]
    assert growth["status"] == "PASS"  # 7.6923 → 7.7 반올림
    assert growth["expected"] == "7.6923" and growth["difference"] == "0.0077"
    strict = ta.audit_table(rows, tolerance=Decimal("0"))
    assert checks_of(strict, "growth_rate")[0]["status"] == "MISMATCH"


def test_growth_rate_mismatch_catches_wrong_percent() -> None:
    rows = [["Item", "2023", "2022", "Change (%)"], ["Sales", "1,200", "1,000", "30%"]]
    growth = checks_of(ta.audit_table(rows), "growth_rate")[0]
    assert growth["status"] == "MISMATCH"
    assert growth["expected"] == "20" and growth["actual"] == "30" and growth["difference"] == "10"


def test_growth_rate_row_layout() -> None:
    rows = [
        ["항목", "2024", "2023"],
        ["매출액", "1,500", "1,200"],
        ["증감률", "25%", "-"],
        ["영업이익", "300", "240"],
        ["증감률", "25%", "-"],
    ]
    growth = checks_of(ta.audit_table(rows), "growth_rate")
    assert [c["status"] for c in growth] == ["PASS", "PASS"]
    assert growth[0]["evidence"]["orientation"] == "rate_row"
    assert growth[0]["evidence"]["current"]["address"] == "B2" and growth[0]["evidence"]["prior"]["address"] == "C2"


def test_growth_rate_years_as_rows_layout() -> None:
    rows = [["연도", "매출액", "증감률"], ["2023", "1,200", "20%"], ["2024", "1,500", "25%"]]
    growth = checks_of(ta.audit_table(rows), "growth_rate")
    assert [c["status"] for c in growth] == ["PASS"]
    assert growth[0]["evidence"]["orientation"] == "years_as_rows"
    assert growth[0]["evidence"]["current"]["year"] == 2024 and growth[0]["evidence"]["prior"]["year"] == 2023


def test_growth_rate_skipped_when_prior_is_zero() -> None:
    rows = [["Item", "2023", "2022", "Change (%)"], ["New", "500", "0", "N/A"]]
    growth = checks_of(ta.audit_table(rows), "growth_rate")
    # 증감률 칸이 숫자가 아니면 검사할 칸이 없고, 숫자 0으로 적혀 있으면 0 나눗셈으로 SKIPPED
    assert all(c["status"] == "SKIPPED" for c in growth)
    rows_number = [["Item", "2023", "2022", "Change (%)"], ["New", "500", "0", "0%"]]
    growth2 = checks_of(ta.audit_table(rows_number), "growth_rate")
    assert growth2[0]["status"] == "SKIPPED" and "0" in growth2[0]["reason"]


# ---------------------------------------------------------------- ③ 비중 합 = 100%


def test_share_sum_pass_and_total_row_is_excluded() -> None:
    rows = [
        ["구분", "매출액", "비중 (%)"],
        ["서울", "600", "50.0"],
        ["부산", "360", "30.0"],
        ["대구", "240", "20.0"],
        ["계", "1,200", "100.0"],
    ]
    result = ta.audit_table(rows)
    share = checks_of(result, "share_sum")
    assert len(share) == 1 and share[0]["status"] == "PASS"
    check = share[0]
    assert check["expected"] == "100" and check["actual"] == "100" and check["difference"] == "0"
    assert [t["label"] for t in check["evidence"]["terms"]] == ["서울", "부산", "대구"]
    assert [t["label"] for t in check["evidence"]["excluded_total_rows"]] == ["계"]
    assert check["evidence"]["column_letter"] == "C"


def test_share_sum_rounding_tolerance_and_mismatch() -> None:
    rounded = [["구분", "비중 (%)"], ["A", "33.3"], ["B", "33.3"], ["C", "33.3"]]
    check = checks_of(ta.audit_table(rounded), "share_sum")[0]
    assert check["status"] == "PASS"  # 99.9 vs 100, 반올림 허용 0.15
    assert check["difference"] == "-0.1" and check["tolerance"] == "0.15"
    bad = [["구분", "비중 (%)"], ["A", "50"], ["B", "30"], ["C", "10"]]
    check_bad = checks_of(ta.audit_table(bad), "share_sum")[0]
    assert check_bad["status"] == "MISMATCH" and check_bad["difference"] == "-10"


def test_share_ratio_scale_weights_sum_to_one() -> None:
    rows = [["Item", "Weight"], ["A", "0.2"], ["B", "0.3"], ["C", "0.5"]]
    check = checks_of(ta.audit_table(rows), "share_sum")[0]
    assert check["status"] == "PASS" and check["expected"] == "1" and check["evidence"]["scale"] == "ratio"


def test_share_column_missing_is_skipped() -> None:
    result = ta.audit_table([["Item", "Amount"], ["A", "10"], ["B", "20"]])
    share = checks_of(result, "share_sum")
    assert len(share) == 1 and share[0]["status"] == "SKIPPED"


# ---------------------------------------------------------------- 묶음 감사


def test_audit_tables_summarizes_each_table() -> None:
    tables = [
        {"name": "p1.t1", "page": 1, "rows": [["Item", "2023"], ["A", "10"], ["B", "20"], ["Total", "30"]]},
        {"name": "p2.t1", "page": 2, "rows": [["Item", "2023"], ["A", "10"], ["B", "20"], ["Total", "35"]]},
    ]
    report = ta.audit_tables(tables)
    assert [t["name"] for t in report["tables"]] == ["p1.t1", "p2.t1"]
    assert report["tables"][0]["page"] == 1
    assert report["summary"]["tables"] == 2
    assert report["summary"]["mismatch"] >= 1 and report["summary"]["status"] == "MISMATCH"


# ---------------------------------------------------------------- ④ 잘린 표 알람


def test_continued_markers_english_and_korean() -> None:
    for marker in (
        "(continued)",
        "continued on next page",
        "Continued",
        "Table 2 (continued)",
        "계속",
        "(계속)",
        "계속됨",
        "다음 페이지에 계속",
        "다음 쪽에 계속됨",
    ):
        assert ta.is_continued_marker(marker), marker
    for prose in (
        "매출액이 계속 증가한다",
        "이어지는 표의 열 수",
        "The committee met and reviewed the budget.",
        "Revenue",
    ):
        assert not ta.is_continued_marker(prose), prose


def test_row_number_gap_alarm_finds_missing_10() -> None:
    rows = [["No.", "항목", "값"]]
    for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12):
        rows.append([str(n), f"행{n}", str(n * 10)])
    result = ta.truncation_alarm([{"page": 2, "text": "", "tables": [rows]}])
    assert result["status"] == "ALARM"
    gap = next(a for a in result["alarms"] if a["code"] == "ROW_NUMBER_GAP")
    assert gap["page"] == 2 and gap["evidence"]["missing"] == [10]
    assert gap["evidence"]["column"] == 1 and gap["evidence"]["column_letter"] == "A"


def test_row_number_gap_ignores_non_sequence_columns() -> None:
    rows = [["No.", "값"], ["1", "100"], ["2", "105"], ["3", "130"], ["5", "140"]]
    # 값 열(100,105,130,140)은 1씩 증가하는 번호 열이 아니다
    result = ta.truncation_alarm([{"page": 1, "text": "", "tables": [rows]}])
    gaps = [a for a in result["alarms"] if a["code"] == "ROW_NUMBER_GAP"]
    assert len(gaps) == 1 and gaps[0]["evidence"]["column"] == 1
    clean = [["No.", "값"], ["1", "10"], ["2", "20"], ["3", "30"]]
    assert ta.truncation_alarm([{"page": 1, "text": "", "tables": [clean]}])["status"] == "CLEAR"


def test_column_count_change_alarm_at_continued_boundary() -> None:
    page1 = [["Item", "2023", "2022", "Change (%)"], ["Sales", "1,200", "1,000", "20%"]]
    page2 = [["Item", "2023", "2022"], ["Cost", "700", "650"]]
    result = ta.truncation_alarm(
        [
            {"page": 1, "text": "Item 2023 2022 Change (%)\ncontinued on next page", "tables": [page1]},
            {"page": 2, "text": "Item 2023 2022", "tables": [page2]},
        ]
    )
    codes = [a["code"] for a in result["alarms"]]
    assert "CONTINUED_MARKER" in codes and "COLUMN_COUNT_CHANGE" in codes
    change = next(a for a in result["alarms"] if a["code"] == "COLUMN_COUNT_CHANGE")
    assert change["evidence"]["previous_cols"] == 4 and change["evidence"]["cols"] == 3
    assert change["evidence"]["continued_marker_at_boundary"] is True


def test_column_count_change_needs_linked_tables() -> None:
    page1 = [["Item", "2023", "2022", "Change (%)"], ["Sales", "1,200", "1,000", "20%"]]
    page2 = [["Region", "Store", "Sales"], ["Seoul", "A", "100"]]
    result = ta.truncation_alarm(
        [
            {"page": 1, "text": "Item 2023 2022 Change (%)", "tables": [page1]},
            {"page": 2, "text": "Region Store Sales", "tables": [page2]},
        ]
    )
    assert not any(a["code"] == "COLUMN_COUNT_CHANGE" for a in result["alarms"])


def test_truncation_clear_on_clean_pages() -> None:
    result = ta.truncation_alarm(
        [
            {
                "page": 1,
                "text": "Income table\nItem 2023 2022\nSales 1,200 1,000",
                "tables": [[["Item", "2023", "2022"], ["Sales", "1,200", "1,000"]]],
            }
        ]
    )
    assert result["status"] == "CLEAR" and result["alarms"] == []
    assert result["pages_checked"] == 1 and result["tables_checked"] == 1
