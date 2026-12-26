"""결정론 위험 페이지 탐지(M3) — 유료 호출 전에 '이 쪽은 로컬 파서가 깨질 수 있다'를 글에서 고른다.

신호(모두 규칙 기반, 모델·네트워크 없음):
- EMPTY_TEXT_LAYER(3): 글자 층이 거의 없음(스캔 이미지) — OCR/VL 없이는 읽을 수 없다
- OCR_DIGIT_CONFUSION(3): OCR 글자 층의 숫자 오식 패턴 — '684,29 lr', '1O0', '1 234', '684, 29' 등
- HEADER_VALUE_SPLIT(2): 머리글 줄과 값 줄이 따로 떨어져 나옴, 또는 여러 줄 머리글이 값과 분리됨
- WHITESPACE_ALIGNED_TABLE(1): 선 없이 공백 정렬만으로 표가 보임(pypdf 글에는 열 구분이 사라지기 쉬움)

risk = 점수 합계 >= RISK_THRESHOLD(2). 공백 정렬 신호 하나만으로는 위험 페이지로 보지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

EMPTY_TEXT_MIN = 20
RISK_THRESHOLD = 2
SIGNAL_WEIGHTS: dict[str, int] = {
    "EMPTY_TEXT_LAYER": 3,
    "OCR_DIGIT_CONFUSION": 3,
    "HEADER_VALUE_SPLIT": 2,
    "WHITESPACE_ALIGNED_TABLE": 1,
}

_NUM_TOKEN = re.compile(r"^[\(\[\-−–+△▲$€£¥₩]*\d[\d,]*(?:\.\d+)?(?:%|％)?[\)\]]?$")
_YEAR_TOKEN = re.compile(r"^(?:19|20)\d{2}$")
_SENTENCE_END = (".", "!", "?", "다.", "요.")

_OCR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "digits_then_confusable_letters",
        re.compile(r"(?<![\w.,])\d[\d,.]*\s+(?:lr|lt|lo|ll|io|i[o0]|l[o0])(?![\w])", re.I),
    ),
    ("letter_inside_digits", re.compile(r"(?<![\w.,])\d+[OoIlSsB]\d+(?:[.,]\d+)?(?![\w.])")),
    ("letter_then_digits", re.compile(r"(?<![\w.,])[OoIl][.,]?\d{2,}(?![\w.])")),
    ("space_thousands", re.compile(r"(?<![\w.,])\d{1,2}(?: \d{3})+(?:[.,]\d+)?(?![\w])")),
    ("space_after_separator", re.compile(r"(?<!\w)\d+[.,]\s+\d{1,3}(?![\w])")),
)
_STRONG_PATTERNS = frozenset({"digits_then_confusable_letters", "letter_inside_digits", "letter_then_digits"})


def _norm(text: Any) -> str:
    if text is None:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def _is_num_token(tok: str) -> bool:
    return bool(_NUM_TOKEN.fullmatch(tok))


def _numeric_only_line(line: str) -> list[str] | None:
    toks = line.split()
    if not toks or not all(_is_num_token(t) for t in toks):
        return None
    return toks


def _label_only_line(line: str) -> bool:
    """숫자 없이 짧은 이름만 있는 줄(표 머리글·행 이름 후보). 문장 끝 부호가 있으면 문장으로 본다."""
    if not line or len(line) > 60:
        return False
    if line.endswith(_SENTENCE_END):
        return False
    toks = line.split()
    if not (1 <= len(toks) <= 6):
        return False
    if any(_is_num_token(t) for t in toks):
        return False
    return any(ch.isalpha() for ch in line)


def _header_like_line(line: str) -> bool:
    if not _label_only_line(line):
        return False
    toks = line.split()
    if len(toks) < 2:
        return False
    return sum(len(t) for t in toks) / len(toks) <= 12


def _has_multiple_numbers(line: str) -> bool:
    return sum(1 for tok in line.split() if _is_num_token(tok)) >= 2


def _header_value_split(lines: Sequence[str]) -> dict[str, Any]:
    pairs: list[dict[str, str]] = []
    i = 0
    while i < len(lines):
        if _label_only_line(lines[i]):
            block: list[str] = []
            j = i + 1
            while j < len(lines):
                toks = _numeric_only_line(lines[j])
                if toks is None:
                    break
                block.append(lines[j])
                j += 1
            if block:
                tokens = [tok for b in block for tok in b.split()]
                has_value = any(not _YEAR_TOKEN.match(tok) for tok in tokens)
                if len(tokens) >= 2 and has_value and len(block) <= 6:
                    pairs.append({"label": lines[i][:120], "values": " ".join(block)[:160]})
                    i = j
                    continue
        i += 1
    header_stack = 0
    for i in range(len(lines) - 3):
        if all(_header_like_line(x) for x in lines[i : i + 3]) and _has_multiple_numbers(lines[i + 3]):
            header_stack += 1
    return {"pairs": pairs[:8], "pair_count": len(pairs), "header_stack": header_stack}


def _ocr_confusions(text: str) -> list[dict[str, str]]:
    matches: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for name, pattern in _OCR_PATTERNS:
        for m in pattern.finditer(text):
            token = " ".join(m.group(0).split())
            key = (name, token)
            if key in seen:
                continue
            seen.add(key)
            matches.append({"pattern": name, "token": token})
            if len(matches) >= 12:
                return matches
    return matches


def _whitespace_table(lines: Sequence[str]) -> list[str]:
    hits: list[str] = []
    for line in lines:
        if len(line) > 240:
            continue
        chunks = [c.strip() for c in re.split(r"\s{2,}", line) if c.strip()]
        if len(chunks) < 3:
            continue
        numeric = sum(1 for ch in chunks if _is_num_token(ch))
        if numeric >= 2:
            hits.append(line[:160])
    return hits


def assess_page_text(text: str, *, min_chars: int = EMPTY_TEXT_MIN) -> list[dict[str, Any]]:
    """쪽 하나의 글에서 위험 신호 목록을 돌려준다. 신호가 없으면 빈 목록."""
    stripped = _norm(text)
    if len(stripped) < min_chars:
        return [
            {
                "code": "EMPTY_TEXT_LAYER",
                "weight": SIGNAL_WEIGHTS["EMPTY_TEXT_LAYER"],
                "count": len(stripped),
                "evidence": {"chars": len(stripped)},
            }
        ]
    signals: list[dict[str, Any]] = []
    lines = [ln for ln in (_norm(raw) for raw in text.splitlines()) if ln]
    raw_lines = [unicodedata.normalize("NFKC", raw).strip() for raw in text.splitlines() if raw.strip()]
    split = _header_value_split(lines)
    if split["pair_count"] >= 2 or split["header_stack"] >= 1:
        signals.append(
            {
                "code": "HEADER_VALUE_SPLIT",
                "weight": SIGNAL_WEIGHTS["HEADER_VALUE_SPLIT"],
                "count": split["pair_count"] + split["header_stack"],
                "evidence": split,
            }
        )
    confusions = _ocr_confusions(unicodedata.normalize("NFKC", text))
    if confusions:
        # 글자 혼동(lr·O)은 강한 신호, 공백 끼임만 있으면 약한 신호로 본다.
        strong = any(m["pattern"] in _STRONG_PATTERNS for m in confusions)
        weight = SIGNAL_WEIGHTS["OCR_DIGIT_CONFUSION"] if strong else 1
        signals.append(
            {
                "code": "OCR_DIGIT_CONFUSION",
                "weight": weight,
                "count": len(confusions),
                "evidence": {"matches": confusions},
            }
        )
    spaced = _whitespace_table(raw_lines)
    if len(spaced) >= 2:
        signals.append(
            {
                "code": "WHITESPACE_ALIGNED_TABLE",
                "weight": SIGNAL_WEIGHTS["WHITESPACE_ALIGNED_TABLE"],
                "count": len(spaced),
                "evidence": {"lines": spaced[:5]},
            }
        )
    return signals


def assess_page(page: int, text: str) -> dict[str, Any]:
    signals = assess_page_text(text)
    score = sum(int(s["weight"]) for s in signals)
    return {
        "page": page,
        "chars": len(_norm(text)),
        "risk": score >= RISK_THRESHOLD,
        "risk_score": score,
        "signals": signals,
    }


def detect_risk_pages(pages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """pages: [{'page': 1, 'text': '...'}] → 쪽별 위험 판정 목록."""
    out: list[dict[str, Any]] = []
    for i, page in enumerate(pages):
        raw_page = page.get("page")
        page_no = raw_page if isinstance(raw_page, int) else i + 1
        out.append(assess_page(page_no, str(page.get("text") or "")))
    return out
