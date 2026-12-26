"""Bounded workbook ingestion, with worksheet/cell provenance and no formula execution."""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from ..runtime import cell_evidence
from .parsers import ParsedBlock, ParseError, ParseResult, assemble

if TYPE_CHECKING:
    from .xlsx_layout import SheetLayout

MAX_EXPANDED = 64 * 1024 * 1024
MAX_SHEETS = 64
MAX_ROWS = 20000
MAX_COLUMNS = 256
MAX_CELLS = 500000


def validate_archive(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 4096 or sum(x.file_size for x in members) > MAX_EXPANDED:
                raise ParseError("XLSX_LIMIT", "Excel 압축 해제 크기 또는 구성 파일 수 한도를 넘었어요")
            names = {x.filename for x in members}
            if not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names):
                raise ParseError("FILE_DISGUISED", "Excel 통합 문서 구조가 아니에요")
            if any(x.flag_bits & 1 for x in members) or len(names) != len(members):
                raise ParseError("XLSX_INVALID", "암호화되거나 중복된 구성 파일이 있어요")
            if any("vbaproject" in n.lower() for n in names):
                raise ParseError("XLSX_INVALID", "매크로가 포함된 파일은 지원하지 않아요")
            for member in members:
                if member.filename.endswith((".xml", ".rels")):
                    raw = archive.read(member)
                    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                        raise ParseError("XLSX_INVALID", "외부 XML 엔티티 선언은 지원하지 않아요")
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ParseError("FILE_CORRUPT", "Excel 파일이 손상됐어요") from exc


def _cell_value(value: Any) -> str:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    return str(value)


def _cached_values(
    data: bytes, wanted: set[tuple[str, int, int]]
) -> tuple[dict[tuple[str, int, int], Any], set[tuple[str, int, int]]]:
    """Excel이 파일에 저장해 둔 수식 결과와, 결과가 오류값인 칸."""
    out: dict[tuple[str, int, int], Any] = {}
    errors: set[tuple[str, int, int]] = set()
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if not any(title == sheet.title for title, _, _ in wanted):
                continue
            sheet.reset_dimensions()
            for row_no, row in enumerate(sheet.iter_rows(), 1):
                for col, cell in enumerate(row, 1):
                    at = (sheet.title, row_no, col)
                    if at not in wanted or cell.value is None:
                        continue
                    if cell.data_type == "e":
                        errors.add(at)
                    else:
                        out[at] = cell.value
    finally:
        book.close()
    return out, errors


def _formula_basis(
    title: str,
    grid: list[list[tuple[Any, str, str]]],
    cached: dict[tuple[str, int, int], Any],
    errors: set[tuple[str, int, int]],
) -> tuple[set[str], dict[str, str]]:
    """(다시 계산해 같았던 칸, 답에 쓰면 안 되는 칸과 이유). 표 계산 도구와 같은 규칙이다."""
    from ..runtime.xlsx_table import judge_formulas

    values: dict[str, Any] = {}
    formulas: dict[str, Any] = {}
    for row_no, row in enumerate(grid, 1):
        for col, (raw, kind, _) in enumerate(row, 1):
            if raw is None:
                continue
            name = f"{get_column_letter(col)}{row_no}"
            values[name] = raw
            if kind == "f":
                formulas[name] = raw
    if not formulas:
        return set(), {}
    prefix = {f"{get_column_letter(c)}{r}": v for (t, r, c), v in cached.items() if t == title}
    broken = {f"{get_column_letter(c)}{r}" for t, r, c in errors if t == title}
    verified, problems = judge_formulas(formulas, values, prefix, broken)
    return {name for name, ok in verified.items() if ok}, problems


def _label_text(head: list[list[Any]], anchors: dict[tuple[int, int], tuple[int, int]], row_no: int, col: int) -> str:
    """머리글 칸의 글. 묶인 칸은 묶음의 첫 칸을 읽는다."""
    from .xlsx_layout import cell_text

    r, c = anchors.get((row_no, col), (row_no, col))
    value = head[r - 1][c - 1] if r <= len(head) and c <= len(head[r - 1]) else None
    return cell_text(value) if value is not None else ""


