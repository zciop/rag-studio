"""Excel 직접 계산: 병합·다중 머리글·숨김 행·저장된 수식·날짜 체계·통화·회계연도·읽기 전용 SQL."""

import io
import re
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.utils.datetime import MAC_EPOCH

from rag_studio.adapters.parsers import parse
from rag_studio.adapters.xlsx_layout import currency_of, header_unit, sheet_unit
from rag_studio.app import create_app
from rag_studio.runtime import sheet_sql, structured_xlsx
from rag_studio.runtime.structured_csv import Query
from rag_studio.runtime.xlsx_table import TableOptions, date_parts, read_table, text_number
from rag_studio.settings import Settings

from .test_structured_xlsx import upload


def save(book: Workbook) -> bytes:
    output = io.BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def sheet_of(rows: list[list[Any]], title: str = "매출") -> tuple[Workbook, Any]:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = title
    for row in rows:
        sheet.append(row)
    return book, sheet


def with_cache(raw: bytes, cells: dict[str, str]) -> bytes:
    """openpyxl은 수식 결과를 저장하지 않으므로 Excel이 남기는 <v> 값을 직접 넣는다."""
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(output, "w") as target:
        for item in source.infolist():
            body = source.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = body.decode()
                for ref, value in cells.items():
                    text, count = re.subn(
                        rf'(<c r="{ref}"[^>]*>\s*<f>[^<]*</f>)\s*<v\s*/>|(<c r="{ref}"[^>]*>\s*<f>[^<]*</f>)\s*<v></v>',
                        lambda m, v=value: f"{m[1] or m[2]}<v>{v}</v>",
                        text,
                    )
                    assert count == 1, ref
                body = text.encode()
            target.writestr(item, body)
    return output.getvalue()


