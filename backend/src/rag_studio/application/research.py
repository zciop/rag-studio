"""Nebius 연구 에이전트(P0-03): 기존 엔진을 순서대로 부르는 조정 계층.

목적 분석 → 자료 프로필 → 후보 설계 → 실행 가능성 검사 → 기준선·후보 실측 → 실패 증거 → 가설 → 제한된 변경
→ 재평가 → (별도 DEV 검토) → 승인 대기. 색인·평가·실험은 기존 작업이 실행하고, 여기서는 다음 단계만 정한다.

- 모델은 research_plan.options()의 번호만 고를 수 있다. 채택 여부는 모델이 아니라 실측과 회귀 기준이 정한다.
- 잠긴 DEV 문항만 읽는다. test 문항·정답·근거 원문은 모델에 보내지 않는다.
- 활성 버전은 사용자가 승인할 때만 바뀐다.
"""

from __future__ import annotations

import copy
import time
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..domain import research as R
from ..domain.providers import ProvidersSettings
from ..errors import DomainError, NotFoundError
from ..runtime import design_advisor, improvement_guard, llm
from ..runtime.nodes import validate_spec
from ..secret_patterns import PATTERNS
from ..storage.db import Database
from ..storage.models_data import (
    EvaluationRow,
    Job,
    Pipeline,
    PipelineVersion,
    ResearchRunRow,
    ResearchStepRow,
    Snapshot,
)
from . import (
    adoption,
    budget,
    datasets,
    evaluations,
    experiments,
    final_test,
    improvement_cycle,
    jobs,
    learning,
    pipelines,
    snapshots,
)
from . import research_models as models
from . import research_plan as plan
from .projects import get_project
from .settings_service import get_section

STEP_JOB = "research.step"
UNREVIEWED = "시간 한도나 중단 때문에 별도 문항 검토를 끝내지 못했어요"
NOT_REVIEWED = ("RESEARCH_TIME_LIMIT", "APP_STOPPED")  # 후보 탓이 아닌 미실행 사유
# 사용자가 외부 제공자를 고를 때 화면에 그대로 보여 주는 전송 범위. 여기 없는 것은 보내지 않는다.
SENT_FIELDS = (
    "purpose",
    "data_profile",
    "pipeline_settings",
    "dev_questions",
    "failure_labels",
    "metric_values",
)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


# ---------------------------------------------------------------- 시작 전 점검


def _planner(s: Session, pid: str, planner: R.Planner, limits: R.Limits, confirm_cost: bool) -> dict[str, Any]:
    """제공자·단가를 시작 시점으로 고정한다. 허용되지 않으면 DomainError(호출 없음)."""
    if planner.kind != "provider":
        return {"kind": planner.kind}
    assert planner.provider_id is not None and planner.model is not None
    provider = budget.provider(s, planner.provider_id)
    try:
        for feature in ("structured_output", "streaming"):
            llm.require_feature(provider.kind, feature)
    except llm.LLMError as exc:
        raise DomainError(exc.code, exc.message, status_code=422) from exc
    prompt = "x" * int(models.CONTEXT_TOKENS * 1.5)
    info = budget.gate(s, pid, provider, planner.model, prompt, models.MAX_TOKENS, True)
    price = budget.price_of(s, provider, planner.model) if provider.paid else None
    out: dict[str, Any] = {
        "kind": "provider",
        "provider": provider.model_dump(mode="json"),
        "model": planner.model,
        "price": price.model_dump(mode="json") if price else None,
        "price_version": models.price_version(price.model_dump(mode="json")) if price else None,
        "confirm_cost": confirm_cost,
        "max_cost_estimate": round(info["estimate"] * limits.max_model_calls, 2) if provider.paid else 0.0,
    }
    if provider.paid:
        if limits.max_cost <= 0:
            raise DomainError(
                "RESEARCH_COST_REQUIRED", "외부 모델을 쓰려면 이 연구의 비용 한도를 적으세요", status_code=402
            )
        if limits.max_cost > budget.remaining_budget(s, pid):
            raise DomainError("BUDGET_EXCEEDED", "연구 비용 한도가 남은 예산보다 커요", status_code=402)
    return out


def _dev_cases(s: Session, pid: str, did: str, mode: str, label: str) -> list[Any]:
    d = datasets.get_dataset(s, pid, did)
    cases = [c for c in datasets.cases_of(s, d.id) if c.review_status == "reviewed" and c.split == "dev"]
    if not d.frozen or not cases:
        raise DomainError("DATASET_NOT_READY", f"{label}: 잠긴 평가셋의 검수된 dev 문항이 필요해요", status_code=409)
    if mode == "retrieve" and not any(c.answerable and c.gold_locators for c in cases):
        raise DomainError("NO_GOLD", f"{label}: 정답 근거를 지정한 문항이 필요해요", status_code=409)
    if final_test.used_question_hashes(s, pid, final_test.hashes(cases)):
        raise DomainError("FINAL_TEST_USED", f"{label}: 최종 평가에 쓴 질문이 들어 있어요", status_code=409)
    return cases


def _baseline(
    s: Session, pid: str, body: R.ResearchInput | R.OptimizeInput
) -> tuple[str | None, dict[str, Any] | None, str]:
    """(활성 버전 ID, 기준 구성, 스냅샷 ID). 활성 버전이 없으면 기준 구성은 설계 단계에서 정한다."""
    pipeline = pipelines.get_pipeline(s, pid)
    version = s.get(PipelineVersion, pipeline.active_version_id) if pipeline.active_version_id else None
    raw = version.spec if version else pipelines.guided_template()
    snap = pipelines.resolve_snapshot(s, pid, pipelines.parse_spec(raw), body.snapshot_id)
    if version is None:
        return None, None, snap.id
    if body.mode == "answer":
        answer = next((n for n in raw["nodes"] if n["type"].startswith("answer.")), None)
        if answer is None:
            raise DomainError(
                "ANSWER_NODE_MISSING", "활성 구성에 답변 노드가 없어요 — 검색만 연구하세요", status_code=409
            )
        # 답변 생성까지 유료 모델로 반복하면 비용이 문항 수만큼 늘어난다. 별도 승인 실험에서만 한다.
        learning._answer_providers(s, pid, raw)
    if not learning._local_only(raw):
        raise DomainError("MODEL_UNAVAILABLE", "활성 구성의 임베딩 모델을 먼저 설치하세요", status_code=409)
    return version.id, copy.deepcopy(raw), snap.id


def prepare(s: Session, pid: str, body: R.ResearchInput, confirm_cost: bool = True) -> dict[str, Any]:
    get_project(s, pid)
    if s.info.get("remote"):
        raise DomainError("REMOTE_LOCAL_REQUIRED", "연구 에이전트는 로컬에서만 실행해요", status_code=409)
    if any(p.search(body.purpose) for p in PATTERNS.values()):
        raise DomainError("RESEARCH_SECRET", "목적에 비밀값처럼 보이는 문자열이 있어요", status_code=422)
    cases = _dev_cases(s, pid, body.dataset_id, body.mode, "연구용 평가셋")
    review = []
    if body.review_dataset_id:
        review = _dev_cases(s, pid, body.review_dataset_id, body.mode, "검토용 평가셋")
        if final_test.hashes(cases) & final_test.hashes(review):
            raise DomainError("REVIEW_OVERLAP", "검토용 평가셋에 연구에서 본 질문이 들어 있어요", status_code=409)
    active, spec, snapshot_id = _baseline(s, pid, body)
    return {
        "input": body.model_dump(mode="json", include=set(R.ResearchInput.model_fields)),
        "planner": _planner(s, pid, body.planner, body.limits, confirm_cost),
        "source_version_id": active,
        "baseline_spec": spec,
        "source_revisions": sorted(snapshots.current_revisions(s, pid)),
        "snapshot_id": snapshot_id,
        "dev_cases": len(cases),
        "review_cases": len(review),
        "language": get_project(s, pid).language,
    }


