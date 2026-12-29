"""유료 호출 게이트(절대 규칙 6): 외부 전송 정책 → 한도 0원 → 단가 미상 → 예상 비용 > 남은 한도 → 확인 요청.

네트워크 호출 전에 모두 검사한다. 하나라도 걸리면 호출 0회.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import Engine, case, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..domain import run_mode
from ..domain.providers import Price, PricingSettings, Provider, ProvidersSettings
from ..errors import DomainError, NotFoundError
from ..runtime import llm
from ..storage.db import BudgetLock, BudgetReservation, Database, Project, UsageRecord
from ..storage.models_data import EvaluationRow, ExperimentCandidateRow
from . import consent
from .settings_service import app_budget, get_section


def provider(s: Session, provider_id: str) -> Provider:
    items = ProvidersSettings.model_validate(get_section(s, "providers")).items
    p = next((x for x in items if x.id == provider_id), None)
    if p is None:
        raise DomainError(
            "PROVIDER_UNKNOWN",
            f"제공자 '{provider_id}'가 없어요 — 앱 설정 > AI 모델·API에서 추가하세요",
            status_code=422,
        )
    if not p.enabled:
        raise DomainError("PROVIDER_DISABLED", f"제공자 '{provider_id}'가 꺼져 있어요", status_code=422)
    return p


def price_of(s: Session, p: Provider, model: str) -> Price | None:
    items = PricingSettings.model_validate(get_section(s, "pricing")).items
    return next((x for x in items if x.provider_kind == p.kind and x.model == model), None)


def estimate_tokens(text: str) -> int:
    """대략적 토큰 수(한국어 혼합 기준 글자 1.5자당 1토큰). 화면에는 '추정'으로 표시한다."""
    return max(1, int(len(text) / 1.5))


def month_spend(s: Session, project_id: str | None = None) -> float:
    now = datetime.now(UTC)
    start = datetime(now.year, now.month, 1, tzinfo=UTC)
    q = select(func.coalesce(func.sum(UsageRecord.cost_est), 0.0)).where(UsageRecord.created_at >= start)
    if project_id:
        q = q.where(UsageRecord.project_id == project_id)
    return float(s.scalar(q) or 0.0)


def reserved_total(s: Session, project_id: str | None = None) -> float:
    """미정산 예약은 월이 바뀌어도 자동 해제하지 않는다."""
    q = select(func.coalesce(func.sum(BudgetReservation.estimate), 0.0)).where(
        BudgetReservation.state.in_(("reserved", "unknown"))
    )
    if project_id:
        q = q.where(BudgetReservation.project_id == project_id)
    return float(s.scalar(q) or 0.0)


def unresolved_count(s: Session) -> int:
    q = select(func.count()).select_from(BudgetReservation).where(BudgetReservation.state == "unknown")
    return int(s.scalar(q) or 0)


def _uncertain(s: Session) -> bool:
    """실제 지출을 모르는 상태에서는 추가 유료 호출을 중지한다(무료 호출은 허용)."""
    cutoff = datetime.now(UTC) - timedelta(minutes=STALE_MINUTES)
    stale = (
        select(func.count())
        .select_from(BudgetReservation)
        .where(BudgetReservation.state == "reserved", BudgetReservation.created_at < cutoff)
    )
    now = datetime.now(UTC)
    start = datetime(now.year, now.month, 1, tzinfo=UTC)
    legacy = (
        select(func.count())
        .select_from(UsageRecord)
        .where(UsageRecord.created_at >= start, UsageRecord.cost_est.is_(None))
    )
    return bool(unresolved_count(s) or s.scalar(stale) or s.scalar(legacy))


# 평가를 계속 실행해도 안 되는 정책 오류: 미실행 문항을 0점으로 채우지 않는다.
STOP_CODES = frozenset(
    {
        "EVAL_COST_LIMIT",
        "EVAL_COST_HISTORY_UNKNOWN",
        "BUDGET_EXCEEDED",
        "BUDGET_ZERO",
        "BUDGET_RECONCILIATION_REQUIRED",
        "BUDGET_STORAGE",
        *consent.CODES,
        "EXTERNAL_BLOCKED",
        "PRICE_UNKNOWN",
        "PRICE_INVALID",
        "COST_CONFIRM_REQUIRED",
        "PROVIDER_CHANGED",
        "PRICE_CHANGED",
        "EXPERIMENT_COST_LIMIT",
        "EXPERIMENT_APPROVAL_REQUIRED",
        "PROVIDER_UNKNOWN",
        "PROVIDER_DISABLED",
        "LOCAL_PROVIDER_REQUIRED",
    }
)


def evaluation_cost(s: Session, evaluation_id: str) -> dict[str, Any]:
    """평가 전체 기간의 정산액 및 미정산 예약. 재시도·월 경계에도 유지한다."""
    row = s.execute(
        select(
            func.coalesce(
                func.sum(case((BudgetReservation.state == "settled", BudgetReservation.actual_cost), else_=0.0)), 0.0
            ),
            func.coalesce(
                func.sum(
                    case(
                        (BudgetReservation.state.in_(("reserved", "unknown")), BudgetReservation.estimate),
                        else_=0.0,
                    )
                ),
                0.0,
            ),
            func.count(),
        ).where(
            BudgetReservation.evaluation_id == evaluation_id,
            BudgetReservation.state != "released",
        )
    ).one()
    return {"settled_est": float(row[0]), "reserved_est": float(row[1]), "tracked_calls": int(row[2])}


def experiment_cost(s: Session, experiment_id: str) -> dict[str, float]:
    ids = select(ExperimentCandidateRow.evaluation_id).where(ExperimentCandidateRow.experiment_id == experiment_id)
    row = s.execute(
        select(
            func.coalesce(
                func.sum(case((BudgetReservation.state == "settled", BudgetReservation.actual_cost), else_=0.0)), 0.0
            ),
            func.coalesce(
                func.sum(
                    case(
                        (BudgetReservation.state.in_(("reserved", "unknown")), BudgetReservation.estimate),
                        else_=0.0,
                    )
                ),
                0.0,
            ),
        ).where(BudgetReservation.evaluation_id.in_(ids))
    ).one()
    return {"settled_est": float(row[0]), "reserved_est": float(row[1])}


def _check_approval(s: Session, ev: EvaluationRow, p: Provider, model: str) -> dict[str, Any] | None:
    approval = ev.preflight.get("auto_approval")
    if approval is None:
        return None
    if approval["providers"].get(p.id) != p.model_dump(mode="json"):
        raise DomainError("PROVIDER_CHANGED", "실험 승인 이후 제공자 설정이 변경됐어요", status_code=409)
    if p.paid:
        price = price_of(s, p, model)
        if price is None or price.model_dump(mode="json") != approval["prices"].get(f"{p.id}:{model}"):
            raise DomainError("PRICE_CHANGED", "실험 승인 이후 모델·단가가 변경됐어요", status_code=409)
        if not approval["paid"]:
            raise DomainError("EXPERIMENT_APPROVAL_REQUIRED", "유료 실험 승인이 없어요", status_code=409)
    return approval


def remaining_budget(s: Session, project_id: str) -> float:
    """월 사용액과 미정산 예약을 모두 제외한 추정 잔액."""
    proj = s.get(Project, project_id)
    proj_limit = proj.budget_limit if proj else 0.0
    return min(
        proj_limit - month_spend(s, project_id) - reserved_total(s, project_id),
        app_budget(s).app_limit - month_spend(s) - reserved_total(s),
    )


def gate(
    s: Session,
    project_id: str,
    p: Provider,
    model: str,
    prompt_text: str,
    max_tokens: int,
    confirmed: bool,
    *,
    extra_input_tokens: int = 0,
) -> dict[str, Any]:
    """유료 호출 허용 여부. 허용되면 예상 정보를, 아니면 DomainError(호출 없음).

    extra_input_tokens는 텍스트로 셀 수 없는 비전 이미지 등의 추가 입력 토큰 추정이다(기본 0).
    """
    if not p.paid:
        # 무료라는 사실이 외부 전송을 허용한다는 의미는 아니다.
        url = urlsplit(p.base_url)
        if url.hostname not in ("127.0.0.1", "::1") or url.username or url.password:
            raise DomainError(
                "LOCAL_PROVIDER_REQUIRED",
                "Ollama는 로컬 루프백 주소(127.0.0.1 또는 ::1)만 사용할 수 있어요",
                status_code=403,
                stage="generate",
            )
        return {"paid": False, "estimate": 0.0}
    consent.require_external(s, project_id, paid=True)
    if not run_mode.allows(p):
        raise DomainError(
            "RUN_MODE_BLOCKED",
            f"지금 실행 모드({run_mode.configured()})에서는 이 제공자를 부를 수 없어요 — 외부로 보낸 것은 없어요",
            status_code=403,
            stage="generate",
        )
    sec = get_section(s, "security")
    if sec.get("external_transfer", "block") == "block":
        raise DomainError(
            "EXTERNAL_BLOCKED",
            "외부 전송이 차단돼 있어요 — 앱 설정 > 보안에서 '실행할 때마다 묻기'로 바꿔야 외부 API를 쓸 수 있어요",
            status_code=403,
            stage="generate",
        )
    proj = s.get(Project, project_id)
    proj_limit = proj.budget_limit if proj else 0.0
    app_limit = app_budget(s).app_limit
    if proj_limit <= 0 or app_limit <= 0:
        raise DomainError(
            "BUDGET_ZERO",
            f"비용 한도가 0원이라 유료 API를 부르지 않았어요(프로젝트 {proj_limit:,.0f}원 · 앱 {app_limit:,.0f}원)"
            " — 로컬 모델(Ollama)이나 추출형 답변을 쓰세요",
            status_code=402,
            stage="generate",
            details={"project_limit": proj_limit, "app_limit": app_limit},
        )
    price = price_of(s, p, model)
    if price is None:
        raise DomainError(
            "PRICE_UNKNOWN",
            f"{p.kind}/{model} 단가를 몰라 비용을 추정할 수 없어 부르지 않았어요"
            " — 비용·사용량 설정에서 단가를 입력하세요",
            status_code=402,
            stage="generate",
        )
    if _uncertain(s):
        raise DomainError(
            "BUDGET_RECONCILIATION_REQUIRED",
            "정산되지 않은 유료 호출이 있어 추가 유료 호출을 멈췄어요"
            " — 앱 설정 > 비용·사용량에서 실제 청구를 확인하고 정리하세요",
            status_code=409,
            stage="generate",
        )
    if not isinstance(extra_input_tokens, int) or isinstance(extra_input_tokens, bool) or extra_input_tokens < 0:
        raise DomainError("PRICE_INVALID", "추가 입력 토큰 추정값이 올바르지 않아요", status_code=422, stage="generate")
    tin, tout = estimate_tokens(prompt_text) + extra_input_tokens, max_tokens
    est = tin / 1000 * price.input_per_1k + tout / 1000 * price.output_per_1k
    if tout <= 0 or not math.isfinite(est):
        raise DomainError("PRICE_INVALID", "비용을 안전하게 추정할 수 없어요", status_code=422, stage="generate")
    remaining = remaining_budget(s, project_id)
    info = {
        "paid": True,
        "estimate": round(est, 2),
        "remaining": round(remaining, 2),
        "tokens_in_est": tin,
        "tokens_out_max": tout,
        "price_updated_at": price.updated_at,
    }
    if est > remaining:
        raise DomainError(
            "BUDGET_EXCEEDED",
            f"이 호출은 약 {est:,.0f}원(추정)이 드는데 남은 한도는 {remaining:,.0f}원이에요",
            status_code=402,
            stage="generate",
            details=info,
        )
    if confirmed is not True:
        raise DomainError(
            "COST_CONFIRM_REQUIRED",
            f"이 호출은 약 {est:,.0f}원(추정)이 들어요. 남은 한도 {remaining:,.0f}원 — 확인 후 다시 실행하세요",
            status_code=409,
            stage="generate",
            details=info,
        )
    return info


def _engine(s: Session) -> Engine:
    bind = s.get_bind()
    if not isinstance(bind, Engine):
        raise DomainError("BUDGET_STORAGE", "독립 예산 원장에 연결할 수 없어요", status_code=503)
    return bind


def _lock(s: Session) -> None:
    # UPDATE가 첫 SQL: SQLite는 writer lock, Postgres는 행 잠금.
    # 네트워크 호출은 이 짧은 트랜잭션이 끝난 뒤에만 수행한다.
    s.execute(update(BudgetLock).where(BudgetLock.id == 1).values(epoch=BudgetLock.epoch + 1))
    if s.get(BudgetLock, 1) is None:
        raise DomainError("BUDGET_STORAGE", "예산 잠금 행이 없어요 — DB 마이그레이션을 확인하세요", status_code=503)


def reserve(
    s: Session,
    project_id: str,
    p: Provider,
    model: str,
    prompt_text: str,
    max_tokens: int,
    confirmed: bool,
    *,
    evaluation_id: str | None = None,
    reservation_id: str | None = None,
    approved_price: dict[str, Any] | None = None,
    reservation_limit: float | None = None,
    extra_input_tokens: int = 0,
) -> tuple[str, dict[str, Any]]:
    """독립 트랜잭션에서 검사+예약을 원자적으로 커밋한다. 실패 시 호출 금지."""
    if not p.paid:
        raise ValueError("유료 제공자만 예약할 수 있어요")
    rid = reservation_id or uuid4().hex
    try:
        with Session(_engine(s)) as ledger, ledger.begin():
            _lock(ledger)
            current = provider(ledger, p.id)
            if current != p:
                raise DomainError("PROVIDER_CHANGED", "제공자 설정이 바뀌었어요 — 다시 확인하세요", status_code=409)
            proj = ledger.get(Project, project_id)
            if proj is None or proj.deleted_at is not None:
                raise DomainError("PROJECT_REQUIRED", "비용을 기록할 프로젝트가 없어요", status_code=422)
            info = gate(
                ledger,
                project_id,
                current,
                model,
                prompt_text,
                max_tokens,
                confirmed,
                extra_input_tokens=extra_input_tokens,
            )
            price = price_of(ledger, current, model)
            assert price is not None
            amount = info["tokens_in_est"] / 1000 * price.input_per_1k + max_tokens / 1000 * price.output_per_1k
            if approved_price is not None and price.model_dump(mode="json") != approved_price:
                raise DomainError("PRICE_CHANGED", "승인된 API 단가가 변경됐어요", status_code=409)
            if reservation_limit is not None and amount > reservation_limit:
                raise DomainError("AI_BATCH_COST", "남은 배치 비용으로 예약할 수 없어요", status_code=402)
            if evaluation_id is not None:
                ev = ledger.get(EvaluationRow, evaluation_id)
                if ev is None or ev.project_id != project_id:
                    raise DomainError("EVALUATION_UNKNOWN", "비용을 기록할 평가가 없어요", status_code=404)
                approval = _check_approval(ledger, ev, current, model)
                if approval and approval["paid"]:
                    scope = approval["experiment_id"]
                    member = ledger.scalar(
                        select(ExperimentCandidateRow.id).where(
                            ExperimentCandidateRow.experiment_id == scope,
                            ExperimentCandidateRow.evaluation_id == ev.id,
                        )
                    )
                    if member is None:
                        raise DomainError("EXPERIMENT_APPROVAL_REQUIRED", "실험 후보를 확인하세요", status_code=409)
                    used_group = experiment_cost(ledger, scope)
                    if used_group["settled_est"] + used_group["reserved_est"] + amount > approval["max_total"]:
                        raise DomainError(
                            "EXPERIMENT_COST_LIMIT", "전체 실험 예상 비용 한도에 도달했어요", status_code=402
                        )
                limit = ev.limits.get("max_cost")
                if limit is not None:
                    if ev.preflight.get("budget_scope_version") != 1:
                        raise DomainError(
                            "EVAL_COST_HISTORY_UNKNOWN",
                            "이전 평가의 비용 이력을 확정할 수 없어요 — 새 평가로 실행하세요",
                            status_code=409,
                        )
                    used = evaluation_cost(ledger, evaluation_id)
                    if limit <= 0 or used["settled_est"] + used["reserved_est"] + amount > limit:
                        raise DomainError(
                            "EVAL_COST_LIMIT",
                            "이 평가의 비용 한도에 도달해 추가 유료 호출을 멈췄어요",
                            status_code=402,
                            stage="generate",
                            details={**used, "limit": limit, "next_estimate": amount},
                        )
            ledger.add(
                BudgetReservation(
                    id=rid,
                    project_id=project_id,
                    provider=current.kind,
                    model=model,
                    evaluation_id=evaluation_id,
                    input_per_1k=price.input_per_1k,
                    output_per_1k=price.output_per_1k,
                    estimate=amount,
                    state="reserved",
                )
            )
    except SQLAlchemyError as e:
        raise DomainError(
            "BUDGET_STORAGE", "예산 예약을 저장하지 못해 호출하지 않았어요", status_code=503, stage="generate"
        ) from e
    return rid, {**info, "reservation_id": rid}


STALE_MINUTES = 10  # 이보다 오래 끝나지 않은 예약은 앱이 꺼져 정산되지 못한 것으로 본다
RETRY_CODES = frozenset({"LLM_RATE_LIMIT", "LLM_OVERLOADED"})
MAX_BACKOFF_S = 30.0
SLEEP = time.sleep  # 테스트에서 기다리지 않게 바꾼다


def recover(db: Database) -> int:
    """앱 시작 때(로컬) 부른다. 이전 실행에서 정산하지 못한 예약을 '결과 모름(unknown)'으로 바꾼다.

    v6 C06: 예약은 네트워크 요청 직전에 커밋되므로, 앱이 꺼진 뒤 남은 reserved는 요청이 나갔는지·과금됐는지 모른다.
    전에는 STALE_MINUTES(10분)가 지나야 추가 유료 호출을 막아, 다시 켜자마자 재시도하면 같은 유료 호출을
    다시 보낼 수 있었다. 지금은 시작하자마자 unknown으로 두어 소유자가 정산할 때까지 유료 호출을 막는다.
    """
    with db.session() as s, Session(_engine(s)) as ledger, ledger.begin():
        _lock(ledger)
        rows = list(ledger.scalars(select(BudgetReservation).where(BudgetReservation.state == "reserved")))
        for row in rows:
            row.state, row.finished_at = "unknown", datetime.now(UTC)
            row.receipt = {**(row.receipt or {}), "error": "APP_STOPPED"}
        return len(rows)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def open_items(s: Session) -> list[dict[str, Any]]:
    """추가 유료 호출을 막고 있는 기록. 제공자 화면에서 실제 청구를 확인한 뒤 resolve로 정리한다."""
    now = datetime.now(UTC)
    rows = s.scalars(
        select(BudgetReservation)
        .where(
            (BudgetReservation.state == "unknown")
            | (
                (BudgetReservation.state == "reserved")
                & (BudgetReservation.created_at < now - timedelta(minutes=STALE_MINUTES))
            )
        )
        .order_by(BudgetReservation.created_at)
    ).all()
    out = [
        {
            "id": r.id,
            "project_id": r.project_id,
            "provider": r.provider,
            "model": r.model,
            "state": r.state,
            "estimate": r.estimate,
            "created_at": _aware(r.created_at),
            "error": (r.receipt or {}).get("error"),
            "request_id": (r.receipt or {}).get("request_id"),
        }
        for r in rows
    ]
    # 예약 기록이 없던 시절의 사용량은 이번 달 것만 호출을 막는다(_uncertain과 같은 범위).
    known = {(r.project_id, r.model, _aware(r.created_at)) for r in rows}
    start = datetime(now.year, now.month, 1, tzinfo=UTC)
    for u in s.scalars(select(UsageRecord).where(UsageRecord.created_at >= start, UsageRecord.cost_est.is_(None))):
        if (u.project_id, u.model, _aware(u.created_at)) not in known:
            out.append(
                {
                    "id": f"usage:{u.id}",
                    "project_id": u.project_id,
                    "provider": u.provider,
                    "model": u.model,
                    "state": "unknown",
                    "estimate": None,
                    "created_at": _aware(u.created_at),
                    "error": None,
                    "request_id": None,
                }
            )
    return out


def resolve(s: Session, item_id: str, cost: float) -> None:
    """사용자가 제공자 화면에서 확인한 금액으로 정리한다. 청구되지 않았으면 0이다. 이미 끝난 기록은 바꾸지 않는다."""
    if isinstance(cost, bool) or not isinstance(cost, int | float) or not math.isfinite(cost) or cost < 0:
        raise DomainError("VALIDATION_ERROR", "실제 청구 금액은 0 이상의 숫자여야 해요", status_code=422)
    if item_id not in {x["id"] for x in open_items(s)}:
        raise NotFoundError("정산할 기록")
    amount = float(cost)
    try:
        with Session(_engine(s)) as ledger, ledger.begin():
            _lock(ledger)
            if item_id.startswith("usage:"):
                usage = ledger.get(UsageRecord, int(item_id.removeprefix("usage:")))
                if usage is not None and usage.cost_est is None:
                    usage.cost_est = amount
                return
            row = ledger.get(BudgetReservation, item_id)
            if row is None or row.state not in ("unknown", "reserved"):
                return
            usage = ledger.scalar(
                select(UsageRecord).where(
                    UsageRecord.project_id == row.project_id,
                    UsageRecord.model == row.model,
                    UsageRecord.created_at == row.created_at,
                    UsageRecord.cost_est.is_(None),
                )
            )
            if usage is not None:
                usage.cost_est = amount
            elif amount > 0:
                ledger.add(
                    UsageRecord(
                        project_id=row.project_id,
                        provider=row.provider,
                        model=row.model,
                        cost_est=amount,
                        created_at=row.created_at,
                    )
                )
            now = datetime.now(UTC)
            row.state, row.actual_cost, row.finished_at = "settled", amount, row.finished_at or now
            row.receipt = {**(row.receipt or {}), "resolved_by": "owner", "resolved_at": now.isoformat()}
    except SQLAlchemyError as e:
        raise DomainError("BUDGET_STORAGE", "정산 결과를 저장하지 못했어요 — 다시 시도하세요", status_code=503) from e


def _valid_tokens(value: int | None) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def settle(
    s: Session,
    reservation_id: str,
    tokens_in: int | None,
    tokens_out: int | None,
    *,
    not_sent: bool = False,
    receipt: dict[str, Any] | None = None,
) -> float | None:
    """예약 단가로 1회만 정산한다. 토큰 미상·전송 오류는 예약을 유지하고 추가 유료 호출을 차단한다."""
    try:
        with Session(_engine(s)) as ledger, ledger.begin():
            _lock(ledger)
            row = ledger.get(BudgetReservation, reservation_id)
            if row is None:
                raise DomainError("BUDGET_STORAGE", "정산할 예약이 없어요", status_code=503)
            if row.state != "reserved":
                return row.actual_cost
            row.finished_at = datetime.now(UTC)
            if receipt is not None:
                row.receipt = {**receipt, "tokens_in": tokens_in, "tokens_out": tokens_out}
            if not_sent:
                row.state = "released"
                return None
            if _valid_tokens(tokens_in) and _valid_tokens(tokens_out):
                assert tokens_in is not None and tokens_out is not None
                row.actual_cost = tokens_in / 1000 * row.input_per_1k + tokens_out / 1000 * row.output_per_1k
                row.state = "settled"
            else:
                row.state = "unknown"
            ledger.add(
                UsageRecord(
                    project_id=row.project_id,
                    provider=row.provider,
                    model=row.model,
                    tokens_in=(tokens_in or 0) if _valid_tokens(tokens_in) else 0,
                    tokens_out=(tokens_out or 0) if _valid_tokens(tokens_out) else 0,
                    cost_est=row.actual_cost,
                    created_at=row.created_at,
                )
            )
            return row.actual_cost
    except SQLAlchemyError as e:
        raise DomainError(
            "BUDGET_STORAGE",
            "정산에 실패했어요 — 예약은 유지돼요. 제공자 사용량을 확인하세요",
            status_code=503,
            stage="generate",
        ) from e


def call(
    s: Session,
    project_id: str,
    p: Provider,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int,
    confirmed: bool,
    *,
    temperature: float = 0.0,
    transport: httpx.BaseTransport | None = None,
    evaluation_id: str | None = None,
    deadline: float | None = None,
    reservation_id: str | None = None,
    approved_price: dict[str, Any] | None = None,
    reservation_limit: float | None = None,
    response_format: dict[str, Any] | None = None,
    extra_input_tokens: int = 0,
    trust_env: bool = True,
    cancel: Callable[[], bool] | None = None,
    context_tokens: int | None = None,
    extra_body: Mapping[str, Any] | None = None,
    retries: int = 0,
    stage: str | None = None,
) -> tuple[llm.LLMReply, float | None, dict[str, Any]]:
    """Studio의 공통 유료 호출 경계: 예약 커밋 → 네트워크 → 독립 정산.

    messages의 content는 문자열 또는 비전 parts 목록일 수 있다.
    텍스트만 토큰 추정에 쓰고 image 토큰은 extra_input_tokens로 더한다.
    cancel을 주면 스트리밍으로 받으며 도중에 취소할 수 있다. 취소된 유료 호출은 사용량을 몰라 예약을 유지한다.
    retries는 제공자가 생성 전에 거절한 429·529만 다시 보낸다. 과금됐을 수 있는 실패는 다시 보내지 않는다.
    stage는 원장에 남기는 용도 이름이다(answer·judge·vision·smoke).
    """
    for attempt in range(retries + 1):
        try:
            return _call_once(
                s,
                project_id,
                p,
                model,
                messages,
                max_tokens,
                confirmed,
                temperature=temperature,
                transport=transport,
                evaluation_id=evaluation_id,
                deadline=deadline,
                reservation_id=reservation_id if attempt == 0 else None,
                approved_price=approved_price,
                reservation_limit=reservation_limit,
                response_format=response_format,
                extra_input_tokens=extra_input_tokens,
                trust_env=trust_env,
                cancel=cancel,
                context_tokens=context_tokens,
                extra_body=extra_body,
                receipt={"stage": stage, "retries": attempt},
            )
        except llm.LLMError as exc:
            if attempt >= retries or not exc.rejected or exc.code not in RETRY_CODES:
                raise
            wait = exc.retry_after if exc.retry_after is not None else 2.0 * 4**attempt + random.random()
            # 제공자가 정한 시간보다 일찍 보내지 않는다. 너무 길거나 문항 마감을 넘기면 기다리지 않고 끝낸다.
            if wait > MAX_BACKOFF_S or (deadline is not None and time.monotonic() + wait >= deadline):
                raise
            SLEEP(wait)
    raise AssertionError("unreachable")


def _call_once(
    s: Session,
    project_id: str,
    p: Provider,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int,
    confirmed: bool,
    *,
    temperature: float,
    transport: httpx.BaseTransport | None,
    evaluation_id: str | None,
    deadline: float | None,
    reservation_id: str | None,
    approved_price: dict[str, Any] | None,
    reservation_limit: float | None,
    response_format: dict[str, Any] | None,
    extra_input_tokens: int,
    trust_env: bool,
    cancel: Callable[[], bool] | None,
    context_tokens: int | None,
    extra_body: Mapping[str, Any] | None,
    receipt: dict[str, Any],
) -> tuple[llm.LLMReply, float | None, dict[str, Any]]:
    if s.info.get("remote"):
        raise DomainError("REMOTE_LOCAL_REQUIRED", "LLM 호출은 현재 로컬에서만 지원해요", status_code=409)
    if evaluation_id is not None:
        ev = s.get(EvaluationRow, evaluation_id)
        if ev is not None:
            _check_approval(s, ev, p, model)
    prompt = "\n".join(llm.message_text(m["content"]) for m in messages)
    cfg = llm.ProviderConfig(p.kind, p.base_url, model, p.api_key_env)
    # 확장 인자는 기본값이 아닐 때만 넘긴다 — 기존 llm.chat 대역(테스트)과 호출자 계약을 그대로 둔다.
    chat_kwargs: dict[str, Any] = {}
    if not trust_env:
        chat_kwargs["trust_env"] = False
    if response_format is not None:
        chat_kwargs["response_format"] = response_format
    if extra_body:
        if cancel is not None:
            raise ValueError("extra_body는 스트리밍 호출에서 지원하지 않아요")
        chat_kwargs["extra_body"] = extra_body
    send = llm.chat
    longest = 60.0
    if cancel is not None:
        longest = 600.0  # 취소할 수 있는 호출은 호출자가 정한 마감까지 기다린다
        send = llm.stream
        chat_kwargs |= {"cancel": cancel, "context_tokens": context_tokens}
    # 지원하지 않는 기능은 예산을 예약하기 전에 막는다.
    if response_format is not None:
        llm.require_feature(p.kind, "structured_output")
    if cancel is not None:
        llm.require_feature(p.kind, "streaming")
    llm.check_deadline(deadline)
    if not p.paid:
        info = gate(s, project_id, p, model, prompt, max_tokens, confirmed, extra_input_tokens=extra_input_tokens)
        cfg.timeout = llm.remaining_timeout(deadline, longest)
        reply = send(cfg, messages, max_tokens, temperature, transport=transport, **chat_kwargs)
        llm.check_deadline(deadline)
        return reply, None, info
    rid, info = reserve(
        s,
        project_id,
        p,
        model,
        prompt,
        max_tokens,
        confirmed,
        evaluation_id=evaluation_id,
        reservation_id=reservation_id,
        approved_price=approved_price,
        reservation_limit=reservation_limit,
        extra_input_tokens=extra_input_tokens,
    )
    try:
        cfg.timeout = llm.remaining_timeout(deadline, longest)
    except llm.LLMError:
        # 예약 후 마감됐지만 네트워크 전송은 아직 하지 않았다.
        settle(s, rid, None, None, not_sent=True)
        raise
    receipt |= {
        "mode": run_mode.of(p),
        "endpoint": urlsplit(p.base_url).hostname,
        "request_sha256": hashlib.sha256(
            json.dumps([model, list(messages), max_tokens, temperature], ensure_ascii=False, default=str).encode()
        ).hexdigest(),
        "approved_at": datetime.now(UTC).isoformat(),
    }
    started = time.monotonic()

    def done(meta: Mapping[str, Any], **more: Any) -> dict[str, Any]:
        return {**receipt, **meta, **more, "latency_ms": round((time.monotonic() - started) * 1000)}

    try:
        reply = send(cfg, messages, max_tokens, temperature, transport=transport, **chat_kwargs)
    except llm.LLMError as e:
        # 연결 실패와 4xx·529 거절은 생성이 시작되지 않았다. 시간 초과·5xx·중단은 과금 여부를 몰라 예약을 유지한다.
        # 답은 쓸 수 없어도 제공자가 사용량을 알려 줬으면 그 금액으로 정산한다.
        tin, tout = e.tokens or (None, None)
        not_sent = e.rejected or e.code == "API_KEY_MISSING"
        settle(s, rid, tin, tout, not_sent=not_sent, receipt=done(e.meta, error=e.code))
        raise
    except Exception:
        # 전송 여부나 과금 여부를 확정할 수 없으므로 보수적으로 예약 유지.
        settle(s, rid, None, None, receipt=done({}, error="UNEXPECTED"))
        raise
    cost = settle(s, rid, reply.tokens_in, reply.tokens_out, receipt=done(reply.meta, finish=reply.finish))
    # 늦게 도착했어도 이미 확인한 사용량은 정산한 뒤 시간 초과를 기록한다.
    llm.check_deadline(deadline)
    return reply, cost, {**info, "cost_status": "settled" if cost is not None else "unknown"}