def add_merge(raw: bytes, ref: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(output, "w") as target:
        for item in source.infolist():
            body = source.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                merges = f'</sheetData><mergeCells count="1"><mergeCell ref="{ref}"/></mergeCells>'
                body = body.replace(b"</sheetData>", merges.encode())
            target.writestr(item, body)
    return output.getvalue()


def ask(raw: bytes, operation: str, column: str | None = None, sheet: str = "매출", **kw: Any) -> dict[str, Any]:
    options = TableOptions.model_validate(kw.pop("options", {}))
    query = Query.model_validate({"operation": operation, "column": column, **kw})
    return structured_xlsx.execute(raw, sheet, query, options=options)


FILL = {"merged": "fill"}


def merged_report() -> bytes:
    book, sheet = sheet_of(
        [
            ["2025년 실적 (단위: 천원)", None, None, None],
            ["지역", "매출", None, "인원"],
            [None, "상반기", "하반기", None],
            ["서울", 10, 20, 7],
            [None, 30, 40, None],
            ["부산", 5, 6, 3],
        ]
    )
    for ref in ("A1:D1", "A2:A3", "B2:C2", "D2:D3", "A4:A5", "D4:D5"):
        sheet.merge_cells(ref)
    return save(book)


def test_multi_row_header_and_merged_labels_keep_cell_provenance():
    raw = merged_report()
    options = {**FILL, "header_row": 2, "header_rows": 2}
    table = read_table(raw, "매출", TableOptions.model_validate(options))
    assert table.columns == ["지역", "매출 / 상반기", "매출 / 하반기", "인원"]
    assert table.suggestion == (2, 2) and table.sheet_unit and table.sheet_unit.scale == 1000
    result = ask(raw, "sum", "매출 / 상반기", options=options, filters=[{"column": "지역", "value": "서울"}])
    assert result["value"] == "40" and result["value_cells"] == ["B4", "B5"]
    grouped = ask(raw, "sum", "매출 / 하반기", options=options, group_by="지역")
    seoul = next(g for g in grouped["groups"] if g["key"] == "서울")
    assert seoul["value"] == "60" and seoul["group_cells"] == ["A4", "A4"]


def test_merged_number_is_counted_once_and_never_split():
    raw = merged_report()
    options = {**FILL, "header_row": 2, "header_rows": 2}
    result = ask(raw, "sum", "인원", options=options)
    assert result["value"] == "10" and result["value_cells"] == ["D4", "D6"] and result["matched_rows"] == 3
    assert ask(raw, "avg", "인원", options=options)["value"] == "5"
    with pytest.raises(ValueError, match="병합된 값"):
        ask(raw, "sum", "인원", options=options, filters=[{"column": "매출 / 상반기", "value": "30"}])
    with pytest.raises(ValueError, match="병합 칸 채우기"):
        ask(raw, "count", options={"header_row": 2})


def test_hidden_rows_and_total_rows_are_disclosed():
    book, sheet = sheet_of([["품목", "금액"], ["A", 1], ["B", 2], ["C", 4], ["합계", 7]])
    sheet.row_dimensions[3].hidden = True
    raw = save(book)
    everything = ask(raw, "sum", "금액")
    assert everything["value"] == "14" and everything["layout"]["hidden_rows_used"] == 1
    assert everything["layout"]["total_rows_used"] == [5]
    assert ask(raw, "sum", "금액", options={"last_row": 4})["value"] == "7"
    visible = ask(raw, "sum", "금액", options={"last_row": 4, "hidden_rows": "exclude"})
    assert visible["value"] == "5" and visible["record_numbers"] == [2, 4]


def test_stored_formula_results_are_checked_before_use():
    book, _ = sheet_of([["품목", "수량", "단가", "금액"], ["A", 2, 1.5, "=B2*C2"], ["B", 3, 2, "=B3*C3"]])
    raw = save(book)
    cached = {"formulas": "cached"}
    with pytest.raises(ValueError, match="저장된 수식 결과 사용"):
        ask(raw, "sum", "금액")
    with pytest.raises(ValueError, match="저장된 수식 결과가 없어요"):
        ask(raw, "sum", "금액", options=cached)
    assert ask(raw, "sum", "수량", options=cached)["value"] == "5"  # 다른 열의 문제는 이 답에 영향이 없다
    good = ask(with_cache(raw, {"D2": "3", "D3": "6"}), "sum", "금액", options=cached)
    assert good["value"] == "9" and good["layout"]["formula_cells_used"] == 2
    assert good["layout"]["formula_unverified"] == []
    with pytest.raises(ValueError, match="D3 셀.*달라요"):
        ask(with_cache(raw, {"D2": "3", "D3": "600"}), "sum", "금액", options=cached)


def test_unsupported_and_external_formulas():
    book, _ = sheet_of([["금액", "외부"], ["=ROUND(1.26,1)", "='[1]원본'!A1"]])
    raw = with_cache(save(book), {"A2": "1.3", "B2": "9"})
    result = ask(raw, "sum", "금액", options={"formulas": "cached"})
    assert result["value"] == "1.3" and result["layout"]["formula_unverified"] == ["A2"]
    with pytest.raises(ValueError, match="다른 파일"):
        ask(raw, "sum", "외부", options={"formulas": "cached"})


@pytest.mark.parametrize("mac", [False, True])
def test_both_excel_date_systems_give_the_same_day(mac: bool):
    book, _ = sheet_of([["날짜", "금액"], [date(2024, 12, 31), 1], [datetime(2025, 4, 1, 9, 30), 2]])
    if mac:
        book.epoch = MAC_EPOCH
        book, sheet = book, book.active
        assert sheet is not None
        sheet["A2"], sheet["A3"] = date(2024, 12, 31), datetime(2025, 4, 1, 9, 30)
    raw = save(book)
    table = read_table(raw, "매출")
    assert table.date_system == ("1904" if mac else "1900")
    assert [v[0] for _, v in table.rows] == ["2024-12-31", "2025-04-01 09:30:00"]
    later = [{"column": "날짜", "op": "gt", "value": "2024-12-31"}]
    assert ask(raw, "sum", "금액", filters=later)["value"] == "2"
    assert ask(raw, "count", filters=[{"column": "날짜", "op": "lte", "value": "2025-04-01"}])["value"] == "2"
    assert ask(raw, "count", filters=[{"column": "날짜", "value": "2024-12-31 00:00:00"}])["value"] == "1"
    assert ask(raw, "max", "날짜")["value"] == "2025-04-01 09:30:00"


def test_early_1900_serials_match_excel():
    book, _ = sheet_of([["날짜"], [1], [59], [61]])
    sheet = book.active
    assert sheet is not None
    for ref in ("A2", "A3", "A4"):
        sheet[ref].number_format = "yyyy-mm-dd"
    assert [v[0] for _, v in read_table(save(book), "매출").rows] == ["1900-01-01", "1900-02-28", "1900-03-01"]


def test_fiscal_year_needs_an_explicit_naming_rule():
    assert date_parts(date(2025, 3, 31), 4, "start") == ["2025", "2025-Q1", "2025-03", "FY2024", "FY2024-Q4"]
    assert date_parts(date(2025, 4, 1), 4, "end")[3:] == ["FY2026", "FY2026-Q1"]
    assert date_parts(date(2025, 12, 1), 1, None)[3:] == ["FY2025", "FY2025-Q4"]
    with pytest.raises(ValueError, match="회계연도"):
        TableOptions(fiscal_start_month=4)
    book, _ = sheet_of([["날짜", "금액"], [date(2025, 3, 31), 1], [date(2025, 4, 1), 2], [None, 4]])
    options = {"date_column": "날짜", "fiscal_start_month": 4, "fiscal_label": "start"}
    result = ask(save(book), "sum", "금액", options=options, group_by="날짜.fiscal_year")
    assert {g["key"]: g["value"] for g in result["groups"]} == {"": "4", "FY2024": "1", "FY2025": "2"}
    assert result["groups"][1]["group_cells"] == ["A2"]
    broken, _ = sheet_of([["날짜"], ["작년 봄"]])
    with pytest.raises(ValueError, match="A2 셀을 날짜로"):
        ask(save(broken), "count", options={"date_column": "날짜"})


def test_mixed_currencies_are_never_added_together():
    book, sheet = sheet_of([["국가", "금액"], ["한국", 1000], ["한국", 500], ["미국", 3]])
    for ref, code in (("B2", '"₩"#,##0'), ("B3", '"₩"#,##0'), ("B4", '"$"#,##0')):
        sheet[ref].number_format = code
    raw = save(book)
    with pytest.raises(ValueError, match="통화"):
        ask(raw, "sum", "금액")
    won = ask(raw, "sum", "금액", filters=[{"column": "국가", "value": "한국"}])
    assert won["value"] == "1500" and won["measure"]["currency"] == "KRW"
    grouped = ask(raw, "sum", "금액", group_by="국가")
    assert grouped["value"] is None
    assert {g["key"]: (g["value"], g["currency"]) for g in grouped["groups"]} == {
        "한국": ("1500", "KRW"),
        "미국": ("3", "USD"),
    }
    assert ask(raw, "count")["value"] == "3"


def test_units_and_number_formats():
    assert currency_of("[$¥-804]#,##0") == "CNY" and currency_of('#,##0"원"') == "KRW"
    assert currency_of("[Red]#,##0") is None and currency_of("0.0%") is None
    unit = header_unit("매출(백만원)")
    assert unit is not None and (unit.currency, unit.scale) == ("KRW", 1_000_000)
    assert header_unit("비고(참고)") is None
    note = sheet_unit(["실적표", "(in thousands of USD)"])
    assert note is not None and (note.currency, note.scale) == ("USD", 1000)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("₩1,200", ("1200", "KRW", False)),
        ("(300)", ("-300", None, False)),
        ("△50.5", ("-50.5", None, False)),
        ("12.5%", ("0.125", None, True)),
        ("$1,234.50", ("1234.50", "USD", False)),
        ("1,200원", ("1200", "KRW", False)),
        ("0012", None),
        ("1,2,3", None),
        ("약 300", None),
        ("(300", None),
        ("-(300)", None),
        ("2025-01-01", None),
    ],
)
def test_text_numbers_are_read_only_when_unambiguous(raw: str, expected: Any):
    assert text_number(raw) == expected


