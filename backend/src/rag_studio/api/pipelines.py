"""/api/v1/node-types · /projects/{pid}/pipelines · /indexes (P04·P05)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..application import adoption
from ..application import pipelines as svc
from ..application import versions as versions_svc
from ..application.projects import get_project
from ..errors import DomainError
from ..runtime.nodes import validate_spec
from ..storage.files import FileStore
from ..storage.models_data import IndexRow, PipelineVersion
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["pipelines"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def _fs(fs: FileStore | None) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


@router.get("/node-types")
def node_types() -> dict[str, Any]:
    return {"data": svc.node_types()}


@router.get("/projects/{pid}/pipelines/{pl}/draft")
def get_draft(pid: str, pl: str, s: DB) -> dict[str, Any]:
    return {"data": svc.draft_out(svc.get_pipeline(s, pid, pl))}


@router.put("/projects/{pid}/pipelines/{pl}/draft")
def put_draft(
    pid: str,
    pl: str,
    s: DB,
    body: JsonBody,
    if_match: Annotated[int | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    p = svc.put_draft(s, pid, pl, body, if_match)
    s.flush()
    return {"data": svc.draft_out(p)}


@router.post("/projects/{pid}/pipelines/{pl}:validate")
def validate(pid: str, pl: str, s: DB, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    spec = svc.parse_spec(body)
    return {
        "data": {
            "issues": validate_spec(spec),
            "config_hash": spec.config_hash(),
            "offline_hash": spec.config_hash("offline"),
        }
    }


@router.post("/projects/{pid}/pipelines/{pl}:dry-run")
def dry_run(pid: str, pl: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    p = svc.get_pipeline(s, pid, pl)
    spec = body.get("spec") or p.draft_spec
    question = str(body.get("question") or "").strip()
    if not question:
        raise DomainError("VALIDATION_ERROR", "질문을 입력하세요", status_code=422)
    return {"data": svc.dry_run(s, _fs(fs), pid, spec, question, body.get("snapshot_id"))}


@router.post("/projects/{pid}/pipelines/{pl}/versions", status_code=201)
def create_version(pid: str, pl: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    v = svc.freeze(s, pid, pl, body.get("note"))
    return {"data": _version_out(v)}


@router.get("/projects/{pid}/pipelines/{pl}/versions")
def list_versions(pid: str, pl: str, s: DB) -> dict[str, Any]:
    p = svc.get_pipeline(s, pid, pl)
    rows = s.scalars(
        select(PipelineVersion).where(PipelineVersion.pipeline_id == p.id).order_by(PipelineVersion.seq.desc())
    )
    return {"data": [_version_out(v) | {"active": v.id == p.active_version_id} for v in rows]}


@router.post("/projects/{pid}/pipelines/{pl}/versions/{vid}:activate")
def activate(pid: str, pl: str, vid: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    accept = [str(x) for x in body.get("accept") or []]
    return {"data": svc.draft_out(svc.activate(s, pid, pl, vid, accept=accept))}


@router.get("/projects/{pid}/pipelines/{pl}/versions/{vid}/adoption")
def adoption_check(pid: str, pl: str, vid: str, s: DB) -> dict[str, Any]:
    """이 버전을 지금 구성 대신 써도 되는지. 읽기만 하고 아무것도 바꾸지 않는다."""
    p = svc.get_pipeline(s, pid, pl)
    active = s.get(PipelineVersion, p.active_version_id) if p.active_version_id else None
    return {"data": adoption.check(s, pid, versions_svc.get_version(s, pid, vid), active)}


@router.get("/projects/{pid}/adoption-events")
def adoption_events(pid: str, s: DB) -> dict[str, Any]:
    """승인·거절·적용·차단·되돌리기 기록. 최신순."""
    return {"data": adoption.events(s, pid)}


def _version_out(v: PipelineVersion) -> dict[str, Any]:
    return {
        "id": v.id,
        "seq": v.seq,
        "spec": v.spec,
        "config_hash": v.config_hash,
        "offline_hash": v.offline_hash,
        "note": v.note,
        "created_at": v.created_at,
    }


@router.post("/projects/{pid}/indexes", status_code=202)
def build_index(pid: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    spec = body.get("spec") or svc.get_pipeline(s, pid).draft_spec
    return {"data": svc.request_index(s, pid, spec, body.get("snapshot_id"))}


@router.get("/projects/{pid}/indexes")
def list_indexes(pid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    rows = s.scalars(select(IndexRow).where(IndexRow.project_id == pid).order_by(IndexRow.created_at.desc()))
    return {"data": [svc.index_out(r) for r in rows]}


@router.get("/projects/{pid}/pipelines/{pl}/versions/{a}/diff/{b}")
def version_diff(pid: str, pl: str, a: str, b: str, s: DB) -> dict[str, Any]:
    """P06: 설정 차이 + 같은 조건(평가셋·split·스냅샷·k·지표 정의)에서 둘 다 평가된 결과."""
    svc.get_pipeline(s, pid, pl)
    return {"data": versions_svc.diff(s, pid, a, b)}


@router.post("/projects/{pid}/pipelines/{pl}/versions/{vid}:restore", status_code=201)
def restore_version(pid: str, pl: str, vid: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    """되돌리기: 이 버전의 사본을 새 버전으로 만들어 활성화한다(이력은 지우지 않는다)."""
    svc.get_pipeline(s, pid, pl)
    return {"data": versions_svc.restore(s, pid, vid, [str(x) for x in body.get("accept") or []])}