def _filled_formulas(
    title: str,
    grid: list[list[tuple[Any, str, str]]],
    problems: dict[str, str],
    saved: dict[tuple[str, int, int], Any],
    broken: set[tuple[str, int, int]],
) -> dict[str, str]:
    """저장된 결과가 없는 수식을 지원하는 산술 범위에서 직접 계산한 값. 하나라도 읽지 못하는 칸을 쓰는 수식은 뺀다."""
    from decimal import Decimal, DecimalException, localcontext

    from ..runtime.excel_formula import Calculator

    cached = {f"{get_column_letter(c)}{r}" for t, r, c in saved if t == title}
    errors = {f"{get_column_letter(c)}{r}" for t, r, c in broken if t == title}
    values: dict[str, Any] = {}
    formulas: set[str] = set()
    for row_no, row in enumerate(grid, 1):
        for col, (raw, kind, _) in enumerate(row, 1):
            if raw is not None:
                name = f"{get_column_letter(col)}{row_no}"
                values[name] = raw
                if kind == "f":
                    formulas.add(name)
    # 저장된 값과 달라 보류한 수식을 거쳐 계산하면 어느 값이 맞는지 알 수 없다.
    unsure = {n for n in problems if n in cached} | errors
    out: dict[str, str] = {}
    for name in sorted(n for n in problems if n not in cached and n not in errors):
        calc = Calculator(values, formulas)
        try:
            with localcontext() as ctx:
                ctx.prec = 50
                number = calc.cell(name)
                if unsure & calc.dependencies.keys():
                    continue
                ctx.prec = 15  # Excel이 보여 주는 유효숫자
                number = +number
            out[name] = str(int(number)) if number == number.to_integral_value() else format(number.normalize(), "f")
        except (ValueError, DecimalException, RecursionError):
            continue
    return out if all(Decimal(v).is_finite() for v in out.values()) else {}


