"""자료 하나의 특성과 자료 사이의 어긋남을 글자만 보고 찾는다. 모델을 부르지 않는다.

상충은 '값만 다르고 나머지가 같은 문장'으로 좁게 본다. 어느 쪽이 맞는지는 정하지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from . import document_scope
from .generate import INJECTION
from .language import detect

VERSION = 1
MAX_FACTS = 400
SAMPLE_CHARS = 200_000
MIN_LEN, MAX_LEN = 12, 240

# 소수점과 천 단위 쉼표에서는 문장을 끊지 않는다.
_SENTENCE = re.compile(r"(?:[^.!?。\n]|[.](?=\d))+[.!?。]?")
_UNIT = (
    r"(?:만\s*|억\s*|천\s*)?(?:원|일|개월|주|회|시간|분|초|년|%|퍼센트|명|박|km|킬로미터|건|차례|세|개|대|톤|kg|℃|도|배|호|점|m²|㎡|m)"
    r"(?![A-Za-z])"
    r"|(?:percent|days?|weeks?|months?|years?|hours?|minutes?|seconds?|people|employees|units?|items?|tons?|kilometers?"
    r"|miles?|times|degrees|dollars|euros|points?|million|billion)\b"
)
VALUE = re.compile(
    rf"(?:[$€£₩]\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion))?|(?<![\d.,])\d[\d,]*(?:\.\d+)?\s*(?:{_UNIT}))", re.I
)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_DATED = re.compile(
    r"(?:시행일?|개정일?|작성일|기준일|발행일|효력\s*발생일|effective(?:\s+(?:date|from|as\s+of))?|last\s+updated|updated(?:\s+on)?|"
    r"revised(?:\s+on)?|issued(?:\s+on)?|published(?:\s+on)?)\s*[:：]?\s*"
    r"(?P<y>(?:19|20)\d\d)(?:\s*[-./년]\s*(?P<m>\d{1,2})(?:\s*[-./월]\s*(?P<d>\d{1,2}))?)?",
    re.I,
)


@dataclass(frozen=True)
class Fact:
    """값이 든 문장. char 위치는 정규화한 원문 기준."""

    sentence: str
    value: str
    start: int
    end: int

    @property
    def template(self) -> str:
        at = self.sentence.find(self.value)
        return _squeeze(self.sentence[:at] + "\0" + self.sentence[at + len(self.value) :])


def _squeeze(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def facts(text: str, offset: int = 0) -> list[Fact]:
    """값이 하나 이상 든 짧은 문장. 표의 행과 지시문처럼 보이는 문장은 뺀다."""
    out = []
    for m in _SENTENCE.finditer(text):
        raw = m.group(0)
        sentence = raw.strip()
        if not MIN_LEN <= len(sentence) <= MAX_LEN or sentence[0] in "#|" or sentence.count("|") >= 2:
            continue
        if INJECTION.search(sentence) or (v := VALUE.search(sentence)) is None:
            continue
        start = offset + m.start() + len(raw) - len(raw.lstrip())
        out.append(Fact(sentence, v.group(0).strip(), start, start + len(sentence)))
    return out


def dated(name: str, text: str) -> str | None:
    """문서가 스스로 밝힌 날짜(YYYY, YYYY-MM, YYYY-MM-DD). 글의 시행일·개정일이 먼저, 없으면 파일 이름의 연도."""
    found = []
    for m in _DATED.finditer(text[:SAMPLE_CHARS]):
        month, day = int(m["m"] or 0), int(m["d"] or 0)
        if month > 12 or day > 31:
            continue
        found.append(m["y"] + (f"-{month:02d}" if month else "") + (f"-{day:02d}" if month and day else ""))
    if found:
        return max(found)
    years = _YEAR.findall(name)
    return max(years) if years else None


def profile(name: str, text: str, blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    language = detect(text[:SAMPLE_CHARS])
    return {
        "version": VERSION,
        "language": language.language,
        "language_shares": language.shares,
        "table_rows": sum(b.get("kind") == "table_row" for b in blocks),
        "broken_chars": text.count("\ufffd"),
        "dated": dated(name, text),
        "names": sorted(document_scope.numbered_names(name, text)),
        "facts": [[f.sentence, f.value, f.start, f.end] for f in facts(text)[:MAX_FACTS]],
    }


def different_subjects(a: Sequence[Sequence[str]], b: Sequence[Sequence[str]]) -> bool:
    """'412호'와 '415호'처럼 같은 이름에 다른 번호를 붙인 문서면 값이 달라도 상충이 아니다."""
    left, right = {(x[0], x[1]) for x in a}, {(x[0], x[1]) for x in b}
    words = {w for w, _ in left} & {w for w, _ in right}
    return any({n for w, n in left if w == word} != {n for w, n in right if w == word} for word in words)


def conflicts(profiles: Mapping[str, Mapping[str, Any]], limit: int = 20) -> list[dict[str, Any]]:
    """문서 쌍마다 값만 다른 같은 문장. 문서 하나 안에서 되풀이되는 문장은 무엇의 값인지 몰라 뺀다."""
    by_template: dict[str, dict[str, list[Fact]]] = defaultdict(lambda: defaultdict(list))
    for doc, p in profiles.items():
        for row in p["facts"]:
            fact = Fact(*row)
            by_template[fact.template][doc].append(fact)
    pairs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for owners in by_template.values():
        single = {doc: found[0] for doc, found in owners.items() if len(found) == 1}
        for a, b in combinations(sorted(single), 2):
            x, y = single[a], single[b]
            if _squeeze(x.value) == _squeeze(y.value) or different_subjects(profiles[a]["names"], profiles[b]["names"]):
                continue
            pairs[a, b].append(
                {
                    "a": {"quote": x.sentence, "value": x.value, "char_start": x.start, "char_end": x.end},
                    "b": {"quote": y.sentence, "value": y.value, "char_start": y.start, "char_end": y.end},
                }
            )
    ranked = sorted(pairs.items(), key=lambda x: (-len(x[1]), x[0]))
    return [{"documents": list(k), "count": len(v), "examples": v[:3]} for k, v in ranked[:limit]]
