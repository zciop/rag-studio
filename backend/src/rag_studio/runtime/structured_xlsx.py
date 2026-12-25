"""Read-only, explicitly selected Excel sheet calculations with physical cell provenance."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..adapters.xlsx_layout import cell_text
from . import cell_evidence, structured_csv
from .xlsx_table import MAX_BYTES as MAX_BYTES
from .xlsx_table import MAX_CELLS as MAX_CELLS
from .xlsx_table import MAX_COLUMNS as MAX_COLUMNS
from .xlsx_table import Table, TableOptions, read_table


def read(
    data: bytes, sheet_name: str | None, header_row: int = 1
) -> tuple[list[str], list[str], list[tuple[int, list[str]]]]:
    if not 1 <= header_row <= 100:
        raise ValueError("머리글 행은 1~100 사이에서 선택하세요")
    table = read_table(data, sheet_name, TableOptions.model_validate({"header_row": header_row}))
    return table.sheets, table.columns, table.rows


def _usable(table: Table, column: str, rows: Iterable[int] | None = None) -> None:
    """이 열의 값을 계산에 써도 되는지 확인한다. 확인하지 못한 셀이 하나라도 있으면 멈춘다."""
    letter = table.letters[column]
    for row in rows if rows is not None else [n for n, _ in table.rows]:
        if reason := table.problems.get((row, letter)):
            raise ValueError(f"{letter}{row} 셀을 계산에 쓸 수 없어요 — {reason}")


def _plain_date(query: structured_csv.Query, columns: list[str], rows: list[tuple[int, list[str]]]) -> Any:
    """날짜 셀은 '2025-01-01 09:00:00'으로 읽는다. 같은 때를 다르게 적은 조건을 이 표기에 맞춘다."""

    def fixed(f: structured_csv.Where) -> structured_csv.Where:
        value = f.value.strip()
        if f.op not in ("eq", "ne") or f.column not in columns or not structured_csv.is_day(value):
            return f
        index = columns.index(f.column)
        if any(v[index] == value for _, v in rows):
            return f  # 글자로 적힌 날짜는 적힌 그대로 비교한다
        return f.model_copy(update={"value": cell_text(datetime.fromisoformat(value))})

    return query.model_copy(update={"filters": [fixed(f) for f in query.filters]})


def _currency(table: Table, column: str, rows: Iterable[int]) -> list[str | None]:
    letter = table.letters[column]
    return sorted({table.currencies.get((row, letter)) for row in rows}, key=lambda code: code or "")


def execute(
    data: bytes,
    sheet_name: str,
    query: structured_csv.Query,
    header_row: int = 1,
    options: TableOptions | None = None,
) -> dict[str, Any]:
    options = options or TableOptions.model_validate({"header_row": header_row})
    return execute_table(read_table(data, sheet_name, options), query)


def execute_table(table: Table, query: structured_csv.Query) -> dict[str, Any]:
    columns, rows, letters = table.columns, table.rows, table.letters
    query = _plain_date(query, columns, rows)
    for name in [f.column for f in query.filters] + ([query.group_by] if query.group_by is not None else []):
        if name in letters:
            _usable(table, name)
    measure = query.column if query.operation != "count" else None
    selection = structured_csv.execute(columns, rows, query.model_copy(update={"operation": "count", "column": None}))
    buckets = [g["record_numbers"] for g in selection.get("groups", [])] or [selection["record_numbers"]]
    repeated: set[int] = set()
    unit: dict[str, Any] = {}
    if measure is not None and measure in letters:
        _usable(table, measure, selection["record_numbers"])
        letter = letters[measure]
        for bucket in buckets:
            inside = set(bucket)
            for row in bucket:
                anchor = table.filled.get((row, letter))
                if anchor is None:
                    continue
                # 병합된 수치는 한 번만 센다. 첫 칸이 조건·그룹 밖이면 어느 쪽 값인지 정할 수 없다.
                if anchor[1] != letter or anchor[0] not in inside:
                    raise ValueError(
                        f"{letter}{row} 셀은 {anchor[1]}{anchor[0]}과 병합된 값이라 이 조건으로 나눠 계산할 수 없어요"
                    )
                repeated.add(row)
        if query.operation in ("sum", "avg", "min", "max"):
            codes = [_currency(table, measure, set(bucket) - repeated) for bucket in buckets]
            if any(len([c for c in found if c]) > 1 for found in codes):
                raise ValueError("서로 다른 통화가 섞여 있어요 — 통화별로 조건이나 그룹을 나눠 주세요")
            known = sorted({c for found in codes for c in found if c})
            declared = table.units.get(measure)
            unit = {
                "currency": known[0] if len(known) == 1 else declared.currency if declared and not known else None,
                "currency_missing": any(len(found) > 1 for found in codes),
                "unit": declared.text if declared else None,
                "scale": declared.scale if declared else 1,
                "percent": measure in table.percents,
                "sheet_unit": table.sheet_unit.text if table.sheet_unit else None,
            }
            if declared and declared.currency and known and known != [declared.currency]:
                raise ValueError("열 제목의 통화와 셀 표시 형식의 통화가 달라요 — 원본을 확인하세요")
    result = structured_csv.execute(columns, rows, query, repeated)
    if len({c for bucket in buckets for c in _currency(table, measure, bucket) if c} if unit and measure else ()) > 1:
        # 그룹마다 통화가 하나씩이면 그룹 값은 맞지만 전체를 더한 값은 뜻이 없다.
        result["value"] = None
        for group in result["groups"]:
            found = [c for c in _currency(table, measure or "", group["record_numbers"]) if c]
            group["currency"] = found[0] if found else None

    def cells(numbers: list[int]) -> list[str]:
        return [f"{letters[measure]}{row}" for row in numbers if row not in repeated] if measure else []

    group_by = query.group_by
    measure_letter = letters[measure] if measure else None

    def evidence_for(numbers: list[int]) -> list[dict[str, Any]]:
        """값 셀마다 좌표·신뢰도·검증 여부. 검증 안 된 수식 결과는 사람 검토 보류(답에 쓰지 않음)."""
        items: list[dict[str, Any]] = []
        if measure_letter is None:
            return items
        for row in numbers:
            if row in repeated:
                continue
            address = f"{measure_letter}{row}"
            row_at, col_at = cell_evidence.parse_address(address)
            is_formula = (row, measure_letter) in table.formulas
            verified = (not is_formula) or bool(table.formulas.get((row, measure_letter)))
            items.append(
                cell_evidence.judge_cell(
                    row=row_at,
                    col=col_at,
                    sheet=table.sheet,
                    address=address,
                    field=measure,
                    confidence=1.0 if verified else None,
                    verified=verified,
                )
            )
        return items

    for group in result.get("groups", []) if group_by is not None else []:
        group["group_cells"] = [_origin(table, letters[group_by or ""], row) for row in group["record_numbers"]]
        group["value_cells"] = cells(group["record_numbers"])
        group["cell_evidence"] = evidence_for(group["record_numbers"])
    used = {letters[n] for n in (measure, group_by, *(f.column for f in query.filters)) if n is not None}
    numbers = result["record_numbers"]
    evidence = evidence_for(numbers)
    return {
        **result,
        "sheet": table.sheet,
        "header_row": table.options.header_row,
        "value_cells": cells(numbers),
        "cell_evidence": evidence,
        "cell_evidence_summary": cell_evidence.summarize(evidence),
        "filter_columns": {f.column: letters[f.column] for f in query.filters},
        "numeric_scope": "decimal of openpyxl-decoded cell value; "
        + ("stored formula results, never executed" if table.formulas else "no formula evaluation"),
        **({"measure": unit} if unit else {}),
        "layout": used_cells(table, numbers, used),
    }


def used_cells(table: Table, rows: Iterable[int], letters: set[str]) -> dict[str, Any]:
    """답에 들어간 숨긴 행·합계 행·병합 칸·수식 결과. 화면이 결과 옆에 알린다."""
    numbers = set(rows)
    formulas = [
        (row, letter) for row in sorted(numbers) for letter in sorted(letters) if (row, letter) in table.formulas
    ]
    return {
        "hidden_rows_used": len(set(table.hidden_rows) & numbers),
        "merged_cells_used": sum((row, letter) in table.filled for row in numbers for letter in letters),
        "total_rows_used": sorted(set(table.total_rows) & numbers)[:50],
        "formula_cells_used": len(formulas),
        "formula_unverified": [f"{letter}{row}" for row, letter in formulas if not table.formulas[row, letter]][:200],
    }


def _origin(table: Table, letter: str, row: int) -> str:
    """병합으로 채운 칸은 값이 실제로 적힌 첫 칸을 근거로 가리킨다."""
    source = table.filled.get((row, letter))
    return f"{source[1]}{source[0]}" if source else f"{letter}{row}"


class JoinQuery(BaseModel):
    """Exact inner join of two visible sheets; the right key must be unique."""

    model_config = ConfigDict(extra="forbid")
    left_sheet: str = Field(min_length=1, max_length=128)
    right_sheet: str = Field(min_length=1, max_length=128)
    left_header_row: int = Field(1, ge=1, le=100)
    right_header_row: int = Field(1, ge=1, le=100)
    left_key: str = Field(min_length=1, max_length=2000)
    right_key: str = Field(min_length=1, max_length=2000)
    left_options: TableOptions | None = None
    right_options: TableOptions | None = None
    query: structured_csv.Query


def _check_join(
    left: Table,
    right: Table,
    query: structured_csv.Query,
    joined: list[int],
    result: dict[str, Any],
    pairs: dict[int, int],
) -> None:
    def locate(name: str, rows: list[int]) -> tuple[Table, str, list[int]]:
        side, column = name.split(".", 1)
        return (left, column, rows) if side == "left" else (right, column, [pairs[n] for n in rows])

    for name in [f.column for f in query.filters] + ([query.group_by] if query.group_by is not None else []):
        _usable(*locate(name, joined))
    if query.operation == "count" or query.column is None:
        return
    for bucket in [g["record_numbers"] for g in result.get("groups", [])] or [result["record_numbers"]]:
        table, column, rows = locate(query.column, bucket)
        _usable(table, column, rows)
        if any((row, table.letters[column]) in table.filled for row in rows):
            raise ValueError("병합된 수치 열은 시트를 연결해 계산할 수 없어요")
        if len([c for c in _currency(table, column, rows) if c]) > 1:
            raise ValueError("서로 다른 통화가 섞여 있어요 — 통화별로 조건이나 그룹을 나눠 주세요")
    for group in result.get("groups", []):
        table, column, rows = locate(query.column, group["record_numbers"])
        found = _currency(table, column, rows)
        group["currency"] = next((c for c in found if c), None)
        group["currency_missing"] = len(found) > 1  # 통화가 둘이면 위에서 멈췄으므로 남는 것은 표시 없는 칸이다
    table, column, rows = locate(query.column, result["record_numbers"])
    if len([c for c in _currency(table, column, rows) if c]) > 1:
        result["value"] = None


def execute_join(data: bytes, request: JoinQuery) -> dict[str, Any]:
    if request.left_sheet == request.right_sheet:
        raise ValueError("서로 다른 두 시트를 선택하세요")
    left = read_table(
        data, request.left_sheet, request.left_options or TableOptions(header_row=request.left_header_row)
    )
    right = read_table(
        data, request.right_sheet, request.right_options or TableOptions(header_row=request.right_header_row)
    )
    left_cols, left_rows, right_cols, right_rows = left.columns, left.rows, right.columns, right.rows
    if request.left_key not in left_cols or request.right_key not in right_cols:
        raise ValueError("존재하는 연결 열을 선택하세요")
    _usable(left, request.left_key)
    _usable(right, request.right_key)
    li = left_cols.index(request.left_key)
    ri = right_cols.index(request.right_key)
    lookup: dict[str, tuple[int, list[str]]] = {}
    for row_no, values in right_rows:
        key = values[ri]
        if not key:
            continue
        if key in lookup:
            raise ValueError("연결 시트의 키에 중복이 있어요 — 고유한 열을 선택하세요")
        lookup[key] = (row_no, values)
    columns = [*(f"left.{name}" for name in left_cols), *(f"right.{name}" for name in right_cols)]
    rows: list[tuple[int, list[str]]] = []
    pairs: dict[int, int] = {}
    for row_no, values in left_rows:
        key = values[li]
        if key and key in lookup:
            right_no, right_values = lookup[key]
            pairs[row_no] = right_no
            rows.append((row_no, [*values, *right_values]))
    query = _plain_date(request.query, columns, rows)
    result = structured_csv.execute(columns, rows, query)
    _check_join(left, right, query, [n for n, _ in rows], result, pairs)

    def cell_for(name: str, left_no: int) -> dict[str, str]:
        side, col = name.split(".", 1)
        if side == "left":
            return {"sheet": request.left_sheet, "cell": _origin(left, left.letters[col], left_no)}
        return {"sheet": request.right_sheet, "cell": _origin(right, right.letters[col], pairs[left_no])}

    def value_cells(numbers: list[int]) -> list[dict[str, str]]:
        column = request.query.column
        if request.query.operation == "count" or column is None:
            return []
        return [cell_for(column, n) for n in numbers]

    for group in result.get("groups", []):
        group["value_cells"] = value_cells(group["record_numbers"])
        if request.query.group_by is not None:
            group["group_cells"] = [cell_for(request.query.group_by, n) for n in group["record_numbers"]]
    named = [n for n in (request.query.column, query.group_by, *(f.column for f in query.filters)) if n is not None]
    numbers = result["record_numbers"]

    def notes(table: Table, side: str, key: str, used_rows: list[int]) -> dict[str, Any]:
        used = {table.letters[key]} | {table.letters[n[len(side) :]] for n in named if n.startswith(side)}
        return {"sheet": table.sheet, **used_cells(table, used_rows, used)}

    return {
        **result,
        "layouts": [
            notes(left, "left.", request.left_key, numbers),
            notes(right, "right.", request.right_key, [pairs[n] for n in numbers]),
        ],
        "left_sheet": request.left_sheet,
        "right_sheet": request.right_sheet,
        "left_rows": len(left_rows),
        "right_rows": len(right_rows),
        "joined_rows": len(rows),
        "unmatched_left_rows": len(left_rows) - len(rows),
        "value_cells": value_cells(result["record_numbers"]),
        "join_pairs": [
            {
                "left_row": n,
                "right_row": pairs[n],
                "left_key_cell": cell_for(f"left.{request.left_key}", n),
                "right_key_cell": cell_for(f"right.{request.right_key}", n),
            }
            for n in result["record_numbers"]
        ],
        "join_scope": "inner; exact nonempty key; unique right key; "
        + ("stored formula results, never executed" if left.formulas or right.formulas else "no formula evaluation"),
    }
