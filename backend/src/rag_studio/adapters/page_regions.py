"""쪽 안에서 구조가 깨질 수 있는 영역을 찾고, 글자층과 좌표만으로 되는 것은 로컬에서 복구한다.

- 영역 종류: scan(글자 없는 쪽), image(글자 없는 그림), chart(선·막대로 그린 도표), formula(수식),
  table(표), columns(여러 단). 좌표는 쪽 왼쪽 위가 원점인 PDF 포인트다.
- need: layout은 로컬에서 복구할 수 있고, image는 그림을 읽는 판독기가 있어야 한다.
- 규칙으로 고른 후보일 뿐 손실을 확정하지 않는다. strength는 규칙이 겹친 정도이며 확률이 아니다.
모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping, Sequence
from itertools import pairwise
from statistics import median
from typing import Any

from ..runtime import table_risk, vl_table
from .parsers import OCR_MIN_CHARS_PER_PAGE, ParsedBlock, ParseError, ParseResult, assemble, open_pdf
from .pdf_layout import (
    Line,
    Word,
    _bbox,
    _gutter,
    _inside,
    _is_table,
    _lines,
    _ordered,
    _paragraphs,
)

VERSION = 1  # 규칙을 바꾸면 올린다. 저장해 둔 분석을 다시 쓰지 않는다
PARSER = "pdf.recovered"
MAX_PAGES = 200
MIN_IMAGE_SHARE = 0.03  # 로고처럼 작은 그림은 보지 않는다
SCAN_SHARE = 0.6
NEEDS_IMAGE = ("scan", "image", "chart", "formula")
_SCORE = {"strong": 3, "medium": 2, "weak": 1}
_MATH_FONT = re.compile(r"(?:^|\+)(?:CM(?:MI|SY|EX)|MSAM|MSBM|Symbol|STIX|.*Math)", re.I)
_MATH = re.compile("[\u2200-\u22ff\u2a00-\u2aff\U0001d400-\U0001d7ff]")
_NUMBER = re.compile(r"[-−(△▲$€£¥₩]*\d[\d,]*(?:\.\d+)?\s?%?\)?")
_YEAR = re.compile(r"(?:FY\s?)?(?:19|20)\d\d")

Box = tuple[float, float, float, float]


def _overlap(a: Box, b: Box) -> float:
    """a에서 b와 겹치는 넓이의 비율."""
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    size = (a[2] - a[0]) * (a[3] - a[1])
    return max(0.0, w) * max(0.0, h) / size if size > 0 else 0.0


def _round(box: Sequence[float]) -> list[float]:
    return [round(float(v), 1) for v in box]


def _text(line: Line) -> str:
    return " ".join(w["text"] for w in line)


def _chunks(line: Line) -> list[Line]:
    """넓게 띄운 자리에서 나눈 조각. 선 없는 표의 칸 후보다."""
    out: list[Line] = [[line[0]]]
    height = median(w["bottom"] - w["top"] for w in line)
    for a, b in pairwise(line):
        if b["x0"] - a["x1"] >= max(9.0, height):
            out.append([])
        out[-1].append(b)
    return out


def _column_cells(rows: Sequence[list[Line]]) -> list[list[str]] | None:
    """줄마다 나눈 조각을 열에 맞춘다. 조각 하나가 두 열에 걸치거나 열 수가 다르면 None(로컬에서 확정하지 않는다)."""
    spans = sorted((c[0]["x0"], c[-1]["x1"]) for row in rows for c in row)
    columns: list[list[float]] = []
    for x0, x1 in spans:
        if columns and x0 < columns[-1][1]:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    if len(columns) < 2:
        return None
    grid = []
    for row in rows:
        cells = [""] * len(columns)
        for c in row:
            at = next(i for i, (x0, x1) in enumerate(columns) if x0 <= c[0]["x0"] < x1)
            if cells[at]:
                return None
            cells[at] = _text(c)
        grid.append(cells)
    return grid


def _is_value(text: str) -> bool:
    return bool(_NUMBER.fullmatch(text.strip())) and not _YEAR.fullmatch(text.strip())


def _borderless(lines: Sequence[Line]) -> list[dict[str, Any]]:
    """선 없이 자리만 맞춘 표. 수가 든 줄이 둘 이상 이어지고 그 위에 머리글이 있다."""
    out, i = [], 0
    split = [_chunks(line) for line in lines]
    numeric = [len(c) >= 3 and sum(_is_value(_text(x)) for x in c) >= 2 for c in split]
    while i < len(lines):
        if not numeric[i]:
            i += 1
            continue
        j = i
        while j < len(lines) and numeric[j]:
            j += 1
        if j - i >= 2:
            head = i
            # 머리글은 표 바로 위에서 여러 조각으로 나뉜 줄이다.
            while head > 0 and i - head < 3 and len(split[head - 1]) >= 2 and not numeric[head - 1]:
                head -= 1
            used = lines[head:j]
            out.append(
                {
                    "bbox": tuple(_bbox([w for line in used for w in line])),
                    "grid": _column_cells(split[head:j]) if head < i else None,
                    "header_rows": i - head,
                }
            )
        i = j
    return out


def _clusters(boxes: Sequence[Box], gap: float = 14.0) -> list[tuple[Box, int]]:
    """가까이 있는 도형을 한 덩어리로 묶는다. (바깥 상자, 도형 수)"""
    groups: list[tuple[list[float], int]] = []
    for box in sorted(boxes, key=lambda b: (b[1], b[0])):
        merged, count = list(box), 1
        rest = []
        for other, n in groups:
            near = (
                merged[0] - gap <= other[2]
                and other[0] <= merged[2] + gap
                and merged[1] - gap <= other[3]
                and other[1] <= merged[3] + gap
            )
            if near:
                merged = [
                    min(merged[0], other[0]),
                    min(merged[1], other[1]),
                    max(merged[2], other[2]),
                    max(merged[3], other[3]),
                ]
                count += n
            else:
                rest.append((other, n))
        groups = [*rest, (merged, count)]
    return [((b[0], b[1], b[2], b[3]), n) for b, n in groups]


def _box(o: Mapping[str, Any]) -> Box:
    return float(o["x0"]), float(o["top"]), float(o["x1"]), float(o["bottom"])


def _charts(page: Any, tables: Sequence[Box], words: Sequence[Word]) -> list[tuple[Box, str]]:
    """표가 아닌 선·막대·곡선 덩어리. 축으로 볼 긴 선과 막대나 곡선이 함께 있어야 한다."""
    area = float(page.width) * float(page.height)
    shapes = [
        (_box(o), kind)
        for kind, found in (("rect", page.rects), ("curve", page.curves), ("line", page.lines))
        for o in found
    ]
    shapes = [
        (b, k)
        for b, k in shapes
        if (b[2] - b[0]) * (b[3] - b[1]) < 0.5 * area and not any(_overlap(_pad(b), t) > 0.5 for t in tables)
    ]
    out = []
    for box, count in _clusters([b for b, _ in shapes]):
        inside = [(b, k) for b, k in shapes if _overlap(_pad(b), box) > 0.9]
        bars = {round(b[3] - b[1], 1) for b, k in inside if k == "rect" and b[2] - b[0] > 3 and b[3] - b[1] > 3}
        curves = sum(k == "curve" for _, k in inside)
        slopes = sum(k == "line" and b[2] - b[0] > 3 and b[3] - b[1] > 3 for b, k in inside)
        if count < 4 or box[2] - box[0] < 80 or box[3] - box[1] < 60 or (len(bars) < 3 and curves + slopes < 3):
            continue
        # 축 이름과 범례를 함께 읽도록 바로 옆의 짧은 글까지 넓힌다.
        near = [_box(w) for w in words if _overlap(_box(w), _pad(box, 24)) > 0.9]
        wide = [box, *near]
        full = (min(b[0] for b in wide), min(b[1] for b in wide), max(b[2] for b in wide), max(b[3] for b in wide))
        out.append((full, "CHART_AXES" if len(bars) >= 3 else "CHART_CURVES"))
    return out


def _pad(b: Box, by: float = 1.0) -> Box:
    return b[0] - by, b[1] - by, b[2] + by, b[3] + by


def _formulas(page: Any, skip: Sequence[Box]) -> list[tuple[Box, str]]:
    """수식 글꼴이나 수학 기호가 모인 줄. 첨자 위치와 분수 구조는 글자층에 남지 않는다."""
    chars = [c for c in page.chars if c["text"].strip()]
    marked = [c for c in chars if _MATH_FONT.search(c.get("fontname") or "") or _MATH.search(c["text"])]
    out = []
    for line in _lines(marked):
        box = tuple(_bbox(line))
        if len(line) < 2 or any(_overlap(box, s) > 0.5 for s in skip):  # type: ignore[arg-type]
            continue
        row = [c for c in chars if c["bottom"] > box[1] - 4 and c["top"] < box[3] + 4]
        if len(line) / len(row) < 0.3:
            continue  # 본문 줄에 기호가 한두 개 섞인 것이다
        out.append((tuple(_bbox(row)), "MATH_SYMBOLS"))
    return out  # type: ignore[return-value]


def _continues(before: Mapping[str, Any] | None, table: Any, height: float) -> bool:
    """앞 쪽 끝에서 이어진 표인지: 앞 표가 쪽 아래에서 끝나고, 이 표가 쪽 위에서 같은 열 자리로 시작한다."""
    if before is None or before["bottom"] < 0.8 * before["height"] or table.bbox[1] > 0.2 * height:
        return False
    first = next((r for r in table.rows if all(r.cells)), None)
    if first is None or len(first.cells) != len(before["edges"]):
        return False
    return all(abs(c[0] - x) <= 3 for c, x in zip(first.cells, before["edges"], strict=True))


def _clean(grid: Sequence[Sequence[str | None]]) -> list[list[str]]:
    return [[" ".join((v or "").split()) for v in row] for row in grid]


def _header_count(rows: Sequence[Sequence[str]]) -> int:
    """수가 든 첫 줄 앞까지가 머리글이다. 연도만 든 줄은 머리글로 본다."""
    for i, row in enumerate(rows):
        if any(_is_value(v) for v in row[1:]):
            return i
    return 0


def _spread(grid: list[list[str]], rows: int) -> list[list[str]]:
    """합쳐진 머리글은 걸친 열마다 되풀이해 적는다. 마지막 머리글 줄은 그대로 둔다."""
    out = [list(r) for r in grid[:rows]]
    for line in out[:-1]:
        for c in range(2, len(line)):
            line[c] = line[c] or line[c - 1]
    return out


def _open(data: bytes) -> Any:
    import pdfplumber

    open_pdf(data)  # 암호·손상 오류는 기본 파서와 같은 코드로 알린다
    try:
        return pdfplumber.open(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 — pdfminer의 여러 오류를 자료 오류 하나로 알린다
        raise ParseError("PDF_LAYOUT_FAILED", "표·좌표 보존 방식으로 읽지 못했어요 — 기본 방식을 쓰세요") from exc


def _read(page: Any, number: int, before: dict[str, Any] | None) -> dict[str, Any]:
    """쪽 하나의 낱말·표·영역. 로컬 복구와 분석이 같은 결과를 쓴다."""
    size = (float(page.width), float(page.height))
    words: list[Word] = page.extract_words(x_tolerance=2, y_tolerance=2)
    chars = sum(len(w["text"]) for w in words)
    tables = [t for t in page.find_tables() if _is_table(t)] if page.rects or page.lines else []
    regions: list[dict[str, Any]] = []

    def add(kind: str, box: Sequence[float], strength: str, reasons: list[str], need: str, **more: Any) -> None:
        regions.append(
            {
                "id": f"p{number}-{kind}-{sum(r['kind'] == kind for r in regions) + 1}",
                "page": number,
                "kind": kind,
                "bbox": _round(box),
                "strength": strength,
                "reasons": reasons,
                "need": need,
                **more,
            }
        )

    area = size[0] * size[1]
    pictures = []
    for im in page.images:
        x0, y0, x1, y1 = _box(im)
        box = (max(0.0, x0), max(0.0, y0), min(size[0], x1), min(size[1], y1))
        if box[2] > box[0] and box[3] > box[1] and (box[2] - box[0]) * (box[3] - box[1]) >= MIN_IMAGE_SHARE * area:
            pictures.append(box)
    text = "\n".join(_text(line) for line in _lines(words))
    if chars < OCR_MIN_CHARS_PER_PAGE:
        drawn = bool(pictures or page.curves or page.rects or page.lines)
        if drawn:
            add("scan", (0, 0, *size), "strong", ["NO_TEXT_LAYER"], "image")
        return {"words": words, "size": size, "tables": [], "loose": [], "regions": regions, "text": text, "last": None}

    boxes: list[Box] = [t.bbox for t in tables]
    ready: list[dict[str, Any]] = []
    last = None
    for t in tables:
        grid = _clean(t.extract())
        reasons = ["RULED_TABLE"]
        continued = t is tables[0] and _continues(before, t, size[1])
        heads = _header_count(grid)
        if continued and before is not None and (heads == 0 or grid[:heads] == before["header"]):
            reasons.append("CONTINUES_FROM_PREVIOUS_PAGE")
            header, body = before["header"], grid[heads:]
        else:
            continued = False
            header, body = _spread(grid, heads), grid[heads:]
        spans = len({len([c for c in r.cells if c]) for r in t.rows}) > 1
        if spans:
            reasons.append("MERGED_CELLS")
        broken = table_risk.assess_page_text("\n".join(" ".join(r) for r in grid))
        if any(s["code"] == "OCR_DIGIT_CONFUSION" and s["weight"] > 1 for s in broken):
            reasons.append("OCR_DIGIT_CONFUSION")
        bad = "OCR_DIGIT_CONFUSION" in reasons
        add("table", t.bbox, "strong" if bad or continued else "medium", reasons, "image" if bad else "layout")
        carried = "\n".join(" ".join(r) for r in header) if continued else ""
        ready.append({"bbox": t.bbox, "header": header, "rows": body, "carried": carried, "region": regions[-1]["id"]})
        first = next((r for r in t.rows if all(r.cells)), None)
        if t is tables[-1] and first is not None:
            last = {
                "bottom": t.bbox[3],
                "height": size[1],
                "edges": [c[0] for c in first.cells],
                "header": header,
            }
    outside = [w for w in words if not any(_inside(w, b) for b in boxes)]
    for found in _borderless(_lines(outside)):
        grid = found["grid"]
        broken = table_risk.assess_page_text("\n".join(" ".join(r) for r in grid or []))
        bad = any(s["code"] == "OCR_DIGIT_CONFUSION" and s["weight"] > 1 for s in broken)
        reasons = ["NO_RULED_LINES", *([] if grid else ["COLUMNS_UNCLEAR"]), *(["OCR_DIGIT_CONFUSION"] if bad else [])]
        local = grid is not None and not bad
        add("table", found["bbox"], "medium" if local else "strong", reasons, "layout" if local else "image")
        if grid is not None and local:
            n = found["header_rows"]
            region = regions[-1]["id"]
            ready.append(
                {"bbox": found["bbox"], "header": _spread(grid, n), "rows": grid[n:], "carried": "", "region": region}
            )
        boxes.append(found["bbox"])
    for box in pictures:
        if (box[2] - box[0]) * (box[3] - box[1]) >= SCAN_SHARE * area:
            signals = table_risk.assess_page_text(text)
            if any(s["code"] == "OCR_DIGIT_CONFUSION" and s["weight"] > 1 for s in signals):
                add("scan", (0, 0, *size), "strong", ["OCR_DIGIT_CONFUSION"], "image")
            continue
        covered = [w for w in words if _inside(w, box)]
        if len(covered) <= 3:
            add("image", box, "medium", ["TEXT_IN_IMAGE_NOT_READ"], "image")
            boxes.append(box)
    for box, why in _charts(page, boxes, words):
        add("chart", box, "strong" if why == "CHART_AXES" else "medium", [why, "VALUES_NOT_LINKED"], "image")
        boxes.append(box)
    for box, why in _formulas(page, boxes):
        add("formula", box, "medium", [why], "image")
        boxes.append(box)
    loose = [w for w in outside if not any(_inside(w, b) for b in boxes)]
    if (x := _gutter(_lines(loose))) is not None:
        sides = [w for w in loose if w["x1"] <= x or w["x0"] >= x]
        add("columns", _bbox(sides), "medium", ["MULTIPLE_COLUMNS"], "layout")
    return {
        "words": words,
        "size": size,
        "tables": ready,
        "regions": regions,
        "text": text,
        "last": last,
    }


def analyze(data: bytes) -> dict[str, Any]:
    """쪽과 영역마다 위험을 매긴다. 복구할 것이 없는 쪽은 risk=none이고 어떤 판독기에도 보내지 않는다."""
    pages: list[dict[str, Any]] = []
    with _open(data) as pdf:
        total = len(pdf.pages)
        before = None
        for number, page in enumerate(pdf.pages[:MAX_PAGES], start=1):
            try:
                got = _read(page, number, before)
            except Exception:  # noqa: BLE001 — 쪽 하나의 실패로 문서 전체를 버리지 않는다
                pages.append({"page": number, "risk": "unknown", "score": None, "size": None, "regions": []})
                before = None
                continue
            finally:
                page.close()
            before = got["last"]
            score = sum(_SCORE[r["strength"]] for r in got["regions"])
            image = any(r["need"] == "image" for r in got["regions"])
            pages.append(
                {
                    "page": number,
                    "risk": "high" if image else "low" if got["regions"] else "none",
                    "score": score,
                    "size": _round(got["size"]),
                    "regions": got["regions"],
                }
            )
    found = [r for p in pages for r in p["regions"]]
    kinds: dict[str, int] = {}
    for r in found:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    return {
        "version": VERSION,
        "page_count": total,
        "checked_pages": len(pages),
        "pages": pages,
        "kinds": kinds,
        "local": sum(r["need"] == "layout" for r in found),
        "image": sum(r["need"] == "image" for r in found),
    }


def region_texts(data: bytes, regions: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """영역 안의 글자층. 판독기가 읽은 값을 이 글과 견준다."""
    out: dict[str, str] = {}
    with _open(data) as pdf:
        for number in sorted({int(r["page"]) for r in regions}):
            page = pdf.pages[number - 1]
            words = page.extract_words(x_tolerance=2, y_tolerance=2)
            for r in (x for x in regions if x["page"] == number):
                box = _pad(tuple(r["bbox"]), 2)
                out[r["id"]] = "\n".join(_text(line) for line in _lines([w for w in words if _inside(w, box)]))
            page.close()
    return out


def recover(data: bytes, replaced: Mapping[str, list[ParsedBlock]] | None = None) -> ParseResult:
    """로컬로 복구한 문서. replaced에 든 영역은 판독기가 읽은 블록으로 바꾸고, 나머지 글은 그대로 둔다.

    표는 엑셀 표와 같은 행 글로 만들어 표 계산이 그대로 읽는다.
    값은 글자층에서 왔고 칸마다 같은 줄의 글자와 다시 견준다.
    """
    replaced = replaced or {}
    blocks: list[ParsedBlock] = []
    needs_ocr: list[int] = []
    tables = 0
    name = last_title = last_unit = ""
    with _open(data) as pdf:
        count = len(pdf.pages)
        if count > MAX_PAGES:
            raise ParseError("PDF_LIMIT", f"표·좌표 보존 읽기는 {MAX_PAGES}쪽까지 지원해요")
        before = None
        for number, page in enumerate(pdf.pages, start=1):
            try:
                got = _read(page, number, before)
            except Exception as exc:  # noqa: BLE001
                raise ParseError(
                    "PDF_LAYOUT_FAILED", f"{number}쪽의 구조를 읽지 못했어요 — 기본 방식을 쓰세요"
                ) from exc
            finally:
                page.close()
            before = got["last"]
            size = _round(got["size"])
            name = name or (_name(got["words"]) if number == 1 else "")
            items: list[tuple[Box, list[ParsedBlock]]] = []
            for t in got["tables"]:
                if t["region"] in replaced:
                    continue
                tables += 1
                above, unit = _title(got["words"], t["bbox"])
                if not unit and t["carried"]:
                    unit = last_unit
                last_unit = unit
                printed = [x for x in (t["carried"], f"({unit})" if unit else "") if x]
                # 이름이 없는 표는 어느 문서의 표인지 알 수 없다. 이어진 표는 앞 표, 그 밖에는 문서 제목을 쓴다.
                title = above or (last_title if t["carried"] else "") or name
                last_title = title
                near = [line for line in _lines(got["words"]) if any(_inside(w, _pad(t["bbox"], 2)) for w in line)]
                source = "\n".join([*printed, *(_text(line) for line in near)])
                rows = vl_table.row_blocks(
                    page=number,
                    number=tables,
                    title=title,
                    unit=unit,
                    header=t["header"],
                    rows=t["rows"],
                    page_text=source,
                )
                shared = {
                    "bbox": _round(t["bbox"]),
                    "page_size": size,
                    "recovery": {"region": t["region"], "reader": "layout", "mode": "LOCAL"},
                }
                items.append(
                    (t["bbox"], [ParsedBlock(x, kind="table_row", page=number, meta=shared | m) for x, m in rows])
                )
            for r in got["regions"]:
                if r["id"] in replaced:
                    items.append((tuple(r["bbox"]), replaced[r["id"]]))
            taken = [b for b, _ in items]
            if (
                not got["words"]
                and not items
                or any(r["kind"] == "scan" and r["id"] not in replaced for r in got["regions"])
            ):
                needs_ocr.append(number)
            outside = [w for w in got["words"] if not any(_inside(w, b) for b in taken)]
            body = median(w["bottom"] - w["top"] for w in outside) if outside else 0.0
            top = 0.0
            for box, made in [*sorted(items, key=lambda i: i[0][1]), ((0, float("inf"), 0, 0), [])]:
                part = [w for w in outside if top <= w["top"] < box[1]]
                for region in _ordered(part):
                    for kind, text, at in _paragraphs(region, body):
                        blocks.append(ParsedBlock(text, kind=kind, page=number, meta={"bbox": at, "page_size": size}))
                blocks += made
                top = max(top, box[1])
    for order, block in enumerate(blocks, start=1):
        block.meta["order"] = order
    return assemble(blocks, PARSER, page_count=count, needs_ocr_pages=needs_ocr)


def _name(words: Sequence[Word]) -> str:
    """첫 쪽에서 본문보다 큰 첫 줄. 없으면 빈 글이며 지어내지 않는다."""
    lines = _lines(list(words))
    if not lines:
        return ""
    body = median(w["bottom"] - w["top"] for w in words)
    first = next((x for x in lines if median(w["bottom"] - w["top"] for w in x) >= 1.2 * body), None)
    text = _text(first) if first else ""
    return text if len(text) <= 100 else ""


def _title(words: Sequence[Word], box: Box) -> tuple[str, str]:
    """표 바로 위의 (제목, 단위 줄). 문장이면 제목으로 쓰지 않는다. '(단위: 억원)'은 제목이 아니므로 그 윗줄을 본다."""
    unit, floor = "", box[1]
    for line in reversed(_lines([w for w in words if w["bottom"] <= box[1] + 1])):
        if floor - max(w["bottom"] for w in line) > 60:
            break
        text = _text(line)
        found, alone = vl_table.unit_line(text)
        if alone and not unit:
            unit, floor = found, min(w["top"] for w in line)
            continue
        if text.endswith((".", "?", "!", "다.", "요.")) or len(text) > 100:
            break
        return text, unit or found
    return "", unit
