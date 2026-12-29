"""P16 검색 최적화: 격자+가지치기 및 Optuna TPE. 자식 Job 대기 없음."""

from __future__ import annotations

import copy
import hashlib
import itertools
import json
import math
import random
import time
from collections.abc import Collection
from typing import Any

import optuna
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..domain.schemas import Locator, MetricResult, MetricValue, PipelineSpec
from ..domain.step09 import OptimizationInput
from ..errors import DomainError, NotFoundError
from ..runtime import engine, llm, stats
from ..runtime import metrics as M
from ..runtime.nodes import validate_spec
from ..storage.models_data import EvalCaseRow, IndexRow, Job, OptimizationRow, PipelineVersion
from . import datasets, evaluations, final_test, jobs, pipelines, snapshots
from .projects import get_project

SPACE = {
    "index.bm25": {"k1", "b"},
    "retrieve.bm25": {"k"},
    "retrieve.dense": {"k"},
    "retrieve.sparse": {"k"},
    "fuse.rrf": {"k", "top", "dense_weight"},
    "query.expand": {"max_queries"},
    "rerank.lexical": {"top"},
    "expand.parent": {"window"},
}


def _blocked(message: str, code: str = "OPT_INVALID") -> DomainError:
    return DomainError(code, message, status_code=409)


