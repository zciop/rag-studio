"""실험(P15, Optimizer): 조건 고정 → 후보(구성 버전) 평가 → 쌍 부트스트랩 비교 → Pareto → 사용자 승인 후 활성화.

조건 고정: 평가셋은 잠긴 버전만(문항이 바뀌지 않게), 스냅샷·split·k·지표·지표 정의·제한 시간은 실험을 만들 때 고정한다.
후보 버전이 다른 스냅샷을 쓰면 추가를 거부한다(CONDITION_MISMATCH). 자동 활성화는 없다 — 활성화는 확인을 받아서만 한다.
"""

from __future__ import annotations

import math
import string
from collections.abc import Collection
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime import improvement_guard, stats
from ..runtime import metrics as M
from ..storage.models_data import (
    CaseResultRow,
    EvalCaseRow,
    EvaluationRow,
    ExperimentCandidateRow,
    ExperimentRow,
    Job,
    PipelineVersion,
    Snapshot,
)
from . import adoption, budget, datasets, evaluations, final_test, jobs, pipelines, versions
from .projects import get_project

TERMINAL = {"succeeded", "failed", "partial", "cancelled", "interrupted"}
COMPARABLE = {"succeeded", "partial"}


def _contains_final_cases(s: Session, did: str, split: str | None) -> bool:
    return split == "test" or (
        split is None and any(c.review_status == "reviewed" and c.split == "test" for c in datasets.cases_of(s, did))
    )


def _guard_split(s: Session, did: str, split: str | None) -> None:
    """후보 탐색에서 잠긴 최종 test 문항이 사용되지 않게 한다."""
    if _contains_final_cases(s, did, split):
        raise DomainError(
            "TEST_SPLIT_RESERVED",
            "test 문항은 후보 비교에 쓸 수 없어요 — dev를 고르고 최종 후보는 평가 화면에서 검증하세요",
            status_code=409,
        )


def _complete(s: Session, ev: EvaluationRow, job: Job | None) -> bool:
    if job is None or job.status not in COMPARABLE or not ev.case_ids:
        return False
    actual = {r.case_id for r in evaluations.results_of(s, ev.id)}
    return actual == set(ev.case_ids)


def acceptance_config(raw: Any) -> dict[str, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"min_quality", "max_regression_ratio", "max_p95_ms"}:
        raise DomainError("ACCEPTANCE_INVALID", "품질·회귀 비율·p95 지연 기준을 모두 설정하세요", status_code=422)
    values = {}
    for key, high in (("min_quality", 1), ("max_regression_ratio", 1), ("max_p95_ms", 600000)):
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not 0 <= val <= high:
            raise DomainError("ACCEPTANCE_INVALID", "목표 수치의 범위를 확인하세요", status_code=422)
        values[key] = float(val)
    if values["max_p95_ms"] == 0:
        raise DomainError("ACCEPTANCE_INVALID", "p95 지연 한도는 0보다 커야 해요", status_code=422)
    return values


def paired_acceptance(
    policy: dict[str, float],
    baseline: dict[str, float],
    candidate: dict[str, float],
    p95: float | None,
    failed: int,
) -> dict[str, Any]:
    reasons = []
    paired = bool(baseline) and baseline.keys() == candidate.keys()
    n = len(baseline) if paired else 0
    worse = sum(candidate[q] < baseline[q] - 1e-12 for q in baseline) if paired else 0
    improved = sum(candidate[q] > baseline[q] + 1e-12 for q in baseline) if paired else 0
    quality = sum(candidate.values()) / len(candidate) if candidate else None
    ratio = worse / n if n else None
    if not paired:
        reasons.append("동일한 채점 가능 문항이 아니에요")
    if quality is None or quality < policy["min_quality"]:
        reasons.append("목표 품질 미달")
    if ratio is None or ratio > policy["max_regression_ratio"]:
        reasons.append("허용 회귀 비율 초과 또는 비교 불가")
    if p95 is None or not math.isfinite(p95) or p95 > policy["max_p95_ms"]:
        reasons.append("p95 지연 한도 초과 또는 측정 없음")
    if failed:
        reasons.append("실행 실패 문항 있음")
    return {
        "passed": not reasons,
        "reasons": reasons,
        "paired": n,
        "worsened": worse,
        "improved": improved,
        "regression_ratio": ratio,
        "quality": quality,
        "p95_ms": p95,
    }


