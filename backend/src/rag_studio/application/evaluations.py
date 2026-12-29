"""평가 실행(P12·P13·P14, Benchmark Engine).

- 실행 전 점검(preflight): 분모·색인·예상 시간·비용·차단 사유. 차단 사유가 있으면 실행하지 않는다.
- 평가 Job(evaluation.run): 문항 단위로 실행·체크포인트·취소. 재시도하면 이미 끝난 문항은 건너뛴다.
- 문항 결과(CaseResult): 후보 위치, 지표 값(scored·failed·unsupported·excluded), 실패 원인(runtime.diagnose).
- 리포트: 분모가 붙은 지표, 유형별 성능(합계 = 전체), 실패 분류, 규칙 기반 해석 문장(LLM 없음), Markdown·CSV.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import sys
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.schemas import Citation, Locator, MetricResult, MetricStatus, MetricValue
from ..errors import DomainError, NotFoundError
from ..runtime import answer_match, answer_metrics, diagnose, eval_compare, judge, llm, memory
from ..runtime import metrics as M
from ..runtime.execution_cache import ExecutionCache
from ..runtime.generate import ANSWER_RULES_VERSION
from ..runtime.nodes import params_of
from ..storage.db import BudgetReservation
from ..storage.files import LocalFileStore, StorageError
from ..storage.models_data import (
    CaseResultRow,
    Chunk,
    Dataset,
    EvalCaseRow,
    EvaluationRow,
    Pipeline,
    PipelineVersion,
    RunRow,
    Snapshot,
)
from . import budget, datasets, final_test, jobs, pipelines, query, reproduction, snapshots
from .pipelines import find_index, get_pipeline, parse_spec, resolve_snapshot

ANSWER_METRICS = ("abstention_accuracy", "citation_validity", *answer_metrics.ANSWER_TEXT_METRICS)
JUDGE_METRICS = ("faithfulness_judge",)
METRIC_CATALOG: list[dict[str, Any]] = [
    *({"id": m, "family": "retrieval", "available": True} for m in M.RETRIEVAL_METRICS),
    {"id": "abstention_accuracy", "family": "answer", "available": True},
    {"id": "citation_validity", "family": "answer", "available": True},
    *({"id": m, "family": "answer", "available": True} for m in answer_metrics.ANSWER_TEXT_METRICS),
    *({"id": m, "family": "answer", "available": True} for m in answer_metrics.EXTRA_TEXT_METRICS),
    {"id": "faithfulness_judge", "family": "judge", "available": True, "is_estimate": True},
]
DEFAULT_SECONDS_PER_CASE = 0.3


# ---------------------------------------------------------------- 실행 전 점검


def _version(s: Session, pid: str, version_id: str | None) -> PipelineVersion | None:
    if version_id:
        v = s.get(PipelineVersion, version_id)
        if v is None or v.project_id != pid:
            raise NotFoundError("파이프라인 버전")
        return v
    p: Pipeline = get_pipeline(s, pid)
    return s.get(PipelineVersion, p.active_version_id) if p.active_version_id else None


def _cases(s: Session, did: str, split: str | None) -> list[EvalCaseRow]:
    return [
        c
        for c in datasets.cases_of(s, did)
        if c.review_status == "reviewed" and (c.split != "test" if split is None else c.split == split)
    ]


def case_input_snapshot(case: EvalCaseRow) -> dict[str, Any]:
    return {
        "question": case.question,
        "answerable": case.answerable,
        "gold_locators": case.gold_locators,
        "reference_answer": case.reference_answer,
        "qtype": case.qtype,
    }


def case_input_hash(case: EvalCaseRow) -> str:
    payload = [case.id, datasets.case_fingerprint(case), case.split, case.review_status]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def case_digest(cases: list[EvalCaseRow]) -> str:
    payload = sorted((case.id, case_input_hash(case)) for case in cases)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def answer_rules(ev: EvaluationRow) -> str | None:
    return (ev.preflight.get("conditions") or {}).get("answer_rules_version")


def comparison_key(ev: EvaluationRow) -> tuple[Any, ...]:
    conditions = ev.preflight.get("conditions") or {}
    extra = {
        "cases": sorted(ev.case_ids),
        "case_input_sha256": ev.preflight.get("case_input_sha256"),
        "dataset_version": conditions.get("dataset_version"),
        "conversation": ev.preflight.get("conversation", {}),
        "metrics": sorted(ev.metrics),
        "limits": ev.limits,
        "judge": conditions.get("judge"),
        "cache": bool(conditions.get("execution_cache")),
        "persistent_cache": bool(conditions.get("execution_cache_persistent")),
        "external": bool(conditions.get("external")),
    }
    if conditions.get("candidate_level"):
        extra["candidate_level"] = conditions["candidate_level"]
    if conditions.get("answer_rules_version"):
        extra["answer_rules"] = conditions["answer_rules_version"]
    return (
        ev.dataset_id,
        ev.split,
        ev.snapshot_id,
        ev.k,
        ev.metric_def_version,
        ev.mode,
        json.dumps(extra, sort_keys=True),
    )


def verify_case_input(ev: EvaluationRow, case: EvalCaseRow | None) -> None:
    fingerprints = ev.preflight.get("case_input_hashes")
    if (
        case is None
        or case.project_id != ev.project_id
        or case.dataset_id != ev.dataset_id
        or (fingerprints is not None and fingerprints.get(case.id) != case_input_hash(case))
    ):
        raise DomainError(
            "EVAL_CASE_CHANGED",
            "평가 접수 이후 문항 조건이 바뀌었어요. 새 평가로 시작하세요",
            status_code=409,
            retryable=False,
        )


def conversation_context(cases: list[EvalCaseRow]) -> dict[str, dict[str, Any]]:
    """동일 평가셋·동일 split·동일 그룹의 이전 사용자 질문만 고정한다."""
    groups: dict[tuple[str, str | None], list[str]] = {}
    out = {}
    for c in sorted(cases, key=lambda case: (case.seq, case.id)):
        if not c.group_id:
            continue
        history = groups.setdefault((c.group_id, c.split), [])
        out[c.id] = {"group_id": c.group_id, "turn": len(history) + 1, "history": history[-5:]}
        history.append(c.question)
    return out


def _block(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def preflight(s: Session, pid: str, body: dict[str, Any], *, final_pair: EvaluationRow | None = None) -> dict[str, Any]:
    """{conditions, eligible_counts, est_time_s, est_cost, blockers[]}. 여기서 본 분모 = 결과 분모."""
    prior = None
    if body.get("repeat_of"):
        prior = get_evaluation(s, pid, str(body["repeat_of"]))
        if (
            prior.split != "dev"
            or prior.preflight.get("conditions", {}).get("external")
            or not prior.ended_at
            or not datasets.get_dataset(s, pid, prior.dataset_id).frozen
        ):
            raise DomainError("REPEAT_INVALID", "완료된 내부 DEV 평가만 반복할 수 있어요", status_code=422)
        body = {
            **body,
            "dataset_id": prior.dataset_id,
            "split": prior.split,
            "mode": prior.mode,
            "metrics": prior.metrics,
            "k": prior.k,
            "limits": prior.limits,
            "judge": prior.preflight.get("conditions", {}).get("judge"),
            "execution_cache": bool(prior.preflight.get("conditions", {}).get("execution_cache")),
            "execution_cache_persistent": bool(prior.preflight.get("conditions", {}).get("execution_cache_persistent")),
        }
    d = datasets.get_dataset(s, pid, str(body.get("dataset_id", "")))
    split = body.get("split") or None
    if split is not None and split not in datasets.SPLITS:
        raise DomainError("VALIDATION_ERROR", "split은 train·dev·test 중 하나예요", status_code=422)
    mode = body.get("mode", "retrieve")
    if mode not in ("retrieve", "answer"):
        raise DomainError("VALIDATION_ERROR", "mode는 retrieve 또는 answer예요", status_code=422)
    k = int(body.get("k", 5))
    if not 1 <= k <= 100:
        raise DomainError("VALIDATION_ERROR", "k는 1~100이에요", status_code=422)
    known = {m["id"]: m for m in METRIC_CATALOG}
    default = list(M.RETRIEVAL_METRICS) + (list(ANSWER_METRICS) if mode == "answer" else [])
    wanted = list(body.get("metrics") or default)
    limits = {"timeout_s": float((body.get("limits") or {}).get("timeout_s", 30)), "max_cost": None}
    raw_cost = (body.get("limits") or {}).get("max_cost")
    limits["max_cost"] = None if raw_cost is None else float(raw_cost)
    if not math.isfinite(limits["timeout_s"]) or limits["timeout_s"] <= 0:
        raise DomainError("VALIDATION_ERROR", "시간 한도는 유한한 양수여야 해요", status_code=422)
    if limits["max_cost"] is not None and (not math.isfinite(limits["max_cost"]) or limits["max_cost"] < 0):
        raise DomainError("VALIDATION_ERROR", "비용 한도는 유한한 0 이상의 숫자여야 해요", status_code=422)
    blockers: list[dict[str, str]] = []
    cache_enabled = body.get("execution_cache") is True
    persistent = body.get("execution_cache_persistent") is True
    if persistent and not cache_enabled:
        blockers.append(_block("CACHE_NOT_ALLOWED", "작업 간 캐시는 반복 연산 재사용을 먼저 선택해야 해요"))
    if cache_enabled and (s.info.get("remote") or split == "test"):
        blockers.append(_block("CACHE_NOT_ALLOWED", "캐시 가속은 로컬 train/dev 평가에서만 지원해요"))
    if s.info.get("remote") and (mode != "retrieve" or "faithfulness_judge" in wanted):
        blockers.append(
            _block("REMOTE_LOCAL_REQUIRED", "원격에서는 검색 평가만 지원해요 — 답변 평가는 로컬에서 진행하세요")
        )
    if s.info.get("remote") and limits["timeout_s"] > 240:
        blockers.append(_block("REMOTE_TIMEOUT", "원격 문항 시간 한도는 240초 이하여야 해요"))
    for m in wanted:
        if m not in known:
            raise DomainError("VALIDATION_ERROR", f"알 수 없는 지표: {m}", status_code=422)
        if not known[m]["available"]:
            blockers.append(_block("METRIC_UNAVAILABLE", f"{m}: {known[m]['reason']}"))
        if known[m]["family"] in ("answer", "judge") and mode != "answer":
            blockers.append(_block("METRIC_NEEDS_ANSWER", f"{m}은 답변 생성(mode=answer)에서만 계산돼요"))

    cases = _cases(s, d.id, split)
    if not cases:
        blockers.append(_block("NO_CASES", "검수 완료된 문항이 없어요 — 평가셋에서 검수를 먼저 마치세요"))
    if split == "test":
        if body.get("confirm_final") is not True:
            blockers.append(
                _block("FINAL_CONFIRM_REQUIRED", "test split은 최종 평가예요 — 한 번 더 확인하고 실행하세요")
            )
        if not d.frozen:
            blockers.append(_block("FINAL_DATASET_UNFROZEN", "최종 평가에는 잠긴 평가셋 버전이 필요해요"))
        state = final_test.status(s, d, cases)["state"]
        shared = final_pair is not None and final_test.reserved_only_for(s, d, cases, final_pair)
        if state in ("used", "exposed") and not shared:
            blockers.append(_block("FINAL_TEST_USED", "이미 접수·평가된 test 질문이에요 — 새로운 test 세트를 만드세요"))
    elif final_test.used_question_hashes(s, pid, final_test.hashes(cases)):
        blockers.append(_block("FINAL_TEST_USED", "최종 평가에 예약된 질문이 포함되어 있어요 — 다른 문항을 사용하세요"))

    v = _version(s, pid, body.get("version_id"))
    target = snap_id = index_id = config_hash = None
    est_cost: float | None = 0.0
    index_models: list[dict[str, Any]] = []
    snap_revs: set[str] = set()
    if v is None:
        blockers.append(_block("VERSION_REQUIRED", "저장된 구성 버전이 없어요 — Builder에서 버전을 저장·적용하세요"))
    else:
        spec = parse_spec(v.spec)
        target, config_hash = v.id, spec.config_hash()
        if any(n.type == "rerank.cross" for n in spec.nodes) and (
            s.info.get("remote") or not pipelines.cross_ready(spec)
        ):
            blockers.append(_block("CROSS_ENCODER_UNAVAILABLE", "로컬 모델 라이브러리에서 Cross-Encoder를 설치하세요"))
        reader = pipelines.reader_language(spec) if mode == "answer" else None
        if reader and (s.info.get("remote") or not pipelines.reader_ready(reader)):
            blockers.append(_block("READER_MODEL_UNAVAILABLE", pipelines.READER_NEEDED))
        try:
            snap = resolve_snapshot(s, pid, spec, None)
        except DomainError as e:
            snap = None
            blockers.append(_block(e.code, e.message))
        row = find_index(s, pid, snap.id, spec.config_hash("offline")) if snap else None
        if snap is not None:
            snap_revs, snap_id = set(snap.revision_ids), snap.id
        if snap is not None and (row is None or row.status != "ready"):
            blockers.append(_block("INDEX_REQUIRED", "이 버전에 맞는 최신 색인이 없어요 — Builder에서 색인을 만드세요"))
        elif row is not None:
            index_id, index_models = row.id, list(row.models)
        ans = next((n for n in spec.nodes if n.type.startswith("answer.") and n.id in spec.lanes.online), None)
        if mode == "answer" and ans is None:
            blockers.append(
                _block("ANSWER_NODE_MISSING", "구성에 답변 노드가 없어요 — 검색만 평가(mode=retrieve)하세요")
            )
        if mode == "answer" and ans is not None and ans.type == "answer.llm" and cases:
            est_cost = _cost_check(s, pid, params_of(spec, ans.id), len(cases), body, limits, blockers)
    if prior is not None and (
        snap_id != prior.snapshot_id
        or [c.id for c in cases] != prior.case_ids
        or prior.metric_def_version != M.METRIC_DEF_VERSION
        or conversation_context(cases) != prior.preflight.get("conversation", {})
        or (
            prior.preflight.get("case_input_sha256") is not None
            and case_digest(cases) != prior.preflight["case_input_sha256"]
        )
    ):
        blockers.append(_block("CONDITION_MISMATCH", "기존 평가의 자료·문항·지표 조건과 달라요"))
    judge_cfg = _judge_cfg(body) if "faithfulness_judge" in wanted else None
    if "faithfulness_judge" in wanted and judge_cfg is None:
        blockers.append(
            _block("JUDGE_REQUIRED", "LLM 판정에 쓸 제공자와 모델(judge.provider_id·judge.model)을 고르세요")
        )
    if judge_cfg is not None and cases:
        jc = _cost_check(s, pid, SimpleNamespace(**judge_cfg), len(cases), body, limits, blockers)
        est_cost = None if jc is None or est_cost is None else round(est_cost + jc, 2)
    # 각 제공자가 따로 한도를 통과해도 생성+판정 합계가 넘을 수 있다.
    if est_cost is not None and est_cost > 0:
        remaining = budget.remaining_budget(s, pid)
        if est_cost > remaining:
            blockers.append(_block("BUDGET_EXCEEDED", f"합산 예상 비용 {est_cost:,.2f}원이 남은 한도를 넘어요"))
        if limits["max_cost"] is not None and est_cost > limits["max_cost"]:
            blockers.append(_block("COST_LIMIT", f"합산 예상 비용 {est_cost:,.2f}원이 평가 비용 한도를 넘어요"))
    seen: set[str] = set()
    blockers = [b for b in blockers if not (b["code"] in seen or seen.add(b["code"]))]  # 같은 사유는 한 번만

    retr_eligible = sum(1 for c in cases if c.answerable and c.gold_locators)
    counts = {
        "total": len(cases),
        "retrieval_eligible": retr_eligible,
        "retrieval_excluded": len(cases) - retr_eligible,
        "unanswerable": sum(1 for c in cases if not c.answerable),
        "no_gold": sum(1 for c in cases if c.answerable and not c.gold_locators),
        "answer_eligible": len(cases) if mode == "answer" else 0,
        "gold_remap_needed": sum(
            1 for c in cases if any(g["revision_id"] not in snap_revs for g in c.gold_locators) and snap_revs
        ),
    }
    conditions = {
        "dataset_id": d.id,
        "dataset_version": d.version,
        "split": split,
        "target": target,
        "config_hash": config_hash,
        "snapshot_id": snap_id,
        "index_id": index_id,
        "mode": mode,
        "k": k,
        "metrics": wanted,
        "metric_def_version": M.METRIC_DEF_VERSION,
        "limits": limits,
        "judge": judge_cfg,
        "execution_cache": cache_enabled,
        "execution_cache_persistent": persistent,
        "answer_rules_version": ANSWER_RULES_VERSION if mode == "answer" else None,
    }
    return {
        "conditions": conditions,
        "reproduction": reproduction.record(
            parse_spec(v.spec), conditions, case_digest(cases), index_models, d.split_seed
        )
        | {"source_revisions": sorted(snapshots.current_revisions(s, pid))}
        if v is not None
        else None,
        "case_ids": [c.id for c in cases],
        "case_input_sha256": case_digest(cases),
        "case_input_hashes": {case.id: case_input_hash(case) for case in cases},
        "conversation": conversation_context(cases),
        "question_hashes": sorted(final_test.hashes(cases)),
        "eligible_counts": counts,
        "est_time_s": round(len(cases) * _seconds_per_case(s, pid), 1),
        "est_time_is_estimate": True,
        "est_cost": est_cost,
        "est_cost_is_estimate": True,
        "blockers": blockers,
    }


def _seconds_per_case(s: Session, pid: str) -> float:
    rows = s.scalars(select(RunRow).where(RunRow.project_id == pid).order_by(RunRow.created_at.desc()).limit(20))
    lat = [r.payload.get("run", {}).get("latency_ms") for r in rows]
    vals = [x for x in lat if isinstance(x, int | float)]
    return (sum(vals) / len(vals) / 1000) if vals else DEFAULT_SECONDS_PER_CASE


def _judge_cfg(body: dict[str, Any]) -> dict[str, Any] | None:
    j = body.get("judge") or {}
    if not j.get("provider_id") or not j.get("model"):
        return None
    return {"provider_id": str(j["provider_id"]), "model": str(j["model"]), "max_tokens": int(j.get("max_tokens", 80))}


def _cost_check(
    s: Session, pid: str, p: Any, n: int, body: dict[str, Any], limits: dict[str, Any], blockers: list[dict[str, str]]
) -> float | None:
    """유료 LLM: 네트워크 호출 없이 게이트를 미리 돌려 본다(문항 수 × 1회 추정)."""
    try:
        prov = budget.provider(s, p.provider_id)
        info = budget.gate(s, pid, prov, p.model, "x" * 3000, p.max_tokens, True)  # 근거 포함 프롬프트 추정
    except DomainError as e:
        blockers.append(_block(e.code, e.message))
        return None
    if not info.get("paid"):
        return 0.0
    total = round(float(info["estimate"]) * n, 2)
    if total > float(info["remaining"]):
        blockers.append(
            _block("BUDGET_EXCEEDED", f"예상 {total:,.0f}원(추정)이 남은 한도 {info['remaining']:,.0f}원보다 커요")
        )
    if limits["max_cost"] is not None and (limits["max_cost"] == 0 or total > limits["max_cost"]):
        blockers.append(_block("COST_LIMIT", f"예상 {total:,.0f}원(추정)이 이 평가의 비용 한도를 넘어요"))
    if body.get("confirm_cost") is not True:
        blockers.append(
            _block(
                "COST_CONFIRM_REQUIRED", f"유료 API를 {n}회 불러 약 {total:,.0f}원(추정)이 들어요 — 확인 후 실행하세요"
            )
        )
    return total


# ---------------------------------------------------------------- 실행


def create(
    s: Session,
    pid: str,
    body: dict[str, Any],
    *,
    auto_approval: dict[str, Any] | None = None,
    final_pair: EvaluationRow | None = None,
) -> tuple[EvaluationRow, str]:
    """final_pair: 아직 실행하지 않은 최종 평가. 기준과 후보를 같은 test 문항에서 한 번에 잰다."""
    final_test.lock(s)
    pf = preflight(s, pid, body, final_pair=final_pair)
    if pf["blockers"]:
        raise DomainError(
            "EVAL_BLOCKED",
            "실행 전 점검을 통과하지 못했어요: " + " · ".join(b["message"] for b in pf["blockers"]),
            status_code=409,
            details={"blockers": pf["blockers"]},
        )
    c = pf["conditions"]
    ev = EvaluationRow(
        id=jobs.new_id("eval"),
        project_id=pid,
        dataset_id=c["dataset_id"],
        split=c["split"],
        target=c["target"],
        config_hash=c["config_hash"],
        snapshot_id=c["snapshot_id"],
        index_id=c["index_id"],
        mode=c["mode"],
        k=c["k"],
        metrics=c["metrics"],
        metric_def_version=c["metric_def_version"],
        limits=c["limits"],
        preflight={**{k: v for k, v in pf.items() if k != "case_ids"}, "budget_scope_version": 1},
        case_ids=pf["case_ids"],
    )
    if auto_approval is not None:
        ev.preflight = {**ev.preflight, "auto_approval": auto_approval}
    s.add(ev)
    s.flush()
    if ev.split == "test" and final_pair is None:
        final_test.reserve(s, ev, set(pf["question_hashes"]))
    job = jobs.submit(
        s, pid, "evaluation.run", {"evaluation_id": ev.id, "confirm_cost": body.get("confirm_cost") is True}
    )
    ev.job_id = job.id
    return ev, job.id


def _locators(s: Session, chunk_ids: list[str]) -> dict[str, Locator]:
    if not chunk_ids:
        return {}
    rows = s.scalars(select(Chunk).where(Chunk.id.in_(chunk_ids)))
    return {
        r.id: Locator(
            document_id=r.document_id,
            revision_id=r.revision_id,
            page=r.page,
            char_start=r.char_start,
            char_end=r.char_end,
        )
        for r in rows
    }


class _CacheArgs(TypedDict, total=False):
    execution_cache: ExecutionCache


def run_case(
    s: Session,
    files: Any,
    ev: EvaluationRow,
    case: EvalCaseRow,
    confirm_cost: bool,
    execution_cache: ExecutionCache | None = None,
) -> CaseResultRow:
    """문항 하나 실행 → 지표 값·실패 원인. 예외·시간 초과는 실패(0점)로 남긴다."""
    verify_case_input(ev, case)
    gold = [Locator.model_validate(g) for g in case.gold_locators]
    t0 = llm.monotonic()
    deadline = t0 + ev.limits.get("timeout_s", 30)
    out: dict[str, Any] | None = None
    sys_err: str | None = None
    cache_args: _CacheArgs = {"execution_cache": execution_cache} if execution_cache is not None else {}
    try:
        out = query.run_query(
            s,
            files,
            ev.project_id,
            case.question,
            version_id=ev.target,
            mode=ev.mode,
            confirm_cost=confirm_cost,
            group_id=ev.id,
            snapshot_id=ev.snapshot_id,
            kind="eval_case",
            deadline=deadline,
            history=ev.preflight.get("conversation", {}).get(case.id, {}).get("history", []),
            **cache_args,
        )
        if (out["run"].get("error") or {}).get("code") == "LLM_TIMEOUT":
            sys_err = "TIMEOUT"
        llm.check_deadline(deadline)
    except llm.LLMError as exc:
        sys_err = "TIMEOUT" if exc.code == "LLM_TIMEOUT" else exc.code
    except DomainError as e:
        if e.code in budget.STOP_CODES:
            raise
        sys_err = e.code
    except Exception as e:  # noqa: BLE001 — 문항 하나의 실패는 0점으로 남기고 계속
        sys_err = f"INTERNAL:{type(e).__name__}"
    stages: list[diagnose.StageView] = []
    gen: list[dict[str, Any]] = []
    final: list[dict[str, Any]] = []
    evidence: list[Locator] = []
    citations: list[Locator] = []
    support: list[Locator] = []
    answer_status = None
    err_code = None
    run_id = None
    if out is not None:
        run_id = out["run"]["run_id"]
    if out is not None and sys_err is None:
        run = out["run"]
        ids = [c["chunk_id"] for st in run["stages"] for c in st["candidates"]]
        with s.no_autoflush:
            locs = _locators(s, ids)
        retr = [st for st in run["stages"] if ":answer." not in st["name"]]
        gen = [st for st in run["stages"] if ":answer." in st["name"]]
        stages = [
            diagnose.StageView(st["name"], [locs[c["chunk_id"]] for c in st["candidates"] if c["chunk_id"] in locs])
            for st in retr
        ]
        if retr:
            final = [
                {"chunk_id": c["chunk_id"], "rank": c["rank"], "locator": locs[c["chunk_id"]].model_dump()}
                for c in retr[-1]["candidates"]
                if c["chunk_id"] in locs
            ]
        if gen:
            evidence = [locs[c["chunk_id"]] for c in gen[0]["candidates"] if c["chunk_id"] in locs]
        cited = [Citation.model_validate(c) for c in run.get("citations", [])]
        citations = [c.locator for c in cited]
        support = [loc for c in cited for loc in c.spans()]
        answer_status = run.get("answer_status")
        err_code = (run.get("error") or {}).get("code")

    jv: MetricValue | None = None
    if "faithfulness_judge" in ev.metrics:
        run_out = out or {}
        texts = {**run_out.get("texts", {}), **run_out.get("evidence_context", {})}
        stages_all = run_out.get("run", {}).get("stages", [])
        gen_ids = [c["chunk_id"] for st in stages_all if ":answer." in st["name"] for c in st["candidates"]]
        try:
            jv = _judge(
                s,
                ev,
                case.question,
                run_out.get("run", {}).get("answer"),
                [texts[i] for i in gen_ids if i in texts],
                sys_err,
                answer_status,
                confirm_cost,
                deadline=deadline,
            )
        except llm.LLMError as exc:
            sys_err = "TIMEOUT" if exc.code == "LLM_TIMEOUT" else exc.code
            jv = MetricValue.failed(sys_err)
    if sys_err is None and llm.monotonic() >= deadline:
        sys_err = "TIMEOUT"
        if jv is not None:
            jv = MetricValue.failed(sys_err)
    if sys_err == "TIMEOUT":
        # 마감 후 반환된 답변은 성공·보류로 해석하지 않는다.
        final, stages, evidence, citations, support = [], [], [], [], []
        answer_status = None
    latency = (llm.monotonic() - t0) * 1000

    with s.no_autoflush:
        snap_revs = set(_snapshot_revs(s, ev))
    version = s.get(PipelineVersion, ev.target)
    edges = [(str(a), str(b)) for a, b in version.spec.get("edges", [])] if version else []
    trace = diagnose.CaseTrace(
        edges=edges,
        answerable=case.answerable,
        gold=gold,
        stages=stages,
        k=ev.k,
        gold_in_snapshot=all(g.revision_id in snap_revs for g in gold),
        system_error=sys_err,
        answer_status=answer_status if ev.mode == "answer" else None,
        answer_error_code=err_code,
        citations=support,
        evidence=evidence,
    )
    dg = diagnose.classify(trace)
    # 답변은 실제로 넘긴 근거(앞뒤 조각 포함), 검색은 상위 k개의 글자 수를 센다.
    read = {**(out or {}).get("texts", {}), **(out or {}).get("evidence_context", {})}
    used = [c["chunk_id"] for c in gen[0]["candidates"]] if gen else [f["chunk_id"] for f in final[: ev.k]]
    cand_locs = [Locator.model_validate(f["locator"]) for f in final]
    ci = M.CaseInput(
        case.id, case.answerable, gold, None if sys_err else cand_locs, failed=bool(sys_err), failure_reason=sys_err
    )
    values: dict[str, Any] = {m: v.model_dump(mode="json") for m, v in M.case_values(ci, ev.k).items()}
    if ev.mode == "answer":
        if sys_err or answer_status in (None, "error"):
            abst = MetricValue.failed("실행·생성 오류")
        else:
            ok = (answer_status == "abstained") if not case.answerable else (answer_status == "answered")
            abst = MetricValue(status=MetricStatus.SCORED, value=1.0 if ok else 0.0)
        ev_ids = {(e.revision_id, e.char_start, e.char_end) for e in evidence}
        # 인용 없는 답은 확인할 근거가 없으므로 유효로 세지 않는다.
        valid = bool(citations) and all((c.revision_id, c.char_start, c.char_end) in ev_ids for c in citations)
        cite = (
            MetricValue(status=MetricStatus.SCORED, value=1.0 if valid else 0.0)
            if answer_status == "answered"
            else MetricValue(status=MetricStatus.EXCLUDED, reason="답 없음")
        )
        if any(m in ev.metrics for m in answer_metrics.ANSWER_TEXT_METRICS):
            text_metrics = answer_metrics.text_values(
                (out or {}).get("run", {}).get("answer"),
                case.reference_answer,
                case.answerable,
                answer_status,
                sys_err or ((err_code or "GENERATION_ERROR") if answer_status == "error" else None),
            )
            values.update({m: v.model_dump(mode="json") for m, v in text_metrics.items()})
        if any(m in ev.metrics for m in answer_metrics.EXTRA_TEXT_METRICS):
            extra = answer_metrics.extra_values(
                case.question,
                (out or {}).get("run", {}).get("answer"),
                case.reference_answer,
                case.answerable,
                answer_status,
                sys_err or ((err_code or "GENERATION_ERROR") if answer_status in (None, "error") else None),
                _facts(s, case),
                (((out or {}).get("generation") or {}).get("table") or {}).get("result"),
            )
            values.update({m: extra[m].model_dump(mode="json") for m in extra if m in ev.metrics})
        values["abstention_accuracy"] = abst.model_dump(mode="json")
        values["citation_validity"] = cite.model_dump(mode="json")
    if jv is not None:
        values["faithfulness_judge"] = jv.model_dump(mode="json")
    row = CaseResultRow(
        id=jobs.new_id("cr"),
        project_id=ev.project_id,
        evaluation_id=ev.id,
        case_id=case.id,
        seq=case.seq,
        run_id=run_id,
        failed=bool(sys_err),
        failure_reason=sys_err,
        candidates=final,
        answer_status=answer_status,
        values=values,
        cause=dg["cause"],
        diagnosis={
            "verdicts": dg["verdicts"],
            "hypotheses": dg["hypotheses"],
            "generation_evidence": diagnose.evidence_coverage(trace),
            "execution_cache": (out or {}).get("execution_cache"),
            "evaluated_input": case_input_snapshot(case),
            "tokens": (out or {}).get("run", {}).get("tokens"),
            "evidence_dna": (out or {}).get("evidence_dna"),
            "stage_timings": (out or {}).get("stage_timings"),
            "quote_verification": (out or {}).get("quote_verification"),
            "answer_grade": answer_match.grade(
                (out or {}).get("run", {}).get("answer"), case.reference_answer, case.question
            )
            if answer_status == "answered" and case.answerable
            else None,
            "rss_mib": memory.current_rss_mib(),
            "context_chars": None if sys_err else sum(len(read.get(x, "")) for x in used),
        },
        latency_ms=round(latency, 3),
    )
    s.add(row)
    return row


def _facts(s: Session, case: EvalCaseRow) -> list[str]:
    """등록한 원본 문항의 핵심 사실. 없으면 빈 목록(지표에서 제외)."""
    d = s.get(Dataset, case.dataset_id)
    rows = (d.import_manifest or {}).get("rows", []) if d is not None else []
    found = next((r for i, r in enumerate(rows, 1) if str(r.get("external_id") or f"row-{i}") == case.external_id), {})
    return list(found.get("key_facts") or [])


def _judge(
    s: Session,
    ev: EvaluationRow,
    question: str,
    answer: str | None,
    evidence: list[str],
    sys_err: str | None,
    answer_status: str | None,
    confirm_cost: bool,
    *,
    deadline: float | None = None,
) -> MetricValue:
    """근거 충실도 LLM 판정(추정). 답이 없으면 제외, 실행·판정 실패는 0점."""
    if sys_err:
        return MetricValue.failed(sys_err)
    if answer_status != "answered" or not answer:
        return MetricValue(status=MetricStatus.EXCLUDED, reason="답 없음")
    cfg = (ev.preflight.get("conditions") or {}).get("judge") or {}
    msgs = judge.build_messages(question, answer, evidence)
    try:
        llm.check_deadline(deadline)
        with s.no_autoflush:
            prov = budget.provider(s, cfg["provider_id"])
            reply, _cost, _info = budget.call(
                s,
                ev.project_id,
                prov,
                cfg["model"],
                msgs,
                cfg["max_tokens"],
                confirm_cost,
                transport=query.TRANSPORT,
                evaluation_id=ev.id,
                deadline=deadline,
                retries=2 if prov.paid else 0,
                stage="judge",
            )
    except DomainError as e:
        if e.code in budget.STOP_CODES:
            raise
        return MetricValue.failed(f"판정 차단: {e.code}")
    except llm.LLMError as e:
        if e.code == "LLM_TIMEOUT":
            raise
        return MetricValue.failed(f"판정 실패: {e.code}")
    score, why = judge.parse(reply.text)
    if score is None:
        return MetricValue.failed(why)
    return MetricValue(status=MetricStatus.SCORED, value=score, reason=why[:200] or None)


def _snapshot_revs(s: Session, ev: EvaluationRow) -> list[str]:
    snap = s.get(Snapshot, ev.snapshot_id)
    return list(snap.revision_ids) if snap else []


@jobs.handler("evaluation.run")
def _run(ctx: jobs.JobContext) -> None:
    eid = ctx.params["evaluation_id"]
    with ctx.db.session() as s:
        ev = s.get(EvaluationRow, eid)
        assert ev is not None
        if ev.project_id != ctx.project_id or ev.job_id != ctx.job_id:
            raise DomainError("JOB_RETRY_SUPERSEDED", "현재 평가에 연결된 작업만 실행할 수 있어요", status_code=409)
        ev.ended_at = None
        done = set(s.scalars(select(CaseResultRow.case_id).where(CaseResultRow.evaluation_id == eid)))
        todo = [c for c in ev.case_ids if c not in done]
        unsaved = _unsaved_paid_calls(s, eid)
        conditions = ev.preflight.get("conditions", {})
        if (
            ev.mode == "answer"
            and not conditions.get("external")
            and conditions.get("answer_rules_version") != ANSWER_RULES_VERSION
        ):
            if done and todo:
                raise DomainError(
                    "EVAL_RULES_CHANGED",
                    "중단된 뒤 답변 규칙이 바뀌어 이어서 실행하면 결과가 섞여요. 새 평가로 다시 실행하세요",
                    status_code=409,
                )
            if not done:
                ev.preflight = {
                    **ev.preflight,
                    "conditions": {**conditions, "answer_rules_version": ANSWER_RULES_VERSION},
                }
        made = ev.preflight.get("reproduction") or {}
        if made and made.get("code_sha256") != reproduction.code_sha256():
            # 접수한 뒤 앱이 바뀌었다. 이미 잰 문항이 있으면 두 코드의 결과가 섞이므로 비교에 쓰지 않는다.
            now = {"code_sha256": reproduction.code_sha256()} if not done else {"mixed": True}
            ev.preflight = {**ev.preflight, "reproduction": {**made, **now}}
        persistent = bool(ev.preflight.get("conditions", {}).get("execution_cache_persistent"))
        cache = (
            ExecutionCache()
            if ev.preflight.get("conditions", {}).get("execution_cache")
            and ev.split != "test"
            and not s.info.get("remote")
            else None
        )
    if unsaved:
        # 이어서 실행하면 그 문항을 다시 보내 같은 유료 호출이 두 번 나간다. 0점으로 채우지도 않는다.
        stop = DomainError(
            "EVAL_UNSAVED_PAID_CALL",
            "이미 보낸 유료 호출의 결과가 문항으로 저장되지 않아, 다시 보내지 않도록 이어서 실행을 멈췄어요"
            " — 비용·사용량에서 확인한 뒤 새 평가로 실행하세요",
            status_code=409,
            details={"calls": unsaved},
        )
        raise jobs.PolicyStopped(stop, completed=_finish(ctx, eid) > 0)
    disk = None
    revision = ""
    if cache is not None and persistent and isinstance(ctx.files, LocalFileStore):
        disk = ctx.files
        try:
            runtime = Path(__file__).resolve().parents[1] / "runtime"
            digest = hashlib.sha256(sys.version.encode())
            for package in ("numpy", "onnxruntime", "tokenizers", "kiwipiepy", "kiwipiepy_model", "snowballstemmer"):
                try:
                    digest.update(f"{package}:{version(package)}".encode())
                except PackageNotFoundError:
                    digest.update(f"{package}:missing".encode())
            for path in sorted(runtime.glob("*.py")):
                digest.update(path.name.encode())
                digest.update(hashlib.sha256(path.read_bytes()).digest())
            revision = digest.hexdigest()
            count = cache.restore_search(disk.get(ctx.project_id, "cache/search-v1.json"), revision)
            ctx.event("log", f"이전 작업 검색 캐시 {count}개 복원")
        except (OSError, ValueError, StorageError):
            pass
    if done:
        ctx.event("log", f"이어서 실행: 끝난 {len(done)}문항은 건너뜀")
    try:
        for cid in ctx.items(todo):
            with ctx.db.session() as s:
                ev = s.get(EvaluationRow, eid)
                case = s.get(EvalCaseRow, cid)
                deadline = ev.preflight.get("deadline_at") if ev is not None else None
                if deadline and jobs.now() >= datetime.fromisoformat(deadline):
                    raise DomainError("RESEARCH_TIME_LIMIT", "연구 시간 한도에 닿아 평가를 멈췄어요", status_code=409)
                assert ev is not None
                verify_case_input(ev, case)
                assert case is not None
                if cache is None:
                    row = run_case(s, ctx.files, ev, case, ctx.params.get("confirm_cost") is True)
                else:
                    row = run_case(s, ctx.files, ev, case, ctx.params.get("confirm_cost") is True, cache)
                failed = row.failed
            if failed:
                ctx.item_failed()
    except DomainError as e:
        if e.code not in budget.STOP_CODES and e.code not in ("EVAL_CASE_CHANGED", "RESEARCH_TIME_LIMIT"):
            raise
        # 정책 중단은 미실행 문항을 실패 0점으로 채우지 않는다.
        # 현재 미완료 문항의 Run/Case는 롤백되지만 이미 커밋된 비용은 원장에 남는다.
        executed = _finish(ctx, eid)
        raise jobs.PolicyStopped(e, completed=executed > 0) from e
    finally:
        if disk is not None and cache is not None and revision:
            try:
                disk.put(ctx.project_id, "cache/search-v1.json", cache.dump_search(revision))
            except (OSError, ValueError, StorageError):
                ctx.event("log", "검색 캐시 저장 실패 — 평가 결과에는 영향 없음")
    _finish(ctx, eid)
    ctx.event("log", "평가 완료")


def _unsaved_paid_calls(s: Session, eid: str) -> int:
    """v6 C06: 보냈을 수 있는 유료 호출 중 문항 결과로 남지 않은 것의 수.

    문항 결과는 그 문항의 유료 호출(예약·정산은 따로 커밋)이 끝난 뒤에 저장된다. 그래서 마지막 문항 결과보다
    늦게 만든 예약 중 '보내지 않음(released)'이 아닌 것은, 앱이 꺼지거나 저장 전에 멈춰 결과를 잃은 호출이다.
    전에는 재시도가 그 문항을 다시 실행해 같은 유료 호출을 다시 보냈다(중복 외부 실행).
    """
    last = s.scalar(select(func.max(CaseResultRow.created_at)).where(CaseResultRow.evaluation_id == eid))
    q = (
        select(func.count())
        .select_from(BudgetReservation)
        .where(BudgetReservation.evaluation_id == eid, BudgetReservation.state != "released")
    )
    if last is not None:
        q = q.where(BudgetReservation.created_at > last)
    return int(s.scalar(q) or 0)


def _finish(ctx: jobs.JobContext, eid: str) -> int:
    with ctx.db.session() as s:
        ev = s.get(EvaluationRow, eid)
        assert ev is not None
        report = summary(s, ev)
        ev.results = report["metrics"]
        ev.ended_at = jobs.now()
        return int(report["executed"])


# ---------------------------------------------------------------- 조회·리포트


def get_evaluation(s: Session, pid: str, eid: str) -> EvaluationRow:
    ev = s.get(EvaluationRow, eid)
    if ev is None or ev.project_id != pid:
        raise NotFoundError("평가")
    return ev


def results_of(s: Session, eid: str) -> list[CaseResultRow]:
    return list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == eid).order_by(CaseResultRow.seq)))


def _agg(rows: list[CaseResultRow], metric: str, k: int | None) -> MetricResult:
    vals = [MetricValue.model_validate(r.values[metric]) for r in rows if metric in r.values]
    return MetricResult.aggregate(metric, vals, k=k)


def _cause(r: CaseResultRow) -> str | None:
    return r.confirmed_cause or r.cause


def resources(rows: list[CaseResultRow]) -> dict[str, Any]:
    """문항이 끝날 때마다 잰 메모리와 모델 토큰. 재지 못한 값은 0이 아니라 None이다."""
    rss = [x for x in (r.diagnosis.get("rss_mib") for r in rows) if isinstance(x, int | float)]
    tokens = [x for x in (r.diagnosis.get("tokens") for r in rows) if isinstance(x, dict)]
    read = [x for x in (r.diagnosis.get("context_chars") for r in rows) if isinstance(x, int)]
    return {
        "peak_rss_mib": max(rss) if rss else None,
        "rss_samples": len(rss),
        "tokens_in": sum(int(x.get("tokens_in") or 0) for x in tokens) if tokens else None,
        "tokens_out": sum(int(x.get("tokens_out") or 0) for x in tokens) if tokens else None,
        "token_cases": len(tokens),
        "context_chars": round(sum(read) / len(read), 1) if read else None,
    }


def human_scores(rows: list[CaseResultRow]) -> dict[str, Any]:
    """사람이 매긴 점수. 자동 지표·LLM 판정과 섞지 않고 따로 낸다."""
    found = [r.diagnosis["human"]["score"] for r in rows if r.diagnosis.get("human")]
    return {"rated": len(found), "total": len(rows), "mean": sum(found) / len(found) if found else None}


def crowd_scores(rows: list[CaseResultRow]) -> dict[str, Any]:
    """여러 사람이 매긴 점수(crowd_review에서 읽은 것). 내가 매긴 점수와도 섞지 않는다."""
    found = [r.diagnosis["crowd"] for r in rows if r.diagnosis.get("crowd")]
    several = [x for x in found if x["raters"] > 1]  # 한 사람만 본 답은 일치한다고 볼 수 없다
    return {
        "rated": len(found),
        "total": len(rows),
        "mean": sum(x["mean"] for x in found) / len(found) if found else None,
        "agreement": sum(x["agreement"] for x in several) / len(several) if several else None,
        "single_rater": sum(x["raters"] == 1 for x in found),
    }


def set_human_score(s: Session, pid: str, eid: str, crid: str, body: dict[str, Any]) -> CaseResultRow:
    ev = get_evaluation(s, pid, eid)
    r = s.get(CaseResultRow, crid)
    if r is None or r.evaluation_id != ev.id:
        raise NotFoundError("문항 결과")
    score, note = body.get("score"), str(body.get("note") or "").strip()
    if score is not None and (isinstance(score, bool) or score not in (0, 0.5, 1)):
        raise DomainError("VALIDATION_ERROR", "사람 점수는 0, 0.5, 1 가운데 하나예요", status_code=422)
    if len(note) > 500:
        raise DomainError("VALIDATION_ERROR", "메모는 500자까지예요", status_code=422)
    human = None if score is None else {"score": float(score), "note": note or None, "at": jobs.now().isoformat()}
    r.diagnosis = {**r.diagnosis, "human": human}
    return r


NEXT_CHECKS = {
    "system_error": ("manual", "실행 오류·시간 초과·색인 및 제공자 상태부터 확인"),
    "no_data": ("manual", "원본 리비전과 정답 근거 매핑을 확인"),
    "filter_drop": ("manual", "실제 탈락 필터 및 메타데이터·유효기간을 검토"),
    "retrieval_miss": ("architecture", "검색 후보·질의 변환·검색 방식의 누락 가설 비교"),
    "rerank_drop": ("parameter", "재순위 노드와 후보 수 설정을 비교"),
    "rank_low": ("parameter", "검색 후보 수·결합·최종 순위 설정을 비교"),
    "abstain_wrong": ("parameter", "생성 입력 근거 수 및 보류 기준을 비교"),
    "generation_error": ("parameter", "생성 입력·인용·답변 설정을 검토"),
}


def diagnostic_priorities(rows: list[CaseResultRow]) -> list[dict[str, Any]]:
    groups: dict[str, list[CaseResultRow]] = {}
    for row in rows:
        cause = _cause(row)
        if cause is not None and cause in NEXT_CHECKS:
            groups.setdefault(cause, []).append(row)
    out = []
    for cause, cases in groups.items():
        strategy, action = NEXT_CHECKS[cause]
        losses: dict[str, int] = {}
        for row in cases:
            for stage in {
                v["lost_at"]
                for v in row.diagnosis.get("verdicts", [])
                if v.get("lost_at") and v.get("verdict") == cause
            }:
                losses[stage] = losses.get(stage, 0) + 1
        out.append(
            {
                "cause": cause,
                "label": diagnose.CAUSE_LABEL[cause],
                "count": len(cases),
                "confirmed": sum(row.confirmed_cause == cause for row in cases),
                "case_result_ids": [row.id for row in cases[:3]],
                "stages": sorted(losses, key=lambda stage: (-losses[stage], stage)),
                "strategy": strategy,
                "action": action,
            }
        )
    return sorted(out, key=lambda item: (item["strategy"] != "manual", -item["count"], item["cause"]))


def summary(s: Session, ev: EvaluationRow) -> dict[str, Any]:
    rows = results_of(s, ev.id)
    metrics = {m: _agg(rows, m, ev.k if m in M.RETRIEVAL_METRICS else None).model_dump(mode="json") for m in ev.metrics}
    for m in metrics:
        metrics[m]["is_estimate"] = m in JUDGE_METRICS  # LLM 판정은 항상 '추정'
    causes: dict[str, dict[str, int]] = {}
    for r in rows:
        c = _cause(r)
        if c:
            e = causes.setdefault(c, {"count": 0, "confirmed": 0})
            e["count"] += 1
            e["confirmed"] += 1 if r.confirmed_cause else 0
    lat = [r.latency_ms for r in rows if r.latency_ms is not None]
    by_type = breakdown(s, ev, rows)
    completed = len(rows)
    observed = [float(x) for x in lat if math.isfinite(x) and x >= 0]
    remaining = max(0, len(ev.case_ids) - completed)
    eta = round(sum(observed) / len(observed) * remaining / 1000, 1) if observed else None
    if remaining == 0:
        eta = 0.0
    evidence_rows = [r.diagnosis.get("generation_evidence") for r in rows]
    evidence_counts = {
        status: sum(bool(x and x.get("status") == status) for x in evidence_rows)
        for status in ("retrieval_incomplete", "generation_input_incomplete", "complete")
    }
    cache_totals = {
        key: sum(int((r.diagnosis.get("execution_cache") or {}).get(key, 0)) for r in rows)
        for key in ("hits", "misses", "evictions")
    }
    return {
        "id": ev.id,
        "conditions": ev.preflight.get("conditions"),
        "preflight_counts": ev.preflight.get("eligible_counts"),
        "job_id": ev.job_id,
        "executed": len(rows),
        "total": len(ev.case_ids),
        "partial": len(rows) < len(ev.case_ids),
        "execution": {
            "remaining": remaining,
            "eta_s": eta,
            "observed_cases": len(observed),
            "eta_is_estimate": True,
            "cache_enabled": bool(ev.preflight.get("conditions", {}).get("execution_cache")),
            "persistent_cache": bool(ev.preflight.get("conditions", {}).get("execution_cache_persistent")),
            "cache": cache_totals,
        },
        "final": ev.split == "test",
        "external": bool(ev.preflight.get("conditions", {}).get("external")),
        "cost": {
            **budget.evaluation_cost(s, ev.id),
            "max_cost": ev.limits.get("max_cost"),
            "tracked": ev.preflight.get("budget_scope_version") == 1,
        },
        "metrics": metrics,
        "failures": {
            c: {**v, "label": diagnose.CAUSE_LABEL[c]}
            for c, v in sorted(causes.items(), key=lambda kv: -kv[1]["count"])
        },
        "latency_ms": {"p50": M.percentile(lat, 0.5), "p95": M.percentile(lat, 0.95)},
        "resources": resources(rows),
        "human": human_scores(rows),
        "crowd": crowd_scores(rows),
        "by_type": by_type,
        "by_turn": turn_breakdown(ev, rows),
        "interpretation": interpret(metrics, by_type, causes, len(rows), len(ev.case_ids)),
        "generation_evidence": {"measured": sum(evidence_counts.values()), **evidence_counts},
        "evidence_receipt": evidence_receipt(rows),
        "diagnostic_priorities": (
            [] if ev.preflight.get("conditions", {}).get("external") else diagnostic_priorities(rows)
        ),
        "comparable_with": [
            e.id
            for e in s.scalars(
                select(EvaluationRow).where(
                    EvaluationRow.project_id == ev.project_id,
                    EvaluationRow.dataset_id == ev.dataset_id,
                    EvaluationRow.id != ev.id,
                )
            )
            if comparison_key(e) == comparison_key(ev)
            and len(results_of(s, e.id)) == len(e.case_ids)
            and len(rows) == len(ev.case_ids)
        ],
        "created_at": ev.created_at,
        "ended_at": ev.ended_at,
    }


def evidence_receipt(rows: list[CaseResultRow]) -> dict[str, Any]:
    """v6.1 Evidence DNA 영수증 집계 — 인용 대조·게이트·사람 검토 보류·함정 문항·토큰/비용."""
    dnas = [d for r in rows if isinstance(d := r.diagnosis.get("evidence_dna"), dict)]
    statuses: dict[str, int] = {}
    for d in dnas:
        key = str(d.get("status"))
        statuses[key] = statuses.get(key, 0) + 1
    gate_enabled = [d["gate"] for d in dnas if (d.get("gate") or {}).get("enabled")]
    cells = [d.get("cells") or {} for d in dnas]
    tokens_in = sum(int(d["tokens"]["input"]) for d in dnas if (d.get("tokens") or {}).get("input") is not None)
    tokens_out = sum(int(d["tokens"]["output"]) for d in dnas if (d.get("tokens") or {}).get("output") is not None)
    cost = sum(float(d["cost"]["amount"]) for d in dnas if (d.get("cost") or {}).get("amount") is not None)
    traps = [r for r in rows if (r.diagnosis.get("evaluated_input") or {}).get("answerable") is False]
    return {
        "cases": len(dnas),
        "status": statuses,
        "quote": {
            "verified": sum(1 for d in dnas if d.get("quote_verified") is True),
            "unverified": sum(1 for d in dnas if d.get("quote_verified") is False),
            "not_checked": sum(1 for d in dnas if d.get("quote_verified") is None),
        },
        "gate": {
            "enabled": len(gate_enabled),
            "open": sum(1 for g in gate_enabled if g.get("open") is True),
            "closed": sum(1 for g in gate_enabled if g.get("open") is False),
        },
        "human_review": {
            "required": sum(1 for d in dnas if (d.get("human_review") or {}).get("required")),
            "low_confidence_cells": sum(int(c.get("needs_human_review", 0)) for c in cells),
        },
        "unverified_cells_used_in_answer": sum(int(c.get("unverified_used_in_answer", 0)) for c in cells),
        "traps": {
            "total": len(traps),
            "abstained": sum(1 for r in traps if r.answer_status == "abstained"),
        },
        "tokens": {"input": tokens_in, "output": tokens_out},
        "cost": {"amount": cost},
    }


def turn_breakdown(ev: EvaluationRow, rows: list[CaseResultRow]) -> list[dict[str, Any]]:
    groups: dict[int, list[CaseResultRow]] = {}
    context = ev.preflight.get("conversation", {})
    for row in rows:
        if row.case_id in context:
            groups.setdefault(context[row.case_id]["turn"], []).append(row)
    return [
        {
            "turn": turn,
            "n": len(items),
            "metrics": {
                m: _agg(items, m, ev.k if m in M.RETRIEVAL_METRICS else None).model_dump(mode="json")
                for m in ev.metrics
            },
        }
        for turn, items in sorted(groups.items())
    ]


def breakdown(s: Session, ev: EvaluationRow, rows: list[CaseResultRow] | None = None) -> list[dict[str, Any]]:
    """질문 유형별 지표. 유형별 n의 합 = 전체 n."""
    rows = results_of(s, ev.id) if rows is None else rows
    qtype = {c.id: (c.qtype or "미지정") for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_(ev.case_ids)))}
    groups: dict[str, list[CaseResultRow]] = {}
    for r in rows:
        evaluated = r.diagnosis.get("evaluated_input") or {}
        groups.setdefault(evaluated.get("qtype", qtype.get(r.case_id)) or "미지정", []).append(r)
    return [
        {
            "type": t,
            "n": len(rs),
            "metrics": {
                m: _agg(rs, m, ev.k if m in M.RETRIEVAL_METRICS else None).model_dump(mode="json") for m in ev.metrics
            },
        }
        for t, rs in sorted(groups.items())
    ]


def interpret(
    metrics: dict[str, Any], by_type: list[dict[str, Any]], causes: dict[str, dict[str, int]], executed: int, total: int
) -> dict[str, Any]:
    """규칙 기반 해석 문장(LLM 없음). 데이터가 없어도 깨지지 않는다."""
    lines: list[str] = []
    actions: list[str] = []
    if executed < total:
        lines.append(f"{total}문항 중 {executed}문항만 실행됐어요.")
    rec = metrics.get("recall")
    if rec is not None and rec.get("value") is None and rec.get("unsupported", 0) > 0:
        lines.append("후보 원문 위치가 제공되지 않아 검색 지표는 N/A예요.")
        actions.append("외부 응답에 후보 위치가 있다면 매핑을 확인하세요")
    elif rec is None or rec.get("value") is None:
        lines.append("평가 가능한 문항(답변 가능 + 정답 근거 있음)이 없어 검색 지표를 계산하지 못했어요.")
        actions.append("평가셋에서 정답 근거를 지정하고 검수를 마치세요")
    else:
        lines.append(
            f"정답 근거를 상위 {rec['k']}개 안에서 찾은 비율(Recall)은 {rec['value']:.2f}예요"
            f"(평가 {rec['eligible']}문항, 실패 {rec['failed']}건 0점 포함)."
        )
        typed = [
            (t["type"], t["metrics"]["recall"]["value"])
            for t in by_type
            if "recall" in t["metrics"] and t["metrics"]["recall"]["value"] is not None
        ]
        if len(typed) > 1 and min(v for _, v in typed) < max(v for _, v in typed):  # 차이가 있을 때만
            worst = min(typed, key=lambda x: x[1])
            lines.append(f"가장 약한 질문 유형은 '{worst[0]}'(Recall {worst[1]:.2f})예요.")
    em = metrics.get("answer_exact_match")
    if em and em.get("value") is not None and em["value"] < 1:
        lines.append("검수 정답과 문자열이 다른 답변이 있어요. 의미·사실 오류인지는 별도 확인이 필요해요.")
        actions.append("불일치 문항에서 정답 근거 검색 여부와 실제 답변을 비교하고, 같은 dev 문항으로 재평가하세요")
    if causes:
        top, v = max(causes.items(), key=lambda kv: kv[1]["count"])
        lines.append(f"가장 많은 실패 원인은 '{diagnose.CAUSE_LABEL[top]}'({v['count']}건)예요.")
        for cause in sorted(causes, key=lambda c: -causes[c]["count"]):
            actions.append(f"{diagnose.CAUSE_LABEL[cause]}: {NEXT_ACTION[cause]}")
    elif executed:
        lines.append("확정·분류된 실패 원인이 없어요. 미측정 지표와 답변 불일치는 따로 확인하세요.")
    return {"sentences": lines, "next_actions": actions}


NEXT_ACTION = {
    "retrieval_miss": "하이브리드 검색(BM25+dense)이나 질의 확장 실험을 만들어 보세요",
    "rank_low": "top-k를 늘리거나 재순위 노드를 추가하는 실험을 만들어 보세요",
    "filter_drop": "메타데이터 필터 조건이 정답 문서를 빼지 않는지 확인하세요",
    "rerank_drop": "재순위 top을 늘리거나 재순위 방식을 바꿔 비교하세요",
    "abstain_wrong": "근거 수(evidence_k)나 추출형 답변 기준(min_overlap)을 조정해 보세요",
    "generation_error": "답변 노드 설정과 인용 형식을 확인하세요",
    "system_error": "Job 기록에서 오류를 확인하고 다시 실행하세요",
    "no_data": "자료가 바뀐 문항의 정답 근거를 다시 지정하세요",
    "structure_loss": "원본과 표를 견줘 칸을 검토하거나 표를 다시 읽으세요",
    "row_column": "질문에 문서·항목 이름을 넣거나 표 계산을 켠 실험을 만들어 보세요",
    "period_unit": "질문에 연도와 단위를 적고 표 머리글을 원본과 견주세요",
    "calculation": "표 계산을 켜고 계산에 쓴 칸을 확인하세요",
    "over_abstain": "보류한 칸을 원본과 견줘 승인하세요",
}


def case_detail(s: Session, pid: str, eid: str, crid: str) -> dict[str, Any]:
    ev = get_evaluation(s, pid, eid)
    r = s.get(CaseResultRow, crid)
    if r is None or r.evaluation_id != ev.id:
        raise NotFoundError("문항 결과")
    case = s.get(EvalCaseRow, r.case_id)
    run = query.get_run(s, pid, r.run_id) if r.run_id else None
    evaluated = r.diagnosis.get("evaluated_input") or (case_input_snapshot(case) if case else {})
    fails = [x.id for x in results_of(s, ev.id) if _cause(x)]
    i = fails.index(r.id) if r.id in fails else -1
    return {
        **case_result_out(r),
        "question": evaluated.get("question"),
        "answerable": evaluated.get("answerable"),
        "gold_locators": evaluated.get("gold_locators", []),
        "reference_answer": evaluated.get("reference_answer"),
        "answer": (run or {}).get("run", {}).get("answer"),
        "trace": (run or {}).get("run", {}).get("stages", []),
        "prev_failure": fails[i - 1] if i > 0 else None,
        "next_failure": fails[i + 1] if 0 <= i < len(fails) - 1 else None,
    }


def case_result_out(r: CaseResultRow) -> dict[str, Any]:
    return {
        "id": r.id,
        "case_id": r.case_id,
        "seq": r.seq,
        "run_id": r.run_id,
        "failed": r.failed,
        "failure_reason": r.failure_reason,
        "answer_status": r.answer_status,
        "candidates": r.candidates,
        "values": r.values,
        "cause": r.cause,
        "cause_label": diagnose.CAUSE_LABEL.get(r.cause or "", None),
        "confirmed_cause": r.confirmed_cause,
        "diagnosis": r.diagnosis,
        "note": r.note,
        "latency_ms": r.latency_ms,
    }


def set_diagnosis(s: Session, pid: str, eid: str, crid: str, body: dict[str, Any]) -> CaseResultRow:
    ev = get_evaluation(s, pid, eid)
    r = s.get(CaseResultRow, crid)
    if r is None or r.evaluation_id != ev.id:
        raise NotFoundError("문항 결과")
    if "confirmed_cause" in body:
        c = body["confirmed_cause"]
        if c is not None and c not in diagnose.CAUSE_LABEL:
            raise DomainError(
                "VALIDATION_ERROR", f"원인은 {', '.join(diagnose.CAUSE_LABEL)} 중 하나예요", status_code=422
            )
        r.confirmed_cause = c
    if "note" in body:
        r.note = (str(body["note"]).strip() or None) if body["note"] is not None else None
    return r


def report_md(s: Session, ev: EvaluationRow) -> str:
    sm = summary(s, ev)
    c = sm["conditions"] or {}
    out = [
        f"# 평가 리포트 {ev.id}",
        "",
        f"- 대상 버전: {c.get('target')} · 구성 해시 {str(c.get('config_hash'))[:12]}",
        f"- 평가셋: {c.get('dataset_id')} v{c.get('dataset_version')} · split {c.get('split') or '전체'}",
        f"- 스냅샷: {c.get('snapshot_id')} · k={ev.k} · 지표 정의 v{ev.metric_def_version}",
        f"- 실행: {sm['executed']} / {sm['total']}문항",
        *(["- 검색 지표 단위: 문서(원문 위치는 받지 않음)"] if c.get("candidate_level") == "document" else []),
        "",
        "## 해석",
        *[f"- {x}" for x in sm["interpretation"]["sentences"]],
        "",
        "## 지표 (미측정 —, 미지원 N/A, 실패 0점)",
        "",
        "| 지표 | 값 | 평가 | 정상 | 실패(0점) | N/A | 제외 |",
        "|---|---|---|---|---|---|---|",
    ]
    for m, r in sm["metrics"].items():
        val = "—" if r["value"] is None else f"{r['value']:.3f}"
        out.append(
            f"| {m} | {val} | {r['eligible']} | {r['scored']} | {r['failed']} | {r['unsupported']} | {r['excluded']} |"
        )
    out += ["", "## 실패 원인", ""]
    if sm["failures"]:
        out += [f"- {v['label']}: {v['count']}건(확정 {v['confirmed']})" for v in sm["failures"].values()]
    else:
        out.append("- 없음")
    out += ["", "## 질문 유형별 Recall", ""]
    for t in sm["by_type"]:
        r = t["metrics"].get("recall")
        val = "—" if not r or r["value"] is None else f"{r['value']:.3f}"
        out.append(f"- {t['type']}: {val} (n={t['n']})")
    return "\n".join(out) + "\n"


COMPARE_CONDITION_FIELDS = (
    ("dataset_id", "평가셋"),
    ("dataset_version", "평가셋 버전"),
    ("split", "split"),
    ("k", "k"),
    ("metric_def_version", "지표 정의"),
    ("answer_rules_version", "답변 규칙"),
    ("snapshot_id", "스냅샷"),
    ("candidate_level", "검색 지표 단위"),
)


def compare_evaluations(s: Session, pid: str, a: str, b: str) -> dict[str, Any]:
    """두 평가 결과의 A/B 비교 카드(Shareable Eval Card)와 Markdown. 조건이 다르면 경고를 붙인다."""
    if a == b:
        raise DomainError(
            "VALIDATION_ERROR", "같은 평가끼리는 비교할 수 없어요 — 서로 다른 두 평가를 고르세요", status_code=422
        )
    sm_a = summary(s, get_evaluation(s, pid, a))
    sm_b = summary(s, get_evaluation(s, pid, b))
    card = eval_compare.compare_runs(
        eval_compare.run_from_studio_summary(sm_a), eval_compare.run_from_studio_summary(sm_b)
    )
    cond_a, cond_b = sm_a.get("conditions") or {}, sm_b.get("conditions") or {}
    diffs = [
        f"{label} {cond_a.get(key)} ≠ {cond_b.get(key)}"
        for key, label in COMPARE_CONDITION_FIELDS
        if cond_a.get(key) != cond_b.get(key)
    ]
    warnings: list[str] = card["warnings"]
    if diffs:
        warnings.append("평가 조건이 달라요: " + " · ".join(diffs) + ". 같은 조건의 평가끼리 비교하세요.")
    elif b not in (sm_a.get("comparable_with") or []):
        warnings.append("같은 비교 조건으로 등록된 평가가 아니에요(부분 실행 등). 조건 차이를 확인하세요.")
    for step, sm in (("A", sm_a), ("B", sm_b)):
        if sm.get("partial"):
            warnings.append(
                f"Run {step}가 부분 실행이에요({sm['executed']}/{sm['total']}문항) — 남은 문항을 채운 뒤 비교하세요."
            )
    return {"card": card, "markdown": eval_compare.to_markdown(card)}


def spreadsheet_safe(value: Any) -> Any:
    """엑셀이 수식으로 실행할 수 있는 글 앞에 '를 붙인다. 질문은 남이 만든 자료일 수 있다."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def cases_csv(s: Session, ev: EvaluationRow) -> str:
    q = {c.id: c for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_(ev.case_ids)))}
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = [m for m in ev.metrics]
    w.writerow(["seq", "question", "type", "status", "cause", "confirmed_cause", "latency_ms", *cols])
    for r in results_of(s, ev.id):
        c = q.get(r.case_id)
        evaluated = r.diagnosis.get("evaluated_input") or (case_input_snapshot(c) if c else {})
        vals = []
        for m in cols:
            v = r.values.get(m) or {}
            st = v.get("status")
            vals.append(
                "N/A" if st == "unsupported" else "" if st == "excluded" else v.get("value") if "value" in v else ""
            )
        w.writerow(
            [
                r.seq,
                spreadsheet_safe(evaluated.get("question", "")),
                spreadsheet_safe(evaluated.get("qtype") or ""),
                "failed" if r.failed else "ok",
                r.cause or "",
                r.confirmed_cause or "",
                r.latency_ms,
                *vals,
            ]
        )
    return buf.getvalue()


def list_evaluations(s: Session, pid: str) -> list[dict[str, Any]]:
    rows = s.scalars(
        select(EvaluationRow).where(EvaluationRow.project_id == pid).order_by(EvaluationRow.created_at.desc())
    )
    return [
        {
            "id": e.id,
            "dataset_id": e.dataset_id,
            "split": e.split,
            "target": e.target,
            "mode": e.mode,
            "k": e.k,
            "job_id": e.job_id,
            "executed": len(results_of(s, e.id)),
            "total": len(e.case_ids),
            "created_at": e.created_at,
            "ended_at": e.ended_at,
        }
        for e in rows
    ]
