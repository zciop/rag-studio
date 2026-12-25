"""/api/v1/projects/{pid}/query · query:compare · runs · traces, /providers/{id}:test (P07·P08·P09·ST02)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from ..application import budget, jobs, visual_search
from ..application import query as svc
from ..application.projects import get_project
from ..errors import DomainError
from ..runtime import llm
from ..storage.files import FileStore
from .deps import db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["query"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def _fs(fs: FileStore | None) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


def _history(body: dict[str, Any]) -> list[str]:
    value = body.get("history", [])
    if (
        not isinstance(value, list)
        or len(value) > 5
        or any(not isinstance(q, str) or not q.strip() or len(q) > 2000 for q in value)
    ):
        raise DomainError("VALIDATION_ERROR", "이전 질문은 최대 5개(각 2000자)까지 입력하세요", status_code=422)
    return value


@router.post("/projects/{pid}/query")
def query(pid: str, s: DB, fs: FS, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    get_project(s, pid)
    mode = body.get("mode", "answer")
    if mode not in ("answer", "retrieve"):
        raise DomainError("VALIDATION_ERROR", "mode는 answer 또는 retrieve예요", status_code=422)
    return {
        "data": svc.run_query(
            s,
            _fs(fs),
            pid,
            str(body.get("question", "")),
            version_id=body.get("version_id"),
            mode=mode,
            confirm_cost=body.get("confirm_cost") is True,
            history=_history(body),
            use_reviewed_graph=body.get("use_reviewed_graph") is True,
            reader_gate=body.get("reader_gate"),
        )
    }


@router.post("/projects/{pid}/query:compare")
def compare(pid: str, s: DB, fs: FS, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    """같은 질문을 두 구성으로 실행. 한쪽이 실패해도 다른 쪽 결과는 유지한다."""
    get_project(s, pid)
    versions = body.get("version_ids") or []
    if len(versions) != 2:
        raise DomainError("VALIDATION_ERROR", "비교할 버전 두 개를 고르세요", status_code=422)
    history = _history(body)
    group = jobs.new_id("grp")
    out: list[dict[str, Any]] = []
    for v in versions:
        try:
            with s.begin_nested():
                out.append(
                    {
                        "ok": True,
                        **svc.run_query(
                            s,
                            _fs(fs),
                            pid,
                            str(body.get("question", "")),
                            version_id=v,
                            mode=body.get("mode", "answer"),
                            group_id=group,
                            history=history,
                        ),
                    }
                )
        except DomainError as e:
            out.append({"ok": False, "version_id": v, "error": {"code": e.code, "message": e.message}})
    snaps = {o.get("snapshot_id") for o in out if o.get("ok")}
    return {
        "data": {
            "group_id": group,
            "results": out,
            "same_snapshot": len(snaps) <= 1,
            "warning": None if len(snaps) <= 1 else "조건이 달라 순위 비교가 의미 없어요 — 답만 비교하세요",
        }
    }


@router.get("/projects/{pid}/runs")
def runs(pid: str, s: DB, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.list_runs(s, pid, limit)}


@router.get("/projects/{pid}/traces/{run_id}")
def trace(pid: str, run_id: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.get_run(s, pid, run_id)}


@router.post("/providers/{provider_id}:test")
def test_provider(provider_id: str, s: DB, body: Annotated[dict[str, Any], Body()] = {}) -> dict[str, Any]:  # noqa: B006
    """연결 테스트(최소 토큰 1회). 유료 제공자는 확인(confirm)과 예산 통과가 있어야 호출한다."""
    p = budget.provider(s, provider_id)
    model = str(body.get("model") or "")
    if not model:
        raise DomainError("VALIDATION_ERROR", "테스트할 모델 이름을 입력하세요", status_code=422)
    project_id = str(body.get("project_id") or "")
    confirmed = body.get("confirm") is True
    if p.paid:
        if not confirmed:
            raise DomainError(
                "COST_CONFIRM_REQUIRED",
                "유료 제공자 연결 테스트에는 입력·출력 토큰 비용이 들어요 — 확인 후 다시 누르세요",
                status_code=409,
            )
        if not project_id:
            raise DomainError(
                "PROJECT_REQUIRED",
                "유료 연결 테스트의 비용을 기록할 프로젝트를 먼저 고르세요",
                status_code=422,
            )
        get_project(s, project_id)
    try:
        r, cost, _info = budget.call(
            s, project_id, p, model, [{"role": "user", "content": "ping"}], 1, confirmed, transport=svc.TRANSPORT
        )
    except llm.LLMError as e:
        return {"data": {"ok": False, "code": e.code, "message": e.message}}
    return {
        "data": {
            "ok": True,
            "message": "연결됐어요",
            "tokens_in": r.tokens_in,
            "tokens_out": r.tokens_out,
            "cost": cost,
        }
    }


@router.post("/projects/{pid}/visual-search")
def search_visual(pid: str, s: DB, fs: FS, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": visual_search.search(s, _fs(fs), pid, body)}


@router.post("/projects/{pid}/visual-search:answer")
def answer_visual(pid: str, s: DB, fs: FS, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": visual_search.answer_page(s, _fs(fs), pid, body)}
