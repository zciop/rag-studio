"""/api/v1/projects — 프로젝트 CRUD·보관·복제·휴지통·개요·샘플."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from ..application import overview as overview_svc
from ..application import projects as svc
from ..domain.projects import NameCheck, Overview, ProjectCreate, ProjectOut, ProjectUpdate
from ..errors import DomainError
from ..storage.db import IdempotencyRecord
from ..storage.files import FileStore
from .deps import db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["projects"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]
IDEMPOTENCY_TTL = timedelta(hours=24)


def _data(obj: Any) -> dict[str, Any]:
    return {"data": obj}


@router.get("/projects")
def list_projects(
    s: DB, q: str | None = None, sort: Literal["updated", "name"] = "updated", include_archived: bool = False
) -> dict[str, list[ProjectOut]]:
    return {"data": [svc.to_out(p) for p in svc.list_projects(s, q=q, sort=sort, include_archived=include_archived)]}


@router.get("/projects:check-name")
def check_name(s: DB, name: str = Query(...), exclude: str | None = None) -> dict[str, NameCheck]:
    return {"data": svc.check_name(s, name, exclude)}


@router.post("/projects", status_code=201)
def create_project(
    body: ProjectCreate,
    s: DB,
    fs: FS,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)] = None,
) -> dict[str, Any]:
    route = "POST /projects"
    if idempotency_key:
        rec = s.get(IdempotencyRecord, (idempotency_key, route))
        if rec is not None:
            created = rec.created_at if rec.created_at.tzinfo else rec.created_at.replace(tzinfo=UTC)
            if datetime.now(UTC) - created < IDEMPOTENCY_TTL:
                response.status_code = rec.status_code
                response.headers["Idempotent-Replay"] = "true"
                return rec.response
            s.delete(rec)
            s.flush()
    p = svc.create_project(s, fs, body)
    payload = _data(svc.to_out(p).model_dump(mode="json"))
    if idempotency_key:
        s.add(IdempotencyRecord(key=idempotency_key, route=route, status_code=201, response=payload))
    return payload


@router.post("/projects:sample", status_code=201)
def create_sample(s: DB, fs: FS, lang: str = Query("ko", pattern="^(ko|en)$")) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.create_sample(s, fs, lang=lang))}


@router.get("/projects/{pid}")
def get_project(pid: str, s: DB) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.get_project(s, pid))}


@router.patch("/projects/{pid}")
def update_project(pid: str, body: ProjectUpdate, s: DB) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.update_project(s, pid, body))}


@router.delete("/projects/{pid}")
def delete_project(pid: str, s: DB, confirm: str = Query(..., description="삭제 확인용 프로젝트 ID")) -> dict[str, Any]:
    if confirm != pid:
        raise DomainError("CONFIRM_MISMATCH", "확인용 프로젝트 ID가 일치하지 않아요", status_code=422)
    p = svc.delete_project(s, pid)
    return {"data": {**svc.to_out(p).model_dump(mode="json"), "restorable_days": svc.TRASH_DAYS}}


@router.post("/projects/{pid}:archive")
def archive(pid: str, s: DB) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.archive_project(s, pid))}


@router.post("/projects/{pid}:unarchive")
def unarchive(pid: str, s: DB) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.unarchive_project(s, pid))}


@router.post("/projects/{pid}:restore")
def restore(pid: str, s: DB) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.restore_project(s, pid))}


@router.post("/projects/{pid}:duplicate", status_code=201)
def duplicate(pid: str, s: DB, fs: FS) -> dict[str, ProjectOut]:
    return {"data": svc.to_out(svc.duplicate_project(s, fs, pid))}


@router.get("/projects/{pid}/overview")
def overview(pid: str, s: DB, fs: FS) -> dict[str, Overview]:
    return {"data": overview_svc.overview(s, pid)}


@router.get("/trash/projects")
def trash(s: DB) -> dict[str, list[ProjectOut]]:
    return {"data": [svc.to_out(p) for p in svc.list_trash(s)]}