def create(s: Session, pid: str, body: dict[str, Any]) -> ExperimentRow:
    get_project(s, pid)
    name = str(body.get("name", "")).strip()
    if not name or len(name) > 100:
        raise DomainError("VALIDATION_ERROR", "실험 이름은 1~100자예요", status_code=422)
    d = datasets.get_dataset(s, pid, str(body.get("dataset_id", "")))
    if not d.frozen:
        raise DomainError(
            "DATASET_NOT_FROZEN",
            "실험은 잠긴 평가셋 버전으로만 해요 — 후보마다 같은 문항으로 비교하려면 평가셋에서 먼저 잠그세요",
            status_code=409,
        )
    split = body.get("split") or None
    if split == "test" and not body.get("confirm_final"):
        raise DomainError(
            "FINAL_CONFIRM_REQUIRED", "test split은 최종 후보에서 한 번만 써요 — 확인 후 만드세요", status_code=409
        )
    _guard_split(s, d.id, split)
    snap = pipelines.latest_snapshot(s, pid) if not body.get("snapshot_id") else None
    snapshot_id = str(body.get("snapshot_id") or (snap.id if snap else ""))
    mode = body.get("mode", "retrieve")
    default = list(M.RETRIEVAL_METRICS) + (list(evaluations.ANSWER_METRICS) if mode == "answer" else [])
    metrics = list(body.get("metrics") or default)
    primary = str(body.get("primary_metric") or ("ndcg" if "ndcg" in metrics else metrics[0]))
    if primary not in metrics:
        raise DomainError("VALIDATION_ERROR", "주 지표는 평가 항목 중 하나여야 해요", status_code=422)
    acceptance = acceptance_config(body.get("acceptance"))
    e = ExperimentRow(
        id=jobs.new_id("exp"),
        project_id=pid,
        name=name,
        dataset_id=d.id,
        split=split,
        snapshot_id=snapshot_id,
        mode=mode,
        k=int(body.get("k", 5)),
        metrics=metrics,
        metric_def_version=M.METRIC_DEF_VERSION,
        limits={
            "timeout_s": float((body.get("limits") or {}).get("timeout_s", 30)),
            "max_cost": (body.get("limits") or {}).get("max_cost"),
            **({"acceptance": acceptance} if acceptance is not None else {}),
        },
        seed=int(body.get("seed", 42)),
        primary_metric=primary,
    )
    s.add(e)
    s.flush()
    return e


def get(s: Session, pid: str, eid: str) -> ExperimentRow:
    e = s.get(ExperimentRow, eid)
    if e is None or e.project_id != pid:
        raise NotFoundError("실험")
    return e


def candidates_of(s: Session, eid: str) -> list[ExperimentCandidateRow]:
    return list(
        s.scalars(
            select(ExperimentCandidateRow)
            .where(ExperimentCandidateRow.experiment_id == eid)
            .order_by(ExperimentCandidateRow.created_at, ExperimentCandidateRow.id)
        )
    )


def _eval_body(e: ExperimentRow, version_id: str, confirm_cost: bool) -> dict[str, Any]:
    return {
        "dataset_id": e.dataset_id,
        "version_id": version_id,
        "split": e.split,
        "confirm_final": True,  # 실험을 만들 때 이미 확인했다
        "mode": e.mode,
        "k": e.k,
        "metrics": e.metrics,
        "limits": e.limits,
        "execution_cache": bool(e.limits.get("execution_cache")),
        "execution_cache_persistent": bool(e.limits.get("execution_cache")),
        "confirm_cost": confirm_cost,
        "judge": (e.limits.get("auto_approval") or {}).get("judge"),
    }


