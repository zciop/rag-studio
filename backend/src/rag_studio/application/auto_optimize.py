"""단계별 자동 최적화(P1-01). 청킹 → 토큰·임베딩 → 검색 → 재순위 → 답변 순서로 한 단계씩 바꾼다.

- 탐색은 DEV 문항만 쓴다. 단계마다 지금까지 가장 나은 구성을 후보와 함께 다시 재고, 평균이 오른 후보만 다음으로 넘긴다.
- 마지막 후보 하나만 따로 둔 test 문항에서 기준 구성과 함께 한 번 잰다. 이 결과로 다시 조정하지 않는다.
- 차이의 95% 구간이 0보다 위이고 안전 퇴행이 없을 때만 승인할 수 있다. 아니면 기준 구성을 유지한다.
실행·중단·재개·취소·승인·되돌리기는 연구 에이전트(research.py)의 것을 그대로 쓴다.
"""

from __future__ import annotations

import copy
import csv
import io
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import research as R
from ..errors import DomainError
from ..runtime import answer_metrics, stats
from ..runtime.cross_encoder import CrossEncoder
from ..storage.models_data import CaseResultRow, EvaluationRow, IndexRow, Job, PipelineVersion, ResearchRunRow, Snapshot
from . import datasets, evaluations, experiments, final_test, improvement_cycle, jobs, learning, pipelines, snapshots
from . import optimize_plan as plan
from . import research as core
from .projects import get_project
from .research_plan import diff

KEPT = "기준 구성을 유지해요"


# ---------------------------------------------------------------- 시작


def _final_cases(s: Session, pid: str, did: str, dev: list[Any]) -> list[Any]:
    d = datasets.get_dataset(s, pid, did)
    cases = [c for c in datasets.cases_of(s, d.id) if c.review_status == "reviewed" and c.split == "test"]
    state = final_test.status(s, d, cases)["state"]
    if state != "ready":
        reason = {
            "none": "검수한 test 문항이 없어요",
            "unfrozen": "평가셋을 먼저 잠그세요",
            "used": "이미 최종 평가에 쓴 문항이에요. 새 test 문항이 필요해요",
            "exposed": "다른 평가에서 이미 본 문항이 들어 있어요. 새 test 문항이 필요해요",
        }[state]
        raise DomainError("FINAL_SET_REQUIRED", f"최종 평가셋: {reason}", status_code=409)
    if final_test.hashes(cases) & final_test.hashes(dev):
        raise DomainError("REVIEW_OVERLAP", "최종 평가셋에 탐색에서 볼 질문이 들어 있어요", status_code=409)
    return cases


def _scorable(case: Any, mode: str) -> bool:
    """이 방식의 대표 지표로 채점되는 문항인지. 검색은 근거가, 답변은 기준 답이 있거나 답이 없는 문항이어야 한다."""
    if mode == "answer":
        return not case.answerable or bool(answer_metrics.normalize(case.reference_answer or ""))
    return bool(case.answerable and case.gold_locators)


def _models() -> dict[str, list[str]]:
    """내려받지 않고 바로 쓸 수 있는 모델만 후보로 삼는다."""
    embedders = []
    if pipelines.local_embedding_revision() is not None:
        embedders.append("onnx.e5_small_q8")
    if pipelines.bge_m3_available():
        embedders.append("onnx.bge_m3_q8")
    cross = [m for m in ("onnx.bge_reranker_v2_m3_q8", CrossEncoder.MODEL) if pipelines.cross_available(m)]
    return {"embedders": embedders, "cross_models": cross}


def primary(mode: str) -> str:
    return "answer_overall_f1" if mode == "answer" else "ndcg"


def metrics(mode: str) -> list[str]:
    retrieval = ["recall", "hit", "precision", "mrr", "map", "ndcg"]
    answer = [
        "abstention_accuracy",
        "citation_validity",
        "answer_exact_match",
        "answer_lang_f1",
        "answer_overall_f1",
        "key_fact_recall",
        "answer_value_match",
    ]
    return retrieval + answer if mode == "answer" else retrieval


