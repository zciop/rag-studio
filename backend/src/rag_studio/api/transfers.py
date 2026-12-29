"""/api/v1/projects/{pid}/transfers · /purge · /projects/{pid}:purge — 전송 승인·취소·이력과 완전 삭제(P4-08).

승인 대기는 서버의 호출 지점이 만든다(transfers.call). 화면이 임의의 본문을 승인 대기로 올리는 길은 두지 않는다.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ..application import purge as purge_svc
from ..application import transfers as svc
from ..domain.transfer import ApproveInput, PurgeInput
from ..storage.files import FileStore
from .deps import db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["transfers"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


@router.get("/projects/{pid}/transfers")
def history(pid: str, s: DB, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    return {"data": svc.history(s, pid, limit)}


@router.get("/projects/{pid}/transfers/{tid}")
def detail(pid: str, tid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.get(s, pid, tid)}


@router.post("/projects/{pid}/transfers/{tid}:approve")
def approve(pid: str, tid: str, body: ApproveInput, s: DB) -> dict[str, Any]:
    return {"data": svc.approve(s, pid, tid, body)}


@router.post("/projects/{pid}/transfers/{tid}:cancel")
def cancel(pid: str, tid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.cancel(s, pid, tid)}


@router.get("/projects/{pid}/purge")
def purge_preview(pid: str, s: DB, fs: FS) -> dict[str, Any]:
    return {"data": purge_svc.preview(s, fs, pid)}


@router.post("/projects/{pid}:purge")
def purge(pid: str, body: PurgeInput, request: Request, fs: FS) -> dict[str, Any]:
    return {"data": purge_svc.purge(request.app.state.db, fs, pid, body)}