def add_candidate(
    s: Session,
    pid: str,
    eid: str,
    version_id: str,
    *,
    confirm_cost: bool = False,
    rerun_of: str | None = None,
    automatic: bool = False,
) -> ExperimentCandidateRow:
    e = get(s, pid, eid)
    _guard_split(s, e.dataset_id, e.split)
    approval = e.limits.get("auto_approval")
    if (e.limits.get("cycle_root_id") or e.limits.get("research_run_id")) and not automatic:
        raise DomainError("CYCLE_REVIEW_REQUIRED", "반복 실행의 후보 목록은 고정돼요", status_code=409)
    if approval and (not automatic or version_id not in approval["version_ids"] or rerun_of):
        raise DomainError("EXPERIMENT_APPROVAL_REQUIRED", "새 승인 실험에서 실행하세요", status_code=409)
    v = s.get(PipelineVersion, version_id)
    if v is None or v.project_id != pid:
        raise NotFoundError("파이프라인 버전")
    existing = candidates_of(s, eid)
    if rerun_of is None and any(c.version_id == version_id for c in existing):
        raise DomainError(
            "CANDIDATE_EXISTS",
            "이미 들어 있는 버전이에요 — 같은 후보를 다시 실행하려면 ‘다시 실행’을 쓰세요",
            status_code=409,
        )
    pf = evaluations.preflight(s, pid, _eval_body(e, version_id, confirm_cost))
    got = pf["conditions"].get("snapshot_id")
    allowed = e.limits.get("chunking_snapshots") or [e.snapshot_id]
    if got not in allowed:
        raise DomainError(
            "CONDITION_MISMATCH",
            f"이 버전은 다른 스냅샷({got or '없음'})을 써서 실험 조건(스냅샷 {e.snapshot_id})과 달라 비교할 수 없어요",
            status_code=409,
            details={"expected_snapshot": e.snapshot_id, "got_snapshot": got},
        )
    if got != e.snapshot_id:
        base = s.get(Snapshot, e.snapshot_id)
        candidate = s.get(Snapshot, got)
        if base is None or candidate is None or sorted(base.revision_ids) != sorted(candidate.revision_ids):
            raise DomainError("CONDITION_MISMATCH", "청킹 실험의 원문 리비전이 달라요", status_code=409)
    # 이전 런타임의 평가 이력과 신규 대화 맥락 조건을 섞지 않는다.
    for old in existing:
        prior = s.get(EvaluationRow, old.evaluation_id)
        if prior is not None and prior.preflight.get("conversation", {}) != pf.get("conversation", {}):
            raise DomainError("CONDITION_MISMATCH", "대화 이력 조건이 달라 새 실험을 만들어야 해요", status_code=409)
    ev, _job = evaluations.create(s, pid, _eval_body(e, version_id, confirm_cost), auto_approval=approval)
    if e.limits.get("deadline_at"):  # 연구 에이전트의 시간 한도를 평가 작업에도 적용한다
        ev.preflight = {**ev.preflight, "deadline_at": e.limits["deadline_at"]}
    if rerun_of:
        label = next(c.label for c in existing if c.id == rerun_of)
    else:
        used = {c.label for c in existing}
        label = next(ch for ch in string.ascii_uppercase if ch not in used)
    c = ExperimentCandidateRow(
        id=jobs.new_id("cand"),
        project_id=pid,
        experiment_id=e.id,
        label=label,
        version_id=version_id,
        evaluation_id=ev.id,
        rerun_of=rerun_of,
    )
    s.add(c)
    s.flush()
    return c


def rerun(s: Session, pid: str, eid: str, cand_id: str, confirm_cost: bool = False) -> ExperimentCandidateRow:
    c = s.get(ExperimentCandidateRow, cand_id)
    if c is None or c.experiment_id != eid or c.project_id != pid:
        raise NotFoundError("후보")
    return add_candidate(s, pid, eid, c.version_id, confirm_cost=confirm_cost, rerun_of=c.id)


