"""STEP 12 API: 모델·저장소·환경·회귀 검사·프로젝트 이동."""

from __future__ import annotations

import shutil
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..application import model_library as models
from ..application import operations as svc
from ..application import optional_models, pipelines
from ..application import project_archive as archive
from ..errors import DomainError
from ..runtime.cross_encoder import CrossEncoder, installed_cross
from ..storage.db import Project
from ..storage.files import LocalFileStore
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["operations"])
DB = Annotated[Session, Depends(db_session, scope="function")]
model_lock = Lock()


OptionalModelId = Literal[
    "onnx.bge_m3_q8", "onnx.bge_reranker_v2_m3_q8", "reader.ko_gate", "reader.ko_span", "reader.en"
]


ModelId = Literal["onnx.e5_small_q8", "onnx.minilm_cross_q8"] | OptionalModelId


class Confirm(BaseModel):
    confirm: Literal[True]


class BackupRequest(BaseModel):
    project_id: str


class RegressionRequest(BaseModel):
    baseline_id: str
    candidate_id: str


def _forget_models() -> None:
    pipelines._embedder.cache_clear()
    pipelines._cross_encoder.cache_clear()
    pipelines._reader.cache_clear()


def local(request: Request) -> LocalFileStore:
    files = request.app.state.files
    if not isinstance(files, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "이 작업은 현재 로컬에서만 지원해요", status_code=409)
    return files


def model_root(request: Request) -> Path:
    return local(request).root / "models"


@router.get("/models")
def list_models(s: DB, request: Request) -> dict[str, Any]:
    if s.info.get("remote"):
        return {"data": {**models.info(s, models.bundled_root()), "read_only": True}}
    return {"data": models.info(s, model_root(request))}


@router.get("/models/cross")
def cross_status(s: DB, request: Request) -> dict[str, Any]:
    if s.info.get("remote"):
        return {"data": {**models.cross_info(s, models.bundled_root()), "read_only": True}}
    return {"data": models.cross_info(s, model_root(request))}


@router.get("/models/optional/{mid}")
def optional_status(mid: OptionalModelId, s: DB, request: Request) -> dict[str, Any]:
    if s.info.get("remote"):
        return {"data": {**optional_models.info(s, models.bundled_root(), mid), "read_only": True}}
    return {"data": optional_models.info(s, model_root(request), mid)}


@router.post("/models/{mid}:download")
def download(mid: ModelId, body: Confirm, s: DB, request: Request) -> dict[str, Any]:
    with model_lock:
        models.ensure_idle(s)
        if mid in optional_models.MODELS:
            optional_models.download(model_root(request), mid)
            _forget_models()
            optional_models.refresh_indexes(s, model_root(request))
            return {"data": optional_models.info(s, model_root(request), mid)}
        if mid == CrossEncoder.MODEL:
            models.download_cross(model_root(request))
            pipelines._cross_encoder.cache_clear()
            return {"data": models.cross_info(s, model_root(request))}
        models.download(model_root(request))
        pipelines._embedder.cache_clear()
        optional_models.refresh_indexes(s, model_root(request))
        return {"data": models.info(s, model_root(request))}


@router.post("/models/{mid}:verify")
def verify(mid: ModelId, s: DB, request: Request) -> dict[str, Any]:
    with model_lock:
        root = models.bundled_root() if s.info.get("remote") else model_root(request)
        if mid in optional_models.MODELS:
            return {"data": {"valid": optional_models.installed(root, mid, verify=True) is not None}}
        if mid == CrossEncoder.MODEL:
            return {"data": {"valid": installed_cross(root) is not None}}
        return {"data": {"valid": models.installed(root, verify=True) is not None}}


@router.delete("/models/{mid}")
def delete(mid: ModelId, confirm: bool, s: DB, request: Request) -> dict[str, Any]:
    if not confirm:
        raise DomainError("CONFIRM_REQUIRED", "영향받는 프로젝트를 확인해 주세요", status_code=422)
    with model_lock:
        if mid in optional_models.MODELS:
            _forget_models()
            optional_models.remove(s, model_root(request), mid)
            return {"data": optional_models.info(s, model_root(request), mid)}
        if mid == CrossEncoder.MODEL:
            models.ensure_idle(s)
            root = model_root(request)
            pipelines._cross_encoder.cache_clear()
            dest = root / CrossEncoder.MODEL
            if dest.exists():
                shutil.rmtree(dest)
            return {"data": models.cross_info(s, root)}
        models.remove(s, model_root(request))
        return {"data": models.info(s, model_root(request))}


