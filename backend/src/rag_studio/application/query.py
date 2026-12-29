"""질의 실행(P07·P08·P09): 검색(rag_runtime 엔진) → 답변 생성 → 인용 검증 → Run·Trace 저장(추가만).

- 대상 구성: version_id → 활성 버전 → 초안 순.
- 유료 LLM은 budget.call의 DB 예약을 통과해야만 호출한다(통과 못 하면 Run 없이 오류, 호출 0회).
- 생성 단계도 Trace의 마지막 Stage로 남기며, 그 후보 = 생성 입력(근거). 인용은 이 안에 있어야 한다.
"""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.schemas import (
    AnswerStatus,
    Candidate,
    Citation,
    ErrorBody,
    Locator,
    PipelineSpec,
    Run,
    RunKind,
    RunStatus,
    ScoreType,
    Stage,
    TokenUsage,
)
from ..errors import DomainError, NotFoundError
from ..runtime import (
    answer_evidence,
    answer_policy,
    answering,
    cell_evidence,
    context_pack,
    document_scope,
    engine,
    evidence_receipt,
    filters,
    llm,
    semantic_graph,
)
from ..runtime import generate as gen
from ..runtime.dense import IndexMismatchError
from ..runtime.execution_cache import ExecutionCache
from ..runtime.nodes import SpecError, params_of, validate_spec
from ..storage.files import FileStore
from ..storage.models_data import Chunk, Pipeline, PipelineVersion, RunRow
from . import budget, jobs, pipelines, semantic_graphs, transfers
from .pipelines import find_index, get_pipeline, load_artifacts, parse_spec, resolve_snapshot

TRANSPORT: httpx.BaseTransport | None = None  # 테스트에서 제공자 HTTP 응답을 재현할 때만 바꾼다


def resolve_target(s: Session, pid: str, version_id: str | None) -> tuple[dict[str, Any], str]:
    if version_id:
        v = s.get(PipelineVersion, version_id)
        if v is None or v.project_id != pid:
            raise NotFoundError("파이프라인 버전")
        return v.spec, v.id
    p: Pipeline = get_pipeline(s, pid)
    if p.active_version_id:
        v = s.get(PipelineVersion, p.active_version_id)
        if v:
            return v.spec, v.id
    return p.draft_spec, f"draft:{p.draft_etag}"


def _evidence(
    cands: list[Candidate], art: engine.Artifacts, notes: list[dict[str, Any]], k: int
) -> list[gen.EvidenceItem]:
    return answer_evidence.collect(cands, art, notes, k)


def _pack_context(
    s: Session, evidence: list[gen.EvidenceItem], keep: float
) -> tuple[list[gen.EvidenceItem], dict[str, Any]]:
    """v6 C05: 겹치는 근거를 빼고 글자 예산 안의 근거만 모델에 넘긴다(평가 보고 context_budget과 같은 규칙)."""
    rows = {r.id: r for r in s.scalars(select(Chunk).where(Chunk.id.in_([e.chunk_id for e in evidence])))}
    located = [e for e in evidence if e.chunk_id in rows]
    if len(located) != len(evidence):
        return evidence, {"keep": keep, "applied": False, "reason": "원문 위치를 모르는 근거가 있어 줄이지 않았어요"}
    locs = {
        e.chunk_id: Locator(
            document_id=rows[e.chunk_id].document_id,
            revision_id=rows[e.chunk_id].revision_id,
            page=rows[e.chunk_id].page,
            char_start=rows[e.chunk_id].char_start,
            char_end=rows[e.chunk_id].char_end,
        )
        for e in evidence
    }
    chosen = context_pack.pack([locs[e.chunk_id] for e in evidence], keep)
    kept = [e for e in evidence if locs[e.chunk_id] in chosen]
    return kept, {
        "keep": keep,
        "applied": True,
        "evidence_before": len(evidence),
        "evidence_after": len(kept),
        "chars_before": sum(len(e.text) for e in evidence),
        "chars_after": sum(len(e.text) for e in kept),
    }


