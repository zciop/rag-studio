"""평가 하나의 실행 기록을 LangSmith 형식으로 내보낸다. Studio의 기록은 그대로 두는 선택 기능이다.

미리보기에서 본 내용의 해시를 보내기 요청에 다시 적어야 한다. 그 사이 내용이 달라지면 보내지 않는다.
https://docs.langchain.com/langsmith/trace-with-api 의 /runs/multipart 형식(2026-12-24 확인). 실제 전송은 미검증.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.connectors import api_key
from ..adapters.redact import merge, redact
from ..domain.review import TraceSendInput
from ..errors import DomainError
from ..runtime import external
from ..storage.models_data import RunRow
from . import consent, evaluations, settings_service

SPACE = uuid.UUID("6f0c7f3e-6b54-4b7c-9f0a-1b6f2f1a5d10")
HOSTS = {"us": "api.smith.langchain.com", "eu": "eu.api.smith.langchain.com"}
MAX_RUNS = 500
PART = 50  # 요청 하나에 담는 질문 수


def _error(code: str, message: str, status: int = 422) -> DomainError:
    return DomainError(code, message, status_code=status)


def _iso(at: datetime) -> str:
    return at.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _ordered(at: datetime, rid: str) -> str:
    return at.strftime("%Y%m%dT%H%M%S%f") + "Z" + rid


def _text(value: str | None, include: bool, hidden: dict[str, int]) -> str | None:
    if value is None or not include:
        return None
    out, counts = redact(value)
    merge(hidden, counts)
    return out


def _runs(row: RunRow, include_text: bool, hidden: dict[str, int]) -> list[dict[str, Any]]:
    """질문 하나 = 뿌리 하나와 단계별 자식. 프로젝트·문서·조각의 이름과 ID는 담지 않는다."""
    run = row.payload["run"]
    root = str(uuid.uuid5(SPACE, row.id))
    start = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
    total = timedelta(milliseconds=run.get("latency_ms") or 0)
    # 기록은 끝난 뒤에 저장되므로 시작 시각은 지연을 뺀 값이다.
    start -= total
    question, answer = _text(run["question"], include_text, hidden), _text(run.get("answer"), include_text, hidden)
    tokens = run.get("tokens") or {}
    error = (run.get("error") or {}).get("code")
    out: list[dict[str, Any]] = [
        {
            "id": root,
            "trace_id": root,
            "dotted_order": _ordered(start, root),
            "name": "rag-studio-question",
            "run_type": "chain",
            "start_time": _iso(start),
            "end_time": _iso(start + total),
            "inputs": {"question": question} if question is not None else {},
            "outputs": {"answer": answer, "status": run.get("answer_status")},
            "error": error,
            "extra": {"metadata": {k: tokens[k] for k in ("tokens_in", "tokens_out") if tokens.get(k) is not None}},
        }
    ]
    at = start
    for i, stage in enumerate(run.get("stages") or []):
        child = str(uuid.uuid5(SPACE, f"{row.id}:{i}"))
        end = at + timedelta(milliseconds=stage["latency_ms"])
        kind = "llm" if ":answer.llm" in stage["name"] else "retriever" if ":retrieve." in stage["name"] else "tool"
        out.append(
            {
                "id": child,
                "trace_id": root,
                "parent_run_id": root,
                "dotted_order": f"{_ordered(start, root)}.{_ordered(at, child)}",
                "name": stage["name"].split(":", 1)[-1],
                "run_type": kind,
                "start_time": _iso(at),
                "end_time": _iso(end),
                "inputs": {},
                "outputs": {"candidates": len(stage.get("candidates") or [])},
                "error": None,
            }
        )
        at = end
    return out


def _payload(s: Session, pid: str, eid: str, include_text: bool) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    ev = evaluations.get_evaluation(s, pid, eid)
    rows = list(
        s.scalars(
            select(RunRow)
            .where(RunRow.project_id == pid, RunRow.group_id == ev.id)
            .order_by(RunRow.created_at, RunRow.id)
        )
    )
    if not rows:
        raise _error("TRACE_EMPTY", "내보낼 실행 기록이 없어요", 409)
    if len(rows) > MAX_RUNS:
        raise _error("TRACE_SIZE", f"한 번에 {MAX_RUNS}문항까지 내보내요")
    hidden: dict[str, int] = {}
    return [r for row in rows for r in _runs(row, include_text, hidden)], hidden, len(rows)


def _digest(runs: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(runs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def preview(s: Session, pid: str, eid: str, include_text: bool) -> dict[str, Any]:
    runs, hidden, questions = _payload(s, pid, eid, include_text)
    return {
        "questions": questions,
        "runs": len(runs),
        "include_text": include_text,
        "hidden": hidden,
        "sample": [r for r in runs if "parent_run_id" not in r][:3],
        "sha256": _digest(runs),
        "destinations": HOSTS,
    }


def jsonl(s: Session, pid: str, eid: str, include_text: bool) -> str:
    """보내지 않고 파일로만 받는다."""
    runs, _, _ = _payload(s, pid, eid, include_text)
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in runs)


def _multipart(runs: list[dict[str, Any]]) -> tuple[bytes, str]:
    edge = secrets.token_hex(16)
    out = bytearray()
    for run in runs:
        main = {k: v for k, v in run.items() if k not in ("inputs", "outputs")}
        for name, value in (
            (f"post.{run['id']}", main),
            *((f"post.{run['id']}.{k}", run[k]) for k in ("inputs", "outputs")),
        ):
            data = json.dumps(value, ensure_ascii=False).encode()
            out += f'--{edge}\r\nContent-Disposition: form-data; name="{name}"\r\n'.encode()
            out += f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data + b"\r\n"
    out += f"--{edge}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={edge}"


def send(s: Session, pid: str, eid: str, body: TraceSendInput) -> dict[str, Any]:
    security = settings_service.get_section(s, "security")
    if security["external_transfer"] != "ask":
        raise _error("EXTERNAL_BLOCKED", "보안 설정에서 외부 전송이 차단돼 있어요")
    consent.require_external(s, pid)
    if not body.confirm_external:
        raise _error("EXTERNAL_CONFIRM", "미리보기 내용을 LangSmith로 보내는 데 동의하세요", 409)
    runs, hidden, questions = _payload(s, pid, eid, body.include_text)
    if _digest(runs) != body.preview_sha256:
        raise _error("PREVIEW_CHANGED", "미리보기를 본 뒤 내용이 달라졌어요. 다시 확인하세요", 409)
    host = HOSTS[body.region]
    url = f"https://{host}/runs/multipart"
    external.endpoint(url, security["url_allowlist"])
    key = api_key(body.api_key_env)
    runs[:] = [{**r, "session_name": body.session_name} for r in runs]
    roots = [r["id"] for r in runs if "parent_run_id" not in r]
    sent = 0
    for at in range(0, len(roots), PART):
        group = set(roots[at : at + PART])
        data, kind = _multipart([r for r in runs if r["trace_id"] in group])
        status, _, _ = external.send(
            url, [host], body=data, headers={"x-api-key": key, "Content-Type": kind}, timeout=30
        )
        if status in (401, 403):
            raise _error("EXTERNAL_AUTH", f"LangSmith가 키를 거절했어요. {sent}문항까지 보냈어요")
        if status == 429:
            raise _error("EXTERNAL_RATE_LIMIT", f"LangSmith 요청 한도예요. {sent}문항까지 보냈어요")
        if not 200 <= status < 300:
            raise _error("EXTERNAL_HTTP", f"LangSmith 응답 오류({status}). {sent}문항까지 보냈어요")
        sent += len(group)
    return {"sent": sent, "questions": questions, "hidden": hidden, "host": host}
