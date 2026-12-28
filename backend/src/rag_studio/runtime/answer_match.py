"""답과 정답의 값을 견준다. 정답 숫자가 들어 있기만 한 답을 맞음으로 세지 않는다.

글자 대조라 뜻이 같은 다른 표현은 틀림으로 나온다. 사람 평가가 있으면 그 값을 먼저 쓴다.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Literal

Grade = Literal["right", "mixed", "wrong"]

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# 값이 아니라 자리나 때를 가리키는 수: 칸 주소(B5)·분기(Q1)·인용([1])·목록 번호·날짜·연도.
_LABELS = re.compile(
    r"\[\d+\]"
    r"|(?<![\w.])[A-Za-z]{1,3}-?\d+(?![\d.,]*\d)"
    r"|^\s*\d{1,2}[.)]\s"
    r"|(?<!\d)\d{4}[-./]\d{1,2}(?:[-./]\d{1,2})?(?!\d)"
    r"|(?<!\d)(?:[1-9]|1[0-2])\s*월(?:\s*\d{1,2}\s*일)?"
    r"|(?<!\d)[1-4]\s*(?:분기|/\s*4)"
    r"|(?<![\d,.])(?:19|20)\d\d(?![\d,]*\d|\.\d)\s*(?:년도?)?",
    re.M,
)


def numbers(text: str | None) -> list[Decimal]:
    """글에 나온 수의 크기. 부호와 쉼표는 뺀다."""
    found = _NUMBER.findall(unicodedata.normalize("NFKC", text or ""))
    return [Decimal(x.replace(",", "").rstrip(".")) for x in found]


def values(text: str | None) -> list[Decimal]:
    """자리·날짜를 가리키는 수를 뺀 값."""
    return numbers(_LABELS.sub(" ", unicodedata.normalize("NFKC", text or "")))


def _plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).strip(" .")


def contains(text: str, part: str) -> bool:
    """글에 그 표현이 있는지. 숫자와 영어 단어는 더 긴 수나 단어의 일부면 없는 것으로 본다(1,230 안의 30)."""
    squeezed, wanted = _plain(text), _plain(part)
    if not wanted:
        return False
    before = r"(?<![\d.,])" if wanted[0].isdigit() else r"(?<![a-z0-9])" if wanted[0].isascii() else ""
    after = r"(?!\d|[.,]\d)" if wanted[-1].isdigit() else r"(?![a-z0-9])" if wanted[-1].isalpha() else ""
    if wanted[-1].isalpha() and not wanted[-1].isascii():
        after = ""
    body = r"\s*".join(re.escape(c) for c in wanted if not c.isspace())
    return re.search(before + body + after, squeezed) is not None


def grade(answer: str | None, reference: str | None, question: str = "") -> Grade | None:
    """정답의 값만 말했으면 right, 정답과 함께 다른 값도 말했으면 mixed, 정답이 없으면 wrong. 견줄 정답이 없으면 None.

    질문에 이미 있는 수는 정답으로도 다른 값으로도 세지 않는다."""
    if not (reference or "").strip():
        return None
    if not (answer or "").strip():
        return "wrong"
    given = set(numbers(question))
    wanted = {n for n in numbers(reference) if n not in given}
    if not wanted:
        return "right" if contains(answer or "", reference or "") else "wrong"
    if not wanted <= set(numbers(answer)):
        return "wrong"
    return "mixed" if set(values(answer)) - wanted - given - set(numbers(reference)) else "right"