def _precise_evidence(
    cands: list[Candidate],
    art: engine.Artifacts,
    notes: list[dict[str, Any]],
    k: int,
    spec: PipelineSpec,
    *,
    max_evidence: int = 40,
) -> list[gen.EvidenceItem]:
    """Audit-only bounded evidence; retain every anchor and cite each original source span."""
    if not 1 <= k <= max_evidence <= 100:
        raise ValueError("invalid evidence limit")
    anchors = [c.chunk_id for c in cands[:k]]
    answer = next((n for n in spec.nodes if n.type.startswith("answer.")), None)
    ancestors: set[str] = set()
    pending = [answer.id] if answer is not None else []
    while pending:
        nid = pending.pop()
        for src, dst in spec.edges:
            if dst == nid and src not in ancestors:
                ancestors.add(src)
                pending.append(src)
    ctx = {
        g["chunk_id"]: g["context"]
        for n in notes
        if n["kind"] == "expansions" and n["stage"] in ancestors
        for g in n["groups"]
    }
    ids = list(dict.fromkeys(anchors))
    seen = set(ids)
    # Conservative intersection of metadata filters on the answer's ancestor paths.
    # Never reintroduce an untested neighbor from a filtered branch.
    expressions = [
        params_of(spec, n.id).expr  # type: ignore[attr-defined]
        for n in spec.nodes
        if n.id in ancestors and n.type == "filter.meta"
    ]
    for cid in anchors:
        for other in ctx.get(cid, []):
            if len(ids) >= max_evidence:
                break
            if other in seen or other not in art.corpus:
                continue
            source, target = art.corpus[cid].meta, art.corpus[other].meta
            if not source.get("revision_id") or source.get("revision_id") != target.get("revision_id"):
                continue
            if any(not filters.apply([other], {other: target}, expr)[0] for expr in expressions):
                continue
            seen.add(other)
            ids.append(other)
    return [gen.EvidenceItem(cid, art.corpus[cid].text) for cid in ids]


def _sources_of(s: Session, pid: str, evidence: list[gen.EvidenceItem]) -> list[dict[str, Any]]:
    """전송 확인 창에 보일 문서와 쪽. 실제로 보내는 근거에서만 만든다."""
    ids = {cid for e in evidence for cid in e.member_ids()}
    pages: dict[str, set[int]] = {}
    for doc, page in s.execute(select(Chunk.document_id, Chunk.page).where(Chunk.project_id == pid, Chunk.id.in_(ids))):
        pages.setdefault(doc, set()).update([page] if page is not None else [])
    return [{"document_id": doc, "pages": sorted(found)} for doc, found in sorted(pages.items())]