def test_text_number_columns_convert_all_or_nothing():
    book, _ = sheet_of([["금액", "코드"], ["₩1,200", "7"], ["(200)", "없음"], [None, "8"], [50, "9"]])
    raw = save(book)
    result = ask(
        raw, "sum", "금액", options={"text_numbers": True}, filters=[{"column": "금액", "op": "not_empty", "value": ""}]
    )
    assert result["value"] == "1050"
    assert read_table(raw, "매출", TableOptions(text_numbers=True)).converted == ["금액"]
    with pytest.raises(ValueError, match="수치"):
        ask(raw, "sum", "금액")


# ---------------------------------------------------------------- 읽기 전용 SQL


def sql_book() -> bytes:
    book, _ = sheet_of(
        [["지역", "금액", "날짜"]]
        + [[("서울", "부산")[i % 2], (i + 1) / 10, date(2025, i % 12 + 1, 3)] for i in range(10)]
    )
    people = book.create_sheet("담당")
    for row in (["지역", "이름"], ["서울", "김"], ["부산", "이"]):
        people.append(row)
    secret = book.create_sheet("비밀")
    secret.append(["값"])
    secret.sheet_state = "hidden"
    return save(book)


def run(sql: str, raw: bytes | None = None, **options: Any) -> dict[str, Any]:
    sheets = [{"sheet": "매출", "options": options}] + ([] if raw else [{"sheet": "담당", "alias": "p"}])
    return sheet_sql.execute(raw or sql_book(), sheet_sql.SqlRequest.model_validate({"sheets": sheets, "sql": sql}))


