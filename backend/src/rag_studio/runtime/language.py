"""언어 감지와 검색용 정규화(rag_runtime — Studio·내보내기 공통, 순수 함수).

- 원문은 바꾸지 않는다. normalize_for_search의 결과는 색인·질의 토큰을 만들 때만 쓰고 저장하지 않는다.
  그래서 근거 위치(locator)는 언제나 원문 기준이다.
- 감지는 문자 체계와 영어 기능어만 본다. 확신할 수 없으면 추측하지 않고 unknown·latin으로 둔다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Language = Literal["ko", "en", "ja", "zh", "latin", "mixed", "unknown"]
LANGUAGE_RULES_VERSION = "1"

HANGUL = r"\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7ff"
KANA = r"\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f"
HAN = r"\u3005\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f"
LATIN = r"A-Za-z\u00c0-\u024f\u1e00-\u1eff"
_COUNT = {name: re.compile(f"[{chars}]") for name, chars in (("ko", HANGUL), ("ja", KANA), ("han", HAN))}
_LATIN_WORD = re.compile(f"[{LATIN}]+(?:['’][{LATIN}]+)*")
# 다른 라틴 문자 언어와 잘 겹치지 않는 영어 기능어만 쓴다.
_ENGLISH_WORDS = (
    "the of and to is are was were be been for with that this these those which what who whom whose when where why how"
    " by from as it its at not have has had do does did can could will would should may must than then there their they"
    " he she his her you your we our into about after before between each other such only if"
)
_ENGLISH = frozenset(_ENGLISH_WORDS.split())
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))
_PUNCTUATION = str.maketrans(
    {**dict.fromkeys("‐‑‒–—―−", "-"), **dict.fromkeys("‘’‚‛′", "'"), **dict.fromkeys("“”„‟″", '"')}
)


def normalize_for_search(text: str) -> str:
    """호환 문자(전각·합자·분해된 한글)를 합치고, 보이지 않는 문자와 문장 부호의 변형을 없앤다."""
    return unicodedata.normalize("NFKC", text).translate(_INVISIBLE).translate(_PUNCTUATION).casefold()


@dataclass(frozen=True)
class LanguageProfile:
    """language: 대표 언어. shares: 글자 기준 비율(한글은 한 글자, 라틴 문자는 한 단어를 한 단위로 센다)."""

    language: Language
    shares: dict[str, float]
    units: int


def detect(text: str) -> LanguageProfile:
    """문자 체계 비율로 언어를 고른다. 한 언어가 80%에 못 미치고 다른 언어가 20%를 넘으면 mixed다."""
    norm = unicodedata.normalize("NFKC", text)
    hangul, kana, han = (len(_COUNT[name].findall(norm)) for name in ("ko", "ja", "han"))
    words = [w.casefold() for w in _LATIN_WORD.findall(norm)]
    counts: dict[str, int] = {"ko": hangul}
    # 가나가 있으면 한자는 일본어로, 한글이 훨씬 많으면 한국어 문서의 한자 표기로 본다.
    if kana and kana * 20 >= han:
        counts["ja"] = kana + han
    elif hangul > han:
        counts["ko"] += han
    else:
        counts["zh"] = han
        counts["ja"] = kana
    if words:
        english = sum(w in _ENGLISH for w in words)
        plain = all(w.isascii() for w in words)
        # 짧은 질의에는 기능어가 없을 수 있다. 긴 글에 영어 기능어가 거의 없으면 영어라고 하지 않는다.
        counts["en" if english * 12 >= len(words) or (plain and len(words) < 12) else "latin"] = len(words)
    counts = {k: v for k, v in counts.items() if v}
    total = sum(counts.values())
    if not total:
        return LanguageProfile("unknown", {}, 0)
    shares = {k: round(v / total, 4) for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))}
    top = next(iter(shares))
    return LanguageProfile(top if shares[top] >= 0.8 else "mixed", shares, total)  # type: ignore[arg-type]


def pair(question: str, document: str) -> str:
    """질문 언어→문서 언어(예: ko→en). 평가 결과를 언어 방향별로 나눌 때 쓴다."""
    return f"{detect(question).language}→{detect(document).language}"


def summarize(texts: Iterable[str]) -> LanguageProfile:
    return detect("\n".join(texts))