def parse_xlsx(data: bytes, *, fill_formulas: bool = False) -> ParseResult:
    """fill_formulas를 켜면 저장된 결과가 없는 수식 칸을 직접 계산해 채운다(표 다시 읽기)."""
    from .xlsx_layout import header_names, read_layout, suggest_header

    validate_archive(data)
    blocks: list[ParsedBlock] = []
    warnings: list[dict[str, Any]] = []
    detected = False
    hidden_rows = 0
    cells_seen = 0
    formulas: set[tuple[str, int, int]] = set()
    sheets: list[tuple[str, SheetLayout, list[list[tuple[Any, str, str]]]]] = []
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            if len(book.sheetnames) > MAX_SHEETS:
                raise ParseError("XLSX_LIMIT", "시트 수 한도를 넘었어요")
            for sheet in book.worksheets:
                if sheet.sheet_state != "visible":
                    warnings.append({"code": "XLSX_HIDDEN_SHEET", "message": f"숨김 시트 제외: {sheet.title}"})
                    continue
                if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                    raise ParseError("XLSX_LIMIT", "시트 행 또는 열 한도를 넘었어요")
                layout = read_layout(data, str(getattr(sheet, "_worksheet_path", "")))
                # Reset the claimed dimension: never silently drop cells because of an incorrect dimension tag.
                sheet.reset_dimensions()
                grid: list[list[tuple[Any, str, str]]] = []
                for row_no, row in enumerate(sheet.iter_rows(), 1):
                    cells_seen += len(row)
                    if row_no > MAX_ROWS or len(row) > MAX_COLUMNS or cells_seen > MAX_CELLS:
                        raise ParseError("XLSX_LIMIT", "Excel 셀 처리 한도를 넘었어요")
                    grid.append([(cell.value, cell.data_type, cell.number_format) for cell in row])
                    formulas.update(
                        (sheet.title, row_no, col)
                        for col, cell in enumerate(row, 1)
                        if cell.value is not None and cell.data_type == "f"
                    )
                sheets.append((sheet.title, layout, grid))
        finally:
            book.close()
        cached, broken = _cached_values(data, formulas) if formulas else ({}, set())
        mismatched = 0
        confirmed = 0
        for title, layout, grid in sheets:
            recalculated, problems = _formula_basis(title, grid, cached, broken)
            confirmed += len(recalculated)
            filled = _filled_formulas(title, grid, problems, cached, broken) if fill_formulas else {}
            hidden_rows += sum(
                1 for r in layout.hidden_rows if r <= len(grid) and any(v[0] is not None for v in grid[r - 1])
            )
            width = max((len(row) for row in grid), default=0)
            anchors = layout.anchors(len(grid), width) if layout.merges else {}
            head = [[v if kind != "f" else None for v, kind, _ in row] for row in grid[:30]]
            first, lines = suggest_header(head, layout)
            detected = detected or (first, lines) != (1, 1)

            names = header_names(
                [[_label_text(head, anchors, r, c) for c in range(1, width + 1)] for r in range(first, first + lines)]
            )
            by_row: dict[int, list[tuple[int, tuple[int, int]]]] = {}
            for (r, c), anchor in anchors.items():
                # 아래로 묶인 이름표만 채운다. 옆으로 묶인 칸은 첫 칸 하나로 충분하다.
                if r >= first + lines and anchor[1] == c:
                    by_row.setdefault(r, []).append((c, anchor))
            for row_no, row in enumerate(grid, 1):
                parts: dict[int, str] = {}
                meta_cells = []

                def evidence_for(address: str, basis: Any, label: str, value: str, sheet: str) -> dict[str, Any]:
                    """셀 근거 계약: 적힌 값과 다시 계산해 같았던 수식만 검증됨(1.0). 다시 계산하지 못한 저장 결과는
                    답에 쓰되 검증됨으로 올리지 않는다. 결과가 없거나 어긋난 수식과 오류값은 사람 검토로 보류한다."""
                    row_at, col_at = cell_evidence.parse_address(address)
                    checked = basis in ("literal", "recalculated")
                    return cell_evidence.judge_cell(
                        row=row_at,
                        col=col_at,
                        sheet=sheet,
                        address=address,
                        field=label or None,
                        value=value,
                        confidence=1.0 if checked else None,
                        verified=checked,
                        value_basis=basis,
                    )

                for col, (raw, kind, number_format) in enumerate(row, 1):
                    if raw is None:
                        continue
                    addr = f"{get_column_letter(col)}{row_no}"
                    basis: str | None = None
                    if kind == "f":
                        stored = cached.get((title, row_no, col))
                        value = "수식 계산값 미검증" if stored is None else f"{_cell_value(stored)} (저장된 수식 결과)"
                        if addr in filled:
                            basis = "filled_formula"
                            value = f"{filled[addr]} (직접 계산한 수식 결과)"
                        elif addr not in problems:
                            basis = "recalculated" if addr in recalculated else "stored_formula"
                        elif stored is not None:
                            mismatched += 1
                    else:
                        basis = None if kind == "e" else "literal"
                        value = "Excel 오류값" if kind == "e" else _cell_value(raw)
                    label = (names[col - 1] if row_no >= first else "") or get_column_letter(col)
                    parts[col] = f"{addr} ({label}): {value}"
                    ev = evidence_for(addr, basis, label, value, title)
                    meta_cells.append(
                        {
                            "address": addr,
                            "type": kind,
                            "number_format": number_format,
                            "cell_ref": ev["cell_ref"],
                            "field": ev["field"],
                            "confidence": ev["confidence"],
                            "verified": ev["verified"],
                            "needs_human_review": ev["needs_human_review"],
                            "usable_as_evidence": ev["usable_as_evidence"],
                            "reason": ev["reason"],
                            "value_basis": ev["value_basis"],
                            "part": parts[col],
                        }
                    )
                if not parts:
                    continue
                for col, (ar, ac) in by_row.get(row_no, []):
                    source, kind, _ = grid[ar - 1][ac - 1] if ac <= len(grid[ar - 1]) else (None, "n", "")
                    if col not in parts and isinstance(source, str) and kind not in ("f", "e"):
                        origin = f"{get_column_letter(ac)}{ar}"
                        parts[col] = f"{origin} ({names[col - 1] or get_column_letter(col)}): {source}"
                        ev = evidence_for(origin, "literal", names[col - 1] or get_column_letter(col), source, title)
                        meta_cells.append(
                            {
                                "address": origin,
                                "type": kind,
                                "merged_into_row": row_no,
                                "cell_ref": ev["cell_ref"],
                                "field": ev["field"],
                                "confidence": ev["confidence"],
                                "verified": ev["verified"],
                                "needs_human_review": ev["needs_human_review"],
                                "usable_as_evidence": ev["usable_as_evidence"],
                                "reason": ev["reason"],
                                "part": parts[col],
                            }
                        )
                blocks.append(
                    ParsedBlock(
                        f"시트 {title} / 행 {row_no} | " + " | ".join(parts[c] for c in sorted(parts)),
                        kind="table_row",
                        meta={"sheet": title, "row": row_no, "cells": meta_cells}
                        | ({"hidden": True} if row_no in layout.hidden_rows else {}),
                    )
                )
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 — reject unsupported workbook internals rather than fabricating cells
        raise ParseError("XLSX_INVALID", "Excel 통합 문서를 읽지 못했어요") from exc
    if missing := len(formulas) - len(cached):
        warnings.append(
            {"code": "XLSX_FORMULA_UNVERIFIED", "message": f"수식 {missing}개 계산값 제외 — 원본 검증 필요"}
        )
    if formulas and cached:
        warnings.append(
            {
                "code": "XLSX_FORMULA_CACHED",
                "message": f"수식 {len(cached)}개는 Excel이 저장해 둔 결과를 읽었어요"
                f" — 그중 {confirmed}개만 다시 계산해 같은지 확인했어요",
            }
        )
    if mismatched:
        warnings.append(
            {
                "code": "XLSX_FORMULA_MISMATCH",
                "message": f"수식 {mismatched}개는 저장된 결과를 믿을 수 없어 답에 쓰지 않아요 — 원본을 확인하세요",
            }
        )
    if hidden_rows:
        warnings.append({"code": "XLSX_HIDDEN_ROWS", "message": f"숨김 행 {hidden_rows}개도 함께 읽었어요"})
    warnings.append(
        {
            "code": "XLSX_LAYOUT_REVIEW",
            "message": "열 제목 위치를 자동으로 정했어요. 병합 셀·다중 제목·표 범위를 확인하세요."
            if detected
            else "첫 행을 열 제목으로 가정했어요. 병합 셀·다중 제목·표 범위를 확인하세요.",
        }
    )
    if not blocks:
        raise ParseError("FILE_EMPTY", "읽을 수 있는 Excel 셀이 없어요")
    return assemble(blocks, "xlsx.openpyxl", warnings=warnings)
