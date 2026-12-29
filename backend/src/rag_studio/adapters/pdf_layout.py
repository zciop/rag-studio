"""표·좌표·읽는 순서를 보존하는 PDF 파서(pdfplumber, 로컬 전용 선택 기능).

- 선으로 그린 표는 행마다 블록 하나로 만들고 칸의 행·열·좌표를 meta에 남긴다. 행 글은 엑셀 표와 같은 꼴
  ('시트 1쪽 표1 / 행 2 | A2 (지역): 서울 | …')이라 표 계산이 PDF 표에도 그대로 쓰인다. 첫 행을 열 이름으로 쓴다.
- 표 밖의 글은 단(열)을 먼저 나눈 뒤 위에서 아래로 읽는다. 단 전체를 가로지르는 줄은 구간을 나눈다.
- 좌표는 쪽 왼쪽 위를 원점으로 하는 PDF 포인트다. 글자가 없는 쪽은 추측하지 않고 OCR 필요로 남긴다.
"""

from __future__ import annotations

import io
from itertools import pairwise
from statistics import median
from typing import Any

from ..runtime.cell_evidence import column_letter, judge_cell
from .parsers import OCR_MIN_CHARS_PER_PAGE, ParsedBlock, ParseError, ParseResult, assemble, open_pdf

PARSER = "pdf.layout"
MAX_PAGES = 1000
_MIN_GUTTER = 9.0  # 단 사이로 볼 최소 빈 폭(pt)
_MIN_COLUMN_LINES = 2
_MIN_COLUMN_WIDTH = 100.0  # 이보다 좁은 쪽은 단이 아니라 선 없는 표의 열로 본다

Word = dict[str, Any]
Line = list[Word]


def _lines(words: list[Word]) -> list[Line]:
    """세로 위치가 겹치는 낱말을 한 줄로 묶는다."""
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"])):
        middle = (w["top"] + w["bottom"]) / 2
        if lines and lines[-1][0]["top"] <= middle <= lines[-1][0]["bottom"]:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _gutter(lines: list[Line]) -> float | None:
    """두 단 사이 빈 공간의 x 좌표. 여러 줄에서 같은 자리가 비어 있을 때만 단으로 본다."""
    gaps = [(a["x1"], b["x0"]) for line in lines for a, b in pairwise(line) if b["x0"] - a["x1"] >= _MIN_GUTTER]
    best: tuple[int, float] | None = None
    for left, right in gaps:
        x = (left + right) / 2
        support = sum(a < x - _MIN_GUTTER / 2 and x + _MIN_GUTTER / 2 < b for a, b in gaps)
        if support >= _MIN_COLUMN_LINES and (best is None or support > best[0]):
            best = (support, x)
    if best is None:
        return None
    x = best[1]
    # 단을 가로지르는 줄이 더 많으면 단이 아니라 낱말 사이가 넓은 글이다.
    crossing = sum(_crosses(line, x) for line in lines)
    if crossing >= best[0]:
        return None
    # 선 없는 표를 세로로 읽으면 항목과 값의 짝이 깨진다. 양쪽 줄이 모두 단을 채울 만큼 길 때만 나눈다.
    for side in (lambda w: w["x1"] <= x, lambda w: w["x0"] >= x):
        spans = [
            (p[0]["x0"], p[-1]["x1"]) for line in lines if not _crosses(line, x) and (p := list(filter(side, line)))
        ]
        widths = [b - a for a, b in spans]
        if not widths or median(widths) < max(_MIN_COLUMN_WIDTH, 0.6 * max(widths)):
            return None
    return x


def _crosses(line: Line, x: float) -> bool:
    left = [w for w in line if w["x1"] <= x]
    right = [w for w in line if w["x0"] >= x]
    if len(left) + len(right) < len(line):
        return True
    return bool(left and right) and right[0]["x0"] - left[-1]["x1"] < _MIN_GUTTER


def _one_sided(lines: list[Line], x: float) -> bool:
    """남은 줄에 왼쪽 단과 나란한 오른쪽 단이 더 없는지."""
    return not any(line[0]["x0"] >= x or line[-1]["x0"] >= x and not _crosses(line, x) for line in lines)