def run_query(
    s: Session,
    files: FileStore,
    pid: str,
    question: str,
    *,
    version_id: str | None = None,
    mode: str = "answer",
    confirm_cost: bool = False,
    transfer_id: str | None = None,
    group_id: str | None = None,
    snapshot_id: str | None = None,
    kind: str = "query",
    deadline: float | None = None,
    history: list[str] | None = None,
    execution_cache: ExecutionCache | None = None,
    use_reviewed_graph: bool = False,
    reader_gate: Any = None,
) -> dict[str, Any]:
    llm.check_deadline(deadline)
    question = question.strip()
    if not question:
        raise DomainError("VALIDATION_ERROR", "질문을 입력하세요", status_code=422)
    try:
        gate_options = evidence_receipt.parse_gate_request(reader_gate)
    except ValueError as e:
        raise DomainError("VALIDATION_ERROR", str(e), status_code=422) from e
    raw, target = resolve_target(s, pid, version_id)
    spec = parse_spec(raw)
    issues = validate_spec(spec)
    if issues:
        raise DomainError(
            "SPEC_INVALID",
            "구성에 검증 오류가 있어요 — Builder에서 고치세요",
            status_code=422,
            details={"issues": issues},
        )
    snap = resolve_snapshot(s, pid, spec, snapshot_id)
    row = find_index(s, pid, snap.id, spec.config_hash("offline"))
    if row is None:
        raise DomainError(
            "INDEX_REQUIRED",
            "이 구성에 맞는 색인이 없어요 — Builder에서 색인을 만든 뒤 실행하세요",
            status_code=409,
            stage="retrieve",
        )
    llm.check_deadline(deadline)
    if s.info.get("remote") or kind != "eval_case":
        execution_cache = None
    cache_before = execution_cache.stats() if execution_cache is not None else None
    art = load_artifacts(files, row, fingerprint=True) if execution_cache is not None else load_artifacts(files, row)
    llm.check_deadline(deadline)

    def checkpoint() -> None:
        llm.check_deadline(deadline)

    t0 = time.perf_counter()
    try:
        cands, stages, notes = engine.run_online(
            spec,
            art,
            question,
            pipelines.embedder_factory,
            checkpoint=checkpoint,
            history=history,
            cache=execution_cache,
            cross_encoder=pipelines.cross_factory,
        )
    except IndexMismatchError as e:
        raise DomainError("INDEX_MODEL_MISMATCH", str(e), stage="retrieve.dense", status_code=409) from e
    except SpecError as e:
        raise DomainError("SPEC_INVALID", str(e), status_code=422, details={"issues": e.issues}) from e

    rewritten = next((n["question"] for n in notes if n["kind"] == "answer_query"), question)
    if use_reviewed_graph:
        if kind != "query" or s.info.get("remote"):
            raise DomainError("GRAPH_LOCAL_ONLY", "검토 그래프는 로컬 직접 질의 전용이에요", status_code=422)
        if any(n.type == "filter.meta" or "temporal" in n.type for n in spec.nodes):
            raise DomainError(
                "GRAPH_FILTER_CONFLICT", "필터·시간 조건이 있는 구성은 그래프 결합을 지원하지 않아요", status_code=422
            )
        g0 = time.perf_counter()
        graph = semantic_graphs.read(s, files, pid, snap.id)
        relations = semantic_graph.reviewed_expansion(graph, rewritten, set(art.corpus))
        ranked = semantic_graph.fuse_reviewed([c.chunk_id for c in cands], relations, min(100, max(5, len(cands))))
        if ranked:
            cands = [
                Candidate(chunk_id=cid, rank=i, score=score, score_type=ScoreType.RRF)
                for i, (cid, score) in enumerate(ranked, 1)
            ]
            stages.append(
                Stage(
                    name="reviewed_graph:rrf",
                    latency_ms=round((time.perf_counter() - g0) * 1000, 3),
                    candidates=cands,
                )
            )
        notes.append(
            {
                "kind": "reviewed_graph",
                "experimental": True,
                "graph_model_digest": graph.get("model_digest"),
                "relations": relations,
                "matched": len(relations),
                "baseline_preserved": not bool(ranked),
            }
        )
    answer_node = next((n for n in spec.nodes if n.type.startswith("answer.") and n.id in spec.lanes.online), None)
    answer: str | None = None
    ans_status: AnswerStatus | None = None
    citations: list[Citation] = []
    err: dict[str, Any] | None = None
    tokens: TokenUsage | None = None
    cost: float | None = None
    gen_notes: dict[str, Any] = {}
    evidence_context: dict[str, str] = {}
    evidence: list[gen.EvidenceItem] = []
    gate_info: dict[str, Any] | None = None
    gate_ms: float | None = None
    verify_ms: float | None = None
    quote_verification: dict[str, Any] = evidence_receipt.verify_quotes(None, [], {})
    llm_called = False
    paid_call = False
    gate_result: gen.GenResult | None = None
    if mode == "answer" and answer_node is not None:
        llm.check_deadline(deadline)
        p: Any = params_of(spec, answer_node.id)
        evidence = _evidence(cands, art, notes, p.evidence_k)
        if answer_node.type == "answer.llm" and p.context_keep < 1.0:
            evidence, gen_notes["context_budget"] = _pack_context(s, evidence, p.context_keep)
        table_result: gen.GenResult | None = None
        asked = document_scope.Scope(rewritten)
        # 사용자가 근거마다 점수를 준 판정은 받은 근거 그대로 쓴다.
        if answer_node.type == "answer.extractive" and (gate_options is None or gate_options["scores"] is None):
            asked, evidence, table_result = answering.scoped(
                rewritten,
                evidence,
                art,
                p.evidence_k,
                pull=not engine.filtered(spec),
                rules=answer_policy.active(p),
            )
            if asked.documents:
                gen_notes["document_scope"] = list(asked.names)
            if table_result is not None:
                gate_options = None
        # 앞뒤 청크를 함께 읽었으면 화면·판정도 생성에 쓴 근거 전체를 보게 한다.
        evidence_context = {e.chunk_id: e.text for e in evidence if len(e.member_ids()) > 1}
        t_table = time.perf_counter()
        if answer_node.type == "answer.extractive" and p.tables and table_result is None:
            table_found = answering.table(asked.question, evidence, art, asked.documents)
            if table_found is not None:
                table_result, evidence = table_found
                gate_options = None  # 칸을 찾아 계산한 답은 문장용 독해 판정을 거치지 않는다
        table_ms = (time.perf_counter() - t_table) * 1000
        if table_result is not None:
            pass
        elif gate_options is None and p.reader_gate != "off":
            gate_options = {"language": p.reader_gate, "scores": None, "spans": None, "source": "model"}
        elif (
            gate_options is not None
            and gate_options["scores"] is None
            and pipelines.reader_ready(gate_options["language"])
        ):
            gate_options["source"] = "model"  # 점수를 주지 않았고 모델이 설치돼 있으면 모델로 판정한다
        if gate_options is not None:
            t_gate = time.perf_counter()
            if gate_options["source"] == "model":
                chosen = p.model_copy(update={"reader_gate": gate_options["language"]})
                reader = answering.reader_of(chosen, pipelines.reader_factory)
                assert reader is not None
                if answer_node.type == "answer.extractive":
                    gate_result, decision = answering.extractive(
                        asked.question, evidence, chosen, reader, checkpoint, asked.titles
                    )
                else:
                    gate_result, decision = reader.judge(rewritten, evidence, checkpoint=checkpoint)
                notes_ = gate_result.notes if gate_result is not None else {}
                gate_info = evidence_receipt.gate_view(
                    reader.policy,
                    decision,
                    source="model",
                    reason=notes_.get("reason"),
                    reader_sentence=bool(notes_.get("reader_sentence")),
                )
            else:
                try:
                    if answer_node.type == "answer.extractive":
                        gate_result, gate_info = evidence_receipt.apply_reader_gate(
                            rewritten,
                            evidence,
                            gate_options,
                            max_sentences=p.max_sentences,
                            min_overlap=p.min_overlap,
                        )
                    else:
                        is_open, gate_info = evidence_receipt.gate_decision_only(gate_options, len(evidence))
                        if not is_open:
                            gate_result = gen.GenResult(
                                None, [], "abstained", notes={"kind": "reader_gate", **gate_info}
                            )
                except ValueError as e:
                    raise DomainError("VALIDATION_ERROR", str(e), status_code=422) from e
            gate_ms = round((time.perf_counter() - t_gate) * 1000, 3)
            gen_notes["reader_gate"] = gate_info
        g0 = time.perf_counter()
        if answer_node.type == "answer.extractive":
            if table_result is not None:
                res = table_result
            elif gate_result is not None:
                res = gate_result
            elif execution_cache is not None and art.fingerprint is not None:
                cached = execution_cache.compute(
                    "extractive",
                    [
                        art.fingerprint,
                        asked.question,
                        sorted(asked.titles),
                        gen.ANSWER_RULES_VERSION,
                        sorted(answer_policy.active(p)),
                        [asdict(e) for e in evidence],
                        p.max_sentences,
                        p.min_overlap,
                        p.deduplicate,
                        p.rare_terms,
                    ],
                    lambda: asdict(answering.extractive(asked.question, evidence, p, titles=asked.titles)[0]),
                )
                res = gen.GenResult(**cached)
            else:
                res = answering.extractive(asked.question, evidence, p, titles=asked.titles)[0]
            if table_result is None and gate_result is None:
                res = answering.tidy(asked.question, res, evidence, art, p)
            res = answering.stop_unverified_number(
                asked.question, res, evidence, art, generated=False, tables=p.tables, documents=asked.documents
            )
        elif gate_result is not None:
            # LLM 답변 노드에서 게이트가 닫히면 유료 호출 없이 보류한다.
            res = gate_result
        else:
            prov = budget.provider(s, p.provider_id)
            llm_called = True
            paid_call = bool(prov.paid)
            msgs = gen.build_messages(rewritten, evidence, p.prompt_profile)
            gen_notes["prompt_profile"] = p.prompt_profile
            try:
                if prov.paid and kind == "query" and group_id is None:
                    # 화면에서 한 질문은 내용을 확인한 승인 번호가 있어야 밖으로 나간다
                    reply, cost, info = transfers.call(
                        s,
                        pid,
                        prov,
                        p.model,
                        msgs,
                        p.max_tokens,
                        transfer_id=transfer_id,
                        purpose="answer",
                        documents=_sources_of(s, pid, evidence),
                        temperature=p.temperature,
                        transport=TRANSPORT,
                        deadline=deadline,
                        retries=2,
                    )
                else:
                    reply, cost, info = budget.call(
                        s,
                        pid,
                        prov,
                        p.model,
                        msgs,
                        p.max_tokens,
                        confirm_cost,
                        temperature=p.temperature,
                        transport=TRANSPORT,
                        evaluation_id=group_id if kind == "eval_case" else None,
                        deadline=deadline,
                        retries=2 if prov.paid else 0,
                        stage="answer",
                    )
                gen_notes["budget"] = info
                if reply.finish == "length":
                    gen_notes["truncated"] = True  # 출력 한도에서 멈춘 답. 끝까지 쓴 답으로 보이지 않게 남긴다
                res = gen.parse_llm_answer(reply.text, evidence)
                if reply.tokens_in is not None and reply.tokens_out is not None:
                    tokens = TokenUsage(tokens_in=reply.tokens_in, tokens_out=reply.tokens_out)
                if (
                    p.recover_missing_citation
                    and prov.kind == "ollama"
                    and not prov.paid
                    and res.error
                    and res.error.get("code") == "CITATION_MISSING"
                    and evidence
                ):
                    recovery: dict[str, Any] = {
                        "attempted": False,
                        "accepted": False,
                        "original_error": "CITATION_MISSING",
                    }
                    try:
                        llm.check_deadline(deadline)
                        recovery["attempted"] = True
                        retry_reply, _, _ = budget.call(
                            s,
                            pid,
                            prov,
                            p.model,
                            gen.recovery_messages(rewritten, evidence),
                            min(p.max_tokens, 192),
                            False,
                            temperature=0.0,
                            transport=TRANSPORT,
                            evaluation_id=group_id if kind == "eval_case" else None,
                            deadline=deadline,
                        )
                        retry = gen.parse_llm_answer(retry_reply.text, evidence)
                        recovery["retry_status"] = retry.status
                        recovery["retry_error"] = (retry.error or {}).get("code")
                        if (
                            tokens is not None
                            and retry_reply.tokens_in is not None
                            and retry_reply.tokens_out is not None
                        ):
                            tokens = TokenUsage(
                                tokens_in=tokens.tokens_in + retry_reply.tokens_in,
                                tokens_out=tokens.tokens_out + retry_reply.tokens_out,
                            )
                        else:
                            tokens = None
                        if (
                            retry.status == "answered"
                            and retry.answer
                            and retry.citations
                            and not gen.verify_citations(retry.citations, [e.chunk_id for e in evidence])
                        ):
                            res = retry
                            recovery["accepted"] = True
                    except llm.LLMError as exc:
                        recovery["retry_error"] = exc.code
                        if recovery["attempted"]:
                            tokens = None
                    gen_notes["citation_recovery"] = recovery
                if prov.paid and cost is None:
                    gen_notes["cost_note"] = "사용량 미확인 — 예약 유지, 추가 유료 호출 차단"
            except llm.LLMError as e:
                res = gen.GenResult(
                    None,
                    [],
                    "error",
                    error={"code": e.code, "message": e.message, "stage": "generate", "retryable": e.retryable},
                )
        t_verify = time.perf_counter()
        forged = gen.verify_citations(res.citations, [e.chunk_id for e in evidence])
        if forged:
            res = gen.GenResult(
                None,
                [],
                "error",
                error={
                    "code": "CITATION_FORGED",
                    "message": "검색 후보에 없는 근거를 인용해 답을 막았어요",
                    "stage": "generate",
                    "retryable": True,
                },
            )
        if answer_node.type == "answer.llm":
            res = answering.stop_unverified_number(rewritten, res, evidence, art, generated=True)
        citations, unresolved = _locate(s, pid, snap.revision_ids, art, gen.citation_refs(res, evidence))
        if unresolved:
            # 원문에서 찾을 수 없는 인용을 조용히 빼면 근거 없는 답이 정상 답으로 보인다.
            gen_notes["unresolved_citations"] = unresolved
            res = gen.GenResult(
                None,
                [],
                "error",
                error={
                    "code": "CITATION_UNRESOLVED",
                    "message": "인용한 근거의 원문 위치를 확인하지 못해 답을 막았어요 — 색인을 다시 만드세요",
                    "stage": "generate",
                    "retryable": False,
                },
            )
        answer, err = res.answer, res.error
        gen_notes["answer_rules_version"] = gen.ANSWER_RULES_VERSION
        ans_status = AnswerStatus(res.status)
        gen_notes.update(res.notes)
        # 인용 근거가 원문 청크 글에 실제로 존재하는지 결정론 대조한다(QUOTE VERIFIED).
        evidence_texts: dict[str, str] = {}
        for e in evidence:
            evidence_texts[e.chunk_id] = e.text
            for mid, mtext in e.members:
                evidence_texts[mid] = mtext
        quote_verification = evidence_receipt.verify_quotes(
            res.answer if res.status == "answered" else None,
            citations,
            evidence_texts,
            support={e.chunk_id: e.member_ids() for e in evidence},
            generated=answer_node.type == "answer.llm",
            machine_read={cid for cid, rec in art.corpus.items() if rec.meta.get("machine_read")},
            table=res.notes.get("table"),
        )
        verify_ms = round((time.perf_counter() - t_verify) * 1000, 3)
        stages.append(
            Stage(
                name=f"{answer_node.id}:{answer_node.type}",
                latency_ms=round((time.perf_counter() - g0) * 1000 + table_ms, 3),
                candidates=[
                    Candidate(chunk_id=e.chunk_id, rank=i, score=0.0, score_type=ScoreType.RRF)
                    for i, e in enumerate(evidence, 1)
                ],
            )
        )

    # LLM 오류 trace는 보존하고, 정상 결과의 늦은 반환은 평가에서 실패 처리한다.
    if ans_status != AnswerStatus.ERROR:
        llm.check_deadline(deadline)
    _graph_source_locations(s, pid, snap.revision_ids, notes)
    run_id = jobs.new_id("run")
    status = RunStatus.PARTIAL if ans_status == AnswerStatus.ERROR else RunStatus.SUCCEEDED
    run = Run(
        run_id=run_id,
        project_id=pid,
        kind=RunKind(kind),
        target=target,
        config_hash=spec.config_hash(),
        status=status,
        question=question,
        answer=answer,
        answer_status=ans_status,
        citations=citations,
        stages=stages,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        tokens=tokens,
        cost=cost,
        cost_is_estimate=cost is not None,
        error=ErrorBody(
            request_id=run_id, **{k: v for k, v in err.items() if k in ("code", "message", "stage", "retryable")}
        )
        if err
        else None,
    )
    t_format = time.perf_counter()
    payload = run.model_dump(mode="json")
    texts = {
        c.chunk_id: art.corpus[c.chunk_id].text for st in stages for c in st.candidates if c.chunk_id in art.corpus
    }
    format_ms = round((time.perf_counter() - t_format) * 1000, 3)
    timings = evidence_receipt.stage_timings(stages, gate_ms=gate_ms, verify_ms=verify_ms, format_ms=format_ms)
    cells_summary = _evidence_cells(evidence, citations, art, answer, gen_notes.get("withheld_cells"))
    abstain_reason = gen_notes.get("reason") if ans_status == AnswerStatus.ABSTAINED else None
    _guard_sources(s, pid, snap.revision_ids, art, gen_notes)
    evidence_dna = evidence_receipt.build_evidence_dna(
        mode=mode,
        answer_status=ans_status.value if ans_status else None,
        gate_info=gate_info,
        quote=quote_verification,
        cells=cells_summary,
        abstain_reason=abstain_reason if isinstance(abstain_reason, str) else None,
        tokens_in=tokens.tokens_in if tokens else None,
        tokens_out=tokens.tokens_out if tokens else None,
        cost=cost,
        llm_called=llm_called,
        paid_call=paid_call,
        timings=timings,
        truncated=gen_notes.get("truncated") is True,
    )
    extra = {
        "snapshot_id": snap.id,
        "index_id": row.id,
        "mode": mode,
        "notes": notes,
        "generation": gen_notes,
        "texts": texts,
        "stage_timings": timings,
        "quote_verification": quote_verification,
        "quote_verified": quote_verification.get("quote_verified"),
        "evidence_dna": evidence_dna,
    }
    if evidence_context:
        extra["evidence_context"] = evidence_context
    if execution_cache is not None and cache_before is not None:
        after = execution_cache.stats()
        extra["execution_cache"] = {k: after[k] - cache_before[k] for k in ("hits", "misses", "evictions")}
    s.add(
        RunRow(
            id=run_id,
            project_id=pid,
            kind=kind,
            group_id=group_id,
            target=target,
            config_hash=run.config_hash,
            status=status.value,
            answer_status=ans_status.value if ans_status else None,
            question=question,
            payload={"run": payload, **extra},
        )
    )
    return {"run": payload, **extra}


