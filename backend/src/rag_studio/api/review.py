"""평가 기록 내보내기(LangSmith)와 여러 명의 평가(Toloka 형식)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..application import crowd_review, trace_export
from ..domain.review import CrowdExportInput, CrowdImportInput, TracePreviewInput, TraceSendInput
from .deps import db_session

router = APIRouter(prefix="/api/v1/projects/{pid}/evaluations/{eid}", tags=["review"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.post("/trace:preview")
def trace_preview(pid: str, eid: str, body: TracePreviewInput, s: DB) -> dict[str, Any]:
    return {"data": trace_export.preview(s, pid, eid, body.include_text)}


@router.get("/trace.jsonl", response_class=PlainTextResponse)
def trace_file(pid: str, eid: str, s: DB, include_text: bool = False) -> PlainTextResponse:
    return PlainTextResponse(trace_export.jsonl(s, pid, eid, include_text), media_type="application/x-ndjson")


@router.post("/trace:send")
def trace_send(pid: str, eid: str, body: TraceSendInput, s: DB) -> dict[str, Any]:
    return {"data": trace_export.send(s, pid, eid, body)}


@router.post("/crowd:preview")
def crowd_preview(pid: str, eid: str, s: DB) -> dict[str, Any]:
    return {"data": crowd_review.preview(s, pid, eid)}


@router.post("/crowd:export", response_class=PlainTextResponse)
def crowd_export(pid: str, eid: str, body: CrowdExportInput, s: DB) -> PlainTextResponse:
    text = crowd_review.export(s, pid, eid, body.preview_sha256)
    return PlainTextResponse(text, media_type="text/tab-separated-values; charset=utf-8")


@router.post("/crowd:import")
def crowd_import(pid: str, eid: str, body: CrowdImportInput, s: DB) -> dict[str, Any]:
    return {"data": crowd_review.import_results(s, pid, eid, body.text)}
