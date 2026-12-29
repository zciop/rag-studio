"""외부 모델 전송 승인(P4-08): 가리기 → 미리보기 → 승인 → 한 번 전송 → 기록.

budget.call 앞에 서는 관문이다. 비용 원장과 한도 계산은 budget.py를 그대로 쓴다.

- 승인은 제공자·모델·가린 본문·출력 한도의 지문에 묶인다. 하나라도 다르면 보내지 않는다.
- 승인 하나는 한 번만 쓴다. 두 창에서 함께 눌러도 한쪽만 보낸다.
- 취소는 다음 요청을 막는다. 이미 떠난 요청은 되돌릴 수 없으므로 답을 버리고 보냈다고 기록한다.
- 앱이 꺼져 결과를 모르는 전송은 다시 보내지 않는다. 새로 승인해야 한다.
- 본문은 저장하지도 로그에 남기지도 않는다.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import time
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from ..adapters.redact import merge, redact
from ..domain.providers import Provider, ProvidersSettings
from ..domain.transfer import ApproveInput, Purpose, fail
from ..errors import DomainError, NotFoundError
from ..runtime import llm
from ..storage.db import BudgetReservation, Database
from ..storage.models_data import Document
from ..storage.models_transfer import TransferApproval, TransferEvent
from . import budget
from .projects import get_project
from .settings_service import get_section

TTL = timedelta(minutes=15)
OPEN = ("pending", "approved")
# 예약은 풀렸고 요청이 제공자에 닿지 않은 실패. 그 밖의 거절(401·429 등)은 과금은 없어도 자료는 나간 것이다.
NOT_REACHED = frozenset({"LLM_UNREACHABLE", "LLM_TIMEOUT", "API_KEY_MISSING"})
INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ---------------------------------------------------------------- 가리기


def mask_text(text: str) -> tuple[str, dict[str, int]]:
    """비밀값과 개인정보를 가린다. 전각 숫자나 보이지 않는 글자를 끼운 값은 펴서 다시 찾는다."""
    out, counts = redact(text)
    plain = INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    if plain != text:
        again, found = redact(plain)
        if sum(found.values()) > sum(counts.values()):
            return again, found
    return out, counts


def mask_messages(messages: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    """(가린 메시지, 종류별 개수, 그림 수). 검사할 수 없는 형식은 보내지 않는다."""
    out: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    images = 0
    for m in messages:
        if set(m) != {"role", "content"} or m["role"] not in ("system", "user", "assistant"):
            raise fail("TRANSFER_PAYLOAD")
        content = m["content"]
        if isinstance(content, str):
            content, found = mask_text(content)
            merge(counts, found)
        elif isinstance(content, list):
            parts: list[dict[str, Any]] = []
            for part in content:
                if not isinstance(part, dict):
                    raise fail("TRANSFER_PAYLOAD")
                if set(part) == {"type", "text"} and part["type"] == "text" and isinstance(part["text"], str):
                    text, found = mask_text(part["text"])
                    merge(counts, found)
                    parts.append({"type": "text", "text": text})
                    continue
                url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else None
                if set(part) != {"type", "image_url"} or not str(url).startswith("data:image/"):
                    raise fail("TRANSFER_PAYLOAD")
                images += 1
                parts.append(part)
            content = parts
        else:
            raise fail("TRANSFER_PAYLOAD")
        out.append({"role": m["role"], "content": content})
    return out, counts, images


def fingerprint(p: Provider, model: str, messages: Sequence[Mapping[str, Any]], max_tokens: int, **extra: Any) -> str:
    raw = json.dumps(
        [p.model_dump(mode="json"), model, list(messages), max_tokens, extra], ensure_ascii=False, sort_keys=True
    )
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------- 저장


@contextmanager
def _ledger(s: Session) -> Iterator[Session]:
    """호출자의 거래와 따로 저장한다. 호출자가 되돌려도 승인·전송 기록은 남는다."""
    bind = s.get_bind()
    if not isinstance(bind, Engine):
        raise DomainError("BUDGET_STORAGE", "독립 예산 원장에 연결할 수 없어요", status_code=503)
    with Session(bind, expire_on_commit=False) as own, own.begin():
        yield own


@contextmanager
def _locked(s: Session, pid: str, tid: str) -> Iterator[tuple[Session, TransferApproval]]:
    """첫 SQL이 UPDATE라 SQLite는 쓰기 잠금, Postgres는 행 잠금을 잡는다. 다른 프로젝트의 ID는 404다."""
    with _ledger(s) as own:
        mine = (TransferApproval.id == tid, TransferApproval.project_id == pid)
        own.execute(update(TransferApproval).where(*mine).values(attempts=TransferApproval.attempts))
        row = own.scalar(select(TransferApproval).where(*mine))
        if row is None:
            raise NotFoundError("전송")
        if row.status in OPEN and _aware(row.expires_at) <= _now():
            _end(own, row, "expired")
        yield own, row


def _event(own: Session, row: TransferApproval, kind: str, **detail: Any) -> None:
    own.add(TransferEvent(project_id=row.project_id, transfer_id=row.id, kind=kind, detail=detail))


def _end(own: Session, row: TransferApproval, status: str, error: str | None = None) -> None:
    row.status, row.error_code, row.ended_at = status, error, _now()
    _event(own, row, status, code=error, sent=row.sent, attempts=row.attempts)


def _state_error(status: str) -> str:
    return {
        "pending": "TRANSFER_NOT_APPROVED",
        "expired": "TRANSFER_EXPIRED",
        "cancelled": "TRANSFER_CANCELLED",
    }.get(status, "TRANSFER_USED")


# ---------------------------------------------------------------- 미리보기


def local_options(s: Session, purpose: str) -> list[dict[str, Any]]:
    """밖으로 보내지 않는 방법. ready=None은 설치 여부를 확인하지 않았다는 뜻이다."""
    items = ProvidersSettings.model_validate(get_section(s, "providers")).items
    ollama = any(p.kind == "ollama" and p.enabled for p in items)
    out: list[dict[str, Any]] = [{"id": "ollama", "ready": None if ollama else False}]
    if purpose == "answer":
        out.insert(0, {"id": "extractive", "ready": True})
    return out


def prepare(
    s: Session,
    pid: str,
    p: Provider,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int,
    *,
    purpose: Purpose,
    documents: Sequence[Mapping[str, Any]] = (),
    retry_of: str | None = None,
    extra_input_tokens: int = 0,
    **options: Any,
) -> dict[str, Any]:
    """보내기 전에 보여 줄 것을 만들고 승인 대기로 저장한다. 네트워크 호출은 하지 않는다.

    documents는 [{document_id, pages}]다. 전송 차단·한도·단가 검사에 걸리면 대기 기록도 만들지 않는다.
    """
    get_project(s, pid)
    masked, counts, images = mask_messages(messages)
    ids = {str(d["document_id"]) for d in documents}
    names = {d.id: d.name for d in s.scalars(select(Document).where(Document.project_id == pid, Document.id.in_(ids)))}
    if set(names) != ids:
        raise NotFoundError("문서")
    text = "\n".join(llm.message_text(m["content"]) for m in masked)
    info = budget.gate(s, pid, p, model, text, max_tokens, True, extra_input_tokens=extra_input_tokens)
    price = budget.price_of(s, p, model)
    if not info["paid"] or price is None:
        raise ValueError("외부 제공자만 승인을 받아요")
    estimate = info["tokens_in_est"] / 1000 * price.input_per_1k + max_tokens / 1000 * price.output_per_1k
    sha = fingerprint(p, model, masked, max_tokens, purpose=purpose, **options)
    manifest = {
        "documents": [
            {"document_id": str(d["document_id"]), "pages": sorted({int(x) for x in d.get("pages") or []})}
            for d in documents
        ],
        "chars": len(text),
        "messages": len(masked),
        "images": images,
        "masked": counts,
        "tokens_in_est": info["tokens_in_est"],
        "tokens_out_max": max_tokens,
    }
    if retry_of is not None:
        with _locked(s, pid, retry_of) as (_, old):
            ended = old.status
        if ended in (*OPEN, "running", "succeeded"):
            raise fail("TRANSFER_NOT_RETRYABLE")
    with _ledger(s) as own:
        row = TransferApproval(
            id=f"trf_{uuid4().hex[:24]}",
            project_id=pid,
            status="pending",
            purpose=purpose,
            provider=p.model_dump(mode="json"),
            model=model,
            payload_sha256=sha,
            manifest=manifest,
            price=price.model_dump(mode="json"),
            estimate=estimate,
            cancel_requested=False,
            sent=False,
            attempts=0,
            retry_of=retry_of,
            created_at=_now(),
            expires_at=_now() + TTL,
        )
        own.add(row)
        _event(own, row, "previewed", masked=sum(counts.values()), images=images)
        out = to_out(own, row)
    # 가린 본문과 문서 이름은 이 응답에만 있다. 저장하지 않는다.
    return {
        **out,
        "remaining": info["remaining"],
        "document_names": names,
        "preview": [{"role": m["role"], "text": llm.message_text(m["content"])} for m in masked],
        "local_options": local_options(s, purpose),
    }


def to_out(s: Session, row: TransferApproval) -> dict[str, Any]:
    held = s.get(BudgetReservation, row.reservation_id) if row.reservation_id else None
    return {
        "id": row.id,
        "project_id": row.project_id,
        "status": row.status,
        "purpose": row.purpose,
        "provider_id": row.provider["id"],
        "endpoint": urlsplit(row.provider["base_url"]).hostname,
        "model": row.model,
        "payload_sha256": row.payload_sha256,
        "manifest": row.manifest,
        # 화면에 보인 금액을 그대로 한도로 넣어도 모자라지 않게 올림한다
        "cost_max": math.ceil(row.estimate * 100) / 100,
        "price_updated_at": row.price.get("updated_at"),
        "budget_cap": row.budget_cap,
        "cancel_requested": row.cancel_requested,
        "sent": row.sent,
        "attempts": row.attempts,
        "cost": held.actual_cost if held is not None else None,
        "error_code": row.error_code,
        "retry_of": row.retry_of,
        "recovery": _recovery(row, held),
        "created_at": _aware(row.created_at),
        "expires_at": _aware(row.expires_at),
        "ended_at": _aware(row.ended_at) if row.ended_at else None,
    }


def _recovery(row: TransferApproval, held: BudgetReservation | None) -> dict[str, str] | None:
    """실패 뒤에 할 수 있는 일. 자동으로 다시 보내는 길은 없다."""
    if row.status not in ("failed", "cancelled", "expired", "interrupted", "unknown"):
        return None
    billing_open = held is not None and held.state in ("reserved", "unknown")
    return {
        "stage": "before_send" if row.sent is False else "after_send",
        "next": "reconcile_first" if billing_open else "approve_again",
    }


# ---------------------------------------------------------------- 승인·취소


def approve(s: Session, pid: str, tid: str, body: ApproveInput) -> dict[str, Any]:
    get_project(s, pid)
    if body.agree is not True:
        raise fail("TRANSFER_NOT_AGREED")
    code: str | None = None
    with _locked(s, pid, tid) as (own, row):
        if row.status != "pending":
            code = _state_error(row.status) if row.status != "approved" else "TRANSFER_USED"
        elif row.payload_sha256 != body.payload_sha256:
            code = "TRANSFER_CHANGED"
        elif row.manifest["images"] and not body.allow_images:
            code = "TRANSFER_IMAGES"
        elif body.budget_cap < row.estimate:
            code = "TRANSFER_CAP_LOW"
        elif body.budget_cap > budget.remaining_budget(own, pid):
            code = "TRANSFER_CAP_HIGH"
        else:
            row.status, row.budget_cap = "approved", body.budget_cap
            _event(own, row, "approved", budget_cap=body.budget_cap, images=body.allow_images)
        out = to_out(own, row)
    if code:
        raise fail(code)
    return out


def cancel(s: Session, pid: str, tid: str) -> dict[str, Any]:
    """보내기 전이면 전송 0회로 끝난다. 이미 보내는 중이면 다시 보내지 않게 하고 답을 버린다."""
    get_project(s, pid)
    used = False
    with _locked(s, pid, tid) as (own, row):
        if row.status in OPEN:
            _end(own, row, "cancelled")
        elif row.status == "running":
            if not row.cancel_requested:
                row.cancel_requested = True
                _event(own, row, "cancel_requested")
        else:
            used = row.status not in ("cancelled", "expired")
        out = to_out(own, row)
    if used:
        raise fail("TRANSFER_USED")
    return out


# ---------------------------------------------------------------- 전송


def call(
    s: Session,
    pid: str,
    p: Provider,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int,
    *,
    transfer_id: str | None,
    purpose: Purpose,
    documents: Sequence[Mapping[str, Any]] = (),
    temperature: float = 0.0,
    response_format: dict[str, Any] | None = None,
    extra_body: Mapping[str, Any] | None = None,
    extra_input_tokens: int = 0,
    retries: int = 0,
    deadline: float | None = None,
    **kwargs: Any,
) -> tuple[llm.LLMReply, float | None, dict[str, Any]]:
    """budget.call 대신 부른다. 로컬 제공자는 그대로 지나가고, 외부 제공자는 승인 번호가 있어야 보낸다.

    승인 번호가 없으면 보내지 않고 TRANSFER_APPROVAL_REQUIRED와 미리보기를 돌려준다.
    비용 확인 값(confirm_cost)만으로는 보내지 않는다.
    """
    options: dict[str, Any] = {
        "temperature": temperature,
        "response_format": response_format,
        "extra_body": dict(extra_body) if extra_body else None,
    }
    shared: dict[str, Any] = {**options, "extra_input_tokens": extra_input_tokens, "deadline": deadline, **kwargs}
    if not p.paid:
        return budget.call(s, pid, p, model, messages, max_tokens, False, retries=retries, stage=purpose, **shared)
    if transfer_id is None:
        shown = prepare(
            s,
            pid,
            p,
            model,
            messages,
            max_tokens,
            purpose=purpose,
            documents=documents,
            extra_input_tokens=extra_input_tokens,
            **options,
        )
        raise fail("TRANSFER_APPROVAL_REQUIRED", transfer=json.loads(json.dumps(shown, default=str)))
    masked, _, _ = mask_messages(messages)
    cap, price = _claim(s, pid, transfer_id, p, fingerprint(p, model, masked, max_tokens, purpose=purpose, **options))
    for attempt in range(retries + 1):
        rid = _start_attempt(s, pid, transfer_id)
        try:
            result = budget.call(
                s,
                pid,
                p,
                model,
                masked,
                max_tokens,
                True,
                reservation_id=rid,
                reservation_limit=cap,
                approved_price=price,
                stage=purpose,
                **shared,
            )
        except (llm.LLMError, DomainError) as exc:
            wait = _wait(exc, attempt, deadline) if attempt < retries else None
            if wait is None:
                _finish(s, pid, transfer_id, exc.code)
                raise
            _finish(s, pid, transfer_id, exc.code, again=True)
            budget.SLEEP(wait)
        except Exception:
            _finish(s, pid, transfer_id, "UNEXPECTED")
            raise
        else:
            if _finish(s, pid, transfer_id, None) == "cancelled":
                raise fail("TRANSFER_CANCELLED")
            return result
    raise AssertionError("unreachable")


def _wait(exc: Exception, attempt: int, deadline: float | None) -> float | None:
    """제공자가 생성 전에 거절한 429·529만 기다렸다 다시 보낸다. budget.call과 같은 규칙이다."""
    if not isinstance(exc, llm.LLMError) or not exc.rejected or exc.code not in budget.RETRY_CODES:
        return None
    wait = exc.retry_after if exc.retry_after is not None else 2.0 * 4**attempt + random.random()
    late = deadline is not None and time.monotonic() + wait >= deadline
    return None if wait > budget.MAX_BACKOFF_S or late else wait


def _claim(s: Session, pid: str, tid: str, p: Provider, sha: str) -> tuple[float, dict[str, Any]]:
    """승인을 한 번만 가져간다."""
    get_project(s, pid)
    code: str | None = None
    with _locked(s, pid, tid) as (own, row):
        if row.status != "approved":
            code = _state_error(row.status)
        elif row.provider != p.model_dump(mode="json"):
            code = "TRANSFER_PROVIDER_CHANGED"
        elif row.payload_sha256 != sha:
            code = "TRANSFER_CHANGED"
        else:
            row.status = "running"
        if code:
            _event(own, row, "refused", code=code)
        cap, price = row.budget_cap, row.price
    if code:
        raise fail(code)
    assert cap is not None
    return cap, price


def _start_attempt(s: Session, pid: str, tid: str) -> str:
    """요청 직전 확인. 취소가 먼저 저장됐으면 보내지 않고 끝낸다."""
    rid = uuid4().hex
    with _locked(s, pid, tid) as (own, row):
        stop = row.cancel_requested or row.status != "running"
        if stop:
            if row.status == "running":
                _end(own, row, "cancelled")
        else:
            row.attempts += 1
            row.reservation_id = rid
            _event(own, row, "attempt", number=row.attempts)
    if stop:
        raise fail("TRANSFER_CANCELLED")
    return rid


def _sent(held: BudgetReservation | None, error: str | None) -> bool | None:
    if held is None:
        return False  # 예약 전에 막혔다
    if held.state == "released":
        return error not in NOT_REACHED
    return True if held.state == "settled" else None


def _finish(s: Session, pid: str, tid: str, error: str | None, *, again: bool = False) -> str:
    with _locked(s, pid, tid) as (own, row):
        held = own.get(BudgetReservation, row.reservation_id) if row.reservation_id else None
        # 답을 받았으면 과금액을 몰라도 자료는 나갔다. 앞선 시도에서 나간 사실은 뒤의 실패로 지우지 않는다.
        row.sent = True if error is None or row.sent is True else _sent(held, error)
        if again:
            _event(own, row, "rejected", code=error, sent=row.sent)
        elif row.cancel_requested:
            _end(own, row, "cancelled", error)
        elif error is None:
            _end(own, row, "succeeded")
        elif held is not None and held.state in ("reserved", "unknown"):
            _end(own, row, "unknown", error)
        else:
            _end(own, row, "failed", error)
        return row.status


# ---------------------------------------------------------------- 복구·이력


def recover(db: Database) -> int:
    """시작할 때 부른다. 전송 중에 꺼진 기록을 정리한다. 다시 보내지 않는다."""
    with db.session() as s, _ledger(s) as own:
        own.execute(
            update(TransferApproval).where(TransferApproval.status == "running").values(status="running")
        )  # 쓰기 잠금
        rows = list(own.scalars(select(TransferApproval).where(TransferApproval.status == "running")))
        for row in rows:
            held = own.get(BudgetReservation, row.reservation_id) if row.reservation_id else None
            if row.sent is not True:
                row.sent = None if held is not None and held.state == "released" else _sent(held, None)
            open_bill = held is not None and held.state in ("reserved", "unknown")
            _end(own, row, "unknown" if open_bill else "interrupted", "APP_STOPPED")
        return len(rows)


def history(s: Session, pid: str, limit: int = 50) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(TransferApproval)
        .where(TransferApproval.project_id == pid)
        .order_by(TransferApproval.created_at.desc(), TransferApproval.id)
        .limit(limit)
    )
    return [to_out(s, r) for r in rows]


def get(s: Session, pid: str, tid: str) -> dict[str, Any]:
    get_project(s, pid)
    with _locked(s, pid, tid) as (own, row):
        out = to_out(own, row)
    events = s.scalars(
        select(TransferEvent)
        .where(TransferEvent.project_id == pid, TransferEvent.transfer_id == tid)
        .order_by(TransferEvent.id)
    )
    return {
        **out,
        "events": [{"kind": e.kind, "detail": e.detail, "created_at": _aware(e.created_at)} for e in events],
    }