def _locate(
    s: Session, pid: str, revision_ids: list[str], art: engine.Artifacts, refs: list[dict[str, Any]]
) -> tuple[list[Citation], list[str]]:
    """인용을 이 프로젝트·스냅샷의 원문 위치로 바꾼다. 색인과 원문이 다르거나 없는 청크는 따로 돌려준다."""
    ids = {cid for r in refs for cid in (r["chunk_id"], *r["support"])}
    if not ids:
        return [], []
    rows = {
        c.id: c
        for c in s.scalars(
            select(Chunk).where(Chunk.project_id == pid, Chunk.revision_id.in_(revision_ids), Chunk.id.in_(ids))
        )
        if c.id in art.corpus and c.text == art.corpus[c.id].text
    }
    if missing := sorted(ids - rows.keys()):
        return [], missing

    def locator(cid: str) -> Locator:
        c = rows[cid]
        return Locator(
            document_id=c.document_id,
            revision_id=c.revision_id,
            page=c.page,
            char_start=c.char_start,
            char_end=c.char_end,
        )

    return [
        Citation(
            id=f"c{i}",
            chunk_id=r["chunk_id"],
            locator=locator(r["chunk_id"]),
            evidence_no=r["evidence_no"],
            support=[locator(cid) for cid in r["support"]],
        )
        for i, r in enumerate(refs, 1)
    ], []


