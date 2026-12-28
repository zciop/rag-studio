"""17 실패 분석: 문항 하나의 관찰 사실과 원인 가설을 나눈다. 모델·DB·네트워크를 쓰지 않는다.

- 관찰 사실(observe)은 실행 기록과 원문에서 그대로 확인되는 것만 담는다. 알 수 없으면 ok=None이다.
- 가설(hypothesize)은 어떤 관찰에서 나왔는지(supports)를 함께 남긴다. 가설은 확인된 원인이 아니다.
- 실험으로 확인한 결과는 application/failure_case.py가 재실행 기록에서 읽어 붙인다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .cell_evidence import normalize_value

CAUSES = (
    "system_error",
    "no_data",
    "retrieval_miss",
    "structure_loss",
    "period_unit",
    "row_column",
    "calculation",
    "over_abstain",
    "generation_error",
)
#: 원인마다 해 볼 수 있는 실험. 색인을 다시 만들지 않는 온라인 설정 하나만 바꾼다.
EXPERIMENTS: dict[str, tuple[str, ...]] = {
    "retrieval_miss": ("more_candidates",),
    "structure_loss": ("table_calc",),
    "period_unit": ("table_calc",),
    "row_column": ("table_calc",),
    "calculation": ("table_calc",),
    "over_abstain": ("more_evidence",),
    "generation_error": ("table_calc", "more_evidence", "fewer_sentences"),
}
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_SCALES = tuple(Decimal(10) ** n for n in (2, 3, 4, 6, 8, 9, 12))


@dataclass(frozen=True)
class Facts:
    """평가 결과와 실행 기록에서 옮긴 값. 기록이 없는 항목은 None이나 빈 목록이다."""

    question: str
    answerable: bool
    reference: str | None
    answer: str | None
    status: str | None  # answered | abstained | error | None(검색만)
    error: str | None = None
    gold_total: int = 0
    gold_in_snapshot: bool = True
    gold_retrieved: int = 0
    gold_supplied: int | None = None
    gold_text: str | None = None  # 정답 근거 범위의 원문
    gold_cells: Sequence[Mapping[str, Any]] = ()  # 정답 근거 청크의 표 칸
    cited_gold: bool | None = None  # 인용이 정답 근거와 겹치는지
    table: Mapping[str, Any] | None = None  # 표 계산 기록(연산·칸)
    used_gold_cells: int | None = None  # 계산에 쓴 칸 가운데 정답 근거 청크의 칸 수
    guard: Mapping[str, Any] | None = None  # 숫자 확인이 보류한 내용
    uncomputed: str | None = None
    excluded: int = 0
    human: float | None = None
    unread: Sequence[str] | None = None  # 정답 근거 쪽에서 아직 읽지 않은 그림 영역. 분석하지 않았으면 None


@dataclass(frozen=True)
class Observation:
    code: str
    stage: str  # run | retrieval | context | structure | answer
    ok: bool | None
    args: list[Any] = field(default_factory=list)

    def out(self) -> dict[str, Any]:
        return {"code": self.code, "stage": self.stage, "ok": self.ok, "args": self.args}


def numbers(text: str | None) -> list[Decimal]:
    """글에 나온 수의 크기. 부호와 쉼표는 뺀다."""
    found = _NUMBER.findall(unicodedata.normalize("NFKC", text or ""))
    return [Decimal(x.replace(",", "").rstrip(".")) for x in found]


def matches(answer: str | None, reference: str | None, question: str = "") -> bool | None:
    """정답의 수(질문에 이미 있는 수는 뺀다)가 답에 모두 있는지. 수가 없으면 글이 들어 있는지. 정답이 없으면 None.

    글자 대조라 뜻이 같은 다른 표현은 틀림으로 나온다. 사람 평가가 있으면 그 값을 먼저 쓴다."""
    if not (reference or "").strip():
        return None
    if not (answer or "").strip():
        return False
    given = set(numbers(question))
    wanted = [n for n in numbers(reference) if n not in given]
    if wanted:
        return set(wanted) <= set(numbers(answer))
    plain = normalize_value(reference or "").strip(" .")
    return plain in normalize_value(answer or "")


def right(f: Facts) -> bool | None:
    """문항을 맞혔는지. 견줄 정답이 없으면 None."""
    if f.error or f.status == "error":
        return False
    if f.human is not None:
        return f.human >= 1
    if f.status is None:
        return f.gold_retrieved == f.gold_total if f.gold_total else None
    if not f.answerable:
        return f.status == "abstained"
    if f.status == "abstained":
        return False
    if f.cited_gold is False and not (f.reference or "").strip():
        return False
    return matches(f.answer, f.reference, f.question)


def outcome(f: Facts) -> str:
    """right | wrong | held | error | unknown. 보류와 틀림을 섞지 않는다."""
    if f.error or f.status == "error":
        return "error"
    ok = right(f)
    if ok is None:
        return "unknown"
    if ok:
        return "right"
    return "held" if f.status == "abstained" else "wrong"


def _wanted(f: Facts) -> list[Decimal]:
    given = set(numbers(f.question))
    return [n for n in numbers(f.reference) if n not in given]


def _off_by_scale(f: Facts) -> bool:
    """답의 수가 정답과 자릿수만 다르다(만·억·백만·%)."""
    want, said = _wanted(f), [n for n in numbers(f.answer) if n]
    if len(want) != 1 or not want[0] or want[0] in said:
        return False
    return any(n == want[0] * s or n * s == want[0] for n in said for s in _SCALES)


def _cell_years(cells: Sequence[Mapping[str, Any]]) -> set[str]:
    text = " ".join(str(c.get(k) or "") for c in cells for k in ("row", "column", "field"))
    return set(_YEAR.findall(text))


def observe(f: Facts) -> list[Observation]:
    out = [Observation("run_ok", "run", not f.error, [f.error] if f.error else [])]
    if f.error:
        return out
    if f.gold_total:
        out.append(Observation("gold_in_snapshot", "run", f.gold_in_snapshot))
        found = f.gold_retrieved == f.gold_total
        out.append(Observation("gold_retrieved", "retrieval", found, [f.gold_retrieved, f.gold_total]))
        if f.gold_supplied is not None and f.status is not None:
            out.append(
                Observation(
                    "gold_supplied", "context", f.gold_supplied == f.gold_total, [f.gold_supplied, f.gold_total]
                )
            )
    if f.gold_cells:
        held = sum(bool(c.get("needs_human_review")) for c in f.gold_cells)
        out.append(Observation("gold_cells_confirmed", "structure", held == 0, [len(f.gold_cells) - held, held]))
    if f.unread is not None:
        out.append(Observation("gold_regions_read", "structure", not f.unread, [len(f.unread)]))
    want = _wanted(f)
    if want and f.gold_text is not None:
        inside = set(want) <= set(numbers(f.gold_text))
        out.append(Observation("reference_in_source", "structure", inside))
        if inside and f.gold_cells:
            values = {n for c in f.gold_cells for n in numbers(str(c.get("value") or ""))}
            out.append(Observation("reference_in_cells", "structure", set(want) <= values))
    if f.table is not None:
        cells = list(f.table.get("cells") or [])
        out.append(Observation("table_used", "answer", None, [f.table.get("operation"), len(cells)]))
        if f.used_gold_cells is not None and f.gold_total:
            out.append(
                Observation("cells_in_gold", "answer", f.used_gold_cells == len(cells), [f.used_gold_cells, len(cells)])
            )
        asked, used = set(_YEAR.findall(f.question)), _cell_years(cells)
        if asked and used:
            out.append(Observation("period_matches", "answer", asked <= used, [sorted(asked), sorted(used)]))
    if f.guard is not None:
        cell = next(iter(f.guard.get("cells") or []), {})
        out.append(Observation("number_held", "answer", None, [f.guard.get("state"), cell.get("address")]))
        if want:
            values = [n for c in f.guard.get("cells") or [] for n in numbers(str(c.get("value") or ""))]
            out.append(Observation("held_value_is_reference", "answer", set(want) <= set(values)))
    if f.uncomputed:
        out.append(Observation("not_computed", "answer", False, [f.uncomputed]))
    if f.excluded:
        out.append(Observation("numbers_excluded", "answer", None, [f.excluded]))
    if f.status is not None:
        out.append(Observation("answer_status", "answer", None, [f.status]))
    if f.status == "answered":
        if f.cited_gold is not None:
            out.append(Observation("cited_gold", "answer", f.cited_gold))
        if not f.answerable:
            out.append(Observation("answered_unanswerable", "answer", False))
        elif (same := matches(f.answer, f.reference, f.question)) is not None:
            out.append(Observation("answer_matches", "answer", same))
            if not same and _off_by_scale(f):
                out.append(Observation("scale_differs", "answer", False))
    if f.human is not None:
        out.append(Observation("human_score", "answer", f.human >= 1, [f.human]))
    return out


def hypothesize(f: Facts, seen: Sequence[Observation]) -> list[dict[str, Any]]:
    """관찰에서 나온 원인 후보를 앞 단계부터. 맞은 문항이면 빈 목록, 가릴 근거가 없으면 원인을 지어내지 않는다."""
    if right(f) is not False:
        return []
    ok = {o.code: o.ok for o in seen}
    found: list[dict[str, Any]] = []

    def add(cause: str, strength: str, *codes: str) -> None:
        if all(x["cause"] != cause for x in found):
            supports = [c for c in codes if c in ok]
            found.append({"cause": cause, "strength": strength, "supports": supports})

    if ok.get("run_ok") is False:
        add("system_error", "strong", "run_ok")
        return found
    if not f.answerable:
        add("generation_error", "strong", "answered_unanswerable")
        return found
    if ok.get("gold_in_snapshot") is False:
        add("no_data", "strong", "gold_in_snapshot")
        return found
    if ok.get("gold_retrieved") is False:
        # 표 계산은 검색 순위 밖의 표도 다시 찾는다. 정답 근거의 칸을 썼으면 검색 탓이 아니다.
        add("retrieval_miss", "medium" if f.used_gold_cells else "strong", "gold_retrieved")
    if ok.get("reference_in_source") is True and ok.get("reference_in_cells") is False:
        add("structure_loss", "medium", "reference_in_source", "reference_in_cells")
    if ok.get("gold_regions_read") is False and ok.get("reference_in_source") is not True:
        # 정답 근거 쪽에 읽지 않은 그림이 있고 글에서는 정답을 찾지 못했다.
        add("structure_loss", "medium", "gold_regions_read", "reference_in_source")
    if ok.get("scale_differs") is False:
        add("period_unit", "strong", "scale_differs")
    if ok.get("period_matches") is False:
        add("period_unit", "medium", "period_matches")
    if f.guard is not None and f.status == "abstained":
        if ok.get("held_value_is_reference"):
            add("over_abstain", "strong", "number_held", "held_value_is_reference")
        elif f.guard.get("kind") == "period":
            add("period_unit", "medium", "number_held")
        else:
            add("structure_loss", "medium", "number_held", "gold_cells_confirmed")
    if ok.get("not_computed") is False:
        add("calculation", "medium", "not_computed")
    if f.table is not None and f.status == "answered":
        if ok.get("cells_in_gold") is False:
            add("row_column", "strong", "cells_in_gold", "answer_matches")
        elif f.table.get("operation") not in (None, "lookup", "top", "which"):
            add("calculation", "medium", "table_used", "answer_matches")
        else:
            add("row_column", "medium", "table_used", "answer_matches")
    if f.status == "abstained" and not found:
        add("over_abstain", "medium", "answer_status", "gold_supplied")
    if f.status == "answered" and f.table is None and ok.get("gold_retrieved") is not False:
        if ok.get("reference_in_source") is False:
            add("calculation", "medium", "reference_in_source", "answer_matches")
        add("generation_error", "medium", "answer_matches", "cited_gold")
    if f.status == "answered" and ok.get("gold_supplied") is False and ok.get("gold_retrieved") is True:
        add("generation_error", "medium", "gold_supplied")
    return found
