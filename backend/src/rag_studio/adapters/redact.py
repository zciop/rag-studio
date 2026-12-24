"""밖으로 나갈 수 있는 글에서 비밀값과 개인정보를 가린다. 완전한 탐지가 아니므로 사람이 미리보기로 확인한다."""

from __future__ import annotations

import re

from ..secret_patterns import PATTERNS, SERVICES

# 순서가 중요하다. 긴 숫자열(주민등록번호·카드)을 전화번호보다 먼저 본다.
PERSONAL = {
    "주소 속 인증정보": re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
    "이메일": re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "주민등록번호": re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)"),
    # 붙여 쓴 13~19자리, 또는 카드에 적힌 묶음(4-4-4-4, 4-6-5). 뒤에 유효기간이 붙어 있어도 찾는다.
    "카드 번호": re.compile(
        r"(?<!\d)(?:[2-6]\d{12,18}|[2-6]\d{3}([ -])\d{4}\1\d{4}\1\d{4}|3\d{3}([ -])\d{6}\2\d{4,5})(?!\d)"
    ),
    "전화번호": re.compile(
        r"(?<![\d-])(?:\+\d{1,3}[ -]?)?\(?0?\d{1,3}\)?[ -]\d{3,4}[ -]\d{4}(?![\d-])|(?<!\d)01\d{8,9}(?!\d)"
        r"|\+\d{10,14}(?!\d)|(?<![\d.])0\d{1,2}[.)] ?\d{3,4}[.-]\d{4}(?![\d.])"
    ),
}


def _luhn(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def redact(text: str) -> tuple[str, dict[str, int]]:
    """(가린 글, 종류별 개수)."""
    counts: dict[str, int] = {}
    for name, pattern in {**SERVICES, **{k: v for k, v in PATTERNS.items() if k not in SERVICES}, **PERSONAL}.items():

        def hide(m: re.Match[str], name: str = name) -> str:
            if name == "카드 번호" and not _luhn(m.group()):
                return m.group()
            counts[name] = counts.get(name, 0) + 1
            tail = " " if m.group().endswith(" ") else ""
            return f"[{name}]{tail}"

        text = pattern.sub(hide, text)
    return text, counts


def merge(into: dict[str, int], more: dict[str, int]) -> None:
    for k, v in more.items():
        into[k] = into.get(k, 0) + v
