"""/api/v1/projects/{pid}/human-studies: v6 사람 참여 평가(프로토콜·응답·닫기·분석)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import human_studies as svc
from .deps import JsonBody, db_session

router = APIRouter(prefix="/api/v1", tags=["human-studies"])
DB = Annotated[Session, Depends(db_session, scope="function")]


@router.get("/human-studies/protocols/{feature}")
def protocol(feature: str) -> dict[str, Any]:
    """기능별 사람 평가 프로토콜(안내·받을 칸·가리는 칸·최소 응답 수)."""
    return {"data": svc.protocol_template(feature)}


@router.get("/projects/{pid}/human-studies")
def list_studies(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.studies(s, pid)}


@router.post("/projects/{pid}/human-studies", status_code=201)
def create(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.create(s, pid, body)}


@router.get("/projects/{pid}/human-studies/{sid}")
def get(pid: str, sid: str, s: DB) -> dict[str, Any]:
    """참여자 화면용. 가린 칸(정답 여부·도구 판정)은 보내지 않는다."""
    return {"data": svc.view(s, pid, sid)}


@router.post("/projects/{pid}/human-studies/{sid}/responses", status_code=201)
def respond(pid: str, sid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.respond(s, pid, sid, body)}


@router.post("/projects/{pid}/human-studies/{sid}:close")
def close(pid: str, sid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """응답을 닫는다. confirm_real_people이 true일 때만 분석 결과가 독립 근거가 된다."""
    return {"data": svc.close(s, pid, sid, body)}


@router.get("/projects/{pid}/human-studies/{sid}/analysis")
def analysis(pid: str, sid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.analysis(s, pid, sid)}
