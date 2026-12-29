"""Bounded local DEV improvement controller. Each step commits with its next queued job."""

from __future__ import annotations

import copy
import math
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime import improvement_guard
from ..runtime import metrics as M
from ..storage.models_data import EvaluationRow, Job, Pipeline, PipelineVersion
from . import adoption, datasets, evaluations, experiments, final_test, jobs, learning, pipelines


def _condition(ev: EvaluationRow) -> dict[str, Any]:
    return {
        "dataset": ev.dataset_id,
        "split": ev.split,
        "snapshot": ev.snapshot_id,
        "mode": ev.mode,
        "k": ev.k,
        "metrics": sorted(ev.metrics),
        "metric_def_version": ev.metric_def_version,
        "case_ids": sorted(ev.case_ids),
        "case_digest": ev.preflight.get("case_input_sha256"),
        "conversation": ev.preflight.get("conversation", {}),
        "timeout_s": ev.limits.get("timeout_s"),
        "max_cost": ev.limits.get("max_cost"),
        "cache": bool(ev.preflight.get("conditions", {}).get("execution_cache")),
        "persistent_cache": bool(ev.preflight.get("conditions", {}).get("execution_cache_persistent")),
    }


def _values(s: Session, ev: EvaluationRow) -> dict[str, dict]:
    job = s.get(Job, ev.job_id) if ev.job_id else None
    rows = evaluations.results_of(s, ev.id)
    if job is None or job.status != "succeeded" or len(rows) != len(ev.case_ids):
        raise DomainError("CYCLE_INCOMPLETE", "전체 성공 평가가 필요해요", status_code=409)
    if {row.case_id for row in rows} != set(ev.case_ids) or len(set(ev.case_ids)) != len(ev.case_ids):
        raise DomainError("CYCLE_INCOMPLETE", "기준 문항 집합이 일치하지 않아요", status_code=409)
    return {row.case_id: {m: row.values.get(m) for m in ev.metrics} for row in rows}


def _fingerprint(spec: dict[str, Any], snapshot_id: str) -> str:
    raw = copy.deepcopy(spec)
    for node in raw["nodes"]:
        if node["type"] == "source.snapshot":
            node["params"]["snapshot_id"] = snapshot_id
    return pipelines.parse_spec(raw).config_hash()


def _root(s: Session, pid: str, root_id: str) -> Job:
    root = jobs.get_job(s, root_id, pid)
    if root.kind != "learning.cycle_step" or "cycle" not in root.params:
        raise NotFoundError("개선 실행")
    return root


def _save(root: Job, state: dict[str, Any]) -> None:
    root.params = {**root.params, "cycle": state}


def _enqueue(s: Session, root: Job, state: dict[str, Any], phase: str) -> None:
    step = jobs.submit(
        s,
        root.project_id,
        "learning.cycle_step",
        {
            "root_id": root.id,
            "phase": phase,
            "compare_job_id": state.get("compare_job_id"),
            "experiment_id": state.get("experiment_id"),
        },
    )
    state["pending_step"] = step.id
    state["phase"] = phase
    _save(root, state)


def _finish(root: Job, state: dict[str, Any], reason: str) -> None:
    state.update(status="completed", reason=reason, pending_step=None)
    _save(root, state)


