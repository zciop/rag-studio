"""표·필드 셀 근거의 결정론 판정 헬퍼(Docs Proc 패턴).

- 셀 근거마다 confidence(0~1)·cell_ref(행/열 좌표)·verified·needs_human_review를 만든다.
- 판정: 신뢰도 < 0.8 또는 미검증(신뢰도 없음 포함) → needs_human_review=true, usable_as_evidence=false.
  그런 셀은 답변 근거로 쓰지 않고 사람 검토 목록으로 넘긴다.
- 같은 값을 원문 글에서 다시 찾는 결정론 대조(same_value_in_source)와, 청크 글에서 보류 셀 값을
  지우는 sanitize_text를 함께 제공한다. 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any

from ..domain.evidence import CONFIDENCE_THRESHOLD, CellEvidence, CellRef, review_reason

REVIEW_PLACEHOLDER = "검토 보류(사람 확인 필요)"
_NUMBER = re.compile(r"[+-]?\d[\d,]*(?:\.\d+)?%?")


def column_letter(index: int) -> str:
    """1부터 시작하는 열 번호 → Excel 열 글자(A, B, …, AA)."""
    if index < 1:
        raise ValueError("열 번호는 1 이상이어야 해요")
    letters = ""
    n = index
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def parse_address(address: str) -> tuple[int, int]:
    """A1 표기 → (행, 열). 잘못된 주소는 ValueError."""
    m = re.fullmatch(r"([A-Za-z]{1,3})([1-9]\d{0,6})", address.strip())
    if not m:
        raise ValueError(f"셀 주소를 읽을 수 없어요: {address!r}")
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - 64)
    return int(m.group(2)), col


def make_ref(row: int, col: int, *, sheet: str | None = None, address: str | None = None) -> dict[str, Any]:
    ref = CellRef(sheet=sheet, row=row, col=col, address=address or f"{column_letter(col)}{row}")
    return ref.model_dump()


def normalize_value(value: str) -> str:
    """대조용 정규화: NFKC·소문자·천 단위 쉼표 제거·공백 접기."""
    text = unicodedata.normalize("NFKC", value).casefold()
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    return " ".join(text.split())


def same_value_in_source(value: str | None, source_text: str | None) -> bool:
    """같은 값(숫자·문자열)이 원문 좌표 글 안에 그대로 있는가 — 결정론 대조."""
    if value is None or source_text is None:
        return False
    needle = normalize_value(value)
    return bool(needle) and needle in normalize_value(source_text)


def _clip(text: str | None, limit: int) -> str | None:
    """실제 문서의 긴 머리글·메모도 셀 계약 길이 안으로 줄인다(파싱을 깨지 않는다)."""
    if text is None or len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def judge_cell(
    *,
    row: int,
    col: int,
    value: str | None = None,
    confidence: float | None = None,
    verified: bool = False,
    sheet: str | None = None,
    address: str | None = None,
    field: str | None = None,
    source_text: str | None = None,
    used_in_answer: bool = False,
) -> dict[str, Any]:
    """셀 하나의 결정론 판정 결과(CellEvidence)를 dict로 돌려준다.

    source_text를 주면 '같은 값이 원문에 있는가' 대조를 통과할 때만 verified=true가 된다.
    confidence가 0~1 밖이거나 유한하지 않으면 ValueError.
    """
    if confidence is not None and (not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0):
        raise ValueError("셀 신뢰도는 0~1 사이의 유한한 수여야 해요")
    if row < 1 or col < 1:
        raise ValueError("셀 좌표는 1 이상이어야 해요")
    ok = bool(verified) or same_value_in_source(value, source_text)
    reason = review_reason(confidence, ok)
    evidence = CellEvidence(
        cell_ref=CellRef(sheet=_clip(sheet, 200), row=row, col=col, address=address or f"{column_letter(col)}{row}"),
        field=_clip(field, 200),
        value=_clip(value, 4000),
        confidence=confidence,
        verified=ok,
        needs_human_review=reason is not None,
        usable_as_evidence=reason is None,
        reason=reason,
        used_in_answer=used_in_answer and reason is None,
    )
    return evidence.model_dump(mode="json")


def summarize(cells: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """셀 근거 묶음 요약. 검토 보류 셀은 목록으로 남겨 화면 배지·검토 부담에 쓴다."""
    items = [c for c in cells if isinstance(c, dict)]
    review = [c for c in items if c.get("needs_human_review")]
    usable = [c for c in items if c.get("usable_as_evidence")]
    return {
        "total": len(items),
        "verified": sum(1 for c in items if c.get("verified")),
        "needs_human_review": len(review),
        "usable": len(usable),
        "used_in_answer": sum(1 for c in items if c.get("used_in_answer")),
        "unverified_used_in_answer": sum(1 for c in items if c.get("used_in_answer") and c.get("needs_human_review")),
        "review_items": [
            {
                "address": (c.get("cell_ref") or {}).get("address"),
                "sheet": (c.get("cell_ref") or {}).get("sheet"),
                "field": c.get("field"),
                "reason": c.get("reason"),
                "confidence": c.get("confidence"),
            }
            for c in review[:20]
        ],
    }


def sanitize_text(text: str, cells: Sequence[dict[str, Any]]) -> str:
    """청크 글에서 사람 검토 보류 셀의 값 부분을 자리표시로 바꾼다 — 답변 근거로 쓰지 않는다.

    셀 메타의 part('B4 (금액): 60000')를 그대로 찾아 'B4 (금액): 검토 보류(사람 확인 필요)'로 바꾼다.
    보류 셀이 없으면 원문을 그대로 돌려준다.
    """
    out = text
    for cell in cells:
        part = cell.get("part") if isinstance(cell, dict) else None
        if not (isinstance(part, str) and part and cell.get("needs_human_review")):
            continue
        head = part.split(":", 1)[0].strip() if ":" in part else (cell.get("cell_ref") or {}).get("address", "")
        if part in out and head:
            out = out.replace(part, f"{head}: {REVIEW_PLACEHOLDER}")
    return out


def threshold() -> float:
    return CONFIDENCE_THRESHOLD
