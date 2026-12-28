"""표·필드 셀 근거의 결정론 판정 헬퍼(셀 검증 패턴).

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
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from ..domain.evidence import CONFIDENCE_THRESHOLD, CellEvidence, CellRef, ValueBasis, review_reason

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
    value_basis: ValueBasis | None = None,
) -> dict[str, Any]:
    """셀 하나의 결정론 판정 결과(CellEvidence)를 dict로 돌려준다.

    source_text를 주면 '같은 값이 원문에 있는가' 대조를 통과할 때만 verified=true가 된다.
    confidence가 0~1 밖이거나 유한하지 않으면 ValueError.
    value_basis="stored_formula"는 파일에 저장된 수식 결과다: 답에 쓰지만 verified로 올리지 않는다.
    """
    if confidence is not None and (not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0):
        raise ValueError("셀 신뢰도는 0~1 사이의 유한한 수여야 해요")
    if row < 1 or col < 1:
        raise ValueError("셀 좌표는 1 이상이어야 해요")
    ok = bool(verified) or same_value_in_source(value, source_text)
    reason = review_reason(confidence, ok, value_basis)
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
        value_basis=value_basis,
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
        "stored_formula_used": sum(
            1 for c in items if c.get("used_in_answer") and c.get("value_basis") == "stored_formula"
        ),
        "filled_formula_used": sum(
            1 for c in items if c.get("used_in_answer") and c.get("value_basis") == "filled_formula"
        ),
        "human_approved_used": sum(
            1 for c in items if c.get("used_in_answer") and c.get("value_basis") == "human_approved"
        ),
        "review_in_answer": sum(1 for c in items if c.get("review_in_answer")),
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
        # 글에서 옮긴 문장(sentence)은 앞부분에도 숫자가 있을 수 있어 주소만 남긴다.
        # 머리글에 쌍점이 있어도('매출 (단위: 원)') 머리글은 그대로 두고 값만 가린다.
        named = "): " in part
        if cell.get("sentence"):
            head = str(cell.get("address") or "")
        else:
            head = part.split("): ", 1)[0] + ")" if named else part.split(":", 1)[0].strip() if ":" in part else ""
        head = head or (cell.get("cell_ref") or {}).get("address", "")
        if not head:
            continue
        if part in out:
            out = out.replace(part, f"{head}: {REVIEW_PLACEHOLDER}")
            continue
        # 청크 경계가 이 칸을 갈랐으면 값의 일부가 남는다. 앞뒤 끝에 걸친 조각도 가린다.
        keep = len(head)
        tail = next((n for n in range(min(len(part), len(out)), keep, -1) if out.endswith(part[:n])), 0)
        if tail:
            out = f"{out[:-tail]}{head}: {REVIEW_PLACEHOLDER}"
        size = next((n for n in range(min(len(part) - 1, len(out)), 0, -1) if out.startswith(part[-n:])), 0)
        if size and re.match(r"\s*(?:\||\n|$)", out[size:]):
            out = f"{REVIEW_PLACEHOLDER}{out[size:]}"
    return out


_STORED_MARK = re.compile(r"\((?:저장된|직접 계산한) 수식 결과\)$")


def appears_in(cell: dict[str, Any], answer: str | None) -> bool:
    """이 셀이 답 글에 나왔는가. 원문을 옮긴 답은 셀 조각으로, 바꿔 쓴 답은 값으로 찾는다."""
    part = cell.get("part")
    if not answer or not isinstance(part, str) or ": " not in part:
        return False
    head, value = part.split("): ", 1) if "): " in part else part.split(": ", 1)
    if cell.get("needs_human_review"):
        return f"{head}): {REVIEW_PLACEHOLDER}" in answer or f"{head}: {REVIEW_PLACEHOLDER}" in answer
    if part in answer:
        return True
    if re.search(r"[A-Z]{1,3}\d+ \(", answer):
        return False  # 행을 그대로 옮긴 답이다. 다른 행에 같은 값이 있어도 이 셀을 쓴 것은 아니다.
    needle = normalize_value(_STORED_MARK.sub("", value))
    pattern = rf"(?<![\w.]){re.escape(needle)}(?![\d.]*\d)"
    return bool(needle) and re.search(pattern, normalize_value(answer)) is not None


_ROW_CELL = re.compile(r"(?P<address>[A-Z]{1,3}\d+) \((?P<label>.*)\): (?P<value>.*)", re.S)


def row_cells(sentence: str) -> list[tuple[str, str, str]]:
    """엑셀 행 글('시트 S / 행 4 | A4 (구분): 합계 | B4 (매출): …')에서 (주소, 열 이름, 값)을 읽는다."""
    out = []
    for piece in sentence.split(" | "):
        match = _ROW_CELL.fullmatch(piece.strip())
        if match:
            out.append((match["address"], match["label"], match["value"]))
    return out


def withheld_answer(sentence: str, asked: Callable[[str], bool]) -> list[tuple[str, str]]:
    """질문이 묻는 값이 이 행에서 가려졌으면 그 셀들의 (주소, 열 이름). 답할 값이 남아 있으면 빈 목록.

    asked(글)은 그 글에 질문의 핵심어가 있는지 알려 준다. 가린 열을 물었는데 가리지 않은 다른 열은 묻지 않았거나,
    남은 값이 모두 질문에 이미 있는 이름표뿐이면 이 행으로는 답할 수 없다.
    """
    if REVIEW_PLACEHOLDER not in sentence:
        return []
    cells = row_cells(sentence)
    hidden = [(address, label) for address, label, value in cells if REVIEW_PLACEHOLDER in value]
    shown = [(label, value) for _, label, value in cells if REVIEW_PLACEHOLDER not in value]
    if not hidden:
        return []
    wants_hidden = any(asked(label) for _, label in hidden)
    wants_shown = any(asked(label) for label, _ in shown)
    if (wants_hidden and not wants_shown) or all(asked(value) for _, value in shown):
        return hidden
    return []


def threshold() -> float:
    return CONFIDENCE_THRESHOLD
