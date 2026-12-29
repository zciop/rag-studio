"""/api/v1/integrations·agent: 외부 모델·호스트 연결 진단, 에이전트 실행, 호스트 설정·과업 실행.

v6 C02·C04·F03·F05·F06·F10.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..application import agent_hosts as hosts
from ..application import agent_service, budget, exports
from ..application.settings_service import get_section
from ..domain.providers import ProvidersSettings
from ..errors import DomainError
from ..runtime import llm
from ..storage.files import FileStore, LocalFileStore
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["integrations"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def _host(exc: hosts.HostError) -> DomainError:
    return DomainError(exc.code, str(exc), status_code=404 if exc.code == "HOST_UNKNOWN" else 422)


def _local(fs: FileStore | None) -> LocalFileStore:
    if not isinstance(fs, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "호스트 연결은 로컬 모드에서만 할 수 있어요", status_code=409)
    return fs


def _package(s: Session, fs: FileStore | None, pid: str, body: dict[str, Any]) -> Path:
    x = exports.get_export(s, pid, str(body.get("export_id", "")))
    if x.status not in ("built", "verified", "verify_failed"):
        raise DomainError("EXPORT_NOT_READY", "내보내기를 다 만든 뒤 연결하세요", status_code=409)
    return exports.package_dir(_local(fs), x)


@router.get("/integrations/status")
def status(s: DB) -> dict[str, Any]:
    """호스트(Claude·Codex) 설치, Deep Agents 패키지, 모델 제공자 키 준비 상태.

    '연결됨'은 실제 과업 기록으로만 말한다.
    """
    items = [p.model_dump() for p in ProvidersSettings.model_validate(get_section(s, "providers")).items]
    return {
        "data": {
            "hosts": [hosts.detect(h) for h in hosts.HOSTS],
            "deep_agents": hosts.deep_agents(),
            "providers": hosts.providers(items),
        }
    }


@router.post("/integrations/providers/{provider_id}:test")
def test_provider(provider_id: str, s: DB) -> dict[str, Any]:
    """토큰을 쓰지 않는 연결 확인(모델 목록). 질문·문서는 보내지 않는다."""
    p = budget.provider(s, provider_id)
    cfg = llm.ProviderConfig(kind=p.kind, base_url=p.base_url, model="", api_key_env=p.api_key_env, timeout=15.0)
    try:
        if p.kind == "ollama":
            models = llm.installed_ollama_models(p.base_url)
        elif p.kind == "openai_compat":
            models = llm.list_models(cfg)
        else:
            return {"data": {"provider_id": provider_id, "state": "CHECK_UNSUPPORTED", "models": []}}
    except llm.LLMError as exc:
        state = {"API_KEY_MISSING": "KEY_MISSING", "LLM_AUTH": "AUTH_FAILED", "LLM_TIMEOUT": "TIMEOUT"}.get(
            exc.code, "UNREACHABLE"
        )
        return {
            "data": {"provider_id": provider_id, "state": state, "code": exc.code, "message": str(exc), "models": []}
        }
    return {"data": {"provider_id": provider_id, "state": "REACHABLE", "models": models[:200]}}


@router.post("/projects/{pid}/agent:run")
def agent_run(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """내장 에이전트 실행기(계획·하위 에이전트·메모)로 답한다. 유료 모델은 비용 확인 없이는 보내기 전에 막힌다."""
    if fs is None:
        raise DomainError("LOCAL_ONLY", "파일 저장소가 필요해요", status_code=409)
    return {"data": agent_service.run(s, fs, pid, body)}


@router.post("/projects/{pid}/agent:compare")
def agent_compare(pid: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """같은 문항·같은 한도로 두 조건을 돌려 인수 기록을 만든다(C04: 단일 대 특화, C02: 고정 검색 대 에이전트)."""
    if fs is None:
        raise DomainError("LOCAL_ONLY", "파일 저장소가 필요해요", status_code=409)
    return {"data": agent_service.compare(s, fs, pid, body)}


@router.post("/projects/{pid}/integrations/hosts/{host}:check")
def host_check(pid: str, host: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    try:
        return {"data": hosts.compatibility(host, _package(s, fs, pid, body))}
    except hosts.HostError as exc:
        raise _host(exc) from exc


@router.post("/projects/{pid}/integrations/hosts/{host}:config")
def host_config(pid: str, host: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    try:
        return {"data": hosts.config_for(host, _package(s, fs, pid, body))}
    except hosts.HostError as exc:
        raise _host(exc) from exc


@router.post("/projects/{pid}/integrations/hosts/{host}:connect")
def host_connect(pid: str, host: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """사용자가 고른 폴더(target)에 MCP 설정과 Skill을 둔다. 전역 설정은 건드리지 않는다."""
    target = body.get("target")
    if not isinstance(target, str) or not Path(target).is_absolute():
        raise DomainError("VALIDATION_ERROR", "target에 연결할 폴더의 전체 경로를 적어 주세요", status_code=422)
    try:
        return {"data": hosts.connect(host, _package(s, fs, pid, body), Path(target))}
    except hosts.HostError as exc:
        raise _host(exc) from exc


@router.post("/projects/{pid}/integrations/hosts/{host}:run")
def host_run(pid: str, host: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    """호스트로 과업을 돌린다. confirm_host_run이 없으면 실행할 명령만 보여 준다(사용자 계정 요금이 들 수 있음)."""
    tasks = body.get("tasks")
    cfg = body.get("mcp_config")
    try:
        return {
            "data": hosts.run_tasks(
                host,
                _package(s, fs, pid, body),
                tasks if isinstance(tasks, list) else [],
                allow_host_run=body.get("confirm_host_run") is True,
                mcp_config=Path(cfg) if isinstance(cfg, str) and cfg else None,
            )
        }
    except hosts.HostError as exc:
        raise _host(exc) from exc