def preflight(s: Session, pid: str, body: R.ResearchInput) -> dict[str, Any]:
    """실행하지 않고 무엇을 얼마나 할지, 무엇이 막는지 알려 준다."""
    out: dict[str, Any] = {"ready": False, "blocker": None, "limits": body.limits.model_dump()}
    try:
        cfg = prepare(s, pid, body)
    except DomainError as exc:
        get_project(s, pid)
        return {**out, "blocker": {"code": exc.code, "message": exc.message}}
    source = models.source_of(cfg["planner"])
    return {
        **out,
        "ready": True,
        "source": source,
        "sends": list(SENT_FIELDS) if source == "external" else [],
        "max_cost_estimate": cfg["planner"].get("max_cost_estimate", 0.0),
        "price_version": cfg["planner"].get("price_version"),
        "dev_cases": cfg["dev_cases"],
        "review_cases": cfg["review_cases"],
        "max_case_runs": body.limits.max_evaluations * cfg["dev_cases"] + 2 * cfg["review_cases"],
        "baseline": "active" if cfg["source_version_id"] else "recommended",
    }


def planners(s: Session) -> list[dict[str, Any]]:
    """고를 수 있는 분석 방식과 어댑터가 지원하는 기능. 막힌 이유를 숨기지 않는다."""
    blocked = get_section(s, "security").get("external_transfer", "block") == "block"
    out: list[dict[str, Any]] = [
        {"kind": "rules", "source": "rules", "available": True, "reason": None, "features": None},
        {"kind": "mock", "source": "mock", "available": True, "reason": None, "features": None},
    ]
    for p in ProvidersSettings.model_validate(get_section(s, "providers")).items:
        features = llm.FEATURES[p.kind]
        reason = None
        if features["structured_output"] == "unsupported" or not features["streaming"]:
            reason = "CAPABILITY_UNSUPPORTED"
        elif not p.enabled:
            reason = "PROVIDER_DISABLED"
        elif p.paid and blocked:
            reason = "EXTERNAL_BLOCKED"
        out.append(
            {
                "kind": "provider",
                "provider_id": p.id,
                "source": "external" if p.paid else "local",
                "available": reason is None,
                "reason": reason,
                "features": features,
            }
        )
    return out


# ---------------------------------------------------------------- 저장·조회


def _get(s: Session, pid: str, rid: str) -> ResearchRunRow:
    run = s.get(ResearchRunRow, rid)
    if run is None or run.project_id != pid:
        raise NotFoundError("연구 실행")
    return run


def _step(
    s: Session,
    run: ResearchRunRow,
    kind: str,
    source: str,
    detail: dict[str, Any],
    outcome: models.Outcome | None = None,
) -> None:
    seq = (s.scalar(select(func.max(ResearchStepRow.seq)).where(ResearchStepRow.run_id == run.id)) or 0) + 1
    model = None
    if outcome is not None and outcome.source != "rules":
        model = {
            "source": outcome.source,
            "used": outcome.value is not None,
            "error": outcome.error,
            "prompt_sha256": outcome.prompt_sha256,
            **outcome.usage,
        }
    s.add(
        ResearchStepRow(
            id=jobs.new_id("rst"),
            project_id=run.project_id,
            run_id=run.id,
            seq=seq,
            kind=kind,
            source=source,
            detail=detail,
            model=model,
        )
    )
    s.flush()


def _with_calls(run: ResearchRunRow, state: dict[str, Any]) -> dict[str, Any]:
    """호출 기록은 부를 때마다 바로 저장한다. 그 전에 복사한 state로 덮어쓰지 않게 저장된 값을 쓴다."""
    return {**state, "calls": run.state.get("calls", [])}


def _enqueue(s: Session, run: ResearchRunRow, state: dict[str, Any], phase: str, **wait: Any) -> None:
    job = jobs.submit(s, run.project_id, STEP_JOB, {"run_id": run.id, "phase": phase, **wait})
    run.state = {**_with_calls(run, state), "phase": phase, "pending_step": job.id, "wait": wait, "paused": False}


def _finish(s: Session, run: ResearchRunRow, state: dict[str, Any], status: str, reason: str) -> None:
    run.status, run.ended_at = status, jobs.now()
    run.state = {**_with_calls(run, state), "reason": reason, "pending_step": None, "paused": False}
    _step(s, run, "finish", "engine", {"status": status, "reason": reason})


def _usage(run: ResearchRunRow) -> dict[str, Any]:
    """실제로 보낸 호출의 합계. 답을 받기 전에 앱이 꺼진 호출은 0이 아니라 미측정으로 센다."""
    calls = [c for c in run.state.get("calls", []) if c["sent"]]
    known = [c["tokens_in"] for c in calls if c["tokens_in"] is not None]
    known_out = [c["tokens_out"] for c in calls if c["tokens_out"] is not None]
    costs = [c["cost"] for c in calls]
    return {
        "model_calls": len(calls),
        "external_calls": len(calls) if models.source_of(run.config["planner"]) == "external" else 0,
        "tokens_in": sum(known) if known else None,
        "tokens_out": sum(known_out) if known_out else None,
        "cost": None if any(c is None for c in costs) else round(sum(costs), 6),
    }


def _follows_latest(spec: dict[str, Any] | None) -> bool:
    """기준 구성이 스냅샷을 정하지 않아 늘 최신 자료를 쓰는지. 추천안은 평가한 자료에 고정돼 있어 적용하면 달라진다."""
    nodes = (spec or {}).get("nodes", [])
    return any(n["type"] == "source.snapshot" and not n.get("params", {}).get("snapshot_id") for n in nodes)


def sources_changed(s: Session, pid: str, cfg: dict[str, Any]) -> bool:
    """기준 구성이 지금 쓰는 자료가 연구를 시작할 때와 다른지. 내용이 같은 스냅샷을 다시 만든 것은 바뀐 것이 아니다."""
    if cfg.get("source_revisions") is not None and set(cfg["source_revisions"]) != snapshots.current_revisions(s, pid):
        return True  # 아직 스냅샷으로 만들지 않은 자료도 바뀐 자료다
    if not cfg.get("baseline_spec"):
        return False
    before = s.get(Snapshot, cfg["snapshot_id"])
    now = pipelines.resolve_snapshot(s, pid, pipelines.parse_spec(cfg["baseline_spec"]), None)
    if before is None:
        return True
    return now.id != before.id and (now.content_hash, now.chunk_config_hash) != (
        before.content_hash,
        before.chunk_config_hash,
    )


def out(s: Session, run: ResearchRunRow, *, detail: bool = True) -> dict[str, Any]:
    state = run.state
    status, reason = run.status, state.get("reason")
    if status == "running" and state.get("paused"):
        status, reason = "interrupted", "앱이 꺼져 평가가 중단됐어요. 이어서 하면 남은 문항부터 실행해요"
    elif status == "running":
        step = s.get(Job, state.get("pending_step") or "")
        if step is None or step.status in jobs.TERMINAL:
            interrupted = step is not None and step.status == "interrupted"
            status = "interrupted" if interrupted else "failed"
            reason = (step.error or {}).get("message", step.status) if step is not None else "제어 작업 누락"
    cfg = run.config
    base: dict[str, Any] = {
        "id": run.id,
        "kind": run.kind,
        "status": status,
        "reason": reason,
        "phase": state.get("phase"),
        "purpose": cfg["input"]["purpose"],
        "source": models.source_of(cfg["planner"]),
        "model": cfg["planner"].get("model"),
        "created_at": run.created_at,
        "ended_at": run.ended_at,
    }
    if not detail:
        return base
    steps = s.scalars(select(ResearchStepRow).where(ResearchStepRow.run_id == run.id).order_by(ResearchStepRow.seq))
    keys = ("used_evaluations", "rounds", "hypotheses", "recommended_version_id", "recommended_diff", "review")
    if run.kind == "optimize":
        keys += ("stages", "stage", "pareto")
    return {
        **base,
        "input": cfg["input"],
        "dev_cases": cfg.get("dev_cases"),
        "review_cases": cfg.get("review_cases"),
        "source_version_id": cfg.get("source_version_id"),
        **{k: state.get(k) for k in keys},
        "adoption": state.get("adoption"),
        "pins_snapshot": _follows_latest(cfg.get("baseline_spec")),
        "sources_changed": status == "awaiting_approval" and sources_changed(s, run.project_id, cfg),
        "deadline_at": state.get("deadline_at"),
        "usage": _usage(run),
        "steps": [
            {
                "seq": x.seq,
                "kind": x.kind,
                "source": x.source,
                "detail": x.detail,
                "model": x.model,
                "created_at": x.created_at,
            }
            for x in steps
        ],
    }


