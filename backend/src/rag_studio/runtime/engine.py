"""파이프라인 실행기(rag_runtime). Studio와 내보내기 패키지가 같은 코드로 같은 결과를 낸다.

- 오프라인 레인: 코퍼스(청크) → 색인 산출물(BM25 JSON, 벡터) — offline config hash로 식별
- 온라인 레인: 질문 → 위상 정렬 순서로 노드 실행 → 단계별 Trace(이름·지연·후보) → 마지막 후보
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..domain.schemas import Candidate, PipelineSpec, ScoreType, Stage
from . import corrective, evidence_graph, filters, language, reasoning
from .bm25 import BM25Index
from .cross_encoder import CrossEncoder, rerank_prefix
from .dense import Embedder, VectorIndex, get_embedder
from .execution_cache import ExecutionCache
from .fusion import rrf
from .nodes import REGISTRY, SpecError, params_of, validate_spec
from .sparse import SparseIndex
from .tokenize import get_tokenizer


@dataclass(frozen=True)
class ChunkRecord:
    id: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Artifacts:
    """오프라인 레인 결과. 노드 ID → 산출물."""

    offline_hash: str
    bm25: dict[str, BM25Index] = field(default_factory=dict)
    dense: dict[str, VectorIndex] = field(default_factory=dict)
    sparse: dict[str, SparseIndex] = field(default_factory=dict)
    corpus: dict[str, ChunkRecord] = field(default_factory=dict)
    fingerprint: str | None = None
    labels: Any = field(default=None, repr=False)  # document_scope가 한 번 만들어 두는 문서 이름표
    graph_titles: dict[bool, dict[str, str | None]] = field(default_factory=dict, repr=False)
    graphs: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict, repr=False)


EmbedderFactory = Callable[[str], Embedder]


def filtered(spec: PipelineSpec) -> bool:
    """자료를 거르는 단계가 있는지. 있으면 답변 단계가 거른 자료를 다시 가져오지 않는다."""
    return any(n.type == "filter.meta" for n in spec.nodes)


def _check(spec: PipelineSpec) -> None:
    issues = validate_spec(spec)
    if issues:
        raise SpecError(issues)


def build_offline(
    spec: PipelineSpec,
    corpus: Sequence[ChunkRecord],
    embedders: EmbedderFactory = get_embedder,
    progress: Callable[[str], None] | None = None,
) -> Artifacts:
    _check(spec)
    art = new_artifacts(spec, corpus)
    for nid in offline_order(spec):
        build_node(spec, nid, art, embedders)
        if progress:
            progress(nid)
    return art


def new_artifacts(spec: PipelineSpec, corpus: Sequence[ChunkRecord]) -> Artifacts:
    return Artifacts(offline_hash=spec.config_hash("offline"), corpus={c.id: c for c in corpus})


def offline_order(spec: PipelineSpec) -> list[str]:
    return [n for n in spec.topological_order() if n in spec.lanes.offline]


def build_node(spec: PipelineSpec, nid: str, art: Artifacts, embedders: EmbedderFactory = get_embedder) -> None:
    """구축 레인 노드 하나를 실행(색인 Job이 노드마다 진행·취소를 기록하도록 나눔)."""
    node = next(n for n in spec.nodes if n.id == nid)
    p: Any = params_of(spec, nid)
    ids, texts = list(art.corpus), [c.text for c in art.corpus.values()]
    if node.type == "index.bm25":
        art.bm25[nid] = BM25Index.build(ids, texts, get_tokenizer(p.tokenizer), p.k1, p.b)
    elif node.type == "index.graph":
        art.graphs[nid] = evidence_graph.build_edges(art.corpus, metadata_titles=p.metadata_titles)
    elif node.type == "index.dense":
        art.dense[nid] = VectorIndex.build(ids, texts, embedders(p.embedder))
    elif node.type == "index.sparse":
        art.sparse[nid] = SparseIndex.build(ids, texts, get_tokenizer(p.tokenizer))


def _bridge_target(idx: BM25Index, corpus: dict[str, ChunkRecord], phrase: str, existing: set[str]) -> str | None:
    """Conservative exact-title lookup via a bounded posting list, before scoring another query."""
    terms = set(get_tokenizer(idx.tokenizer_name)(phrase))
    if not terms or any(term not in idx.postings for term in terms):
        return None
    post = min((idx.postings[term] for term in terms), key=len)
    # Skip overly broad names rather than scanning the entire corpus.
    if len(post) > 2048:
        return None
    key = phrase.casefold()
    matches = []
    for pos in post:
        cid = idx.doc_ids[pos]
        title = corpus[cid].text.split("\n", 1)[0].strip().rstrip(".").casefold()
        if title == key:
            matches.append(cid)
            if len(matches) > 1:
                return None
    return matches[0] if matches and matches[0] not in existing else None


def _producer(spec: PipelineSpec, node_id: str, port: str) -> list[str]:
    return [
        a
        for a, b in spec.edges
        if b == node_id and REGISTRY[next(n for n in spec.nodes if n.id == a).type].output == port
    ]


def _other_language(question: str, hits: list[tuple[str, float]], art: Artifacts) -> bool:
    """의미 검색이 찾은 상위 조각의 언어가 질문과 다른지. 언어를 확신할 수 없으면 False(기존 결합 유지)."""
    asked = language.detect(question).language
    found = [language.detect(art.corpus[cid].text).language for cid, _ in hits[:5] if cid in art.corpus]
    sure = [x for x in found if x not in ("unknown", "mixed")]
    return (
        asked not in ("unknown", "mixed")
        and len(sure) * 2 > len(found)
        and sum(x != asked for x in sure) * 2 > len(sure)
    )


def run_online(
    spec: PipelineSpec,
    art: Artifacts,
    question: str,
    embedders: EmbedderFactory = get_embedder,
    *,
    checkpoint: Callable[[], None] | None = None,
    history: list[str] | None = None,
    cache: ExecutionCache | None = None,
    cross_encoder: Callable[..., CrossEncoder] | None = None,
) -> tuple[list[Candidate], list[Stage], list[dict[str, Any]]]:
    """질문 하나를 실행. 반환: (최종 후보, 단계 Trace, 기록[필터 탈락·확장 질의·부모 문맥 묶음])."""
    _check(spec)
    if spec.config_hash("offline") != art.offline_hash:
        raise SpecError(
            [
                {
                    "node": None,
                    "code": "INDEX_STALE",
                    "message": "구축 레인 설정이 색인과 달라요 — 재색인해야 실행할 수 있어요",
                }
            ]
        )
    results: dict[str, list[tuple[str, float]]] = {}
    queries: dict[str, list[str]] = {}
    # 검색 질의 분해와 원 질문 재작성은 별개다. 연결된 경로의 맥락만 전달한다.
    context_questions: dict[str, str] = {}
    temporal_questions: dict[str, str] = {}
    stype: dict[str, ScoreType] = {}
    stages: list[Stage] = []
    notes: list[dict[str, Any]] = []
    answer_source: str | None = None

    def cached(operation: str, identity: Any, fn: Callable[[], list[tuple[str, float]]]) -> list[tuple[str, float]]:
        if cache is None or art.fingerprint is None:
            return fn()
        return cache.compute(operation, [art.fingerprint, identity], fn)

    def multi(qs: list[str], search: Callable[[str], list[tuple[str, float]]], k: int) -> list[tuple[str, float]]:
        ranked: list[list[tuple[str, float]]] = []
        for q in qs:
            if checkpoint is not None:
                checkpoint()
            ranked.append(search(q))
            if checkpoint is not None:
                checkpoint()
        if len(qs) == 1:
            return ranked[0]
        return rrf([[d for d, _ in row] for row in ranked])[:k]

    for nid in spec.topological_order():
        if nid not in spec.lanes.online:
            continue
        if checkpoint is not None:
            checkpoint()
        node = next(n for n in spec.nodes if n.id == nid)
        p: Any = params_of(spec, nid)
        t0 = time.perf_counter()
        if node.type == "query.input":
            queries[nid] = [question]
            context_questions[nid] = question
            temporal_questions[nid] = question
            continue
        if node.type.startswith("answer."):
            answer_source = _producer(spec, nid, "candidates")[0]
            qsrc = _producer(spec, nid, "query")[0]
            if context_questions[qsrc] != question:
                notes.append({"kind": "answer_query", "stage": nid, "question": context_questions[qsrc]})
            continue  # 생성은 검색 후 별도 단계(runtime.generate)
        if node.type in ("query.expand", "query.context", "query.decompose"):
            parent = _producer(spec, nid, "query")[0]
            base = queries[parent]
            context_questions[nid] = context_questions[parent]
            temporal_questions[nid] = temporal_questions[parent]
            if node.type == "query.context":
                original = context_questions[parent]
                rewritten, detail = reasoning.rewrite(original, history or [], p.max_turns)
                context_questions[nid] = rewritten
                # 현재 턴에 시간이 없다면 선택한 이력 중 가장 최근 시간 조건만 상속한다.
                if not reasoning.has_time(temporal_questions[nid]):
                    temporal_questions[nid] = next(
                        (q for q in reversed(detail["selected"]) if reasoning.has_time(q)),
                        temporal_questions[nid],
                    )
                queries[nid] = [rewritten] if rewritten != original else base
                notes.append({"kind": "context", "stage": nid, "original": original, "rewritten": rewritten, **detail})
            elif node.type == "query.decompose":
                sub = [q for v in base for q in reasoning.decompose(v, p.max_queries)]
                queries[nid] = list(dict.fromkeys(sub))[: p.max_queries]
                notes.append({"kind": "queries", "stage": nid, "queries": queries[nid], "experimental": True})
            else:
                sub = [q for v in base for q in expand_queries(v, p.max_queries)]
                queries[nid] = list(dict.fromkeys(sub))[: p.max_queries]
                notes.append({"kind": "queries", "stage": nid, "queries": queries[nid]})
            continue
        qsrc = _producer(spec, nid, "query")
        qs = queries[qsrc[0]] if qsrc else [question]
        if node.type == "retrieve.bm25":
            src = _producer(spec, nid, "bm25_index")[0]
            idx = art.bm25[src]

            def bm_search(q: str, idx=idx, k=p.k, src=src) -> list[tuple[str, float]]:
                return cached("bm25", [src, q, k], lambda: idx.search(q, k=k))

            results[nid] = multi(qs, bm_search, p.k)
            stype[nid] = ScoreType.BM25 if len(qs) == 1 else ScoreType.RRF
        elif node.type in ("retrieve.graph", "retrieve.graph_indexed"):
            src = _producer(spec, nid, "bm25_index")[0]
            idx = art.bm25[src]

            def graph_search(q: str, idx=idx, k=p.k, src=src) -> list[tuple[str, float]]:
                return cached("bm25", [src, q, k], lambda: idx.search(q, k=k))

            initial = multi(qs, graph_search, p.k)
            ids = [cid for cid, _ in initial]
            if node.type == "retrieve.graph_indexed":
                graph_id = _producer(spec, nid, "graph_index")[0]
                expanded, detail = evidence_graph.expand(
                    art.corpus, ids, p.k, p.seed_k, p.max_depth, p.additions, checkpoint, edges=art.graphs[graph_id]
                )
                detail["index_mode"] = "persisted"
                detail["edge_count"] = sum(len(links) for links in art.graphs[graph_id].values())
            else:
                metadata_titles = bool(p.metadata_titles)
                reused_titles = metadata_titles in art.graph_titles
                if ids and p.k >= 2 and len(art.corpus) <= evidence_graph.MAX_CORPUS and not reused_titles:
                    art.graph_titles[metadata_titles] = evidence_graph.build_titles(
                        art.corpus, metadata_titles=metadata_titles, checkpoint=checkpoint
                    )
                expanded, detail = evidence_graph.expand(
                    art.corpus,
                    ids,
                    p.k,
                    p.seed_k,
                    p.max_depth,
                    p.additions,
                    checkpoint,
                    titles=art.graph_titles.get(metadata_titles),
                )
                detail["title_index_reused"] = reused_titles
                detail["metadata_titles"] = metadata_titles
            if expanded == ids:
                results[nid] = initial
                stype[nid] = ScoreType.BM25 if len(qs) == 1 else ScoreType.RRF
            else:
                results[nid] = [(cid, 1 / rank) for rank, cid in enumerate(expanded, 1)]
                stype[nid] = ScoreType.RERANK
            notes.append({"kind": "evidence_graph", "stage": nid, "experimental": True, **detail})
        elif node.type == "retrieve.temporal":
            src = _producer(spec, nid, "bm25_index")[0]
            idx = art.bm25[src]
            time_question = temporal_questions[qsrc[0]]
            reference = date.fromisoformat(p.reference_date) if p.reference_date else None
            period = reasoning.temporal(time_question, reference)
            unresolved = period is None and reasoning.has_time(time_question)
            revisions = {cid: str(rec.meta.get("revision_id", "")) for cid, rec in art.corpus.items()}
            kept, dropped = reasoning.filter_time(list(revisions), revisions, p.validity, period)
            allowed = set() if unresolved else set(kept)
            if unresolved:
                dropped = [{"chunk_id": cid, "reason": "시간 조건 해석 불가"} for cid in revisions]

            def dated_search(q: str, idx=idx, k=p.k, allowed=allowed) -> list[tuple[str, float]]:
                return idx.search(q, k=k, allowed=allowed)

            results[nid] = multi(qs, dated_search, p.k)
            stype[nid] = ScoreType.BM25 if len(qs) == 1 else ScoreType.RRF
            # Bound pairwise inspection independently of retrieval. Never imply an incomplete check passed.
            eligible_revisions = sorted({revisions[cid] for cid in allowed} & p.validity.keys())
            conflict_skipped = len(eligible_revisions) > 256
            all_overlaps = [] if conflict_skipped else reasoning.conflicts(eligible_revisions, p.validity, period)
            overlaps = all_overlaps[:100]
            numeric = reasoning.numeric_conflicts(overlaps, p.validity)
            notes.append(
                {
                    "kind": "temporal",
                    "stage": nid,
                    "mode": "prefilter",
                    "period": [d.isoformat() for d in period] if period else None,
                    "reference_date": p.reference_date or None,
                    "warning": "시간 조건 해석 불가 — 후보 제외" if unresolved else None,
                    "eligible": len(allowed),
                    "excluded": len(dropped),
                    "dropped": dropped[:100],
                    "potential_conflicts": overlaps,
                    "numeric_conflicts": numeric[:100],
                    "conflict_check_skipped": conflict_skipped,
                    "conflict_output_truncated": len(all_overlaps) > 100 or len(numeric) > 100,
                    "conflict_eligible_revisions": len(eligible_revisions),
                }
            )
        elif node.type == "retrieve.corrective":
            src = _producer(spec, nid, "bm25_index")[0]
            idx = art.bm25[src]

            def corrective_search(q: str, idx=idx, k=p.k, src=src) -> list[tuple[str, float]]:
                return cached("bm25", [src, q, k], lambda: idx.search(q, k=k))

            initial = multi(qs, corrective_search, p.k)
            if len(qs) != 1:
                results[nid], stype[nid] = initial, ScoreType.RRF
                detail = {"reason": "multiple_queries", "attempted": False, "accepted": False}
            else:
                results[nid], detail = corrective.retry(
                    idx, qs[0], initial, corrective_search, p.k, p.quality_k, p.min_coverage
                )
                stype[nid] = ScoreType.RRF if detail["accepted"] else ScoreType.BM25
            notes.append({"kind": "corrective", "stage": nid, **detail})
        elif node.type in ("retrieve.adaptive", "retrieve.multihop"):
            src = _producer(spec, nid, "bm25_index")[0]
            idx = art.bm25[src]

            def bm_search(q: str, idx=idx, k=p.k, src=src) -> list[tuple[str, float]]:
                return cached("bm25", [src, q, k], lambda: idx.search(q, k=k))

            ranked = [multi(qs, bm_search, p.k)]
            bridge_hit: tuple[str, float] | None = None
            bridge_decision: dict[str, Any] | None = None
            trace: list[dict[str, Any]] = [{"queries": qs, "ids": [cid for cid, _ in ranked[0]]}]
            if node.type == "retrieve.adaptive":
                codes = list(dict.fromkeys(re.findall(r"\b[A-Za-z]{1,12}[-_]\d{1,10}[A-Za-z]?\b", qs[0])))
                focus = " ".join(codes[:3]) if p.focus_codes else ""
                if focus or len(ranked[0]) < min(p.min_hits, p.k):
                    normalized = reasoning.normalize_retry(qs[0])
                    if focus:
                        proposed = [focus]
                    else:
                        proposed = [normalized] if normalized and normalized != qs[0] else expand_queries(qs[0], 2)
                    tokenizer = get_tokenizer(idx.tokenizer_name)
                    used = [set(tokenizer(q)) for q in qs]
                    extra = [q for q in proposed if set(tokenizer(q)) and set(tokenizer(q)) not in used][:1]
                    if extra:
                        hits = multi(extra, bm_search, p.k)
                        ranked.append(hits)
                        trace.append({"queries": extra, "ids": [cid for cid, _ in hits]})
            else:
                seen_queries = set(qs)
                for _ in range(1, p.max_hops):
                    extra_query = next(
                        (
                            link
                            for cid, _ in ranked[-1]
                            if (link := reasoning.linked_query(art.corpus[cid].text)) and link not in seen_queries
                        ),
                        None,
                    )
                    if extra_query is None and p.bridge_terms and len(ranked) == 1:
                        tokenizer = get_tokenizer(idx.tokenizer_name)
                        original_ids = {cid for cid, _ in ranked[0]}
                        targets: dict[str, str | None] = {}

                        def rarity(
                            phrase: str, idx=idx, tokenizer=tokenizer, targets=targets, original_ids=original_ids
                        ) -> float:
                            if phrase not in targets:
                                targets[phrase] = _bridge_target(idx, art.corpus, phrase, original_ids)
                            if targets[phrase] is None:
                                return 0.0
                            terms = set(tokenizer(phrase)) & idx.postings.keys()
                            return sum(idx.idf(t) for t in terms) / len(terms) if terms else 0.0

                        bridge = (
                            reasoning.bridge_query(
                                qs[0], [art.corpus[cid].text for cid, _ in ranked[0]], seen_queries, rarity
                            )
                            if p.k >= 2
                            else None
                        )
                        bridge_decision = {
                            "kind": "bridge_decision",
                            "stage": nid,
                            "considered": len(targets),
                            "eligible": sum(cid is not None for cid in targets.values()),
                            "searched": False,
                            "accepted": False,
                        }
                        if bridge:
                            hits = multi([bridge], bm_search, p.k)
                            target = targets[bridge]
                            if target is not None and any(cid == target for cid, _ in hits):
                                # Preserve all but the final baseline rank; replace at most one candidate.
                                bridge_hit = (target, 0.0)
                            bridge_decision.update(searched=True, accepted=bridge_hit is not None)
                            trace.append(
                                {
                                    "queries": [bridge],
                                    "ids": [cid for cid, _ in hits],
                                    "accepted": bridge_hit is not None,
                                }
                            )
                        break
                    if extra_query is None:
                        break
                    seen_queries.add(extra_query)
                    # Explicit references take precedence; optional bridge terms are bounded by max_hops.
                    hits = multi([extra_query], bm_search, p.k)
                    ranked.append(hits)
                    trace.append({"queries": [extra_query], "ids": [cid for cid, _ in hits]})
            results[nid] = ranked[0] if len(ranked) == 1 else rrf([[cid for cid, _ in hits] for hits in ranked])[: p.k]
            if bridge_hit is not None:
                results[nid] = [*results[nid][: p.k - 1], bridge_hit]
            stype[nid] = ScoreType.BM25 if len(ranked) == 1 and len(qs) == 1 else ScoreType.RRF
            notes.append({"kind": "reasoning_steps", "stage": nid, "steps": trace, "experimental": True})
            if bridge_decision is not None:
                notes.append(bridge_decision)
        elif node.type == "retrieve.dense":
            src = _producer(spec, nid, "dense_index")[0]
            vi, emb = art.dense[src], embedders(_dense_param(spec, src))
            vi.check(emb)
            results[nid] = multi(
                qs,
                lambda q, vi=vi, emb=emb, k=p.k, src=src: cached(
                    "dense", [src, emb.model_id, emb.revision, emb.dim, q, k], lambda: vi.search(q, emb, k=k)
                ),
                p.k,
            )
            stype[nid] = ScoreType.COSINE if len(qs) == 1 else ScoreType.RRF
        elif node.type == "retrieve.sparse":
            src = _producer(spec, nid, "sparse_index")[0]
            sx = art.sparse[src]
            results[nid] = multi(
                qs, lambda q, sx=sx, k=p.k, src=src: cached("sparse", [src, q, k], lambda: sx.search(q, k=k)), p.k
            )
            stype[nid] = ScoreType.COSINE if len(qs) == 1 else ScoreType.RRF
        elif node.type == "fuse.rrf":
            ins = _producer(spec, nid, "candidates")
            weights = None
            if p.dense_weight != 0.5:
                types = {n.id: n.type for n in spec.nodes}
                weights = [2 * (p.dense_weight if types[i] == "retrieve.dense" else 1 - p.dense_weight) for i in ins]
            if p.cross_language == "dense":
                types = {n.id: n.type for n in spec.nodes}
                dense = [i for i in ins if types[i] == "retrieve.dense" and results[i]]
                if dense and len(dense) < len(ins) and _other_language(question, results[dense[0]], art):
                    ins, weights = dense, None
                    notes.append({"kind": "cross_language", "stage": nid, "used": dense})
            results[nid] = rrf([[d for d, _ in results[i]] for i in ins], k=p.k, weights=weights)[: p.top]
            stype[nid] = ScoreType.RRF
        elif node.type == "rerank.cross":
            src = _producer(spec, nid, "candidates")[0]
            ids = [cid for cid, _ in results[src]]
            if cross_encoder is None:
                raise ValueError("Cross-Encoder requires an explicitly installed model")
            # 기본 모델은 인자 없이 부른다(기존 호출자와의 계약).
            model = cross_encoder() if p.model == CrossEncoder.MODEL else cross_encoder(p.model)
            prefix = ids[: p.prefix]
            scores = model.scores(qs[0], [art.corpus[cid].text for cid in prefix])
            if len(scores) != len(prefix):
                raise ValueError("Cross-Encoder score count mismatch")
            ordered = rerank_prefix(ids, scores, p.weight)
            results[nid] = [(cid, 1 / rank) for rank, cid in enumerate(ordered, 1)]
            stype[nid] = ScoreType.RERANK
            notes.append({"kind": "cross_encoder", "stage": nid, "revision": model.REVISION, "scored": len(prefix)})
        elif node.type == "rerank.lexical":
            src = _producer(spec, nid, "candidates")[0]
            pairs = [(c, art.corpus[c].text) for c, _ in results[src]]
            results[nid] = cached(
                "rerank.lexical",
                [qs[0], p.tokenizer, p.top, p.strategy, p.lexical_weight, [cid for cid, _ in pairs]],
                lambda q=qs[0], pairs=pairs, p=p: rerank_lexical(q, pairs, p.tokenizer, p.strategy, p.lexical_weight)[
                    : p.top
                ],
            )
            stype[nid] = ScoreType.RERANK
        elif node.type == "expand.parent":
            src = _producer(spec, nid, "candidates")[0]
            kept, groups = expand_parent([c for c, _ in results[src]], art.corpus, p.window)
            score = dict(results[src])
            results[nid] = [(c, score[c]) for c in kept]
            stype[nid] = stype[src]
            notes.append({"kind": "expansions", "stage": nid, "groups": groups})
        elif node.type == "filter.temporal":
            temporal_question = temporal_questions[qsrc[0]]
            reference = date.fromisoformat(p.reference_date) if p.reference_date else None
            period = reasoning.temporal(temporal_question, reference)
            unresolved = period is None and reasoning.has_time(temporal_question)
            src = _producer(spec, nid, "candidates")[0]
            revisions = {cid: str(art.corpus[cid].meta.get("revision_id", "")) for cid, _ in results[src]}
            kept, dropped = reasoning.filter_time(list(revisions), revisions, p.validity, period)
            if unresolved:
                dropped = [{"chunk_id": cid, "reason": "시간 조건 해석 불가"} for cid in revisions]
                kept = []
            keep = set(kept)
            results[nid] = [(cid, score) for cid, score in results[src] if cid in keep]
            stype[nid] = stype[src]
            overlaps = reasoning.conflicts([revisions[cid] for cid in kept], p.validity, period)
            notes.append(
                {
                    "kind": "temporal",
                    "stage": nid,
                    "period": [d.isoformat() for d in period] if period else None,
                    "reference_date": p.reference_date or None,
                    "warning": "시간 조건 해석 불가 — 후보 제외" if unresolved else None,
                    "dropped": dropped,
                    "potential_conflicts": overlaps,
                    "numeric_conflicts": reasoning.numeric_conflicts(overlaps, p.validity),
                }
            )
            notes += [{**d, "kind": "filter_dropped", "stage": nid} for d in dropped]
        elif node.type == "filter.meta":
            src = _producer(spec, nid, "candidates")[0]
            meta = {c: art.corpus[c].meta for c, _ in results[src] if c in art.corpus}
            kept, dropped = filters.apply([c for c, _ in results[src]], meta, p.expr)
            keep = set(kept)
            results[nid] = [(c, s) for c, s in results[src] if c in keep]
            stype[nid] = stype[src]
            notes += [{**d, "kind": "filter_dropped", "stage": nid} for d in dropped]
        ms = (time.perf_counter() - t0) * 1000
        stages.append(
            Stage(
                name=f"{nid}:{node.type}",
                latency_ms=round(ms, 3),
                candidates=[
                    Candidate(chunk_id=c, rank=r, score=s, score_type=stype[nid])
                    for r, (c, s) in enumerate(results[nid], 1)
                ],
            )
        )
    if checkpoint is not None:
        checkpoint()
    if answer_source is not None:
        selected = next(st for st in stages if st.name.split(":", 1)[0] == answer_source)
        if selected is not stages[-1]:
            stages.append(
                Stage(name=f"{answer_source}:selected_candidates", latency_ms=0, candidates=selected.candidates)
            )
            notes.append({"kind": "answer_candidates", "source": answer_source})
    last = stages[-1].candidates if stages else []
    return list(last), stages, notes


def _dense_param(spec: PipelineSpec, index_node: str) -> str:
    return params_of(spec, index_node).embedder  # type: ignore[attr-defined]


def expand_queries(question: str, max_queries: int) -> list[str]:
    """질의 확장(규칙): 원 질문 + 핵심어(명사·용언 어간)만 남긴 질의. 같으면 하나만."""
    out = [question]
    try:
        kw = " ".join(get_tokenizer("kiwi")(question))
    except Exception:  # noqa: BLE001 — Kiwi가 없으면 bigram으로
        kw = " ".join(get_tokenizer("char_bigram")(question))
    if kw and kw != question and max_queries >= 2:
        out.append(kw)
    return out[:max_queries]


def rerank_lexical(
    question: str,
    cands: Sequence[tuple[str, str]],
    tokenizer: str,
    strategy: str = "coverage",
    lexical_weight: float = 0.25,
) -> list[tuple[str, float]]:
    """핵심어 포함률 재순위: 점수 = 질문 핵심어 중 후보에 있는 비율, 동점은 원래 순위."""
    tok = get_tokenizer(tokenizer)
    q = set(tok(question))
    if not q:
        return [(c, 0.0) for c, _ in cands]
    scored = [(c, len(q & set(tok(text))) / len(q), i) for i, (c, text) in enumerate(cands)]
    scored.sort(key=lambda x: (-x[1], x[2]))
    if strategy == "coverage":
        return [(c, s) for c, s, _ in scored]
    if strategy != "rank_blend" or not 0 <= lexical_weight <= 1:
        raise ValueError("invalid lexical rerank strategy")
    # Original retrieval and lexical coverage use ranks, not incompatible raw scores.
    blended = [
        (cid, (1 - lexical_weight) / (61 + old_rank) + lexical_weight / (61 + new_rank), old_rank)
        for new_rank, (cid, _, old_rank) in enumerate(scored)
    ]
    blended.sort(key=lambda row: (-row[1], row[2]))
    return [(cid, score) for cid, score, _ in blended]


def expand_parent(
    ids: Sequence[str], corpus: dict[str, ChunkRecord], window: int
) -> tuple[list[str], list[dict[str, Any]]]:
    """같은 리비전에서 seq 거리가 window 이내인 후보는 같은 부모 문맥으로 묶고 첫(최상위) 후보만 남긴다.
    각 묶음의 문맥 청크 ID 목록(앞뒤 window개)을 기록한다."""
    by_rev: dict[str, dict[int, str]] = {}
    for c in corpus.values():
        r, q = c.meta.get("revision_id"), c.meta.get("seq")
        if r is not None and q is not None:
            by_rev.setdefault(str(r), {})[int(q)] = c.id
    kept: list[str] = []
    groups: list[dict[str, Any]] = []
    for cid in ids:
        m = corpus[cid].meta
        r, q = m.get("revision_id"), m.get("seq")
        if r is None or q is None:
            kept.append(cid)
            groups.append({"chunk_id": cid, "context": [cid], "merged": []})
            continue
        r, q = str(r), int(q)
        hit = next((g for g in groups if g.get("revision_id") == r and abs(g["seq"] - q) <= window), None)
        if hit:
            hit["merged"].append(cid)
            continue
        ctx = [by_rev[r][x] for x in range(q - window, q + window + 1) if x in by_rev[r]]
        kept.append(cid)
        groups.append({"chunk_id": cid, "revision_id": r, "seq": q, "context": ctx, "merged": []})
    return kept, groups
