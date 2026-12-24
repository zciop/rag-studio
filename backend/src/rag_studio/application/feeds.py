"""외부 자료 동기화. 바깥은 읽기만 하고, 프로젝트에는 출처·시각·해시와 함께 새 리비전으로 들어온다.

- 같은 내용은 다시 저장하지 않는다. 바뀐 것만 새 리비전이 되고 이전 리비전은 그대로 남는다.
- 원본이 사라져도 문서를 지우지 않는다. '사라짐'으로 표시하고 사용자가 정한다.
- 목록을 끝까지 읽지 못했거나 권한이 거절되면 아무 문서도 바꾸지 않는다.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..adapters import connectors, parsers
from ..adapters.connectors import Connector, Content, Entry
from ..domain.feeds import ComposioFeed, FeedInput, FolderFeed, SyncInput, WebFeed
from ..errors import DomainError, NotFoundError
from ..storage.models_data import Document, DocumentRevision, Job, SourceChange, SourceFeed, SourceItem
from . import final_test, jobs, settings_service, sources
from .projects import get_project

log = logging.getLogger(__name__)
_FEED: TypeAdapter[Any] = TypeAdapter(FeedInput)
EXTERNAL = ("web", "tavily", "composio")  # 내 PC 밖으로 요청이 나가는 것
CREDITS = ("tavily", "composio")  # 크레딧이나 사용량을 쓸 수 있는 것
PERMISSION = ("CONNECTOR_PERMISSION", "CONNECTOR_DISCONNECTED", "EXTERNAL_AUTH", "FOLDER_BLOCKED", "FOLDER_PERMISSION")
# 이 항목만의 문제가 아니라 더 해도 같은 결과라 동기화를 멈춘다.
STOP = (*PERMISSION, "EXTERNAL_RATE_LIMIT", "EXTERNAL_CREDITS", "EXTERNAL_KEY", "EXTERNAL_BLOCKED")


def _error(code: str, message: str, status: int = 422) -> DomainError:
    return DomainError(code, message, status_code=status)


def get(s: Session, pid: str, fid: str) -> SourceFeed:
    row = s.get(SourceFeed, fid)
    if row is None or row.project_id != pid:
        raise NotFoundError("외부 자료 연결")
    return row


def _connector(s: Session, cfg: WebFeed | FolderFeed | ComposioFeed) -> Connector:
    security = settings_service.get_section(s, "security")
    if isinstance(cfg, FolderFeed):
        return connectors.Folder(cfg, security["folder_roots"])
    if security["external_transfer"] != "ask":
        raise _error("EXTERNAL_BLOCKED", "보안 설정에서 외부 전송이 차단돼 있어요")
    hosts = security["url_allowlist"]
    if isinstance(cfg, ComposioFeed):
        return connectors.Composio(cfg, hosts)
    return (connectors.Tavily if cfg.provider == "tavily" else connectors.Web)(cfg, hosts)


def create(s: Session, pid: str, cfg: WebFeed | FolderFeed | ComposioFeed) -> SourceFeed:
    get_project(s, pid)
    if s.info.get("remote"):
        raise _error("REMOTE_LOCAL_REQUIRED", "외부 자료 연결은 로컬에서만 만들어요", 409)
    if isinstance(cfg, FolderFeed):
        _connector(s, cfg)  # 허용한 폴더인지 저장하기 전에 확인한다
    if cfg.provider == "tavily" and not cfg.api_key_env:  # type: ignore[union-attr]
        raise _error("EXTERNAL_KEY", "Tavily 키를 넣은 환경 변수 이름이 필요해요")
    config = cfg.model_dump(mode="json")
    row = SourceFeed(
        id=jobs.new_id("feed"), project_id=pid, provider=cfg.provider, name=cfg.name, config=config, status="active"
    )
    s.add(row)
    s.flush()
    return row


def _busy(s: Session, feed: SourceFeed) -> Job | None:
    rows = s.scalars(
        select(Job).where(
            Job.project_id == feed.project_id, Job.kind == "feed.sync", Job.status.in_(("queued", "running"))
        )
    )
    return next((j for j in rows if j.params.get("feed_id") == feed.id), None)


def sync(s: Session, pid: str, fid: str, body: SyncInput) -> Job:
    """같은 연결은 한 번에 하나만 동기화한다."""
    final_test.lock(s)
    feed = get(s, pid, fid)
    if feed.status == "disconnected":
        raise _error("FEED_DISCONNECTED", "연결을 해제한 자료예요. 다시 연결한 뒤 동기화하세요", 409)
    if _busy(s, feed) is not None:
        raise _error("FEED_BUSY", "이미 동기화하고 있어요", 409)
    if feed.provider in EXTERNAL and not body.confirm_external:
        raise _error("EXTERNAL_CONFIRM", "외부 사이트로 요청을 보내는 데 동의하세요", 409)
    if feed.provider in CREDITS and not body.confirm_credits:
        raise _error("CREDITS_CONFIRM", "크레딧이나 사용량이 들 수 있다는 점을 확인하세요", 409)
    _connector(s, _FEED.validate_python(feed.config))
    return jobs.submit(s, pid, "feed.sync", {"feed_id": feed.id})


def disconnect(s: Session, pid: str, fid: str) -> SourceFeed:
    """앞으로 읽지 않는다. 이미 가져온 문서와 기록은 남긴다."""
    final_test.lock(s)
    feed = get(s, pid, fid)
    job = _busy(s, feed)
    if job is not None:
        jobs.cancel(s, job.id)
    feed.status = "disconnected"
    return feed


def connect(s: Session, pid: str, fid: str) -> SourceFeed:
    feed = get(s, pid, fid)
    feed.status = "active"
    return feed


# ---------------------------------------------------------------- 조회


def out(s: Session, feed: SourceFeed) -> dict[str, Any]:
    states = dict(
        s.execute(
            select(SourceItem.state, func.count()).where(SourceItem.feed_id == feed.id).group_by(SourceItem.state)
        ).all()
    )
    job = _busy(s, feed)
    return {
        "id": feed.id,
        "provider": feed.provider,
        "name": feed.name,
        "config": feed.config,
        "status": feed.status,
        "external": feed.provider in EXTERNAL,
        "uses_credits": feed.provider in CREDITS,
        "last_sync": feed.last_sync,
        "items": states,
        "job_id": job.id if job else None,
        "created_at": feed.created_at,
    }


def list_feeds(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(select(SourceFeed).where(SourceFeed.project_id == pid).order_by(SourceFeed.created_at))
    return [out(s, f) for f in rows]


def detail(s: Session, pid: str, fid: str) -> dict[str, Any]:
    feed = get(s, pid, fid)
    items = list(s.scalars(select(SourceItem).where(SourceItem.feed_id == fid).order_by(SourceItem.origin)))
    names = {i.id: i.origin for i in items}
    changes = s.scalars(
        select(SourceChange)
        .where(SourceChange.item_id.in_(select(SourceItem.id).where(SourceItem.feed_id == fid)))
        .order_by(SourceChange.created_at.desc(), SourceChange.id)
        .limit(100)
    )
    fields = ("id", "origin", "title", "version", "sha256", "document_id", "state", "error", "fetched_at", "changed_at")
    return {
        **out(s, feed),
        "entries": [{f: getattr(i, f) for f in fields} for i in items],
        "changes": [
            {
                "id": c.id,
                "origin": names.get(c.item_id),
                "kind": c.kind,
                "before_sha256": c.before_sha256,
                "after_sha256": c.after_sha256,
                "detail": c.detail,
                "created_at": c.created_at,
            }
            for c in changes
        ],
    }


def origins(s: Session, pid: str) -> dict[str, dict[str, Any]]:
    """문서 ID → 출처. 자료 화면에서 어디서 언제 가져왔는지 보여 준다."""
    rows = s.execute(
        select(SourceItem, SourceFeed)
        .join(SourceFeed, SourceItem.feed_id == SourceFeed.id)
        .where(SourceItem.project_id == pid, SourceItem.document_id.is_not(None))
        .order_by(SourceItem.id)
    )
    return {
        item.document_id: {
            "feed_id": feed.id,
            "provider": feed.provider,
            "origin": item.origin,
            "state": item.state,
            "fetched_at": item.fetched_at,
        }
        for item, feed in rows
        if item.document_id
    }


# ---------------------------------------------------------------- 동기화 작업


def _key(origin: str) -> str:
    return hashlib.sha256(origin.encode()).hexdigest()


def _change(s: Session, item: SourceItem, kind: str, before: str | None, detail: dict[str, Any] | None = None) -> None:
    s.add(
        SourceChange(
            id=jobs.new_id("chg"),
            project_id=item.project_id,
            item_id=item.id,
            kind=kind,
            before_sha256=before,
            after_sha256=item.sha256,
            detail=detail,
        )
    )


def _item(s: Session, feed: SourceFeed, entry: Entry) -> SourceItem:
    key = _key(entry.origin)
    row = s.scalars(select(SourceItem).where(SourceItem.feed_id == feed.id, SourceItem.key == key)).first()
    if row is None:
        row = SourceItem(
            id=jobs.new_id("item"),
            project_id=feed.project_id,
            feed_id=feed.id,
            key=key,
            origin=entry.origin[:2000],
            shared=False,
            state="error",
        )
        s.add(row)
        s.flush()
    return row


def _document(s: Session, item: SourceItem) -> Document | None:
    return s.get(Document, item.document_id) if item.document_id else None


def _free_name(s: Session, pid: str, item: SourceItem, name: str) -> str:
    """이 항목의 문서가 아닌 같은 이름의 문서를 덮어쓰지 않는다."""
    taken = s.scalar(
        select(Document.id).where(Document.project_id == pid, Document.name == name, Document.deleted_at.is_(None))
    )
    if taken is None:
        return name
    stem, _, ending = name.rpartition(".")
    return f"{stem}-{item.key[:8]}.{ending}"


def _current_sha(s: Session, doc: Document | None) -> str | None:
    if doc is None or doc.deleted_at is not None:
        return None
    rev = s.get(DocumentRevision, doc.current_revision_id or "")
    return rev.sha256 if rev else None


def _same_content(s: Session, pid: str, sha: str) -> Document | None:
    """지금 이 내용을 담고 있는 문서. 예전 리비전에만 있는 내용은 치지 않는다."""
    return s.scalars(
        select(Document)
        .join(DocumentRevision, Document.current_revision_id == DocumentRevision.id)
        .where(Document.project_id == pid, Document.deleted_at.is_(None), DocumentRevision.sha256 == sha)
        .order_by(Document.created_at, Document.id)
    ).first()


def _store(s: Session, files: Any, pid: str, item: SourceItem, content: Content) -> str:
    """결과: new·changed·reverted·returned·unchanged·duplicate.

    항목은 자기 문서에만 새 리비전을 올린다. 내용이 같아 남의 문서를 가리키던 항목은 달라지는 순간 자기 문서를 만든다.
    """
    sha, before, was = hashlib.sha256(content.data).hexdigest(), item.sha256, item.state
    doc = _document(s, item)
    if doc is not None and doc.deleted_at is not None:
        item.state = "removed"  # 읽는 동안 지워졌다
        return "removed"
    if doc is not None and before == sha and (not item.shared or _current_sha(s, doc) == sha):
        item.state = "current"
        if was == "missing":
            _change(s, item, "returned", before)
            return "returned"
        return "unchanged"
    try:
        kind = parsers.detect_kind(sources.safe_name(content.name), content.data)
    except parsers.ParseError as exc:
        raise _error(exc.code, exc.message) from exc
    own = doc if doc is not None and not item.shared else None
    item.changed_at = jobs.now()
    if own is None and (owner := _same_content(s, pid, sha)) is not None:
        item.sha256, item.document_id, item.shared, item.state = sha, owner.id, True, "current"
        _change(s, item, "new" if before is None else "changed", before, {"same_as": owner.id})
        return "duplicate"
    if own is not None:
        old = s.scalars(
            select(DocumentRevision)
            .where(DocumentRevision.document_id == own.id, DocumentRevision.sha256 == sha)
            .order_by(DocumentRevision.seq.desc())
        ).first()
        if old is not None:
            # 예전 내용으로 되돌아왔다. 이미 읽어 둔 그 리비전을 다시 현재로 쓴다.
            own.current_revision_id = old.id
            item.sha256, item.state = sha, "current"
            _change(s, item, "reverted", before, {"revision_id": old.id})
            return "reverted"
    name = own.name if own is not None else _free_name(s, pid, item, sources.safe_name(content.name))
    saved = sources.store(s, files, pid, name, kind, content.data, own)
    item.sha256, item.document_id, item.shared, item.state = sha, saved["document_id"], False, "current"
    outcome = "new" if before is None else "changed"
    _change(s, item, outcome, before, {"revision_id": saved["revision_id"]})
    return outcome


@jobs.handler("feed.sync")
def run(ctx: jobs.JobContext) -> None:
    pid, fid = ctx.project_id, ctx.params["feed_id"]
    started = jobs.now()
    counts: dict[str, int] = {}
    listed: set[str] = set()
    try:
        with ctx.db.session() as s:
            feed = get(s, pid, fid)
            if feed.status == "disconnected":
                raise jobs.Cancelled()
            source = _connector(s, _FEED.validate_python(feed.config))
        found = {_key(e.origin): e for e in source.entries()}
        listed = set(found)
        for key in ctx.items(list(found)):
            outcome = _one(ctx, fid, source, found[key])
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome == "error":
                ctx.item_failed()
        with ctx.db.session() as s:
            final_test.lock(s)
            gone = s.scalars(select(SourceItem).where(SourceItem.feed_id == fid, SourceItem.key.not_in(listed)))
            for item in gone:
                if item.state in ("current", "error") and item.sha256:
                    item.state = "missing"
                    _change(s, item, "missing", item.sha256)
                    counts["missing"] = counts.get("missing", 0) + 1
        _finish(ctx, fid, started, counts, None)
    except jobs.Cancelled:
        _finish(ctx, fid, started, counts, {"code": "CANCELLED", "message": "중간에 멈췄어요"})
        raise
    except DomainError as exc:
        _finish(ctx, fid, started, counts, {"code": exc.code, "message": exc.message})
        raise jobs.PolicyStopped(exc, completed=bool(counts)) from exc
    except Exception:
        _finish(ctx, fid, started, counts, {"code": "INTERNAL", "message": "동기화 중 문제가 생겨 멈췄어요"})
        raise


def _one(ctx: jobs.JobContext, fid: str, source: Connector, entry: Entry) -> str:
    pid = ctx.project_id
    with ctx.db.session() as s:
        final_test.lock(s)
        feed = get(s, pid, fid)
        if feed.status == "disconnected":
            raise jobs.Cancelled()
        item = _item(s, feed, entry)
        doc = _document(s, item)
        if doc is not None and doc.deleted_at is not None:
            item.state = "removed"  # 사용자가 지운 문서를 동기화가 되살리지 않는다
            return "removed"
        fresh = doc is not None and item.state == "current" and entry.version and item.version == entry.version
        if fresh and item.shared:
            fresh = _current_sha(s, doc) == item.sha256  # 가리키던 문서가 그 사이 바뀌었으면 다시 읽어 따로 담는다
        if fresh:
            item.fetched_at = jobs.now()
            return "unchanged"
    # 네트워크를 기다리는 동안에는 트랜잭션을 열어 두지 않는다.
    problem: DomainError | None = None
    content: Content | None = None
    try:
        content = source.read(entry)
        if len(content.data) > min(connectors.FILE_BYTES, parsers.MAX_BYTES):
            raise _error("FILE_TOO_LARGE", "20MB를 넘는 자료는 가져오지 않아요")
    except DomainError as exc:
        if exc.code in STOP:
            raise
        problem = exc
    except Exception as exc:  # 자료 하나 때문에 나머지 동기화가 멈추지 않게 한다
        log.warning("feed.read_failed type=%s", type(exc).__name__)
        problem = _error("ITEM_UNREADABLE", "이 자료를 읽는 중 문제가 생겼어요")
    with ctx.db.session() as s:
        final_test.lock(s)
        item = _item(s, get(s, pid, fid), entry)
        if content is not None:
            try:
                outcome = _store(s, ctx.files, pid, item, content)
                item.version, item.error, item.fetched_at = entry.version, None, jobs.now()
                item.title = (content.title or item.title or entry.name)[:300]
                return outcome
            except DomainError as exc:
                problem = exc
        assert problem is not None
        gone = problem.code == "PAGE_MISSING" and item.sha256 is not None
        state = "missing" if gone else "error"
        error = {"code": problem.code, "message": problem.message}
        if item.state != state or item.error != error:
            _change(s, item, state, item.sha256, error)
        item.state, item.error = state, error
        return state


def _unread(s: Session, pid: str, fid: str) -> list[str]:
    """이 연결의 문서 가운데 아직 읽지 않은 현재 리비전. 앞선 동기화가 중간에 꺼졌어도 빠뜨리지 않는다."""
    queued: set[str] = set()
    for job in s.scalars(
        select(Job).where(Job.project_id == pid, Job.kind == "ingest", Job.status.in_(("queued", "running")))
    ):
        queued |= set(job.params.get("revision_ids", []))
    rows = s.scalars(
        select(DocumentRevision.id)
        .join(Document, Document.current_revision_id == DocumentRevision.id)
        .join(SourceItem, SourceItem.document_id == Document.id)
        .where(SourceItem.feed_id == fid, DocumentRevision.parse_status == "pending", Document.deleted_at.is_(None))
        .order_by(DocumentRevision.id)
        .distinct()
    )
    return [r for r in rows if r not in queued]


def _finish(
    ctx: jobs.JobContext,
    fid: str,
    started: Any,
    counts: dict[str, int],
    error: dict[str, str] | None,
) -> None:
    """가져온 것까지는 읽기 작업을 접수하고 결과를 남긴다."""
    with ctx.db.session() as s:
        final_test.lock(s)
        feed = get(s, ctx.project_id, fid)
        waiting = _unread(s, ctx.project_id, fid)
        ingest = jobs.submit(s, ctx.project_id, "ingest", {"revision_ids": waiting}).id if waiting else None
        feed.last_sync = {
            "started_at": started.isoformat(),
            "ended_at": jobs.now().isoformat(),
            "counts": counts,
            "error": error,
            "job_id": ctx.job_id,
            "ingest_job_id": ingest,
        }
        if feed.status != "disconnected":
            feed.status = "permission" if error and error["code"] in PERMISSION else "active"