def test_sql_is_exact_and_points_back_to_rows():
    result = run(
        "SELECT p.이름, sum(m.금액) AS s FROM 매출 m JOIN p ON m.지역 = p.지역 WHERE m.금액 > 0.2 GROUP BY 1 ORDER BY 1"
    )
    assert result["rows"] == [["김", "2.4"], ["이", "2.8"]] and result["approximate"] is False
    assert result["source_rows"]["m"] == {"sheet": "매출", "rows": list(range(4, 12)), "total": 8}
    assert result["source_rows"]["p"]["rows"] == [2, 3]
    assert run("SELECT avg(금액) FROM 매출")["approximate"] is True
    assert run("SELECT count(*) FROM 매출 WHERE 날짜 >= DATE '2025-09-01'")["rows"] == [["2"]]
    nested = run("WITH t AS (SELECT 지역, sum(금액) s FROM 매출 GROUP BY 1) SELECT 지역 FROM t WHERE s > 2.7")
    assert nested["rows"] == [["부산"]] and nested["source_rows"] is None


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE 매출",
        "SELECT 1 FROM 매출; SELECT 2 FROM 매출",
        "INSERT INTO 매출 VALUES (1)",
        "UPDATE 매출 SET 금액 = 1",
        "COPY 매출 TO '/tmp/x.csv'",
        "ATTACH '/tmp/x.db'",
        "PRAGMA database_list",
        "SET threads = 4",
        "INSTALL httpfs",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM '/etc/passwd'",
        "SELECT * FROM glob('*')",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM 비밀",
        "SELECT getenv('HOME') FROM 매출",
        "SELECT current_setting('home_directory') FROM 매출",
        "SELECT repeat('x', 100000000) FROM 매출",
        "SELECT (SELECT content FROM read_text('/etc/passwd')) FROM 매출",
        "WITH RECURSIVE r AS (SELECT 1 a UNION ALL SELECT a + 1 FROM r) SELECT * FROM r, 매출",
        "SELECT * FROM 매출 USING SAMPLE 2",
        "SELECT COLUMNS('금.*') FROM 매출",
        "SELECT 1",
        "SELEC 1",
        "SELECT 없는열 FROM 매출",
    ],
)
def test_sql_allows_only_plain_reads_of_selected_sheets(sql: str):
    with pytest.raises(ValueError):
        run(sql)