def get(s: Session, pid: str, rid: str) -> dict[str, Any]:
    return out(s, _get(s, pid, rid))


def list_runs(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(ResearchRunRow).where(ResearchRunRow.project_id == pid).order_by(ResearchRunRow.created_at.desc())
    )
    return [out(s, r, detail=False) for r in rows]


def _require_idle(s: Session, pid: str) -> None:
    for run in s.scalars(
        select(ResearchRunRow).where(ResearchRunRow.project_id == pid, ResearchRunRow.status == "running")
    ):
        if out(s, run, detail=False)["status"] in ("running", "interrupted"):
            raise DomainError("RESEARCH_BUSY", "진행 중인 연구를 먼저 끝내거나 취소하세요", status_code=409)


def start(s: Session, pid: str, body: R.ResearchStart) -> dict[str, Any]:
    if not body.confirmed:
        raise DomainError("CONFIRM_REQUIRED", "연구 한도와 전송 범위를 확인하세요", status_code=409)
    final_test.lock(s)
    _require_idle(s, pid)
    cfg = prepare(s, pid, body, body.confirm_cost)
    if models.source_of(cfg["planner"]) == "external" and not body.confirm_cost:
        raise DomainError("COST_CONFIRM_REQUIRED", "외부 전송과 비용 한도를 승인하세요", status_code=409)
    deadline = _iso(jobs.now() + timedelta(minutes=body.limits.max_minutes))
    run = ResearchRunRow(id=jobs.new_id("res"), project_id=pid, kind="improve", status="running", config=cfg, state={})
    s.add(run)
    s.flush()
    state = {
        "deadline_at": deadline,
        "used_evaluations": 0,
        "calls": [],
        "seen": [],
        "rounds": [],
        "hypotheses": [],
        "recommended_version_id": None,
    }
    _enqueue(s, run, state, "design")
    return out(s, run)


def diagnose(s: Session, pid: str, body: R.DiagnoseInput) -> dict[str, Any]:
    """이미 끝난 평가 하나를 읽기만 하고 원인을 정리한다. 외부 RAG 평가도 된다. 구성은 바꾸지 않는다."""
    final_test.lock(s)
    _require_idle(s, pid)
    ev = evaluations.get_evaluation(s, pid, body.evaluation_id)
    if ev.split != "dev" or not ev.ended_at or len(evaluations.results_of(s, ev.id)) != len(ev.case_ids):
        raise DomainError("DIAGNOSE_UNSUPPORTED", "끝까지 실행한 DEV 평가만 진단할 수 있어요", status_code=422)
    if any(p.search(body.purpose) for p in PATTERNS.values()):
        raise DomainError("RESEARCH_SECRET", "목적에 비밀값처럼 보이는 문자열이 있어요", status_code=422)
    planner = _planner(s, pid, body.planner, body.limits, body.confirm_cost)
    if models.source_of(planner) == "external" and not body.confirm_cost:
        raise DomainError("COST_CONFIRM_REQUIRED", "외부 전송과 비용 한도를 승인하세요", status_code=409)
    cfg = {
        "input": body.model_dump(mode="json", exclude={"confirm_cost"}),
        "planner": planner,
        "dev_cases": len(ev.case_ids),
        "language": get_project(s, pid).language,
    }
    run = ResearchRunRow(id=jobs.new_id("res"), project_id=pid, kind="diagnose", status="running", config=cfg, state={})
    s.add(run)
    s.flush()
    deadline = _iso(jobs.now() + timedelta(minutes=body.limits.max_minutes))
    _enqueue(s, run, {"deadline_at": deadline, "calls": [], "hypotheses": []}, "diagnose")
    return out(s, run)


def _waited(s: Session, pid: str, wait: dict[str, Any]) -> list[Job]:
    """이 단계가 기다리는 색인·비교·평가 작업."""
    ids: list[str | None] = [*wait.get("job_ids", [])]
    compare = s.get(Job, wait.get("compare_job_id") or "")
    if compare is not None:
        ids += [*compare.params.get("index_job_ids", []), compare.id]
    if wait.get("experiment_id"):
        for cand in experiments.candidates_of(s, wait["experiment_id"]):
            ev = s.get(EvaluationRow, cand.evaluation_id)
            ids.append(ev.job_id if ev else None)
    found = [s.get(Job, jid) for jid in dict.fromkeys(ids) if jid]
    return [j for j in found if j is not None and j.project_id == pid]


def cancel(s: Session, pid: str, rid: str) -> dict[str, Any]:
    final_test.lock(s)
    run = _get(s, pid, rid)
    if run.status != "running":
        return out(s, run)
    state = copy.deepcopy(run.state)
    step = s.get(Job, state.get("pending_step") or "")
    for job in [*([step] if step else []), *_waited(s, pid, state.get("wait") or {})]:
        if job.status in ("queued", "running"):
            jobs.cancel(s, job.id)
    used = state["phase"] == "opt_final"
    note = ". 최종 평가를 시작한 뒤라 이 test 문항은 다시 쓸 수 없어요" if used else ""
    _finish(s, run, state, "cancelled", f"사용자가 취소했어요{note}")
    return out(s, run)


def _aware(x: datetime) -> datetime:
    return x if x.tzinfo else x.replace(tzinfo=UTC)


def _extend_deadline(s: Session, run: ResearchRunRow, state: dict[str, Any], alive: list[datetime]) -> None:
    """앱이 꺼져 있던 시간은 연구 시간 한도에서 뺀다. 이미 뺀 시각(clock_at)보다 앞은 다시 세지 않는다."""
    now = jobs.now()
    if state.get("clock_at"):
        alive = [*alive, datetime.fromisoformat(state["clock_at"])]
    state["clock_at"] = _iso(now)
    if not alive:
        return
    away = max(now - max(_aware(x) for x in alive), timedelta(0))
    deadline = _iso(datetime.fromisoformat(state["deadline_at"]) + away)
    state["deadline_at"] = deadline
    rows = [s.get(EvaluationRow, x) for x in (state.get("review_evaluations") or {}).values()]
    experiment_id = (state.get("wait") or {}).get("experiment_id")
    if experiment_id:
        e = experiments.get(s, run.project_id, experiment_id)
        e.limits = {**e.limits, "deadline_at": deadline}
        rows += [s.get(EvaluationRow, c.evaluation_id) for c in experiments.candidates_of(s, e.id)]
    for ev in rows:
        if ev is not None and not ev.ended_at:
            ev.preflight = {**ev.preflight, "deadline_at": deadline}