def start(s: Session, pid: str, eid: str, max_rounds: int, max_evaluations: int, max_p95_ms: float) -> dict:
    final_test.lock(s)
    if (
        type(max_rounds) is not int
        or not 1 <= max_rounds <= 3
        or type(max_evaluations) is not int
        or not 2 <= max_evaluations <= 24
        or not math.isfinite(max_p95_ms)
        or not 0 < max_p95_ms <= 600000
    ):
        raise DomainError("CYCLE_LIMIT_INVALID", "반복·평가 수·지연 상한을 확인하세요", status_code=422)
    ev = evaluations.get_evaluation(s, pid, eid)
    condition = _condition(ev)
    if (
        ev.mode != "retrieve"
        or ev.split != "dev"
        or not ev.snapshot_id
        or not condition["case_digest"]
        or condition["cache"]
        or condition["persistent_cache"]
        or ev.metric_def_version != M.METRIC_DEF_VERSION
        or ev.preflight.get("conditions", {}).get("external")
        or not datasets.get_dataset(s, pid, ev.dataset_id).frozen
        or not set(M.RETRIEVAL_METRICS).issubset(ev.metrics)
    ):
        raise DomainError("CYCLE_UNSUPPORTED", "잠긴 내부 DEV 검색 평가 및 전체 검색 지표가 필요해요", status_code=422)
    _values(s, ev)
    version = s.get(PipelineVersion, ev.target)
    if version is None or pipelines.get_pipeline(s, pid).active_version_id != version.id:
        raise DomainError("CONDITION_MISMATCH", "활성 버전을 기준으로 평가하세요", status_code=409)
    for job in s.scalars(select(Job).where(Job.project_id == pid, Job.kind == "learning.cycle_step")):
        state = job.params.get("cycle")
        if state and state["status"] == "running":
            if (
                state["origin"] == eid
                and state["max_rounds"] == max_rounds
                and state["max_evaluations"] == max_evaluations
                and state["max_p95_ms"] == max_p95_ms
            ):
                return status(s, pid, job.id)
            raise DomainError("CYCLE_BUSY", "프로젝트의 기존 개선 실행을 먼저 종료하세요", status_code=409)
    root = jobs.submit(s, pid, "learning.cycle_step", {"phase": "plan"})
    state = {
        "status": "running",
        "origin": eid,
        "current": eid,
        "source_version": version.id,
        "condition": condition,
        "embedding_revision": pipelines.local_embedding_revision(),
        "max_rounds": max_rounds,
        "max_evaluations": max_evaluations,
        "max_p95_ms": max_p95_ms,
        "used_evaluations": 0,
        "seen": [_fingerprint(version.spec, ev.snapshot_id)],
        "rounds": [],
        "phase": "plan",
        "pending_step": root.id,
        "recommended_version_id": None,
    }
    root.params = {**root.params, "root_id": root.id, "cycle": state}
    s.flush()
    return status(s, pid, root.id)


def status(s: Session, pid: str, root_id: str) -> dict[str, Any]:
    root = _root(s, pid, root_id)
    state = copy.deepcopy(root.params["cycle"])
    step = s.get(Job, state["pending_step"]) if state.get("pending_step") else None
    if state["status"] == "running" and (step is None or step.status in jobs.TERMINAL):
        state["status"] = "interrupted" if step is not None and step.status == "interrupted" else "blocked"
        state["reason"] = (step.error or {}).get("message", step.status) if step is not None else "제어 작업 누락"
    return {"id": root.id, **state}


def latest(s: Session, pid: str, eid: str) -> dict[str, Any] | None:
    evaluations.get_evaluation(s, pid, eid)
    for j in s.scalars(
        select(Job).where(Job.project_id == pid, Job.kind == "learning.cycle_step").order_by(Job.created_at.desc())
    ):
        if j.params.get("cycle", {}).get("origin") == eid:
            return status(s, pid, j.id)
    return None


def cancel(s: Session, pid: str, root_id: str) -> dict[str, Any]:
    final_test.lock(s)
    root = _root(s, pid, root_id)
    state = copy.deepcopy(root.params["cycle"])
    if state["status"] != "running":
        return status(s, pid, root_id)
    owned = [state.get("pending_step"), state.get("compare_job_id")]
    if state.get("experiment_id"):
        for cand in experiments.candidates_of(s, state["experiment_id"]):
            ev = s.get(EvaluationRow, cand.evaluation_id)
            if ev is not None:
                owned.append(ev.job_id)
    for jid in set(owned) - {None}:
        j = s.get(Job, jid)
        if j is not None and j.project_id == pid and j.status in ("queued", "running"):
            jobs.cancel(s, j.id)
    state.update(status="cancelled", reason="사용자 중단 — 진행 중 항목은 경계까지 실행돼요", pending_step=None)
    _save(root, state)
    return status(s, pid, root_id)


def resume(s: Session, pid: str, root_id: str) -> dict[str, Any]:
    final_test.lock(s)
    root = _root(s, pid, root_id)
    state = copy.deepcopy(root.params["cycle"])
    step = s.get(Job, state.get("pending_step")) if state.get("pending_step") else None
    if state["status"] != "running" or step is None or step.status != "interrupted":
        raise DomainError("CYCLE_RESUME_BLOCKED", "중단된 제어 단계만 재개할 수 있어요", status_code=409)
    _enqueue(s, root, state, state["phase"])
    return status(s, pid, root_id)


def _check(s: Session, pid: str, state: dict[str, Any]) -> tuple[EvaluationRow, EvaluationRow]:
    origin = evaluations.get_evaluation(s, pid, state["origin"])
    current = evaluations.get_evaluation(s, pid, state["current"])
    if (
        _condition(origin) != state["condition"]
        or _condition(current) != state["condition"]
        or pipelines.get_pipeline(s, pid).active_version_id != state["source_version"]
        or pipelines.local_embedding_revision() != state["embedding_revision"]
    ):
        raise DomainError("CONDITION_MISMATCH", "기준 버전·평가 조건·모델 변경으로 중단했어요", status_code=409)
    return origin, current


