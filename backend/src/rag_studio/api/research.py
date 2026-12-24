"""/api/v1/projects/{pid}/research (연구 에이전트, P0-03)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import research as svc
from ..domain.research import ApproveInput, ConfirmInput, DiagnoseInput, ResearchInput, ResearchStart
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