def recover(db: Database) -> None:
    """앱 시작 시 작업자를 켜기 전에 호출한다.

    대기 중이던 평가는 사용자가 '이어서 하기'를 누르기 전에 곧바로 실행되므로, 꺼져 있던 시간을 여기서 먼저 뺀다.
    """
    with db.session() as s:
        runs = list(s.scalars(select(ResearchRunRow).where(ResearchRunRow.status == "running")))
        if not runs:
            return
        seen = s.execute(
            select(
                func.max(Job.created_at), func.max(Job.started_at), func.max(Job.heartbeat_at), func.max(Job.ended_at)
            )
        ).one()
        for run in runs:
            state = copy.deepcopy(run.state)
            step = s.get(Job, state.get("pending_step") or "")
            work = [*([step] if step else []), *_waited(s, run.project_id, state.get("wait") or {})]
            # 이미 멈춰 있던 연구는 다른 작업의 활동과 상관없이 멈춘 때부터 센다.
            paused = [j.ended_at for j in work if j.status == "interrupted" and j.ended_at]
            _extend_deadline(s, run, state, paused or [x for x in seen if x is not None])
            run.state = state


def resume(s: Session, pid: str, rid: str) -> dict[str, Any]:
    """앱이 꺼져 멈춘 단계와 평가만 다시 접수한다. 이미 끝난 단계와 문항은 다시 하지 않는다."""
    final_test.lock(s)
    run = _get(s, pid, rid)
    if out(s, run, detail=False)["status"] != "interrupted":
        raise DomainError("RESEARCH_RESUME_BLOCKED", "중단된 연구만 이어서 할 수 있어요", status_code=409)
    state = copy.deepcopy(run.state)
    wait = copy.deepcopy(state.get("wait") or {})
    waited = _waited(s, pid, wait)
    stopped = [j for j in waited if j.status == "interrupted"]
    step = s.get(Job, state.get("pending_step") or "")
    away = [j.ended_at or j.heartbeat_at or j.started_at or j.created_at for j in stopped or ([step] if step else [])]
    _extend_deadline(s, run, state, away)
    finals = set((state.get("review_evaluations") or {}).values()) if state["phase"] == "opt_final" else set()
    renewed = {
        j.id: jobs.retry(s, j.id, final_of_research=j.params.get("evaluation_id") in finals).id
        for j in stopped
        if j.kind != "learning.compare"
    }
    compare = next((j for j in waited if j.id == wait.get("compare_job_id")), None)
    if compare is not None and compare.status in jobs.TERMINAL and compare.status != "succeeded":
        # 이미 접수한 후보는 건너뛰므로 같은 비교를 다시 접수해도 평가가 겹치지 않는다.
        params = copy.deepcopy(compare.params)
        params["index_job_ids"] = [renewed.get(x, x) for x in params.get("index_job_ids", [])]
        wait["compare_job_id"] = jobs.submit(s, pid, compare.kind, params, retry_of=compare.id).id
    if "job_ids" in wait:
        wait["job_ids"] = [renewed.get(x, x) for x in wait["job_ids"]]
    _enqueue(s, run, state, state["phase"], **wait)
    return out(s, run)


# ---------------------------------------------------------------- 승인·되돌리기


def _switch(
    s: Session,
    pid: str,
    expected: str | None,
    target: str | None,
    pairs: Sequence[adoption.Pair] | None = None,
    accept: Collection[str] = (),
) -> None:
    """pairs가 있으면 측정 결과로 적용하는 것이고, 없으면 되돌리기다."""
    pipeline = pipelines.get_pipeline(s, pid)
    version = s.get(PipelineVersion, target) if target else None
    verdict = None
    if version is not None and pairs is not None:
        verdict = adoption.authorize(
            s, pid, version, expected, "research", accept=accept, pairs=pairs, needs_evidence=True
        )
    changed = s.execute(
        update(Pipeline)
        .where(
            Pipeline.id == pipeline.id,
            Pipeline.active_version_id.is_(None) if expected is None else Pipeline.active_version_id == expected,
        )
        .values(active_version_id=target)
        .returning(Pipeline.id)
    )
    if changed.scalar_one_or_none() != pipeline.id:
        raise DomainError("CONDITION_MISMATCH", "활성 버전이 바뀌었어요. 다른 변경을 덮어쓰지 않아요", status_code=409)
    if version is not None and verdict is not None:
        adoption.applied(s, pid, version, expected, "research", verdict, accept)
    else:
        adoption.record(s, pid, "rollback", "research", version, expected)


def approve(s: Session, pid: str, rid: str, body: R.ApproveInput) -> dict[str, Any]:
    final_test.lock(s)
    run = _get(s, pid, rid)
    if run.status != "awaiting_approval":
        raise DomainError("RESEARCH_APPROVE_BLOCKED", "승인을 기다리는 연구가 아니에요", status_code=409)
    if not body.confirmed:
        raise DomainError("CONFIRM_REQUIRED", "평가 결과와 활성 버전 변경을 승인하세요", status_code=409)
    state = copy.deepcopy(run.state)
    if not state.get("review") and not body.accept_unreviewed:
        raise DomainError(
            "UNREVIEWED_CONFIRM_REQUIRED", "별도 문항으로 검토하지 않은 결과라는 점을 확인하세요", status_code=409
        )
    if sources_changed(s, pid, run.config):
        raise DomainError(
            "EVIDENCE_STALE", "평가한 뒤에 자료가 바뀌어 이 승인은 쓸 수 없어요. 다시 연구하세요", status_code=409
        )
    target = state["recommended_version_id"]
    version = s.get(PipelineVersion, target)
    best = evaluations.get_evaluation(s, pid, state["current_evaluation_id"])
    if version is None or version.project_id != pid or best.config_hash != version.config_hash:
        raise DomainError("CONDITION_MISMATCH", "추천 버전과 평가 기록이 맞지 않아요", status_code=409)
    index = pipelines.find_index(s, pid, best.snapshot_id or "", version.offline_hash)
    if index is None or index.id != best.index_id:
        raise DomainError("CONDITION_MISMATCH", "평가한 색인이 바뀌었어요. 다시 연구하세요", status_code=409)
    previous = run.config["source_version_id"]
    now = s.get(PipelineVersion, previous) if previous else None
    pipelines.refuse_experimental(now.spec if now else None, version.spec)
    sides = [(state["origin_evaluation_id"], best.id)] if state.get("origin_evaluation_id") else []
    if state.get("review"):
        sides.append((state["review_evaluations"]["baseline"], state["review_evaluations"]["candidate"]))
    found = [(evaluations.get_evaluation(s, pid, a), evaluations.get_evaluation(s, pid, b)) for a, b in sides]
    # 최종 문항으로 잰 결과가 있으면 best는 최종 평가라 탐색 때의 기준과 조건이 다르다. 견줄 수 있는 짝만 쓴다.
    pairs = [p for p in found if adoption.condition(s, p[0]) == adoption.condition(s, p[1])]
    _switch(s, pid, previous, target, pairs, accept=body.accept)
    state["adoption"] = {"status": "active", "previous_version_id": previous, "active_version_id": target}
    run.status, run.state = "approved", state
    _step(s, run, "approve", "engine", {**state["adoption"], "reviewed": bool(state.get("review"))})
    return out(s, run)


def rollback(s: Session, pid: str, rid: str, confirmed: bool) -> dict[str, Any]:
    final_test.lock(s)
    run = _get(s, pid, rid)
    if run.status != "approved":
        raise DomainError("RESEARCH_ROLLBACK_BLOCKED", "이 연구로 적용한 버전이 없어요", status_code=409)
    if not confirmed:
        raise DomainError("CONFIRM_REQUIRED", "이전 버전 복원을 승인하세요", status_code=409)
    state = copy.deepcopy(run.state)
    adoption = state["adoption"]
    _switch(s, pid, adoption["active_version_id"], adoption["previous_version_id"])
    adoption["status"] = "rolled_back"
    run.status, run.state = "rolled_back", state
    _step(s, run, "rollback", "engine", adoption)
    return out(s, run)


# ---------------------------------------------------------------- 단계 실행