def _plan(s: Session, root: Job, state: dict[str, Any], current: EvaluationRow) -> None:
    remaining = state["max_evaluations"] - state["used_evaluations"]
    if len(state["rounds"]) >= state["max_rounds"] or remaining < 2:
        _finish(root, state, "반복 또는 평가 횟수 상한 도달")
        return
    try:
        plan = learning.improvement_preview(s, root.project_id, current.id, "auto", 0)
    except DomainError as exc:
        if exc.code not in ("IMPROVEMENT_REVIEW_REQUIRED", "IMPROVEMENT_UNSUPPORTED", "MODEL_UNAVAILABLE"):
            raise
        _finish(root, state, exc.message)
        return
    candidates = [plan["candidates"][0]]
    seen = set(state["seen"])
    tried = {row["strategy"] for row in state["rounds"] if row.get("base_evaluation") == current.id}
    selected = None
    for strategy in dict.fromkeys((plan["strategy"], "architecture")):
        if strategy in tried:
            continue
        if strategy != plan["strategy"]:
            try:
                plan = learning.improvement_preview(s, root.project_id, current.id, strategy, 0)
            except DomainError as exc:
                if exc.code not in ("IMPROVEMENT_UNSUPPORTED", "MODEL_UNAVAILABLE"):
                    raise
                continue
        if plan["approval"]["paid"] or plan["strategy"] not in ("parameter", "architecture"):
            raise DomainError("CYCLE_UNSUPPORTED", "이 반복 실행은 로컬 검색 변경만 지원해요")
        candidates = [plan["candidates"][0]]
        for candidate in plan["candidates"][1:]:
            digest = _fingerprint(candidate["spec"], plan["snapshot_id"])
            if digest not in seen and len(candidates) < remaining:
                candidates.append(candidate)
                seen.add(digest)
        if len(candidates) >= 2:
            selected = strategy
            break
    if selected is None:
        _finish(root, state, "회귀 없는 실측 개선 후보 또는 새로운 검색 구조가 없어요")
        return
    result = learning.prepare_experiment(
        s,
        root.project_id,
        plan["dataset_id"],
        "dev",
        plan["snapshot_id"],
        candidates,
        "자동 개선 비교",
        k=plan["k"],
        primary_metric="ndcg",
        metrics=plan["metrics"],
        limits=plan["limits"],
        source_version_id=state["source_version"],
    )
    experiment = experiments.get(s, root.project_id, result["experiment_id"])
    experiment.limits = {**experiment.limits, "cycle_root_id": root.id}
    state.update(
        experiment_id=experiment.id,
        compare_job_id=result["job_id"],
        expected_versions=result["version_ids"],
        used_evaluations=state["used_evaluations"] + len(candidates),
        seen=sorted(seen),
        strategy=plan["strategy"],
    )
    _enqueue(s, root, state, "select")


