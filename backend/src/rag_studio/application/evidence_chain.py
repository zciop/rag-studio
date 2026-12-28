"""Evidence DNA: 실행 하나의 근거를 원본 → 파싱 → 구조화 → 검색 → 컨텍스트 → 답변 주장으로 잇는다.

저장한 실행 기록과 색인에 쓴 청크만 읽는다. 다시 실행하지 않고, 기록이 없는 값은 None으로 둔다.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import NotFoundError
from ..runtime import failure_case as fc
from ..storage.files import FileStore
from ..storage.models_data import CaseResultRow, Chunk, Document, DocumentRevision, RunRow
from . import sources

MAX_CHUNKS = 5
MAX_CLAIMS = 20


def _focus(run: dict[str, Any], gen: dict[str, Any]) -> tuple[list[str], str]:
    """따라갈 청크와 고른 이유. 인용 → 보류한 칸 → 답에서 뺀 칸 → 검색 1위 순서로 고른다."""
    cited = [c["chunk_id"] for c in run.get("citations") or []]
    if cited:
        return list(dict.fromkeys(cited))[:MAX_CHUNKS], "cited"
    guard = gen.get("number_guard") or {}
    held = [c.get("chunk_id") for k in ("cells", "expected") for c in guard.get(k) or []]
    if held := [x for x in dict.fromkeys(held) if x]:
        return held[:MAX_CHUNKS], "held"
    last = next((st for st in reversed(run.get("stages") or []) if st["candidates"]), None)
    return ([c["chunk_id"] for c in last["candidates"][:1]], "top") if last else ([], "none")


def _span(loc: dict[str, Any]) -> tuple[Any, Any, Any]:
    return loc["revision_id"], loc["char_start"], loc["char_end"]


def _recovery(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """이 근거가 든 영역을 무엇으로 복구했는지. 복구하지 않은 글이면 빈 목록."""
    out = []
    for b in blocks:
        got = (b.get("meta") or {}).get("recovery")
        if isinstance(got, dict):
            view = {k: got.get(k) for k in ("region", "kind", "reader", "mode")}
            if view not in out:
                out.append(view)
    return out


def _claims(run: dict[str, Any], gen: dict[str, Any], check: dict[str, Any]) -> list[dict[str, Any]]:
    """답의 주장과 그것을 받치는 칸이나 문장. 받치는 것이 없으면 support가 빈 목록이다."""
    table = gen.get("table")
    if isinstance(table, dict):
        cells = table.get("cells") or []
        keep = ("address", "row", "column", "value", "chunk_id", "locator")
        support = [{k: c.get(k) for k in keep} for c in cells]
        return [
            {"text": table.get("result"), "kind": "calculated", "formula": table.get("formula"), "support": support}
        ]
    out = []
    quotes = {q.get("citation_id"): q for q in check.get("citations") or []}
    for c in run.get("citations") or []:
        q = quotes.get(c["id"]) or {}
        out.append(
            {
                "text": q.get("quote"),
                "kind": "quoted",
                "formula": None,
                "verified": q.get("quote_verified"),
                "support": [{"chunk_id": c["chunk_id"], "locator": x} for x in c.get("support") or [c["locator"]]],
            }
        )
    return out[:MAX_CLAIMS]


def chain(s: Session, files: FileStore | None, pid: str, run_id: str) -> dict[str, Any]:
    row = s.get(RunRow, run_id)
    if row is None or row.project_id != pid:
        raise NotFoundError("실행 기록")
    run, gen = row.payload["run"], row.payload.get("generation") or {}
    ids, why = _focus(run, gen)
    chunks = (
        {c.id: c for c in s.scalars(select(Chunk).where(Chunk.project_id == pid, Chunk.id.in_(ids)))} if ids else {}
    )
    revs = {
        r.id: r
        for r in s.scalars(
            select(DocumentRevision).where(
                DocumentRevision.project_id == pid, DocumentRevision.id.in_({c.revision_id for c in chunks.values()})
            )
        )
    }
    docs = {d.id: d for d in s.scalars(select(Document).where(Document.id.in_({r.document_id for r in revs.values()})))}
    stages = run.get("stages") or []
    search = [st for st in stages if ":answer." not in st["name"]]
    answer = next((st for st in stages if ":answer." in st["name"]), None)
    blocks: dict[str, list[dict[str, Any]]] = {}
    items = []
    for cid in ids:
        c = chunks.get(cid)
        if c is None:  # 색인을 지웠거나 다시 만들어 청크가 없다. 위치를 지어내지 않는다
            items.append({"chunk_id": cid, "missing": True})
            continue
        rev, doc = revs[c.revision_id], docs[c.document_id]
        if files is not None and rev.id not in blocks:
            blocks[rev.id] = sources.read_blocks(files, pid, rev.id)
        inside = [
            b
            for b in blocks.get(rev.id, [])
            if b["locator"]["char_start"] < c.char_end and b["locator"]["char_end"] > c.char_start
        ]
        cells = [x for b in inside for x in (b.get("meta") or {}).get("cells") or [] if isinstance(x, dict)]
        kinds: dict[str, int] = {}
        for b in inside:
            kinds[b["kind"]] = kinds.get(b["kind"], 0) + 1
        rank = {st["name"]: next((x["rank"] for x in st["candidates"] if x["chunk_id"] == cid), None) for st in search}
        given = next((x["rank"] for x in (answer or {}).get("candidates", []) if x["chunk_id"] == cid), None)
        items.append(
            {
                "chunk_id": cid,
                "missing": False,
                "source": {
                    "document_id": doc.id,
                    "name": doc.name,
                    "revision_id": rev.id,
                    "revision_seq": rev.seq,
                    "current": doc.current_revision_id == rev.id,
                    "deleted": doc.deleted_at is not None,
                    "sha256": rev.sha256,
                    "page": c.page,
                },
                "parse": {
                    "parser": rev.parser,
                    "status": rev.parse_status,
                    "warnings": len((rev.parse_error or {}).get("warnings") or []),
                    "reviewed": bool((rev.parse_options or {}).get("cell_reviews")),
                    "recovery": _recovery(inside),
                },
                "structure": {
                    "blocks": kinds,
                    "cells": len(cells),
                    "verified": sum(bool(x.get("verified")) for x in cells),
                    "approved": sum(x.get("value_basis") == "human_approved" for x in cells),
                    "held": sum(bool(x.get("needs_human_review")) for x in cells),
                },
                "retrieval": rank,
                "context": given,
                "locator": {
                    "document_id": c.document_id,
                    "revision_id": c.revision_id,
                    "page": c.page,
                    "char_start": c.char_start,
                    "char_end": c.char_end,
                },
            }
        )
    linked = s.scalar(select(CaseResultRow).where(CaseResultRow.project_id == pid, CaseResultRow.run_id == run_id))
    guard = gen.get("number_guard")
    return {
        "run_id": run_id,
        "question": run.get("question"),
        "target": run.get("target"),
        "config_hash": run.get("config_hash"),
        "snapshot_id": row.payload.get("snapshot_id"),
        "index_id": row.payload.get("index_id"),
        "created_at": row.created_at,
        "answer_status": run.get("answer_status"),
        "focus": why,
        "items": items,
        "claims": _claims(run, gen, row.payload.get("quote_verification") or {}) if run.get("answer") else [],
        "numbers_in_answer": len(fc.numbers(run.get("answer"))),
        "held": guard if isinstance(guard, dict) else None,
        "excluded": gen.get("excluded_numbers") or [],
        "case": {"evaluation_id": linked.evaluation_id, "case_result_id": linked.id} if linked else None,
    }