def _guard_sources(s: Session, pid: str, revision_ids: list[str], art: engine.Artifacts, notes: dict[str, Any]) -> None:
    """답에 쓴 칸, 보류한 칸, 답에서 뺀 칸에 원문 위치를 붙인다.

    색인과 원문이 다르거나 없는 칸에는 위치를 만들지 않는다."""
    places: dict[str, dict[str, Any] | None] = {}

    def place(cid: str | None) -> dict[str, Any] | None:
        if cid and cid not in places:
            at = _locate(s, pid, revision_ids, art, [{"evidence_no": None, "chunk_id": cid, "support": []}])[0]
            places[cid] = at[0].locator.model_dump(mode="json") if at else None
        return places.get(cid or "")

    def located(found: dict[str, Any]) -> dict[str, Any]:
        groups = {key: [dict(c) for c in found.get(key) or []] for key in ("cells", "expected")}
        for cell in (c for cells in groups.values() for c in cells):
            cell["locator"] = place(cell.get("chunk_id"))
        return {**found, **groups}

    if isinstance(guard := notes.get("number_guard"), dict):
        notes["number_guard"] = located(guard)
    if excluded := [x for x in notes.get("excluded_numbers") or [] if isinstance(x, dict)]:
        notes["excluded_numbers"] = [located(x) for x in excluded]
    table = notes.get("table")
    if isinstance(table, dict) and table.get("cells"):
        notes["table"] = {**table, "cells": located({"cells": table["cells"]})["cells"]}