def prepare(s: Session, pid: str, body: R.OptimizeInput) -> dict[str, Any]:
    project = get_project(s, pid)
    if s.info.get("remote"):
        raise DomainError("REMOTE_LOCAL_REQUIRED", "자동 최적화는 로컬에서만 실행해요", status_code=409)
    dev = core._dev_cases(s, pid, body.dataset_id, body.mode, "탐색용 평가셋")
    final = _final_cases(s, pid, body.final_dataset_id, dev)
    active, spec, snapshot_id = core._baseline(s, pid, body)
    if spec is None:
        raise DomainError("ACTIVE_VERSION_REQUIRED", "비교 기준이 될 활성 구성을 먼저 적용하세요", status_code=409)
    if snapshot_id != pipelines.resolve_snapshot(s, pid, pipelines.parse_spec(spec), None).id:
        raise DomainError("CONDITION_MISMATCH", "활성 구성이 지금 쓰는 자료로만 최적화할 수 있어요", status_code=409)
    snap = snapshots.get_snapshot(s, pid, snapshot_id)
    scorable = sum(_scorable(c, body.mode) for c in final)
    if not scorable:
        raise DomainError("FINAL_SET_REQUIRED", "최종 평가셋에 채점할 수 있는 문항이 없어요", status_code=409)
    return {
        "input": body.model_dump(mode="json", include=set(R.OptimizeInput.model_fields)),
        "planner": {"kind": "rules"},
        "source_version_id": active,
        "baseline_spec": spec,
        "source_revisions": sorted(snapshots.current_revisions(s, pid)),
        "snapshot_id": snapshot_id,
        "chunk_config": snap.chunk_config,
        "revision_ids": sorted(snap.revision_ids),
        "models": _models(),
        "dev_cases": len(dev),
        "review_cases": len(final),
        "scorable_cases": scorable,
        "language": project.language,
    }


def preflight(s: Session, pid: str, body: R.OptimizeInput) -> dict[str, Any]:
    out: dict[str, Any] = {"ready": False, "blocker": None, "limits": body.limits.model_dump()}
    try:
        cfg = prepare(s, pid, body)
    except DomainError as exc:
        get_project(s, pid)
        return {**out, "blocker": {"code": exc.code, "message": exc.message}}
    planned = []
    for stage in body.stages:
        found = _offers(cfg, cfg["baseline_spec"], stage, cfg["chunk_config"])
        planned.append({"stage": stage, "candidates": [c["label"] for c in found][: body.limits.max_candidates]})
    warnings = []
    if cfg["scorable_cases"] < stats.SMALL_SAMPLE:
        warnings.append(
            f"채점할 수 있는 최종 문항이 {cfg['scorable_cases']}개예요. "
            f"{stats.SMALL_SAMPLE}개보다 적으면 승인할 수 없고, 쓴 문항은 다시 쓸 수 없어요"
        )
    return {
        **out,
        "ready": True,
        "source": "rules",
        "sends": [],
        "max_cost_estimate": 0.0,
        "dev_cases": cfg["dev_cases"],
        "review_cases": cfg["review_cases"],
        "max_case_runs": body.limits.max_evaluations * cfg["dev_cases"] + 2 * cfg["review_cases"],
        "baseline": "active",
        "models": cfg["models"],
        "stages": planned,
        "warnings": warnings,
    }


def start(s: Session, pid: str, body: R.OptimizeStart) -> dict[str, Any]:
    if not body.confirmed:
        raise DomainError("CONFIRM_REQUIRED", "실행 한도와 최종 문항 사용을 확인하세요", status_code=409)
    final_test.lock(s)
    core._require_idle(s, pid)
    cfg = prepare(s, pid, body)
    run = ResearchRunRow(id=jobs.new_id("res"), project_id=pid, kind="optimize", status="running", config=cfg, state={})
    s.add(run)
    s.flush()
    state = {
        "deadline_at": core._iso(jobs.now() + timedelta(minutes=body.limits.max_minutes)),
        "calls": [],
        "used_evaluations": 0,
        "stages": list(body.stages),
        "stage": 0,
        "rounds": [],
        "hypotheses": [],
        "current_spec": cfg["baseline_spec"],
        "current_version_id": cfg["source_version_id"],
        "snapshot_id": cfg["snapshot_id"],
        "chunk_config": cfg["chunk_config"],
        "seen": [improvement_cycle._fingerprint(cfg["baseline_spec"], cfg["snapshot_id"])],
        "recommended_version_id": None,
    }
    core._enqueue(s, run, state, "opt_next")
    return core.out(s, run)


# ---------------------------------------------------------------- 단계 진행


def _offers(
    cfg: dict[str, Any], spec: dict[str, Any], stage: str, chunk_config: dict[str, Any]
) -> list[dict[str, Any]]:
    if stage == "chunking":
        return [{"label": label, "chunk": c} for label, c in plan.chunk_configs(chunk_config)]
    return plan.candidates(spec, stage, cfg["input"]["k"], **cfg["models"])


def _next(r: core._Run) -> None:
    with r.session() as s:
        run = r.open(s)
        _advance(s, r, run, copy.deepcopy(run.state))