def test_sql_stops_runaway_queries_and_caps_rows():
    many = ", ".join(f"매출 t{i}" for i in range(12))
    request = sheet_sql.SqlRequest.model_validate(
        {"sheets": [{"sheet": "매출"}], "sql": f"SELECT count(*) FROM {many}"}
    )
    with pytest.raises(ValueError, match="멈췄어요"):
        sheet_sql.execute(sql_book(), request, timeout=0.3)
    result = run("SELECT a._row FROM 매출 a, 매출 b, 매출 c, 매출 d")
    assert len(result["rows"]) == sheet_sql.MAX_RESULT and result["truncated"] is True


def test_sql_refuses_values_that_would_mislead():
    raw = merged_report()
    options = {**FILL, "header_row": 2, "header_rows": 2}
    assert run("SELECT sum(\"매출 / 상반기\") FROM 매출 WHERE 지역 = '서울'", raw, **options)["rows"] == [["40"]]
    with pytest.raises(ValueError, match="병합된 수치"):
        run("SELECT sum(인원) FROM 매출", raw, **options)
    book, sheet = sheet_of([["금액"], [1], [2]])
    sheet["A2"].number_format, sheet["A3"].number_format = '"₩"0', '"$"0'
    mixed = save(book)
    assert [r[1] for r in run("SELECT * FROM 매출 ORDER BY _row", mixed)["rows"]] == ["1 KRW", "2 USD"]
    assert run('SELECT max("금액.USD"), sum("금액.KRW") FROM 매출', mixed)["rows"] == [["2", "1"]]
    for sql in (
        "SELECT sum(금액) FROM 매출",
        "SELECT max(금액) FROM 매출",
        "SELECT max(금액) FROM (SELECT * FROM 매출)",
        "SELECT max(b) FROM 매출 AS t(a, b, c, d)",
        "WITH t(a, b, c, d) AS (SELECT * FROM 매출) SELECT max(b) FROM t",
        "SELECT max(a) FROM (SELECT * FROM 매출) AS t(x, a, b, c)",
        "SELECT * FROM 매출 UNION SELECT * FROM 매출",
    ):
        with pytest.raises(ValueError):
            run(sql, mixed)


def test_text_percentages_are_marked_and_never_mixed():
    book, _ = sheet_of([["비율", "섞임"], ["12.5%", "12.5%"], ["30%", "30"]])
    raw = save(book)
    options = {"text_numbers": True}
    result = ask(raw, "sum", "비율", options=options)
    assert result["value"] == "0.425" and result["measure"]["percent"] is True
    with pytest.raises(ValueError, match="수치"):
        ask(raw, "sum", "섞임", options=options)


def test_ordinary_words_are_not_currencies():
    for text in ("원화", "만원정", "Euro", "Euros"):
        assert currency_of(f'#,##0"{text}"') == ("KRW" if "원" in text else "EUR")
    assert currency_of('0"인원"') is None and currency_of('#,##0"천원"') == "KRW"
    assert (
        header_unit("매출(회원)") is None
        and header_unit("신청(직원)") is None
        and header_unit("(Neurology)") is None
        and header_unit("관중(원정)") is None
    )
    book, sheet = sheet_of([["매출(회원)"], [3]])
    sheet["A2"].number_format = '"$"0'
    assert ask(save(book), "sum", "매출(회원)")["measure"]["currency"] == "USD"


def test_date_filters_treat_equal_moments_alike():
    book, sheet = sheet_of(
        [["날짜", "글자"], [datetime(2025, 1, 1), "2025-01-01T09:00"], [datetime(2025, 1, 1, 9), "x"]]
    )
    raw = save(book)

    def count(column: str, op: str, value: str) -> str:
        return ask(raw, "count", filters=[{"column": column, "op": op, "value": value}])["value"]

    assert count("날짜", "gte", "2025-01-01 00:00") == "2" and count("날짜", "gt", "2025-01-01 00:00") == "1"
    assert count("날짜", "gt", "2025-01-01") == "0" and count("날짜", "lte", "2025-01-01") == "2"
    assert count("글자", "eq", "2025-01-01T09:00") == "1" and count("글자", "ne", "2025-01-01T09:00") == "1"
    assert count("날짜", "eq", "2025-01-01T09:00") == "1"
    assert count("날짜", "eq", "2025-01-01 25:00") == "0"


