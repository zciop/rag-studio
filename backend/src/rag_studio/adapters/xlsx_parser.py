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


def _cached_values(data: bytes, wanted: set[tuple[str, int, int]]) -> dict[tuple[str, int, int], str]:
    """Excel이 파일에 저장해 둔 수식 결과. 다시 계산하지 않으므로 그 사실을 함께 표시한다."""
    out: dict[tuple[str, int, int], str] = {}
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if not any(title == sheet.title for title, _, _ in wanted):
                continue
            sheet.reset_dimensions()
            for row_no, row in enumerate(sheet.iter_rows(), 1):
                for col, cell in enumerate(row, 1):
                    if (sheet.title, row_no, col) in wanted and cell.value is not None and cell.data_type != "e":
                        out[sheet.title, row_no, col] = _cell_value(cell.value)
    finally:
        book.close()
    return out


def parse_xlsx(data: bytes) -> ParseResult:
    from .xlsx_layout import cell_text, header_names, read_layout, suggest_header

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
        cached = _cached_values(data, formulas) if formulas else {}
        for title, layout, grid in sheets:
            hidden_rows += sum(
                1 for r in layout.hidden_rows if r <= len(grid) and any(v[0] is not None for v in grid[r - 1])
            )
            width = max((len(row) for row in grid), default=0)
            anchors = layout.anchors(len(grid), width) if layout.merges else {}
            head = [[v if kind != "f" else None for v, kind, _ in row] for row in grid[:30]]
            first, lines = suggest_header(head, layout)
            detected = detected or (first, lines) != (1, 1)

            def label_text(row_no: int, col: int, head: Any = head, anchors: Any = anchors) -> str:
                r, c = anchors.get((row_no, col), (row_no, col))
                value = head[r - 1][c - 1] if r <= len(head) and c <= len(head[r - 1]) else None
                return cell_text(value) if value is not None else ""

            names = header_names([[label_text(r, c) for c in range(1, width + 1)] for r in range(first, first + lines)])
            by_row: dict[int, list[tuple[int, tuple[int, int]]]] = {}
            for (r, c), anchor in anchors.items():
                # 아래로 묶인 이름표만 채운다. 옆으로 묶인 칸은 첫 칸 하나로 충분하다.
                if r >= first + lines and anchor[1] == c:
                    by_row.setdefault(r, []).append((c, anchor))
            for row_no, row in enumerate(grid, 1):
                parts: dict[int, str] = {}
                meta_cells = []

                def evidence_for(address: str, kind: str, label: str, value: str, sheet: str) -> dict[str, Any]:
                    """셀 근거 계약: 리터럴 셀만 결정론 대조 통과(1.0). 수식·오류 셀은 사람 검토 보류."""
                    row_at, col_at = cell_evidence.parse_address(address)
                    literal = kind not in ("f", "e")
                    return cell_evidence.judge_cell(
                        row=row_at,
                        col=col_at,
                        sheet=sheet,
                        address=address,
                        field=label or None,
                        value=value,
                        confidence=1.0 if literal else None,
                        verified=literal,
                    )

                for col, (raw, kind, number_format) in enumerate(row, 1):
                    if raw is None:
                        continue
                    addr = f"{get_column_letter(col)}{row_no}"
                    if kind == "f":
                        stored = cached.get((title, row_no, col))
                        value = f"{stored} (저장된 수식 결과)" if stored is not None else "수식 계산값 미검증"
                    else:
                        value = "Excel 오류값" if kind == "e" else _cell_value(raw)
                    label = (names[col - 1] if row_no >= first else "") or get_column_letter(col)
                    parts[col] = f"{addr} ({label}): {value}"
                    ev = evidence_for(addr, kind, label, value, title)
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
                        ev = evidence_for(origin, kind, names[col - 1] or get_column_letter(col), source, title)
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
                "message": f"수식 {len(cached)}개는 Excel이 저장해 둔 결과를 썼어요 — 다시 계산하지 않았어요",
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
