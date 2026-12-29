"""v6 C05 문맥 줄이기 규칙(순수 함수). 평가 보고(context_budget)와 답변 노드(answer.llm context_keep)가 함께 쓴다.

순위대로 고르되 (1) 이미 고른 후보와 같은 원문 범위를 절반 넘게 겹치는 후보를 빼고, (2) 전체 글자 수의 keep 비율
안에서 멈춘다. 첫 후보는 항상 남긴다. 조각을 자르지 않고 통째로만 넣거나 뺀다.
"""

from __future__ import annotations

from ..domain.schemas import Locator

OVERLAP_SKIP = 0.5


def size(loc: Locator) -> int:
    return loc.char_end - loc.char_start


def redundant(loc: Locator, chosen: list[Locator]) -> bool:
    return any(c.revision_id == loc.revision_id and loc.overlap(c) > OVERLAP_SKIP * size(loc) for c in chosen)


def pack(cands: list[Locator], keep: float) -> list[Locator]:
    """순위대로 겹치는 후보를 빼고 전체 글자 수의 keep 비율 안에서 멈춘다. 첫 후보는 항상 남긴다."""
    budget = keep * sum(size(c) for c in cands)
    chosen: list[Locator] = []
    used = 0
    for loc in cands:
        if chosen and (redundant(loc, chosen) or used + size(loc) > budget):
            continue
        chosen.append(loc)
        used += size(loc)
    return chosen