def _select(s: Session, root: Job, state: dict[str, Any], origin: EvaluationRow, current: EvaluationRow) -> None:
    compare = jobs.get_job(s, state["compare_job_id"], root.project_id)
    candidates = experiments.candidates_of(s, state["experiment_id"])
    if compare.status != "succeeded" or {c.version_id for c in candidates} != set(state["expected_versions"]):
        _finish(root, state, "후보 준비 실패 또는 누락")
        return
    baseline = _values(s, origin)
    previous = _values(s, current)
    reports = []
    ranked: list[tuple[float, float, str, str]] = []
    for cand in candidates:
        ev = evaluations.get_evaluation(s, root.project_id, cand.evaluation_id)
        if _condition(ev) != state["condition"]:
            raise DomainError("CONDITION_MISMATCH", "후보 평가 조건이 달라요", status_code=409)
        try:
            values = _values(s, ev)
        except DomainError:
            if cand.label == "A":
                _finish(root, state, "기준 A 재실행 실패")
                return
            reports.append(
                {"evaluation_id": ev.id, "version_id": cand.version_id, "accepted": False, "reason": "후보 평가 미완료"}
            )
            continue
        if cand.label == "A":
            if values != previous:
                _finish(root, state, "동일 기준 재실행 결과 불일치")
                return
            continue
        gate = improvement_guard.compare(previous, values, current.case_ids, current.metrics)
        original_gate = improvement_guard.compare(baseline, values, origin.case_ids, origin.metrics)
        gain = sum(len(m["improved_ids"]) for m in gate["metrics"].values())
        sm = evaluations.summary(s, ev)
        p95 = sm["latency_ms"]["p95"]
        accepted = (
            gate["passed"]
            and original_gate["passed"]
            and gain > 0
            and p95 is not None
            and math.isfinite(p95)
            and p95 <= state["max_p95_ms"]
        )
        reports.append(
            {
                "evaluation_id": ev.id,
                "version_id": cand.version_id,
                "accepted": accepted,
                "gate": gate,
                "origin_gate": original_gate,
                "p95_ms": p95,
                "gain": gain,
            }
        )
        if accepted:
            ndcg = sm["metrics"]["ndcg"]["value"]
            recall = sm["metrics"]["recall"]["value"]
            if ndcg is not None and recall is not None:
                ranked.append((ndcg, recall, ev.id, cand.version_id))
    state["rounds"].append(
        {
            "experiment_id": state["experiment_id"],
            "strategy": state["strategy"],
            "base_evaluation": current.id,
            "candidates": reports,
        }
    )
    if not ranked:
        if state["strategy"] == "parameter":
            _enqueue(s, root, state, "plan")
        else:
            _finish(root, state, "회귀 없는 실측 개선 후보 없음")
        return
    _, _, best, version_id = sorted(ranked, key=lambda x: (-x[0], -x[1], x[2]))[0]
    state.update(current=best, recommended_version_id=version_id)
    _enqueue(s, root, state, "plan")


@jobs.handler("learning.cycle_step")
def run_step(ctx: jobs.JobContext) -> None:
    with ctx.db.session() as s:
        final_test.lock(s)
        root = _root(s, ctx.project_id, ctx.params["root_id"])
        state = copy.deepcopy(root.params["cycle"])
        if state["status"] != "running" or state["pending_step"] != ctx.job_id:
            return
        origin, current = _check(s, ctx.project_id, state)
        if state["phase"] == "plan":
            _plan(s, root, state, current)
        else:
            _select(s, root, state, origin, current)


def _review_conditions(state: dict[str, Any], origin: EvaluationRow, left: EvaluationRow, right: EvaluationRow) -> None:
    """A separate frozen DEV pair, never the final test or the tuning questions."""
    source = set(origin.preflight.get("question_hashes") or [])
    review = set(left.preflight.get("question_hashes") or [])
    candidate = set(right.preflight.get("question_hashes") or [])
    if (
        left.target != state["source_version"]
        or right.target != state["recommended_version_id"]
        or left.dataset_id == origin.dataset_id
        or left.split != "dev"
        or left.mode != "retrieve"
        or left.snapshot_id != origin.snapshot_id
        or left.k != origin.k
        or left.metric_def_version != origin.metric_def_version
        or set(left.metrics) != set(origin.metrics)
        or evaluations.comparison_key(left) != evaluations.comparison_key(right)
        or not left.preflight.get("case_input_sha256")
        or not source
        or not review
        or review != candidate
        or len(review) != len(left.case_ids)
        or source.intersection(review)
    ):
        raise DomainError(
            "CYCLE_REVIEW_MISMATCH", "새로운 DEV 문항과 동일 조건의 기준·후보 평가가 필요해요", status_code=409
        )
    for ev in (left, right):
        conditions = ev.preflight.get("conditions") or {}
        if any(conditions.get(key) for key in ("execution_cache", "execution_cache_persistent", "external")):
            raise DomainError("CYCLE_REVIEW_MISMATCH", "캐시·외부 호출 없는 검색 평가가 필요해요", status_code=409)


def _switch(s: Session, pid: str, expected: str, target: str, pair: adoption.Pair | None = None) -> None:
    """pair가 있으면 측정 결과로 적용하는 것이고, 없으면 되돌리기다."""
    pipeline = pipelines.get_pipeline(s, pid)
    version = s.get(PipelineVersion, target)
    if version is None or version.project_id != pid or version.pipeline_id != pipeline.id:
        raise NotFoundError("버전")
    verdict = (
        adoption.authorize(s, pid, version, expected, "cycle", pairs=[pair], needs_evidence=True) if pair else None
    )
    changed = s.execute(
        update(Pipeline)
        .where(Pipeline.id == pipeline.id, Pipeline.active_version_id == expected)
        .values(active_version_id=target)
        .returning(Pipeline.id)
    )
    if changed.scalar_one_or_none() != pipeline.id:
        raise DomainError("CONDITION_MISMATCH", "활성 버전이 변경됐어요. 다른 변경을 덮어쓰지 않아요", status_code=409)
    if verdict is not None:
        adoption.applied(s, pid, version, expected, "cycle", verdict)
    else:
        adoption.record(s, pid, "rollback", "cycle", version, expected)


