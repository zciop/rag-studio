"""v6 A01 활용 목적 찾기: 올린 자료를 읽고, 이 자료로 할 수 있는 일을 근거와 함께 제안한다.

- 모델·네트워크를 부르지 않는다. 자료의 모양(표의 숫자 칸, 학습·규정·요구사항 글, 비슷한 문서의 여러 판)만 본다.
- 근거 없는 제안은 하지 않는다. 제안마다 원문 locator(문서·리비전·쪽·글자 범위)와 그 자리의 글을 붙이고,
  붙인 글이 정규화 텍스트의 그 범위와 글자까지 같은지 확인한다. 확인하지 못한 근거는 버리고, 근거가 없으면 제안도 없다.
- 제안은 목적 대화의 목표(purpose_rules.GOALS) 이름을 쓴다. 답으로 저장하지 않는다. 사람이 고른다.
- 전문가가 확인한 활용 목적 recall(명세의 인수 기준)은 이 저장소 안에서 잴 수 없다. 규칙 기반 제안이다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision
from . import purpose_rules, source_analysis, sources
from .projects import get_project

VERSION = 1  # 규칙을 바꾸면 올린다. 저장해 둔 결과를 다시 쓰지 않는다
MAX_DOCUMENTS = 200
MAX_BLOCKS = 4000  # 문서 하나에서 볼 블록 수
MAX_EVIDENCE = 3
QUOTE = 120
STRONG_HITS = 3

_NUMBER = re.compile(r"(?<![\w.])[-+(]?\d[\d,]*(?:\.\d+)?%?")
_CELL = re.compile(r"[A-Z]{1,3}\d+ \([^)]*\): ")
# 목표마다 자료 글에서 찾는 표시. 짧고 분명한 낱말만 쓴다(넓게 잡으면 근거 없는 제안이 는다).
SIGNALS: dict[str, str] = {
    "practice": r"학습\s*목표|연습\s*문제|확인\s*문제|예제|단원|정의\s*[:：]|learning objectives?|exercises?\b|quiz\b"
    r"|review questions?|chapter \d+",
    "ask": r"제\s*\d+\s*조|자주\s*묻는|FAQ|문의|절차|규정|지침|안내|하여야\s*한다|해야\s*합니다|금지"
    r"|\bmust\b|\bshall\b|procedure|policy|guideline|how to",
    "plan": r"요구\s*사항|인터뷰|사용자\s*(?:의견|불편|문제|조사)|개선\s*요청|불만"
    r"|requirements?\b|interview|pain points?|user feedback|feature request",
    "changes": r"개정|변경\s*사항|시행일|이전\s*판|신구\s*대조|revision history|effective date|amended|changelog"
    r"|what's new",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in SIGNALS.items()}
#: 목표를 보여 주는 순서. purpose_rules.GOALS와 이름이 같아야 한다.
ORDER = ("numbers", "changes", "compare", "practice", "plan", "ask")


def _readable(rev: DocumentRevision | None) -> bool:
    return rev is not None and rev.parse_status == "parsed" and bool(rev.block_count)


def _evidence(doc: Document, rev: DocumentRevision, text: str, block: dict[str, Any]) -> dict[str, Any] | None:
    """원문의 그 범위를 그대로 옮긴 근거. 범위와 글이 어긋나면 None(쓰지 않는다)."""
    loc = block.get("locator") or {}
    start, end = loc.get("char_start"), loc.get("char_end")
    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end <= len(text):
        return None
    if text[start:end] != block.get("text"):
        return None
    stop = min(end, start + QUOTE)
    return {
        "document_id": doc.id,
        "document": doc.name,
        "revision_id": rev.id,
        "page": loc.get("page"),
        "char_start": start,
        "char_end": stop,
        "quote": text[start:stop],
        "truncated": stop < end,
    }


def _numbers(block: dict[str, Any]) -> bool:
    """숫자가 든 표 칸이 있는 표 행. 행 번호·칸 주소의 숫자는 세지 않는다."""
    if block.get("kind") != "table_row":
        return False
    text = str(block.get("text") or "")
    head, _, rest = text.partition(" | ")
    values = _CELL.split(rest) if _CELL.search(text) else [head, *rest.split(" | ")]
    return sum(bool(_NUMBER.search(v)) for v in values if v.strip()) >= 1 and len(values) >= 2


def _signals(blocks: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for block in blocks:
        text = str(block.get("text") or "")
        if _numbers(block):
            found.setdefault("numbers", []).append(block)
        if block.get("kind") == "table_row":
            continue  # 표 칸의 낱말로 학습·규정 자료라고 하지 않는다
        for goal, pattern in _COMPILED.items():
            if pattern.search(text):
                found.setdefault(goal, []).append(block)
    return found


def _key(revs: list[DocumentRevision]) -> str:
    raw = json.dumps(sorted((r.document_id, r.id) for r in revs)).encode()
    return f"analysis/opportunities-{hashlib.sha256(raw).hexdigest()[:24]}-v{VERSION}.json"


def _scan(files: FileStore, pid: str, docs: dict[str, Document], revs: list[DocumentRevision]) -> list[dict[str, Any]]:
    hits: dict[str, dict[str, Any]] = {}

    def add(goal: str, item: dict[str, Any] | None) -> None:
        if item is None:
            return
        got = hits.setdefault(goal, {"goal": goal, "hits": 0, "documents": set(), "evidence": []})
        got["hits"] += 1
        got["documents"].add(item["document_id"])
        if len(got["evidence"]) < MAX_EVIDENCE and all(
            e["document_id"] != item["document_id"] for e in got["evidence"]
        ):
            got["evidence"].append(item)

    for rev in revs:
        doc = docs[rev.document_id]
        text, blocks = sources.read_text(files, pid, rev.id), sources.read_blocks(files, pid, rev.id)[:MAX_BLOCKS]
        for goal, found in _signals(blocks).items():
            for block in found:
                add(goal, _evidence(doc, rev, text, block))
        if "ask" not in hits:  # 읽은 글이 있으면 묻고 답하기는 늘 할 수 있다. 첫 글을 근거로 둔다
            add("ask", next((e for b in blocks if (e := _evidence(doc, rev, text, b)) is not None), None))
    # 내용이 거의 같은 문서가 둘 이상이면 판끼리 비교하고 바뀐 곳을 볼 수 있다.
    group = source_analysis.clusters(revs)
    families: dict[str, list[DocumentRevision]] = {}
    for rev in revs:
        families.setdefault(group[rev.document_id], []).append(rev)
    for family in families.values():
        if len(family) < 2 or len({r.text_hash for r in family}) < 2:
            continue  # 글자까지 같은 사본은 비교할 것이 없다
        for rev in sorted(family, key=lambda r: docs[r.document_id].name)[:MAX_EVIDENCE]:
            doc = docs[rev.document_id]
            text, blocks = sources.read_text(files, pid, rev.id), sources.read_blocks(files, pid, rev.id)
            item = next((e for b in blocks[:50] if (e := _evidence(doc, rev, text, b)) is not None), None)
            add("compare", item)
            add("changes", item)
    out = []
    for goal in ORDER:
        if goal not in hits or not hits[goal]["evidence"]:
            continue
        got = hits[goal]
        count = len(got["documents"])
        strong = got["hits"] >= STRONG_HITS or count >= 2
        if goal == "compare":
            strong = count >= 2
        out.append(
            {
                "goal": goal,
                "strength": "strong" if strong else "some",
                "hits": got["hits"],
                "documents": count,
                "evidence": got["evidence"],
                "tools": purpose_rules.tools(None, [goal]),
                "reason": f"OPPORTUNITY_{goal.upper()}",
            }
        )
    return out


def discover(s: Session, files: FileStore, pid: str) -> dict[str, Any]:
    """이 프로젝트 자료로 할 수 있는 일. 읽은 자료가 바뀌지 않으면 저장해 둔 결과를 다시 쓴다."""
    get_project(s, pid)
    docs = {
        d.id: d
        for d in s.scalars(
            select(Document).where(Document.project_id == pid, Document.deleted_at.is_(None)).order_by(Document.name)
        )
    }
    current = {d.current_revision_id for d in docs.values() if d.current_revision_id}
    revs = [
        r
        for r in s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == pid))
        if r.id in current and r.document_id in docs and _readable(r)
    ]
    revs = sorted(revs, key=lambda r: (docs[r.document_id].name, r.document_id))[:MAX_DOCUMENTS]
    skipped = len(current) - len(revs)
    if not revs:
        return {"documents": 0, "skipped": skipped, "opportunities": [], "basis": "rule", "version": VERSION}
    key = _key(revs)
    found: list[dict[str, Any]] | None = None
    if files.exists(pid, key):
        try:
            found = json.loads(files.get(pid, key))
        except ValueError:
            found = None
    if found is None:
        found = _scan(files, pid, docs, revs)
        files.put(pid, key, json.dumps(found, ensure_ascii=False).encode())
    return {"documents": len(revs), "skipped": skipped, "opportunities": found, "basis": "rule", "version": VERSION}


assert set(ORDER) <= set(purpose_rules.GOALS)