@router.get("/storage/db")
def db_status(request: Request) -> dict[str, Any]:
    return {"data": svc.database(request.app.state.db)}


@router.post("/storage/db:check")
def db_check(request: Request) -> dict[str, Any]:
    return {"data": svc.database(request.app.state.db, True)}


@router.get("/system/resources")
def resources(request: Request, s: DB) -> dict[str, Any]:
    from ..application.settings_service import get_section

    return {"data": {**svc.resources(request.app.state.settings.data_dir), **get_section(s, "compute")}}


@router.post("/system:diagnose")
def diagnose(request: Request) -> dict[str, Any]:
    st = request.app.state.settings
    return {"data": svc.diagnose(request.app.state.db, st.data_dir, st.host, st.port)}


@router.get("/storage")
def storage(request: Request) -> dict[str, Any]:
    root = local(request).root
    root.mkdir(parents=True, exist_ok=True)

    def size(folder: Path) -> int:
        return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and not p.is_symlink())

    return {
        "data": {
            "projects": size(root / "projects"),
            "models": size(root / "models"),
            "backups": size(root / "backups"),
            "disk_free": shutil.disk_usage(root).free,
        }
    }


@router.post("/storage/cache:clear")
def cache_clear(s: DB, request: Request) -> dict[str, Any]:
    with model_lock:
        models.ensure_idle(s)
        count = 0
        for p in model_root(request).glob(".download-*"):
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
                count += 1
        return {"data": {"removed": count}}


@router.get("/backups")
def backups(request: Request) -> dict[str, Any]:
    return {"data": archive.list_backups(local(request))}


@router.post("/backups", status_code=201)
def backup(body: BackupRequest, s: DB, request: Request) -> dict[str, Any]:
    return {"data": archive.backup(s, local(request), body.project_id)}


@router.post("/projects/{pid}:backup", status_code=201)
def project_backup(pid: str, s: DB, request: Request) -> dict[str, Any]:
    return {"data": archive.backup(s, local(request), pid)}


@router.get("/backups/{bid}/download")
def download_backup(bid: str, request: Request) -> FileResponse:
    p = archive.backup_path(local(request), bid)
    archive.read(p.read_bytes())
    return FileResponse(p, filename=f"{bid}.rsproj", media_type="application/zip")


@router.post("/backups/{bid}:restore", status_code=201)
def restore(bid: str, body: Confirm, request: Request) -> dict[str, Any]:
    store = local(request)
    raw = archive.backup_path(store, bid).read_bytes()
    manifest, _, _ = archive.read(raw)
    db = request.app.state.db
    safety = None
    with db.session() as s:
        if s.get(Project, manifest["project_id"]) is not None:
            safety = archive.backup(s, store, manifest["project_id"])
    result = archive.import_project(db, store, raw)
    return {"data": {**result, "safety_backup": safety}}


@router.post("/projects/{pid}:export-project")
def export_project(pid: str, s: DB, request: Request) -> Response:
    fs = request.app.state.files
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소를 연결하세요", status_code=503)
    if s.info.get("remote"):
        raise DomainError("REMOTE_EXPORT_UNSUPPORTED", "원격 대용량 다운로드는 아직 지원하지 않아요", status_code=409)
    raw = archive.capture(s, fs, pid)
    return Response(
        raw, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{pid}.rsproj"'}
    )


@router.post("/projects:import", status_code=201)
def import_project(file: UploadFile, request: Request) -> dict[str, Any]:
    raw = file.file.read(archive.MAX_ARCHIVE + 1)
    return {"data": archive.import_project(request.app.state.db, local(request), raw)}


@router.post("/projects/{pid}/regression")
def regression(pid: str, body: RegressionRequest, s: DB) -> dict[str, Any]:
    return {"data": svc.regression(s, pid, body.baseline_id, body.candidate_id)}