def test_whole_column_merge_does_not_block_reading():
    book, sheet = sheet_of([["지역", "금액"], ["서울", 1]])
    # openpyxl로 병합하면 빈 칸까지 전부 기록된다. Excel처럼 병합 범위만 적는다.
    raw = add_merge(save(book), "E1:E1048576")
    assert "서울" in parse("xlsx", raw).text
    assert ask(raw, "sum", "금액", options=FILL)["value"] == "1"


def test_sql_evidence_names_only_rows_behind_the_result():
    top = run("SELECT * FROM 매출 ORDER BY 금액 DESC LIMIT 1")
    assert top["rows"][0][0] == "11" and top["source_rows"]["매출"]["rows"] == [11]
    assert [c["name"] for c in top["columns"]] == ["_row", "지역", "금액", "날짜"]
    assert run("SELECT 금액 * 2 AS x FROM 매출 WHERE x > 1.9")["source_rows"]["매출"]["rows"] == [11]
    assert run("SELECT 지역, sum(금액) FROM 매출 GROUP BY 1 HAVING sum(금액) > 2.7")["source_rows"] is None
    assert run("SELECT DISTINCT 지역 FROM 매출")["source_rows"]["매출"]["total"] == 10
    grouped = run("SELECT 지역 FROM 매출 GROUP BY 지역")["rows"]
    assert sorted(run("SELECT 지역 FROM 매출 GROUP BY ALL")["rows"]) == sorted(grouped)
    assert run("SELECT 지역 FROM 매출 GROUP BY GROUPING SETS ((지역))")["source_rows"]["매출"]["total"] == 10
    assert run("SELECT sum(금액) OVER () FROM 매출 LIMIT 1")["source_rows"] is None
    assert run("SELECT sum(금액) OVER () FROM 매출")["source_rows"]["매출"]["total"] == 10


def test_sql_result_names_may_repeat_the_sheet_name():
    by_alias = run("SELECT 지역, sum(금액) AS 매출 FROM 매출 GROUP BY 지역 ORDER BY 매출 DESC")["rows"]
    assert by_alias == run("SELECT 지역, sum(금액) AS 합 FROM 매출 GROUP BY 지역 ORDER BY 합 DESC")["rows"]
    assert run("WITH 합계 AS (SELECT sum(금액) AS 합계 FROM 매출) SELECT 합계 FROM 합계")["rows"]
    for sql in ("SELECT 매출 AS 매출 FROM 매출", "SELECT 1 AS 매출, 매출 FROM 매출", "SELECT t, 1 AS t FROM 매출 AS t"):
        with pytest.raises(ValueError, match="표 이름"):
            run(sql)


def test_sql_evidence_of_a_large_join_stays_inside_the_engine():
    book, _ = sheet_of([["V"], *([n] for n in range(3000))], "S")
    request = sheet_sql.SqlRequest.model_validate({"sheets": [{"sheet": "S"}], "sql": "SELECT count(*) FROM S a, S b"})
    result = sheet_sql.execute(save(book), request)
    assert result["rows"] == [["9000000"]] and result["source_rows"]["b"]["total"] == 3000


def test_sql_cannot_reach_columns_through_the_whole_row():
    book, sheet = sheet_of([["V", "W"], [7, 1], [None, 1], [3, 1]], "S")
    sheet.merge_cells("A2:A3")
    raw = save(book)
    for sql in (
        "SELECT sum(V) FROM S",
        "SELECT sum((S).V) FROM S",
        "SELECT sum(S['V']) FROM S",
        "SELECT sum((t).V) FROM S AS t",
        "SELECT S FROM S",
        "SELECT sum(x) FROM (SELECT * RENAME (V AS x) FROM S)",
        "SELECT count(*) FROM S NATURAL JOIN S AS t",
    ):
        request = {"sheets": [{"sheet": "S", "options": FILL}], "sql": sql}
        with pytest.raises(ValueError):
            sheet_sql.execute(raw, sheet_sql.SqlRequest.model_validate(request))