def _ordered(words: list[Word], depth: int = 0) -> list[list[Line]]:
    """읽는 순서대로 나눈 구간. 구간 하나는 한 단 안에서 이어지는 줄 묶음이다."""
    lines = _lines(words)
    x = _gutter(lines) if depth < 3 else None
    if x is None:
        return [lines] if lines else []
    regions: list[list[Line]] = []
    band: list[Word] = []

    def flush() -> None:
        if band:
            regions.extend(_ordered([w for w in band if w["x1"] <= x], depth + 1))
            regions.extend(_ordered([w for w in band if w["x0"] >= x], depth + 1))
            band.clear()

    widest = 0.0  # 지금 단 안에서 본 가장 넓은 줄 사이
    for i, line in enumerate(lines):
        if _crosses(line, x):
            flush()
            regions.append([line])
            continue
        if band:
            space = min(w["top"] for w in line) - max(w["bottom"] for w in band)
            height = line[0]["bottom"] - line[0]["top"]
            # 두 단이 끝난 뒤 넓게 띄우고 나온 짧은 줄은 왼쪽 단의 연속이 아니라 새 본문이다.
            if space > widest + height and _one_sided(lines[i:], x):
                flush()
                regions.extend(_ordered([w for rest in lines[i:] for w in rest], depth + 1))
                break
            widest = max(widest, space)
        else:
            widest = 0.0
        band.extend(line)
    flush()
    # 연달아 나온 전체 폭 줄은 한 문단일 수 있어 다시 합친다.
    merged: list[list[Line]] = []
    for region in regions:
        full = len(region) == 1 and _crosses(region[0], x)
        if merged and full and len(merged[-1]) and all(_crosses(line, x) for line in merged[-1]):
            merged[-1].extend(region)
        else:
            merged.append(region)
    return merged


def _bbox(words: list[Word]) -> list[float]:
    return [
        round(min(w["x0"] for w in words), 1),
        round(min(w["top"] for w in words), 1),
        round(max(w["x1"] for w in words), 1),
        round(max(w["bottom"] for w in words), 1),
    ]


def _paragraphs(lines: list[Line], body: float) -> list[tuple[str, str, list[float]]]:
    """줄 간격이 벌어지거나 글자 크기가 바뀌면 문단을 나눈다. (종류, 글, 좌표)"""
    out: list[tuple[str, str, list[float]]] = []
    current: list[Line] = []

    def size(line: Line) -> float:
        return median(w["bottom"] - w["top"] for w in line)

    def flush() -> None:
        if current:
            text = "\n".join(" ".join(w["text"] for w in line) for line in current)
            large = body > 0 and size(current[0]) >= body * 1.15 and len(current) <= 2 and len(text) <= 120
            out.append(("heading" if large else "text", text, _bbox([w for line in current for w in line])))
            current.clear()

    # 줄 간격이 넓은 문서에서 줄마다 문단이 나뉘지 않도록 그 구간의 보통 간격과 비교한다.
    gaps = [b[0]["top"] - max(w["bottom"] for w in a) for a, b in pairwise(lines)]
    usual = median(gaps) if gaps else 0.0
    for line in lines:
        if current:
            before = current[-1]
            gap = line[0]["top"] - max(w["bottom"] for w in before)
            if (
                gap > max(size(before) * 0.75, usual * 1.4)
                or gap < -size(before)
                or abs(size(line) - size(before)) > 0.12 * body
            ):
                flush()
        current.append(line)
    flush()
    return out


def _table_rows(table: Any, number: int, page_no: int, size: list[float]) -> list[ParsedBlock]:
    blocks = []
    grid = table.extract()
    # 병합된 칸은 좌표가 다음 격자선까지 이어진다. 격자선으로 차지한 행·열 수를 센다.
    boxes = [c for row in table.rows for c in row.cells if c]
    lefts = sorted({round(c[0], 1) for c in boxes})
    tops = sorted({round(c[1], 1) for c in boxes})
    carried: dict[int, dict[str, Any]] = {}
    heads: dict[int, str] = {}
    for row_no, (row, values) in enumerate(zip(table.rows, grid, strict=True), start=1):
        cells = []
        for col, (box, value) in enumerate(zip(row.cells, values, strict=True), start=1):
            if box is None:
                above = carried.get(col)
                if above and above["row"] + above["row_span"] > row_no:
                    cells.append({**above, "anchor_row": above["row"], "row": row_no})
                continue
            cell = {
                "row": row_no,
                "col": col,
                "col_span": max(1, sum(box[0] - 1 <= x < box[2] - 1 for x in lefts)),
                "row_span": max(1, sum(box[1] - 1 <= y < box[3] - 1 for y in tops)),
                "anchor_row": row_no,
                "text": " ".join((value or "").split()),
                "bbox": [round(v, 1) for v in box],
            }
            carried[col] = cell
            cells.append(cell)
        x = [c["bbox"] for c in cells]
        sheet = f"{page_no}쪽 표{number}"
        if row_no == 1:
            heads = {c["col"]: c["text"] for c in cells if c["text"]}
        parts = []
        for c in cells:
            if c["text"]:
                parts.append(_cite(c, sheet, heads.get(c["col"]) or column_letter(c["col"])))
        meta: dict[str, Any] = {"table": number, "row": row_no, "sheet": sheet, "cells": cells, "page_size": size}
        if x:
            meta["bbox"] = [min(b[0] for b in x), min(b[1] for b in x), max(b[2] for b in x), max(b[3] for b in x)]
        if row_no == 1:
            meta["header"] = True
        # 엑셀 표와 같은 행 글로 쓴다. 표 계산(table_answer)이 PDF 표의 칸도 주소로 읽어 정확히 계산한다.
        text = f"시트 {sheet} / 행 {row_no} | " + " | ".join(parts) if parts else ""
        blocks.append(ParsedBlock(text, kind="table_row", page=page_no, meta=meta))
    return blocks


