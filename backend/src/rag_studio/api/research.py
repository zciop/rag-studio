"""/api/v1/projects/{pid}/research (연구 에이전트, P0-03)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..application import auto_optimize, human_review, replay
from ..application import research as svc
from ..domain.human_review import Kind, ReviewCreateInput, ReviewImportInput
from ..domain.research import (
    ApproveInput,
    ConfirmInput,
    DiagnoseInput,
    OptimizeInput,
    OptimizeStart,
    ResearchInput,
    ResearchStart,
)
from .deps import db_session

router = APIRouter(prefix="/api/v1", tags=["research"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/research-planners")
def planners(s: DB) -> dict[str, Any]:
    return {"data": svc.planners(s)}


@router.get("/projects/{pid}/research")
def list_runs(
    pid: str,
    s: DB,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    snapshot: str | None = None,
    cause: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    found = replay.history(s, pid, status=status, since=since, until=until, snapshot=snapshot, cause=cause, q=q)
    return {"data": found}


@router.post("/projects/{pid}/research:preflight")
def preflight(pid: str, body: ResearchInput, s: DB) -> dict[str, Any]:
    return {"data": svc.preflight(s, pid, body)}


@router.post("/projects/{pid}/research", status_code=202)
def start(pid: str, body: ResearchStart, s: DB) -> dict[str, Any]:
    return {"data": svc.start(s, pid, body)}


@router.post("/projects/{pid}/research:diagnose", status_code=202)
def diagnose(pid: str, body: DiagnoseInput, s: DB) -> dict[str, Any]:
    return {"data": svc.diagnose(s, pid, body)}


@router.post("/projects/{pid}/research:optimize-preflight")
def optimize_preflight(pid: str, body: OptimizeInput, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.preflight(s, pid, body)}


@router.post("/projects/{pid}/research:optimize", status_code=202)
def optimize(pid: str, body: OptimizeStart, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.start(s, pid, body)}


@router.get("/projects/{pid}/research/{rid}/report")
def report(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": auto_optimize.report(s, pid, rid)}


@router.get("/projects/{pid}/research/{rid}/cases.csv", response_class=PlainTextResponse)
def cases_csv(pid: str, rid: str, s: DB) -> PlainTextResponse:
    return PlainTextResponse(auto_optimize.cases_csv(s, pid, rid), media_type="text/csv; charset=utf-8")


@router.get("/projects/{pid}/research/{rid}/replay")
def replay_run(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": replay.replay(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:rerun", status_code=202)
def rerun(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": replay.rerun(s, pid, rid)}


@router.get("/projects/{pid}/research/{rid}/human-review")
def review_status(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": human_review.status(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}/human-review:create", status_code=201)
def review_create(pid: str, rid: str, body: ReviewCreateInput, s: DB) -> dict[str, Any]:
    return {"data": human_review.create(s, pid, rid, body)}


@router.post("/projects/{pid}/research/{rid}/human-review:import")
def review_import(pid: str, rid: str, body: ReviewImportInput, s: DB) -> dict[str, Any]:
    return {"data": human_review.import_responses(s, pid, rid, body)}


@router.get("/projects/{pid}/research/{rid}/human-review/key")
def review_key(pid: str, rid: str, kind: Kind, s: DB) -> dict[str, Any]:
    return {"data": human_review.answer_key(s, pid, rid, kind)}


@router.get("/projects/{pid}/research/{rid}/human-review/forms/{rater}", response_class=PlainTextResponse)
def review_form(
    pid: str, rid: str, rater: str, s: DB, fmt: Literal["html", "tsv"] = "html", lang: Literal["ko", "en"] = "ko"
) -> PlainTextResponse:
    """내려받기 전용. 같은 주소에서 열리지 않게 첨부 파일로만 준다."""
    text = human_review.form(s, pid, rid, rater, fmt, lang)
    media = "text/html" if fmt == "html" else "text/tab-separated-values"
    headers = {"Content-Disposition": f'attachment; filename="review-{rater}.{fmt}"'}
    return PlainTextResponse(text, media_type=f"{media}; charset=utf-8", headers=headers)


@router.get("/projects/{pid}/research/{rid}")
def get(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.get(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:cancel")
def cancel(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.cancel(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:resume")
def resume(pid: str, rid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.resume(s, pid, rid)}


@router.post("/projects/{pid}/research/{rid}:approve")
def approve(pid: str, rid: str, body: ApproveInput, s: DB) -> dict[str, Any]:
    return {"data": svc.approve(s, pid, rid, body)}


@router.post("/projects/{pid}/research/{rid}:rollback")
def rollback(pid: str, rid: str, body: ConfirmInput, s: DB) -> dict[str, Any]:
    return {"data": svc.rollback(s, pid, rid, body.confirmed)}
