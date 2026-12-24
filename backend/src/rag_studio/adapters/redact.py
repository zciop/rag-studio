"""밖으로 나갈 수 있는 글에서 비밀값과 개인정보를 가린다. 완전한 탐지가 아니므로 사람이 미리보기로 확인한다."""

from __future__ import annotations

import re

from ..secret_patterns import PATTERNS

# 저장소 검사(PATTERNS)에는 없지만 밖으로 내보낼 때는 가려야 하는 것
SERVICES = {
    "개인 키": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    "Tavily 키": re.compile(r"\btvly-[A-Za-z0-9_-]{8,}"),
    "LangSmith 키": re.compile(r"\blsv2_[A-Za-z0-9_]{8,}"),
    "Composio 키": re.compile(r"\b(?:ak|ck|comp)_[A-Za-z0-9_-]{12,}"),
    "인증 토큰": re.compile(r"(?i:\bbearer )[A-Za-z0-9._~+/=-]{8,}|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),
    "비밀 설정값": re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|passwd|password)\s?[=:]\s?[\"']?(?=[\w./+-]*\d)[\w./+-]{6,}"
    ),
}
# 순서가 중요하다. 긴 숫자열(주민등록번호·카드)을 전화번호보다 먼저 본다.
PERSONAL = {
    "주소 속 인증정보": re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),
    "이메일": re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "주민등록번호": re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)"),
    "카드 번호": re.compile(r"(?<!\d)\d(?:[ -]?\d){12,}(?!\d)"),
    "전화번호": re.compile(
        r"(?<![\d-])(?:\+\d{1,3}[ -]?)?\(?0?\d{1,3}\)?[ -]\d{3,4}[ -]\d{4}(?![\d-])|(?<!\d)01\d{8,9}(?!\d)"
    ),
}


def _luhn(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return len(digits) >= 13 and total % 10 == 0


def _cards(m: re.Match[str]) -> tuple[str, int]:
    """긴 숫자열 안에서 카드 번호를 찾는다. 뒤에 유효기간이 붙어 있어도 찾는다."""
    text, out, at, found = m.group(), "", 0, 0
    starts = [i for i, c in enumerate(text) if c.isdigit() and (i == 0 or not text[i - 1].isdigit())]
    for start in starts:
        if start < at:
            continue
        ends = [i + 1 for i in range(start, len(text)) if text[i].isdigit()][12:19]
        end = next((e for e in reversed(ends) if text[start] in "23456" and _luhn(text[start:e])), None)
        if end is not None:
            out += text[at:start] + "[카드 번호]"
            at, found = end, found + 1
    return out + text[at:], found


def redact(text: str) -> tuple[str, dict[str, int]]:
    """(가린 글, 종류별 개수)."""
    counts: dict[str, int] = {}
    for name, pattern in {**SERVICES, **{k: v for k, v in PATTERNS.items() if k not in SERVICES}, **PERSONAL}.items():

        def hide(m: re.Match[str], name: str = name) -> str:
            if name == "카드 번호":
                hidden, n = _cards(m)
                if n:
                    counts[name] = counts.get(name, 0) + n
                return hidden
            counts[name] = counts.get(name, 0) + 1
            tail = " " if m.group().endswith(" ") else ""
            return f"[{name}]{tail}"

        text = pattern.sub(hide, text)
    return text, counts


def merge(into: dict[str, int], more: dict[str, int]) -> None:
    for k, v in more.items():
        into[k] = into.get(k, 0) + v