class _Run:
    """단계 하나의 실행 문맥. 모델을 부르는 동안에는 DB 트랜잭션을 열어 두지 않는다."""

    def __init__(self, ctx: jobs.JobContext) -> None:
        self.ctx, self.db, self.pid, self.rid = ctx, ctx.db, ctx.project_id, ctx.params["run_id"]
        with self.db.session() as s:
            run = _get(s, self.pid, self.rid)
            self.live = run.status == "running" and run.state.get("pending_step") == ctx.job_id
            self.kind = run.kind
            self.cfg, self.state = copy.deepcopy(run.config), copy.deepcopy(run.state)
        self.input = self.cfg["input"]
        self.limits = (R.Limits if self.kind != "optimize" else R.OptimizeLimits).model_validate(self.input["limits"])
        left = (datetime.fromisoformat(self.state["deadline_at"]) - jobs.now()).total_seconds()
        self.deadline = time.monotonic() + left
        self._checked, self._cancelled = 0.0, False

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.deadline

    def cancelled(self) -> bool:
        """조각마다 불리므로 DB는 0.5초에 한 번만 본다."""
        if not self._cancelled and time.monotonic() - self._checked >= 0.5:
            self._checked = time.monotonic()
            with self.db.session() as s:
                self._cancelled = _get(s, self.pid, self.rid).status != "running"
        return self._cancelled

    def _begin(self, record: dict[str, Any]) -> bool:
        """보내기 전에 호출을 저장한다. 앱이 꺼져도 호출 수와 비용 한도를 넘겨 다시 쓰지 않는다."""
        with self.db.session() as s:
            final_test.lock(s)
            run = _get(s, self.pid, self.rid)
            calls = run.state.get("calls", [])
            if len(calls) >= self.limits.max_model_calls:
                return False
            run.state = {**run.state, "calls": [*calls, dict(record)]}
        return True

    def _end(self, record: dict[str, Any]) -> None:
        with self.db.session() as s:
            final_test.lock(s)
            run = _get(s, self.pid, self.rid)
            run.state = {**run.state, "calls": [*run.state["calls"][:-1], dict(record)]}

    def ask(
        self,
        kind: str,
        data: dict[str, Any],
        schema: dict[str, Any],
        model: type[Any],
        check: Callable[[Any], None] | None = None,
    ) -> models.Outcome:
        with self.db.session() as s:
            spent = _usage(_get(s, self.pid, self.rid))["cost"]
        outcome = models.ask(
            self.db,
            self.pid,
            self.cfg["planner"],
            kind,
            data,
            schema,
            model,
            language=self.cfg["language"],
            deadline=self.deadline,
            call_timeout=self.limits.call_timeout_s,
            # 이전 호출의 실제 비용을 모르면 남은 한도를 0으로 본다.
            max_cost=0.0 if spent is None else self.limits.max_cost - spent,
            begin=self._begin,
            end=self._end,
            cancelled=self.cancelled,
            mock=plan.mock_reply,
            check=check,
        )
        self._checked = 0.0
        if self.cancelled():
            raise jobs.Cancelled()
        return outcome

    def session(self) -> Any:
        return self.db.session()

    def open(self, s: Session) -> ResearchRunRow:
        """쓰기 직전에 다시 확인한다. 그사이 취소됐으면 아무것도 저장하지 않는다."""
        final_test.lock(s)
        run = _get(s, self.pid, self.rid)
        if run.status != "running" or run.state.get("pending_step") != self.ctx.job_id:
            raise jobs.Cancelled()
        return run


@jobs.handler(STEP_JOB)
def run_step(ctx: jobs.JobContext) -> None:
    r = _Run(ctx)
    if not r.live:
        return
    if ctx.params["phase"] in ("measure", "verify", "opt_chunks", "opt_measure", "opt_speed", "opt_final"):
        with r.session() as s:
            run = r.open(s)
            if any(j.status == "interrupted" for j in _waited(s, r.pid, run.state.get("wait") or {})):
                # 덜 잰 결과로 판정하지 않는다. 사용자가 이어서 하면 남은 문항부터 다시 접수한다.
                run.state = {**run.state, "paused": True}
                return
    try:
        PHASES[ctx.params["phase"]](r)
    except DomainError as exc:
        with r.session() as s:
            final_test.lock(s)
            run = _get(s, r.pid, r.rid)
            if run.status == "running":
                _finish(s, run, copy.deepcopy(run.state), "failed", exc.message)
        raise


def _submit_experiment(
    s: Session, r: _Run, run: ResearchRunRow, state: dict[str, Any], candidates: list[dict[str, Any]], name: str
) -> None:
    """기준 A와 후보를 같은 조건으로 평가한다. 후보 목록은 고정되고 연구 화면에서만 적용할 수 있다."""
    metrics = state.get("metrics")
    result = learning.prepare_experiment(
        s,
        r.pid,
        r.input["dataset_id"],
        "dev",
        r.cfg["snapshot_id"],
        candidates,
        name,
        k=r.input["k"],
        primary_metric=_primary(r.input["mode"]),
        metrics=metrics,
        limits={"timeout_s": 60},
        mode=r.input["mode"],
        source_version_id=r.cfg["source_version_id"] or "",
    )
    e = experiments.get(s, r.pid, result["experiment_id"])
    e.limits = {**e.limits, "research_run_id": run.id, "deadline_at": state["deadline_at"]}
    state["used_evaluations"] += len(candidates)
    state["pending_round"] = {
        "experiment_id": e.id,
        "name": name,
        "candidates": [
            {
                "version_id": vid,
                "label": c["label"],
                "hypothesis": c.get("hypothesis"),
                "diff": plan.diff(candidates[0]["spec"], c["spec"]),
            }
            for vid, c in zip(result["version_ids"], candidates, strict=True)
        ],
    }
    _enqueue(s, run, state, "measure", experiment_id=e.id, compare_job_id=result["job_id"])


def _primary(mode: str) -> str:
    return "answer_char_f1" if mode == "answer" else "ndcg"


def _fingerprint(r: _Run, spec: dict[str, Any]) -> str:
    return improvement_cycle._fingerprint(spec, r.cfg["snapshot_id"])


def _feasible(s: Session, r: _Run, spec: dict[str, Any]) -> str | None:
    """실행할 수 없는 이유. 가능하면 None."""
    parsed = pipelines.parse_spec(spec)
    issues = validate_spec(parsed)
    if issues:
        return issues[0]["message"]
    if not learning._local_only(spec):
        return "필요한 임베딩 모델이 설치돼 있지 않아요"
    if any(n["type"] == "rerank.cross" for n in spec["nodes"]) and not pipelines.cross_ready(parsed):
        return "필요한 재순위 모델이 설치돼 있지 않아요"
    if r.input["mode"] == "answer":
        try:
            learning._answer_providers(s, r.pid, spec)
        except DomainError as exc:
            return exc.message
    return None