def _graph_source_locations(s: Session, pid: str, revision_ids: list[str], notes: list[dict[str, Any]]) -> None:
    """Enrich graph paths using only project/snapshot-scoped persisted chunk coordinates."""
    edges = [
        edge
        for note in notes
        if note.get("kind") == "evidence_graph"
        for path in note.get("paths", [])
        for edge in path.get("edges", [])
    ]
    if not edges:
        return
    ids = {edge[key] for edge in edges for key in ("source", "target")}
    rows = {
        c.id: c
        for c in s.scalars(
            select(Chunk).where(Chunk.project_id == pid, Chunk.revision_id.in_(revision_ids), Chunk.id.in_(ids))
        )
    }
    for edge in edges:
        source, target = rows.get(edge["source"]), rows.get(edge["target"])
        if source is not None:
            start, end = edge["start"], edge["end"]
            if 0 <= start < end <= len(source.text) and source.text[start:end] == edge["text"]:
                edge["source_locator"] = Locator(
                    document_id=source.document_id,
                    revision_id=source.revision_id,
                    page=source.page,
                    char_start=source.char_start + start,
                    char_end=source.char_start + end,
                ).model_dump(mode="json")
        if target is not None:
            edge["target_locator"] = Locator(
                document_id=target.document_id,
                revision_id=target.revision_id,
                page=target.page,
                char_start=target.char_start,
                char_end=target.char_end,
            ).model_dump(mode="json")


