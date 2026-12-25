"""/api/v1/projects/{pid}/snapshots · chunks · quality-issues (P02·P03)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..application import snapshots as svc
from .deps import JsonBody, db_session

router = APIRouter(prefix="/api/v1", tags=["snapshots"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.post("/projects/{pid}/snapshots", status_code=202)
def create_snapshot(pid: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    job_id = svc.request_snapshot(s, pid, body.get("chunk_config"), body.get("revision_ids"))
    return {"data": {"job_id": job_id}}


@router.get("/projects/{pid}/snapshots")
def list_snapshots(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_snapshots(s, pid)}


@router.get("/projects/{pid}/snapshots/{sid}")
def get_snapshot(pid: str, sid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.snapshot_out(svc.get_snapshot(s, pid, sid))}


@router.get("/projects/{pid}/chunks")
def list_chunks(
    pid: str,
    s: DB,
    snapshot_id: str | None = None,
    revision_id: str | None = None,
    page: int | None = Query(None, ge=1),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return {
        "data": svc.list_chunks(
            s, pid, snapshot_id=snapshot_id, revision_id=revision_id, page=page, limit=limit, offset=offset
        )
    }


@router.get("/projects/{pid}/quality-issues")
def list_issues(pid: str, s: DB, status: str = "open") -> dict[str, Any]:
    return {"data": svc.list_issues(s, pid, status)}


@router.post("/projects/{pid}/quality-issues/{issue_id}:resolve")
def resolve(pid: str, issue_id: str, s: DB, body: JsonBody) -> dict[str, Any]:
    i = svc.resolve_issue(s, pid, issue_id, str(body.get("resolution", "")))
    return {"data": {"id": i.id, "resolution": i.resolution, "resolved_at": i.resolved_at}}