def _advance(s: Session, r: core._Run, run: ResearchRunRow, state: dict[str, Any]) -> None:
    """남은 한도 안에서 시험할 것이 있는 다음 단계를 접수한다. 없으면 최종 평가로 간다."""
    while state["stage"] < len(state["stages"]):
        stage = state["stages"][state["stage"]]
        room = min(r.limits.max_candidates, r.limits.max_evaluations - state["used_evaluations"] - 1)
        if r.expired or room < 1:
            why = "시간 한도에 닿았어요" if r.expired else "평가 횟수 한도에 닿았어요"
            core._step(s, run, "stage", "engine", {"stage": stage, "skipped": why})
            break
        found = _offers(r.cfg, state["current_spec"], stage, state["chunk_config"])
        if stage == "chunking" and found:
            chosen = found[:room]
            ids = [
                snapshots.request_snapshot(s, r.pid, c["chunk"], r.cfg["revision_ids"], experimental=True)
                for c in chosen
            ]
            state["pending_chunks"] = chosen
            core._enqueue(s, run, state, "opt_chunks", job_ids=ids)
            return
        seen, chosen, blocked = set(state["seen"]), [], []
        for c in found:
            key = improvement_cycle._fingerprint(c["spec"], state["snapshot_id"])
            if key in seen or len(chosen) >= room:
                continue
            problem = core._feasible(s, r, c["spec"])
            if problem:
                blocked.append({"label": c["label"], "reason": problem})
                continue
            seen.add(key)
            chosen.append(c)
        if chosen:
            state["seen"] = sorted(seen)
            _submit(s, r, run, state, stage, chosen)
            return
        core._step(s, run, "stage", "engine", {"stage": stage, "skipped": "시험할 후보가 없어요", "blocked": blocked})
        state["stage"] += 1
    _final(s, r, run, state)


def _submit(
    s: Session,
    r: core._Run,
    run: ResearchRunRow,
    state: dict[str, Any],
    stage: str,
    chosen: list[dict[str, Any]],
    variants: list[str] | None = None,
) -> None:
    items = [{"label": "지금까지 가장 나은 구성", "spec": state["current_spec"]}, *chosen]
    name = f"자동 최적화: {plan.LABELS[stage]}"
    result = learning.prepare_experiment(
        s,
        r.pid,
        r.input["dataset_id"],
        "dev",
        state["snapshot_id"],
        items,
        name,
        k=r.input["k"],
        primary_metric=primary(r.input["mode"]),
        metrics=metrics(r.input["mode"]),
        limits={"timeout_s": 60},
        mode=r.input["mode"],
        snapshot_variants=variants,
    )
    e = experiments.get(s, r.pid, result["experiment_id"])
    e.limits = {
        **e.limits,
        "research_run_id": run.id,
        "deadline_at": state["deadline_at"],
        "execution_cache": r.input["cache"],
    }
    # 색인을 만들지 못한 후보만 빼고 나머지는 계속 잰다. 후보 하나 때문에 앞 단계의 결과를 버리지 않는다.
    compare = jobs.get_job(s, result["job_id"])
    compare.params = {**compare.params, "skip_failed": True}
    state["used_evaluations"] += len(items)
    state["pending_round"] = {
        "stage": stage,
        "experiment_id": e.id,
        "name": name,
        "candidates": [
            {"version_id": vid, "label": c["label"], "hypothesis": None, "chunk": c.get("chunk")}
            for vid, c in zip(result["version_ids"], items, strict=True)
        ],
    }
    core._enqueue(s, run, state, "opt_measure", experiment_id=e.id, compare_job_id=result["job_id"])


def _chunks(r: core._Run) -> None:
    """후보 크기로 만든 스냅샷이 같은 원문인지 확인하고 비교를 접수한다."""
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        ready, variants = [], [state["snapshot_id"]]
        for jid, c in zip(r.ctx.params["job_ids"], state.pop("pending_chunks"), strict=True):
            snap = s.scalars(select(Snapshot).where(Snapshot.job_id == jid, Snapshot.project_id == r.pid)).first()
            if snap is None or sorted(snap.revision_ids) != r.cfg["revision_ids"] or snap.excluded:
                continue
            if snap.id in variants:
                continue
            spec = copy.deepcopy(state["current_spec"])
            for n in spec["nodes"]:
                if n["type"] == "source.snapshot":
                    n["params"]["snapshot_id"] = snap.id
            ready.append({**c, "spec": spec})
            variants.append(snap.id)
        if not ready:
            core._step(s, run, "stage", "engine", {"stage": "chunking", "skipped": "만들 수 있는 조각 크기가 없어요"})
            state["stage"] += 1
            return _advance(s, r, run, state)
        _submit(s, r, run, state, "chunking", ready, variants)


def _broken(row: CaseResultRow) -> bool:
    """검색이 끝났어도 답변을 만들다 오류가 났으면 실패다."""
    return row.failed or row.answer_status == "error"


