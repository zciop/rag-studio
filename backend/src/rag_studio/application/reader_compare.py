"""문서 읽기 방법 비교(P4-02): 같은 PDF·문항·검색 구성으로 로컬 읽기 방법만 바꿔 잰다.

- 어느 읽기에도 치우치지 않도록, 정답 자리를 모든 읽기의 원문에서 하나로 찾을 수 있는 문항만 쓴다.
- 결과는 제안이다. 자료를 다시 읽으면 근거 위치가 바뀌므로 자동으로 다시 읽지 않는다.
- 외부 판독기와 OCR은 비용·설치가 필요해 비교하지 않는다. 사람이 고른 OCR·승인한 칸이 있는 문서도 건드리지 않는다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters import page_regions, parsers, pdf_layout
from ..runtime import engine, question_design
from ..runtime.chunking import BlockSpan, ChunkConfig, chunk
from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision, Snapshot
from . import auto_evaluation

MAX_DOCUMENTS = 12
MAX_PAGES = 60  # 좌표를 보존하는 읽기는 쪽마다 시간이 든다
QUESTIONS = 40
READERS: dict[str, Callable[[bytes], parsers.ParseResult]] = {
    "pdf.pypdf": parsers.parse_pdf,
    pdf_layout.PARSER: pdf_layout.parse_pdf_layout,
    page_regions.PARSER: page_regions.recover,
}
#: 사람이나 판독기가 만든 결과라 원본만 다시 읽어서는 같은 글이 나오지 않는 설정
KEEP = ("cell_reviews", "ocr", "provider_id")

Spans = dict[str, tuple[str, int, int]]


@dataclass(frozen=True)
class Target:
    revision_id: str
    document_id: str
    name: str
    title: str
    group: str
    parser: str
    data: bytes


@dataclass
class Reading:
    """한 가지 방법으로 읽은 비교 대상 문서들."""

    texts: dict[str, str]
    records: list[engine.ChunkRecord]
    spans: Spans
    sources: list[question_design.Source]
    pages: dict[str, list[tuple[int, int, int | None]]]
    table_rows: int


def _kept(rev: DocumentRevision) -> bool:
    options = rev.parse_options or {}
    return any(options.get(k) for k in KEEP) or bool((options.get("recover") or {}).get("regions"))


def targets(
    s: Session, files: FileStore, snap: Snapshot, material: auto_evaluation.Material, groups: set[str]
) -> tuple[list[Target], str]:
    """비교할 PDF와, 하나도 없으면 그 이유. 최종 시험 몫으로 남긴 묶음은 보지 않는다."""
    about = {x.revision_id: x for x in material.sources if x.group in groups}
    rows = list(
        s.execute(
            select(DocumentRevision, Document.name)
            .join(Document, Document.id == DocumentRevision.document_id)
            .where(DocumentRevision.id.in_(snap.revision_ids), DocumentRevision.kind == "pdf")
        ).all()
    )
    if not rows:
        return [], "ONE_READER"
    mine = [(r, name) for r, name in rows if r.id in about]
    if not mine:
        return [], "KEPT_FOR_TEST"
    free = [(r, name) for r, name in mine if r.parser in READERS and not _kept(r)]
    if not free:
        return [], "MANUAL_READER"
    out: list[Target] = []
    pages = 0
    for r, name in sorted(free, key=lambda x: hashlib.sha256(x[0].sha256.encode()).hexdigest()):
        if len(out) == MAX_DOCUMENTS or pages + (r.page_count or 0) > MAX_PAGES:
            continue
        pages += r.page_count or 0
        source = about[r.id]
        data = files.get(snap.project_id, r.storage_key.split("/", 2)[2])
        out.append(Target(r.id, r.document_id, name, source.title, source.group, r.parser or "", data))
    return out, "" if out else "LARGE_CORPUS"


def read(items: Sequence[Target], parser: str, cfg: ChunkConfig, stop: Callable[[], None]) -> Reading:
    """대상 문서를 한 방법으로 읽어 청크까지 만든다. 저장하지 않는다."""
    out = Reading({}, [], {}, [], {}, 0)
    for t in items:
        stop()
        got = READERS[parser](t.data)
        out.texts[t.revision_id] = got.text
        out.pages[t.revision_id] = [(b.char_start, b.char_end, b.page) for b in got.blocks]
        out.table_rows += sum(b.kind == "table_row" for b in got.blocks)
        spans = [BlockSpan(b.char_start, b.char_end, b.page, b.kind) for b in got.blocks]
        for c in chunk(got.text, spans, cfg):
            order = hashlib.sha256(f"{c.content_hash}:{t.name}".encode()).hexdigest()[:12]
            cid = f"cmp_{order}{c.seq:04x}{t.revision_id}"
            cells = [
                x
                for b in got.blocks
                if b.char_start < c.char_end and b.char_end > c.char_start
                for x in b.meta.get("cells") or []
                if isinstance(x, dict) and x.get("address")
            ]
            meta = {
                "document_id": t.document_id,
                "document": t.name,
                "page": c.page,
                "revision_id": t.revision_id,
                "seq": c.seq,
            }
            out.records.append(engine.ChunkRecord(cid, c.text, meta | ({"cells": cells} if cells else {})))
            out.spans[cid] = (t.revision_id, c.char_start, c.char_end)
            out.sources.append(
                question_design.Source(
                    cid, t.document_id, t.revision_id, t.title, c.page, c.char_start, c.text, t.group
                )
            )
    return out


def _only(pattern: str, text: str, a: int, b: int) -> tuple[int, int] | None:
    found = [m.span() for m in re.finditer(pattern, text[a:b])]
    return (found[0][0] + a, found[0][1] + a) if len(found) == 1 else None


def place(reading: Reading, revision_id: str, page: int | None, quote: str, values: Sequence[str]) -> Any:
    """다른 읽기에서 같은 근거의 자리. 하나로 정해지지 않으면 None.

    문장은 띄어쓰기와 칸 구분선만 무시하고 찾는다. 표의 칸은 읽기마다 글 모양이 달라,
    그 쪽에 한 번만 나오는 값으로 찾는다."""
    text = reading.texts.get(revision_id, "")
    letters = [re.escape(ch) for ch in re.sub(r"[\s|]+", "", quote)]
    if letters and (at := _only(r"[\s|]*".join(letters), text, 0, len(text))) is not None:
        return at
    mine = [x for x in reading.pages.get(revision_id, []) if x[2] == page]
    if page is None or not mine:
        return None
    start, end = min(x[0] for x in mine), max(x[1] for x in mine)
    for value in values:
        if (at := _only(rf"(?<![\d.,]){re.escape(value)}(?![\d]|[.,]\d)", text, start, end)) is not None:
            return at
    return None


def _values(quote: str, draft: question_design.Draft) -> list[str]:
    """표의 근거에서 찾을 값. 복원한 표의 행은 'B3 (2021): 45,346'처럼 적혀 있다."""
    if draft.kind not in ("table", "numerical"):
        return []
    named = [v.strip() for v in re.findall(r"[A-Z]+\d+ \([^|\n]*?\): ([^|\n]+)", quote)]
    if draft.kind == "table" and draft.answer is not None and draft.answer in named:
        return [draft.answer]
    return [v for v in named if re.search(r"\d", v)]


def shared_questions(
    readings: Mapping[str, Reading], rest: Mapping[str, engine.ChunkRecord]
) -> tuple[dict[str, list[question_design.Draft]], dict[str, int]]:
    """모든 읽기에서 근거 자리를 찾은 문항. 읽기마다 같은 차례이고 근거 위치만 다르다."""
    pools: dict[str, dict[str, question_design.Draft]] = {}
    for name, r in readings.items():
        corpus = {**rest, **{c.id: c for c in r.records}}
        made = question_design.design(r.sources, corpus, QUESTIONS, 7).drafts
        owner = {x.group: x.revision_id for x in r.sources}
        pools[name] = {
            d.question: d for d in made if not question_design.check(d, r.texts, owner[d.group], set(), None)
        }
    chosen: dict[str, tuple[str, question_design.Draft]] = {}
    for name, pool in pools.items():
        for q, d in pool.items():
            # 답 없는 문항은 모든 읽기가 '자료에 없다'고 본 것만 쓴다.
            if q in chosen or (not d.answerable and not all(q in p for p in pools.values())):
                continue
            chosen[q] = (name, d)
    out: dict[str, list[question_design.Draft]] = {n: [] for n in readings}
    origin: dict[str, int] = dict.fromkeys(readings, 0)
    dropped = 0
    for q in sorted(chosen, key=lambda x: hashlib.sha256(x.encode()).hexdigest()):
        name, d = chosen[q]
        moved: dict[str, question_design.Draft] = {}
        for other, r in readings.items():
            golds = []
            for g, quote in zip(d.golds, d.quotes, strict=True):
                at = (g.start, g.end) if other == name else place(r, g.revision_id, g.page, quote, _values(quote, d))
                if at is None:
                    break
                golds.append(replace(g, start=at[0], end=at[1]))
            if len(golds) != len(d.golds):
                break
            moved[other] = replace(d, golds=tuple(golds))
        if len(moved) != len(readings):
            dropped += 1
            continue
        origin[name] += d.answerable
        for other, x in moved.items():
            out[other].append(x)
    return out, {**origin, "dropped": dropped}


def compare(
    items: Sequence[Target],
    cfg: ChunkConfig,
    corpus: Sequence[engine.ChunkRecord],
    spans: Spans,
    run: Callable[[Sequence[engine.ChunkRecord], Sequence[question_design.Draft], Spans], dict[str, Any]],
    stop: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """읽기 방법마다 한 줄. 지금 방법이 문서마다 다르면 가장 많이 쓴 방법을 기준으로 삼는다."""
    names = [t.parser for t in items]
    current = max(READERS, key=lambda n: names.count(n))
    mine = {t.revision_id for t in items}
    others = [c for c in corpus if c.meta.get("revision_id") not in mine]
    kept = {c.id: spans[c.id] for c in others if c.id in spans}
    readings: dict[str, Reading] = {}
    failed: list[dict[str, Any]] = []
    for name in sorted(READERS, key=lambda n: n != current):
        try:
            readings[name] = read(items, name, cfg, stop)
        except parsers.ParseError as exc:
            failed.append({"id": name, "error": exc.code})
    if current not in readings:
        return {"current": current, "rows": failed, "questions": 0, "answerable": 0, "origin": {}}
    drafts, origin = shared_questions(readings, {c.id: c for c in others})
    rows: list[dict[str, Any]] = []
    for name, r in readings.items():
        stop()
        merged = sorted(
            [*others, *r.records],
            key=lambda c: (c.meta.get("document") or "", c.meta["document_id"], c.meta["seq"]),
        )
        measured = run(merged, drafts[name], {**kept, **r.spans})
        rows.append({"id": name, "table_rows": r.table_rows, "measured": measured})
    return {
        "current": current,
        "rows": [*rows, *failed],
        "questions": len(drafts[current]),
        "answerable": sum(d.answerable for d in drafts[current]),
        "origin": origin,
    }
