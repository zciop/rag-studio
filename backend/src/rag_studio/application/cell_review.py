"""16 복구 비교: 확인하지 못한 칸을 사람이 원본과 견줘 승인하거나 뺀다.

- 승인한 칸만 바뀐 새 개정본을 만든다. 원본과 이전 개정본은 그대로 남고, 원본을 다시 읽지 않아 외부 호출이 없다.
- 사람이 승인한 칸은 value_basis="human_approved"로 남겨 자동 검증(verified=true)과 구분한다.
- 값·연도·단위가 원문과 다른 칸(CONFLICT)과 열을 알 수 없는 칸(REJECTED)은 승인할 수 없다.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters import parsers
from ..errors import DomainError
from ..runtime.cell_evidence import judge_cell
from ..storage.files import FileStore
from ..storage.models_data import DocumentRevision

OPEN_STATES = ("REVIEW", "UNKNOWN")  # 틀렸다는 증거는 없고 확인만 못 한 칸
MAX_CELLS = 2000


class CellDecision(BaseModel):
    """화면에서 본 칸 그대로의 판단. part가 저장된 칸과 다르면 받지 않는다."""

    model_config = ConfigDict(extra="forbid")
    char_start: int = Field(ge=0, description="칸이 든 표 줄의 시작 위치")
    address: str = Field(min_length=1, max_length=16)
    part: str = Field(min_length=1, max_length=5000, description="화면에서 본 '주소 (열 이름): 값'")
    decision: Literal["approve", "reject"]


class CellReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: bool = Field(description="원본과 견줘 확인했다는 표시. true가 아니면 바꾸지 않는다")
    items: list[CellDecision] = Field(min_length=1, max_length=MAX_CELLS)


def is_open(cell: dict[str, Any]) -> bool:
    """사람이 판단할 수 있는 칸: 확인하지 못했을 뿐 원문과 다르다는 증거가 없고 값이 있다."""
    return bool(
        cell.get("needs_human_review")
        and cell.get("evidence_state") in OPEN_STATES
        and cell.get("part")
        and cell.get("value")
        and not cell.get("conflict")
    )


def _cells(block: dict[str, Any]) -> list[dict[str, Any]]:
    found = (block.get("meta") or {}).get("cells")
    return [c for c in found if isinstance(c, dict)] if isinstance(found, list) else []


def _row_label(block: dict[str, Any]) -> str | None:
    """'… | A4 (구분): 매출 | B4 …'에서 행 이름."""
    for piece in str(block.get("text") or "").split(" | ")[1:2]:
        return piece.split("): ", 1)[1].strip() if "): " in piece else None
    return None


def listing(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """표 칸마다 읽은 값·근거 상태·원문과 다른 점·판단 기록."""
    units: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    counts = {"total": 0, "verified": 0, "open": 0, "conflict": 0, "rejected": 0, "approved": 0}
    for b in blocks:
        meta = b.get("meta") or {}
        sheet = str(meta.get("sheet") or "")
        if meta.get("row") == 1 and not _cells(b) and "): " in str(b.get("text")):
            units[sheet] = str(b["text"]).split("): ", 1)[1]
        for c in _cells(b):
            state = c.get("evidence_state")
            if state is None:
                continue  # 엑셀 셀은 파일에 적힌 값이라 이 화면에서 다루지 않는다
            approved = c.get("value_basis") == "human_approved"
            counts["total"] += 1
            key = (
                "approved"
                if approved
                else "open"
                if is_open(c)
                else {"VERIFIED": "verified", "CONFLICT": "conflict"}.get(state, "rejected")
            )
            counts[key] += 1
            items.append(
                {
                    "char_start": b["locator"]["char_start"],
                    "address": c.get("address"),
                    "part": c.get("part"),
                    "page": b.get("page"),
                    "sheet": sheet or None,
                    "row": _row_label(b),
                    "field": c.get("field"),
                    "value": c.get("value"),
                    "unit": units.get(sheet),
                    "evidence_state": state,
                    "check": c.get("check"),
                    "conflict": c.get("conflict"),
                    "review": c.get("review"),
                    "group": key,
                    "can_decide": is_open(c),
                    "locator": b["locator"],
                }
            )
    return {"counts": counts, "items": items}


def _before(s: Session, files: FileStore, pid: str, rev: DocumentRevision) -> dict[str, Any] | None:
    """표를 복구하기 전 개정본의 글(쪽마다). 없으면 None."""
    from . import sources, vision_parse

    for old in s.scalars(
        select(DocumentRevision)
        .where(
            DocumentRevision.document_id == rev.document_id,
            DocumentRevision.seq < rev.seq,
            DocumentRevision.sha256 == rev.sha256,
        )
        .order_by(DocumentRevision.seq.desc())
    ):
        made = old.parse_options or {}
        if made.get("cell_reviews") or made.get("recover") or vision_parse.requested(made):
            continue
        if old.parse_status not in ("parsed", "needs_ocr"):
            continue
        pages: dict[str, list[str]] = {}
        for b in sources.read_blocks(files, pid, old.id):
            pages.setdefault(str(b.get("page") or ""), []).append(b["text"])
        text = {k: "\n".join(v) for k, v in pages.items()}
        return {"revision_id": old.id, "seq": old.seq, "parser": old.parser, "pages": text}
    return None


def overview(s: Session, files: FileStore, pid: str, doc_id: str, rev_id: str) -> dict[str, Any]:
    """복구 비교 화면의 자료: 복구 전 글, 복구한 칸, 판단 기록."""
    from . import sources

    rev = sources.get_revision(s, pid, doc_id, rev_id)
    doc = sources.get_document(s, pid, doc_id)
    got = listing(sources.read_blocks(files, pid, rev.id))
    kept = (rev.parse_options or {}).get("cell_reviews") or {}
    return {
        "revision": sources.revision_out(rev),
        "current": doc.current_revision_id == rev.id,
        "base_revision_id": kept.get("base_revision_id"),
        "before": _before(s, files, pid, rev) if got["items"] else None,
        **got,
    }


def submit(s: Session, files: FileStore, pid: str, doc_id: str, rev_id: str, body: CellReviewRequest) -> dict[str, Any]:
    """판단을 담은 새 개정본을 만든다. 하나라도 맞지 않으면 아무것도 바꾸지 않는다."""
    from . import sources

    if not body.confirmed:
        raise DomainError("REVIEW_CONFIRM_REQUIRED", "원본과 견줘 확인했다고 표시한 뒤 승인하세요", status_code=409)
    _, rev = sources.idle(s, pid, doc_id)
    if sources.get_revision(s, pid, doc_id, rev_id).id != rev.id:
        raise DomainError(
            "REVISION_OUTDATED", "더 새로운 개정본이 있어요 — 최신 개정본에서 검토하세요", status_code=409
        )
    known = {(b["locator"]["char_start"], c.get("address")): c for b in _blocks(files, pid, rev.id) for c in _cells(b)}
    seen: set[tuple[int, str]] = set()
    for item in body.items:
        key = (item.char_start, item.address)
        cell = known.get(key)
        if key in seen or cell is None or cell.get("part") != item.part:
            raise DomainError(
                "REVIEW_MISMATCH",
                f"{item.address} 칸이 저장된 내용과 달라요 — 화면을 새로 고치고 다시 확인하세요",
                status_code=409,
            )
        if not is_open(cell):
            raise DomainError(
                "REVIEW_NOT_ALLOWED",
                f"{item.address} 칸은 승인할 수 없어요 — 원문과 다르거나 이미 확인된 칸이에요",
                status_code=409,
            )
        seen.add(key)
    options = {
        **(rev.parse_options or {}),
        "cell_reviews": {
            "base_revision_id": rev.id,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "items": [i.model_dump() for i in body.items],
        },
    }
    new_id, job_id = sources.new_revision(s, pid, sources.get_document(s, pid, doc_id), rev, options)
    return {"revision_id": new_id, "job_id": job_id, "base_revision_id": rev.id}


def _blocks(files: FileStore, pid: str, rev_id: str) -> list[dict[str, Any]]:
    from . import sources

    return sources.read_blocks(files, pid, rev_id)


def _decided(cell: dict[str, Any], decision: str, record: dict[str, Any]) -> dict[str, Any]:
    ref = cell["cell_ref"]
    judged = judge_cell(
        row=ref["row"],
        col=ref["col"],
        sheet=ref.get("sheet"),
        address=ref["address"],
        field=cell.get("field"),
        value=cell.get("value"),
        value_basis="human_approved" if decision == "approve" else "vision_unconfirmed",
    )
    state, check = ("VERIFIED", "human_approved") if decision == "approve" else ("REJECTED", "human_rejected")
    return {**cell, **judged, "evidence_state": state, "check": check, "review": record}


def apply(s: Session, files: FileStore, pid: str, rev: DocumentRevision) -> parsers.ParseResult:
    """앞 개정본의 글을 그대로 옮기고 판단한 칸의 근거 상태만 바꾼다."""
    kept = rev.parse_options["cell_reviews"]
    base = s.get(DocumentRevision, kept["base_revision_id"])
    if (
        base is None
        or base.project_id != pid
        or base.document_id != rev.document_id
        or base.sha256 != rev.sha256
        or base.parse_status != "parsed"
    ):
        raise DomainError("REVIEW_BASE_MISSING", "검토한 개정본을 찾지 못했어요", status_code=409)
    todo = {(i["char_start"], i["address"]): i for i in kept["items"]}
    out: list[parsers.ParsedBlock] = []
    for b in _blocks(files, pid, base.id):
        meta, at = json.loads(json.dumps(b.get("meta") or {})), b["locator"]["char_start"]
        if isinstance(meta.get("cells"), list):
            cells = []
            for c in meta["cells"]:
                item = todo.pop((at, c.get("address")), None) if isinstance(c, dict) else None
                if item is not None:
                    if c.get("part") != item["part"] or not is_open(c):
                        raise DomainError("REVIEW_MISMATCH", "검토한 칸이 저장된 내용과 달라요", status_code=409)
                    record = {
                        "decision": item["decision"],
                        "at": kept["at"],
                        "base_revision_id": base.id,
                        "base_seq": base.seq,
                        "previous_state": c.get("evidence_state"),
                        "previous_check": c.get("check"),
                    }
                    c = _decided(c, item["decision"], record)
                cells.append(c)
            meta["cells"] = cells
        out.append(parsers.ParsedBlock(b["text"], kind=b["kind"], page=b.get("page"), meta=meta))
    if todo:
        raise DomainError("REVIEW_MISMATCH", "검토한 칸을 찾지 못했어요", status_code=409)
    error = base.parse_error or {}
    return parsers.assemble(
        out,
        base.parser or "",
        page_count=base.page_count,
        needs_ocr_pages=list(error.get("pages") or []),
        warnings=list(error.get("warnings") or []),
    )