def safety(before: list[CaseResultRow], after: list[CaseResultRow]) -> dict[str, list[str]]:
    """새로 생긴 실행 실패, 답이 없는데 답한 문항, 근거를 확인할 수 없는 인용. 하나라도 있으면 채택하지 않는다."""
    old = {x.case_id: x for x in before}
    out: dict[str, list[str]] = {"failed": [], "unsafe_answers": [], "bad_citations": []}

    def bad_citation(row: CaseResultRow) -> bool:
        value = row.values.get("citation_validity") or {}
        return value.get("status") == "scored" and value.get("value") == 0

    for row in after:
        was = old.get(row.case_id)
        if was is None:
            continue
        answerable = (row.diagnosis.get("evaluated_input") or {}).get("answerable", True)
        if _broken(row) and not _broken(was):
            out["failed"].append(row.case_id)
        if not answerable and row.answer_status == "answered" and was.answer_status != "answered":
            out["unsafe_answers"].append(row.case_id)
        if bad_citation(row) and not bad_citation(was):
            out["bad_citations"].append(row.case_id)
    return out


SAFETY_LABELS = {
    "failed": "실행 실패가 새로 생김",
    "unsafe_answers": "답이 없는 질문에 새로 답함",
    "bad_citations": "확인할 수 없는 인용이 새로 생김",
}


def lost_answers(before: list[CaseResultRow], after: list[CaseResultRow]) -> dict[str, Any]:
    """답할 수 있는 문항 가운데 기준은 답했는데 후보는 답하지 못한 것(보류·오류). 점수가 올라도 따로 본다."""
    old = {x.case_id: x.answer_status for x in before}
    real = [x for x in after if (x.diagnosis.get("evaluated_input") or {}).get("answerable", True)]
    answered = [x for x in real if old.get(x.case_id) == "answered"]
    lost = [x.case_id for x in answered if x.answer_status != "answered"]
    return {
        "before": len(answered),
        "after": sum(x.answer_status == "answered" for x in real),
        "lost": lost,
        "ratio": len(lost) / len(answered) if answered else 0.0,
    }


def _lost_reason(r: core._Run, lost: dict[str, Any]) -> list[str]:
    limit = R.OptimizeLimits.model_validate(r.input["limits"]).max_lost_answers
    if lost["ratio"] <= limit:
        return []
    return [f"답하던 질문 {lost['before']}개 중 {len(lost['lost'])}개에 답하지 못함(한도 {limit:.0%})"]


def _paired(s: Session, a: EvaluationRow, b: EvaluationRow, metric: str, seed: int) -> dict[str, Any]:
    left, right = experiments._scores(s, a.id, metric), experiments._scores(s, b.id, metric)
    # 문항 순서로 넣어 같은 자료·seed면 구간도 같게 한다.
    ids = [x.case_id for x in evaluations.results_of(s, a.id) if x.case_id in left and x.case_id in right]
    d = stats.paired_bootstrap([left[x] for x in ids], [right[x] for x in ids], seed=seed)
    return {
        "metric": metric,
        "n": d.n,
        "only_in_one": len(left.keys() ^ right.keys()),
        "before": d.mean_a,
        "after": d.mean_b,
        "diff": d.diff,
        "ci95": [d.ci_low, d.ci_high],
        "p_value": d.p_value,
        "better": sum(right[x] > left[x] + 1e-12 for x in ids),
        "worse": sum(right[x] < left[x] - 1e-12 for x in ids),
        "small_sample": d.small_sample,
        "seed": seed,
    }


def _measured(s: Session, ev: EvaluationRow) -> dict[str, Any]:
    summary = evaluations.summary(s, ev)
    return {
        "evaluation_id": ev.id,
        "metrics": core._numbers(summary),
        "p50_ms": summary["latency_ms"]["p50"],
        "p95_ms": summary["latency_ms"]["p95"],
        "peak_rss_mib": summary["resources"]["peak_rss_mib"],
        "tokens_in": summary["resources"]["tokens_in"],
        "tokens_out": summary["resources"]["tokens_out"],
        "cost": summary["cost"].get("total", 0.0),
        "cache": summary["execution"]["cache"],
        "executed": summary["executed"],
        "total": summary["total"],
        "context_chars": summary["resources"]["context_chars"],
    }


def _why_missing(s: Session, r: core._Run, version: PipelineVersion) -> str:
    """후보를 재지 못한 이유. 색인을 만들다 실패했으면 그 오류를 그대로 전한다."""
    snap = pipelines.resolve_snapshot(s, r.pid, pipelines.parse_spec(version.spec), None)
    row = s.scalars(
        select(IndexRow)
        .where(
            IndexRow.project_id == r.pid,
            IndexRow.snapshot_id == snap.id,
            IndexRow.offline_hash == version.offline_hash,
        )
        .order_by(IndexRow.created_at.desc())
    ).first()
    job = s.get(Job, row.job_id) if row is not None and row.job_id else None
    detail = (job.error or {}).get("message") if job is not None and job.status != "succeeded" else None
    if job is not None and job.status != "succeeded":
        return f"색인을 만들지 못했어요: {detail or '작업이 취소됐어요'}"
    return "평가를 접수하지 못했어요"