def _design(r: _Run) -> None:
    purpose, k = r.input["purpose"], r.input["k"]
    with r.session() as s:
        profile = learning.stats_of(s, r.pid, r.cfg["snapshot_id"])
    visible = {x: v for x, v in profile.items() if x != "snapshot_id"}
    goal = r.ask("goal", {"purpose": purpose, "data_profile": visible}, R.goal_schema(), R.GoalAnalysis)
    if goal.value is not None:
        analysis = goal.value.model_dump()
    else:
        task, _, _ = design_advisor.classify(purpose, "auto")
        analysis = {
            "task": task,
            "priority": "balanced",
            "constraints": [],
            "risks": [],
            "rationale": "목적 문장의 핵심어로 분류했어요.",
        }
    with r.session() as s:
        rec = learning.recommend(
            s, r.pid, r.cfg["snapshot_id"], "unknown", purpose, analysis["task"], analysis["priority"], k=k
        )
        baseline = r.cfg["baseline_spec"]
        answer = {"id": "answer", "type": "answer.extractive", "params": {}}
        if baseline is not None:
            answer = next((n for n in baseline["nodes"] if n["type"].startswith("answer.")), answer)
        found = []
        for c in rec["candidates"]:
            spec = plan.attach_answer(c["spec"], answer) if r.input["mode"] == "answer" else c["spec"]
            found.append({**c, "spec": spec, "blocked": _feasible(s, r, spec)})
    if baseline is None:
        first = next((c for c in found if c["id"] == "fast" and not c["blocked"]), None)
        if first is None:
            raise DomainError("RESEARCH_NO_BASELINE", "실행할 수 있는 기준 구성을 만들지 못했어요", status_code=409)
        baseline = first["spec"]
    seen = {_fingerprint(r, baseline)}
    usable = []
    for c in found:
        c["duplicate"] = _fingerprint(r, c["spec"]) in seen
        if not c["blocked"] and not c["duplicate"]:
            usable.append(c)
    limit = min(r.limits.max_candidates, r.limits.max_evaluations - 1, len(usable))
    ranked = sorted(usable, key=lambda c: c["id"] != rec["recommended"])
    design = models.Outcome()
    if limit:

        def known(value: R.DesignPlan) -> None:
            names = [p.candidate for p in value.picks]
            if len(set(names)) != len(names) or not set(names) <= {c["id"] for c in usable}:
                raise ValueError("목록에 있는 후보를 한 번씩만 골라야 해요")

        listed = [
            {
                "id": c["id"],
                "reasons": c["reasons"],
                "tradeoffs": c["tradeoffs"],
                "difference_from_baseline": plan.diff(baseline, c["spec"]),
            }
            for c in ranked
        ]
        data = {"purpose": purpose, "goal": analysis, "data_profile": visible, "limit": limit, "candidates": listed}
        design = r.ask("design", data, R.design_schema([c["id"] for c in ranked], limit), R.DesignPlan, known)
    if design.value is not None:
        reasons = {p.candidate: p.reason for p in design.value.picks[:limit]}
        chosen = [next(c for c in usable if c["id"] == name) for name in reasons]
    else:
        chosen = ranked[:limit]
        reasons = {c["id"]: " ".join(c["reasons"]) for c in chosen}
    with r.session() as s:
        run = r.open(s)
        state = {**r.state, "baseline_spec": baseline, "baseline_from": "active" if r.cfg["baseline_spec"] else "fast"}
        _step(s, run, "goal", goal.source if goal.value is not None else "rules", analysis, goal)
        _step(s, run, "profile", "engine", {**visible, "warnings": rec["warnings"]})
        _step(
            s,
            run,
            "design",
            design.source if design.value is not None else "rules",
            {
                "candidates": [
                    {
                        "id": c["id"],
                        "label": c["label"],
                        "status": "blocked" if c["blocked"] else "duplicate" if c["duplicate"] else "ready",
                        "blocked_reason": c["blocked"],
                        "picked": c["id"] in reasons,
                        "reason": reasons.get(c["id"]),
                    }
                    for c in found
                ]
            },
            design,
        )
        state["seen"] = sorted(seen | {_fingerprint(r, c["spec"]) for c in chosen})
        # 기준만 평가할 때도 같은 경로를 쓴다. 기준선 실측 없이 다음 단계로 가지 않는다.
        candidates = [{"label": "기준 구성", "spec": baseline}]
        candidates += [{"label": c["label"], "spec": c["spec"]} for c in chosen]
        _submit_experiment(s, r, run, state, candidates, "연구: 기준선과 설계 후보")


def _numbers(report: dict[str, Any]) -> dict[str, Any]:
    keys = ("value", "eligible", "failed")
    return {m: {k: v.get(k) for k in keys} for m, v in report["metrics"].items()}


NO_GAIN_LIMIT = 2
MEASURED = ("improved", "unchanged", "rejected")


def _stop_reason(r: _Run, state: dict[str, Any]) -> str | None:
    if r.expired:
        return "시간 한도에 닿았어요"
    if len(state["rounds"]) > r.limits.max_rounds:  # 첫 라운드는 설계 비교라 개선 횟수에 넣지 않는다
        return "개선 라운드 한도에 닿았어요"
    if r.limits.max_evaluations - state["used_evaluations"] < 2:
        return "평가 횟수 한도에 닿았어요"
    tried = [x for x in state["rounds"][1:] if any(c.get("outcome") in MEASURED for c in x["candidates"])]
    recent = [any(c.get("outcome") == "improved" for c in x["candidates"]) for x in tried[-NO_GAIN_LIMIT:]]
    if len(recent) == NO_GAIN_LIMIT and not any(recent):
        return f"{NO_GAIN_LIMIT}번 이어서 나아지지 않아 멈췄어요"
    return None


def _measure(r: _Run) -> None:
    """끝난 평가를 읽어 채택 여부를 정한다. 모델을 부르지 않는다."""
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        pending = state.pop("pending_round")
        rows = {c.version_id: c for c in experiments.candidates_of(s, pending["experiment_id"])}
        base_version = pending["candidates"][0]["version_id"]
        base_row = rows.get(base_version)
        if base_row is None:
            return _conclude(s, r, run, state, "기준 구성을 평가하지 못했어요")
        base_ev = evaluations.get_evaluation(s, r.pid, base_row.evaluation_id)
        try:
            base = improvement_cycle._values(s, base_ev)
        except DomainError:
            reason = (
                "시간 한도에 닿아 평가를 끝내지 못했어요"
                if r.expired
                else "기준 구성의 평가가 끝까지 실행되지 않았어요"
            )
            return _conclude(s, r, run, state, reason)
        first = not state["rounds"]
        if first:
            state.update(
                origin_evaluation_id=base_ev.id,
                current_evaluation_id=base_ev.id,
                current_version_id=base_version,
                baseline_version_id=base_version,
                current_spec=state["baseline_spec"],
                metrics=list(base_ev.metrics),
            )
        origin_ev = evaluations.get_evaluation(s, r.pid, state["origin_evaluation_id"])
        previous_ev = evaluations.get_evaluation(s, r.pid, state["current_evaluation_id"])
        origin, previous = improvement_cycle._values(s, origin_ev), improvement_cycle._values(s, previous_ev)
        if base != previous:
            return _conclude(s, r, run, state, "같은 기준을 다시 재었는데 결과가 달라 비교를 멈췄어요")
        condition = improvement_cycle._condition(origin_ev)
        primary = _primary(r.input["mode"])
        reports: list[dict[str, Any]] = []
        ranked = []
        for item in pending["candidates"]:
            row = rows.get(item["version_id"])
            report: dict[str, Any] = {**item, "evaluation_id": row.evaluation_id if row else None}
            if row is None:
                reports.append({**report, "outcome": "incomplete", "reasons": ["평가를 접수하지 못했어요"]})
                continue
            ev = evaluations.get_evaluation(s, r.pid, row.evaluation_id)
            summary = evaluations.summary(s, ev)
            p95 = summary["latency_ms"]["p95"]
            report.update(metrics=_numbers(summary), p95_ms=p95, executed=summary["executed"], total=summary["total"])
            if item["version_id"] == base_version:
                reports.append({**report, "outcome": "baseline", "reasons": []})
                continue
            if improvement_cycle._condition(ev) != condition:
                raise DomainError("CONDITION_MISMATCH", "후보의 평가 조건이 기준과 달라요", status_code=409)
            try:
                values = improvement_cycle._values(s, ev)
            except DomainError:
                reports.append({**report, "outcome": "incomplete", "reasons": ["평가가 끝까지 실행되지 않았어요"]})
                continue
            gate = improvement_guard.compare(previous, values, ev.case_ids, ev.metrics)
            overall = improvement_guard.compare(origin, values, ev.case_ids, ev.metrics)
            gain = sum(len(m["improved_ids"]) for m in gate["metrics"].values())
            reasons = list(dict.fromkeys([*gate["reasons"], *overall["reasons"]]))
            if p95 is None or p95 > r.limits.max_p95_ms:
                reasons.append("p95 지연 한도를 넘었거나 재지 못했어요")
            outcome = "rejected" if reasons else "improved" if gain else "unchanged"
            reports.append({**report, "outcome": outcome, "reasons": reasons, "gain": gain})
            if outcome == "improved":
                value = summary["metrics"][primary]["value"]
                ranked.append((-(value if value is not None else -1.0), -gain, item["version_id"], ev.id))
        accepted = min(ranked) if ranked else None
        if accepted:
            version = s.get(PipelineVersion, accepted[2])
            assert version is not None
            state.update(
                current_version_id=accepted[2],
                current_evaluation_id=accepted[3],
                current_spec=version.spec,
                recommended_version_id=accepted[2],
                recommended_diff=plan.diff(state["baseline_spec"], version.spec),
            )
        for h in state["hypotheses"]:
            tested = next((x for x in reports if x.get("hypothesis") == h["id"]), None)
            if tested is not None:
                h.update(outcome=tested["outcome"], evaluation_id=tested["evaluation_id"])
        state["rounds"].append(
            {
                "experiment_id": pending["experiment_id"],
                "name": pending["name"],
                "primary_metric": primary,
                "accepted_version_id": accepted[2] if accepted else None,
                "candidates": reports,
            }
        )
        _step(s, run, "baseline" if first else "remeasure", "engine", state["rounds"][-1])
        reason = _stop_reason(r, state)
        if reason:
            return _conclude(s, r, run, state, reason)
        _enqueue(s, run, state, "propose")


