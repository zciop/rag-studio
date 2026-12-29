"""/api/v1/projects/{pid}/experiments (P15)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import experiments as svc
from .deps import JsonBody, db_session

router = APIRouter(prefix="/api/v1", tags=["experiments"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/projects/{pid}/experiments")
def list_experiments(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_experiments(s, pid)}


@router.post("/projects/{pid}/experiments", status_code=201)
def create(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    e = svc.create(s, pid, body)
    return {"data": svc.summary(s, pid, e.id)}


@router.get("/projects/{pid}/experiments/{eid}")
def get(pid: str, eid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.summary(s, pid, eid)}


@router.post("/projects/{pid}/experiments/{eid}/candidates", status_code=202)
def add_candidate(pid: str, eid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    c = svc.add_candidate(s, pid, eid, str(body.get("version_id", "")), confirm_cost=bool(body.get("confirm_cost")))
    return {"data": {"candidate_id": c.id, "label": c.label, "evaluation_id": c.evaluation_id}}


@router.post("/projects/{pid}/experiments/{eid}/candidates/{cid}:rerun", status_code=202)
def rerun(pid: str, eid: str, cid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    c = svc.rerun(s, pid, eid, cid, confirm_cost=bool(body.get("confirm_cost")))
    return {"data": {"candidate_id": c.id, "label": c.label, "evaluation_id": c.evaluation_id}}


@router.get("/projects/{pid}/experiments/{eid}/compare")
def compare(pid: str, eid: str, a: str, b: str, s: DB, metric: str | None = None) -> dict[str, Any]:
    return {"data": svc.compare(s, pid, eid, a, b, metric)}


@router.post("/projects/{pid}/experiments/{eid}/candidates/{cid}:activate")
def activate(pid: str, eid: str, cid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    accept = [str(x) for x in body.get("accept") or []]
    return {"data": svc.activate(s, pid, eid, cid, bool(body.get("confirm")), accept)}


@router.post("/projects/{pid}/experiments/{eid}/candidates/{cid}:reject")
def reject(pid: str, eid: str, cid: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    """이 후보를 쓰지 않기로 정한다. 다시 평가하기 전에는 어느 화면에서도 적용되지 않는다."""
    return {"data": svc.reject(s, pid, eid, cid, str(body.get("reason") or ""))}