def _evidence_cells(
    evidence: list[gen.EvidenceItem],
    citations: list[Citation],
    art: engine.Artifacts,
    answer: str | None,
    withheld: Any = None,
) -> dict[str, Any]:
    """답이 인용한 근거 청크의 표·필드 셀을 모아 검증·사람 검토 보류 수를 센다.

    used_in_answer는 인용한 청크의 셀 전부가 아니라 답 글에 실제로 나온 셀만 센다.
    review_in_answer는 답 글에 가려진 채 나왔거나, 그 셀 때문에 답을 보류한 셀이다.
    """
    cited = {c.chunk_id for c in citations}
    held = {(w["chunk_id"], w["address"]) for w in withheld or [] if isinstance(w, dict)}
    chunk_ids: list[str] = [cid for cid, _ in sorted(held)]
    for e in evidence:
        if e.chunk_id in cited:
            chunk_ids.extend(e.member_ids())
    cells: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cid in dict.fromkeys(chunk_ids):
        if cid in seen or cid not in art.corpus:
            continue
        seen.add(cid)
        meta = art.corpus[cid].meta
        raw_cells = meta.get("cells") if isinstance(meta, dict) else None
        if not isinstance(raw_cells, list):
            continue
        for raw_cell in raw_cells:
            if not isinstance(raw_cell, dict) or not raw_cell.get("address"):
                continue
            cell = raw_cell
            has_contract = "needs_human_review" in cell
            if has_contract:
                review = bool(cell.get("needs_human_review"))
                shown = cell_evidence.appears_in(cell, answer)
                entry = {
                    **cell,
                    "used_in_answer": shown and not review,
                    "review_in_answer": (shown and review) or (cid, cell["address"]) in held,
                }
            else:
                # 이전 스냅샷의 셀 메타는 신뢰도 기록이 없다 — 사람 검토 보류로 센다.
                try:
                    row_at, col_at = cell_evidence.parse_address(str(cell["address"]))
                except ValueError:
                    continue
                entry = cell_evidence.judge_cell(
                    row=row_at,
                    col=col_at,
                    sheet=meta.get("sheet") if isinstance(meta, dict) else None,
                    address=str(cell["address"]),
                    confidence=None,
                    verified=False,
                    used_in_answer=False,
                )
                entry["used_in_answer"] = cid in cited and answer is not None
            cells.append(entry)
    return cell_evidence.summarize(cells)


def get_run(s: Session, pid: str, run_id: str) -> dict[str, Any]:
    r = s.get(RunRow, run_id)
    if r is None or r.project_id != pid:
        raise NotFoundError("실행 기록")
    return {**r.payload, "group_id": r.group_id, "created_at": r.created_at}


def list_runs(s: Session, pid: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = s.scalars(select(RunRow).where(RunRow.project_id == pid).order_by(RunRow.created_at.desc()).limit(limit))
    return [
        {
            "id": r.id,
            "question": r.question,
            "status": r.status,
            "answer_status": r.answer_status,
            "target": r.target,
            "group_id": r.group_id,
            "created_at": r.created_at,
        }
        for r in rows
    ]