def _chunk_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """자료를 자르는 크기의 변화. 구성(spec)이 아니라 스냅샷에 있어 따로 적는다."""
    return [
        {"op": "set", "node": "source", "parameter": x, "before": before.get(x), "after": after[x]}
        for x in ("max_chars", "overlap_chars")
        if before.get(x) != after[x]
    ]


def _measure(r: core._Run) -> None:
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        pending = state.pop("pending_round")
        metric, seed = primary(r.input["mode"]), r.input["seed"]
        rows = {c.version_id: c for c in experiments.candidates_of(s, pending["experiment_id"])}
        first = rows.get(pending["candidates"][0]["version_id"])
        base = s.get(EvaluationRow, first.evaluation_id) if first else None
        try:
            if base is None:
                raise DomainError("CYCLE_INCOMPLETE", "기준 구성을 평가하지 못했어요", status_code=409)
            improvement_cycle._values(s, base)
        except DomainError as exc:
            if not r.expired and state["rounds"]:
                skipped = {"stage": pending["stage"], "skipped": f"{exc.message}. 이 단계는 건너뛰었어요"}
                core._step(s, run, "stage", "engine", skipped)
                state["stage"] += 1
                return _advance(s, r, run, state)
            if not r.expired:
                raise
            core._step(s, run, "stage", "engine", {"stage": pending["stage"], "skipped": exc.message})
            state["stage"] = len(state["stages"])
            return _final(s, r, run, state)
        if "origin_evaluation_id" not in state:
            # 탐색 때 스냅샷을 고정해 잰 기준 버전이다. 최종 평가도 같은 버전으로 재야 자료가 같다.
            state.update(origin_evaluation_id=base.id, baseline_version_id=pending["candidates"][0]["version_id"])
        origin = evaluations.results_of(s, state["origin_evaluation_id"])
        previous = state.get("current_evaluation_id")
        repeat = None
        if previous and state["rounds"]:
            old = s.get(EvaluationRow, previous)
            repeat = _paired(s, old, base, metric, seed) if old is not None else None
        reports: list[dict[str, Any]] = []
        ranked = []
        condition = improvement_cycle._condition(base)
        for i, item in enumerate(pending["candidates"]):
            version = s.get(PipelineVersion, item["version_id"])
            assert version is not None
            row = rows.get(item["version_id"])
            ev = s.get(EvaluationRow, row.evaluation_id) if row else None
            changes = (
                _chunk_diff(state["chunk_config"], item["chunk"])
                if item["chunk"]
                else diff(state["current_spec"], version.spec)
            )
            report: dict[str, Any] = {**item, "diff": changes, "evaluation_id": ev.id if ev else None, "reasons": []}
            if ev is None:
                reports.append({**report, "outcome": "incomplete", "reasons": [_why_missing(s, r, version)]})
                continue
            report.update(_measured(s, ev))
            if i == 0:
                reports.append({**report, "outcome": "baseline"})
                continue
            same = {k: v for k, v in improvement_cycle._condition(ev).items() if k != "snapshot"}
            if same != {k: v for k, v in condition.items() if k != "snapshot"}:
                raise DomainError("CONDITION_MISMATCH", "후보의 평가 조건이 기준과 달라요", status_code=409)
            try:
                improvement_cycle._values(s, ev)
            except DomainError:
                reports.append({**report, "outcome": "incomplete", "reasons": ["평가가 끝까지 실행되지 않았어요"]})
                continue
            paired = _paired(s, base, ev, metric, seed)
            after = evaluations.results_of(s, ev.id)
            found, lost = safety(origin, after), lost_answers(origin, after)
            reasons = _lost_reason(r, lost) + [f"{SAFETY_LABELS[k]} {len(v)}문항" for k, v in found.items() if v]
            if paired["only_in_one"]:
                reasons.append("채점된 문항이 기준과 달라요")
            # 캐시를 쓴 DEV 지연은 실제 속도가 아니다. 지연 한도는 캐시 없는 최종 평가에서 본다.
            # 다만 캐시는 시간을 줄이기만 하므로, 캐시를 쓰고도 한도를 넘으면 실제로도 넘는다.
            if (report["p95_ms"] or 0) > r.limits.max_p95_ms or (not r.input["cache"] and report["p95_ms"] is None):
                reasons.append("p95 지연 한도를 넘었거나 재지 못했어요")
            if paired["diff"] < -1e-12:
                reasons.insert(0, "DEV 평균이 낮아졌어요")
            outcome = "rejected" if reasons else "improved" if paired["diff"] > 1e-12 else "unchanged"
            report |= {"paired": paired, "safety": found, "answers": lost}
            reports.append({**report, "outcome": outcome, "reasons": reasons})
            if outcome == "improved":
                ranked.append((-paired["after"], report["p95_ms"] or 0.0, i))
        best = min(ranked)[2] if ranked else None
        chosen = reports[best] if best is not None else None
        if chosen is not None:
            version = s.get(PipelineVersion, chosen["version_id"])
            assert version is not None
            # 최종 시험 전에 느린 것으로 드러나면 돌아갈 자리를 남긴다.
            kept = {x: state.get(x) for x in RETURN_KEYS}
            state["accepted"] = [*state.get("accepted", []), {"stage": pending["stage"], **kept}]
            state.update(
                current_spec=version.spec, current_version_id=version.id, current_evaluation_id=chosen["evaluation_id"]
            )
            if chosen["chunk"]:
                state["chunk_config"] = chosen["chunk"]
                state["snapshot_id"] = s.get(EvaluationRow, chosen["evaluation_id"]).snapshot_id  # type: ignore[union-attr]
        else:
            state["current_evaluation_id"] = base.id
        state["rounds"].append(
            {
                "stage": pending["stage"],
                "experiment_id": pending["experiment_id"],
                "name": pending["name"],
                "primary_metric": metric,
                "accepted_version_id": chosen["version_id"] if chosen else None,
                "repeat": repeat,
                "candidates": reports,
            }
        )
        core._step(s, run, "remeasure", "engine", state["rounds"][-1])
        state["stage"] += 1
        if chosen is not None and pending["stage"] == "generation" and not state.get("generation_again"):
            # 답변 길이와 보류 기준은 서로 다른 문제를 고친다. 하나를 받아들였으면 남은 것도 한 번 더 시험한다.
            state["generation_again"] = True
            state["stages"].append("generation")
        _advance(s, r, run, state)


