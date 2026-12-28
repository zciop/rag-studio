"""답변 노드의 추출형 답과 Reader Gate를 한 곳에서 실행한다. Studio·내보내기·MCP가 같은 코드를 쓴다."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import answer_evidence, answer_policy, document_scope, engine
from . import generate as gen
from .cross_encoder import installed_files
from .reader_gate import GateDecision
from .reader_onnx import PolicyReader, load_policy_reader, reader_files
from .tokenize import get_tokenizer

ReaderFactory = Callable[[str], PolicyReader]
Checkpoint = Callable[[], None]


TABLE_OPS = {
    "lookup": "값 찾기",
    "difference": "차이",
    "percent_change": "증감률",
    "average": "평균",
    "sum": "합계",
    "ratio": "비율",
    "percent_of": "비중",
    "count": "개수",
    "which": "기간 찾기",
    "extreme": "최댓값·최솟값",
    "range": "범위",
    "top": "항목 찾기",
    "years": "기간 목록",
    "share": "비중",
}


def scoped(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    art: engine.Artifacts,
    k: int,
    *,
    pull: bool,
    rules: frozenset[str] | None = None,
) -> tuple[document_scope.Scope, list[gen.EvidenceItem], gen.GenResult | None]:
    """질문이 가리킨 문서로 근거를 좁힌다. 그 문서가 자료에 없거나 근거가 없으면 보류를 함께 돌려준다."""
    scope = document_scope.find(question, art, rules)
    if scope.absent:
        reason = f"질문이 가리킨 문서가 자료에 없어요: {scope.absent}"
        notes = {"reason": reason, "absent_document": scope.absent}
        return scope, list(evidence), gen.GenResult(None, [], "abstained", notes=notes)
    if not scope.documents:
        return scope, list(evidence), None
    kept = document_scope.narrow(scope, evidence, art, k, pull=pull)
    if kept:
        return scope, kept, None
    names = ", ".join(scope.names[:3])
    notes = {"reason": f"질문이 가리킨 문서에서 근거를 찾지 못했어요: {names}", "document_scope": list(scope.names)}
    return scope, kept, gen.GenResult(None, [], "abstained", notes=notes)


def _within(chunks: Sequence[str], art: engine.Artifacts, documents: frozenset[str]) -> list[str]:
    return [c for c in chunks if not documents or str(art.corpus[c].meta.get("document_id")) in documents]


def table(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    art: engine.Artifacts,
    documents: frozenset[str] = frozenset(),
) -> tuple[gen.GenResult, list[gen.EvidenceItem]] | None:
    """표 질문이면 칸을 찾아 계산한 답과, 쓴 칸의 청크를 더한 근거. 맞는 칸을 확신하지 못하면 None.

    맞는 칸을 찾았는데 확인되지 않은 칸이면 보류를 돌려준다. 문장 고르기로 넘기면 다른 숫자를 답할 수 있다."""
    from . import table_answer  # 표 계산을 켠 구성만 형태소 분석 패키지가 필요하다

    index = next(iter(art.bm25.values()), None)
    chunks = table_answer.table_chunks(question, [m for e in evidence for m in e.member_ids()], index, art.corpus)
    if documents:
        own = document_scope.labels_of(art).chunks
        allowed = {c for d in documents for c in own.get(d, ())}
        more = index.search(question, table_answer.SEARCH_K, allowed=allowed) if index is not None else []
        chunks = list(dict.fromkeys([*_within(chunks, art, documents), *(c for c, _ in more)]))
    got, withheld = table_answer.resolve(question, chunks, art.corpus)
    if withheld is not None:
        return _withhold(withheld.cells, art), list(evidence)
    if got is None:
        return None
    items = list(evidence)
    support: dict[str, list[str]] = {}
    for cid in dict.fromkeys(c.chunk_id for c in got.cells):
        owner = next((e.chunk_id for e in items if cid in e.member_ids()), None)
        if owner is None:
            items.append(gen.EvidenceItem(cid, answer_evidence.evidence_text(art.corpus[cid])))
            owner = cid
        support.setdefault(owner, []).append(cid)
    detail = {
        "operation": got.op,
        "label": TABLE_OPS[got.op],
        "result": got.text,
        "formula": got.formula,
        "unit": got.unit,
        "document": art.corpus[got.cells[0].chunk_id].meta.get("document"),
        "cells": [
            {"address": c.address, "row": c.label, "column": c.head, "value": c.text, "chunk_id": c.chunk_id}
            for c in got.cells[:40]
        ],
        "match": round(got.score, 3),
        "other_documents": got.others,
    }
    text = got.text + (f" (단위: {got.unit})" if got.unit else "")
    lines = [text, f"계산: {got.formula}" if got.op != "lookup" else f"표의 칸: {got.formula}"]
    return gen.GenResult("\n".join(lines), list(support), "answered", notes={"table": detail}, support=support), items


def _withhold(cells: Sequence[tuple[str, str]], art: engine.Artifacts) -> gen.GenResult:
    """확인되지 않은 칸 때문에 보류한 결과. 읽은 값과 원문 값을 함께 남긴다."""
    views = []
    for cid, address in cells[:5]:
        for c in art.corpus[cid].meta.get("cells") or []:
            if isinstance(c, dict) and (c.get("address") or (c.get("cell_ref") or {}).get("address")) == address:
                picked = {k: c.get(k) for k in ("value", "field", "evidence_state", "conflict")}
                views.append({"address": address, "chunk_id": cid, **picked})
                break
    first = views[0] if views else {"address": cells[0][1], "value": None}
    both = first.get("conflict") or {}
    if both.get("source"):
        reason = (
            f"읽은 값과 원문이 달라 보류했어요 — {first['address']} 칸: 읽은 값 {both['read']}, 원문 {both['source']}"
        )
    else:
        reason = f"표에서 찾은 칸을 아직 확인하지 못해 보류했어요 — {first['address']} 칸을 원본에서 확인하세요"
    guard = {"state": first.get("evidence_state") or "REVIEW", "kind": "unverified", "cells": views, "expected": []}
    held = [{"chunk_id": cid, "address": address} for cid, address in cells]
    return gen.GenResult(None, [], "abstained", notes={"reason": reason, "number_guard": guard, "withheld_cells": held})


def _guard_reason(found: dict[str, Any]) -> str:
    token, cell = found["token"], found["cells"][0]
    if "asked_years" in found:
        asked = ", ".join(map(str, found["asked_years"]))
        where = cell["column"] or cell["row"]
        return f"물은 연도({asked})의 값이 아니라 보류했어요 — {token}은 표에서 '{where}' 칸의 값이에요"
    if found["kind"] == "unverified":
        return f"확인하지 못한 칸의 값이라 보류했어요 — {token}({cell['address']})을 원본에서 확인하세요"
    right = found["expected"][0]
    value = right["value"] + (f" {right['unit']}" if right.get("unit") else "")
    return f"표의 값과 달라 보류했어요 — 답은 {token}, 표의 {right['address']} 칸은 {value}이에요"


def _without_wrong_period(
    question: str, res: gen.GenResult, chunks: Sequence[str], art: engine.Artifacts
) -> gen.GenResult | None:
    """고른 문장 가운데 다른 해의 값을 말한 문장만 뺀 답. 물은 해의 값이 남지 않으면 None.

    남긴 문장이 뺀 문장만큼 질문과 맞아야 한다. 덜 맞는 줄의 값으로 바꿔 답하지 않는다."""
    from . import period_guard

    kept, dropped = [], []
    for s in res.sentences:
        found = period_guard.wrong_period(question, s[1], chunks, art.corpus)
        if found is None:
            kept.append(s)
        else:
            dropped.append((s[0], found))
    if not kept or not dropped:
        return None
    least = max(share for share, _ in dropped)
    if not any(s[0] >= least and period_guard.says_asked_period(question, s[1], chunks, art.corpus) for s in kept):
        return None
    out = gen.from_sentences(kept, {**res.notes, "excluded_numbers": [f for _, f in dropped]})
    return out if period_guard.wrong_period(question, out.answer or "", chunks, art.corpus) is None else None


#: 고른 문장이 물은 계산을 스스로 말하는지. 여기 없는 연산(개수·기간 찾기 등)은 문장으로도 답할 수 있어 보지 않는다.
_CHANGED = r"increas|decreas|chang|grew|grow|declin|reduc|drop|fell|rose|higher|lower|differ|증가|감소|늘|줄|차이|변동"
_STATES = {
    "percent_change": r"%|percent|퍼센트",
    "percent_of": r"%|percent|퍼센트|비중|비율",
    "share": r"%|percent|퍼센트|비중|비율",
    "average": r"averag|\bmean\b|평균",
    "ratio": r"\bratio\b|\btimes\b|%|비율|배",
    "sum": r"\btotal|\bsum\b|aggregat|combined|합계|합산|총",
    "difference": _CHANGED,
}


def _uncomputed(question: str, res: gen.GenResult, chunks: Sequence[str], art: engine.Artifacts) -> str | None:
    """계산을 물었는데 표에서 계산하지 못했고, 고른 문장도 그 계산을 말하지 않으면 그 연산. 아니면 None.

    이런 문장의 숫자는 계산의 재료일 뿐 물은 값이 아니다. 표가 없는 문서에는 적용하지 않는다."""
    from . import table_answer

    plans = table_answer.understand(question)
    op = plans[0].op if plans else ""
    if op not in _STATES or re.search(_STATES[op], res.answer or "", re.I):
        return None
    return op if any(t.cells for t in table_answer.read_tables(chunks, art.corpus)) else None


def stop_unverified_number(
    question: str,
    res: gen.GenResult,
    evidence: Sequence[gen.EvidenceItem],
    art: engine.Artifacts,
    *,
    generated: bool,
    tables: bool = False,
    documents: frozenset[str] = frozenset(),
) -> gen.GenResult:
    """추출형·생성형 답이 함께 거치는 숫자 확인. 어긋나면 답 대신 양쪽 값을 남기고 보류한다.

    표에서 계산한 답은 이미 확인한 칸만 썼으므로 다시 보지 않는다. 표가 없는 문서면 아무것도 하지 않는다."""
    if res.status != "answered" or not res.answer or "table" in res.notes:
        return res
    from . import period_guard, table_answer

    members = [m for e in evidence for m in e.member_ids() if m in art.corpus]
    index = next(iter(art.bm25.values()), None)
    chunks = _within(table_answer.table_chunks(question, members, index, art.corpus), art, documents)
    found = None
    if generated:  # 생성한 답은 근거로 준 문서의 표하고만 견준다
        docs = {art.corpus[m].meta.get("document_id") for m in members}
        near = [c for c in chunks if art.corpus[c].meta.get("document_id") in docs]
        texts = [t for e in evidence for t in (e.text, *(text for _, text in e.members))]
        found = period_guard.wrong_number(question, res.answer, near, art.corpus, texts)
    found = found or period_guard.wrong_period(question, res.answer, chunks, art.corpus)
    if found is None and not generated and tables and (op := _uncomputed(question, res, chunks, art)):
        reason = f"'{TABLE_OPS[op]}' 계산에 필요한 값을 표에서 찾지 못해 보류했어요 — 찾은 근거를 확인하세요"
        return gen.GenResult(None, [], "abstained", notes={**res.notes, "reason": reason, "uncomputed": op})
    if found is None:
        return res
    if not generated and (rest := _without_wrong_period(question, res, chunks, art)) is not None:
        return rest
    if found["kind"] == "period" and period_guard.names_asked_item(question, res.answer, chunks, art.corpus):
        # 숫자가 아니라 이름을 물었고, 물은 해의 칸으로 확인한 이름을 답이 말했다. 다른 해의 숫자는 알리기만 한다.
        return replace(res, notes={**res.notes, "excluded_numbers": [found]})
    kept = {k: v for k, v in res.notes.items() if k != "reason"}
    return gen.GenResult(None, [], "abstained", notes={**kept, "reason": _guard_reason(found), "number_guard": found})


def reader_of(p: Any, factory: ReaderFactory) -> PolicyReader | None:
    """노드 설정의 판독기. 꺼져 있으면 None. 문턱을 직접 정했으면 그 값을 쓴다."""
    if p.reader_gate == "off":
        return None
    reader = factory(p.reader_gate)
    if p.reader_threshold > 0:
        return replace(reader, policy=replace(reader.policy, threshold=p.reader_threshold))
    return reader


def extractive(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    p: Any,
    reader: PolicyReader | None = None,
    checkpoint: Checkpoint | None = None,
    titles: frozenset[str] = frozenset(),
) -> tuple[gen.GenResult, GateDecision | None]:
    """추출형 답. 판독기가 있으면 판정을 함께 돌려준다."""
    if reader is None:
        res = gen.extractive(
            question,
            evidence,
            p.max_sentences,
            p.min_overlap,
            deduplicate=p.deduplicate,
            rare_terms=p.rare_terms,
            titles=titles,
            rules=answer_policy.active(p),
        )
        return res, None
    return reader.answer(
        question,
        evidence,
        max_sentences=p.max_sentences,
        min_overlap=p.min_overlap,
        deduplicate=p.deduplicate,
        rare_terms=p.rare_terms,
        rules=answer_policy.active(p),
        checkpoint=checkpoint,
    )


CLEARLY_WEAKER = 0.5  # 개발 자료에서는 0.6까지 정답을 잃지 않았다. 새 자료를 위해 한 단계 여유를 둔다
SAME_STATEMENT = 0.7  # 숫자를 뺀 낱말이 이만큼 겹치면 대상만 다른 같은 문장이다. 개발 자료에서 정답을 버리지 않는다


def drop_unrelated(question: str, res: gen.GenResult, art: engine.Artifacts) -> gen.GenResult:
    """가장 잘 맞은 문서의 답에, 훨씬 약하게 맞고 새로 보태는 질문 낱말도 없는 다른 문서의 문장은 덧붙이지 않는다.

    여러 문서를 이어야 답이 나오는 질문은 답이 든 문장이 조금 약하게 맞는 일이 잦아, 조금 약한 문장은 남긴다.
    다만 대상만 다른 같은 문장(다른 지점의 판매량)은 조금만 약해도 뺀다. 남기면 다른 대상의 값이 섞인다."""
    if res.status != "answered" or len(res.citations) < 2 or not res.sentences:
        return res

    def document(cid: str) -> str:
        return str(art.corpus[cid].meta.get("document_id") or cid) if cid in art.corpus else cid

    tok = get_tokenizer("multilingual")
    asked = gen.content_terms(set(tok(question)))
    found = [gen.matched_terms(asked, s[1], set(tok(s[1]))) for s in res.sentences]
    best = max(res.sentences, key=lambda s: s[0])
    main = document(best[3])
    known = {t for s, f in zip(res.sentences, found, strict=True) if document(s[3]) == main for t in f}
    words = [{w for w in tok(s[1]) if not w.isdigit()} for s in res.sentences]
    lead = words[res.sentences.index(best)]

    def limit(other: set[str]) -> float:
        same = len(lead & other) >= SAME_STATEMENT * len(lead | other)
        return best[0] if same else best[0] * CLEARLY_WEAKER

    kept = [
        s
        for s, f, w in zip(res.sentences, found, words, strict=True)
        if document(s[3]) == main or s[0] >= limit(w) or not f <= known
    ]
    return res if len(kept) == len(res.sentences) else gen.from_sentences(kept, res.notes)


MIN_TOPIC = 0.4  # 드문 낱말에 무게를 둔 겹침. 개발 자료에서도 맞은 답을 일부 막아 실험 규칙으로 둔다
MIN_CHUNKS = 50  # 자료가 이보다 작으면 어느 낱말이 드문지 알 수 없다


def stop_other_topic(
    question: str, res: gen.GenResult, evidence: Sequence[gen.EvidenceItem], art: engine.Artifacts
) -> gen.GenResult:
    """흔한 낱말만 겹치고 질문을 구별하는 드문 낱말은 거의 없는 근거로 답했으면 보류한다.

    자료에 없는 것을 물어도 '연구', '나라' 같은 낱말은 어딘가에 있어 문장 겹침만으로는 걸러지지 않는다.
    독해 모델 판정을 거치지 않은 추출형 답에만 쓴다."""
    index = next(iter(art.bm25.values()), None)
    if res.status != "answered" or index is None or index.n < MIN_CHUNKS:
        return res
    # 두 글자씩 자른 조각은 낱말이 아니고, kiwi는 영어 어미를 떼지 않아 같은 낱말을 다르게 본다.
    if index.tokenizer_name != "multilingual" and not (
        index.tokenizer_name == "kiwi" and re.search("[가-힣]", question)
    ):
        return res
    tok = get_tokenizer(index.tokenizer_name)
    asked = gen.content_terms(set(tok(question)))
    weight = {t: index.idf(t) for t in asked}
    total = sum(weight.values())
    texts = [e.text for e in evidence if e.chunk_id in res.citations]
    if not total or not texts:
        return res
    found = max(
        (gen.matched_terms(asked, x, set(tok(x))) for x in texts), key=lambda f: sum(weight[t] for t in sorted(f))
    )
    share = sum(weight[t] for t in sorted(found)) / total
    if share >= MIN_TOPIC:
        return res
    missing = sorted(asked - found, key=lambda t: (-weight[t], t))[:5]
    reason = f"질문의 핵심 낱말이 근거에 없어요: {', '.join(missing)}"
    kept = {k: v for k, v in res.notes.items() if k != "reason"}
    notes = {**kept, "reason": reason, "missing_terms": missing, "topic_match": round(share, 3)}
    return gen.GenResult(None, [], "abstained", notes=notes)


def tidy(
    question: str, res: gen.GenResult, evidence: Sequence[gen.EvidenceItem], art: engine.Artifacts, p: Any
) -> gen.GenResult:
    """판독기를 거치지 않은 추출형 답의 마무리. 켜진 규칙만 쓴다."""
    rules = answer_policy.active(p)
    if answer_policy.UNRELATED_SENTENCE in rules:
        res = drop_unrelated(question, res, art)
    if answer_policy.OTHER_TOPIC in rules:
        res = stop_other_topic(question, res, evidence, art)
    return res


def packaged_reader(root: Path, expected: dict[str, Any], language: str) -> PolicyReader:
    """내보낸 패키지의 models 폴더에서 판독기를 만든다. manifest와 다른 파일은 쓰지 않는다."""
    for m in reader_files(language):
        if installed_files(root / m.id, m.revision, m.files) != expected.get(m.id):
            raise ValueError("Reader Gate model missing or different from the export manifest. Run prepare_models.py")
    return load_policy_reader(root, language)


def portable(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    p: Any,
    factory: ReaderFactory,
    llm: Callable[[], gen.GenResult] | None = None,
    art: engine.Artifacts | None = None,
    pull: bool = True,
) -> gen.GenResult:
    """내보낸 패키지의 답. llm이 없으면 추출형, 있으면 판독기가 연 질문에만 LLM을 부른다.

    질문이 가리킨 문서로 좁히거나 표 계산이 검색 근거 밖의 칸을 썼으면 evidence(목록)를 그 근거로 바꾼다.
    pull은 자료를 거르는 단계가 없을 때만 켠다."""
    scope = document_scope.Scope(question)
    if llm is None and art is not None:
        scope, kept, held = scoped(question, evidence, art, p.evidence_k, pull=pull, rules=answer_policy.active(p))
        if isinstance(evidence, list):
            evidence[:] = kept
        if held is not None:
            return held
        question, evidence = scope.question, evidence if isinstance(evidence, list) else kept
    if (
        llm is None
        and p.tables
        and art is not None
        and (found := table(question, evidence, art, scope.documents)) is not None
    ):
        if isinstance(evidence, list):
            evidence[:] = found[1]
        return found[0]
    reader = reader_of(p, factory)
    if llm is None:
        res = extractive(question, evidence, p, reader, titles=scope.titles)[0]
        if art is None:
            return res
        if reader is None:
            res = tidy(question, res, evidence, art, p)
        return stop_unverified_number(
            question, res, evidence, art, generated=False, tables=p.tables, documents=scope.documents
        )
    if reader is not None:
        closed, _ = reader.judge(question, evidence)
        if closed is not None:
            return closed
    res = llm()
    return stop_unverified_number(question, res, evidence, art, generated=True) if art is not None else res
