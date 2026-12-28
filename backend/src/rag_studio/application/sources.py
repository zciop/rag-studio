"""자료 수집·파싱(P02·P03). 업로드 → Document/Revision(sha256) → ingest Job → 파싱 결과 저장."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..adapters import parsers
from ..errors import DomainError, NotFoundError
from ..storage.db import utcnow
from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision, Job, SourceIntake, SourceItem
from . import final_test, jobs, vision_parse
from .projects import get_project


def safe_name(name: str) -> str:
    """경로 성분을 버리고 파일 이름만 남긴다(../ 조작 방지)."""
    base = re.split(r"[\\/]", name)[-1].strip()
    base = re.sub(r'[<>:"|?*\x00-\x1f]', "_", base)
    if not base or base in (".", ".."):
        raise DomainError("FILE_NAME_INVALID", "파일 이름이 올바르지 않아요", status_code=422)
    return base[:255]


def parsed_key(rev_id: str, what: str) -> str:
    return f"parsed/{rev_id}/{what}"


def upload(s: Session, files: FileStore, pid: str, filename: str, data: bytes) -> dict[str, Any]:
    """한 파일 업로드. 같은 내용(sha256)이 이미 있으면 저장하지 않고 duplicate로 알린다."""
    final_test.lock(s)
    get_project(s, pid)
    name = safe_name(filename)
    try:
        kind = parsers.detect_kind(name, data)
    except parsers.ParseError as e:
        return {"name": name, "status": "rejected", "error": {"code": e.code, "message": e.message}}
    sha = hashlib.sha256(data).hexdigest()
    dup = s.scalars(
        select(DocumentRevision)
        .where(DocumentRevision.project_id == pid, DocumentRevision.sha256 == sha)
        .order_by(DocumentRevision.seq.desc(), DocumentRevision.id)
    ).first()
    if dup is not None:
        doc = s.get(Document, dup.document_id)
        return {
            "name": name,
            "status": "duplicate",
            "document_id": dup.document_id,
            "revision_id": dup.id,
            "message": f"같은 내용의 파일이 이미 있어요 — ‘{doc.name if doc else dup.document_id}’",
        }
    doc = s.scalars(
        select(Document).where(Document.project_id == pid, Document.name == name, Document.deleted_at.is_(None))
    ).first()
    return store(s, files, pid, name, kind, data, doc)


def store(
    s: Session, files: FileStore, pid: str, name: str, kind: str, data: bytes, doc: Document | None
) -> dict[str, Any]:
    """검사를 마친 내용을 새 리비전으로 저장한다. doc이 없으면 새 문서를 만든다."""
    is_new_doc = doc is None
    kept = keep_shared(s, files, pid, doc) if doc is not None else None
    if doc is None:
        doc = Document(id=jobs.new_id("doc"), project_id=pid, name=name)
        s.add(doc)
        s.flush()
    seq = (s.scalar(select(func.max(DocumentRevision.seq)).where(DocumentRevision.document_id == doc.id)) or 0) + 1
    rev = DocumentRevision(
        id=jobs.new_id("rev"),
        project_id=pid,
        document_id=doc.id,
        seq=seq,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        kind=kind,
        storage_key="",
        parse_status="pending",
        parse_options={},
    )
    rev.storage_key = files.put(pid, f"sources/{doc.id}/{rev.id}.{kind}", data)
    s.add(rev)
    doc.current_revision_id = rev.id
    s.flush()
    return {
        "name": name,
        "status": "accepted",
        "document_id": doc.id,
        "revision_id": rev.id,
        "new_document": is_new_doc,
        "revision_seq": seq,
        "kept_revision_id": kept,  # 함께 가리키던 자료의 몫으로 따로 남긴 리비전. 이것도 읽어야 한다
    }


def free_name(s: Session, pid: str, name: str, tag: str) -> str:
    """같은 이름의 문서를 덮어쓰지 않는 이름."""
    names = set(s.scalars(select(Document.name).where(Document.project_id == pid, Document.deleted_at.is_(None))))
    stem, _, ending = name.rpartition(".")
    found, n = name, 0
    while found in names:
        n += 1
        found = f"{stem}-{tag[:8]}{'' if n == 1 else f'-{n}'}.{ending}"
    return found


def keep_shared(s: Session, files: FileStore, pid: str, doc: Document) -> str | None:
    """문서의 내용이 바뀌기 전에, 같은 내용이라 이 문서를 함께 가리키던 외부 자료의 몫을 따로 남긴다."""
    rev = s.get(DocumentRevision, doc.current_revision_id or "")
    if rev is None:
        return None
    items = list(
        s.scalars(
            select(SourceItem)
            .where(SourceItem.document_id == doc.id, SourceItem.shared.is_(True), SourceItem.sha256 == rev.sha256)
            .order_by(SourceItem.id)
        )
    )
    if not items:
        return None
    data = files.get(pid, rev.storage_key.split("/", 2)[2])
    stem = safe_name(items[0].origin.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0] or "document")
    name = free_name(s, pid, f"{stem}.{rev.kind}", items[0].key)
    copy = store(s, files, pid, name, rev.kind, data, None)
    for i, item in enumerate(items):
        item.document_id, item.shared = copy["document_id"], i > 0
    return str(copy["revision_id"])


def upload_many(s: Session, files: FileStore, pid: str, items: list[tuple[str, bytes]]) -> dict[str, Any]:
    if s.info.get("remote"):
        raise DomainError("REMOTE_LOCAL_REQUIRED", "자료는 로컬에서 파싱한 뒤 가져오세요", status_code=409)
    results = []
    for name, data in items:
        r = upload(s, files, pid, name, data)
        results.append(r)
        s.add(
            SourceIntake(
                id=jobs.new_id("in"),
                project_id=pid,
                name=r["name"][:400],
                status=r["status"],
                sha256=hashlib.sha256(data).hexdigest(),
                document_id=r.get("document_id"),
                error=r.get("error"),
                created_at=utcnow(),
            )
        )
        s.flush()
    accepted = [r["revision_id"] for r in results if r["status"] == "accepted"]
    accepted += [kept for r in results if (kept := r.pop("kept_revision_id", None))]
    job = jobs.submit(s, pid, "ingest", {"revision_ids": accepted}) if accepted else None
    return {"results": results, "job_id": job.id if job else None}


def vision_preview(s: Session, files: FileStore, pid: str, doc_id: str, options: dict[str, Any]) -> dict[str, Any]:
    """유료 비전 읽기를 누르기 전에 보여 줄 쪽 수·최대 비용·막는 이유. 외부 호출은 하지 않는다."""
    doc = get_document(s, pid, doc_id)
    rev = s.get(DocumentRevision, doc.current_revision_id or "")
    if rev is None:
        raise NotFoundError("리비전")
    data = files.get(pid, rev.storage_key.split("/", 2)[2])
    try:
        engine = {"ocr": True, "ocr_profile": vision_parse.PROFILE} if rev.kind == "pdf" else {}
        engine = engine or {"image_engine": vision_parse.PROFILE}
        merged = parse_options(rev, {**engine, "provider_id": "nebius", **options})
        merged["vision_refresh"] = options.get("vision_refresh") is True
        return vision_parse.preview(s, files, pid, rev.kind, data, merged)
    except parsers.ParseError as exc:
        raise DomainError(exc.code, exc.message, status_code=422) from exc


def parse_options(rev: DocumentRevision, options: dict[str, Any]) -> dict[str, Any]:
    """앞 리비전에서 이어받는 것까지 합친, 다음 읽기의 설정. 비용 미리보기와 실제 실행이 함께 쓴다."""
    allowed = {
        "csv_header",
        "xlsx_fill_formulas",
        "ocr",
        "ocr_profile",
        "image_psm",
        "image_engine",
        "provider_id",
        "confirm_cost",
        "pages",
        "pdf_layout",
        "vision_refresh",
        "vision_thinking",
    }
    # confirm_cost와 vision_refresh는 한 번의 유료 재파싱 승인이다 — 새 개정본으로 이어받지 않는다.
    # cell_reviews는 그 개정본에서 읽은 칸에만 맞는 승인이라 다시 읽으면 버린다.
    once = ("confirm_cost", "vision_refresh", "cell_reviews", "recover")
    carried = {k: v for k, v in (rev.parse_options or {}).items() if k not in once}
    # PDF 읽기 방식은 하나만 쓴다. 새로 고른 방식이 앞서 쓰던 방식을 대신한다.
    if options.get("pdf_layout"):
        carried = {k: v for k, v in carried.items() if k not in ("ocr", "ocr_profile")}
    elif options.get("pdf_layout") is False and options.get("ocr") is False:
        # 기본 방식으로 되돌리면 외부 파서 설정도 이어받지 않는다. 남기면 유료 경로로 다시 갈 수 있다.
        carried = {k: v for k, v in carried.items() if k not in ("ocr", "ocr_profile", "provider_id", "pages")}
    elif options.get("ocr"):
        carried.pop("pdf_layout", None)
    merged = {**carried, **{k: v for k, v in options.items() if k in allowed}}
    if not vision_parse.requested(merged):
        # Nemotron VL을 쓰지 않는 개정본에는 남은 VL 옵션을 끌고 가지 않는다.
        vision_only = ("provider_id", "confirm_cost", "pages", "vision_refresh", "vision_thinking")
        merged = {k: v for k, v in merged.items() if k not in vision_only}
    return merged


def reparse(s: Session, pid: str, doc_id: str, options: dict[str, Any]) -> str:
    doc, rev = idle(s, pid, doc_id)
    if s.info.get("remote") and (
        options.get("image_engine") in ("paddle", "paddle-contrast") or options.get("ocr_profile") == "ko-paddle"
    ):
        raise DomainError("LOCAL_ONLY", "PaddleOCR은 로컬 모드에서만 지원해요", status_code=409)
    return new_revision(s, pid, doc, rev, parse_options(rev, options))[1]


def idle(s: Session, pid: str, doc_id: str) -> tuple[Document, DocumentRevision]:
    """새 개정본을 만들 수 있는 문서와 지금 개정본. 읽는 중이면 막는다."""
    final_test.lock(s)
    doc = get_document(s, pid, doc_id)
    rev = s.get(DocumentRevision, doc.current_revision_id or "")
    if rev is None:
        raise NotFoundError("리비전")
    for j in s.scalars(
        select(Job).where(Job.project_id == pid, Job.kind == "ingest", Job.status.in_(("queued", "running")))
    ):
        if rev.id in j.params.get("revision_ids", []):
            raise DomainError("SOURCE_BUSY", "자료 처리 중이에요. 완료 또는 취소 후 다시 읽으세요", status_code=409)
    return doc, rev


def new_revision(
    s: Session, pid: str, doc: Document, rev: DocumentRevision, options: dict[str, Any]
) -> tuple[str, str]:
    """같은 원본으로 다음 개정본을 만들고 읽기 작업을 넣는다. (개정본 ID, 작업 ID)"""
    seq = (s.scalar(select(func.max(DocumentRevision.seq)).where(DocumentRevision.document_id == doc.id)) or 0) + 1
    new = DocumentRevision(
        id=jobs.new_id("rev"),
        project_id=pid,
        document_id=doc.id,
        seq=seq,
        sha256=rev.sha256,
        size=rev.size,
        kind=rev.kind,
        storage_key=rev.storage_key,
        parse_status="pending",
        parse_options=options,
    )
    s.add(new)
    doc.current_revision_id = new.id
    s.flush()
    return new.id, jobs.submit(s, pid, "ingest", {"revision_ids": [new.id], "reparse_of": rev.id}).id


def get_document(s: Session, pid: str, doc_id: str) -> Document:
    doc = s.get(Document, doc_id)
    if doc is None or doc.project_id != pid or doc.deleted_at is not None:
        raise NotFoundError("문서")
    return doc


def get_revision(s: Session, pid: str, doc_id: str, rev_id: str) -> DocumentRevision:
    rev = s.get(DocumentRevision, rev_id)
    if rev is None or rev.project_id != pid or rev.document_id != doc_id:
        raise NotFoundError("리비전")
    return rev


def document_count(s: Session, pid: str) -> int:
    return (
        s.scalar(
            select(func.count()).select_from(Document).where(Document.project_id == pid, Document.deleted_at.is_(None))
        )
        or 0
    )


def list_documents(s: Session, pid: str, status: str | None = None) -> list[dict[str, Any]]:
    get_project(s, pid)
    docs = list(
        s.scalars(
            select(Document)
            .where(Document.project_id == pid, Document.deleted_at.is_(None))
            .order_by(Document.created_at, Document.id)
        )
    )
    revs = {r.id: r for r in s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == pid))}
    counts: dict[str, int] = {}
    for r in revs.values():
        counts[r.document_id] = counts.get(r.document_id, 0) + 1
    out = []
    for d in docs:
        r = revs.get(d.current_revision_id or "")
        st = r.parse_status if r else "pending"
        if status and st != status:
            continue
        out.append(
            {
                "id": d.id,
                "name": d.name,
                "revision_count": counts.get(d.id, 0),
                "current_revision": revision_out(r) if r else None,
                "status": st,
                "created_at": d.created_at,
                "updated_at": d.updated_at,
            }
        )
    return out


def revision_out(r: DocumentRevision) -> dict[str, Any]:
    return {
        "id": r.id,
        "seq": r.seq,
        "sha256": r.sha256,
        "size": r.size,
        "kind": r.kind,
        "parse_status": r.parse_status,
        "parse_error": r.parse_error,
        "parser": r.parser,
        "page_count": r.page_count,
        "char_count": r.char_count,
        "block_count": r.block_count,
        "parse_options": r.parse_options,
        "created_at": r.created_at,
    }


def read_blocks(files: FileStore, pid: str, rev_id: str) -> list[dict[str, Any]]:
    if not files.exists(pid, parsed_key(rev_id, "blocks.json")):
        return []
    return json.loads(files.get(pid, parsed_key(rev_id, "blocks.json")))


def read_text(files: FileStore, pid: str, rev_id: str) -> str:
    if not files.exists(pid, parsed_key(rev_id, "text.txt")):
        return ""
    return files.get(pid, parsed_key(rev_id, "text.txt")).decode("utf-8")


# ---------------------------------------------------------------- ingest Job


@jobs.handler("ingest")
def ingest(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="ingest")
    from .snapshots import check_revision

    for rev_id in ctx.items(ctx.params.get("revision_ids", [])):
        # 이벤트·실패 기록은 세션을 닫은 뒤에 쓴다(SQLite 쓰기 잠금 충돌 방지)
        failed_code: str | None = None
        with ctx.db.session() as s:
            final_test.lock(s)
            rev = s.get(DocumentRevision, rev_id)
            if rev is None or rev.project_id != ctx.project_id:
                failed_code = "NOT_FOUND"
            else:
                failed_code = _ingest_one(s, files, ctx.project_id, rev, check_revision)
        if failed_code:
            ctx.event("log", f"{rev_id}: {failed_code}")
            ctx.item_failed()


def _ingest_one(s: Session, files: FileStore, pid: str, rev: DocumentRevision, check_revision: Any) -> str | None:
    """리비전 하나를 파싱해 저장한다. 실패하면 오류 코드를 돌려준다."""
    # 완료된 결과는 작업 재시도로도 덮어쓰지 않는다.
    if rev.parse_status in ("parsed", "needs_ocr"):
        return None
    if rev.parser is not None or rev.block_count:
        return "REVISION_IMMUTABLE"
    data = files.get(pid, rev.storage_key.split("/", 2)[2])
    if hashlib.sha256(data).hexdigest() != rev.sha256:
        rev.parse_status, rev.parse_error = "error", {"code": "SOURCE_HASH", "message": "원문 해시 불일치"}
        s.flush()
        check_revision(s, rev, "")
        return "SOURCE_HASH"
    try:
        if (rev.parse_options or {}).get("cell_reviews"):
            # 사람이 승인한 칸만 바뀐 개정본이다. 원본을 다시 읽지 않으므로 외부 호출이 없다.
            from . import cell_review

            res = cell_review.apply(s, files, pid, rev)
        elif isinstance((rev.parse_options or {}).get("recover"), dict):
            from . import region_recovery

            s.commit()  # 판독기 호출 전에 쓰기 트랜잭션을 끝낸다(아래 비전 읽기와 같은 이유)
            res = region_recovery.parse_document(s, files, pid, data, rev.parse_options)
        elif vision_parse.requested(rev.parse_options):
            # 유료 외부 비전 파싱은 예산·외부 전송 게이트를 통과한 이 경로로만 호출한다(기본값은 parsers.parse 그대로).
            # 예약이 독립 트랜잭션이라 열린 쓰기 트랜잭션(예: final_test.lock)이 있으면 SQLite에서 막힌다.
            # 네트워크 호출 전에 지금 트랜잭션을 끝낸다(네트워크는 짧은 트랜잭션 밖에서만).
            s.commit()
            res = vision_parse.parse_document(s, pid, rev.kind, data, rev.parse_options, files)
        else:
            res = parsers.parse(rev.kind, data, rev.parse_options)
    except (parsers.ParseError, DomainError) as e:
        # DomainError는 게이트 차단(외부 전송·한도 0원·단가 미상·확인 필요·초과)이며 호출 0회로 끝난다.
        rev.parse_status, rev.parse_error = "error", {"code": e.code, "message": e.message}
        s.flush()
        check_revision(s, rev, "")
        return e.code
    blocks = [
        {
            "text": b.text,
            "kind": b.kind,
            "page": b.page,
            "meta": b.meta,
            "locator": {
                "document_id": rev.document_id,
                "revision_id": rev.id,
                "page": b.page,
                "char_start": b.char_start,
                "char_end": b.char_end,
            },
        }
        for b in res.blocks
    ]
    files.put(pid, parsed_key(rev.id, "text.txt"), res.text.encode("utf-8"))
    files.put(
        pid,
        parsed_key(rev.id, "blocks.json"),
        json.dumps(blocks, ensure_ascii=False).encode("utf-8"),
    )
    ocr_all = res.page_count is not None and len(res.needs_ocr_pages) == res.page_count
    rev.parse_status = "needs_ocr" if ocr_all or (res.needs_ocr_pages and not res.blocks) else "parsed"
    rev.parse_error = (
        {
            "code": "OCR_NEEDED",
            "message": f"텍스트 층이 없는 쪽이 있어요: {res.needs_ocr_pages[:20]}",
            "pages": res.needs_ocr_pages,
        }
        if res.needs_ocr_pages
        else None
    )
    if res.warnings and (
        rev.kind == "xlsx"
        or res.parser in ("pdf.docling", "pdf.layout", "pdf.recovered")
        or "nebius_nemotron_vl" in res.parser
        or rev.kind in parsers.IMAGE_KINDS
    ):
        rev.parse_error = {**(rev.parse_error or {}), "warnings": res.warnings}
    rev.parser, rev.page_count = res.parser, res.page_count
    rev.char_count, rev.block_count = len(res.text), len(res.blocks)
    s.flush()
    check_revision(s, rev, res.text)
    return None