def _evidence(s: Session, r: _Run, eid: str) -> tuple[dict[str, Any], EvaluationRow]:
    ev = evaluations.get_evaluation(s, r.pid, eid)
    if ev.split != "dev":
        raise DomainError("TEST_SPLIT_RESERVED", "연구 에이전트는 dev 평가만 읽어요", status_code=409)
    version = s.get(PipelineVersion, ev.target)
    rows = [evaluations.case_result_out(row) for row in evaluations.results_of(s, ev.id)]
    external = bool((ev.preflight.get("conditions") or {}).get("external"))
    spec = None if external or version is None else version.spec
    return plan.failures(rows, list(ev.metrics), ev.mode, spec), ev


def _check_refs(evidence: dict[str, Any], stages: list[str]) -> Callable[[R.HypothesisSet], None]:
    known = {c["ref"]: c["stage"] for c in evidence["cases"] if c["stage"] in stages}

    def check(value: R.HypothesisSet) -> None:
        for h in value.hypotheses:
            wrong = [ref for ref in h.cases if known.get(ref) not in (h.stage, "unknown")]
            if wrong:
                raise ValueError(f"{', '.join(wrong)}: {h.stage} 단계의 실패 문항이 아니에요")

    return check


def _rule_candidates(
    s: Session, r: _Run, state: dict[str, Any], evidence: dict[str, Any], limit: int
) -> list[dict[str, Any]]:
    """기존 규칙 진단의 후보. 실패 종류에 맞는 기술부터 고른다."""
    pool: list[dict[str, Any]] = []
    for strategy in ("auto", "architecture"):
        try:
            found = learning.improvement_preview(s, r.pid, state["current_evaluation_id"], strategy, 0)
        except DomainError as exc:
            if exc.code not in ("IMPROVEMENT_REVIEW_REQUIRED", "IMPROVEMENT_UNSUPPORTED", "MODEL_UNAVAILABLE"):
                raise
            continue
        pool += found["candidates"][1:]
    out: list[dict[str, Any]] = []
    seen = set(state["seen"])
    for c in plan.order_techniques(evidence, pool):
        digest = _fingerprint(r, c["spec"])
        if digest not in seen and len(out) < limit and _feasible(s, r, c["spec"]) is None:
            seen.add(digest)
            out.append({"label": c["label"], "spec": c["spec"]})
    return out