def _cite(cell: dict[str, Any], sheet: str, field: str) -> str:
    """칸 하나를 '주소 (열 이름): 값'으로 쓰고, 글자 층에서 그대로 읽은 칸이라는 판정을 붙인다.

    병합된 칸은 처음 칸의 주소를 쓴다. 같은 값을 다른 주소로 만들어 내지 않는다.
    """
    address = f"{column_letter(cell['col'])}{cell['anchor_row']}"
    field = field[:200]
    part = f"{address} ({field}): {cell['text']}"
    ev = judge_cell(
        row=cell["anchor_row"],
        col=cell["col"],
        sheet=sheet,
        address=address,
        field=field,
        value=cell["text"],
        confidence=1.0,
        verified=True,
        value_basis="literal",
    )
    cell.update(
        address=address,
        cell_ref=ev["cell_ref"],
        field=ev["field"],
        confidence=ev["confidence"],
        verified=ev["verified"],
        needs_human_review=ev["needs_human_review"],
        usable_as_evidence=ev["usable_as_evidence"],
        reason=ev["reason"],
        value_basis=ev["value_basis"],
        part=part,
    )
    return part


def _is_table(table: Any) -> bool:
    """테두리만 있는 상자는 표가 아니다. 두 행·두 열 이상이고 글이 있어야 한다."""
    grid = table.extract()
    filled = sum(bool(v and v.strip()) for row in grid for v in row)
    return len(grid) >= 2 and max(len(row) for row in grid) >= 2 and filled >= 3


def parse_pdf_layout(data: bytes) -> ParseResult:
    import pdfplumber

    if len(open_pdf(data)) > MAX_PAGES:  # 암호·손상 오류는 기본 파서와 같은 코드로 알린다
        raise ParseError("PDF_LIMIT", f"표·좌표 보존 읽기는 {MAX_PAGES}쪽까지 지원해요")
    blocks: list[ParsedBlock] = []
    needs_ocr: list[int] = []
    failed: list[int] = []
    tables = 0
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
        count = len(pdf.pages)
    except Exception as exc:  # noqa: BLE001 — pdfminer의 여러 오류를 자료 오류 하나로 알린다
        raise ParseError("PDF_LAYOUT_FAILED", "표·좌표 보존 방식으로 읽지 못했어요 — 기본 방식을 쓰세요") from exc
    with pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            try:
                size = [round(float(page.width), 1), round(float(page.height), 1)]
                words: list[Word] = page.extract_words(x_tolerance=2, y_tolerance=2)
                found = [t for t in page.find_tables() if _is_table(t)] if page.rects or page.lines else []
            except Exception:  # noqa: BLE001 — 쪽 하나의 실패로 문서 전체를 버리지 않는다
                needs_ocr.append(page_no)
                failed.append(page_no)
                continue
            if sum(len(w["text"]) for w in words) < OCR_MIN_CHARS_PER_PAGE:
                needs_ocr.append(page_no)
            items: list[tuple[float, list[ParsedBlock]]] = []
            for table in found:
                tables += 1
                items.append((table.bbox[1], _table_rows(table, tables, page_no, size)))
            # 표 테두리 안이라도 그려진 칸에 들지 않는 글은 본문으로 남긴다.
            boxes = [c for t in found for row in t.rows for c in row.cells if c]
            outside = [w for w in words if not any(_inside(w, b) for b in boxes)]
            body = median(w["bottom"] - w["top"] for w in outside) if outside else 0.0
            # 표가 글의 흐름을 끊는 자리에 들어가도록 표 위·아래의 글을 따로 읽는다.
            top = 0.0
            for start, rows in [*sorted(items, key=lambda i: i[0]), (float("inf"), [])]:
                part = [w for w in outside if top <= w["top"] < start]
                for region in _ordered(part):
                    for kind, text, box in _paragraphs(region, body):
                        blocks.append(ParsedBlock(text, kind=kind, page=page_no, meta={"bbox": box, "page_size": size}))
                blocks += rows
                top = max(top, start)
            page.close()
    warnings = [
        {
            "code": "PDF_LAYOUT_REVIEW",
            "message": f"표 {tables}개를 행·열로 읽었어요. 선이 없는 표는 일반 글로 읽으니 원문과 비교하세요.",
        }
    ]
    if failed:
        if len(failed) == count:
            raise ParseError("PDF_LAYOUT_FAILED", "표·좌표 보존 방식으로 읽지 못했어요 — 기본 방식을 쓰세요")
        warnings.append({"code": "PDF_PAGE_FAILED", "message": f"읽지 못한 쪽이 있어요: {failed[:20]}"})
    for order, block in enumerate(blocks, start=1):
        block.meta["order"] = order
    return assemble(blocks, PARSER, page_count=count, needs_ocr_pages=needs_ocr, warnings=warnings)


def _inside(word: Word, box: tuple[float, float, float, float]) -> bool:
    x, y = (word["x0"] + word["x1"]) / 2, (word["top"] + word["bottom"]) / 2
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]