def _latest_per_label(cands: list[ExperimentCandidateRow]) -> list[ExperimentCandidateRow]:
    by: dict[str, ExperimentCandidateRow] = {}
    for c in cands:
        by[c.label] = c  # created_at 순 → 마지막(최신 실행)이 남는다
    return sorted(by.values(), key=lambda c: c.label)


def summary(s: Session, pid: str, eid: str) -> dict[str, Any]:
    e = get(s, pid, eid)
    rows = []
    points: dict[str, dict[str, float]] = {}
    rules: dict[str, str | None] = {}
    allowed = not _contains_final_cases(s, e.dataset_id, e.split)
    act = pipelines.get_pipeline(s, pid).active_version_id
    now = s.get(PipelineVersion, act) if act else None
    base = next((c for c in candidates_of(s, eid) if c.label == "A"), None)
    first = s.get(PipelineVersion, base.version_id) if base else None
    for c in _latest_per_label(candidates_of(s, eid)):
        ev = s.get(EvaluationRow, c.evaluation_id)
        assert ev is not None
        sm = evaluations.summary(s, ev)
        job = s.get(Job, ev.job_id) if ev.job_id else None
        status = job.status if job else "unknown"
        prim = sm["metrics"].get(e.primary_metric, {})
        p50 = sm["latency_ms"]["p50"]
        if allowed and _complete(s, ev, job) and prim.get("value") is not None:
            points[c.label] = {"quality": prim["value"], "latency": p50}  # type: ignore[dict-item]
            rules[c.label] = evaluations.answer_rules(ev)
        v = s.get(PipelineVersion, c.version_id)
        complete = _complete(s, ev, job)
        rows.append(
            {
                "id": c.id,
                "label": c.label,
                "changes": versions.spec_changes(first.spec, v.spec) if first and v else [],
                "adoption": adoption.check(s, pid, v, now or first, pairs_with_baseline(s, e, ev), e.primary_metric)
                if v and allowed and complete and v.config_hash != (now or first or v).config_hash
                else None,
                "reproduction": ev.preflight.get("reproduction"),
                "version_id": c.version_id,
                "version_seq": v.seq if v else None,
                "snapshot_id": ev.snapshot_id,
                "evaluation_id": ev.id,
                "job_id": ev.job_id,
                "status": status,
                "error": job.error if job else None,
                "executed": sm["executed"],
                "total": sm["total"],
                "metrics": sm["metrics"],
                "latency_ms": sm["latency_ms"],
                "failures": sum(f["count"] for f in sm["failures"].values()),
                "runs": sum(1 for x in candidates_of(s, eid) if x.label == c.label),
            }
        )
    policy = e.limits.get("acceptance")
    if policy is not None or e.limits.get("strict_improvement"):
        for row in rows:
            gate = acceptance_result(s, e, row["evaluation_id"])
            row["acceptance"] = gate
            if not gate["passed"]:
                points.pop(row["label"], None)
    mixed = len(set(rules.values())) > 1
    if mixed:
        points.clear()  # 답변 규칙이 섞인 후보끼리는 우열을 가리지 않는다
    pareto = stats.pareto_front(points, maximize=["quality"], minimize=["latency"])
    approval = e.limits.get("auto_approval")
    return {
        "id": e.id,
        "name": e.name,
        "approval_locked": approval is not None,
        "approval": {**approval, **budget.experiment_cost(s, eid)} if approval and approval["paid"] else None,
        "fixed": {
            "dataset_id": e.dataset_id,
            "dataset_version": datasets.get_dataset(s, pid, e.dataset_id).version,
            "split": e.split,
            "snapshot_id": e.snapshot_id,
            "chunking_snapshots": e.limits.get("chunking_snapshots", []),
            "mode": e.mode,
            "k": e.k,
            "metrics": e.metrics,
            "metric_def_version": e.metric_def_version,
            "limits": e.limits,
            "seed": e.seed,
        },
        "primary_metric": e.primary_metric,
        "acceptance": policy,
        "candidates": rows,
        "pareto": pareto,
        # 우수 후보 표시를 비운 이유. 후보마다 어느 규칙으로 쟀는지(기록 없는 옛 평가는 null) 함께 준다.
        "mixed_answer_rules": [{"label": k, "version": v} for k, v in sorted(rules.items())] if mixed else None,
        "active_version_id": act,
        "created_at": e.created_at,
    }