# ---------------------------------------------------------------- 독립 최종 평가


def _pareto(state: dict[str, Any], cache: bool) -> list[str]:
    """DEV에서 끝까지 잰 구성 가운데 품질과 지연이 모두 밀리지 않는 것. 캐시를 쓴 지연으로는 고르지 않는다."""
    if cache:
        return []
    points = {}
    for x in state["rounds"]:
        for c in x["candidates"]:
            value = ((c.get("metrics") or {}).get(x["primary_metric"]) or {}).get("value")
            if (
                value is not None
                and c.get("p95_ms") is not None
                and c["outcome"] in ("baseline", "improved", "unchanged")
            ):
                points[c["version_id"]] = {"quality": value, "latency": c["p95_ms"]}
    return stats.pareto_front(points, maximize=["quality"], minimize=["latency"])


def _moved(s: Session, r: core._Run) -> str | None:
    """탐색하는 동안 활성 구성이나 자료가 바뀌었으면 그 이유. 바뀌었으면 비교한 기준이 더는 지금 구성이 아니다."""
    if pipelines.get_pipeline(s, r.pid).active_version_id != r.cfg["source_version_id"]:
        return "탐색하는 동안 활성 구성이 바뀌었어요"
    return "탐색하는 동안 자료가 바뀌었어요" if core.sources_changed(s, r.pid, r.cfg) else None


RETURN_KEYS = ("current_spec", "current_version_id", "current_evaluation_id", "snapshot_id", "chunk_config")


def _check_speed(s: Session, r: core._Run, run: ResearchRunRow, state: dict[str, Any]) -> bool:
    """캐시로 탐색했으면 최종 후보의 실제 응답 시간을 DEV 문항으로 먼저 잰다. 접수했으면 True.

    한 번뿐인 최종 문항을 쓴 뒤에야 느린 구성이 떨어지는 일을 막는다.
    """
    if not r.input["cache"] or r.expired or state["current_version_id"] in state.get("speed", {}):
        return False
    request = {
        "dataset_id": r.input["dataset_id"],
        "version_id": state["current_version_id"],
        "split": "dev",
        "mode": r.input["mode"],
        "k": r.input["k"],
        "metrics": [primary(r.input["mode"])],
        "limits": {"timeout_s": 60},
    }
    if evaluations.preflight(s, r.pid, request)["blockers"]:
        return False
    ev, job_id = evaluations.create(s, r.pid, request)
    ev.preflight = {**ev.preflight, "deadline_at": state["deadline_at"]}
    core._enqueue(s, run, state, "opt_speed", job_ids=[job_id], speed_evaluation_id=ev.id)
    return True


