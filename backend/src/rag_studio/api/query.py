"""/api/v1/projects/{pid}/query · query:compare · runs · traces, /providers/{id}:test (P07·P08·P09·ST02)."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..application import budget, evidence_chain, jobs, visual_search
from ..application import query as svc
from ..application.projects import get_project
from ..application.settings_service import get_section
from ..domain.providers import NEBIUS_BASE_URL, NEBIUS_MODELS
from ..errors import DomainError
from ..runtime import llm
from ..storage.files import FileStore
from ..storage.models_data import RunRow
from .deps import JsonBody, db_session, file_store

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
def query(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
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
            transfer_id=str(body["transfer_id"]) if body.get("transfer_id") else None,
            history=_history(body),
            use_reviewed_graph=body.get("use_reviewed_graph") is True,
            reader_gate=body.get("reader_gate"),
        )
    }


@router.post("/projects/{pid}/query:compare")
def compare(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """같은 질문을 두 구성으로 실행. 한쪽이 실패해도 다른 쪽 결과는 유지한다."""
    get_project(s, pid)
    versions = body.get("version_ids") or []
    if len(versions) != 2:
        raise DomainError("VALIDATION_ERROR", "비교할 버전 두 개를 고르세요", status_code=422)
    history = _history(body)
    group = jobs.new_id("grp")
    confirmed = body.get("confirm_cost") is True
    asks: list[DomainError] = []
    out: list[dict[str, Any]] = []
    for v in versions:
        try:
            # 확인한 유료 비교는 구성마다 따로 저장한다. 한 거래로 묶으면 독립 예산 원장이 쓰는 동안
            # 이 거래의 읽기 시점이 낡아 SQLite가 실행 기록을 저장하지 못한다.
            with nullcontext() if confirmed else s.begin_nested():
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
                            confirm_cost=confirmed,
                            group_id=group,
                            history=history,
                        ),
                    }
                )
            if confirmed:
                s.commit()
        except DomainError as e:
            if confirmed:
                s.rollback()
            if e.code == "COST_CONFIRM_REQUIRED" and not confirmed:
                asks.append(e)
            out.append({"ok": False, "version_id": v, "error": {"code": e.code, "message": e.message}})
    if asks:
        # 한쪽이라도 유료면 실행하기 전에 두 구성의 비용을 합쳐 한 번만 묻는다. 먼저 끝난 무료 쪽의 실행 기록은
        # 지운다. SQLite는 저장 지점을 풀 때 이미 저장하므로 되돌리기만으로는 남는다.
        s.execute(delete(RunRow).where(RunRow.project_id == pid, RunRow.group_id == group))
        s.commit()
        estimate = sum(float((e.details or {}).get("estimate") or 0) for e in asks)
        remaining = min(float((e.details or {}).get("remaining") or 0) for e in asks)
        raise DomainError(
            "COST_CONFIRM_REQUIRED",
            f"이 비교는 약 {estimate:,.0f}원(추정)이 들어요. 남은 한도 {remaining:,.0f}원 — 확인 후 다시 실행하세요",
            status_code=409,
            stage="generate",
            details={"estimate": round(estimate, 2), "remaining": remaining},
        )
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


@router.get("/projects/{pid}/runs/{run_id}/evidence")
def run_evidence(pid: str, run_id: str, s: DB, fs: FS) -> dict[str, Any]:
    """Evidence DNA: 이 실행의 근거를 원본부터 답변 주장까지 잇는다. 다시 실행하지 않는다."""
    get_project(s, pid)
    return {"data": evidence_chain.chain(s, fs, pid, run_id)}


@router.post("/providers/{provider_id}:test")
def test_provider(provider_id: str, s: DB, body: JsonBody = {}) -> dict[str, Any]:  # noqa: B006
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
    # 답까지 확인하는 첫 실호출(smoke)도 앱 안에서 한다. 앱 밖 curl은 예산 원장에 남지 않는다.
    sample = body.get("sample") is True
    messages = [{"role": "user", "content": "Reply with one word: what is the capital of Korea?" if sample else "ping"}]
    try:
        r, cost, info = budget.call(
            s,
            project_id,
            p,
            model,
            messages,
            64 if sample else 1,
            confirmed,
            transport=svc.TRANSPORT,
            stage="smoke",
        )
    except llm.LLMError as e:
        if e.code == "LLM_OUTPUT_TRUNCATED" and e.tokens is not None:
            # 추론하는 모델은 1토큰 안에 답을 내지 못한다. 요청을 받고 사용량까지 알려 줬으므로 연결은 된 것이다.
            return {
                "data": {
                    "ok": True,
                    "message": "연결됐어요 — 짧은 한도라 답은 받지 못했어요",
                    "tokens_in": e.tokens[0],
                    "tokens_out": e.tokens[1],
                    "cost": None,
                }
            }
        return {"data": {"ok": False, "code": e.code, "message": e.message}}
    return {
        "data": {
            "ok": True,
            "message": "연결됐어요",
            "tokens_in": r.tokens_in,
            "tokens_out": r.tokens_out,
            "cost": cost,
            "sample": r.text[:200] if sample else None,
            "request_id": r.meta.get("request_id"),
            "reservation_id": info.get("reservation_id"),
        }
    }


@router.post("/providers/{provider_id}:models")
def provider_models(provider_id: str, s: DB) -> dict[str, Any]:
    """제공자가 지금 주는 모델 ID를 쓰려는 이름과 견준다. 토큰은 쓰지 않지만 외부 접속이라 차단 설정을 따른다."""
    p = budget.provider(s, provider_id)
    if get_section(s, "security").get("external_transfer", "block") == "block":
        raise DomainError(
            "EXTERNAL_BLOCKED",
            "외부 전송이 차단돼 있어요 — 앱 설정 > 보안에서 '실행할 때마다 묻기'로 바꿔야 외부 API를 쓸 수 있어요",
            status_code=403,
            stage="generate",
        )
    try:
        ids = llm.list_models(llm.ProviderConfig(p.kind, p.base_url, "", p.api_key_env), transport=svc.TRANSPORT)
    except llm.LLMError as e:
        return {"data": {"ok": False, "code": e.code, "message": e.message}}

    def plain(name: str) -> str:
        return name.lower().replace("_", ".")

    expected = [
        {"id": want, "found": want in ids, "similar": [x for x in ids if x != want and plain(x) == plain(want)]}
        for want in (NEBIUS_MODELS if p.base_url == NEBIUS_BASE_URL else ())
    ]
    return {"data": {"ok": True, "models": ids, "expected": expected}}


@router.post("/projects/{pid}/visual-search")
def search_visual(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": visual_search.search(s, _fs(fs), pid, body)}


@router.post("/projects/{pid}/visual-search:answer")
def answer_visual(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": visual_search.answer_page(s, _fs(fs), pid, body)}
