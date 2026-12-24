"""STEP 11: 버전 관리된 로컬 추천·개념 도움말·실험 연결."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime import design_advisor, diagnostic_planner, improvement_graph
from ..runtime.chunking import ChunkConfig
from ..runtime.language import summarize
from ..runtime.nodes import REGISTRY, validate_spec
from ..storage.models_data import (
    Chunk,
    DocumentRevision,
    EvaluationRow,
    Job,
    PipelineVersion,
    ResearchRunRow,
    Snapshot,
)
from . import budget, datasets, evaluations, experiments, final_test, jobs, pipelines, similarity, snapshots
from .projects import get_project
from .sources import read_text

RULE_VERSION = "1.0"
METRIC_FOR = {
    "top_k": "recall",
    "final_top": "recall",
    "rrf": "ndcg",
    "rrf_k": "ndcg",
    "bm25": "recall",
    "bm25_k1": "recall",
    "bm25_b": "recall",
    "adaptive_retrieval": "hit",
    "min_hits": "hit",
    "rerank": "ndcg",
    "conversation_context": "recall",
    "question_decomposition": "recall",
}


@lru_cache(maxsize=1)
def glossary() -> dict[str, Any]:
    # JSON은 YAML 1.2의 부분집합. 별도 런타임 의존성 없이 단일 원천을 읽는다.
    source = Path(__file__).resolve().parents[4] / "docs" / "glossary.yaml"
    packaged = Path(__file__).resolve().parents[1] / "glossary.yaml"
    return json.loads((source if source.is_file() else packaged).read_text(encoding="utf-8"))


def concept(term: str) -> dict[str, Any]:
    for key, entry in glossary().items():
        if term == key or term in entry.get("aliases", []):
            return {
                "key": key,
                **entry,
                "related_terms": [
                    {"key": k, "label": glossary()[k]["term"], "label_en": glossary()[k]["en"]["term"]}
                    for k in entry.get("related", [])
                ],
            }
    raise NotFoundError("개념")


def insights(s: Session, pid: str, term: str, evaluation_id: str | None = None) -> dict[str, Any]:
    get_project(s, pid)
    entry = concept(term)
    key = entry["key"]
    metric_ids = {m["id"] for m in evaluations.METRIC_CATALOG}
    metric = key if key in metric_ids or key in ("answer_exact_match", "answer_char_f1") else METRIC_FOR.get(key)
    if evaluation_id:
        ev = evaluations.get_evaluation(s, pid, evaluation_id)
    else:
        ev = next(
            (
                row
                for row in s.scalars(
                    select(EvaluationRow)
                    .where(EvaluationRow.project_id == pid, EvaluationRow.ended_at.is_not(None))
                    .order_by(EvaluationRow.created_at.desc(), EvaluationRow.id.desc())
                )
                if metric in row.metrics
            ),
            None,
        )
    result = evaluations.summary(s, ev)["metrics"].get(metric) if ev is not None and metric else None
    return {
        "evaluation_id": ev.id if ev is not None and metric else None,
        "metric_id": metric,
        "metric": result,
        "snapshot_id": ev.snapshot_id if ev is not None and metric else None,
    }


def stats_of(s: Session, pid: str, snapshot_id: str | None) -> dict[str, Any]:
    get_project(s, pid)
    snap = pipelines.resolve_snapshot(s, pid, pipelines.parse_spec(pipelines.guided_template()), snapshot_id)
    if snap.chunk_count == 0:
        raise DomainError("SNAPSHOT_EMPTY", "청크가 있는 스냅샷을 먼저 만드세요", status_code=422)
    revisions = list(
        s.scalars(
            select(DocumentRevision).where(
                DocumentRevision.project_id == pid, DocumentRevision.id.in_(snap.revision_ids)
            )
        )
    )
    sample = list(
        s.scalars(
            select(Chunk.text)
            .where(
                Chunk.project_id == pid,
                Chunk.revision_id.in_(snap.revision_ids),
                Chunk.config_hash == snap.chunk_config_hash,
            )
            .order_by(Chunk.revision_id, Chunk.seq)
            .limit(1000)
        )
    )
    ko = sum(len(re.findall(r"[가-힣]", text)) for text in sample)
    en = sum(len(re.findall(r"[A-Za-z]", text)) for text in sample)
    ratio = ko / (ko + en) if ko + en else None
    language = "unknown" if ratio is None else "ko" if ratio >= 0.8 else "en" if ratio <= 0.2 else "mixed"
    profile = summarize(sample)
    return {
        "snapshot_id": snap.id,
        "documents": len({r.document_id for r in revisions}),
        "revisions": len(revisions),
        "revised_documents": len({r.document_id for r in revisions if r.seq > 1}),
        "chunks": snap.chunk_count,
        "sampled_chunks": len(sample),
        "language": language,
        "text_language": profile.language,
        "language_shares": profile.shares,
        "dense_ready": pipelines.local_embedding_revision() is not None,
        "reference_signal_chunks": sum(
            bool(re.search(r"참조\s*:|see also\s*:|cross-reference|관련 문서", text, re.I)) for text in sample
        ),
        "table_signal": any(r.kind in ("csv", "xlsx") for r in revisions)
        or any(line.count("|") >= 3 for text in sample for line in text.splitlines()),
    }


def candidates_for(stats: dict[str, Any], profile: str) -> dict[str, Any]:
    """동일 통계·자원 선택·규칙 버전 → 동일 추천. 성능 측정이 아닌 출발점."""
    sid = stats["snapshot_id"]
    tokenizer = "kiwi" if stats["language"] in ("ko", "mixed") else "char_bigram"
    if stats.get("text_language") in ("en", "ja", "zh", "latin", "mixed"):
        tokenizer = "multilingual"
    wide = 30 if stats["table_signal"] else 20
    if profile == "low" or stats["chunks"] > 5000:
        wide = 15

    def spec(variant: str) -> dict[str, Any]:
        quick = variant == "fast"
        nodes: list[dict[str, Any]] = [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": sid}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {"tokenizer": "char_bigram" if quick else tokenizer}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 10 if quick else wide}},
        ]
        edges = [["src", "bm25_idx"], ["bm25_idx", "bm25"], ["q", "bm25"]]
        offline = ["src", "bm25_idx"]
        online = ["q", "bm25"]
        if not quick:
            nodes += [
                {"id": "sparse_idx", "type": "index.sparse", "params": {"tokenizer": tokenizer}},
                {"id": "sparse", "type": "retrieve.sparse", "params": {"k": wide}},
                {"id": "fuse", "type": "fuse.rrf", "params": {"k": 60, "top": 10 if variant == "balanced" else wide}},
            ]
            edges += [
                ["src", "sparse_idx"],
                ["sparse_idx", "sparse"],
                ["q", "sparse"],
                ["bm25", "fuse"],
                ["sparse", "fuse"],
            ]
            offline.append("sparse_idx")
            online += ["sparse", "fuse"]
        if variant == "quality":
            nodes.append({"id": "rerank", "type": "rerank.lexical", "params": {"top": 10, "tokenizer": tokenizer}})
            edges += [["q", "rerank"], ["fuse", "rerank"]]
            online.append("rerank")
        raw = {"schema_version": 1, "nodes": nodes, "edges": edges, "lanes": {"offline": offline, "online": online}}
        parsed = pipelines.parse_spec(raw)
        if validate_spec(parsed):
            raise DomainError("SPEC_INVALID", "추천 구성 검증에 실패했어요", status_code=500)
        return raw

    recommended = "fast" if profile == "low" or stats["chunks"] > 5000 else "balanced"
    variants = [
        ("fast", "빠른 시작", ["BM25 문자 bigram 하나로 검색"], ["표현이 다른 문서에는 검색 누락 가능"]),
        (
            "balanced",
            "균형",
            [f"{tokenizer} 토크나이저, BM25와 TF-IDF 결과를 RRF로 결합"],
            ["색인 두 개와 검색 두 번이 필요하며 의미 검색은 아님"],
        ),
        (
            "quality",
            "품질 비교",
            [f"상위 {wide}개까지 확보 후 핵심어 재순위"],
            ["추가 처리·지연 가능. 성능 향상은 평가 전 미확인"],
        ),
    ]
    warnings = []
    if stats["documents"] <= 1 or stats["chunks"] < 5:
        warnings.append("자료가 적어 평가 결과를 일반화하기 어려워요.")
    if stats["revised_documents"]:
        warnings.append("개정 리비전이 있어요. 유효기간은 원문 확인 후 시간 필터에 직접 설정하세요.")
    if stats["table_signal"]:
        warnings.append("표 형태 신호가 있어요. 표의 읽기 순서와 정답 근거를 먼저 검수하세요.")
    if profile == "low":
        warnings.append("저사양 선택: 빠른 시작을 권장해요. 두 색인과 재순위는 부담이 늘 수 있어요.")
    return {
        "rule_version": RULE_VERSION,
        "stats": stats,
        "profile": profile,
        "recommended": recommended,
        "warnings": warnings,
        "candidates": [
            {
                "id": key,
                "label": label,
                "spec": spec(key),
                "reasons": reasons,
                "tradeoffs": tradeoffs,
                "cost_est": 0,
            }
            for key, label, reasons, tradeoffs in variants
        ],
    }


def recommend(
    s: Session,
    pid: str,
    snapshot_id: str | None,
    profile: str,
    purpose: str = "",
    task: str = "auto",
    priority: str = "balanced",
    k: int = 5,
) -> dict[str, Any]:
    result = candidates_for(stats_of(s, pid, snapshot_id), profile)
    if purpose.strip() or task != "auto" or priority != "balanced":
        result = design_advisor.adapt(result, purpose.strip(), task, priority)
        for candidate in result["candidates"]:
            if validate_spec(pipelines.parse_spec(candidate["spec"])):
                raise DomainError("SPEC_INVALID", "목적별 구성 검증에 실패했어요", status_code=500)
    for candidate in result["candidates"]:
        for node in candidate["spec"]["nodes"]:
            if node["type"] in ("retrieve.bm25", "retrieve.sparse", "retrieve.dense", "retrieve.graph"):
                node["params"]["k"] = max(k, node["params"]["k"])
            elif node["type"] in ("fuse.rrf", "rerank.lexical"):
                node["params"]["top"] = max(k, node["params"]["top"])
        candidate["rule_version"] = result["rule_version"]
        if validate_spec(pipelines.parse_spec(candidate["spec"])):
            raise DomainError("SPEC_INVALID", "검색 후보 수를 검증하지 못했어요", status_code=422)
    return result


def _local_only(raw: dict[str, Any]) -> bool:
    models = {n["params"].get("embedder", "onnx.e5_small_q8") for n in raw["nodes"] if n["type"] == "index.dense"}
    # 설치·해시 검증이 끝난 모델만 다운로드 없이 쓸 수 있다.
    ready = {
        "hash": lambda: True,
        "onnx.e5_small_q8": lambda: pipelines.local_embedding_revision() is not None,
        "onnx.bge_m3_q8": pipelines.bge_m3_available,
    }
    return all(m in ready and ready[m]() for m in models)


def parameter_variants(
    raw: dict[str, Any], node_id: str, parameter: str, *, allow_answer: bool = False
) -> list[dict[str, Any]]:
    target = next((n for n in raw["nodes"] if n["id"] == node_id), None)
    if target is None or (target["type"].startswith("answer.") and not allow_answer) or target["type"] not in REGISTRY:
        raise DomainError("PARAM_UNSUPPORTED", "검색·색인의 숫자 설정만 비교할 수 있어요", status_code=422)
    schema = REGISTRY[target["type"]].schema().get("properties", {}).get(parameter, {})
    if schema.get("type") not in ("integer", "number") or "minimum" not in schema or "maximum" not in schema:
        raise DomainError("PARAM_UNSUPPORTED", "범위가 정해진 숫자 설정만 비교할 수 있어요", status_code=422)
    lo, hi = schema["minimum"], schema["maximum"]
    current = target["params"].get(parameter, schema.get("default"))
    if not isinstance(current, (int, float)) or not lo <= current <= hi:
        raise DomainError("PARAM_INVALID", "현재 숫자 설정을 먼저 검증하세요", status_code=422)
    step = max(1, round(current * 0.25)) if schema["type"] == "integer" else (hi - lo) / 10
    values = sorted({round(max(lo, current - step), 6), current, round(min(hi, current + step), 6)})
    for edge in (lo, hi):
        if len(values) < 3 and edge not in values:
            values.append(edge)
    if len(values) < 3:
        raise DomainError("PARAM_UNSUPPORTED", "서로 다른 값 3개를 만들 수 없어요", status_code=422)
    out = []
    for value in sorted(values):
        candidate = copy.deepcopy(raw)
        node = next(n for n in candidate["nodes"] if n["id"] == node_id)
        node["params"][parameter] = int(value) if schema["type"] == "integer" else value
        out.append({"label": f"{node_id}.{parameter}={value}", "spec": candidate})
    return out


def _answer_providers(s: Session, pid: str, raw: dict[str, Any], *, allow_paid: bool = False) -> dict[str, Any]:
    """제공자 설정과 전송 정책 확인. 유료 호출은 별도 계획 승인이 필요하다."""
    providers: dict[str, Any] = {}
    for node in raw["nodes"]:
        if node["type"] != "answer.llm":
            continue
        schema = REGISTRY[node["type"]].schema()["properties"]
        params = node["params"]
        provider_id = params.get("provider_id", schema["provider_id"]["default"])
        model = params.get("model", schema["model"]["default"])
        p = budget.provider(s, provider_id)
        if p.paid and not allow_paid:
            raise DomainError(
                "PAID_EXPERIMENT_UNSUPPORTED",
                "유료 LLM은 비용 승인 후 동일 DEV 수동 재평가를 사용하세요",
                status_code=422,
            )
        budget.gate(s, pid, p, model, "", 16, allow_paid)
        providers[p.id] = p.model_dump(mode="json")
    return providers


def prepare_experiment(
    s: Session,
    pid: str,
    dataset_id: str,
    split: str,
    snapshot_id: str,
    candidates: list[dict[str, Any]],
    name: str,
    *,
    k: int = 5,
    primary_metric: str = "ndcg",
    metrics: list[str] | None = None,
    limits: dict[str, Any] | None = None,
    mode: str = "retrieve",
    experiment_id: str | None = None,
    snapshot_variants: list[str] | None = None,
    approval: dict[str, Any] | None = None,
    approved_plan_hash: str | None = None,
    source_version_id: str | None = None,
) -> dict[str, Any]:
    d = datasets.get_dataset(s, pid, dataset_id)
    cases = [c for c in datasets.cases_of(s, d.id) if c.review_status == "reviewed" and c.split == split]
    if not d.frozen or split not in ("dev", "train") or not cases:
        raise DomainError("DATASET_NOT_READY", "잠긴 평가셋의 검수된 dev 또는 train 문항이 필요해요", status_code=409)
    if mode == "retrieve" and not any(c.answerable and c.gold_locators for c in cases):
        raise DomainError("NO_GOLD", "검색 비교에는 정답 근거를 지정한 문항이 필요해요", status_code=409)
    p = pipelines.get_pipeline(s, pid)
    if experiment_id:
        e = experiments.get(s, pid, experiment_id)
    else:
        e = experiments.create(
            s,
            pid,
            {
                "name": name,
                "dataset_id": d.id,
                "split": split,
                "snapshot_id": snapshot_id,
                "mode": mode,
                "k": k,
                "primary_metric": primary_metric,
                "metrics": metrics,
                "limits": limits,
            },
        )
    if source_version_id is not None:
        e.limits = {**e.limits, "strict_improvement": True, "source_version_id": source_version_id}
    if snapshot_variants is not None:
        if len(snapshot_variants) != len(candidates):
            raise DomainError("CONDITION_MISMATCH", "청킹 후보 수와 스냅샷 수가 달라요", status_code=409)
        e.limits = {**e.limits, "chunking_snapshots": snapshot_variants}
    seq = s.scalar(select(func.max(PipelineVersion.seq)).where(PipelineVersion.pipeline_id == p.id)) or 0
    vids = []
    index_job_ids = []
    hashes = set()
    approved_providers: dict[str, Any] = {}
    for i, candidate in enumerate(candidates, 1):
        raw = copy.deepcopy(candidate["spec"])
        sid = snapshot_variants[i - 1] if snapshot_variants is not None else snapshot_id
        for n in raw["nodes"]:
            if n["type"] == "source.snapshot":
                n["params"]["snapshot_id"] = sid
        spec = pipelines.parse_spec(raw)
        if mode == "answer":
            approved_providers.update(_answer_providers(s, pid, raw, allow_paid=bool(approval and approval["paid"])))
        if not _local_only(raw) or validate_spec(spec):
            raise DomainError("SPEC_INVALID", "다운로드 없는 로컬 검색 구성만 비교할 수 있어요", status_code=422)
        v = PipelineVersion(
            id=jobs.new_id("plv"),
            project_id=pid,
            pipeline_id=p.id,
            seq=seq + i,
            spec=raw,
            config_hash=spec.config_hash(),
            offline_hash=spec.config_hash("offline"),
            note=f"추천·설정 비교 {candidate['label']} (규칙 v{candidate.get('rule_version', RULE_VERSION)})",
        )
        s.add(v)
        s.flush()
        vids.append(v.id)
        index_key = (sid, v.offline_hash)
        if index_key not in hashes:
            requested = pipelines.request_index(s, pid, raw, sid)
            if requested["job_id"] is not None:
                index_job_ids.append(requested["job_id"])
            hashes.add(index_key)
    if approval is not None:
        if any(approval["providers"].get(key) != value for key, value in approved_providers.items()):
            raise DomainError("PROVIDER_CHANGED", "승인한 제공자 설정이 변경됐어요", status_code=409)
        e.limits = {
            **e.limits,
            "auto_approval": {**approval, "experiment_id": e.id, "version_ids": vids},
        }
    job = jobs.submit(
        s,
        pid,
        "learning.compare",
        {
            "experiment_id": e.id,
            "version_ids": vids,
            "index_job_ids": index_job_ids,
            "approved_providers": approved_providers,
            "embedding_revision": pipelines.local_embedding_revision(),
            "approved_plan_hash": approved_plan_hash,
        },
    )
    return {"experiment_id": e.id, "job_id": job.id, "version_ids": vids}


def _index_ready(s: Session, pid: str, vid: str) -> bool:
    version = s.get(PipelineVersion, vid)
    if version is None or version.project_id != pid:
        return False
    snap = pipelines.resolve_snapshot(s, pid, pipelines.parse_spec(version.spec), None)
    return pipelines.find_index(s, pid, snap.id, version.offline_hash) is not None


@jobs.handler("learning.compare")
def compare_job(ctx: jobs.JobContext) -> None:
    # 선행 색인 완료는 명시적 의존성으로 보장한다. 실패 시 평가 접수 전에 중단한다.
    with ctx.db.session() as s:
        for jid in ctx.params.get("index_job_ids", []):
            dependency = s.get(Job, jid)
            fine = ("succeeded", "failed", "cancelled") if ctx.params.get("skip_failed") else ("succeeded",)
            if dependency is None or dependency.project_id != ctx.project_id or dependency.status not in fine:
                raise DomainError("INDEX_PREPARATION_FAILED", "선행 색인 작업에 실패했어요 — 새 비교 실험을 시작하세요")
    revision = ctx.params.get("embedding_revision")
    if revision and pipelines.local_embedding_revision() != revision:
        raise DomainError("MODEL_CHANGED", "승인한 임베딩 모델 리비전이 변경됐어요", status_code=409)
    eid = ctx.params["experiment_id"]
    for vid in ctx.items(ctx.params["version_ids"]):
        with ctx.db.session() as s:
            final_test.lock(s)
            e = experiments.get(s, ctx.project_id, eid)
            if e.limits.get("cycle_root_id"):
                root = s.get(Job, e.limits["cycle_root_id"])
                if root is None or root.params.get("cycle", {}).get("status") != "running":
                    raise jobs.Cancelled()
            research = e.limits.get("research_run_id")
            if research:
                run = s.get(ResearchRunRow, research)
                if run is None or run.status != "running":
                    raise jobs.Cancelled()
            approval = e.limits.get("auto_approval") or {}
            for provider_id, approved in ctx.params.get("approved_providers", {}).items():
                if budget.provider(s, provider_id).model_dump(mode="json") != approved:
                    raise DomainError("PROVIDER_CHANGED", "비교 승인 이후 제공자 설정이 변경됐어요", status_code=409)
            if not any(c.version_id == vid for c in experiments.candidates_of(s, eid)):
                if ctx.params.get("skip_failed") and not _index_ready(s, ctx.project_id, vid):
                    continue
                experiments.add_candidate(
                    s, ctx.project_id, eid, vid, confirm_cost=bool(approval.get("paid")), automatic=True
                )


def improvement_preview(
    s: Session, pid: str, eid: str, strategy: str = "parameter", max_cost: float = 0
) -> dict[str, Any]:
    if not math.isfinite(max_cost) or max_cost < 0:
        raise DomainError("VALIDATION_ERROR", "총 예상 비용 한도를 확인하세요", status_code=422)
    ev = evaluations.get_evaluation(s, pid, eid)
    d = datasets.get_dataset(s, pid, ev.dataset_id)
    if (
        ev.split != "dev"
        or not d.frozen
        or not ev.ended_at
        or ev.preflight.get("conditions", {}).get("external")
        or len(evaluations.results_of(s, eid)) != len(ev.case_ids)
    ):
        raise DomainError("IMPROVEMENT_UNSUPPORTED", "잠긴 내부 DEV 평가 완료 후 실행하세요", status_code=422)
    v = s.get(PipelineVersion, ev.target)
    if v is None or not _local_only(v.spec) or not ev.snapshot_id:
        raise DomainError("IMPROVEMENT_UNSUPPORTED", "로컬 구성 버전이 필요해요", status_code=422)
    rows = evaluations.results_of(s, eid)
    advice = diagnostic_planner.route(
        [evaluations.case_result_out(row) for row in rows],
        list(ev.metrics),
        ev.mode,
        {n["type"] for n in v.spec["nodes"]},
    )
    if strategy == "auto":
        if advice["status"] != "candidate":
            raise DomainError("IMPROVEMENT_REVIEW_REQUIRED", advice["reason"], status_code=422, details=advice)
        for candidate_strategy in advice["strategies"]:
            try:
                plan = improvement_preview(s, pid, eid, candidate_strategy, max_cost)
            except DomainError as exc:
                if exc.code not in ("IMPROVEMENT_UNSUPPORTED", "MODEL_UNAVAILABLE"):
                    raise
                continue
            if candidate_strategy == "parameter":
                node = next((n for n in v.spec["nodes"] if n["id"] == plan["node"]), None)
                if node is None or node["type"].startswith("answer.") == bool(advice["evidence"].get("search")):
                    continue
                if (
                    advice["evidence"].get("evidence_input")
                    and not advice["evidence"].get("search")
                    and plan["parameter"] != "evidence_k"
                ):
                    continue
            plan.pop("plan_hash", None)
            return _with_plan_hash({**plan, "requested_strategy": "auto", "diagnostic_advice": advice})
        raise DomainError(
            "IMPROVEMENT_UNSUPPORTED", "진단에 맞는 실행 가능한 후보가 없어요", status_code=422, details=advice
        )
    causes = {r.confirmed_cause or r.cause for r in rows}
    judge = ev.preflight.get("conditions", {}).get("judge") if "faithfulness_judge" in ev.metrics else None
    approved_providers = _answer_providers(s, pid, v.spec, allow_paid=max_cost > 0) if ev.mode == "answer" else {}
    answer_problem = ev.mode == "answer" and (
        bool(causes.intersection({"abstain_wrong", "generation_error"}))
        or any(
            r.values.get(m, {}).get("value") is not None and r.values[m]["value"] < 1
            for r in rows
            for m in ("answer_exact_match", "answer_char_f1", "abstention_accuracy")
        )
    )
    if strategy not in ("parameter", "architecture", "embedding", "chunking", "prompt"):
        raise DomainError("VALIDATION_ERROR", "지원하지 않는 개선 전략이에요", status_code=422)
    if strategy == "prompt":
        if ev.mode != "answer":
            raise DomainError("IMPROVEMENT_UNSUPPORTED", "답변 평가에서만 프롬프트를 비교해요", status_code=422)
        candidates = [{"label": "기존 구성", "spec": v.spec}]
        node = next((n for n in v.spec["nodes"] if n["type"] == "answer.llm"), None)
        if node is None:
            raise DomainError("IMPROVEMENT_UNSUPPORTED", "LLM 답변 노드가 필요해요", status_code=422)
        current = node["params"].get("prompt_profile", "legacy")
        raw = copy.deepcopy(v.spec)
        target = next(n for n in raw["nodes"] if n["id"] == node["id"])
        target["params"]["prompt_profile"] = "grounded" if current == "legacy" else "legacy"
        candidates.append({"label": f"프롬프트 {target['params']['prompt_profile']}", "spec": raw})
        plan = {
            "evaluation_id": eid,
            "source_version_id": v.id,
            "dataset_id": d.id,
            "snapshot_id": ev.snapshot_id,
            "k": ev.k,
            "mode": ev.mode,
            "metrics": ev.metrics,
            "limits": ev.limits,
            "node": node["id"],
            "parameter": "prompt_profile",
            "strategy": strategy,
            "reason": "동일 검색 구성 및 모델에서 프롬프트만 비교",
            "approved_providers": approved_providers,
            "candidates": candidates,
        }
        return _approved_plan(s, pid, plan, max_cost, judge, len(ev.case_ids))
    if strategy != "parameter":
        candidates = [{"label": "기존 구성", "spec": v.spec}]
        chunk_configs: list[dict[str, Any]] = []
        snap = snapshots.get_snapshot(s, pid, ev.snapshot_id)
        source_hashes: dict[str, str] = {}
        if strategy == "architecture":
            candidates.extend(improvement_graph.variants(v.spec, ev.k))
        elif strategy == "embedding":
            if pipelines.local_embedding_revision() is None:
                raise DomainError("MODEL_UNAVAILABLE", "모델 라이브러리에서 E5 모델을 먼저 설치하세요", status_code=422)
            for node in v.spec["nodes"]:
                if node["type"] != "index.dense":
                    continue
                raw = copy.deepcopy(v.spec)
                changed = next(n for n in raw["nodes"] if n["id"] == node["id"])
                current = node["params"].get("embedder", "onnx.e5_small_q8")
                changed["params"]["embedder"] = "hash" if current == "onnx.e5_small_q8" else "onnx.e5_small_q8"
                candidates.append({"label": f"{node['id']} → {changed['params']['embedder']}", "spec": raw})
                break
        else:
            cfg = ChunkConfig(**snap.chunk_config)
            chunk_configs = [snap.chunk_config]
            for rid in snap.revision_ids:
                rev = s.get(DocumentRevision, rid)
                if rev is None or not rev.text_hash or rev.parse_status != "parsed":
                    raise DomainError("SOURCE_NOT_READY", "원문 파싱 및 해시 확인이 필요해요", status_code=409)
                source_hashes[rid] = rev.text_hash
            for size in sorted({max(50, round(cfg.max_chars * 0.75)), round(cfg.max_chars * 1.25)}):
                if size == cfg.max_chars or cfg.overlap_chars > size // 2:
                    continue
                config = {**snap.chunk_config, "max_chars": size}
                chunk_configs.append(config)
                candidates.append({"label": f"청크 최대 {size}자", "spec": v.spec})
        if len(candidates) < 2:
            raise DomainError("IMPROVEMENT_UNSUPPORTED", "비교할 수 있는 구성 후보가 없어요", status_code=422)
        plan = {
            "evaluation_id": eid,
            "source_version_id": v.id,
            "dataset_id": d.id,
            "snapshot_id": ev.snapshot_id,
            "k": ev.k,
            "mode": ev.mode,
            "metrics": ev.metrics,
            "limits": ev.limits,
            "node": "RAG",
            "parameter": strategy,
            "strategy": strategy,
            "approved_providers": approved_providers,
            "embedding_revision": pipelines.local_embedding_revision(),
            "revision_ids": snap.revision_ids,
            "source_hashes": source_hashes,
            "snapshot_hash": snap.content_hash,
            "chunk_configs": chunk_configs,
            "reason": "동일 DEV에서 구성 가설 비교",
            "candidates": candidates,
        }
        return _approved_plan(s, pid, plan, max_cost, judge, len(ev.case_ids))
    choices: list[tuple[dict[str, Any], tuple[str, ...]]] = []
    evidence_first = bool(advice["evidence"].get("evidence_input") and not advice["evidence"].get("search"))
    if evidence_first:
        choices.extend((n, ("evidence_k",)) for n in v.spec["nodes"] if n["type"].startswith("answer."))
    elif answer_problem:
        choices.extend(
            (n, ("min_overlap", "evidence_k", "max_sentences"))
            for n in v.spec["nodes"]
            if n["type"] == "answer.extractive"
        )
    if answer_problem and not evidence_first:
        choices.extend(
            (n, ("evidence_k", "max_tokens", "temperature")) for n in v.spec["nodes"] if n["type"] == "answer.llm"
        )
    if causes.intersection({"retrieval_miss", "rerank_drop", "rank_low"}):
        choices.extend(
            (n, ("top",) if n["type"].startswith(("rerank.", "fuse.")) else ("k",))
            for n in v.spec["nodes"]
            if n["type"].startswith(("retrieve.", "rerank.", "fuse."))
        )
    # 실제 DEV 실패 수와 후보 손실 단계에 맞춰 검증할 설정의 우선순위를 정한다.
    priorities = evaluations.diagnostic_priorities(rows)
    counts = {item["cause"]: item["count"] for item in priorities}
    stage_counts: dict[str, int] = {}
    for row in rows:
        for stage in {v["lost_at"] for v in row.diagnosis.get("verdicts", []) if v.get("lost_at")}:
            nid = stage.split(":", 1)[0]
            stage_counts[nid] = stage_counts.get(nid, 0) + 1

    def priority(choice: tuple[dict[str, Any], tuple[str, ...]]) -> tuple[int, int]:
        node, _ = choice
        kind = node["type"]
        if kind.startswith("answer."):
            count = counts.get("generation_error", 0) + counts.get("abstain_wrong", 0)
        elif kind.startswith("rerank."):
            count = counts.get("rerank_drop", 0) + counts.get("rank_low", 0)
        elif kind.startswith("fuse."):
            count = counts.get("rank_low", 0)
        else:
            count = counts.get("retrieval_miss", 0) + counts.get("rank_low", 0)
        return (-stage_counts.get(node["id"], 0), -count)

    choices.sort(key=priority)
    for node, parameters in choices:
        for param in parameters:
            try:
                variants = parameter_variants(v.spec, node["id"], param, allow_answer=ev.mode == "answer")
            except DomainError:
                continue
            current = node["params"].get(param, REGISTRY[node["type"]].schema()["properties"][param].get("default"))
            candidates = [{"label": "기존 구성", "spec": v.spec}]
            for candidate in variants:
                value = next(n for n in candidate["spec"]["nodes"] if n["id"] == node["id"])["params"][param]
                if value != current and (node["type"].startswith("answer.") or value >= ev.k):
                    candidates.append(candidate)
            if len(candidates) < 2:
                continue
            plan = {
                "evaluation_id": eid,
                "source_version_id": v.id,
                "dataset_id": d.id,
                "snapshot_id": ev.snapshot_id,
                "k": ev.k,
                "mode": ev.mode,
                "metrics": ev.metrics,
                "limits": ev.limits,
                "node": node["id"],
                "parameter": param,
                "current": current,
                "approved_providers": approved_providers,
                "strategy": strategy,
                "reason": (
                    "생성 입력에 누락된 근거 수 비교"
                    if evidence_first and param == "evidence_k"
                    else "답변 구성 가설"
                    if node["type"].startswith("answer.")
                    else "검색 후보 가설"
                ),
                "diagnostic_evidence": {"affected_stage_cases": stage_counts.get(node["id"], 0), "causes": counts},
                "candidates": candidates,
            }
            return _approved_plan(s, pid, plan, max_cost, judge, len(ev.case_ids))
    raise DomainError("IMPROVEMENT_UNSUPPORTED", "비교할 수 있는 숫자 설정이 없어요", status_code=422)


def _approved_plan(
    s: Session, pid: str, plan: dict[str, Any], max_cost: float, judge: dict[str, Any] | None, count: int
) -> dict[str, Any]:
    providers: dict[str, Any] = {}
    prices: dict[str, Any] = {}
    estimates: list[float] = []
    for candidate in plan["candidates"]:
        calls = []
        if plan["mode"] == "answer":
            for node in candidate["spec"]["nodes"]:
                if node["type"] == "answer.llm":
                    p = REGISTRY[node["type"]].params.model_validate(node["params"])
                    calls.append(p.model_dump())
            if judge:
                calls.append(judge)
        estimate = 0.0
        for call in calls:
            provider = budget.provider(s, call["provider_id"])
            providers[provider.id] = provider.model_dump(mode="json")
            if provider.paid and max_cost <= 0:
                raise DomainError("EXPERIMENT_COST_REQUIRED", "유료 비교 비용 한도를 입력하세요", status_code=422)
            info = budget.gate(s, pid, provider, call["model"], "x" * 3000, call["max_tokens"], True)
            if provider.paid:
                price = budget.price_of(s, provider, call["model"])
                assert price is not None
                prices[f"{provider.id}:{call['model']}"] = price.model_dump(mode="json")
                estimate += float(info["estimate"]) * count
        estimates.append(round(estimate, 2))
    paid = bool(prices)
    per_candidate = max_cost / len(estimates) if paid else plan["limits"].get("max_cost")
    total = round(sum(estimates), 2)
    if paid and (max(estimates) > float(per_candidate) or max_cost > budget.remaining_budget(s, pid)):
        raise DomainError(
            "EXPERIMENT_COST_LIMIT",
            "후보별 예상 비용 또는 전체 한도가 남은 예산을 넘어요",
            status_code=402,
            details={"estimates": estimates, "total_estimate": total, "per_candidate": per_candidate},
        )
    plan["approval"] = {
        "paid": paid,
        "providers": providers,
        "prices": prices,
        "judge": judge,
        "max_total": max_cost if paid else None,
        "per_candidate": per_candidate,
        "estimates": estimates,
        "total_estimate": total,
        "case_count": count,
    }
    if paid:
        plan["limits"] = {**plan["limits"], "max_cost": per_candidate}
    return _with_plan_hash(plan)


def _with_plan_hash(plan: dict[str, Any]) -> dict[str, Any]:
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {**plan, "plan_hash": digest}


def improvement_submit(
    s: Session,
    pid: str,
    eid: str,
    plan_hash: str,
    strategy: str = "parameter",
    max_cost: float = 0,
    confirm_paid: bool = False,
) -> dict[str, Any]:
    final_test.lock(s)
    plan = improvement_preview(s, pid, eid, strategy, max_cost)
    if plan_hash != plan["plan_hash"]:
        raise DomainError("CONDITION_MISMATCH", "개선 계획이 변경됐어요. 다시 확인하세요", status_code=409)
    if plan["approval"]["paid"] and not confirm_paid:
        raise DomainError("COST_CONFIRM_REQUIRED", "외부 전송 및 전체 비용을 승인하세요", status_code=409)
    if plan["approval"]["paid"]:
        for j in s.scalars(select(Job).where(Job.project_id == pid)):
            if j.params.get("approved_plan_hash") == plan_hash:
                return {"experiment_id": j.params["experiment_id"], "job_id": j.id}
    if plan["strategy"] == "chunking":
        return _submit_chunk_compare(s, pid, plan)
    return prepare_experiment(
        s,
        pid,
        plan["dataset_id"],
        "dev",
        plan["snapshot_id"],
        plan["candidates"],
        "실패 진단 기반 구성 비교",
        k=plan["k"],
        primary_metric=next(
            (m for m in ("answer_char_f1", "answer_exact_match", "ndcg", "recall") if m in plan["metrics"]),
            plan["metrics"][0],
        ),
        metrics=plan["metrics"],
        limits=plan["limits"],
        mode=plan["mode"],
        approval=plan["approval"],
        approved_plan_hash=plan["plan_hash"],
        source_version_id=plan["source_version_id"],
    )


def _submit_chunk_compare(s: Session, pid: str, plan: dict[str, Any]) -> dict[str, Any]:
    e = experiments.create(
        s,
        pid,
        {
            "name": "동일 원문 청킹 크기 비교",
            "dataset_id": plan["dataset_id"],
            "split": "dev",
            "snapshot_id": plan["snapshot_id"],
            "mode": plan["mode"],
            "k": plan["k"],
            "metrics": plan["metrics"],
            "limits": plan["limits"],
        },
    )
    job_ids = [
        snapshots.request_snapshot(s, pid, cfg, plan["revision_ids"], experimental=True)
        for cfg in plan["chunk_configs"][1:]
    ]
    job = jobs.submit(
        s,
        pid,
        "learning.chunk_compare",
        {
            "experiment_id": e.id,
            "plan": plan,
            "snapshot_jobs": job_ids,
            "approved_plan_hash": plan["plan_hash"],
        },
    )
    return {"experiment_id": e.id, "job_id": job.id}


@jobs.handler("learning.chunk_compare")
def chunk_compare_job(ctx: jobs.JobContext) -> None:
    plan = ctx.params["plan"]
    if ctx.files is None:
        raise DomainError("STORAGE_REQUIRED", "자료 저장소가 필요해요", status_code=409)
    with ctx.db.session() as s:
        ids = [plan["snapshot_id"]]
        for jid in ctx.params["snapshot_jobs"]:
            j = s.get(Job, jid)
            snap = s.scalars(select(Snapshot).where(Snapshot.job_id == jid)).first()
            if (
                j is None
                or j.status != "succeeded"
                or snap is None
                or snap.project_id != ctx.project_id
                or sorted(snap.revision_ids) != sorted(plan["revision_ids"])
                or snap.excluded
            ):
                raise DomainError("CONDITION_MISMATCH", "청킹 후보의 원문 범위가 달라 비교를 중단해요", status_code=409)
            ids.append(snap.id)
        baseline = snapshots.get_snapshot(s, ctx.project_id, plan["snapshot_id"])
        if baseline.content_hash != plan["snapshot_hash"]:
            raise DomainError("CONDITION_MISMATCH", "원본 스냅샷이 변경됐어요", status_code=409)
        # 현재 파싱 원문 및 모든 후보의 실제 오프셋을 확인한다.
        for rid, expected in plan["source_hashes"].items():
            text = read_text(ctx.files, ctx.project_id, rid)
            if similarity.text_hash(text) != expected:
                raise DomainError("CONDITION_MISMATCH", "파싱 원문이 변경됐어요", status_code=409)
            for sid in ids:
                snap = snapshots.get_snapshot(s, ctx.project_id, sid)
                rows = s.scalars(
                    select(Chunk).where(Chunk.revision_id == rid, Chunk.config_hash == snap.chunk_config_hash)
                )
                if any(text[c.char_start : c.char_end] != c.text for c in rows):
                    raise DomainError("CONDITION_MISMATCH", "청크와 원문 위치가 달라요", status_code=409)
        if plan["embedding_revision"] and pipelines.local_embedding_revision() != plan["embedding_revision"]:
            raise DomainError("MODEL_CHANGED", "승인한 임베딩 모델 리비전이 변경됐어요", status_code=409)
        if plan["mode"] == "answer" and (
            _answer_providers(s, ctx.project_id, plan["candidates"][0]["spec"], allow_paid=plan["approval"]["paid"])
            != plan["approved_providers"]
        ):
            raise DomainError("PROVIDER_CHANGED", "승인한 제공자가 변경됐어요", status_code=409)
        prepare_experiment(
            s,
            ctx.project_id,
            plan["dataset_id"],
            "dev",
            plan["snapshot_id"],
            plan["candidates"],
            "동일 원문 청킹 크기 비교",
            k=plan["k"],
            metrics=plan["metrics"],
            limits=plan["limits"],
            mode=plan["mode"],
            experiment_id=ctx.params["experiment_id"],
            snapshot_variants=ids,
            approval=plan["approval"],
            approved_plan_hash=plan["plan_hash"],
            source_version_id=plan["source_version_id"],
        )
