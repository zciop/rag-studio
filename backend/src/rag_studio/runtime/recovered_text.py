"""판독기가 옮긴 글(표 밖)의 숫자를 원본 글자층과 견준다.

원본에서 찾지 못한 수가 든 문장은 확인 필요로 남긴다. 표의 칸과 같은 모양의 근거로 만들어, 답변에서 가리는 규칙과
사람이 승인하는 흐름을 그대로 쓴다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Any

from .cell_evidence import judge_cell

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SENTENCE = re.compile(r"[^\n]+?(?:[.!?。](?=\s)|(?=\n)|$)")


def _numbers(text: str) -> list[str]:
    return [
        m.replace(",", "").rstrip(".") for m in _NUMBER.findall(unicodedata.normalize("NFKC", text)) if m.strip(",")
    ]


def sentence_cells(text: str, source_text: str) -> list[dict[str, Any]]:
    """원본에 없는 수가 든 문장마다 보류 근거 하나. 모두 원본에 있으면 빈 목록."""
    known = set(_numbers(source_text))
    out: list[dict[str, Any]] = []
    for m in _SENTENCE.finditer(text):
        part = m.group().strip()
        found = _numbers(part)
        if not found or set(found) <= known:
            continue
        address = f"T{len(out) + 1}"
        judged = judge_cell(row=len(out) + 1, col=20, address=address, value=part, value_basis="vision_unconfirmed")
        check = "text_number_missing" if source_text.strip() else "no_text_layer"
        out.append(
            {**judged, "address": address, "part": part[:5000], "sentence": True, "check": check}
            | {"evidence_state": "REVIEW"}
        )
    return out


def held(cells: Sequence[dict[str, Any]]) -> int:
    return sum(bool(c.get("needs_human_review")) for c in cells)