def _tried(state: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for x in state["rounds"]:
        for c in x["candidates"]:
            if c["outcome"] != "baseline":
                value = (c.get("metrics") or {}).get(x["primary_metric"], {}).get("value")
                out.append({"changes": c["diff"], "outcome": c["outcome"], x["primary_metric"]: value})
    return out[-8:]


def _propose(r: _Run) -> None:
    state = copy.deepcopy(r.state)
    with r.session() as s:
        evidence, _ = _evidence(s, r, state["current_evaluation_id"])
    stages = [x for x in ("retrieval", "generation") if evidence["by_stage"].get(x)]
    blocked = evidence["by_stage"].get("system", 0) + evidence["by_stage"].get("scoring", 0)
    limit = min(r.limits.max_candidates, r.limits.max_evaluations - state["used_evaluations"] - 1)
    menu = plan.options(state["current_spec"], r.input["mode"], r.input["k"], stages)
    stop = _stop_reason(r, state)
    if not stop and not evidence["failed"]:
        stop = "DEV에서 고칠 실패를 찾지 못했어요"
    elif not stop and blocked:
        # 실행 오류·자료 누락을 설정 변경으로 덮지 않는다.
        stop = f"실행·자료·채점 문제 {blocked}문항을 먼저 확인하세요"
    elif not stop and not menu:
        stop = "바꿀 수 있는 설정이 없어요"
    if stop:
        with r.session() as s:
            run = r.open(s)
            _step(s, run, "evidence", "engine", evidence)
            _conclude(s, r, run, state, stop)
        return
    shown = plan.prompt_cases(evidence, stages)
    data = {
        "purpose": r.input["purpose"],
        "mode": r.input["mode"],
        "k": r.input["k"],
        "limit": limit,
        "failure_counts": {x: evidence[x] for x in ("total", "failed", "by_stage", "by_cause")},
        "failures": shown,
        "options": menu,
        "already_tried": _tried(state),
    }
    schema = R.hypothesis_schema(stages, [c["ref"] for c in shown], [o["id"] for o in menu], limit)
    check_refs = _check_refs(evidence, stages)
    returned = False

    def usable(value: R.HypothesisSet) -> None:
        """시험할 수 있는 변경이 하나도 없으면 이유를 알려 주고 한 번만 다시 받는다."""
        nonlocal returned
        check_refs(value)
        problems = []
        for h in value.hypotheses:
            try:
                plan.apply(state["current_spec"], h, menu, r.input["k"])
            except ValueError as exc:
                problems.append(str(exc))
        if len(problems) == len(value.hypotheses) and not returned:
            returned = True
            raise ValueError("; ".join(problems))

    asked = r.ask("hypotheses", data, schema, R.HypothesisSet, usable)
    number = len(state["rounds"])
    listed: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    seen = set(state["seen"])
    with r.session() as s:
        run = r.open(s)
        for h in asked.value.hypotheses if asked.value is not None else []:
            item = {
                "id": f"H{len(state['hypotheses']) + len(listed) + 1}",
                "round": number,
                "source": asked.source,
                "statement": h.statement,
                "stage": h.stage,
                "basis": "observed",
                "cases": h.cases,
                "changes": [],
                "outcome": "invalid",
                "problem": None,
            }
            listed.append(item)
            try:
                spec = plan.apply(state["current_spec"], h, menu, r.input["k"])
            except ValueError as exc:
                item["problem"] = str(exc)
                continue
            item["changes"] = plan.diff(state["current_spec"], spec)
            digest = _fingerprint(r, spec)
            problem = "이미 잰 구성과 같아요" if digest in seen else _feasible(s, r, spec)
            if problem or len(candidates) >= limit:
                item["problem"] = problem or "이번 라운드의 후보 수를 넘었어요"
                continue
            seen.add(digest)
            item["outcome"] = "pending"
            candidates.append({"label": item["id"], "spec": spec, "hypothesis": item["id"]})
        fallback = not candidates
        if fallback:
            rules = _rule_candidates(s, r, state, evidence, limit)
            known = plan.rule_statements(evidence, stages)
            for c in rules:
                changes = plan.diff(state["current_spec"], c["spec"])
                nodes = {n["id"]: n["type"] for n in c["spec"]["nodes"]}
                stage = (
                    "generation"
                    if all(nodes.get(x["node"], "").startswith("answer.") for x in changes)
                    else "retrieval"
                )
                about = next((x for x in known if x["stage"] == stage), known[0])
                item = {
                    "id": f"H{len(state['hypotheses']) + len(listed) + 1}",
                    "round": number,
                    "source": "rules",
                    "statement": f"{about['statement']} {c['label']} 변경을 시험해요.",
                    "stage": stage,
                    "basis": "observed",
                    "cases": about["cases"],
                    "changes": changes,
                    "outcome": "pending",
                    "problem": None,
                }
                listed.append(item)
                candidates.append({**c, "hypothesis": item["id"]})
        state["hypotheses"] += listed
        _step(s, run, "evidence", "engine", evidence)
        _step(
            s,
            run,
            "hypotheses",
            "rules" if fallback else asked.source,
            {"hypotheses": listed, "options": len(menu)},
            asked,
        )
        if not candidates:
            return _conclude(s, r, run, state, "새로 시험할 후보가 없어요")
        state["seen"] = sorted({_fingerprint(r, c["spec"]) for c in candidates} | set(state["seen"]))
        base = {"label": "기준 구성", "spec": state["current_spec"]}
        _submit_experiment(s, r, run, state, [base, *candidates], f"연구: 개선 {number}라운드")


def _conclude(s: Session, r: _Run, run: ResearchRunRow, state: dict[str, Any], reason: str) -> None:
    if not state.get("recommended_version_id"):
        _finish(s, run, state, "completed", f"{reason}. 회귀 없이 나아진 후보가 없어 기준 구성을 유지해요")
        return
    review = r.input["review_dataset_id"]
    if review is None:
        _finish(s, run, state, "awaiting_approval", reason)
        return
    if r.expired:
        _finish(s, run, state, "awaiting_approval", f"{reason}. {UNREVIEWED}")
        return
    ids, waiting = {}, []
    for role, version in (("baseline", state["baseline_version_id"]), ("candidate", state["recommended_version_id"])):
        ev, job_id = evaluations.create(
            s,
            r.pid,
            {
                "dataset_id": review,
                "version_id": version,
                "split": "dev",
                "mode": r.input["mode"],
                "k": r.input["k"],
                "metrics": state["metrics"],
                "limits": {"timeout_s": 60},
            },
        )
        ev.preflight = {**ev.preflight, "deadline_at": state["deadline_at"]}
        ids[role] = ev.id
        waiting.append(job_id)
    state.update(stop_reason=reason, review_evaluations=ids)
    _enqueue(s, run, state, "verify", job_ids=waiting)


def _verify(r: _Run) -> None:
    """연구에서 보지 않은 문항으로 한 번만 확인한다. 결과를 보고 다시 조정하지 않는다."""
    with r.session() as s:
        run = r.open(s)
        state = copy.deepcopy(run.state)
        left, right = (
            evaluations.get_evaluation(s, r.pid, state["review_evaluations"][x]) for x in ("baseline", "candidate")
        )
        reports = {x: evaluations.summary(s, ev) for x, ev in (("baseline", left), ("candidate", right))}
        short_of = {rep["id"]: rep["executed"] < rep["total"] for rep in reports.values()}
        short = [s.get(Job, ev.job_id or "") for ev in (left, right) if short_of[ev.id]]
        stopped = [(j.status, (j.error or {}).get("code")) for j in short if j is not None]
        if short and len(stopped) == len(short) and all(a == "cancelled" or b in NOT_REVIEWED for a, b in stopped):
            # 한도나 중단으로 실행하지 못한 검토는 통과도 탈락도 아니다. 검토하지 않은 추천과 같은 확인을 받는다.
            _finish(s, run, state, "awaiting_approval", f"{state['stop_reason']}. {UNREVIEWED}")
            return
        try:
            if improvement_cycle._condition(left) != improvement_cycle._condition(right):
                raise DomainError("CONDITION_MISMATCH", "검토 평가의 조건이 서로 달라요")
            gate = improvement_guard.compare(
                improvement_cycle._values(s, left), improvement_cycle._values(s, right), left.case_ids, left.metrics
            )
            reasons = list(gate["reasons"])
        except DomainError as exc:
            errors = [j.error["message"] for j in short if j is not None and j.error]
            reasons = [exc.message, *dict.fromkeys(errors)]
        p95 = reports["candidate"]["latency_ms"]["p95"]
        if p95 is None or p95 > r.limits.max_p95_ms:
            reasons.append("p95 지연 한도를 넘었거나 재지 못했어요")
        state["review"] = {
            "passed": not reasons,
            "reasons": reasons,
            "cases": len(left.case_ids),
            **{
                x: {"evaluation_id": rep["id"], "metrics": _numbers(rep), "p95_ms": rep["latency_ms"]["p95"]}
                for x, rep in reports.items()
            },
        }
        _step(s, run, "review", "engine", state["review"])
        if reasons:
            _finish(s, run, state, "completed", "별도 검토 문항에서 기준을 통과하지 못해 적용할 수 없어요")
        else:
            _finish(s, run, state, "awaiting_approval", state["stop_reason"])


def _diagnose(r: _Run) -> None:
    state = copy.deepcopy(r.state)
    with r.session() as s:
        evidence, _ = _evidence(s, r, r.input["evaluation_id"])
    stages = [x for x in ("retrieval", "generation") if evidence["by_stage"].get(x)]
    if evidence["by_stage"].get("unknown"):
        stages = ["retrieval", "generation"]
    source = [*stages, "unknown"] if evidence["external"] else stages
    shown = plan.prompt_cases(evidence, source)
    asked = models.Outcome()
    if shown:
        data = {
            "purpose": r.input["purpose"],
            "external_system": evidence["external"],
            "failure_counts": {x: evidence[x] for x in ("total", "failed", "by_stage", "by_cause")},
            "failures": shown,
        }
        schema = R.hypothesis_schema(stages, [c["ref"] for c in shown], [], 4)
        asked = r.ask("diagnosis", data, schema, R.HypothesisSet, _check_refs(evidence, source))
    if asked.value is not None:
        found = [h.model_dump(include={"statement", "stage", "cases"}) for h in asked.value.hypotheses]
    else:
        found = plan.rule_statements(evidence, [*source, "system", "scoring"])
    with r.session() as s:
        run = r.open(s)
        state["hypotheses"] = [
            {
                "id": f"H{i}",
                "round": 0,
                "source": asked.source if asked.value is not None else "rules",
                **h,
                # 외부 RAG는 내부 단계를 보지 못했으므로 끝까지 가설이다.
                "basis": "unobserved" if evidence["external"] else "observed",
                "changes": [],
                "outcome": "untested",
                "problem": None,
            }
            for i, h in enumerate(found, 1)
        ]
        _step(s, run, "evidence", "engine", evidence)
        _step(
            s,
            run,
            "hypotheses",
            asked.source if asked.value is not None else "rules",
            {"hypotheses": state["hypotheses"], "options": 0},
            asked,
        )
        reason = "실패 문항이 없어요" if not evidence["failed"] else "진단을 마쳤어요. 구성은 바꾸지 않았어요"
        _finish(s, run, state, "completed", reason)


# 단계 이름 → 실행 함수. 자동 최적화(auto_optimize)도 같은 실행기에 자기 단계를 등록한다.
PHASES: dict[str, Callable[[_Run], None]] = {
    "design": _design,
    "measure": _measure,
    "propose": _propose,
    "verify": _verify,
    "diagnose": _diagnose,
}
