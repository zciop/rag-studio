"""/api/v1/acceptance: v6 인수 측정 묶음(목록·양식·채점). 저장·외부 호출 없음."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import acceptance_collect as collect
from ..application import acceptance_kits as kits
from ..errors import DomainError
from ..runtime import suitability, task_discovery
from .deps import JsonBody, db_session

DB = Annotated[Session, Depends(db_session, scope="function")]

router = APIRouter(prefix="/api/v1", tags=["acceptance"])


def _domain(exc: kits.KitError) -> DomainError:
    status = 404 if exc.code == "KIT_UNKNOWN" else 422
    return DomainError(exc.code, str(exc), status_code=status)


@router.get("/acceptance/kits")
def list_kits() -> dict[str, Any]:
    """기능별 인수 기준, 최소 문항 수, 측정에 필요한 것(자료·사람·키·호스트)."""
    return {"data": kits.catalog()}


@router.get("/acceptance/kits/{feature}/template")
def kit_template(feature: str) -> dict[str, Any]:
    """채울 양식. source는 sample이라 그대로 채점하면 근거가 아니다."""
    try:
        return {"data": kits.template(feature)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.post("/acceptance:score")
def score(body: JsonBody) -> dict[str, Any]:
    """측정 자료를 채점한다. independent 자료만 PASS·FAIL이 되고, 나머지는 NOT_EVIDENCE다."""
    try:
        return {"data": kits.score(body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.post("/acceptance/kits/A02:collect")
def collect_a02(body: JsonBody) -> dict[str, Any]:
    """과업 묶음(역할·하려는 일·기대 도구)에 도구 추천을 돌려 A02 채점 기록을 만든다."""
    try:
        return {"data": collect.tasks_a02(body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.post("/acceptance/kits/A04:collect")
def collect_a04(body: JsonBody) -> dict[str, Any]:
    """사례 묶음(글·전문가 판정)에 적합성 판정을 돌려 A04 채점 기록을 만든다."""
    try:
        return {"data": collect.cases_a04(body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.post("/projects/{pid}/acceptance/kits/C03:collect")
def collect_c03(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """끝난 연구 실행과 사람이 정한 필요한 단계 수로 C03 채점 기록을 만든다."""
    try:
        return {"data": collect.runs_c03(s, pid, body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.get("/tools:recommend")
def recommend_tools(role: str, goal: str = "", k: int = 3) -> dict[str, Any]:
    """역할과 하려는 일로 Studio 도구를 순위대로 추천한다(A02, 까닭 포함)."""
    try:
        return {"data": task_discovery.recommend(role, goal, k)}
    except ValueError as exc:
        raise DomainError("VALIDATION_ERROR", "역할이나 하려는 일이 올바르지 않아요", status_code=422) from exc


@router.post("/suitability:classify")
def classify(body: JsonBody) -> dict[str, Any]:
    """하려는 일이 RAG·SQL·Agent·일반 AI 중 무엇에 맞는지 단서와 함께 판정한다(A04). 애매하면 unsure."""
    try:
        return {"data": suitability.classify(str(body.get("text", "")))}
    except ValueError as exc:
        raise DomainError("VALIDATION_ERROR", "판정할 글을 4000자 안에서 적어 주세요", status_code=422) from exc


@router.post("/projects/{pid}/acceptance:collect-pair")
def collect_pair(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """같은 조건의 기준·후보 평가로 B03·D01·D05·C02·D09·C05 기록을 만든다. 개발·생성 문항은 근거로 세지 않는다."""
    try:
        return {"data": collect.evaluations_pair(s, pid, body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc


@router.post("/projects/{pid}/acceptance:collect-replays")
def collect_replays(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """연구를 다시 실행한 결과가 같았는지로 D10·F14 기록을 만든다."""
    try:
        return {"data": collect.replays(s, pid, body)}
    except kits.KitError as exc:
        raise _domain(exc) from exc
