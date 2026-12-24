"""/api/v1/projects/{pid}/research (연구 에이전트, P0-03)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..application import auto_optimize
from ..application import research as svc
from ..domain.research import (
    ApproveInput,
    ConfirmInput,
    DiagnoseInput,
    OptimizeInput,
    OptimizeStart,
    ResearchInput,
    ResearchStart,
)
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["research"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/research-planners")
def planners(s: DB) -> dict[str, Any]:
    return {"data": svc.planners(s)}


@router.get("/projects/{pid}/research")
def list_runs(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_runs(s, pid)}


@router.post("/projects/{pid}/research:preflight")
def preflight(pid: str, body: ResearchInput, s: DB) -> dict[str, Any]:
    return {"data": svc.preflight(s, pid, body)}


@router.post("/projects/{pid}/research", status_code=202)
def start(pid: str, body: ResearchStart, s: DB) -> dict[str, Any]:
    return {"data": svc.start(s, pid, body)}


@router.post("/projects/{pid}/research:diagnose", status_code=202)
def diagnose(pid: str, body: DiagnoseInput, s: DB) -> dict[str, Any]:
    return {"data": svc.diagnose(s, pid, body)}


@router.post("/projects/{pid}/research:optimize-preflight")
def optimize_preflight(pid: str, body: OptimizeInput, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.preflight(s, pid, body)}


@router.post("/projects/{pid}/research:optimize", status_code=202)
def optimize(pid: str, body: OptimizeStart, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.start(s, pid, body)}


@router.get("/projects/{pid}/research/{rid}/report")
def report(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.report(s, pid, rid)}


@router.get("/projects/{pid}/research/{rid}/cases.csv", response_class=PlainTextResponse)
def cases_csv(pid: str, rid: str, s: DB) -> PlainTextResponse:
    return PlainTextResponse(auto_optimize.cases_csv(s, pid, rid), media_type="text/csv; charset=utf-8")


@router.get("/projects/{pid}/research/{rid}")
def get(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.get(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:cancel")
def cancel(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.cancel(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:resume")
def resume(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.resume(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:approve")
def approve(pid: str, rid: str, body: ApproveInput, s: DB) -> dict[str, Any]:
    return {"data": svc.approve(s, pid, rid, body)}


@router.post("/projects/{pid}/research/{rid}:rollback")
def rollback(pid: str, rid: str, body: ConfirmInput, s: DB) -> dict[str, Any]:
    return {"data": svc.rollback(s, pid, rid, body.confirmed)}
