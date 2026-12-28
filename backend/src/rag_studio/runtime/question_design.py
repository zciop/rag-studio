"""자료에 맞는 평가 문항 초안을 규칙으로 만든다. 모델을 부르지 않고, 만든 정답은 사람이 검수하기 전까지 초안이다.

만들 수 있는 유형은 자료가 정한다. 표가 없으면 표 문항을, 문서가 하나면 여러 문서 문항을 만들지 않고 이유를 남긴다.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import combinations
from typing import Any

from . import answer_match, material_profile, question_quality, table_answer
from .question_profiles import allocate

METHOD = "auto_design_v1"
KINDS = ("fact", "cloze", "table", "numerical", "cross_document", "cross_language", "unanswerable")
DIFFICULTY = {
    "fact": "easy",
    "cloze": "easy",
    "table": "medium",
    "cross_language": "medium",
    "unanswerable": "medium",
    "numerical": "hard",
    "cross_document": "hard",
}
WEIGHTS = {
    "fact": 25,
    "cloze": 10,
    "table": 15,
    "numerical": 15,
    "cross_document": 10,
    "cross_language": 10,
    "unanswerable": 15,
}
MAX_TABLE_DOCUMENTS = 40
#: 다른 유형을 못 만들어도 이 비율을 넘기지 않는다. 답 없는 질문만 많으면 보류만 해도 점수가 높아진다.
SHARE = {"unanswerable": 0.25, "cross_language": 0.2, "cross_document": 0.25}
MAX_SAME_SHAPE = 3  # 문서 이름만 바꾼 같은 문장

_KO = re.compile(r"[가-힣]")
_KO_IS = re.compile(r"^(?P<subject>[^,;:()\"'“”‘’]{2,50}?)(?P<josa>은|는)\s+(?:약\s*|총\s*|최대\s*|최소\s*)?$")
_KO_END = re.compile(r"^\s*(?:(?:입니다|이다|이에요|예요|임)[.。]?$|(?:이며|이고)[ ,])")
_KO_VERB = (
    ("있습니다", "있나요"),
    ("있다", "있나요"),
    ("합니다", "하나요"),
    ("한다", "하나요"),
    ("됩니다", "되나요"),
    ("된다", "되나요"),
)
_COUNTED = re.compile(r"^[\d,.]+\s*(?P<unit>명|대|개월|개|건|회|일|주|시간|분|년|톤|%|km|kg)$")
_EN_IS = re.compile(
    r"^(?P<subject>(?:the\s+)?[A-Za-z][^,;:()\"“”]{2,60}?)\s+(?P<be>is|was|are|were)\s+(?:about\s+)?$", re.I
)
_EN_END = re.compile(r"^\s*[.]?$")
#: 자료에 없을 법한 물음. 핵심 낱말이 자료 어디에도 없을 때만 쓴다.
_ABSENT_KO = (
    ("주차 요금", ("주차",)),
    ("통역 서비스 비용", ("통역",)),
    ("반려동물 동반 인원", ("반려동물",)),
    ("헬리콥터 착륙 횟수", ("헬리콥터",)),
    ("수영장 수심", ("수영장",)),
    ("기념품 판매 수량", ("기념품",)),
    ("태양광 패널 개수", ("태양광",)),
    ("합창단 단원 수", ("합창",)),
)
_ABSENT_EN = (
    ("parking fee", ("parking",)),
    ("cost of the interpreter service", ("interpreter",)),
    ("number of pets allowed", ("pets",)),
    ("number of helicopter landings", ("helicopter",)),
    ("depth of the swimming pool", ("swimming",)),
    ("number of souvenirs sold", ("souvenir",)),
    ("number of solar panels", ("solar",)),
    ("number of choir members", ("choir",)),
)


@dataclass(frozen=True)
class Source:
    """원문 한 조각. start는 문서 정규화 원문에서의 위치."""

    chunk_id: str
    document_id: str
    revision_id: str
    title: str
    page: int | None
    start: int
    text: str
    group: str  # 유사 문서 묶음


@dataclass(frozen=True)
class Gold:
    document_id: str
    revision_id: str
    page: int | None
    start: int
    end: int


@dataclass(frozen=True)
class Draft:
    question: str
    answer: str | None
    kind: str
    golds: tuple[Gold, ...]
    group: str
    quotes: tuple[str, ...] = ()

    @property
    def answerable(self) -> bool:
        return self.kind != "unanswerable"

    @property
    def difficulty(self) -> str:
        return DIFFICULTY[self.kind]


@dataclass
class Design:
    drafts: list[Draft] = field(default_factory=list)
    plan: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _Fact:
    source: Source
    fact: material_profile.Fact

    @property
    def gold(self) -> Gold:
        s = self.source
        return Gold(s.document_id, s.revision_id, s.page, self.fact.start, self.fact.end)


def _blank(f: material_profile.Fact) -> str:
    at = f.sentence.find(f.value)
    return f"{f.sentence[:at]}___{f.sentence[at + len(f.value) :]}"


def _has_final(text: str) -> bool:
    code = ord(text[-1]) - 0xAC00
    return 0 <= code < 11172 and code % 28 != 0


def _topic(text: str) -> str:
    return text + ("은" if _has_final(text) else "는") if _KO.search(text[-1]) else text + "은(는)"


def natural(title: str, f: material_profile.Fact) -> str | None:
    """'X는 V입니다', 'X is V.' 꼴이면 자연스러운 질문. 문장이 다른 꼴이면 None."""
    at = f.sentence.find(f.value)
    before, after = f.sentence[:at], f.sentence[at + len(f.value) :]
    if (m := _KO_IS.match(before)) and _KO_END.match(after):
        return f"'{title}'에서 {m['subject']}{m['josa']} 얼마인가요?"
    body = after.rstrip(" .。")
    if (unit := _COUNTED.match(f.value)) and " " in body and "," not in body:
        for end, ask in _KO_VERB:
            if body.endswith(end):
                return f"'{title}'에서 {before}몇 {unit['unit']}{body.removesuffix(end)}{ask}?"
    if (m := _EN_IS.match(before)) and _EN_END.match(after):
        subject = re.sub(r"^The ", "the ", m["subject"])
        return f"According to '{title}', what {m['be'].lower()} {subject}?"
    return None


def _cloze(title: str, f: material_profile.Fact) -> str:
    if _KO.search(f.sentence):
        return f"'{title}' 기준, 빈칸에 들어갈 값은? — {_blank(f)}"
    return f"According to '{title}', what value fills the blank? — {_blank(f)}"


def _facts(sources: Sequence[Source]) -> list[_Fact]:
    seen: set[tuple[str, int, int]] = set()
    out = []
    for s in sources:
        for f in material_profile.facts(s.text, s.start):
            key = (s.revision_id, f.start, f.end)
            if key not in seen:
                seen.add(key)
                out.append(_Fact(s, f))
    return out


def _single(facts: Sequence[_Fact]) -> tuple[list[Draft], list[Draft], list[Draft]]:
    """사실·빈칸·다른 언어 질문. 한 문서 안에서 값만 다르게 되풀이되는 문장은 답이 하나로 정해지지 않아 뺀다."""
    repeated = Counter((f.source.document_id, f.fact.template) for f in facts)
    plain, cloze, crossed = [], [], []
    for f in facts:
        if repeated[f.source.document_id, f.fact.template] > 1:
            continue
        s = f.source

        def make(question: str, kind: str, f: _Fact = f, s: Source = s) -> Draft:
            return Draft(question, f.fact.value, kind, (f.gold,), s.group, (f.fact.sentence,))

        if (q := natural(s.title, f.fact)) is not None:
            plain.append(make(q, "fact"))
        else:
            cloze.append(make(_cloze(s.title, f.fact), "cloze"))
        body = _blank(f.fact)
        if _KO.search(f.fact.sentence):
            crossed.append(
                make(f"In '{s.title}', which value goes in the blank of this sentence? — {body}", "cross_language")
            )
        else:
            crossed.append(
                make(f"'{s.title}'에서 다음 문장의 빈칸에 들어갈 값은 무엇인가요? — {body}", "cross_language")
            )
    return plain, cloze, crossed


def _together(facts: Sequence[_Fact], groups: int) -> list[Draft]:
    """같은 문장에 값만 다른 두 문서를 함께 묻는다. 한 문서만 찾으면 답할 수 없다.

    두 묶음을 함께 묻는 문항은 그 둘을 같은 split에 묶는다. 그래서 묶음마다 짝을 하나만 두고,
    독립 묶음이 셋보다 적어지지 않을 만큼만 짝짓는다."""
    owners: dict[str, dict[str, list[_Fact]]] = defaultdict(lambda: defaultdict(list))
    for f in facts:
        owners[f.fact.template][f.source.document_id].append(f)
    pairs: dict[tuple[str, str], list[tuple[_Fact, _Fact]]] = defaultdict(list)
    for by_doc in owners.values():
        single = [v[0] for _, v in sorted(by_doc.items()) if len(v) == 1][:30]
        for a, b in combinations(sorted(single, key=lambda f: (f.source.group, f.source.document_id)), 2):
            if a.source.group != b.source.group and a.source.title != b.source.title and a.fact.value != b.fact.value:
                pairs[a.source.group, b.source.group].append((a, b))
    room = 1 if groups == 2 else max(0, groups - 3)
    taken: set[str] = set()
    out = []
    for (left, right), found in sorted(pairs.items(), key=lambda x: (-len(x[1]), x[0])):
        if room == 0 or taken & {left, right}:
            continue
        taken |= {left, right}
        room -= 1
        for a, b in found:
            if _KO.search(a.fact.sentence):
                both = f"'{a.source.title}' 및 '{b.source.title}'"
                q = f"{both}에서 빈칸에 들어갈 값은 각각 얼마인가요? — {_blank(a.fact)}"
            else:
                q = (
                    f"What value fills the blank in '{a.source.title}' and in '{b.source.title}', respectively?"
                    f" — {_blank(a.fact)}"
                )
            answer = f"{a.source.title}: {a.fact.value}, {b.source.title}: {b.fact.value}"
            group = min(a.source.group, b.source.group)
            quotes = (a.fact.sentence, b.fact.sentence)
            out.append(Draft(q, answer, "cross_document", (a.gold, b.gold), group, quotes))
    return out


def _cell_gold(cell: table_answer.Cell, by_chunk: Mapping[str, Source]) -> tuple[Gold, str] | None:
    s = by_chunk.get(cell.chunk_id)
    if s is None:
        return None
    m = re.search(rf"^[^\n]*(?<![A-Z\d]){re.escape(cell.address)} \([^\n]*", s.text, re.M)
    if m is None:
        return None
    return Gold(s.document_id, s.revision_id, s.page, s.start + m.start(), s.start + m.end()), m.group(0)


def _tables(sources: Sequence[Source], corpus: Mapping[str, Any]) -> tuple[list[Draft], list[Draft], int]:
    """표의 칸 하나와, 같은 행 두 칸의 차이."""
    by_chunk = {s.chunk_id: s for s in sources}
    first: dict[str, str] = {}
    for s in sources:
        first.setdefault(s.document_id, s.chunk_id)
    cells_seen = 0
    lookups, sums = [], []
    for chunk_id in list(first.values())[:MAX_TABLE_DOCUMENTS]:
        title, group = by_chunk[chunk_id].title, by_chunk[chunk_id].group
        for table in table_answer.read_tables([chunk_id], corpus):
            names = Counter((c.section, c.label, c.head) for c in table.cells)
            rows: dict[int, list[table_answer.Cell]] = defaultdict(list)
            for c in table.cells:
                if c.label and c.head and names[c.section, c.label, c.head] == 1 and (c.row, c.col) not in table.held:
                    rows[c.row].append(c)
            for cells in rows.values():
                cells_seen += len(cells)
                korean = bool(_KO.search(cells[0].label + cells[0].head + title))
                place = [(c, g) for c in cells if (g := _cell_gold(c, by_chunk)) is not None]
                if not place:
                    continue
                pick = place[int(hashlib.sha256(cells[0].label.encode()).hexdigest(), 16) % len(place)]
                c, (gold, quote) = pick
                q = (
                    f"'{title}' 표에서 {c.label}의 {c.head} 값은 얼마인가요?"
                    if korean
                    else f"In the table of '{title}', what is the {c.head} for {c.label}?"
                )
                lookups.append(Draft(q, c.text, "table", (gold,), group, (quote,)))
                if len(place) < 2 or place[0][0].text.strip().endswith("%"):
                    continue
                (a, (ga, qa)), (b, (gb, qb)) = place[0], place[1]
                if a.value == b.value:
                    continue
                both = a.head + ("과" if _has_final(a.head) else "와") + f" {b.head}"
                q = (
                    f"'{title}' 표에서 {a.label}의 {both}의 차이는 얼마인가요?"
                    if korean
                    else f"In the table of '{title}', what is the difference between {a.head} and {b.head}"
                    f" for {a.label}?"
                )
                diff: Decimal = abs(a.value - b.value)
                golds = (ga,) if ga == gb else (ga, gb)
                sums.append(Draft(q, f"{diff:,f}", "numerical", golds, group, (qa,) if qa == qb else (qa, qb)))
    return lookups, sums, cells_seen


def _absent(sources: Sequence[Source], facts: Sequence[_Fact]) -> list[Draft]:
    """자료에 없는 것을 묻는다. 쓰는 낱말이 모든 자료의 어디에도 없는지 글자로 확인한다."""
    everything = "\n".join(s.text for s in sources).casefold()
    titles: dict[str, tuple[str, str]] = {}
    for s in sources:
        titles.setdefault(s.document_id, (s.title, s.group))
    korean = len(_KO.findall(everything)) * 2 >= len(re.findall(r"[a-z]", everything))
    out = []
    pool = [
        (x, words) for x, words in (_ABSENT_KO if korean else _ABSENT_EN) if not any(w in everything for w in words)
    ]
    listed = sorted(titles.values())
    for i, (topic, _) in enumerate(pool):
        title, group = listed[i % len(listed)]
        q = f"'{title}'에서 {_topic(topic)} 얼마인가요?" if korean else f"According to '{title}', what is the {topic}?"
        out.append(Draft(q, None, "unanswerable", (), group))
    # 다른 문서에는 있지만 이름을 부른 문서에는 없는 문장. 비슷한 문서로 답하면 틀린다.
    text_of: dict[str, str] = defaultdict(str)
    for s in sources:
        text_of[s.document_id] += "\n" + s.text.casefold()
    documents = sorted(titles)
    for n, f in enumerate(facts):
        words = {w for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{4,}", f.fact.template)}
        for step in range(1, min(len(documents), 6)):
            other = documents[(n + step) % len(documents)]
            title, group = titles[other]
            if group == f.source.group or not words:
                continue
            if sum(w in text_of[other] for w in words) * 2 <= len(words):
                q = _cloze(title, f.fact)
                out.append(Draft(q, None, "unanswerable", (), group))
                break
    return out


def _spread(drafts: Sequence[Draft], seed: int) -> list[Draft]:
    """유사 문서 묶음마다 돌아가며 늘어놓는다. 같은 seed면 같은 순서다."""
    queues: dict[str, list[Draft]] = defaultdict(list)
    for d in sorted(drafts, key=lambda x: hashlib.sha256(f"{seed}:{x.question}".encode()).hexdigest()):
        queues[d.group].append(d)
    order = sorted(queues, key=lambda g: hashlib.sha256(f"{seed}:{g}".encode()).hexdigest())
    out: list[Draft] = []
    for turn in range(max(map(len, queues.values()), default=0)):
        out += [queues[g][turn] for g in order if turn < len(queues[g])]
    return out


def _distinct(drafts: Sequence[Draft], existing: Sequence[str]) -> list[Draft]:
    """거의 같은 질문을 뺀다. 문서 이름만 다른 같은 문장은 몇 개만 남긴다."""
    said: dict[str, list[str]] = defaultdict(list)
    shapes: Counter[str] = Counter()
    out = []
    for d in drafts:
        shape = re.sub(r"'[^']*'", "''", d.question)
        if shapes[shape] >= MAX_SAME_SHAPE or question_quality.near_duplicate(d.question, [*existing, *said[d.group]]):
            continue
        shapes[shape] += 1
        said[d.group].append(d.question)
        out.append(d)
    return out


def design(
    sources: Sequence[Source],
    corpus: Mapping[str, Any],
    count: int,
    seed: int = 42,
    existing: Sequence[str] = (),
    other_tables: bool = False,
) -> Design:
    """자료에서 만들 수 있는 유형만 골라 count개까지. 모자란 몫은 만들 수 있는 유형에 나눈다."""
    facts = _facts(sources)
    documents = {s.document_id for s in sources}
    groups = len({s.group for s in sources})
    korean = {s.document_id for s in sources if _KO.search(s.text)}
    plain, cloze, crossed = _single(facts)
    lookups, sums, cells = _tables(sources, corpus)
    pools: dict[str, list[Draft]] = {
        "fact": plain,
        "cloze": cloze,
        "table": lookups,
        "numerical": sums,
        "cross_document": _together(facts, groups),
        "cross_language": crossed if korean and korean != documents else [],
        "unanswerable": _absent(sources, facts),
    }
    used = set(existing)
    pools = {k: _distinct(_spread([d for d in v if d.question not in used], seed), existing) for k, v in pools.items()}
    most = {k: min(len(v), round(count * SHARE.get(k, 1))) for k, v in pools.items()}
    # 요청한 수가 아니라 실제로 만들 수 있는 수를 기준으로 답 없는 문항의 몫을 정한다.
    share = SHARE["unanswerable"]
    answerable = sum(n for k, n in most.items() if k != "unanswerable")
    most["unanswerable"] = min(most["unanswerable"], max(1, round(answerable * share / (1 - share))))
    missing = "TABLE_FORMAT" if other_tables else "NO_TABLE"
    reasons = {
        "fact": "NO_VALUE_SENTENCE",
        "cloze": "NO_VALUE_SENTENCE",
        "table": missing,
        "numerical": "NO_PAIR" if cells else missing,
        "cross_document": "ONE_DOCUMENT"
        if groups < 2
        else "KEEPS_SPLITS_APART"
        if groups == 3
        else "NO_SHARED_SENTENCE",
        "cross_language": "ONE_LANGUAGE",
        "unanswerable": "NO_ABSENT_TOPIC",
    }
    wanted: dict[str, int] = dict.fromkeys(KINDS, 0)
    left = count
    while left > 0 and (open_ := {k: WEIGHTS[k] for k in KINDS if most[k] > wanted[k]}):
        before = left
        for k, n in allocate(left, open_).items():
            add = min(n, most[k] - wanted[k])
            wanted[k] += add
            left -= add
        if left == before:
            break
    result = Design()
    for k in KINDS:
        result.drafts += pools[k][: wanted[k]]
        row: dict[str, Any] = {"type": k, "difficulty": DIFFICULTY[k], "available": len(pools[k]), "made": wanted[k]}
        result.plan.append(row | ({"reason": reasons[k]} if not pools[k] else {}))
    return result


def _filled(question: str, text: str) -> set[str]:
    """빈칸 문장과 같은 문장을 글에서 다시 찾아 빈칸 자리에 있는 말."""
    before, _, after = question.split(" — ", 1)[1].partition("___")
    pattern = re.escape(" ".join(before.split())) + r"\s*(.{1,60}?)" + re.escape(" ".join(after.split()))
    end = "" if after.strip() else r"(?=[.\s]|$)"
    return {m.group(1).strip() for m in re.finditer(pattern + end, " ".join(text.split()))}


def check(
    draft: Draft,
    texts: Mapping[str, str],
    about: str,
    conflicted: set[str],
    answer: Callable[[str], str | None] | None,
) -> list[str]:
    """만든 방법과 다른 길로 정답을 확인한다. 하나라도 어긋나면 사람이 먼저 볼 문항이다.

    빈칸 문항은 문서 전체에서 같은 문장을 다시 찾아 빈칸의 값이 하나뿐인지 본다. 나머지는 검색부터 다시 하는
    기준 답변기에게 묻는다. 답변기를 주지 않으면 원문으로 확인할 수 있는 것만 본다.
    texts는 리비전별 원문, about은 답 없는 문항이 물은 문서의 리비전이다."""
    blank = "___" in draft.question
    if not draft.answerable:
        if blank:
            return ["answer_found"] if _filled(draft.question, texts.get(about, "")) else []
        return ["answer_found"] if answer is not None and answer(draft.question) is not None else []
    flags: list[str] = []
    if [texts.get(g.revision_id, "")[g.start : g.end] for g in draft.golds] != list(draft.quotes):
        flags.append("source_mismatch")
    if draft.kind != "cross_document" and any(q in conflicted for q in draft.quotes):
        flags.append("conflicting_sources")
    if blank:
        found_values = [_filled(draft.question, texts.get(g.revision_id, "")) for g in draft.golds]
        if any(len(v) != 1 or not answer_match.contains(draft.answer or "", next(iter(v))) for v in found_values):
            flags.append("evaluator_disagrees")
        return flags
    if answer is None:
        return flags
    got = answer(draft.question)
    if got is None:
        flags.append("evaluator_held")
    elif answer_match.grade(got, draft.answer, draft.question) == "wrong":
        flags.append("evaluator_disagrees")
    return flags
