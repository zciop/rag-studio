"""/api/v1/projects/{pid}/sources · /jobs (P02·P03·P18)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters import image_vision
from ..adapters.parsers import MAX_BYTES, ParseError
from ..application import cell_review, feeds, region_recovery, source_analysis, source_risks
from ..application import jobs as job_svc
from ..application import sources as svc
from ..application.projects import get_project
from ..errors import DomainError
from ..runtime import excel_formula, sheet_sql, structured_csv, structured_xlsx
from ..runtime.xlsx_table import TableOptions, read_table
from ..storage.files import FileStore, LocalFileStore
from ..storage.models_data import DocumentRevision, Job, JobEvent
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["sources", "jobs"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def _need_files(fs: FileStore | None) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


@router.post("/projects/{pid}/sources", status_code=201)
async def upload(
    pid: str, s: DB, fs: FS, request: Request, files: Annotated[list[UploadFile], File()]
) -> dict[str, Any]:
    store = _need_files(fs)
    length = int(request.headers.get("content-length") or 0)
    if length > MAX_BYTES * max(len(files), 1) + 1_000_000:
        raise DomainError("FILE_TOO_LARGE", "200 MB를 넘는 파일은 올릴 수 없어요", status_code=413)
    items: list[tuple[str, bytes]] = []
    for f in files:
        data = await f.read(MAX_BYTES + 1)
        items.append((f.filename or "unnamed", data))
    return {"data": svc.upload_many(s, store, pid, items)}


@router.get("/projects/{pid}/sources")
def list_sources(pid: str, s: DB, status: str | None = None) -> dict[str, Any]:
    rows, found = svc.list_documents(s, pid, status), feeds.origins(s, pid)
    return {"data": [{**r, "origin": found.get(r["id"])} for r in rows]}


@router.get("/projects/{pid}/source-analysis")
def analyze_sources(pid: str, s: DB, fs: FS) -> dict[str, Any]:
    """올린 파일 전체의 상태와 자료 특성. 모델을 부르지 않는다."""
    return {"data": source_analysis.analyze(s, _need_files(fs), pid)}


@router.get("/projects/{pid}/sources:risks")
def source_risk_report(pid: str, s: DB, fs: FS) -> dict[str, Any]:
    """개인정보·값 상충·빠진 자료. 찾은 값은 가린 미리보기와 원문 locator로만 낸다. 모델·외부 호출 없음."""
    return {"data": source_risks.report(s, _need_files(fs), pid)}


@router.get("/projects/{pid}/sources/{doc_id}")
def get_source(pid: str, doc_id: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    doc = svc.get_document(s, pid, doc_id)
    from ..storage.models_data import DocumentRevision

    revs = s.scalars(
        select(DocumentRevision).where(DocumentRevision.document_id == doc.id).order_by(DocumentRevision.seq)
    )
    return {
        "data": {
            "id": doc.id,
            "name": doc.name,
            "current_revision_id": doc.current_revision_id,
            "revisions": [svc.revision_out(r) for r in revs],
        }
    }


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/blocks")
def get_blocks(
    pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, page: int | None = Query(None, ge=1)
) -> dict[str, Any]:
    get_project(s, pid)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    blocks = svc.read_blocks(_need_files(fs), pid, rev.id)
    if page is not None:
        blocks = [b for b in blocks if b.get("page") == page]
    return {"data": {"revision": svc.revision_out(rev), "blocks": blocks}}


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/text")
def get_text(
    pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, start: int = Query(0, ge=0), end: int | None = Query(None, ge=0)
) -> dict[str, Any]:
    """정규화 텍스트(또는 locator 범위). locator 역추적에 쓴다."""
    get_project(s, pid)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    text = svc.read_text(_need_files(fs), pid, rev.id)
    return {
        "data": {
            "text": text[start:end],
            "start": start,
            "end": end if end is not None else len(text),
            "length": len(text),
        }
    }


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/cells")
def get_cells(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS) -> dict[str, Any]:
    """복구 비교: 복구 전 글과 복구한 표 칸, 칸마다의 근거 상태."""
    get_project(s, pid)
    return {"data": cell_review.overview(s, _need_files(fs), pid, doc_id, rev_id)}


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/cells:review", status_code=202)
def review_cells(
    pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: cell_review.CellReviewRequest
) -> dict[str, Any]:
    """확인하지 못한 칸을 승인하거나 뺀 새 개정본을 만든다. 원본과 이전 개정본은 바꾸지 않는다."""
    get_project(s, pid)
    return {"data": cell_review.submit(s, _need_files(fs), pid, doc_id, rev_id, body)}


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/regions")
def get_regions(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS) -> dict[str, Any]:
    """쪽·영역별 구조 손실 위험과 복구 상태, 쓸 수 있는 판독기."""
    get_project(s, pid)
    return {"data": region_recovery.overview(s, _need_files(fs), pid, doc_id, rev_id)}


@router.post("/projects/{pid}/sources/{doc_id}:recover-preview")
def recover_preview(pid: str, doc_id: str, s: DB, fs: FS, body: region_recovery.RecoverRequest) -> dict[str, Any]:
    """보낼 영역, 최대 비용, 막는 이유. 외부 호출은 하지 않는다."""
    get_project(s, pid)
    return {"data": region_recovery.preview(s, _need_files(fs), pid, doc_id, body)}


@router.post("/projects/{pid}/sources/{doc_id}:recover", status_code=202)
def recover(pid: str, doc_id: str, s: DB, fs: FS, body: region_recovery.RecoverRequest) -> dict[str, Any]:
    """고른 영역만 복구한 새 버전을 만든다."""
    get_project(s, pid)
    return {"data": region_recovery.submit(s, _need_files(fs), pid, doc_id, body)}


def _table(
    pid: str, doc_id: str, rev_id: str, s: Session, fs: FileStore | None
) -> tuple[DocumentRevision, list[str], list[tuple[int, list[str]]]]:
    get_project(s, pid)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    if rev.kind != "csv" or rev.parse_status != "parsed" or rev.size > structured_csv.MAX_BYTES:
        raise DomainError("TABLE_UNSUPPORTED", "파싱된 5MB 이하 CSV를 선택하세요", status_code=422)
    store = _need_files(fs)
    raw = store.get(pid, rev.storage_key.split("/", 2)[2])
    if hashlib.sha256(raw).hexdigest() != rev.sha256:
        raise DomainError("SOURCE_CHANGED", "원본 파일 해시가 달라요", status_code=409)
    try:
        columns, rows = structured_csv.read(raw, bool(rev.parse_options.get("csv_header", True)))
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return rev, columns, rows


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/table")
def table_schema(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS) -> dict[str, Any]:
    rev, columns, rows = _table(pid, doc_id, rev_id, s, fs)
    return {"data": {"columns": columns, "rows": len(rows), "revision_id": rev.id, "sha256": rev.sha256}}


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/table:query")
def table_query(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: structured_csv.Query) -> dict[str, Any]:
    rev, columns, rows = _table(pid, doc_id, rev_id, s, fs)
    try:
        result = structured_csv.execute(columns, rows, body)
    except ValueError as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**result, "document_id": doc_id, "revision_id": rev.id, "sha256": rev.sha256}}


def _xlsx_raw(pid: str, doc_id: str, rev_id: str, s: Session, fs: FileStore | None) -> tuple[DocumentRevision, bytes]:
    get_project(s, pid)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    if rev.kind != "xlsx" or rev.parse_status != "parsed" or rev.size > structured_xlsx.MAX_BYTES:
        raise DomainError("TABLE_UNSUPPORTED", "파싱된 5MB 이하 XLSX를 선택하세요", status_code=422)
    raw = _need_files(fs).get(pid, rev.storage_key.split("/", 2)[2])
    if hashlib.sha256(raw).hexdigest() != rev.sha256:
        raise DomainError("SOURCE_CHANGED", "원본 파일 해시가 달라요", status_code=409)
    return rev, raw


def table_options(
    header_row: int = Query(1, ge=1, le=100),
    header_rows: int = Query(1, ge=1, le=5),
    last_row: int | None = Query(None, ge=1, le=20000),
    merged: Literal["reject", "fill"] = "reject",
    formulas: Literal["reject", "cached"] = "reject",
    hidden_rows: Literal["include", "exclude"] = "include",
    text_numbers: bool = False,
    date_column: str | None = Query(None, min_length=1, max_length=2000),
    fiscal_start_month: int = Query(1, ge=1, le=12),
    fiscal_label: Literal["start", "end"] | None = None,
) -> TableOptions:
    try:
        return TableOptions(
            header_row=header_row,
            header_rows=header_rows,
            last_row=last_row,
            merged=merged,
            formulas=formulas,
            hidden_rows=hidden_rows,
            text_numbers=text_numbers,
            date_column=date_column,
            fiscal_start_month=fiscal_start_month,
            fiscal_label=fiscal_label,
        )
    except ValidationError as exc:
        message = str(exc.errors()[0]["msg"]).removeprefix("Value error, ")
        raise DomainError("TABLE_INVALID", message, status_code=422) from exc


XlsxOptions = Annotated[TableOptions, Depends(table_options)]


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/xlsx-table")
def xlsx_table_schema(
    pid: str,
    doc_id: str,
    rev_id: str,
    s: DB,
    fs: FS,
    options: XlsxOptions,
    sheet: str | None = Query(None, max_length=128),
) -> dict[str, Any]:
    rev, raw = _xlsx_raw(pid, doc_id, rev_id, s, fs)
    try:
        table = read_table(raw, sheet, options)
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {
        "data": {
            "sheets": table.sheets,
            "sheet": sheet,
            "header_row": options.header_row,
            "columns": table.columns,
            "rows": len(table.rows),
            "layout": table.summary() if sheet is not None else None,
            "sql_available": sheet_sql.available(),
            "revision_id": rev.id,
            "sha256": rev.sha256,
        }
    }


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/xlsx-table:query")
def xlsx_table_query(
    pid: str,
    doc_id: str,
    rev_id: str,
    s: DB,
    fs: FS,
    body: structured_csv.Query,
    options: XlsxOptions,
    sheet: str = Query(max_length=128),
) -> dict[str, Any]:
    rev, raw = _xlsx_raw(pid, doc_id, rev_id, s, fs)
    try:
        result = structured_xlsx.execute(raw, sheet, body, options=options)
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**result, "document_id": doc_id, "revision_id": rev.id, "sha256": rev.sha256}}


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/xlsx-table:join")
def xlsx_table_join(
    pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: structured_xlsx.JoinQuery
) -> dict[str, Any]:
    rev, raw = _xlsx_raw(pid, doc_id, rev_id, s, fs)
    try:
        result = structured_xlsx.execute_join(raw, body)
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**result, "document_id": doc_id, "revision_id": rev.id, "sha256": rev.sha256}}


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/xlsx-table:sql")
def xlsx_table_sql(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: sheet_sql.SqlRequest) -> dict[str, Any]:
    """선택한 시트에 읽기 전용 SELECT 한 문장을 실행한다."""
    rev, raw = _xlsx_raw(pid, doc_id, rev_id, s, fs)
    try:
        result = sheet_sql.execute(raw, body)
    except sheet_sql.SqlUnavailable as exc:
        raise DomainError("SQL_UNAVAILABLE", str(exc), status_code=409) from exc
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**result, "document_id": doc_id, "revision_id": rev.id, "sha256": rev.sha256}}


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/image:question")
def image_question(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: image_vision.Question) -> dict[str, Any]:
    get_project(s, pid)
    if not isinstance(fs, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "이미지 질문은 로컬 모드에서만 지원해요", status_code=409)
    if not body.confirm_local:
        raise DomainError("CONSENT_REQUIRED", "로컬 시각 모델에 이미지 전달 동의가 필요해요", status_code=409)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    if rev.kind not in ("png", "jpg", "jpeg") or rev.size > image_vision.MAX_BYTES:
        raise DomainError("IMAGE_UNSUPPORTED", "15MB 이하 PNG/JPG를 선택하세요", status_code=422)
    raw = fs.get(pid, rev.storage_key.split("/", 2)[2])
    if hashlib.sha256(raw).hexdigest() != rev.sha256:
        raise DomainError("SOURCE_CHANGED", "원본 파일 해시가 달라요", status_code=409)
    try:
        answer = image_vision.ask(raw, body.question)
    except ParseError as exc:
        raise DomainError(exc.code, str(exc), status_code=422) from exc
    return {
        "data": {
            **answer,
            "document_id": doc_id,
            "revision_id": rev.id,
            "sha256": rev.sha256,
            "verified": False,
            "scope": "whole_image",
        }
    }


@router.post("/projects/{pid}/sources/{doc_id}:vision-preview")
def vision_preview(pid: str, doc_id: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.vision_preview(s, _need_files(fs), pid, doc_id, body)}


@router.post("/projects/{pid}/sources/{doc_id}:reparse", status_code=202)
def reparse(pid: str, doc_id: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    get_project(s, pid)
    return {"data": {"job_id": svc.reparse(s, pid, doc_id, body)}}


# ---------------------------------------------------------------- Job


def job_out(j: Job) -> dict[str, Any]:
    return {
        "id": j.id,
        "project_id": j.project_id,
        "kind": j.kind,
        "status": j.status,
        "params": j.params,
        "progress_done": j.progress_done,
        "progress_total": j.progress_total,
        "failed_items": j.failed_items,
        "cancel_requested": j.cancel_requested,
        "error": j.error,
        "retry_of": j.retry_of,
        "created_at": j.created_at,
        "started_at": j.started_at,
        "ended_at": j.ended_at,
        "heartbeat_at": j.heartbeat_at,
    }


@router.get("/projects/{pid}/jobs")
def list_jobs(pid: str, s: DB, status: str | None = None, limit: int = Query(100, le=500)) -> dict[str, Any]:
    get_project(s, pid)
    q = select(Job).where(Job.project_id == pid)
    if status:
        q = q.where(Job.status == status)
    return {"data": [job_out(j) for j in s.scalars(q.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit))]}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, s: DB) -> dict[str, Any]:
    return {"data": job_out(job_svc.get_job(s, job_id))}


@router.post("/jobs/{job_id}:cancel")
def cancel(job_id: str, s: DB) -> dict[str, Any]:
    return {"data": job_out(job_svc.cancel(s, job_id))}


@router.post("/jobs/{job_id}:retry", status_code=202)
def retry(job_id: str, s: DB) -> dict[str, Any]:
    return {"data": job_out(job_svc.retry(s, job_id))}


def _events(s: Session, job_id: str, after: int) -> list[dict[str, Any]]:
    rows = s.scalars(
        select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.id > after).order_by(JobEvent.id).limit(500)
    )
    return [
        {"id": e.id, "type": e.type, "message": e.message, "data": e.data, "created_at": e.created_at.isoformat()}
        for e in rows
    ]


@router.get("/jobs/{job_id}/events")
async def events(job_id: str, request: Request, after: int = 0, stream: bool = False) -> Any:
    """기본은 JSON(폴링). stream=true면 SSE(로컬 모드)."""
    db = request.app.state.db
    with db.session() as s:
        job_svc.get_job(s, job_id)
        first = _events(s, job_id, after)
    if not stream:
        return {"data": first}
    if db.remote:
        raise DomainError("REMOTE_POLL_ONLY", "원격에서는 실행 이력을 폴링으로 확인하세요", status_code=409)

    async def gen():  # type: ignore[no-untyped-def]
        last = after
        batch = first
        while True:
            for e in batch:
                last = e["id"]
                yield f"id: {e['id']}\nevent: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                if e["type"] == "status" and e["message"] in job_svc.TERMINAL:
                    return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.5)
            with db.session() as s:
                batch = _events(s, job_id, last)

    return StreamingResponse(gen(), media_type="text/event-stream")


MEDIA = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@router.get("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/raw")
def get_raw(pid: str, doc_id: str, rev_id: str, s: DB, fs: FS) -> Response:
    """원본 파일(P03 원문 보기용). 다른 프로젝트·없는 리비전은 404."""
    get_project(s, pid)
    rev = svc.get_revision(s, pid, doc_id, rev_id)
    data = _need_files(fs).get(pid, rev.storage_key.split("/", 2)[2])
    return Response(
        data,
        media_type=MEDIA.get(rev.kind, "application/octet-stream"),
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/projects/{pid}/sources/{doc_id}/revisions/{rev_id}/xlsx-table:formula")
def xlsx_formula(
    pid: str, doc_id: str, rev_id: str, s: DB, fs: FS, body: excel_formula.FormulaRequest
) -> dict[str, Any]:
    rev, raw = _xlsx_raw(pid, doc_id, rev_id, s, fs)
    try:
        result = excel_formula.execute(raw, body)
    except (ValueError, ParseError) as exc:
        raise DomainError("TABLE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**result, "document_id": doc_id, "revision_id": rev.id, "sha256": rev.sha256}}
