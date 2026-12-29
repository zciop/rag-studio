"""품질 이슈·청크·스냅샷(P02·P03).

- 품질 이슈: 파싱 직후 자동 생성(OCR 필요·파싱 오류·빈 문서·깨진 글자·같은 내용·유사 문서). 자동 삭제·병합은 하지 않고
  사용자가 해결 방법을 고른다(link / keep_separate / ignore).
- 청크: (리비전, 청킹 설정 hash)별로 한 번 계산해 저장.
- 스냅샷: 리비전 목록 + 청킹 설정의 불변 묶음. content_hash = 리비전 내용 sha256·청크 내용 해시·설정 hash로 계산해
  같은 입력이면 언제 만들어도 같은 값(재현성).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime.chunking import BlockSpan, ChunkConfig, chunk
from ..storage.files import FileStore, StorageError
from ..storage.models_data import Chunk, Document, DocumentRevision, Job, QualityIssue, Snapshot
from . import jobs, similarity
from .projects import get_project
from .sources import read_blocks, read_text

RESOLUTIONS = {"link", "keep_separate", "ignore"}


# ---------------------------------------------------------------- 품질 이슈


def _issue(
    s: Session, rev: DocumentRevision, kind: str, severity: str, message: str, data: dict[str, Any] | None = None
) -> None:
    s.add(
        QualityIssue(
            id=jobs.new_id("qi"),
            project_id=rev.project_id,
            document_id=rev.document_id,
            revision_id=rev.id,
            kind=kind,
            severity=severity,
            message=message,
            data=data,
        )
    )


def check_revision(s: Session, rev: DocumentRevision, text: str) -> None:
    """파싱 직후 호출. 이 리비전의 열린 이슈를 다시 계산한다."""
    s.execute(delete(QualityIssue).where(QualityIssue.revision_id == rev.id, QualityIssue.resolved_at.is_(None)))
    err = rev.parse_error or {}
    if rev.parse_status == "error":
        _issue(
            s, rev, "parse_error", "error", f"파싱하지 못했어요 — {err.get('message', '')}", {"code": err.get("code")}
        )
        return
    if err.get("code") == "OCR_NEEDED":
        pages = err.get("pages", [])
        _issue(
            s,
            rev,
            "ocr_needed",
            "warn",
            f"텍스트 층이 없는 쪽이 {len(pages)}개 있어요 — OCR로 다시 읽어야 검색할 수 있어요",
            {"pages": pages},
        )
    for warning in err.get("warnings", []):
        _issue(s, rev, "parse_warning", "warn", warning["message"], {"code": warning["code"]})
    if rev.parse_status == "parsed" and len(text.strip()) < 30:
        _issue(s, rev, "too_short", "warn", f"추출된 글자가 {len(text.strip())}자뿐이에요 — 원문을 확인하세요")
    bad = text.count("�")
    if bad:
        _issue(s, rev, "broken_chars", "warn", f"깨진 글자가 {bad}개 있어요 — 인코딩을 확인하세요", {"count": bad})
    if not text.strip():
        return
    rev.text_hash = similarity.text_hash(text)
    rev.minhash = similarity.minhash(text)
    others = s.execute(
        select(DocumentRevision, Document.name)
        .join(Document, Document.current_revision_id == DocumentRevision.id)
        .where(
            DocumentRevision.project_id == rev.project_id,
            DocumentRevision.document_id != rev.document_id,
            Document.deleted_at.is_(None),
            DocumentRevision.minhash.is_not(None),
        )
    ).all()
    for other, name in others:
        if other.text_hash == rev.text_hash:
            _issue(
                s,
                rev,
                "duplicate_text",
                "warn",
                f"‘{name}’와 내용이 같아요 — 대표 문서에 연결하거나 따로 둘 수 있어요",
                {"other_document_id": other.document_id, "jaccard": 1.0},
            )
            continue
        j = similarity.estimate_jaccard(rev.minhash or [], other.minhash or [])
        if j >= similarity.SIMILAR_THRESHOLD:
            _issue(
                s,
                rev,
                "similar_document",
                "warn",
                f"‘{name}’와 매우 비슷해요(유사도 {j:.2f}) — 개정본이면 같은 문서로, 다른 문서면 따로 두세요",
                {"other_document_id": other.document_id, "jaccard": round(j, 3)},
            )


def list_issues(s: Session, pid: str, status: str = "open") -> list[dict[str, Any]]:
    get_project(s, pid)
    q = (
        select(QualityIssue, Document.name)
        .join(Document, Document.id == QualityIssue.document_id)
        .where(QualityIssue.project_id == pid, Document.deleted_at.is_(None))
    )
    if status == "open":
        q = q.where(QualityIssue.resolved_at.is_(None))
    elif status == "resolved":
        q = q.where(QualityIssue.resolved_at.is_not(None))
    rows = s.execute(q.order_by(QualityIssue.created_at, QualityIssue.id)).all()
    return [
        {
            "id": i.id,
            "document_id": i.document_id,
            "document_name": n,
            "revision_id": i.revision_id,
            "kind": i.kind,
            "severity": i.severity,
            "message": i.message,
            "data": i.data,
            "resolution": i.resolution,
            "resolved_at": i.resolved_at,
        }
        for i, n in rows
    ]


def resolve_issue(s: Session, pid: str, issue_id: str, resolution: str) -> QualityIssue:
    if resolution not in RESOLUTIONS:
        raise DomainError("VALIDATION_ERROR", f"해결 방법은 {sorted(RESOLUTIONS)} 중 하나예요", status_code=422)
    i = s.get(QualityIssue, issue_id)
    if i is None or i.project_id != pid:
        raise NotFoundError("품질 이슈")
    if resolution == "link" and i.kind not in ("duplicate_text", "similar_document"):
        raise DomainError("VALIDATION_ERROR", "‘대표 문서에 연결’은 중복·유사 이슈에만 쓸 수 있어요", status_code=422)
    i.resolution, i.resolved_at = resolution, datetime.now(UTC)
    return i


# ---------------------------------------------------------------- 청크


def ensure_chunks(s: Session, files: FileStore, rev: DocumentRevision, cfg: ChunkConfig) -> int:
    h = cfg.hash()
    n = (
        s.scalar(select(func.count()).select_from(Chunk).where(Chunk.revision_id == rev.id, Chunk.config_hash == h))
        or 0
    )
    blocks = read_blocks(files, rev.project_id, rev.id)
    text = read_text(files, rev.project_id, rev.id)
    try:
        if len(text) != rev.char_count or len(blocks) != rev.block_count:
            raise ValueError("parsed artifact count")
        for block in blocks:
            loc = block["locator"]
            start, end = loc["char_start"], loc["char_end"]
            if (
                loc["document_id"] != rev.document_id
                or loc["revision_id"] != rev.id
                or loc.get("page") != block.get("page")
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start <= end <= len(text)
                or text[start:end] != block["text"]
            ):
                raise ValueError("block source span")
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DomainError(
            "SOURCE_INTEGRITY", "파싱 원문과 블록 위치가 달라요. 새 리비전을 만드세요", status_code=409
        ) from exc
    if n:
        rows = s.scalars(select(Chunk).where(Chunk.revision_id == rev.id, Chunk.config_hash == h))
        if any(
            not 0 <= c.char_start <= c.char_end <= len(text)
            or text[c.char_start : c.char_end] != c.text
            or hashlib.sha256(c.text.encode()).hexdigest() != c.content_hash
            for c in rows
        ):
            raise DomainError("SOURCE_INTEGRITY", "청크의 원문 위치가 달라요. 새 리비전을 만드세요", status_code=409)
        return n
    spans = [
        BlockSpan(b["locator"]["char_start"], b["locator"]["char_end"], b.get("page"), b.get("kind", "text"))
        for b in blocks
    ]
    document = s.get(Document, rev.document_id)
    name = document.name if document is not None else ""
    for c in chunk(text, spans, cfg):
        # 점수가 같은 조각은 ID 순서로 정렬될 수 있다. ID 앞을 문서 이름과 내용으로 정해 순위를 지킨다.
        order = hashlib.sha256(f"{c.content_hash}:{name}".encode()).hexdigest()[:12]
        s.add(
            Chunk(
                id=f"chk_{order}{c.seq:04x}{secrets.token_hex(4)}",
                project_id=rev.project_id,
                document_id=rev.document_id,
                revision_id=rev.id,
                config_hash=h,
                seq=c.seq,
                page=c.page,
                char_start=c.char_start,
                char_end=c.char_end,
                content_hash=c.content_hash,
                text=c.text,
            )
        )
    s.flush()
    return (
        s.scalar(select(func.count()).select_from(Chunk).where(Chunk.revision_id == rev.id, Chunk.config_hash == h))
        or 0
    )


def chunk_out(c: Chunk) -> dict[str, Any]:
    return {
        "id": c.id,
        "document_id": c.document_id,
        "revision_id": c.revision_id,
        "seq": c.seq,
        "page": c.page,
        "text": c.text,
        "content_hash": c.content_hash,
        "locator": {
            "document_id": c.document_id,
            "revision_id": c.revision_id,
            "page": c.page,
            "char_start": c.char_start,
            "char_end": c.char_end,
        },
    }


def list_chunks(
    s: Session,
    pid: str,
    *,
    snapshot_id: str | None = None,
    revision_id: str | None = None,
    page: int | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    get_project(s, pid)
    q = select(Chunk).where(Chunk.project_id == pid)
    if snapshot_id:
        snap = get_snapshot(s, pid, snapshot_id)
        q = q.where(Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash)
    if revision_id:  # 스냅샷과 함께 주면 그 스냅샷 안의 이 리비전만
        rev = s.get(DocumentRevision, revision_id)
        if rev is None or rev.project_id != pid:
            raise NotFoundError("리비전")
        q = q.where(Chunk.revision_id == revision_id)
    if page is not None:
        q = q.where(Chunk.page == page)
    total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = s.scalars(q.order_by(Chunk.revision_id, Chunk.config_hash, Chunk.seq).limit(limit).offset(offset))
    return {"total": total, "items": [chunk_out(c) for c in rows]}


# ---------------------------------------------------------------- 스냅샷


def snapshot_hash(entries: list[tuple[str, list[str]]], cfg_hash: str) -> str:
    payload = json.dumps({"v": 1, "cfg": cfg_hash, "revisions": sorted(entries)}, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def revision_provenance(
    source_sha: str,
    parser: str | None,
    options: dict[str, Any],
    text: str,
    blocks: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> str:
    """파일 복원 시 변경되는 내부 ID를 제외한 실제 원문/파싱/위치 지문."""
    payload = {
        "v": 1,
        "source": source_sha,
        "parser": parser,
        "options": options,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "blocks": [
            {
                "text": b["text"],
                "kind": b["kind"],
                "page": b.get("page"),
                "meta": b.get("meta"),
                "span": [b["locator"]["char_start"], b["locator"]["char_end"]],
            }
            for b in blocks
        ],
        "chunks": [{k: c[k] for k in ("seq", "page", "char_start", "char_end", "content_hash")} for c in chunks],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def provenance_hash(entries: list[str], cfg_hash: str) -> str:
    payload = json.dumps({"v": 1, "cfg": cfg_hash, "revisions": sorted(entries)}, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _revision_fingerprint(s: Session, files: FileStore, rev: DocumentRevision, cfg_hash: str) -> str:
    chunks = list(
        s.scalars(select(Chunk).where(Chunk.revision_id == rev.id, Chunk.config_hash == cfg_hash).order_by(Chunk.seq))
    )
    text = read_text(files, rev.project_id, rev.id)
    blocks = read_blocks(files, rev.project_id, rev.id)
    for c in chunks:
        if (
            not 0 <= c.char_start <= c.char_end <= len(text)
            or text[c.char_start : c.char_end] != c.text
            or hashlib.sha256(c.text.encode()).hexdigest() != c.content_hash
        ):
            raise ValueError("chunk source span")
    for block in blocks:
        loc = block["locator"]
        if (
            loc["document_id"] != rev.document_id
            or loc["revision_id"] != rev.id
            or loc.get("page") != block.get("page")
        ):
            raise ValueError("block scope")
    return revision_provenance(
        rev.sha256,
        rev.parser,
        rev.parse_options or {},
        text,
        blocks,
        [
            {
                "seq": c.seq,
                "page": c.page,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "content_hash": c.content_hash,
            }
            for c in chunks
        ],
    )


def verify_provenance(s: Session, files: FileStore, snap: Snapshot) -> None:
    """과거 스냅샷은 미검증으로 유지. 신규 스냅샷의 색인 생성 전 지문을 확인한다."""
    if snap.provenance_hash is None:
        return
    entries = []
    try:
        for rid in snap.revision_ids:
            rev = s.get(DocumentRevision, rid)
            if rev is None or rev.project_id != snap.project_id:
                raise ValueError("revision scope")
            entries.append(_revision_fingerprint(s, files, rev, snap.chunk_config_hash))
        if provenance_hash(entries, snap.chunk_config_hash) != snap.provenance_hash:
            raise ValueError("provenance mismatch")
    except (ValueError, KeyError, TypeError, AttributeError, OSError, StorageError) as exc:
        raise DomainError(
            "SOURCE_INTEGRITY", "스냅샷의 파싱 근거가 변경됐어요. 새 리비전을 만드세요", status_code=409
        ) from exc


def request_snapshot(
    s: Session,
    pid: str,
    chunk_config: dict[str, Any] | None,
    revision_ids: list[str] | None,
    *,
    experimental: bool = False,
) -> str:
    get_project(s, pid)
    try:
        cfg = ChunkConfig(**(chunk_config or {}))
    except (TypeError, ValueError) as e:
        raise DomainError("VALIDATION_ERROR", f"청킹 설정이 올바르지 않아요: {e}", status_code=422) from e
    if revision_ids is None:
        revision_ids = [
            str(r)
            for (r,) in s.execute(
                select(Document.current_revision_id).where(
                    Document.project_id == pid, Document.deleted_at.is_(None), Document.current_revision_id.is_not(None)
                )
            )
        ]
    if not revision_ids:
        raise DomainError("SNAPSHOT_EMPTY", "스냅샷에 넣을 자료가 없어요 — 먼저 자료를 추가하세요", status_code=422)
    for rid in revision_ids:
        r = s.get(DocumentRevision, rid)
        if r is None or r.project_id != pid:
            raise NotFoundError("리비전")
        if r.parse_status == "pending":
            raise DomainError(
                "SNAPSHOT_NOT_READY", "아직 처리 중인 자료가 있어요 — 처리가 끝난 뒤 만드세요", status_code=409
            )
    return jobs.submit(
        s,
        pid,
        "snapshot.create",
        {
            "revision_ids": sorted(set(revision_ids)),
            "chunk_config": json.loads(cfg.canonical()),
            "experimental": experimental,
        },
    ).id


@jobs.handler("snapshot.create")
def _create_snapshot(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="snapshot")
    cfg = ChunkConfig(**ctx.params["chunk_config"])
    included: list[str] = []
    excluded: list[dict[str, Any]] = []
    entries: list[tuple[str, list[str]]] = []
    provenance: list[str] = []
    total = 0
    for rid in ctx.items(ctx.params["revision_ids"]):
        with ctx.db.session() as s:
            rev = s.get(DocumentRevision, rid)
            if rev is None or rev.project_id != ctx.project_id:
                excluded.append({"revision_id": rid, "reason": "NOT_FOUND"})
                continue
            if rev.parse_status in ("error", "pending") or not rev.block_count:
                excluded.append(
                    {
                        "revision_id": rid,
                        "document_id": rev.document_id,
                        "reason": "PARSE_ERROR" if rev.parse_status == "error" else "NO_TEXT",
                    }
                )
                continue
            total += ensure_chunks(s, files, rev, cfg)
            hashes = list(
                s.scalars(
                    select(Chunk.content_hash)
                    .where(Chunk.revision_id == rid, Chunk.config_hash == cfg.hash())
                    .order_by(Chunk.seq)
                )
            )
            entries.append((rev.sha256, hashes))
            provenance.append(_revision_fingerprint(s, files, rev, cfg.hash()))
            included.append(rid)
    if not included:
        raise DomainError(
            "SNAPSHOT_EMPTY",
            "청크를 만들 수 있는 자료가 없어요 — 오류·OCR 필요 항목을 먼저 해결하세요",
            stage="snapshot",
            retryable=False,
        )
    with ctx.db.session() as s:
        seq = (s.scalar(select(func.max(Snapshot.seq)).where(Snapshot.project_id == ctx.project_id)) or 0) + 1
        s.add(
            Snapshot(
                id=jobs.new_id("snap"),
                project_id=ctx.project_id,
                seq=seq,
                revision_ids=sorted(included),
                chunk_config=json.loads(cfg.canonical()),
                chunk_config_hash=cfg.hash(),
                content_hash=snapshot_hash(entries, cfg.hash()),
                provenance_hash=provenance_hash(provenance, cfg.hash()),
                chunk_count=total,
                excluded=excluded,
                job_id=ctx.job_id,
            )
        )
    ctx.event("log", f"스냅샷 {seq} — 청크 {total}개, 제외 {len(excluded)}개")


def get_snapshot(s: Session, pid: str, sid: str) -> Snapshot:
    snap = s.get(Snapshot, sid)
    if snap is None or snap.project_id != pid:
        raise NotFoundError("스냅샷")
    return snap


def snapshot_out(sn: Snapshot) -> dict[str, Any]:
    return {
        "id": sn.id,
        "seq": sn.seq,
        "revision_ids": sn.revision_ids,
        "chunk_config": sn.chunk_config,
        "chunk_config_hash": sn.chunk_config_hash,
        "content_hash": sn.content_hash,
        "provenance_hash": sn.provenance_hash,
        "chunk_count": sn.chunk_count,
        "excluded": sn.excluded,
        "job_id": sn.job_id,
        "created_at": sn.created_at,
    }


def experimental_snapshot(s: Session, snap: Snapshot) -> bool:
    job = s.get(Job, snap.job_id) if snap.job_id else None
    return bool(job and job.params.get("experimental"))


def current_revisions(s: Session, pid: str) -> set[str]:
    """지금 프로젝트에 있고 읽을 수 있는 자료."""
    return set(
        s.scalars(
            select(DocumentRevision.id)
            .join(Document, Document.current_revision_id == DocumentRevision.id)
            .where(Document.project_id == pid, Document.deleted_at.is_(None), DocumentRevision.parse_status == "parsed")
        )
    )


def latest_regular(s: Session, pid: str) -> Snapshot | None:
    rows = s.scalars(select(Snapshot).where(Snapshot.project_id == pid).order_by(Snapshot.seq.desc()))
    return next((sn for sn in rows if not experimental_snapshot(s, sn)), None)


def list_snapshots(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = list(s.scalars(select(Snapshot).where(Snapshot.project_id == pid).order_by(Snapshot.seq.desc())))
    rows.sort(key=lambda sn: experimental_snapshot(s, sn))
    return [
        {
            **snapshot_out(x),
            "experimental": experimental_snapshot(s, x),
            "documents": [
                {"id": doc.id, "name": doc.name, "revision_id": rev.id}
                for rev, doc in s.execute(
                    select(DocumentRevision, Document)
                    .join(Document, Document.id == DocumentRevision.document_id)
                    .where(DocumentRevision.id.in_(x.revision_ids), Document.project_id == pid)
                )
            ],
        }
        for x in rows
    ]
