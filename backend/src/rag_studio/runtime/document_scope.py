"""질문이 콕 집은 문서를 가려 그 문서의 근거만 쓴다. 모델을 부르지 않는다.

같은 틀로 쓴 문서가 여러 개면(현장별 보고서, 과제별 요약) 단어 검색은 다른 문서의 똑같은 문장도 함께 찾는다.
질문이 '412호'처럼 번호로, 또는 비슷한 제목들 가운데 하나에만 있는 말로 문서를 가리키면 그 문서로 좁힌다.
가리킨 문서가 자료에 없으면 비슷한 문서의 값으로 답하지 않게 알린다. 확실하지 않으면 좁히지 않는다.

제목만 비슷하고 내용이 다른 문서들(백과 항목 등)은 좁히지 않는다. 그런 자료에서는 질문에 나온 이름이 답이 있는
문서가 아니라 다른 문서로 이어지는 단서일 때가 많아, 좁히면 찾은 근거를 버리게 된다. 그래서 값만 다른 같은 문장을
함께 가진 문서가 있을 때만 같은 틀로 본다.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from . import answer_policy, engine
from . import generate as gen

LABEL_CHARS = 90
SAME_FORM = 0.2  # 값이 든 문장 가운데 이만큼이 다른 문서와 값만 다르면 같은 틀이다
MAX_SIBLINGS = 50
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_NUMBER = re.compile(r"\d[\d,.]*")
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n")
_YEAR = re.compile(r"(?:19|20)\d\d")
# 번호와 붙어 이름이 되는 말. 앞말은 띄어 써도 되고(Site 412, 제412), 뒷말은 붙여 쓴 것만 본다(412호).
_NAMED = re.compile(
    r"(?:(?P<left>[A-Za-z]{2,}|[가-힣]{2,})[ \-_]*)?(?<![\d.,])(?P<n>\d{1,6})(?![\d]|[.,]\d)(?P<right>[가-힣]{1,20})?"
)
_WORD = re.compile(r"[A-Za-z]{3,}|[가-힣]{2,}")
_ORDINAL = re.compile(r"제\s*(?=\d)")
# 번호 앞뒤에 있어도 문서 이름이 아니라 수량·때·자리인 말.
_NOT_NAMES = frozenset(
    [
        "top",
        "first",
        "last",
        "about",
        "over",
        "under",
        "than",
        "the",
        "in",
        "of",
        "at",
        "by",
        "for",
        "to",
        "from",
        "on",
        "and",
        "or",
        "only",
        "least",
        "most",
        "page",
        "table",
        "figure",
        "section",
        "chapter",
        "version",
        "q",
        "quarter",
        "step",
        "level",
        "year",
        "month",
        "day",
        "per",
        "is",
        "was",
        "are",
        "were",
        "약",
        "총",
        "상위",
        "최대",
        "최소",
        "표",
        "그림",
        "쪽",
        "년",
        "월",
        "일",
        "분기",
        "시",
        "분",
        "초",
        "명",
        "개",
        "건",
        "대",
        "원",
        "만",
        "억",
        "천",
        "백",
        "배",
        "번",
        "회",
        "차",
        "위",
        "살",
        "세",
        "권",
        "장",
        "주",
        "도",
        "층",
        "가지",
        "퍼센트",
    ]
)


@dataclass(frozen=True)
class Label:
    document: str
    text: str
    file: str
    keys: frozenset[tuple[str, str]]
    terms: frozenset[str]


@dataclass
class Labels:
    items: list[Label]
    chunks: dict[str, list[str]]
    counts: Counter[str]
    names: frozenset[str]  # 번호로 구분한 문서가 있는 이름(site, 물류센터)
    forms: dict[str, frozenset[str]] = field(default_factory=dict)  # 문서별로 수를 가린 문장. 물을 때만 만든다


@dataclass(frozen=True)
class Scope:
    """documents가 비어 있으면 좁히지 않는다. absent는 자료에 없는 문서의 이름."""

    question: str
    documents: frozenset[str] = frozenset()
    names: tuple[str, ...] = ()
    absent: str | None = None
    titles: frozenset[str] = field(default_factory=frozenset)
    series: frozenset[str] = frozenset()  # 질문이 번호와 함께 부른 이름(site). 파일의 일련번호는 넣지 않는다


def _words(text: str) -> frozenset[str]:
    """제목을 견주는 낱말. 형태소 분석 패키지가 없는 내보내기에서도 같은 결과가 나오게 글자만 본다."""
    return frozenset(w for x in _WORD.findall(text) if (w := x.casefold()) not in gen.QUESTION_FORM)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _keys(text: str) -> list[tuple[str, str, tuple[int, int]]]:
    """(이름, 번호, 글에서의 위치). 연도와 수량은 뺀다."""
    out = []
    for m in _NAMED.finditer(text):
        n = m["n"]
        if _YEAR.fullmatch(n) or len(n) < 2 and not m["left"] and not m["right"]:
            continue
        left, right = (m["left"] or "").casefold(), m["right"] or ""
        if left == "제":
            left = ""
        if left and left not in _NOT_NAMES:
            out.append((left, n, (m.start("left"), m.end("n"))))
        if right and right not in _NOT_NAMES:
            out.append((right, n, (m.start("n"), m.end("right"))))
    return out


def _title(name: str, text: str) -> tuple[str, str]:
    """파일 이름과, 제목으로 볼 수 있는 첫 줄."""
    stem = re.sub(r"[_\-]+", " ", _EXTENSION.sub("", _norm(name)))
    head = next((x.strip(" #*\t") for x in _norm(text).splitlines() if x.strip(" #*\t")), "")
    # 첫 줄이 본문 문장이나 표의 행이면 제목이 아니다.
    return stem, "" if len(head) > LABEL_CHARS or re.search(r"[.!?。,|]\s*$|[|,].*[|,]", head) else head


def title_of(name: str, text: str) -> str:
    """사람이 부를 문서 이름. 제목 줄이 있으면 그것, 없으면 확장자를 뺀 파일 이름."""
    stem, head = _title(name, text)
    return head or stem


def numbered_names(name: str, text: str) -> set[tuple[str, str]]:
    """문서를 구분하는 번호 이름: '412호' → (호, 412)."""
    return {(w, n) for w, n, _ in _keys(_ORDINAL.sub("", "\n".join(_title(name, text[:2000]))))}


def labels_of(art: engine.Artifacts) -> Labels:
    """문서마다 파일 이름과 첫 줄. 색인을 읽을 때 한 번만 만든다."""
    if art.labels is not None:
        return art.labels
    first: dict[str, tuple[int, str, str]] = {}
    chunks: dict[str, list[str]] = defaultdict(list)
    for cid, r in art.corpus.items():
        doc = str(r.meta.get("document_id") or "")
        if not doc:
            continue
        chunks[doc].append(cid)
        seq = int(r.meta.get("seq") or 0)
        if doc not in first or seq < first[doc][0]:
            first[doc] = (seq, str(r.meta.get("document") or ""), r.text)
    items = []
    for doc, (_, name, text) in first.items():
        stem, head = _title(name, text)
        body = _ORDINAL.sub("", f"{stem}\n{head}")
        items.append(Label(doc, head, stem, frozenset((w, n) for w, n, _ in _keys(body)), _words(body)))
    counts = Counter(t for x in items for t in x.terms)
    art.labels = Labels(items, dict(chunks), counts, frozenset(w for x in items for w, _ in x.keys))
    return art.labels


def _same(asked: str, label: str) -> bool:
    """질문의 말이 제목의 말과 같은 이름인지. 한국어는 조사가 붙을 수 있다(물류센터의)."""
    return asked == label or (len(label) >= 1 and not label.isascii() and asked.startswith(label))


def _form(known: Labels, document: str, art: engine.Artifacts) -> frozenset[str]:
    """값이 든 문장에서 수만 가린 꼴. 제목과 문서 이름의 말도 가려 문서마다 다른 이름이 차이로 남지 않게 한다."""
    if document not in known.forms:
        own = next(x for x in known.items if x.document == document)
        out = set()
        for cid in known.chunks[document]:
            for line in _SENTENCE.split(_norm(art.corpus[cid].text)):
                masked, n = _NUMBER.subn("#", line)
                if n and line.strip(" #*\t") not in (own.text, own.file):
                    words = (w for w in masked.casefold().split() if not any(_same(w, t) for t in own.terms))
                    out.add(" ".join(words))
        known.forms[document] = frozenset(x for x in out if _WORD.search(x))
    return known.forms[document]


def _alike(known: Labels, one: str, other: str, art: engine.Artifacts) -> bool:
    """두 문서가 값만 다른 문장을 함께 가졌는지."""
    a, b = _form(known, one, art), _form(known, other, art)
    return bool(a and b) and len(a & b) >= SAME_FORM * min(len(a), len(b))


def _pattern(label: Label) -> str | None:
    """제목에서 번호만 가린 꼴. 번호가 없으면 None. 연도처럼 보이는 번호(Site 2031)도 가린다."""
    return _NUMBER.sub("#", label.text).casefold() if _NUMBER.search(label.text) else None


def _numbered_series(known: Labels, documents: set[str]) -> bool:
    """제목이 번호만 다른 다른 문서가 있는지(Site 12 brief, Site 48 brief)."""
    mine = {_pattern(x) for x in known.items if x.document in documents} - {None}
    return any(x.document not in documents and _pattern(x) in mine for x in known.items)


def _templated(known: Labels, documents: set[str], art: engine.Artifacts) -> bool:
    """이 문서들과 값만 다른 문장을 함께 가진 다른 문서가 있는지."""
    for x in known.items:
        if x.document not in documents:
            continue
        near = [y for y in known.items if y is not x and y.terms & x.terms][:MAX_SIBLINGS]
        if any(_alike(known, x.document, y.document, art) for y in near):
            return True
    return False


def find(question: str, art: engine.Artifacts, rules: frozenset[str] | None = None) -> Scope:
    rules = answer_policy.STANDARD if rules is None else rules
    plain = Scope(question)
    if not rules & {answer_policy.NAMED_DOCUMENT, answer_policy.TITLED_DOCUMENT}:
        return plain
    known = labels_of(art)
    if len(known.items) < 2:
        return plain
    text = _ORDINAL.sub("", _norm(question))
    asked = _keys(text) if answer_policy.NAMED_DOCUMENT in rules else []
    named = [(w, n, at) for w, n, at in asked if any(_same(w, x) for x in known.names)]
    if named:
        hit: set[str] = set()
        cut: list[tuple[int, int]] = []
        missing: list[str] = []
        for w, n, at in named:
            docs = {x.document for x in known.items if any(n == m and _same(w, name) for name, m in x.keys)}
            if docs:
                hit |= docs
                cut.append(at)
            else:
                missing.append(text[at[0] : at[1]])
        if hit:
            if not _numbered_series(known, hit) and not _templated(known, hit, art):
                return plain  # 'Episode 8'처럼 번호가 든 이름일 뿐이다. 헷갈릴 비슷한 문서가 없으면 좁히지 않는다
            series = frozenset(
                name for x in known.items for name, _ in x.keys if any(_same(w, name) for w, _, _ in named)
            )
            return Scope(
                _without(text, cut),
                frozenset(hit),
                _names(known, hit),
                titles=_titles(known, hit),
                series=series,
            )
        family = {x.document for x in known.items if any(_same(w, name) for w, _, _ in named for name, _ in x.keys)}
        if not _templated(known, family, art):
            return plain
        pattern = [re.compile(rf"(?<!\d){re.escape(n)}(?!\d)") for _, n, _ in named]
        if not any(p.search(r.text) for p in pattern for r in art.corpus.values()):
            return Scope(question, absent=missing[0])
        return plain
    if answer_policy.TITLED_DOCUMENT not in rules:
        return plain
    # 번호가 없는 이름: 비슷한 제목들 가운데 한 문서에만 있는 말과, 그 제목들이 함께 쓰는 말을 모두 물었을 때만.
    words = _words(text)
    hits = set()
    for x in known.items:
        shared = {known.counts[t] > 1 for t in x.terms if any(_same(w, t) for w in words)}
        if len(shared) == 2:
            hits.add(x.document)
    if len(hits) != 1 or not _templated(known, hits, art):
        return plain
    return Scope(question, frozenset(hits), _names(known, hits), titles=_titles(known, hits))


def _names(known: Labels, documents: set[str]) -> tuple[str, ...]:
    return tuple(x.text or x.file for x in known.items if x.document in documents)[:5]


def _titles(known: Labels, documents: set[str]) -> frozenset[str]:
    return frozenset(t for x in known.items if x.document in documents for t in (x.text, x.file) if t)


def _without(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """문서 이름을 뺀 질문. 이름은 어느 문서인지를 말할 뿐 무엇을 물었는지는 말하지 않는다."""
    for start, end in sorted(set(spans), reverse=True):
        text = text[:start] + " " + text[end:]
    return " ".join(text.split())


def narrow(
    scope: Scope, evidence: Sequence[gen.EvidenceItem], art: engine.Artifacts, k: int, *, pull: bool
) -> list[gen.EvidenceItem]:
    """가리킨 문서와 헷갈릴 비슷한 문서의 근거를 빼고, 모자라면 같은 단어 색인으로 가리킨 문서의 청크를 더 찾는다.

    내용이 다른 문서의 근거는 남긴다. 두 문서를 이어야 답이 나오는 질문에서 이름은 답이 있는 문서로 가는 단서다."""
    from . import answer_evidence

    known = labels_of(art)
    keys = {x.document: x.keys for x in known.items}
    terms = {x.document: x.terms for x in known.items}
    form = {x.document: _pattern(x) for x in known.items}
    mine = {form.get(d) for d in scope.documents} - {None}

    def confusing(document: str) -> bool:
        if document in scope.documents or document not in keys:
            return False
        return (
            form[document] in mine
            or bool(scope.series & {w for w, _ in keys[document]})
            or any(terms[d] & terms[document] and _alike(known, d, document, art) for d in scope.documents)
        )

    owners = {str(art.corpus[m].meta.get("document_id")) for e in evidence for m in e.member_ids() if m in art.corpus}
    out = {d for d in owners if confusing(d)}
    kept = [
        e
        for e in evidence
        if not any(str(art.corpus[m].meta.get("document_id")) in out for m in e.member_ids() if m in art.corpus)
    ]
    index = next(iter(art.bm25.values()), None)
    if not pull or index is None or len(kept) >= k:
        return kept
    have = {m for e in kept for m in e.member_ids()}
    mine = {c for d in scope.documents for c in known.chunks.get(d, ())} - have
    more = [cid for cid, _ in index.search(scope.question, k - len(kept), allowed=mine)]
    return [*kept, *(gen.EvidenceItem(c, answer_evidence.evidence_text(art.corpus[c])) for c in more)]