def adopt(s: Session, pid: str, root_id: str, baseline_id: str, candidate_id: str, confirmed: bool) -> dict[str, Any]:
    final_test.lock(s)
    root = _root(s, pid, root_id)
    state = copy.deepcopy(root.params["cycle"])
    if not confirmed:
        raise DomainError("CONFIRM_REQUIRED", "평가 결과와 활성 버전 변경을 승인하세요", status_code=409)
    if state["status"] != "completed" or not state["recommended_version_id"] or state.get("adoption"):
        raise DomainError("CYCLE_ADOPT_BLOCKED", "완료된 신규 추천 후보만 한 번 적용할 수 있어요", status_code=409)
    origin, winner = _check(s, pid, state)
    if winner.target != state["recommended_version_id"]:
        raise DomainError("CONDITION_MISMATCH", "추천 후보 평가가 일치하지 않아요", status_code=409)
    left = evaluations.get_evaluation(s, pid, baseline_id)
    right = evaluations.get_evaluation(s, pid, candidate_id)
    _review_conditions(state, origin, left, right)
    dataset = datasets.get_dataset(s, pid, left.dataset_id)
    if not dataset.frozen or dataset.split_policy == "official":
        raise DomainError("CYCLE_REVIEW_MISMATCH", "잠긴 별도 내부 DEV 평가셋이 필요해요", status_code=409)
    cases = [c for c in datasets.cases_of(s, dataset.id) if c.review_status == "reviewed" and c.split == "dev"]
    if evaluations.case_digest(cases) != left.preflight["case_input_sha256"] or final_test.used_question_hashes(
        s, pid, final_test.hashes(cases)
    ):
        raise DomainError("CYCLE_REVIEW_MISMATCH", "평가 문항 변경 또는 최종 test 재사용을 확인하세요", status_code=409)
    gate = improvement_guard.compare(_values(s, left), _values(s, right), left.case_ids, left.metrics)
    p95 = evaluations.summary(s, right)["latency_ms"]["p95"]
    if not gate["passed"] or p95 is None or not math.isfinite(p95) or p95 > state["max_p95_ms"]:
        raise DomainError("CYCLE_REVIEW_FAILED", "별도 DEV 회귀 또는 지연 기준을 통과하지 못했어요", status_code=409)
    for ev in (left, right):
        version = s.get(PipelineVersion, ev.target)
        if version is None or version.config_hash != ev.config_hash:
            raise DomainError("CONDITION_MISMATCH", "평가 버전이 일치하지 않아요", status_code=409)
        index = pipelines.find_index(s, pid, ev.snapshot_id, version.offline_hash)
        if index is None or index.id != ev.index_id:
            raise DomainError("CONDITION_MISMATCH", "평가한 색인이 변경됐어요", status_code=409)
    now, then = (s.get(PipelineVersion, state[k]) for k in ("source_version", "recommended_version_id"))
    if then is not None:
        pipelines.refuse_experimental(now.spec if now else None, then.spec)
    _switch(s, pid, state["source_version"], state["recommended_version_id"], (left, right))
    state["adoption"] = {
        "status": "active",
        "baseline_evaluation_id": left.id,
        "candidate_evaluation_id": right.id,
        "previous_version_id": state["source_version"],
        "active_version_id": state["recommended_version_id"],
        "p95_ms": p95,
        "gate": gate,
    }
    _save(root, state)
    return status(s, pid, root_id)


def rollback(s: Session, pid: str, root_id: str, confirmed: bool) -> dict[str, Any]:
    final_test.lock(s)
    root = _root(s, pid, root_id)
    state = copy.deepcopy(root.params["cycle"])
    adoption = state.get("adoption") or {}
    if not confirmed:
        raise DomainError("CONFIRM_REQUIRED", "이전 버전 복원을 승인하세요", status_code=409)
    if adoption.get("status") != "active":
        raise DomainError("CYCLE_ROLLBACK_BLOCKED", "이 반복 개선으로 적용한 버전이 없어요", status_code=409)
    _switch(s, pid, adoption["active_version_id"], adoption["previous_version_id"])
    adoption["status"] = "rolled_back"
    state["adoption"] = adoption
    _save(root, state)
    return status(s, pid, root_id)
