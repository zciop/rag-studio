"""/api/v1/projects/{pid}/exports (P19)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..application import (
    export_verify,  # noqa: F401 — 검증 Job 핸들러 등록
    jobs,
)
from ..application import exports as svc
from ..application.projects import get_project
from ..errors import DomainError
from ..storage.files import FileStore, LocalFileStore
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["exports"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


@router.post("/projects/{pid}/exports:preview")
def preview(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.preview(s, pid, body)}


@router.post("/projects/{pid}/exports", status_code=202)
def create(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    x = svc.create(s, fs, pid, body)
    return {"data": {"export_id": x.id, "job_id": x.job_id}}


@router.get("/projects/{pid}/exports")
def list_exports(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_exports(s, pid)}


@router.get("/projects/{pid}/exports/{xid}")
def get_export(pid: str, xid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.export_out(svc.get_export(s, pid, xid))}


@router.get("/projects/{pid}/exports/{xid}/download")
def download(pid: str, xid: str, s: DB, fs: FS) -> Response:
    x = svc.get_export(s, pid, xid)
    if not isinstance(fs, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "내보내기 패키지는 로컬 모드에서만 받을 수 있어요", status_code=409)
    data = svc.zip_package(fs, x)
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{x.id}.zip"'},
    )


@router.post("/projects/{pid}/exports/{xid}:verify", status_code=202)
def verify(pid: str, xid: str, s: DB) -> dict[str, Any]:
    """독립 실행 검증 다시 실행(새 폴더·새 venv·/query·순위 비교)."""
    x = svc.get_export(s, pid, xid)
    if x.status not in ("built", "verified", "verify_failed"):
        raise DomainError("EXPORT_NOT_READY", "검증할 패키지가 아직 없어요", status_code=409)
    job = jobs.submit(s, pid, "export.verify", {"export_id": x.id})
    return {"data": {"job_id": job.id}}
