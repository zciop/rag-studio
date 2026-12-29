"""답에 나온 숫자를 표의 칸과 견주어, 근거와 어긋나면 답을 멈춘다.

- wrong_period: '2022년 값은?'에 2023년 칸의 숫자로 답하는 실패를 막는다. 인용한 문장이 원문에 있어도 걸린다.
- wrong_number: 생성한 답이 표의 다른 칸·단위·부호를 말하거나, 확인하지 못한 칸의 값을 말하면 걸린다.
검색된 문서의 표만 본다. 표로 답을 정할 수 없는 질문은 그대로 통과시킨다.
모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .number_meaning import _CURRENCY, Unit, parse_unit
from .table_answer import _RELATIVE, Cell, _years, asked_name, asked_years, cell_number, read_tables
from .table_answer import answer as table_lookup

_NUM = re.compile(r"(?<![\w.,])\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> dict[Decimal, str]:
    out: dict[Decimal, str] = {}
    for m in _NUM.finditer(unicodedata.normalize("NFKC", text)):
        token = m.group().rstrip(",")
        plain = token.replace(",", "")
        if re.fullmatch(r"(?:19|20)\d\d", token) or len(plain.replace(".", "")) < 3:
            continue  # 연도와 한두 자리 수는 우연히 같은 칸이 많다
        out.setdefault(Decimal(plain), token)
    return out


def _view(c: Cell) -> dict[str, Any]:
    return {"address": c.address, "row": c.label, "column": c.head, "value": c.text, "chunk_id": c.chunk_id}


_COMPARED = re.compile(r"\b(?:from|than|versus|vs)\b|대비|보다|지난해|작년", re.I)


def _respectively(text: str, at: int, own: set[int | None]) -> bool:
    """숫자와 해를 차례로 짝지은 문장에서 이 숫자의 짝이 그 숫자의 해인지.

    예: '$533 and $308 in 2018 and 2017, respectively'."""
    for m in re.finditer(r"\brespectively\b", text, re.I):
        start = max(text.rfind(". ", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
        if not start <= at < m.start():
            continue
        years = [y for y in _years(text) if start <= y[0] < m.start()]
        run = years[-1:]  # 'respectively' 바로 앞에 나란히 적힌 해
        for y in reversed(years[:-1]):
            if not re.fullmatch(r"\s*(?:,|and|,\s*and)\s*", text[y[1] : run[0][0]], re.I):
                break
            run.insert(0, y)
        listed = [n for n in _NUM.finditer(text, start, run[0][0]) if not re.fullmatch(r"(?:19|20)\d\d", n.group())]
        paired = listed[-len(run) :]
        if len(run) > 1 and len(paired) == len(run):
            return any(n.start() == at and y[2] in own for n, y in zip(paired, run, strict=True))
    return False


def names_asked_item(question: str, answer: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any]) -> bool:
    """이름을 묻는 질문에서, 물은 기간의 칸을 견주어 찾은 이름을 답이 말했는지."""
    if asked_name(question) is None:
        return False
    got = table_lookup(question, chunk_ids, corpus)
    return got is not None and got.op == "top" and got.text.casefold() in answer.casefold()


def _explained(answer: str, token: str, own: set[int | None], has_asked_value: bool) -> bool:
    """물은 해의 값도 함께 말했고, 이 숫자를 그 숫자의 해나 '전년'과 묶어 말했으면 틀린 답이 아니다."""
    if not has_asked_value:
        return False
    text = unicodedata.normalize("NFKC", answer)
    at = text.find(token)
    if _respectively(text, at, own):
        return True
    before = [y for y in _years(text) if y[1] <= at]
    after = [y for y in _years(text) if y[0] >= at + len(token)]
    if before and before[-1][2] in own:
        return True
    between = text[before[-1][1] if before else 0 : at]
    tail = text[at + len(token) : after[0][0]] if after else ""
    if after and after[0][2] in own and len(tail) <= 12 and not re.search(r"[,.;]\s", tail):
        return True  # '$115,200 in 2022'
    return bool(_RELATIVE.search(between) or _COMPARED.search(between))


def wrong_period(
    question: str, answer: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any]
) -> dict[str, Any] | None:
    """어긋난 숫자가 있으면 {asked_years, token, cells, …}. 없으면 None."""
    asked = asked_years(question)
    given = _numbers(question)  # 질문이 말한 수(제106조)는 답이 주장한 값이 아니다
    numbers = {v: t for v, t in _numbers(answer).items() if v not in given} if asked else {}
    if not numbers:
        return None
    same: dict[Decimal, list[Any]] = {}
    tables = read_tables(chunk_ids, corpus)
    for table in tables:
        for cell in table.cells:
            if abs(cell.value) in numbers and (cell.row, cell.col) not in table.held:
                same.setdefault(abs(cell.value), []).append(cell)
    right = {c.table for cells in same.values() for c in cells if c.period and c.period.year in asked}
    for value, cells in same.items():
        years = {c.period.year if c.period else None for c in cells}
        if None in years or years & asked:
            continue
        if _explained(answer, numbers[value], years, any(c.table in right for c in cells)):
            continue
        rows = {(c.table, c.series) for c in cells}
        expected = [
            c
            for t in tables
            for c in t.cells
            if (c.table, c.series) in rows and c.period and c.period.year in asked and (c.row, c.col) not in t.held
        ]
        return {
            "state": "CONFLICT",
            "kind": "period",
            "asked_years": sorted(asked),
            "token": numbers[value],
            "cells": [_view(c) for c in cells[:5]],
            "expected": [_view(c) for c in expected[:5]],
        }
    return None


def says_asked_period(question: str, answer: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any]) -> bool:
    """답의 숫자 가운데 물은 해의 칸에 적힌 값이 있는지."""
    asked, numbers = asked_years(question), _numbers(answer)
    return any(
        c.period is not None and c.period.year in asked and abs(c.value) in numbers and (c.row, c.col) not in t.held
        for t in read_tables(chunk_ids, corpus)
        for c in t.cells
    )


# ---------------------------------------------------------------- 생성한 답

_SAID = re.compile(
    r"(?P<sign>(?<![\w)])(?:[-−]|[△▲]\s?)[$€£¥₩]?)?(?<![\w.,])(?P<n>\d[\d,]*(?:\.\d+)?)"
    r"(?!\s?(?:분기|월|일(?![가-힣])|쪽|행|열|조\s|호\s|번|차))"
)
_CITED = re.compile(r"\[\s*\d+(?:\s*,\s*\d+)*\s*\]")
_UNIT_AFTER = re.compile(r"\s*[가-힣%$€£¥₩A-Za-z]+(?:\s[가-힣A-Za-z]+)?")
_MINUS_WORD = re.compile(
    r"적자|손실|감소|마이너스|음수|줄었|줄어|loss|negative|decreas|declin|deficit|down\b|fell", re.I
)


@dataclass(frozen=True)
class _Said:
    token: str
    value: Decimal
    unit: Unit | None


def _said_unit(text: str) -> Unit | None:
    """숫자 바로 뒤의 단위. 조사가 붙어도 앞에서부터 단위로 읽히는 가장 긴 글을 쓴다."""
    m = _UNIT_AFTER.match(text)
    if m is None:
        return None
    return next((u for n in range(len(m.group()), 0, -1) if (u := parse_unit(m.group()[:n]))), None)


def _said_numbers(question: str, answer: str) -> list[_Said]:
    """답이 주장하는 수. 연도, 인용 번호, 질문에 이미 있던 수는 뺀다."""
    text = _CITED.sub(" ", unicodedata.normalize("NFKC", answer))
    asked = {m["n"].rstrip(",") for m in _SAID.finditer(unicodedata.normalize("NFKC", question))}
    out = []
    for m in _SAID.finditer(text):
        token = m["n"].rstrip(",")
        if token in asked or re.fullmatch(r"(?:19|20)\d\d", token):
            continue
        value = Decimal(token.replace(",", ""))
        out.append(_Said((m["sign"] or "") + token, -value if m["sign"] else value, _said_unit(text[m.end() :])))
    return out


def _table_unit(table_unit: str | None) -> Unit | None:
    return parse_unit(table_unit) if table_unit else None


def _other_unit(said: Unit | None, table: Unit | None) -> bool:
    if said is None or table is None:
        return False
    if said.dim and table.dim and said.dim != table.dim:
        return True
    return said.scale is not None and table.scale is not None and said.scale != table.scale


_BIG = {"조": 10**12, "억": 10**8, "만": 10**4, "": 1}
_AMOUNT = re.compile(
    r"(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?:(?P<small>천|백|십)?(?P<big>조|억|만)?"
    r"|(?P<en>trillions?|billions?|millions?|thousands?|bn|mn)(?![a-z]))",
    re.I,
)
_SMALL = {"천": 1000, "백": 100, "십": 10, "": 1}
_EN = {"tr": 10**12, "bi": 10**9, "bn": 10**9, "mi": 10**6, "mn": 10**6, "th": 10**3}
_ROUGHLY = re.compile(r"(?:약|대략|about|approximately|around|nearly|roughly)\s*[$€£¥₩]?$", re.I)


def _amounts(answer: str) -> list[tuple[Decimal, Decimal, bool]]:
    """답이 말한 크기: (배수까지 푼 값, 반올림 폭, 배수를 썼는지). '1조 2,345억'은 하나로 합친다."""
    text = _CITED.sub(" ", unicodedata.normalize("NFKC", answer))
    out: list[tuple[Decimal, Decimal, bool]] = []
    end, last = -1, 0  # 바로 앞 수가 끝난 자리와 그 배수
    for m in _AMOUNT.finditer(text):
        if m.start() and re.match(r"[\w.]", text[m.start() - 1]) and m.start() != end:
            continue
        scale = _EN[m["en"][:2].lower()] if m["en"] else _SMALL[m["small"] or ""] * _BIG[m["big"] or ""]
        digits = m["n"].rstrip(",").replace(",", "")
        step = Decimal(1).scaleb(-len(digits.partition(".")[2]))
        if _ROUGHLY.search(text[max(0, m.start() - 16) : m.start()]) and "." not in digits:
            step = Decimal(1).scaleb(len(digits) - len(digits.rstrip("0")))
        value, slack = Decimal(digits) * scale, step * scale / 2
        if out and last > scale and not text[end : m.start()].strip() and end >= 0:
            value, slack = out.pop()[0] + value, slack
        out.append((value, slack, scale != 1))
        end, last = m.end(), scale
    return out


_ROW_PLACE = re.compile(r"^시트 .*? / 행 \d+(?= \|)", re.M)  # 표 행 글의 자리 표시. 문서에 적힌 수가 아니다


def _cell_unit(cell: Cell, table_unit: str | None) -> Unit | None:
    """칸에 '%'가 적혀 있으면 그것이 단위다. 표 전체의 단위는 그 칸에 쓰지 않는다."""
    text = unicodedata.normalize("NFKC", cell.text)
    if "%" in text:
        return Unit("%p" if re.search(r"%\s?(?:p(?![a-z])|포인트)", text, re.I) else "%")
    return _table_unit(table_unit)


def _same_size(cell: Cell, unit: Unit | None, answer: str, said: Sequence[_Said]) -> tuple[bool, bool]:
    """답이 칸의 값을 다른 배수나 반올림으로 말했는지: (배수를 바꿔 말함, 같은 배수에서 반올림함)."""
    dims = {x.unit.dim for x in said if x.unit and x.unit.dim}
    if dims and unit is not None and unit.dim and unit.dim not in dims:
        return False, False
    # 표가 단위를 말하지 않으면 배수를 모르므로 열 배씩 옮겨 가며 견준다
    scales = [unit.scale or 1] if unit is not None else [10**k for k in range(13)]
    scaled = rounded = False
    for value, slack, moved in _amounts(answer):
        for scale in scales:
            off = abs(value - abs(cell.value) * scale)
            if value and off <= min(slack, value / 20):  # '1조'는 1조 2천억의 반올림으로 보지 않는다
                scaled |= moved
                rounded |= not moved
    return scaled, rounded


def _against_table(
    said: Sequence[_Said],
    question: str,
    answer: str,
    chunk_ids: Sequence[str],
    corpus: Mapping[str, Any],
    evidence: Sequence[str],
) -> dict[str, Any] | None:
    """표가 답을 한 칸으로 정해 주는 질문이면, 생성한 답이 그 칸과 같은지 본다."""
    got = table_lookup(question, chunk_ids, corpus)
    if got is None or got.op != "lookup" or len(got.cells) != 1 or got.others:
        return None
    cell = got.cells[0]
    unit = _cell_unit(cell, got.unit)

    def stop(kind: str, token: str, cells: Sequence[Cell]) -> dict[str, Any]:
        found = [_view(c) for c in cells[:5]]
        expected = [_view(cell) | {"unit": got.unit}]
        return {"state": "CONFLICT", "kind": kind, "token": token, "cells": found, "expected": expected}

    same = [x for x in said if abs(x.value) == abs(cell.value)]
    if same:
        if all(_other_unit(x.unit, unit) for x in same):
            return stop("unit", same[0].token, [cell])
        negative = cell.value < 0
        if negative != (same[0].value < 0) and not (negative and _MINUS_WORD.search(answer)):
            return stop("sign", same[0].token, [cell])
        return None
    scaled, rounded = _same_size(cell, unit, answer, said)
    if scaled and unit is not None:
        return None  # 표가 단위를 말하지 않으면 배수가 맞는지 알 수 없으므로 다른 칸의 값인지 먼저 본다
    table = next((t for t in read_tables(chunk_ids, corpus) if t.cells[0].table == cell.table), None)
    if table is None:
        return None
    for x in said:
        others = [c for c in table.cells if abs(c.value) == abs(x.value) and (c.row, c.col) not in table.held]
        if others:
            period = all(c.series == cell.series and c.period != cell.period for c in others)
            return stop("period" if period else "cell", x.token, others)
    if scaled or rounded:
        return None
    # 표에도 근거 글에도 없는 수다. 표가 값을 정해 주는데 그 값을 말하지 않았으므로 확정하지 않는다
    seen = {abs(x.value) for text in evidence for x in _said_numbers("", _ROW_PLACE.sub("", text))}
    for x in said:
        dim = x.unit.dim if x.unit else None
        if dim and unit and unit.dim and dim != unit.dim and dim not in _CURRENCY:
            continue  # '3개월', '50% 늘어' 처럼 물은 값이 아닌 다른 양이다
        if abs(x.value) not in seen:
            return stop("absent", x.token, [cell])
    return None


def _unverified_cell(
    said: Sequence[_Said], chunk_ids: Sequence[str], corpus: Mapping[str, Any], evidence: Sequence[str]
) -> dict[str, Any] | None:
    """확인하지 못해 근거 글에서 가린 칸의 값을 답이 말하고, 그 값이 다른 근거 글에도 없으면 그 칸."""
    seen = {abs(x.value) for text in evidence for x in _said_numbers("", text)}
    loose = {x.value.copy_abs(): x.token for x in said if abs(x.value) not in seen}
    if not loose:
        return None
    for cid in chunk_ids:
        for c in corpus[cid].meta.get("cells") or []:
            if not isinstance(c, dict) or not c.get("needs_human_review"):
                continue
            value = cell_number(str(c.get("value") or ""))
            if value is None or abs(value) not in loose:
                continue
            ref = c.get("cell_ref") or {}
            view = {
                "address": c.get("address") or ref.get("address"),
                "column": c.get("field"),
                "value": c.get("value"),
                "chunk_id": cid,
                "conflict": c.get("conflict"),
            }
            state = c.get("evidence_state") or "REVIEW"
            return {"state": state, "kind": "unverified", "token": loose[abs(value)], "cells": [view], "expected": []}
    return None


def wrong_number(
    question: str, answer: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any], evidence: Sequence[str]
) -> dict[str, Any] | None:
    """생성한 답의 숫자가 표와 어긋나거나 확인하지 못한 칸에서 왔으면 그 내용. 없으면 None."""
    said = _said_numbers(question, answer)
    if not said or not chunk_ids:
        return None
    found = _against_table(said, question, answer, chunk_ids, corpus, evidence)
    if found is not None and found["kind"] != "absent":
        return found
    # 확인하지 못한 칸에서 온 수라면 그 칸을 보여 주는 편이 낫다
    return _unverified_cell(said, chunk_ids, corpus, evidence) or found
