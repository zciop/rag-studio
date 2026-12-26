"""Deterministic Number-Copy Lock(M29) — LLM 답변 템플릿의 숫자를 검증된 표 셀로만 채운다.

템플릿의 `{{cell:CELL_ID}}` 슬롯을 검증된 셀 값으로 치환(bind)하고, 없는 셀이나 슬롯 바깥에
직접 적은 비검증 숫자 토큰(예: 1,576을 1,756으로 오타)이 있으면 UNBOUND_NUMBER 경고를 돌려준다.
같은 입력이면 같은 출력이다 — 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

SLOT_PATTERN = re.compile(r"\{\{\s*cell\s*:\s*(?P<id>[A-Za-z0-9_.:\-]+)\s*\}\}")
_NUM_TOKEN = re.compile(r"(?<![A-Za-z0-9_.,])[-−△▲]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


@dataclass(frozen=True)
class LockedCell:
    """검증된 표 셀 하나. value 는 문서에 적힌 그대로의 표시 문자열이다."""

    cell_id: str
    value: str
    page: int | None = None
    table: int | None = None
    row: int | None = None
    col: int | None = None
    source: str = "local"  # local | vl_estimated
    cell_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_id": self.cell_id,
            "value": self.value,
            "page": self.page,
            "table": self.table,
            "row": self.row,
            "col": self.col,
            "source": self.source,
            "cell_sha256": self.cell_sha256,
        }


def make_cell_id(*, page: int | None = None, table: int = 1, row: int, col: int) -> str:
    """1부터 세는 좌표 → 셀 ID. 예: page=3, table=1, row=4, col=2 → 'p3.t1.r4.c2'."""
    prefix = f"p{page}." if page is not None else ""
    return f"{prefix}t{table}.r{row}.c{col}"


def _cell_hash(cell_id: str, value: str) -> str:
    return hashlib.sha256(f"{cell_id}\x1f{value}".encode()).hexdigest()


def registry_from_grid(
    rows: Sequence[Sequence[Any]],
    *,
    page: int | None = None,
    table: int = 1,
    start_row: int = 1,
    skip_empty: bool = True,
) -> dict[str, LockedCell]:
    """표 격자(rows)에서 셀 ID → LockedCell 등록표를 만든다. 행·열은 1부터 센다."""
    out: dict[str, LockedCell] = {}
    for r, row in enumerate(rows, start=start_row):
        for c, raw in enumerate(row, start=1):
            value = " ".join(str(raw or "").split())
            if skip_empty and not value:
                continue
            cid = make_cell_id(page=page, table=table, row=r, col=c)
            out[cid] = LockedCell(
                cell_id=cid,
                value=value,
                page=page,
                table=table,
                row=r,
                col=c,
                source="local",
                cell_sha256=_cell_hash(cid, value),
            )
    return out


def registry_from_pages(pages: Sequence[Mapping[str, Any]]) -> dict[str, LockedCell]:
    """쪽 목록([{'page': 1, 'tables': [rows, ...]}]) → 셀 등록표."""
    out: dict[str, LockedCell] = {}
    for i, page in enumerate(pages):
        raw_page = page.get("page")
        page_no = raw_page if isinstance(raw_page, int) else i + 1
        for t, rows in enumerate(page.get("tables") or [], start=1):
            out.update(registry_from_grid(rows, page=page_no, table=t))
    return out


def _fmt_decimal(d: Decimal) -> str:
    if d == 0:
        return "0"
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def canonical_number(token: str) -> str:
    """'1,576'·'1576'·'1,576.0'을 같은 값으로, '25%'는 퍼센트 표시를 붙여 구분한다."""
    t = unicodedata.normalize("NFKC", token).strip()
    pct = t.endswith("%")
    if pct:
        t = t[:-1]
    neg = t[:1] in ("-", "−", "△", "▲")
    t = t.lstrip("-−△▲+").replace(",", "").replace(" ", "")
    try:
        d = Decimal(t)
    except InvalidOperation:
        return "raw:" + token
    if neg:
        d = -d
    return ("%" if pct else "") + _fmt_decimal(d)


def _numbers_in(text: str) -> list[tuple[str, int]]:
    return [(m.group(0), m.start()) for m in _NUM_TOKEN.finditer(unicodedata.normalize("NFKC", text))]


def _verified_numbers(cells: Mapping[str, LockedCell]) -> set[str]:
    out: set[str] = set()
    for cell in cells.values():
        for token, _ in _numbers_in(cell.value):
            out.add(canonical_number(token))
    return out


def _allowed_numbers(allow_literals: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for literal in allow_literals:
        tokens = _numbers_in(str(literal))
        if tokens:
            out.update(canonical_number(tok) for tok, _ in tokens)
        else:
            out.add(canonical_number(str(literal)))
    return out


def _coerce_cells(cells: Mapping[str, str | LockedCell | Mapping[str, Any]]) -> dict[str, LockedCell]:
    out: dict[str, LockedCell] = {}
    for cid, item in cells.items():
        if isinstance(item, LockedCell):
            out[cid] = item
        elif isinstance(item, Mapping):
            value = " ".join(str(item.get("value", "")).split())
            out[cid] = LockedCell(
                cell_id=str(item.get("cell_id") or cid),
                value=value,
                page=item.get("page") if isinstance(item.get("page"), int) else None,
                table=item.get("table") if isinstance(item.get("table"), int) else None,
                row=item.get("row") if isinstance(item.get("row"), int) else None,
                col=item.get("col") if isinstance(item.get("col"), int) else None,
                source=str(item.get("source") or "local"),
                cell_sha256=item.get("cell_sha256") if isinstance(item.get("cell_sha256"), str) else None,
            )
        else:
            value = " ".join(str(item).split())
            out[cid] = LockedCell(cell_id=cid, value=value, cell_sha256=_cell_hash(cid, value))
    return out


def scan_unverified_numbers(
    text: str,
    cells: Mapping[str, str | LockedCell | Mapping[str, Any]],
    *,
    allow_literals: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """본문의 숫자 토큰 중 검증 셀 값이나 허용 리터럴로 설명되지 않는 것을 찾는다."""
    registry = _coerce_cells(cells)
    known = _verified_numbers(registry) | _allowed_numbers(allow_literals)
    warnings: list[dict[str, Any]] = []
    for token, pos in _numbers_in(text):
        canon = canonical_number(token)
        if canon in known:
            continue
        warnings.append(
            {
                "code": "UNBOUND_NUMBER",
                "kind": "unverified_number",
                "token": token,
                "position": pos,
                "detail": f"검증된 셀에 없는 숫자 '{token}'이 슬롯 바깥에 있어요",
            }
        )
    return warnings


def bind(
    template: str,
    cells: Mapping[str, str | LockedCell | Mapping[str, Any]],
    *,
    allow_literals: Iterable[str] = (),
) -> dict[str, Any]:
    """템플릿의 `{{cell:ID}}` 슬롯을 검증 셀 값으로 치환하고 비검증 숫자를 경고한다."""
    registry = _coerce_cells(cells)
    bindings: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    rendered: list[str] = []
    cursor = 0
    for m in SLOT_PATTERN.finditer(template):
        rendered.append(template[cursor : m.start()])
        cursor = m.end()
        cell_id = m.group("id")
        cell = registry.get(cell_id)
        if cell is None:
            unresolved.append({"cell_id": cell_id, "slot": m.group(0), "position": m.start()})
            warnings.append(
                {
                    "code": "UNBOUND_NUMBER",
                    "kind": "missing_cell",
                    "cell_id": cell_id,
                    "slot": m.group(0),
                    "position": m.start(),
                    "detail": f"검증된 셀 '{cell_id}'이 없어 슬롯을 채우지 못했어요",
                }
            )
            rendered.append(m.group(0))
            continue
        if not cell.value:
            unresolved.append({"cell_id": cell_id, "slot": m.group(0), "position": m.start()})
            warnings.append(
                {
                    "code": "UNBOUND_NUMBER",
                    "kind": "empty_value",
                    "cell_id": cell_id,
                    "slot": m.group(0),
                    "position": m.start(),
                    "detail": f"셀 '{cell_id}'의 값이 비어 있어 슬롯을 채우지 못했어요",
                }
            )
            rendered.append(m.group(0))
            continue
        bindings.append(
            {
                "cell_id": cell_id,
                "slot": m.group(0),
                "value": cell.value,
                "source": cell.source,
                "cell_sha256": cell.cell_sha256,
                "span": [m.start(), m.end()],
            }
        )
        rendered.append(cell.value)
    rendered.append(template[cursor:])
    text = "".join(rendered)

    # 슬롯이 모두 채워진 결과 글 전체에서, 검증 셀 값·허용 리터럴로 설명되지 않는 숫자를 잡는다.
    # (슬롯에서 나온 숫자는 검증 셀 값과 같으므로 통과한다. LLM이 직접 타이핑한 1,756 같은 오타가 걸린다.)
    warnings.extend(scan_unverified_numbers(text, registry, allow_literals=allow_literals))

    return {
        "status": "UNBOUND_NUMBER" if warnings else "BOUND",
        "text": text,
        "bindings": bindings,
        "unresolved_slots": unresolved,
        "warnings": warnings,
        "verified_cells": len(registry),
    }
