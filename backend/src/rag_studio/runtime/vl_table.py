"""Nemotron VL이 읽은 표를 셀로 나누고, 답에 쓰기 전에 모델 없이 확인한다.

셀마다 셋 중 하나가 된다.
- 확인됨: 같은 쪽 글자 층의 같은 줄에 같은 순서로 있거나, 표 안의 합계·증감률 계산과 맞는다.
- 보류:   글자 층의 그 줄에 없거나, 계산과 맞지 않거나, 줄의 칸 수가 머리글과 다르다. 답에 쓰지 않는다.
- 미확인: 견줄 글자 층도 계산도 없다(스캔 쪽). 답에 쓰되 검증됨으로 올리지 않는다.

글자 층 대조가 보는 것은 값과 순서다. 머리글을 잘못 읽은 것은 잡지 못한다. 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any, Literal

from .cell_evidence import column_letter, judge_cell
from .table_audit import audit_table

Status = Literal["confirmed", "held", "unconfirmed"]
BASIS = "vision_unconfirmed"
MAX_TITLE = 80

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def clean(text: Any) -> str:
    """행 형식의 구분 기호를 깨지 않는 한 줄 글."""
    t = " ".join(unicodedata.normalize("NFC", str(text or "")).split())
    return t.replace("|", "¦")


def _numbers(text: str) -> list[str]:
    found = _NUM.findall(unicodedata.normalize("NFKC", text))
    return [n.replace(",", "").rstrip(".") for n in found]


def _value(cell: str) -> str | None:
    """칸 하나의 수. 수가 없거나 둘 이상이면 None."""
    got = _numbers(cell)
    return got[0] if len(got) == 1 else None


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W\d_]{2,}", unicodedata.normalize("NFKC", text).casefold())}


def _line_checks(row: Sequence[str], lines: Sequence[tuple[list[str], set[str]]]) -> dict[int, bool]:
    """글자 층에서 이 줄을 찾아 칸마다 같은 순서로 있는지 본다. 줄을 찾지 못하면 빈 dict."""
    cells = [(c, v) for c, cell in enumerate(row) if c and (v := _value(cell)) is not None]
    if not cells:
        return {}
    label = _words(row[0].split(" > ")[-1])  # 글자 층의 줄에는 상위 행 이름이 없다
    want = [v for _, v in cells]
    best: tuple[int, set[int]] | None = None
    for numbers, words in lines:
        if label and not label <= words:
            continue
        blocks = SequenceMatcher(None, want, numbers, autojunk=False).get_matching_blocks()
        hit = {b.a + k for b in blocks for k in range(b.size)}
        if best is None or len(hit) > best[0]:
            best = (len(hit), hit)
    # 절반도 겹치지 않으면 다른 줄이거나 글자 층이 통째로 깨진 줄이다. 어긋났다고 말할 근거가 없다.
    if best is None or best[0] * 2 < len(want):
        return {}
    return {c: i in best[1] for i, (c, _) in enumerate(cells)}


def _addresses(node: Any) -> Iterable[str]:
    if isinstance(node, Mapping):
        if isinstance(node.get("address"), str):
            yield node["address"]
        for v in node.values():
            yield from _addresses(v)
    elif isinstance(node, list):
        for v in node:
            yield from _addresses(v)


def check(header: Sequence[Sequence[str]], rows: Sequence[Sequence[str]], page_text: str) -> dict[tuple[int, int], Any]:
    """(행, 열)마다 (상태, 이유). 행·열은 머리글을 포함한 격자에서 0부터 센다. 수가 든 칸만 판정한다."""
    grid = [list(r) for r in (*header, *rows)]
    start, width = len(header), max((len(r) for r in header), default=0)
    lines = [(_numbers(x), _words(x)) for x in page_text.splitlines()]
    lines = [x for x in lines if x[0]]
    out: dict[tuple[int, int], tuple[Status, str]] = {}
    for r, row in enumerate(grid[start:], start):
        found = _line_checks(row, lines)
        for c, cell in enumerate(row):
            if c == 0 or not _numbers(cell):
                continue
            if width and len(row) != width:
                out[(r, c)] = ("held", "row_width")
            elif c in found:
                out[(r, c)] = ("confirmed", "text_layer") if found[c] else ("held", "text_layer_conflict")
            else:
                out[(r, c)] = ("unconfirmed", "no_text_layer")
    at = {f"{column_letter(c + 1)}{r + 1}": (r, c) for r, c in out}
    checks = audit_table(grid)["checks"]
    for wanted, status in (("PASS", "confirmed"), ("MISMATCH", "held")):  # 맞지 않는 계산이 이긴다
        for one in checks:
            if one["status"] != wanted:
                continue
            for address in _addresses(one["evidence"]):
                key = at.get(address)
                if key is None or (status == "confirmed" and out[key][0] == "held"):
                    continue
                if status == "held" and out[key][1] == "text_layer":
                    continue  # 원문 글자와 같은 값이다. 원문 표 자체가 안 맞는 것이라 모델 탓이 아니다
                out[key] = (status, "arithmetic")  # type: ignore[assignment]
    return out


def _join_labels(grid: Sequence[Sequence[str]], n: int) -> list[list[str]]:
    return [[" > ".join(dict.fromkeys(x for x in row[:n] if x)), *row[n:]] for row in grid]


def row_blocks(
    *,
    page: int,
    number: int,
    title: str,
    unit: str,
    header: Sequence[Sequence[str]],
    rows: Sequence[Sequence[str]],
    page_text: str = "",
    label_columns: int = 1,
) -> list[tuple[str, dict[str, Any]]]:
    """표 하나를 엑셀 표와 같은 행 글과 셀 근거로 바꾼다. 표 계산(table_answer)이 그대로 읽는다."""
    header = [[clean(c) for c in r] for r in header if any(clean(c) for c in r)]
    rows = [[clean(c) for c in r] for r in rows if any(clean(c) for c in r)]
    if label_columns > 1:  # 행 이름이 여러 열이면 '간선 > 101'처럼 한 칸으로 모은다
        header, rows = _join_labels(header, label_columns), _join_labels(rows, label_columns)
    status = check(header, rows, page_text)
    name = clean(title).replace(" / 행 ", " ")[:MAX_TITLE].strip()
    sheet = f"{page}쪽 표{number}" + (f" {name}" if name else "")
    width = max((len(r) for r in (*header, *rows)), default=0)
    heads = [
        " ".join(dict.fromkeys(r[c] for r in header if c < len(r) and r[c])).replace("): ", ") ") for c in range(width)
    ]
    out: list[tuple[str, dict[str, Any]]] = []
    if clean(unit):  # 표 전체의 단위. 엑셀 표의 '(단위: 백만원)' 줄과 같은 자리다
        text = unit if "단위" in unit else f"(단위: {clean(unit)})"
        out.append((f"시트 {sheet} / 행 1 | A1 (단위): {clean(text)}", {"sheet": sheet, "row": 1, "cells": []}))
    shift = 2  # 단위가 없어도 자리를 비워 두어 주소가 단위 유무에 따라 바뀌지 않게 한다
    for r, row in enumerate([*header, *rows]):
        row_no, parts, cells = r + shift, [], []
        for c, value in enumerate(row):
            if not value:
                continue
            address = f"{column_letter(c + 1)}{row_no}"
            field = heads[c] or column_letter(c + 1)
            part = f"{address} ({field}): {value}"
            parts.append(part)
            if (r, c) not in status:
                continue
            state, why = status[(r, c)]
            ok = state == "confirmed"
            ev = judge_cell(
                row=row_no,
                col=c + 1,
                sheet=sheet,
                address=address,
                field=field[:200],
                value=value,
                confidence=1.0 if ok else None,
                verified=ok,
                value_basis=BASIS if state == "unconfirmed" else "literal",
            )
            cells.append({**ev, "address": address, "part": part, "check": why})
        if parts:
            out.append(
                (f"시트 {sheet} / 행 {row_no} | " + " | ".join(parts), {"sheet": sheet, "row": row_no, "cells": cells})
            )
    return out
