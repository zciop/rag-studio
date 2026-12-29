"""FastAPI 애플리케이션 팩토리."""

from __future__ import annotations

import platform
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .domain.schemas import SCHEMA_VERSION, ErrorBody, ErrorResponse
from .errors import DomainError
from .settings import Mode, Settings
from .storage import models_data  # noqa: F401 — 테이블 등록
from .storage.db import Database
from .storage.files import BlobFileStore, FileStore, LocalFileStore, NotConfiguredError, StorageError

API = "/api/v1"


def _error(request: Request, status: int, code: str, message: str, **kw: Any) -> JSONResponse:
    rid = getattr(request.state, "request_id", "req_unknown")
    body = ErrorResponse(error=ErrorBody(code=code, message=message, request_id=rid, **kw))
    return JSONResponse(body.model_dump(mode="json"), status_code=status, headers={"X-Request-ID": rid})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.database_url, remote=settings.mode == Mode.VERCEL)
    files: FileStore | None
    if settings.mode == Mode.LOCAL:
        files = LocalFileStore(settings.data_dir)
    else:
        # 배포 설정 누락 시 인증·진단은 가능하되 파일 작업은 차단한다.
        try:
            files = BlobFileStore(db=db)
        except (NotConfiguredError, ImportError):
            files = None

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        from .application import budget, jobs, purge, research, transfers

        if settings.mode == Mode.LOCAL:
            research.recover(db)
            jobs.mark_interrupted(db)
            transfers.recover(db)
            budget.recover(db)  # 전송 기록을 먼저 정리한 뒤 남은 예약을 '결과 모름'으로 둔다(v6 C06)
            purge.resume(db, files)
        worker = jobs.LocalWorker(db, files) if settings.run_worker and settings.mode == Mode.LOCAL else None
        if worker:
            worker.start()
        app.state.worker = worker
        try:
            yield
        finally:
            if worker:
                worker.stop()
            db.engine.dispose()

    app = FastAPI(
        title="RAG Studio",
        version=__version__,
        openapi_url=f"{API}/openapi.json",
        docs_url=f"{API}/docs",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.files = files
    from .api import owner_auth

    owner_auth.install(app)
    from .application import model_library, pipelines, settings_service

    if settings.mode == Mode.LOCAL:
        with db.session() as s:
            batch = settings_service.get_section(s, "compute")["embedding_batch"]
        pipelines.configure_models(settings.data_dir / "models", batch)
    else:
        # 배포 때 명시적으로 포함한 검증된 ONNX만 사용. 함수 안 다운로드 금지.
        pipelines.configure_models(model_library.bundled_root())

    @app.middleware("http")
    async def request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        request.state.request_id = rid
        response = await call_next(request)
        if settings.mode == Mode.VERCEL and request.url.path.startswith(API):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = rid
        return response

    from .api import local_guard

    local_guard.install(app)  # 가장 바깥에서 먼저 검사한다

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return _error(
            request,
            exc.status_code,
            exc.code,
            exc.message,
            stage=exc.stage,
            retryable=exc.retryable,
            details=exc.details,
        )

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, exc: StorageError) -> JSONResponse:
        return _error(request, 503, "STORAGE_ERROR", "파일 저장소를 확인해 주세요", retryable=True)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(
            request,
            422,
            "VALIDATION_ERROR",
            "입력 값을 확인해 주세요",
            details={
                "errors": [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()[:20]]
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        message = "찾을 수 없어요" if exc.status_code == 404 else str(exc.detail)
        return _error(request, exc.status_code, code, message)

    from .api import acceptance as acceptance_api
    from .api import datasets as datasets_api
    from .api import deployment as deployment_api
    from .api import evaluations as evaluations_api
    from .api import experiments as experiments_api
    from .api import exports as exports_api
    from .api import feeds as feeds_api
    from .api import human_studies as human_studies_api
    from .api import integrations as integrations_api
    from .api import learning as learning_api
    from .api import operations as operations_api
    from .api import pipelines as pipelines_api
    from .api import product as product_api
    from .api import projects as projects_api
    from .api import query as query_api
    from .api import research as research_api
    from .api import review as review_api
    from .api import settings as settings_api
    from .api import snapshots as snapshots_api
    from .api import sources as sources_api
    from .api import step09 as step09_api
    from .api import templates as templates_api
    from .api import transfers as transfers_api
    from .api import workspace as workspace_api

    app.include_router(deployment_api.router)
    app.include_router(acceptance_api.router)
    app.include_router(integrations_api.router)
    app.include_router(human_studies_api.router)
    app.include_router(projects_api.router)
    app.include_router(settings_api.router)
    app.include_router(sources_api.router)
    app.include_router(snapshots_api.router)
    app.include_router(pipelines_api.router)
    app.include_router(query_api.router)
    app.include_router(datasets_api.router)
    app.include_router(evaluations_api.router)
    app.include_router(experiments_api.router)
    app.include_router(exports_api.router)
    app.include_router(step09_api.router)
    app.include_router(learning_api.router)
    app.include_router(operations_api.router)
    app.include_router(templates_api.router)
    app.include_router(product_api.router)
    app.include_router(research_api.router)
    app.include_router(feeds_api.router)
    app.include_router(review_api.router)
    app.include_router(workspace_api.router)
    app.include_router(transfers_api.router)

    @app.get(f"{API}/health")
    def health() -> dict[str, Any]:
        with app.state.db.engine.connect() as c:
            c.exec_driver_sql("SELECT 1")
        return {"data": {"ok": True, "mode": settings.mode.value, "db": app.state.db.dialect}}

    @app.get(f"{API}/system/info")
    def system_info() -> dict[str, Any]:
        return {
            "data": {
                "app_version": __version__,
                "schema_version": SCHEMA_VERSION,
                "mode": settings.mode.value,
                "python": platform.python_version(),
                "os": platform.platform(),
                "db_dialect": app.state.db.dialect,
            }
        }

    packaged_static = Path(__file__).resolve().parent / "web_dist"
    static = settings.static_dir or (
        packaged_static
        if (packaged_static / "index.html").is_file()
        else Path(__file__).resolve().parents[3] / "frontend" / "dist"
    )
    if static.is_dir() and (static / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=static / "assets", check_dir=False), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path == "api" or path.startswith("api/"):
                raise StarletteHTTPException(status_code=404)  # API 경로는 화면으로 대체하지 않는다
            target = (static / path).resolve()
            if path and target.is_file() and static.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(static / "index.html")

    return app
