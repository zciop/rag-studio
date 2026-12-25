"""/api/v1/settings/{section} · /api/v1/usage (ST01·ST06·ST09)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..application import budget as ledger
from ..application import settings_service as svc
from ..errors import DomainError
from ..storage.db import Project, UsageRecord
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["settings"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/settings/{section}")
def get_settings(section: str, s: DB, request: Request) -> dict[str, Any]:
    data = svc.get_section(s, section)
    if section == "security":
        st = request.app.state.settings
        data = {**data, "bind": f"{st.host}:{st.port}", "bind_editable": False, "mode": st.mode.value}
    return {"data": data}


@router.patch("/settings/{section}")
def patch_settings(section: str, s: DB, body: Annotated[dict[str, Any], Body()], request: Request) -> dict[str, Any]:
    body = {k: v for k, v in body.items() if k not in ("bind", "bind_editable", "mode")}
    if section == "compute":
        from ..application import model_library, pipelines

        model_library.ensure_idle(s)
        value = svc.patch_section(s, section, body)
        pipelines.configure_models(request.app.state.settings.data_dir / "models", value["embedding_batch"])
        return {"data": value}
    return {"data": svc.patch_section(s, section, body)}


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cost: float = Field(ge=0, allow_inf_nan=False, description="제공자 화면에서 확인한 실제 청구 금액(원). 없으면 0")
    confirmed: Literal[True]


@router.get("/usage/unresolved")
def unresolved(s: DB) -> dict[str, Any]:
    return {"data": ledger.open_items(s)}


@router.post("/usage/unresolved/{item_id}:resolve")
def resolve(item_id: str, s: DB, body: Resolution) -> dict[str, Any]:
    ledger.resolve(s, item_id, body.cost)
    s.expire_all()
    return {"data": ledger.open_items(s)}


@router.get("/usage")
def usage(s: DB, month: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None) -> dict[str, Any]:
    now = datetime.now(UTC)
    month = month or now.strftime("%Y-%m")
    y, m = (int(x) for x in month.split("-"))
    if not 1 <= m <= 12:
        raise DomainError("VALIDATION_ERROR", "월 형식은 YYYY-MM이에요", status_code=422)
    start = datetime(y, m, 1, tzinfo=UTC)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=UTC)
    rows = s.execute(
        select(
            UsageRecord.project_id,
            Project.name,
            func.count(),
            func.sum(UsageRecord.cost_est),
            func.sum(case((UsageRecord.cost_est.is_(None), 1), else_=0)),
        )
        .join(Project, Project.id == UsageRecord.project_id)
        .where(UsageRecord.created_at >= start, UsageRecord.created_at < end)
        .group_by(UsageRecord.project_id, Project.name)
    ).all()
    by_project = [
        {"project_id": pid, "name": name, "calls": n, "cost_est": cost or 0.0, "unpriced_calls": int(unpriced or 0)}
        for pid, name, n, cost, unpriced in rows
    ]
    budget = svc.app_budget(s)
    total = sum(p["cost_est"] for p in by_project)
    return {
        "data": {
            "month": month,
            "total_cost_est": total,
            "reserved_cost_est": ledger.reserved_total(s),
            "unknown_reservations": ledger.unresolved_count(s),
            "is_estimate": True,
            "calls": sum(p["calls"] for p in by_project),
            "unpriced_calls": sum(p["unpriced_calls"] for p in by_project),
            "app_limit": budget.app_limit,
            "warn_ratio": budget.warn_ratio,
            "by_project": by_project,
        }
    }
