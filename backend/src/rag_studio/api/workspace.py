"""/api/v1/projects/{pid}/purpose(목적 대화) · /tools · /tool-runs(작업 도구)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..application import opportunities, purpose, tools
from ..domain.workspace import Attempt, PurposeAct, PurposeComplete, PurposePatch
from ..errors import DomainError
from ..storage.files import FileStore
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["workspace"])
DB = Annotated[Session, Depends(db_session, scope="function")]


def _store(fs: Annotated[FileStore | None, Depends(file_store)]) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


FS = Annotated[FileStore, Depends(_store)]


@router.get("/projects/{pid}/purpose")
def get_purpose(pid: str, s: DB, fs: FS) -> dict[str, Any]:
    """질문과 지금까지의 답, 자료를 보고 한 추천. 읽기만 한다."""
    return {"data": purpose.view(s, fs, pid)}


@router.get("/projects/{pid}/opportunities")
def get_opportunities(pid: str, s: DB, fs: FS) -> dict[str, Any]:
    """올린 자료로 할 수 있는 일과 그 근거(원문 위치). 모델을 부르지 않고 읽기만 한다."""
    return {"data": opportunities.discover(s, fs, pid)}


@router.post("/projects/{pid}/purpose")
def answer_purpose(pid: str, s: DB, fs: FS, body: PurposePatch) -> dict[str, Any]:
    return {"data": purpose.answer(s, fs, pid, body)}


@router.post("/projects/{pid}/purpose:cancel")
def cancel_purpose(pid: str, s: DB, fs: FS, body: PurposeAct) -> dict[str, Any]:
    return {"data": purpose.cancel(s, fs, pid, body.revision)}


@router.post("/projects/{pid}/purpose:resume")
def resume_purpose(pid: str, s: DB, fs: FS, body: PurposeAct) -> dict[str, Any]:
    return {"data": purpose.resume(s, fs, pid, body.revision)}


@router.post("/projects/{pid}/purpose:complete")
def complete_purpose(pid: str, s: DB, fs: FS, body: PurposeComplete) -> dict[str, Any]:
    """확인한 답을 확정한다. build면 기존 자동 구성을 시작하고, 새 프로젝트를 골랐으면 지금 것은 그대로 둔다."""
    return {"data": purpose.complete(s, fs, pid, body)}


@router.get("/projects/{pid}/tools")
def list_tools(pid: str, s: DB) -> dict[str, Any]:
    return {"data": tools.catalog(s, pid)}


@router.post("/projects/{pid}/tools/{tool}:run", status_code=202)
def run_tool(pid: str, tool: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
    try:
        return {"data": tools.start(s, pid, tool, body)}
    except ValidationError as e:
        raise DomainError("VALIDATION_ERROR", "입력 형식이 맞지 않아요", status_code=422) from e


@router.get("/projects/{pid}/tool-runs")
def tool_runs(pid: str, s: DB) -> dict[str, Any]:
    return {"data": tools.runs(s, pid)}


@router.get("/projects/{pid}/tool-runs/{rid}")
def tool_run(pid: str, rid: str, s: DB, fs: FS) -> dict[str, Any]:
    return {"data": tools.view(s, fs, pid, rid)}


@router.post("/projects/{pid}/tool-runs/{rid}/attempts")
def attempt(pid: str, rid: str, s: DB, fs: FS, body: Attempt) -> dict[str, Any]:
    """복습 문제에 답한다. 이때 처음으로 정답과 근거를 돌려준다."""
    return {"data": tools.attempt(s, fs, pid, rid, body)}


@router.get("/projects/{pid}/tool-runs/{rid}/file")
def tool_file(
    pid: str,
    rid: str,
    s: DB,
    fs: FS,
    kind: Literal["questions", "answers", "report", "config"],
    lang: Literal["ko", "en"] = "ko",
) -> Response:
    name, text = tools.file(s, fs, pid, rid, kind, lang)
    media = "application/json" if name.endswith(".json") else "text/markdown; charset=utf-8"
    return Response(text, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})
