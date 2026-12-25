"""선택한 시트를 계산용 표로 읽는다. 모든 값은 원래 셀 주소를 따라갈 수 있고, 확인하지 못한 값은 계산에 쓰지 않는다.

기본값은 예전과 같다: 병합 셀과 수식이 있는 시트는 거부한다. 사용자가 고른 경우에만 병합 칸을 채우거나
Excel이 저장해 둔 수식 결과를 읽는다. 수식·매크로·외부 링크는 실행하지 않는다.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, DecimalException, localcontext
from typing import Any, Literal

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import MAC_EPOCH
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..adapters.xlsx_layout import (
    SheetLayout,
    Unit,
    address,
    cell_text,
    currency_of,
    header_names,
    header_unit,
    is_percent,
    read_layout,
    sheet_unit,
    suggest_header,
)
from ..adapters.xlsx_parser import MAX_ROWS, MAX_SHEETS, validate_archive
from . import structured_csv

MAX_BYTES = structured_csv.MAX_BYTES
MAX_COLUMNS = structured_csv.MAX_COLUMNS
MAX_CELLS = 500000
MAX_VERIFY = 300000  # 수식 다시 계산에 쓰는 셀 참조 총량
PARTS = ("year", "quarter", "month", "fiscal_year", "fiscal_quarter")


class TableOptions(BaseModel):
    """표를 읽는 방법. 기본값은 엄격한 읽기다."""

    model_config = ConfigDict(extra="forbid")
    header_row: int = Field(default=1, ge=1, le=100)
    header_rows: int = Field(default=1, ge=1, le=5)
    last_row: int | None = Field(default=None, ge=1, le=MAX_ROWS)
    merged: Literal["reject", "fill"] = "reject"
    formulas: Literal["reject", "cached"] = "reject"
    hidden_rows: Literal["include", "exclude"] = "include"
    text_numbers: bool = False
    date_column: str | None = Field(default=None, min_length=1, max_length=2000)
    fiscal_start_month: int = Field(default=1, ge=1, le=12)
    fiscal_label: Literal["start", "end"] | None = None

    @model_validator(mode="after")
    def valid(self) -> TableOptions:
        if self.fiscal_start_month != 1 and self.fiscal_label is None:
            raise ValueError("회계연도를 시작 연도로 부를지 끝나는 연도로 부를지 선택하세요")
        if self.last_row is not None and self.last_row < self.header_row + self.header_rows:
            raise ValueError("마지막 행은 머리글보다 아래여야 해요")
        return self


@dataclass
class Table:
    sheets: list[str]
    sheet: str | None = None
    options: TableOptions = field(default_factory=lambda: TableOptions())
    columns: list[str] = field(default_factory=list)
    letters: dict[str, str] = field(default_factory=dict)  # 열 이름 → 원본 열 문자(파생 열은 원본 날짜 열)
    rows: list[tuple[int, list[str]]] = field(default_factory=list)
    filled: dict[tuple[int, str], tuple[int, str]] = field(default_factory=dict)  # (행, 열 문자) → 병합 첫 칸
    problems: dict[tuple[int, str], str] = field(default_factory=dict)  # 값으로 쓸 수 없는 셀
    formulas: dict[tuple[int, str], bool] = field(default_factory=dict)  # 수식 셀 → 다시 계산해 확인했는지
    currencies: dict[tuple[int, str], str] = field(default_factory=dict)
    percents: set[str] = field(default_factory=set)
    units: dict[str, Unit] = field(default_factory=dict)
    sheet_unit: Unit | None = None
    converted: list[str] = field(default_factory=list)
    hidden_rows: list[int] = field(default_factory=list)
    hidden_columns: list[str] = field(default_factory=list)
    total_rows: list[int] = field(default_factory=list)
    suggestion: tuple[int, int] = (1, 1)
    merged_ranges: int = 0
    date_system: str = "1900"

    def summary(self) -> dict[str, Any]:
        """화면이 보여 주는 표 정보."""
        by_column: dict[str, set[str]] = {}
        for (_, letter), code in self.currencies.items():
            by_column.setdefault(letter, set()).add(code)
        return {
            "header_rows": self.options.header_rows,
            "suggested_header": {"row": self.suggestion[0], "rows": self.suggestion[1]},
            "merged_ranges": self.merged_ranges,
            "hidden_rows": len(self.hidden_rows),
            "hidden_columns": self.hidden_columns,
            "total_rows": self.total_rows[:50],
            "date_system": self.date_system,
            "sheet_unit": self.sheet_unit.text if self.sheet_unit else None,
            "converted_text_columns": self.converted,
            "formula_cells": len(self.formulas),
            "formula_verified": sum(self.formulas.values()),
            "unusable_cells": len(self.problems),
            "column_info": [
                {
                    "name": name,
                    "letter": self.letters[name],
                    "unit": self.units[name].text if name in self.units else None,
                    "currencies": sorted(by_column.get(self.letters[name], ())),
                    "percent": name in self.percents,
                }
                for name in self.columns
            ],
        }


_NUMBER = re.compile(
    r"(?P<open>\()?\s*(?P<sign>[-+−△▲])?\s*(?P<cur>₩|￦|\$|€|£|¥|KRW|USD|EUR|GBP|JPY|CNY)?\s*(?P<sign2>[-−])?"
    r"(?P<num>(?:0|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)(?:\.\d+)?)"
    r"\s*(?P<post>%|원|KRW|USD|EUR|GBP|JPY|CNY)?\s*(?P<close>\))?"
)


def text_number(raw: str) -> tuple[str, str | None, bool] | None:
    """'₩1,200', '(300)', '△50', '12.5%'처럼 글자로 저장된 수를 (수, 통화, 비율인지)로 바꾼다. 애매하면 None."""
    match = _NUMBER.fullmatch(raw.strip())
    if not match or bool(match["open"]) != bool(match["close"]):
        return None
    negatives = sum((bool(match["open"]), match["sign"] not in (None, "+"), bool(match["sign2"])))
    if negatives > 1:
        return None
    number = Decimal(match["num"].replace(",", ""))
    if match["post"] == "%":
        number /= 100
    if negatives:
        number = -number
    currency = currency_of(match["cur"]) or (currency_of(match["post"]) if match["post"] != "%" else None)
    return format(number, "f"), currency, match["post"] == "%"


_DATE = re.compile(r"(\d{4})([-./])(\d{1,2})\2(\d{1,2})\.?(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")


def as_date(raw: str) -> date | None:
    match = _DATE.fullmatch(raw)
    try:
        return date(int(match[1]), int(match[3]), int(match[4])) if match else None
    except ValueError:
        return None


def date_parts(day: date, start_month: int, label: str | None) -> list[str]:
    offset = (day.month - start_month) % 12
    first_year = day.year if day.month >= start_month else day.year - 1
    fiscal = first_year + (1 if label == "end" and start_month != 1 else 0)
    return [
        str(day.year),
        f"{day.year}-Q{(day.month - 1) // 3 + 1}",
        f"{day.year}-{day.month:02d}",
        f"FY{fiscal}",
        f"FY{fiscal}-Q{offset // 3 + 1}",
    ]


def _verify(
    formulas: dict[str, Any], values: dict[str, Any], cached: dict[str, Any], targets: list[str]
) -> tuple[dict[str, bool], dict[str, str]]:
    """저장된 수식 결과를 지원하는 산술 범위에서 다시 계산해 견준다. 다르면 그 값은 쓰지 않는다."""
    from .excel_formula import Calculator

    memo: dict[str, Decimal] = {}
    verified: dict[str, bool] = {}
    bad: dict[str, str] = {}
    spent = 0
    for name in targets:
        verified[name] = False
        stored = cached.get(name)
        if type(stored) not in (int, float) or spent > MAX_VERIFY:
            continue
        calc = Calculator(values, set(formulas))
        calc.cache = memo
        try:
            with localcontext() as ctx:
                ctx.prec = 50
                fresh = calc.cell(name)
        except (ValueError, DecimalException, RecursionError):
            continue
        finally:
            spent += calc.calls
        kept = Decimal(str(stored))
        # Excel은 15자리까지 저장하므로 그 아래 차이는 같은 값이다.
        if abs(fresh - kept) <= max(abs(fresh), abs(kept), Decimal(1)) * Decimal("1e-9"):
            verified[name] = True
        else:
            bad[name] = "저장된 수식 결과가 다시 계산한 값과 달라요"
    return verified, bad


def judge_formulas(
    formulas: dict[str, Any], values: dict[str, Any], cached: dict[str, Any], errors: set[str]
) -> tuple[dict[str, bool], dict[str, str]]:
    """수식 칸마다 (다시 계산해 확인했는가, 쓰면 안 되는 이유). 표 계산과 검색용 글이 같은 규칙을 쓴다."""
    problems: dict[str, str] = {}
    usable: list[str] = []
    for name, value in formulas.items():
        # 배열 수식 등은 openpyxl이 별도 객체로 준다. 글자 수식만 외부 참조를 검사하고 나머지는 원문을 꺼낸다.
        source = str(getattr(value, "text", value) or "")
        if name in errors:
            problems[name] = "Excel 오류값이에요"
        elif re.search(r"\[[^\]]+\][^!]*!|\[\d+\]", source):
            problems[name] = "다른 파일을 참조하는 수식이라 확인할 수 없어요"
        elif cached.get(name) is None:
            problems[name] = "저장된 수식 결과가 없어요 — Excel에서 다시 계산해 저장하세요"
        else:
            usable.append(name)
    verified, bad = _verify(formulas, values, cached, usable)
    return verified, problems | bad


_TOTAL = re.compile(r"(?:총|소|누)?\s*합\s*계|[총소누]\s*계|계|(?:grand |sub)?-?\s?totals?", re.I)


def read_table(data: bytes, sheet_name: str | None, options: TableOptions | None = None) -> Table:
    options = options or TableOptions()
    if len(data) > MAX_BYTES:
        raise ValueError("Excel 직접 계산은 5MB까지 지원해요")
    validate_archive(data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.sheetnames) > MAX_SHEETS:
            raise ValueError("시트 수 한도를 넘었어요")
        visible = [s.title for s in book.worksheets if s.sheet_state == "visible"]
        if sheet_name is None:
            return Table(visible)
        if sheet_name not in visible:
            raise ValueError("표시된 워크시트를 선택하세요")
        sheet = book[sheet_name]
        path = getattr(sheet, "_worksheet_path", None)
        if not isinstance(path, str):
            raise ValueError("시트 구조를 검증하지 못했어요")
        layout = read_layout(data, path)
        if layout.merges and options.merged == "reject":
            raise ValueError("병합 셀이 있는 시트는 직접 계산하지 않아요 — 병합 칸 채우기를 켜면 읽을 수 있어요")
        if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise ValueError("행 또는 열 한도를 넘었어요")
        sheet.reset_dimensions()
        grid: list[list[Any]] = []
        kinds: dict[tuple[int, int], str] = {}
        formats: dict[tuple[int, int], str] = {}
        seen = 0
        for row_no, row in enumerate(sheet.iter_rows(), 1):
            seen += len(row)
            if row_no > MAX_ROWS or len(row) > MAX_COLUMNS or seen > MAX_CELLS:
                raise ValueError("셀 처리 한도를 넘었어요")
            grid.append([cell.value for cell in row])
            for col, cell in enumerate(row, 1):
                if cell.value is None:
                    continue
                if cell.data_type in ("f", "e"):
                    if options.formulas == "reject":
                        raise ValueError(
                            "수식 또는 Excel 오류값이 있는 시트는 직접 계산하지 않아요 — "
                            "저장된 수식 결과 사용을 켜면 읽을 수 있어요"
                        )
                    kinds[row_no, col] = cell.data_type
                if cell.number_format != "General":
                    formats[row_no, col] = cell.number_format
        mac = book.epoch == MAC_EPOCH
    finally:
        book.close()
    table = Table(visible, sheet_name, options, date_system="1904" if mac else "1900")
    table.merged_ranges = len(layout.merges)
    table.suggestion = suggest_header(grid[:30], layout)
    problems = _formulas(data, sheet_name, grid, kinds, table) if kinds else {}
    _build(table, grid, layout, formats, problems)
    return table


def _formulas(
    data: bytes, sheet_name: str, grid: list[list[Any]], kinds: dict[tuple[int, int], str], table: Table
) -> dict[tuple[int, int], str]:
    """수식 칸을 Excel이 저장한 결과로 바꾼다. 결과가 없거나 믿을 수 없으면 이유를 남긴다."""
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    cached: dict[str, Any] = {}
    errors: set[str] = set()
    try:
        sheet = book[sheet_name]
        sheet.reset_dimensions()
        for row_no, row in enumerate(sheet.iter_rows(), 1):
            for col, cell in enumerate(row, 1):
                if (row_no, col) in kinds:
                    cached[address(row_no, col)] = cell.value
                    if cell.data_type == "e":
                        errors.add(address(row_no, col))
    finally:
        book.close()
    values = {
        address(r, c): value for r, row in enumerate(grid, 1) for c, value in enumerate(row, 1) if value is not None
    }
    names = {address(r, c): (r, c) for r, c in kinds}
    formulas = {name: values[name] for name, at in names.items() if kinds[at] == "f"}
    verified, bad = judge_formulas(formulas, values, cached, errors)
    problems = {at: "Excel 오류값이에요" for at in kinds if kinds[at] == "e"}
    problems |= {names[name]: reason for name, reason in bad.items()}
    for name, (r, c) in names.items():
        grid[r - 1][c - 1] = None if (r, c) in problems else cached[name]
        if name in formulas:
            table.formulas[r, get_column_letter(c)] = verified.get(name, False)
    return problems


def _build(
    table: Table,
    grid: list[list[Any]],
    layout: SheetLayout,
    formats: dict[tuple[int, int], str],
    problems: dict[tuple[int, int], str],
) -> None:
    options = table.options
    anchors = layout.anchors(len(grid), MAX_COLUMNS) if layout.merges else {}
    by_row: dict[int, dict[int, tuple[int, int]]] = {}
    for (r, c), anchor in anchors.items():
        by_row.setdefault(r, {})[c] = anchor
    first, last = options.header_row, options.header_row + options.header_rows - 1

    def row_values(row_no: int) -> list[Any]:
        row = list(grid[row_no - 1])
        for col, (ar, ac) in by_row.get(row_no, {}).items():
            source = grid[ar - 1][ac - 1] if ar <= len(grid) and ac <= len(grid[ar - 1]) else None
            if col <= MAX_COLUMNS and (source is not None or (ar, ac) in problems):
                row.extend([None] * (col - len(row)))
                row[col - 1] = source
        return row

    if len(grid) < last:
        raise ValueError("읽을 수 있는 머리글 행이 없어요")
    levels = [[cell_text(v) if v is not None else "" for v in row_values(r)] for r in range(first, last + 1)]
    columns = header_names(levels) if options.header_rows > 1 else levels[0]
    while columns and not columns[-1]:
        columns.pop()
    if not columns or not all(columns) or len(set(columns)) != len(columns):
        row, lines = table.suggestion
        hint = f" (제안: {row}행부터 {lines}줄)" if (row, lines) != (first, options.header_rows) else ""
        raise ValueError("선택한 머리글 행의 비어 있거나 중복된 열 이름을 검토하세요" + hint)
    letters = [get_column_letter(i + 1) for i in range(len(columns))]
    table.columns, table.letters = columns, dict(zip(columns, letters, strict=True))
    table.units = {name: unit for name in columns if (unit := header_unit(name))}
    above = [cell_text(v) for row in grid[: first - 1] for v in row if isinstance(v, str)]
    table.sheet_unit = sheet_unit([*above, *(v for level in levels for v in level)])
    table.hidden_columns = [name for i, name in enumerate(columns, 1) if i in layout.hidden_columns]

    width = len(columns)
    typed: list[list[Any]] = []
    percent: list[list[bool]] = [[] for _ in columns]
    for row_no in range(last + 1, min(len(grid), options.last_row or len(grid)) + 1):
        row = row_values(row_no)
        values = [cell_text(v) if v is not None else "" for v in row]
        own = by_row.get(row_no, {})
        broken = [c for c in range(1, width + 1) if own.get(c, (row_no, c)) in problems]
        # 병합으로만 채워진 줄도 자료 줄이다. 원래 칸이 하나도 없는 줄은 빈 줄로 본다.
        if not broken and not any(v for i, v in enumerate(values, 1) if i not in own):
            continue
        if any(values[width:]):
            raise ValueError("머리글 열 범위 밖의 데이터가 있어요")
        if row_no in layout.hidden_rows:
            table.hidden_rows.append(row_no)
            if options.hidden_rows == "exclude":
                continue
        for col in range(1, width + 1):
            at = own.get(col, (row_no, col))
            letter = letters[col - 1]
            if at != (row_no, col) and col <= len(row):
                table.filled[row_no, letter] = (at[0], get_column_letter(at[1]))
            if at in problems:
                table.problems[row_no, letter] = problems[at]
            value = row[col - 1] if col <= len(row) else None
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if code := currency_of(formats.get(at)):
                    table.currencies[row_no, letter] = code
                percent[col - 1].append(is_percent(formats.get(at)))
        labels = [v for v in values[:width] if v]
        if labels and _TOTAL.fullmatch(labels[0]):
            table.total_rows.append(row_no)
        typed.append((row + [None] * width)[:width])
        table.rows.append((row_no, (values + [""] * width)[:width]))
    table.percents = {name for name, flags in zip(columns, percent, strict=True) if flags and all(flags)}
    if options.text_numbers:
        _convert_text(table, typed)
    if options.date_column is not None:
        _add_date_parts(table, options)


def _convert_text(table: Table, typed: list[list[Any]]) -> None:
    for i, name in enumerate(table.columns):
        found: dict[int, tuple[str, str | None, bool]] = {}
        for at, row in enumerate(typed):
            value = row[i]
            if isinstance(value, str) and value.strip():
                number = text_number(value)
                if number is None:
                    break
                found[at] = number
            elif value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                break
        else:
            plain = any(isinstance(row[i], (int, float)) for row in typed) and name not in table.percents
            if {percent for _, _, percent in found.values()} | ({False} if plain else set()) == {True, False}:
                continue  # '12.5%'와 '30'이 섞이면 30이 비율인지 알 수 없다
            # 열 전체가 수로 읽힐 때만 바꾼다. 일부만 바꾸면 같은 열에 뜻이 다른 값이 섞인다.
            for at, (number, currency, percent) in found.items():
                table.rows[at][1][i] = number
                if percent:
                    table.percents.add(name)
                if currency:
                    table.currencies[table.rows[at][0], table.letters[name]] = currency
            if found:
                table.converted.append(name)


def _add_date_parts(table: Table, options: TableOptions) -> None:
    name = options.date_column or ""
    if name not in table.columns:
        raise ValueError("존재하는 날짜 열을 선택하세요")
    index, letter = table.columns.index(name), table.letters[name]
    added = [f"{name}.{part}" for part in PARTS]
    if set(added) & set(table.columns) or len(table.columns) + len(added) > MAX_COLUMNS:
        raise ValueError("날짜 구분 열을 더할 수 없어요 — 열 이름과 개수를 확인하세요")
    for row_no, values in table.rows:
        raw = values[index]
        if not raw:
            values.extend([""] * len(added))
            continue
        day = as_date(raw)
        if day is None:
            raise ValueError(f"{letter}{row_no} 셀을 날짜로 읽을 수 없어요")
        values.extend(date_parts(day, options.fiscal_start_month, options.fiscal_label))
    table.columns = [*table.columns, *added]
    table.letters.update(dict.fromkeys(added, letter))