def _speed(r: core._Run) -> None:
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        got = _measured(s, evaluations.get_evaluation(s, r.pid, r.ctx.params["speed_evaluation_id"]))
        whole = got["executed"] == got["total"]
        slow = whole and got["p95_ms"] is not None and got["p95_ms"] > r.limits.max_p95_ms
        version = state["current_version_id"]
        state["speed"] = {**state.get("speed", {}), version: {"p95_ms": got["p95_ms"], "complete": whole}}
        note: dict[str, Any] = {"stage": "speed", "version_id": version, "p95_ms": got["p95_ms"], "slow": slow}
        if slow and state.get("accepted"):
            back = state["accepted"].pop()
            state.update({x: back[x] for x in RETURN_KEYS})
            note["skipped"] = (
                f"캐시 없이 재니 p95가 {got['p95_ms']:.0f} ms로 한도를 넘어 "
                f"{plan.LABELS[back['stage']]} 단계 전의 구성으로 돌아갔어요"
            )
        elif got["p95_ms"] is not None:
            note["skipped"] = f"캐시 없이 잰 p95 {got['p95_ms']:.0f} ms"
        core._step(s, run, "stage", "engine", note)
        if not whole and not r.expired:
            reason = f"최종 후보의 실제 응답 시간을 다 재지 못해 멈췄어요. {KEPT}. 최종 문항은 쓰지 않았어요"
            return core._finish(s, run, state, "completed", reason)
        _final(s, r, run, state)


def _final(s: Session, r: core._Run, run: ResearchRunRow, state: dict[str, Any]) -> None:
    state["pareto"] = _pareto(state, r.input["cache"])
    if state["current_spec"] == r.cfg["baseline_spec"] or state["current_version_id"] == r.cfg["source_version_id"]:
        return core._finish(s, run, state, "completed", f"DEV에서 나아진 후보가 없어 {KEPT}. 최종 문항은 쓰지 않았어요")
    if r.expired:
        return core._finish(s, run, state, "completed", f"시간 한도에 닿아 최종 평가를 하지 못했어요. {KEPT}")
    if _check_speed(s, r, run, state):
        return None
    state["recommended_version_id"] = state["current_version_id"]
    state["recommended_diff"] = _chunk_diff(r.cfg["chunk_config"], state["chunk_config"]) + diff(
        r.cfg["baseline_spec"], state["current_spec"]
    )
    roles = {"baseline": state["baseline_version_id"], "candidate": state["current_version_id"]}
    bodies = {
        role: {
            "dataset_id": r.input["final_dataset_id"],
            "version_id": version,
            "split": "test",
            "confirm_final": True,
            "mode": r.input["mode"],
            "k": r.input["k"],
            "metrics": metrics(r.input["mode"]),
            "limits": {"timeout_s": 60},
        }
        for role, version in roles.items()
    }
    # 한 번뿐인 문항을 예약하기 전에, 결과를 쓸 수 있는 상태인지 먼저 본다.
    problem = _moved(s, r) or next(
        (b["message"] for x in bodies.values() for b in evaluations.preflight(s, r.pid, x)["blockers"]), None
    )
    if problem:
        state.update(recommended_version_id=None, recommended_diff=None)
        reason = f"{problem.rstrip('.')}. 최종 문항은 쓰지 않았고 {KEPT}"
        return core._finish(s, run, state, "completed", reason)
    ids, waiting, pair = {}, [], None
    for role, request in bodies.items():
        ev, job_id = evaluations.create(s, r.pid, request, final_pair=pair)
        ev.preflight = {**ev.preflight, "deadline_at": state["deadline_at"]}
        pair = pair or ev
        ids[role] = ev.id
        waiting.append(job_id)
    state["review_evaluations"] = ids
    core._enqueue(s, run, state, "opt_final", job_ids=waiting)


def _verdict(r: core._Run, paired: dict[str, Any], found: dict[str, list[str]], p95: float | None) -> list[str]:
    reasons = [f"{SAFETY_LABELS[k]} {len(v)}문항" for k, v in found.items() if v]
    if paired["only_in_one"]:
        reasons.append("채점된 문항이 기준과 달라요")
    if paired["n"] < stats.SMALL_SAMPLE:
        reasons.append(f"채점한 문항이 {paired['n']}개라 판단하기에 적어요({stats.SMALL_SAMPLE}개 이상 필요)")
    low, high = paired["ci95"]
    if high < 0:
        reasons.append(f"최종 문항에서는 기준보다 낮았어요(95% 구간 {low:+.3f}~{high:+.3f})")
    elif low <= 0:
        reasons.append(f"나아졌다고 확인하지 못했어요(95% 구간 {low:+.3f}~{high:+.3f})")
    if p95 is None or p95 > r.limits.max_p95_ms:
        reasons.append("p95 지연 한도를 넘었거나 재지 못했어요")
    return reasons


