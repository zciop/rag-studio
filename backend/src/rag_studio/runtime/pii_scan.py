"""자료 글에서 개인정보로 보이는 값을 규칙으로 찾는다(v6 A07). 모델을 부르지 않는다.

찾은 값은 돌려주지 않는다. 종류·위치(정규화 원문의 char 범위)·가린 미리보기만 낸다.
가린 글(`adapters/redact.py`)은 밖으로 나가는 글을 넓게 가리고, 여기는 위험 보고용이라
주민등록번호 검증 숫자·카드 Luhn처럼 오탐을 줄이는 검사를 더한다. 완전한 탐지가 아니다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

VERSION = 1

#: 종류 → 심각도. 혼자서 사람을 특정하거나 돈·신분에 닿는 값이 high.
SEVERITY = {
    "rrn": "high",
    "card": "high",
    "passport": "high",
    "bank_account": "high",
    "phone": "medium",
    "email": "medium",
}
KINDS = tuple(SEVERITY)

# 값 앞(또는 뒤) 같은 줄의 이 글자 수 안에서 낱말을 찾는다.
BEFORE, AFTER = 40, 20

_RRN_WORDS = re.compile(r"주민\s?(?:등록)?\s?번호|외국인\s?등록\s?번호|resident\s+registration|\bRRN\b", re.I)
_BANK_WORDS = re.compile(
    r"계좌|입금|송금|이체|예금주|은행|농협|신협|새마을금고|우체국|카카오뱅크|토스뱅크|케이뱅크"
    r"|bank|account\s*(?:no|number|#)|\bacct\b|\bA/C\b",
    re.I,
)
_PASSPORT_WORDS = re.compile(r"여권|passport", re.I)

_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9-])"
)
_RRN = re.compile(r"(?<![\d-])(\d{2})(\d{2})(\d{2})\s?-?\s?([1-8])(\d{6})(?![\d-])")
_CARD = re.compile(
    r"(?<![\d-])(?:[2-69]\d{3}([ -])\d{4}\1\d{4}\1\d{1,7}|3\d{3}([ -])\d{6}\2\d{4,5}|[2-69]\d{12,18})(?![\d-])"
)
_PASSPORT = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{1,2}\d{7,8}|[A-Z]\d{3}[A-Z]\d{4})(?![A-Za-z0-9])")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?![A-Za-z0-9])")
_ACCOUNT = re.compile(r"(?<![\d-])(?:\d{2,6}(?:-\d{2,7}){1,4}|\d{10,16})(?![\d-])")
_PHONE = re.compile(
    # 한국 휴대전화·안심번호·인터넷 전화
    r"(?<![\d+-])(?:01[016789]|050\d|070)[-. ]?\d{3,4}[-. ]?\d{4}(?![\d-])"
    # 한국 지역 번호(02, 031~064). 가운데와 끝 사이에 구분자가 있어야 한다.
    r"|(?<![\d+-])\(?0(?:2|[3-6][1-5])\)?[-. )]\s?\d{3,4}[-. ]\d{4}(?![\d-])"
    # 국제 번호
    r"|(?<![\w+])\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d{1,4}(?:[ .-]\d{2,4}){1,4}(?![\d])"
)


@dataclass(frozen=True)
class Hit:
    """찾은 값 하나. 원래 값은 담지 않는다."""

    kind: str
    start: int
    end: int
    preview: str
    checked: bool  # 검증 숫자·Luhn·IBAN 검사를 통과했으면 True, 앞뒤 낱말로만 찾았으면 False

    @property
    def severity(self) -> str:
        return SEVERITY[self.kind]


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def rrn_valid(digits: str) -> bool:
    """주민등록번호(1~4)·외국인등록번호(5~8) 검증 숫자. 2020-10 이후 번호는 맞지 않을 수 있다."""
    if len(digits) != 13:
        return False
    s = sum(int(d) * w for d, w in zip(digits[:12], (2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5), strict=True))
    base = 13 if digits[6] in "5678" else 11
    return (base - s % 11) % 10 == int(digits[12])


def luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c)
        total += d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2)
    return bool(digits) and total % 10 == 0


def iban_valid(text: str) -> bool:
    raw = text.replace(" ", "")
    if not 15 <= len(raw) <= 34:
        return False
    moved = raw[4:] + raw[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _keep(raw: str, last: int, first: int = 0) -> str:
    """숫자·글자를 *로 바꾸되 앞 first개, 뒤 last개 숫자는 남긴다. 구분자는 그대로 둔다."""
    total = sum(c.isalnum() for c in raw)
    out, seen = [], 0
    for c in raw:
        if c.isalnum():
            seen += 1
            out.append(c if seen <= first or seen > total - last else "*")
        else:
            out.append(c)
    return "".join(out)


def mask(kind: str, raw: str) -> str:
    """종류별 가린 미리보기. 원래 값을 되살릴 수 없게 가운데를 모두 가린다."""
    if kind == "email":
        local, _, domain = raw.partition("@")
        return (local[0] if len(local) > 1 else "") + "***@" + domain
    if kind in ("rrn", "passport"):
        return _keep(raw, 0)
    if kind == "phone":
        head = re.match(r"\+?\(?\d+", raw)
        lead = len(_digits(head.group())) if head and len(_digits(raw)) > 8 else 0
        return _keep(raw, 4, min(lead, 3))
    return _keep(raw, 4)  # card·bank_account: 끝 4자리만


def _near(text: str, start: int, end: int, words: re.Pattern[str], after: bool = True) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if words.search(text[max(line_start, start - BEFORE) : start]):
        return True
    return after and bool(words.search(text[end : min(line_end, end + AFTER)]))


def _emails(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _EMAIL.finditer(text):
        yield "email", m.start(), m.end(), True


def _rrns(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _RRN.finditer(text):
        month, day = int(m[2]), int(m[3])
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        ok = rrn_valid(_digits(m.group()))
        # 2020년 10월 이후 번호는 검증 숫자가 맞지 않을 수 있어, '주민등록번호'라고 적힌 곳은 검사 없이 센다.
        if ok or _near(text, m.start(), m.end(), _RRN_WORDS, after=False):
            yield "rrn", m.start(), m.end(), ok


def card_brand_ok(digits: str) -> bool:
    """알려진 카드 앞자리(IIN)와 길이. 주문번호처럼 우연히 Luhn을 통과한 숫자열을 줄인다."""
    n, two, four = len(digits), int(digits[:2]), int(digits[:4])
    return (
        (digits[0] == "4" and n in (13, 16, 19))  # Visa
        or ((51 <= two <= 55 or 2221 <= four <= 2720) and n == 16)  # Mastercard
        or (two in (34, 37) and n == 15)  # Amex
        or ((two in (36, 38) or 300 <= int(digits[:3]) <= 305) and n == 14)  # Diners
        or ((digits.startswith(("6011", "65", "62")) or 644 <= int(digits[:3]) <= 649) and 16 <= n <= 19)
        or (3528 <= four <= 3589 and 16 <= n <= 19)  # JCB
        or (digits[0] == "9" and n == 16)  # 국내 전용 카드
    )


def _cards(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _CARD.finditer(text):
        digits = _digits(m.group())
        if 13 <= len(digits) <= 19 and card_brand_ok(digits) and luhn(digits):
            yield "card", m.start(), m.end(), True


def _passports(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _PASSPORT.finditer(text):
        if _near(text, m.start(), m.end(), _PASSPORT_WORDS):
            yield "passport", m.start(), m.end(), False


def _accounts(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _IBAN.finditer(text):
        if iban_valid(m.group()):
            yield "bank_account", m.start(), m.end(), True
    for m in _ACCOUNT.finditer(text):
        if 10 <= len(_digits(m.group())) <= 16 and _near(text, m.start(), m.end(), _BANK_WORDS):
            yield "bank_account", m.start(), m.end(), False


def _phones(text: str) -> Iterator[tuple[str, int, int, bool]]:
    for m in _PHONE.finditer(text):
        start, raw = m.start(), m.group()
        if raw.startswith("+"):
            # '-'로 이은 번호 뒤에 띄어 쓴 숫자(연도 등)는 다른 값이다.
            if "-" in raw[1:] and (space := raw.find(" ", raw.rfind("-"))) > 0:
                raw = raw[:space]
            # 그래도 너무 길면 마지막 묶음부터 덜어낸다.
            while len(_digits(raw)) > 15 and (cut := max(raw.rfind(" "), raw.rfind("-"), raw.rfind("."))) > 0:
                raw = raw[:cut]
            if not 9 <= len(_digits(raw)) <= 15:
                continue
        yield "phone", start, start + len(raw), True


# 앞의 것이 먼저 자리를 차지한다. 맥락이 필요한 계좌를 전화번호보다 먼저 본다.
FINDERS: tuple[Callable[[str], Iterator[tuple[str, int, int, bool]]], ...] = (
    _emails,
    _rrns,
    _cards,
    _passports,
    _accounts,
    _phones,
)


def scan(text: str) -> list[Hit]:
    """겹치지 않는 값 목록(위치 순). 원래 값은 담지 않는다."""
    taken: list[tuple[int, int]] = []
    hits: list[Hit] = []
    for finder in FINDERS:
        for kind, start, end, checked in finder(text):
            if any(start < b and a < end for a, b in taken):
                continue
            taken.append((start, end))
            hits.append(Hit(kind, start, end, mask(kind, text[start:end]), checked))
    return sorted(hits, key=lambda h: h.start)


def mask_text(text: str) -> str:
    """글 안의 찾은 값을 모두 가린 미리보기로 바꾼다. 인용문을 보여 줄 때 쓴다."""
    out, pos = [], 0
    for h in scan(text):
        out += [text[pos : h.start], h.preview]
        pos = h.end
    return "".join(out) + text[pos:]