def _scores(s: Session, ev_id: str, metric: str) -> dict[str, float]:
    """문항별 점수: 정상·실패(0점)만. 제외·미지원은 비교에서 뺀다."""
    out: dict[str, float] = {}
    for r in s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == ev_id)):
        v = r.values.get(metric)
        if v and v.get("status") in ("scored", "failed"):
            out[r.case_id] = float(v.get("value") or 0.0)
    return out


def acceptance_result(s: Session, e: ExperimentRow, evaluation_id: str) -> dict[str, Any]:
    policy = e.limits.get("acceptance")
    # Pin the first A evaluation, not a later rerun. A changed baseline needs a new experiment.
    baseline = next((c for c in candidates_of(s, e.id) if c.label == "A" and c.rerun_of is None), None)
    left = s.get(EvaluationRow, baseline.evaluation_id) if baseline else None
    right = s.get(EvaluationRow, evaluation_id)
    left_job = s.get(Job, left.job_id) if left and left.job_id else None
    right_job = s.get(Job, right.job_id) if right and right.job_id else None
    if (
        left is None
        or right is None
        or left_job is None
        or right_job is None
        or left_job.status != "succeeded"
        or right_job.status != "succeeded"
        or not _complete(s, left, left_job)
        or not _complete(s, right, right_job)
    ):
        return {
            "passed": False,
            "reasons": ["기준 A와 후보의 전체 성공 평가가 필요해요"],
            "baseline_id": left.id if left else None,
        }
    if (
        set(left.case_ids) != set(right.case_ids)
        or left.preflight.get("case_input_sha256") != right.preflight.get("case_input_sha256")
        or left.preflight.get("conversation", {}) != right.preflight.get("conversation", {})
    ):
        return {"passed": False, "reasons": ["기준 평가와 질문·근거·맥락이 달라요"], "baseline_id": left.id}
    if evaluations.answer_rules(left) != evaluations.answer_rules(right):
        return {
            "passed": False,
            "reasons": ["기준 평가와 답변 규칙 버전이 달라요. 새 실험으로 다시 비교하세요"],
            "baseline_id": left.id,
        }
    if e.limits.get("strict_improvement"):
        a = {row.case_id: row.values for row in evaluations.results_of(s, left.id)}
        b = {row.case_id: row.values for row in evaluations.results_of(s, right.id)}
        result = improvement_guard.compare(a, b, list(left.case_ids), list(e.metrics))
        if not result["metrics"].get(e.primary_metric, {}).get("scored"):
            result["passed"] = False
            result["reasons"].append("주 지표의 채점 가능 문항이 없어요")
        return {**result, "baseline_id": left.id}
    assert policy is not None
    sm = evaluations.summary(s, right)
    metric = sm["metrics"].get(e.primary_metric) or {}
    base_metric = evaluations.summary(s, left)["metrics"].get(e.primary_metric) or {}
    result = paired_acceptance(
        policy,
        _scores(s, left.id, e.primary_metric),
        _scores(s, right.id, e.primary_metric),
        sm["latency_ms"]["p95"],
        int(metric.get("failed", 0)) + int(base_metric.get("failed", 0)),
    )
    return {**result, "baseline_id": left.id}


