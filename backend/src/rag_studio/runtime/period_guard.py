"""답에 나온 숫자가 표에서 다른 연도의 칸이면 답을 멈춘다.

'2022년 값은?'에 2023년 칸의 숫자로 답하는 실패를 막는다. 인용한 문장이 원문에 있어도 걸린다.
검색된 문서의 표에서 같은 값의 칸을 찾아 연도만 본다. 행·열 이름이 어긋난 것은 여기서 판단하지 않는다.
표에 없는 숫자, 연도를 모르는 칸, 연도를 묻지 않은 질문은 그대로 통과시킨다. 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from .table_answer import asked_years, read_tables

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


def wrong_period(
    question: str, answer: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any]
) -> dict[str, Any] | None:
    """어긋난 숫자가 있으면 {asked_years, token, cells}. 없으면 None."""
    asked = asked_years(question)
    numbers = _numbers(answer) if asked else {}
    if not numbers:
        return None
    same: dict[Decimal, list[Any]] = {}
    for table in read_tables(chunk_ids, corpus):
        for cell in table.cells:
            if abs(cell.value) in numbers and (cell.row, cell.col) not in table.held:
                same.setdefault(abs(cell.value), []).append(cell)
    for value, cells in same.items():
        years = {c.period.year if c.period else None for c in cells}
        if None in years or years & asked:
            continue
        return {
            "asked_years": sorted(asked),
            "token": numbers[value],
            "cells": [
                {"address": c.address, "row": c.label, "column": c.head, "value": c.text, "chunk_id": c.chunk_id}
                for c in cells[:5]
            ],
        }
    return None
