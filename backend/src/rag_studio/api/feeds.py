"""외부 자료 연결 API."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import feeds as svc
from ..domain.feeds import FeedInput, SyncInput
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["feeds"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/projects/{pid}/feeds")
def list_feeds(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_feeds(s, pid)}


@router.post("/projects/{pid}/feeds", status_code=201)
def create(pid: str, body: FeedInput, s: DB) -> dict[str, Any]:
    return {"data": svc.out(s, svc.create(s, pid, body))}


@router.get("/projects/{pid}/feeds/{fid}")
def detail(pid: str, fid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.detail(s, pid, fid)}


@router.post("/projects/{pid}/feeds/{fid}:sync", status_code=202)
def sync(pid: str, fid: str, body: SyncInput, s: DB) -> dict[str, Any]:
    return {"data": {"job_id": svc.sync(s, pid, fid, body).id}}


@router.post("/projects/{pid}/feeds/{fid}:disconnect")
def disconnect(pid: str, fid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.out(s, svc.disconnect(s, pid, fid))}


@router.post("/projects/{pid}/feeds/{fid}:connect")
def connect(pid: str, fid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.out(s, svc.connect(s, pid, fid))}