def compare(s: Session, pid: str, eid: str, a_id: str, b_id: str, metric: str | None = None) -> dict[str, Any]:
    e = get(s, pid, eid)
    cands = {c.id: c for c in candidates_of(s, eid)}
    if a_id not in cands or b_id not in cands:
        raise NotFoundError("후보")
    metric = metric or e.primary_metric
    if metric not in e.metrics:
        raise DomainError("VALIDATION_ERROR", f"이 실험에 없는 지표예요: {metric}", status_code=422)
    _guard_split(s, e.dataset_id, e.split)
    a, b = cands[a_id], cands[b_id]
    for c in (a, b):
        ev = s.get(EvaluationRow, c.evaluation_id)
        job = s.get(Job, ev.job_id) if ev and ev.job_id else None
        if job is None or job.status not in TERMINAL:
            raise DomainError(
                "CANDIDATE_NOT_READY",
                f"후보 {c.label}의 평가가 아직 끝나지 않았어요 — 끝난 뒤 비교하세요(일부 문항으로 구간을 내지 않아요)",
                status_code=409,
            )
        if ev is None or not _complete(s, ev, job):
            raise DomainError(
                "CANDIDATE_INCOMPLETE",
                f"후보 {c.label}의 전체 문항 평가가 끝나지 않았어요 — 다시 실행한 뒤 비교하세요",
                status_code=409,
            )
    left, right = s.get(EvaluationRow, a.evaluation_id), s.get(EvaluationRow, b.evaluation_id)
    if left and right and evaluations.answer_rules(left) != evaluations.answer_rules(right):
        raise DomainError(
            "CONDITION_MISMATCH",
            "두 후보를 서로 다른 답변 규칙으로 평가해 비교할 수 없어요. 두 후보를 새 실험에서 다시 평가하세요",
            status_code=409,
        )
    sa, sb = _scores(s, a.evaluation_id, metric), _scores(s, b.evaluation_id, metric)
    common = [cid for cid in sa if cid in sb]
    qs = {c.id: c for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_(common)))}
    common.sort(key=lambda cid: qs[cid].seq if cid in qs else 0)
    res = stats.paired_bootstrap([sa[c] for c in common], [sb[c] for c in common], seed=e.seed)
    per_case = [
        {
            "case_id": cid,
            "seq": qs[cid].seq if cid in qs else None,
            "question": qs[cid].question if cid in qs else None,
            "a": sa[cid],
            "b": sb[cid],
            "change": "improved" if sb[cid] > sa[cid] else "worsened" if sb[cid] < sa[cid] else "same",
        }
        for cid in common
    ]
    return {
        "metric": metric,
        "a": {"id": a.id, "label": a.label},
        "b": {"id": b.id, "label": b.label},
        "n": res.n,
        "only_in_one": len(set(sa) ^ set(sb)),
        "mean_a": res.mean_a,
        "mean_b": res.mean_b,
        "diff": res.diff,
        "ci95": [res.ci_low, res.ci_high],
        "p_value": res.p_value,
        "significant": res.significant,
        "verdict": res.verdict(),
        "small_sample": res.small_sample,
        "resamples": res.resamples,
        "seed": res.seed,
        "counts": {k: sum(1 for x in per_case if x["change"] == k) for k in ("improved", "worsened", "same")},
        "cases": per_case,
    }


def pairs_with_baseline(s: Session, e: ExperimentRow, ev: EvaluationRow) -> list[adoption.Pair]:
    """이 실험의 기준 A와 후보의 짝. 기준을 다시 쟀으면 가장 최근 것과 견준다.

    A가 지금 쓰는 구성이 아니면 근거로 쓰지 않는다. A보다 나아도 지금 구성보다 나쁠 수 있다."""
    base = next((c for c in _latest_per_label(candidates_of(s, e.id)) if c.label == "A"), None)
    left = s.get(EvaluationRow, base.evaluation_id) if base else None
    if left is None or left.config_hash == ev.config_hash or not adoption.measured(s, left):
        return []
    active = pipelines.get_pipeline(s, e.project_id).active_version_id
    now = s.get(PipelineVersion, active) if active else None
    if now is not None and now.config_hash != left.config_hash:
        return []
    return [(left, ev)]