def prepare(s: Session, pid: str, body: OptimizationInput) -> dict[str, Any]:
    get_project(s, pid)
    ds = datasets.get_dataset(s, pid, body.dataset_id)
    if not ds.frozen:
        raise _blocked("잠긴 평가셋의 dev split만 탐색할 수 있어요")
    cases = [c for c in datasets.cases_of(s, ds.id) if c.review_status == "reviewed" and c.split == "dev"]
    if not cases or not any(c.answerable and c.gold_locators for c in cases):
        raise _blocked("평가 가능한 dev 문항이 필요해요")
    hashes = final_test.hashes(cases)
    if final_test.used_question_hashes(s, pid, hashes):
        raise _blocked("최종 평가에 사용한 질문은 탐색할 수 없어요", "FINAL_TEST_USED")
    v = s.get(PipelineVersion, body.version_id)
    if v is None or v.project_id != pid:
        raise NotFoundError("구성 버전")
    spec = pipelines.parse_spec(v.spec)
    if any(n.type == "rerank.cross" for n in spec.nodes) and (s.info.get("remote") or not pipelines.cross_ready(spec)):
        raise _blocked("로컬 모델 라이브러리에서 Cross-Encoder를 설치하세요", "CROSS_ENCODER_UNAVAILABLE")
    snap = pipelines.resolve_snapshot(s, pid, spec, None)
    index = pipelines.find_index(s, pid, snap.id, spec.config_hash("offline"))
    if index is None:
        raise _blocked("먼저 기준 구성의 색인을 구축하세요", "INDEX_REQUIRED")
    by_id = {n.id: n for n in spec.nodes}
    seen: set[tuple[str, str]] = set()
    for var in body.space:
        key = (var.node_id, var.parameter)
        n = by_id.get(var.node_id)
        if key in seen or n is None or var.parameter not in SPACE.get(n.type, set()):
            raise _blocked("검색 레인의 허용된 정수 파라미터만 중복 없이 탐색해요")
        fractional = n.type == "index.bm25" or (n.type == "fuse.rrf" and var.parameter == "dense_weight")
        if not fractional and any(not isinstance(x, int) for x in var.values):
            raise _blocked("온라인 검색 파라미터는 정수만 사용할 수 있어요")
        if len(set(var.values)) != len(var.values):
            raise _blocked("탐색 값이 중복됐어요")
        seen.add(key)
    count = math.prod(len(v.values) for v in body.space)
    if count > body.max_candidates:
        raise _blocked(f"후보 {count}개가 설정한 후보 한도를 넘어요", "CANDIDATE_LIMIT")
    candidates = []
    unique: set[str] = set()
    for values in itertools.product(*(v.values for v in body.space)):
        raw = copy.deepcopy(v.spec)
        changes = []
        for var, value in zip(body.space, values, strict=True):
            node = next(n for n in raw["nodes"] if n["id"] == var.node_id)
            node["params"][var.parameter] = value
            changes.append({"node_id": var.node_id, "parameter": var.parameter, "value": value})
        candidate = pipelines.parse_spec(raw)
        if validate_spec(candidate):
            raise _blocked("유효하지 않은 후보가 포함돼 있어요")
        key = candidate.config_hash()
        if key not in unique:
            candidates.append(
                {
                    "id": key,
                    "spec": raw,
                    "changes": changes,
                    "cases": [],
                    "state": "pending",
                    "offline_hash": candidate.config_hash("offline"),
                }
            )
            unique.add(key)
    # 먼저 평가 가능한 문항을 포함하는 동일 부분집합에서 선별한다.
    case_ids = [c.id for c in cases]
    rng = random.Random(body.seed)
    rng.shuffle(case_ids)
    eligible = {c.id for c in cases if c.answerable and c.gold_locators}
    first = next(cid for cid in case_ids if cid in eligible)
    case_ids.remove(first)
    case_ids.insert(0, first)
    warmup = max(1, (len(case_ids) + 1) // 2)
    survivors = max(1, (len(candidates) + 1) // 2)
    grid_runs = len(candidates) * warmup + survivors * (len(case_ids) - warmup)
    # 두 전략의 동일 비교 상한. TPE는 완전한 dev 평가 단위로만 후보를 학습한다.
    trial_limit = min(len(candidates), max(1, grid_runs // len(case_ids)))
    baseline_runs = len(case_ids)
    planned = baseline_runs + (trial_limit * len(case_ids) if body.strategy == "bayesian" else grid_runs)
    return {
        "input": body.model_dump(mode="json"),
        "dataset_version": ds.version,
        "metric_def_version": M.METRIC_DEF_VERSION,
        "snapshot_id": snap.id,
        "index_id": index.id,
        "source_revisions": sorted(snapshots.current_revisions(s, pid)),
        "case_ids": case_ids,
        "conversation": evaluations.conversation_context(cases),
        "question_hashes": sorted(hashes),
        "candidates": [
            {
                "id": "reference:" + spec.config_hash(),
                "spec": copy.deepcopy(v.spec),
                "changes": [],
                "cases": [],
                "state": "pending",
                "offline_hash": spec.config_hash("offline"),
                "reference": True,
            },
            *candidates,
        ],
        "baseline_runs": baseline_runs,
        "warmup": warmup,
        "survivors": survivors,
        "planned_case_runs": planned,
        "comparison_case_cap": min(baseline_runs + grid_runs, body.max_case_runs),
        "trial_limit": trial_limit,
        "reindex_candidates": sum(c["offline_hash"] != spec.config_hash("offline") for c in candidates),
        "estimated_seconds": round(planned * evaluations.DEFAULT_SECONDS_PER_CASE, 1),
        "estimated_cost": 0,
    }


def preview(s: Session, pid: str, body: OptimizationInput) -> dict[str, Any]:
    p = prepare(s, pid, body)
    return {
        "candidates": len(p["candidates"]) - 1,
        "baseline_runs": p["baseline_runs"],
        "dev_cases": len(p["case_ids"]),
        "screen_cases": p["warmup"],
        "survivors": p["survivors"],
        "planned_case_runs": p["planned_case_runs"],
        "estimated_seconds": p["estimated_seconds"],
        "estimated_cost": 0,
        "budget_may_stop": p["planned_case_runs"] > body.max_case_runs,
        "strategy": body.strategy,
        "comparison_case_cap": p["comparison_case_cap"],
        "trial_limit": p["trial_limit"],
        "reindex_candidates": p["reindex_candidates"],
    }


def submit(s: Session, pid: str, body: OptimizationInput) -> OptimizationRow:
    final_test.lock(s)
    p = prepare(s, pid, body)
    rows = p.pop("candidates")
    row = OptimizationRow(id=jobs.new_id("opt"), project_id=pid, config=p, results=rows)
    s.add(row)
    s.flush()
    row.job_id = jobs.submit(s, pid, "optimization.run", {"optimization_id": row.id}).id
    return row


def get(s: Session, pid: str, oid: str) -> OptimizationRow:
    row = s.get(OptimizationRow, oid)
    if row is None or row.project_id != pid:
        raise NotFoundError("최적화")
    return row


def _metrics(candidate: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    body = cfg["input"]
    rows = candidate["cases"]
    values = [MetricValue.model_validate(c["metric"]) for c in rows]
    metric = MetricResult.aggregate(body["metric"], values, k=body["k"])
    latency = M.percentile([c["latency_ms"] for c in rows], 0.95)
    return {"metric": metric.model_dump(mode="json"), "p95_ms": latency, "executed": len(rows)}


def regression_guard(reference: dict | None, candidate: dict, case_ids: list[str]) -> dict[str, Any]:
    """Compare identical reviewed dev cases; missing baseline never authorizes activation."""
    expected = set(case_ids)
    a = reference["cases"] if reference else []
    b = candidate["cases"]
    old = {c["case_id"]: MetricValue.model_validate(c["metric"]) for c in a}
    new = {c["case_id"]: MetricValue.model_validate(c["metric"]) for c in b}
    complete = (
        reference is not None
        and reference["state"] == "complete"
        and candidate["state"] == "complete"
        and bool(expected)
        and len(expected) == len(case_ids) == len(a) == len(b)
        and old.keys() == new.keys() == expected
    )
    worse = []
    invalid = []
    if complete:
        for cid in case_ids:
            x, y = old[cid], new[cid]
            if x.status == "failed" or y.status == "failed" or x.status != y.status:
                invalid.append(cid)
            elif x.value is not None and y.value is not None:
                if not (math.isfinite(x.value) and math.isfinite(y.value) and 0 <= x.value <= 1 and 0 <= y.value <= 1):
                    invalid.append(cid)
                elif y.value < x.value - 1e-12:
                    worse.append(cid)
    return {
        "complete": complete,
        "worsened_ids": worse,
        "invalid_ids": invalid,
        "passed": complete and not worse and not invalid,
    }


def summary(s: Session, row: OptimizationRow) -> dict[str, Any]:
    job = s.get(Job, row.job_id) if row.job_id else None
    body = row.config["input"]
    total = len(row.config["case_ids"])
    points: dict[str, dict[str, float]] = {}
    candidates = []
    reference = next((c for c in row.results if c.get("reference")), None)
    baseline = _metrics(reference, row.config) if reference is not None else None
    for c in row.results:
        if c.get("reference"):
            continue
        data = _metrics(c, row.config)
        guard = regression_guard(reference, c, row.config["case_ids"])
        value = data["metric"]["value"]
        latency = data["p95_ms"]
        complete = c["state"] == "complete" and data["executed"] == total
        feasible = (
            complete
            and guard["passed"]
            and value is not None
            and latency is not None
            and data["metric"]["scored"] > 0
            and data["metric"]["failed"] == 0
            and value >= body["min_quality"]
            and latency <= body["max_p95_ms"]
        )
        if feasible and value is not None and latency is not None:
            points[c["id"]] = {"quality": float(value), "latency": float(latency)}
        candidates.append(
            {
                "id": c["id"],
                "changes": c["changes"],
                "state": c["state"],
                "trial": c.get("trial"),
                "index_id": c.get("index_id"),
                "build_ms": c.get("build_ms"),
                **data,
                "feasible": feasible,
                "regression": guard,
            }
        )
    pareto = stats.pareto_front(points, maximize=["quality"], minimize=["latency"])
    recommended = None
    if job and job.status == "succeeded" and pareto:
        recommended = min(pareto, key=lambda key: (-points[key]["quality"], points[key]["latency"], key))
    # 비교에는 입력 외에도 실제 실행에 고정한 자료·색인·문항·지표 버전이 필요하다.
    comparison = {
        "input": {k: v for k, v in body.items() if k != "strategy"},
        "dataset_version": row.config["dataset_version"],
        "snapshot_id": row.config["snapshot_id"],
        "index_id": row.config["index_id"],
        "case_ids": row.config["case_ids"],
        "conversation": row.config.get("conversation", {}),
        "metric_def_version": row.config.get("metric_def_version"),
        "case_cap": row.config.get("comparison_case_cap", body["max_case_runs"]),
        "baseline_runs": row.config.get("baseline_runs", 0),
    }
    comparison_key = (
        hashlib.sha256(json.dumps(comparison, sort_keys=True).encode()).hexdigest()
        if comparison["metric_def_version"]
        else None
    )
    return {
        "id": row.id,
        "comparison_key": comparison_key,
        "job_id": row.job_id,
        "status": job.status if job else "unknown",
        "error": job.error if job else None,
        "conditions": body,
        "dev_cases": total,
        "planned_case_runs": row.config["planned_case_runs"],
        "comparison_case_cap": row.config.get("comparison_case_cap", body["max_case_runs"]),
        "executed_case_runs": sum(len(c["cases"]) for c in row.results),
        "baseline": baseline,
        "candidates": candidates,
        "pareto": pareto,
        "recommended": recommended,
        "applied_version_id": row.applied_version_id,
        "created_at": row.created_at,
    }


def _save(ctx: jobs.JobContext, oid: str, candidates: list[dict[str, Any]], used: int) -> None:
    with ctx.db.session() as s:
        row = get(s, ctx.project_id, oid)
        row.results = copy.deepcopy(candidates)
        s.execute(update(Job).where(Job.id == ctx.job_id).values(progress_done=used, heartbeat_at=jobs.now()))


@jobs.handler("optimization.run")
def run(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise _blocked("파일 저장소가 연결되지 않았어요")
    start = time.monotonic()
    oid = ctx.params["optimization_id"]
    with ctx.db.session() as s:
        row = get(s, ctx.project_id, oid)
        if row.job_id != ctx.job_id:
            raise _blocked("최적화는 새 실행으로만 시작하세요")
        cfg = copy.deepcopy(row.config)
        all_results = copy.deepcopy(row.results)
        reference = next((c for c in all_results if c.get("reference")), None)
        if reference is None:
            raise _blocked("기준 비교가 없는 이전 탐색은 새로 실행하세요", "BASELINE_REQUIRED")
        candidates = [c for c in all_results if not c.get("reference")]
        index = s.get(IndexRow, cfg["index_id"])
        if index is None or index.project_id != ctx.project_id or index.status != "ready":
            raise _blocked("고정 색인을 읽을 수 없어요", "INDEX_REQUIRED")
        art = pipelines.load_artifacts(files, index)
        base_spec = pipelines.parse_spec(index.offline_spec)
        s.execute(update(Job).where(Job.id == ctx.job_id).values(progress_total=cfg["planned_case_runs"]))
    body = cfg["input"]
    deadline = start + body["max_seconds"]
    used = 0

    def check_limit() -> None:
        with ctx.db.session() as s:
            if s.scalar(select(Job.cancel_requested).where(Job.id == ctx.job_id)):
                raise jobs.Cancelled()
        if used >= cfg.get("comparison_case_cap", body["max_case_runs"]) or time.monotonic() >= deadline:
            raise jobs.PolicyStopped(_blocked("탐색 실행 한도에 도달했어요", "OPT_LIMIT"), completed=used > 0)

    def candidate_artifacts(c: dict[str, Any], spec: PipelineSpec) -> engine.Artifacts:
        check_limit()
        offline_hash = spec.config_hash("offline")
        if offline_hash == art.offline_hash:
            c["index_id"] = cfg["index_id"]
            return art
        # 같은 코퍼스에서 변경된 BM25만 재구축하고 다른 색인은 그대로 재사용한다.
        with ctx.db.session() as s:
            ready = pipelines.find_index(s, ctx.project_id, cfg["snapshot_id"], offline_hash)
            if ready is not None:
                c["index_id"] = ready.id
                return pipelines.load_artifacts(files, ready)
        built = engine.Artifacts(
            offline_hash=offline_hash,
            bm25=dict(art.bm25),
            dense=dict(art.dense),
            sparse=dict(art.sparse),
            corpus=dict(art.corpus),
        )
        old = {n.id: n for n in base_spec.nodes}
        t0 = time.monotonic()
        for node in spec.nodes:
            if node.id in spec.lanes.offline and node != old[node.id]:
                check_limit()
                if node.type != "index.bm25":
                    raise _blocked("BM25 이외의 구축 파라미터는 변경할 수 없어요")
                engine.build_node(spec, node.id, built, pipelines.embedder_factory)
        check_limit()
        index_id = jobs.new_id("idx")
        models = pipelines.save_artifacts(files, ctx.project_id, index_id, built)
        with ctx.db.session() as s:
            s.add(
                IndexRow(
                    id=index_id,
                    project_id=ctx.project_id,
                    snapshot_id=cfg["snapshot_id"],
                    offline_hash=offline_hash,
                    offline_spec=c["spec"],
                    status="ready",
                    models=models,
                    chunk_count=len(built.corpus),
                    job_id=ctx.job_id,
                )
            )
        c["index_id"] = index_id
        c["build_ms"] = (time.monotonic() - t0) * 1000
        return built

    def execute(c: dict[str, Any], ids: list[str]) -> None:
        nonlocal used
        if not ids:
            return
        spec = pipelines.parse_spec(c["spec"])
        candidate_art = candidate_artifacts(c, spec)
        check_limit()
        for cid in ids:
            with ctx.db.session() as s:
                if s.scalar(select(Job.cancel_requested).where(Job.id == ctx.job_id)):
                    raise jobs.Cancelled()
                if used >= cfg.get("comparison_case_cap", body["max_case_runs"]) or time.monotonic() >= deadline:
                    raise jobs.PolicyStopped(_blocked("탐색 실행 한도에 도달했어요", "OPT_LIMIT"), completed=used > 0)
                case = s.get(EvalCaseRow, cid)
                if case is None or case.project_id != ctx.project_id or case.split != "dev":
                    raise _blocked("고정 dev 문항을 찾을 수 없어요")
                gold = [Locator.model_validate(g) for g in case.gold_locators]
                t0 = time.monotonic()
                case_deadline = min(deadline, t0 + body["timeout_s"])
                error = None
                locs = []
                try:
                    hits, _, _ = engine.run_online(
                        spec,
                        candidate_art,
                        case.question,
                        pipelines.embedder_factory,
                        checkpoint=lambda deadline=case_deadline: llm.check_deadline(deadline),
                        history=cfg.get("conversation", {}).get(cid, {}).get("history", []),
                        cross_encoder=pipelines.cross_factory,
                    )
                    found = evaluations._locators(s, [h.chunk_id for h in hits])
                    locs = [found[h.chunk_id] for h in hits if h.chunk_id in found]
                    llm.check_deadline(case_deadline)
                except Exception as exc:  # noqa: BLE001 — 실행한 실패 문항은 0점
                    error = "TIMEOUT" if isinstance(exc, llm.LLMError) else type(exc).__name__
                value = M.case_values(
                    M.CaseInput(cid, case.answerable, gold, locs, failed=error is not None, failure_reason=error),
                    body["k"],
                )[body["metric"]]
            used += 1
            c["cases"].append(
                {"case_id": cid, "metric": value.model_dump(mode="json"), "latency_ms": (time.monotonic() - t0) * 1000}
            )
            c["state"] = "screening"
            _save(ctx, oid, all_results, used)

    execute(reference, cfg["case_ids"])
    reference["state"] = "complete"
    _save(ctx, oid, all_results, used)
    if body["strategy"] == "bayesian":
        # categorical TPE uses the actual parameter values and observed dev scores.
        sampler = optuna.samplers.TPESampler(seed=body["seed"], n_startup_trials=1)
        study = optuna.create_study(direction="maximize", sampler=sampler)
        fields = [f"{v['node_id']}:{v['parameter']}" for v in body["space"]]
        unseen = {tuple(v["value"] for v in c["changes"]): c for c in candidates}
        for i in range(cfg["trial_limit"]):
            # TPE can suggest previously evaluated combinations. Never pay/evaluate twice.
            # After bounded retries, enqueue the first deterministic unseen combination.
            trial = study.ask()
            key = tuple(
                trial.suggest_categorical(name, v["values"]) for name, v in zip(fields, body["space"], strict=True)
            )
            for _ in range(16):
                if key in unseen:
                    break
                study.tell(trial, state=optuna.trial.TrialState.FAIL)
                trial = study.ask()
                key = tuple(
                    trial.suggest_categorical(name, v["values"]) for name, v in zip(fields, body["space"], strict=True)
                )
            if key not in unseen:
                study.tell(trial, state=optuna.trial.TrialState.FAIL)
                key = next(iter(unseen))
                study.enqueue_trial(dict(zip(fields, key, strict=True)))
                trial = study.ask()
                for name, v in zip(fields, body["space"], strict=True):
                    trial.suggest_categorical(name, v["values"])
            c = unseen.pop(key)
            c["trial"] = i + 1
            execute(c, cfg["case_ids"])
            c["state"] = "complete"
            result = _metrics(c, cfg)["metric"]
            if result["value"] is None or result["failed"]:
                study.tell(trial, state=optuna.trial.TrialState.FAIL)
            else:
                study.tell(trial, float(result["value"]))
            _save(ctx, oid, all_results, used)
        for c in unseen.values():
            c["state"] = "not_sampled"
        _save(ctx, oid, all_results, used)
        ctx.event("log", f"Optuna TPE 완료 — 실제 문항 실행 {used}회, 자동 활성화하지 않아요")
        return

    warm = cfg["case_ids"][: cfg["warmup"]]
    rest = cfg["case_ids"][cfg["warmup"] :]
    for c in candidates:
        execute(c, warm)
    ranked = sorted(
        candidates,
        key=lambda c: (
            -(_metrics(c, cfg)["metric"]["value"] or 0.0),
            c["id"],
        ),
    )
    keep = {c["id"] for c in ranked[: cfg["survivors"]]}
    for c in candidates:
        c["state"] = "selected" if c["id"] in keep else "pruned"
    _save(ctx, oid, all_results, used)
    for c in ranked[: cfg["survivors"]]:
        execute(c, rest)
        c["state"] = "complete"
        _save(ctx, oid, all_results, used)
    ctx.event("log", f"dev 탐색 완료 — 실제 문항 실행 {used}회, 자동 활성화하지 않아요")


def apply(
    s: Session, pid: str, oid: str, candidate_id: str, confirm: bool, accept: Collection[str] = ()
) -> PipelineVersion:
    if confirm is not True:
        raise _blocked("후보를 검토한 뒤 명시적으로 승인하세요")
    final_test.lock(s)
    row = get(s, pid, oid)
    result = summary(s, row)
    if row.applied_version_id or result["status"] != "succeeded" or candidate_id not in result["pareto"]:
        raise _blocked("완료된 제약 충족 후보만 한 번 적용할 수 있어요")
    candidate = next(c for c in row.results if c["id"] == candidate_id)
    spec = pipelines.parse_spec(candidate["spec"])
    snap = pipelines.resolve_snapshot(s, pid, spec, None)
    if snap.id != row.config["snapshot_id"]:
        raise _blocked("스냅샷이 바뀌었어요 — 다시 탐색하세요", "CONDITION_MISMATCH")
    ready = s.get(IndexRow, candidate.get("index_id") or row.config["index_id"])
    if (
        ready is None
        or ready.project_id != pid
        or ready.status != "ready"
        or ready.snapshot_id != snap.id
        or ready.offline_hash != spec.config_hash("offline")
    ):
        raise _blocked("후보 색인을 찾을 수 없어요", "INDEX_REQUIRED")
    pipeline = pipelines.get_pipeline(s, pid)
    if pipeline.active_version_id != row.config["input"]["version_id"]:
        raise _blocked("활성 기준 구성이 변경됐어요 — 다시 탐색하세요", "CONDITION_MISMATCH")
    now = s.get(PipelineVersion, pipeline.active_version_id) if pipeline.active_version_id else None
    pipelines.refuse_experimental(now.spec if now else None, candidate["spec"])
    seq = (s.scalar(select(func.max(PipelineVersion.seq)).where(PipelineVersion.pipeline_id == pipeline.id)) or 0) + 1
    version = PipelineVersion(
        id=jobs.new_id("plv"),
        project_id=pid,
        pipeline_id=pipeline.id,
        seq=seq,
        spec=candidate["spec"],
        config_hash=spec.config_hash(),
        offline_hash=spec.config_hash("offline"),
        note=f"자동 최적화 {oid} 승인",
    )
    s.add(version)
    s.flush()
    if set(row.config.get("source_revisions") or snap.revision_ids) != snapshots.current_revisions(s, pid):
        raise _blocked("탐색한 뒤에 자료가 바뀌었어요. 다시 탐색하세요", "EVIDENCE_STALE")
    pipelines.activate(s, pid, "default", version.id, source="optimizer", accept=accept)
    row.applied_version_id = version.id
    return version