def test_join_and_sql_disclose_totals_formulas_and_currencies():
    book, sheet = sheet_of([["국가", "금액", "반올림"], ["한국", 5, "=ROUND(1.26,1)"], ["미국", 3, "=ROUND(2.26,1)"]])
    sheet["B2"].number_format, sheet["B3"].number_format = '"₩"0', '"$"0'
    sheet.append(["합계", 8, 1])
    names = book.create_sheet("이름")
    for row in (["국가", "표시"], ["한국", "KR"], ["미국", "US"], ["합계", "ALL"]):
        names.append(row)
    raw = with_cache(save(book), {"C2": "1.3", "C3": "2.3"})
    base: dict[str, Any] = {"left_sheet": "매출", "right_sheet": "이름", "left_key": "국가", "right_key": "국가"}
    base["left_options"] = {"formulas": "cached"}
    query = {"operation": "sum", "column": "left.반올림"}
    joined = structured_xlsx.execute_join(raw, structured_xlsx.JoinQuery.model_validate({**base, "query": query}))
    assert joined["value"] == "4.6" and joined["layouts"][0]["total_rows_used"] == [4]
    assert joined["layouts"][0]["formula_unverified"] == ["C2", "C3"]
    query = {"operation": "sum", "column": "left.금액", "group_by": "right.표시"}
    grouped = structured_xlsx.execute_join(raw, structured_xlsx.JoinQuery.model_validate({**base, "query": query}))
    assert grouped["value"] is None
    assert {g["key"]: g["currency"] for g in grouped["groups"]} == {"KR": "KRW", "US": "USD", "ALL": None}
    base["right_key"], query["group_by"] = "표시", "right.국가"
    book2, left = sheet_of([["국가", "금액"], ["KR", 5], ["US", 7]])
    left["B2"].number_format = '"$"0'
    right = book2.create_sheet("이름")
    for row in (["표시", "국가"], ["KR", "g1"], ["US", "g1"]):
        right.append(row)
    mixed = structured_xlsx.execute_join(
        save(book2), structured_xlsx.JoinQuery.model_validate({**base, "query": query})
    )
    assert mixed["groups"][0]["value"] == "12" and mixed["groups"][0]["currency_missing"] is True
    notes = run("SELECT sum(반올림) FROM 매출", raw, formulas="cached")["layouts"][0]
    assert notes["total_rows_used"] == [4] and notes["formula_unverified"] == ["C2", "C3"]


def test_engine_api_options_sql_and_isolation(tmp_path: Path, migrated_url: str):
    app = create_app(
        Settings(data_dir=tmp_path / "data", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        with TestClient(app) as client:
            pid, endpoint = upload(client, app, merged_report())
            base = f"/api/v1/projects/{pid}" + endpoint
            params = {"sheet": "매출", "merged": "fill", "header_row": 2, "header_rows": 2}
            schema = client.get(base, params=params).json()["data"]
            assert schema["layout"]["merged_ranges"] == 6 and schema["layout"]["sheet_unit"] == "천원"
            body = {"operation": "sum", "column": "인원"}
            assert client.post(base + ":query", params=params, json=body).json()["data"]["value"] == "10"
            bad = client.get(base, params={**params, "fiscal_start_month": 4})
            assert bad.status_code == 422 and bad.json()["error"]["code"] == "TABLE_INVALID"
            options = {"merged": "fill", "header_row": 2, "header_rows": 2}
            sql = {"sheets": [{"sheet": "매출", "options": options}], "sql": "SELECT count(*) FROM 매출"}
            assert client.post(base + ":sql", json=sql).json()["data"]["rows"] == [["3"]]
            assert client.post(base + ":sql", json={**sql, "sql": "DROP TABLE 매출"}).status_code == 422
            other = client.post("/api/v1/projects", json={"name": "other"}).json()["data"]["id"]
            assert client.post(f"/api/v1/projects/{other}{endpoint}:sql", json=sql).status_code == 404
    finally:
        app.state.db.engine.dispose()