def reject(s: Session, pid: str, eid: str, cand_id: str, reason: str) -> dict[str, Any]:
    get(s, pid, eid)
    c = s.get(ExperimentCandidateRow, cand_id)
    if c is None or c.experiment_id != eid or c.project_id != pid:
        raise NotFoundError("후보")
    final_test.lock(s)
    detail = {"experiment_id": eid, "candidate_id": c.id, "evaluation_id": c.evaluation_id}
    return adoption.reject(s, pid, c.version_id, "experiment", reason, detail)


def activate(
    s: Session, pid: str, eid: str, cand_id: str, confirm: bool, accept: Collection[str] = ()
) -> dict[str, Any]:
    """사용자 승인 후에만 활성화. 이전 활성 버전을 돌려줘 바로 복원할 수 있게 한다."""
    final_test.lock(s)
    e = get(s, pid, eid)
    _guard_split(s, e.dataset_id, e.split)
    c = s.get(ExperimentCandidateRow, cand_id)
    if c is None or c.experiment_id != eid:
        raise NotFoundError("후보")
    if e.limits.get("cycle_root_id"):
        raise DomainError("CYCLE_REVIEW_REQUIRED", "반복 개선 후보는 독립 검증 후 별도로 적용하세요", status_code=409)
    if e.limits.get("research_run_id"):
        raise DomainError("RESEARCH_REVIEW_REQUIRED", "연구 후보는 연구 에이전트 화면에서 승인하세요", status_code=409)
    if not confirm:
        raise DomainError("CONFIRM_REQUIRED", "활성 버전을 바꾸려면 확인이 필요해요", status_code=409)
    ev = s.get(EvaluationRow, c.evaluation_id)
    job = s.get(Job, ev.job_id) if ev and ev.job_id else None
    if ev is None or not _complete(s, ev, job):
        raise DomainError("CANDIDATE_INCOMPLETE", "전체 문항 평가를 끝낸 후보만 적용할 수 있어요", status_code=409)
    if e.limits.get("acceptance") is not None or e.limits.get("strict_improvement"):
        gate = acceptance_result(s, e, ev.id)
        if not gate["passed"]:
            raise DomainError(
                "ACCEPTANCE_BLOCKED", "설정한 개선 기준을 통과하지 못했어요", status_code=409, details=gate
            )
    p = pipelines.get_pipeline(s, pid)
    previous = p.active_version_id
    if e.limits.get("strict_improvement") and previous != e.limits.get("source_version_id"):
        raise DomainError(
            "CONDITION_MISMATCH", "활성 기준 버전이 달라졌어요 — 개선 실험을 다시 시작하세요", status_code=409
        )
    if e.limits.get("strict_improvement"):  # 자동 개선 후보. 사람이 직접 고른 버전끼리의 비교는 막지 않는다
        now, then = (s.get(PipelineVersion, v) if v else None for v in (previous, c.version_id))
        if then is not None:
            pipelines.refuse_experimental(now.spec if now else None, then.spec)
    pipelines.activate(
        s,
        pid,
        "default",
        c.version_id,
        source="experiment",
        accept=accept,
        pairs=pairs_with_baseline(s, e, ev),
        primary=e.primary_metric,
        needs_evidence=True,
    )
    return {"active_version_id": c.version_id, "previous_version_id": previous}


def list_experiments(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(ExperimentRow).where(ExperimentRow.project_id == pid).order_by(ExperimentRow.created_at.desc())
    )
    return [
        {
            "id": e.id,
            "name": e.name,
            "dataset_id": e.dataset_id,
            "split": e.split,
            "created_at": e.created_at,
            "candidates": len(_latest_per_label(candidates_of(s, e.id))),
        }
        for e in rows
    ]