def _judge(r: core._Run) -> None:
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        left, right = (
            evaluations.get_evaluation(s, r.pid, state["review_evaluations"][x]) for x in ("baseline", "candidate")
        )
        a, b = _measured(s, left), _measured(s, right)
        if a["executed"] < a["total"] or b["executed"] < b["total"]:
            state["review"] = None
            reason = f"최종 평가를 끝까지 실행하지 못했어요. {KEPT}. 이 test 문항은 다시 쓸 수 없어요"
            return core._finish(s, run, state, "completed", reason)
        conditions = [improvement_cycle._condition(x) for x in (left, right)]
        used = [x.pop("snapshot") for x in conditions]
        rules = {evaluations.answer_rules(left), evaluations.answer_rules(right)}
        if len(rules) > 1 or conditions[0] != conditions[1] or used != [r.cfg["snapshot_id"], state["snapshot_id"]]:
            raise DomainError("CONDITION_MISMATCH", "최종 평가의 두 조건이 달라 비교할 수 없어요", status_code=409)
        paired = _paired(s, left, right, primary(r.input["mode"]), r.input["seed"])
        before, after = evaluations.results_of(s, left.id), evaluations.results_of(s, right.id)
        found, lost = safety(before, after), lost_answers(before, after)
        reasons = _lost_reason(r, lost) + _verdict(r, paired, found, b["p95_ms"])
        state["review"] = {
            "passed": not reasons,
            "reasons": reasons,
            "cases": len(left.case_ids),
            "paired": paired,
            "safety": found,
            "answers": lost,
            "baseline": a,
            "candidate": b,
        }
        state["current_evaluation_id"] = right.id
        core._step(s, run, "review", "engine", state["review"])
        if reasons:
            core._finish(s, run, state, "completed", f"최종 평가에서 채택 기준을 넘지 못해 {KEPT}")
        else:
            core._finish(s, run, state, "awaiting_approval", "최종 평가를 통과했어요. 승인하면 적용돼요")


core.PHASES.update(opt_next=_next, opt_chunks=_chunks, opt_measure=_measure, opt_speed=_speed, opt_final=_judge)


# ---------------------------------------------------------------- 결과 파일


def report(s: Session, pid: str, rid: str) -> dict[str, Any]:
    """다시 계산할 수 있게 조건·자료 해시·모든 후보·최종 판정을 한 파일로 낸다."""
    run = core._get(s, pid, rid)
    if run.kind != "optimize":
        raise DomainError("REPORT_UNSUPPORTED", "자동 최적화 결과만 내려받을 수 있어요", status_code=422)
    data = core.out(s, run)
    evs = [c["evaluation_id"] for x in run.state.get("rounds", []) for c in x["candidates"] if c.get("evaluation_id")]
    evs += list((run.state.get("review_evaluations") or {}).values())
    conditions = {}
    for eid in evs:
        ev = s.get(EvaluationRow, eid)
        if ev is not None:
            conditions[eid] = {
                **(ev.preflight.get("conditions") or {}),
                "case_sha256": ev.preflight["case_input_sha256"],
            }
    data["baseline_spec"], data["models"] = run.config["baseline_spec"], run.config["models"]
    data["evaluations"] = conditions
    version = s.get(PipelineVersion, run.state.get("recommended_version_id") or "")
    data["recommended_spec"] = version.spec if version is not None else None
    return data


def cases_csv(s: Session, pid: str, rid: str) -> str:
    """문항마다 한 줄. 어느 단계의 어떤 후보에서 몇 점이었는지 확인한다."""
    run = core._get(s, pid, rid)
    if run.kind != "optimize":
        raise DomainError("REPORT_UNSUPPORTED", "자동 최적화 결과만 내려받을 수 있어요", status_code=422)
    names = metrics(run.config["input"].get("mode", "retrieve"))
    listed = [
        (x["stage"], c["label"], c["version_id"], c["evaluation_id"])
        for x in run.state.get("rounds", [])
        for c in x["candidates"]
        if c.get("evaluation_id")
    ]
    listed += [("final", role, "", eid) for role, eid in (run.state.get("review_evaluations") or {}).items()]
    buffer = io.StringIO()
    out = csv.writer(buffer)
    out.writerow(
        ["stage", "candidate", "version_id", "evaluation_id", "case_id", "seq", "failed", *names, "latency_ms"]
    )
    for stage, label, version, eid in listed:
        for row in evaluations.results_of(s, eid):
            values = [(row.values.get(m) or {}) for m in names]
            cells = [v.get("value") if v.get("status") in ("scored", "failed") else v.get("status", "") for v in values]
            out.writerow([stage, label, version, eid, row.case_id, row.seq, row.failed, *cells, row.latency_ms])
    return buffer.getvalue()
