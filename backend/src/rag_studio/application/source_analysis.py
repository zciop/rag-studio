"""올린 자료의 분석 요약. 기존 문서·품질 이슈·영역 분석을 모으고, 입력한 파일이 하나도 빠지지 않게 센다."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..runtime import domain_profile, material_profile
from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision, QualityIssue, SourceIntake
from . import region_recovery, similarity, sources
from .projects import get_project

READ = ("read", "partial")
#: 파일을 다시 올리거나 다시 읽으면 풀릴 수 있는 상태. 이미 읽은 파일은 건드리지 않는다.
RETRY = ("rejected", "failed", "unreadable")
BAD_CHARS = 0.01


def profile_of(files: FileStore, pid: str, rev: DocumentRevision, name: str) -> dict[str, Any]:
    """리비전마다 한 번만 계산해 둔다. 리비전은 바뀌지 않으므로 다시 볼 필요가 없다."""
    key = f"analysis/{rev.id}-v{material_profile.VERSION}-d{domain_profile.VERSION}.json"
    if files.exists(pid, key):
        try:
            return json.loads(files.get(pid, key))
        except ValueError:
            pass
    text, blocks = sources.read_text(files, pid, rev.id), sources.read_blocks(files, pid, rev.id)
    out = material_profile.profile(name, text, blocks) | {"domain": domain_profile.estimate(text)}
    files.put(pid, key, json.dumps(out, ensure_ascii=False).encode())
    return out


def _state(rev: DocumentRevision | None) -> str:
    if rev is None or rev.parse_status == "pending":
        return "pending"
    if rev.parse_status == "error":
        return "failed"
    if not rev.block_count:
        return "unreadable"
    return "partial" if (rev.parse_error or {}).get("pages") else "read"


def clusters(revisions: list[DocumentRevision]) -> dict[str, str]:
    """document_id → 묶음 대표. 내용이 같거나 거의 같은 문서는 한 묶음이다."""
    group = {r.document_id: r.document_id for r in revisions}
    seen: list[DocumentRevision] = []
    for r in sorted(revisions, key=lambda x: x.document_id):
        for other in seen:
            same = r.text_hash is not None and r.text_hash == other.text_hash
            near = r.minhash and other.minhash
            if same or (near and similarity.estimate_jaccard(r.minhash or [], other.minhash or []) >= 0.8):
                old, new = group[r.document_id], group[other.document_id]
                group = {k: new if v == old else v for k, v in group.items()}
        seen.append(r)
    return group


def _inputs(s: Session, pid: str, docs: dict[str, Document], revs: dict[str, DocumentRevision]) -> list[dict[str, Any]]:
    """입력한 파일마다 한 줄. 같은 이름으로 다시 올린 거부 파일은 마지막 것만 센다."""
    rows = list(
        s.scalars(select(SourceIntake).where(SourceIntake.project_id == pid).order_by(SourceIntake.created_at.desc()))
    )
    out: list[dict[str, Any]] = []
    counted: set[str] = set()
    later: set[str] = set()
    for row in rows:
        item: dict[str, Any] = {"name": row.name, "document_id": row.document_id, "error": row.error}
        again, doc = row.name in later, docs.get(row.document_id or "")
        later.add(row.name)
        if row.status == "rejected":
            if again:
                continue
            item["state"] = "rejected"
        elif doc is None or doc.deleted_at is not None:
            item["state"] = "removed"
        elif row.status == "duplicate":
            item.update(state="duplicate", same_as=doc.name)
        else:
            rev = revs.get(doc.current_revision_id or "")
            if doc.id in counted or (rev is not None and rev.sha256 != row.sha256):
                item["state"] = "replaced"
            else:
                counted.add(doc.id)
                item.update(state=_state(rev), error=(rev.parse_error if rev else None))
        out.append(item)
    # 연결한 자료·가져온 프로젝트처럼 업로드 기록이 없는 문서도 한 건씩 센다.
    for doc in docs.values():
        if doc.deleted_at is None and doc.id not in counted:
            rev = revs.get(doc.current_revision_id or "")
            state = _state(rev)
            out.append(
                {"name": doc.name, "document_id": doc.id, "state": state, "error": rev.parse_error if rev else None}
            )
    return out


def _quality(rev: DocumentRevision, prof: dict[str, Any] | None, kinds: set[str]) -> str:
    state = _state(rev)
    if state in ("failed", "unreadable"):
        return "poor"
    if prof and rev.char_count and prof["broken_chars"] / rev.char_count > BAD_CHARS:
        return "poor"
    return "check" if state == "partial" or kinds & {"parse_warning", "too_short", "broken_chars"} else "good"


def _older(ids: list[str], group: dict[str, str], dates: dict[str, str | None]) -> dict[str, str]:
    """비슷한 문서 묶음 안에서 날짜가 더 이른 문서 → 가장 최근 문서."""
    found = {}
    for root in set(group.values()):
        known = [(dates[d], d) for d in ids if group.get(d) == root and dates.get(d)]
        if len(known) > 1:
            newest = max(known, key=lambda x: str(x[0]))
            for when, doc in known:
                # 연도만 아는 문서와 날짜까지 아는 문서는 같은 해면 앞뒤를 정하지 않는다.
                if not str(newest[0]).startswith(str(when)):
                    found[doc] = newest[1]
    return found


def analyze(s: Session, files: FileStore, pid: str) -> dict[str, Any]:
    get_project(s, pid)
    docs = {d.id: d for d in s.scalars(select(Document).where(Document.project_id == pid))}
    revs = {r.id: r for r in s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == pid))}
    inputs = _inputs(s, pid, docs, revs)
    live = [d for d in docs.values() if d.deleted_at is None]
    issues: dict[str, set[str]] = {}
    for doc_id, rev_id, kind in s.execute(
        select(QualityIssue.document_id, QualityIssue.revision_id, QualityIssue.kind).where(
            QualityIssue.project_id == pid, QualityIssue.resolved_at.is_(None)
        )
    ):
        if doc_id in docs and docs[doc_id].current_revision_id == rev_id:
            issues.setdefault(doc_id, set()).add(kind)
    current = [r for d in live if (r := revs.get(d.current_revision_id or "")) is not None]
    readable = [r for r in current if _state(r) in READ]
    profiles = {r.document_id: profile_of(files, pid, r, docs[r.document_id].name) for r in readable}
    group = clusters(readable)
    dates = {k: p["dated"] for k, p in profiles.items()}
    older = _older(list(profiles), group, dates)
    details, scanned, images, unchecked = [], 0, 0, 0
    for r in current:
        prof = profiles.get(r.document_id)
        pages = len((r.parse_error or {}).get("pages") or [])
        scanned += pages
        areas = None
        if r.kind == "pdf" and (saved := region_recovery.saved_analysis(files, pid, r.sha256)) is not None:
            done = ((r.parse_options or {}).get(region_recovery.OPTION) or {}).get("regions") or []
            areas = sum(x["need"] == "image" and x["id"] not in done for p in saved["pages"] for x in p["regions"])
            images += areas
        elif r.kind == "pdf" and _state(r) in READ:
            unchecked += 1
        root = group.get(r.document_id)
        details.append(
            {
                "document_id": r.document_id,
                "name": docs[r.document_id].name,
                "kind": r.kind,
                "state": _state(r),
                "language": prof["language"] if prof else "unknown",
                "domain": prof["domain"]["domain"] if prof else domain_profile.UNKNOWN,
                "domain_evidence": prof["domain"]["evidence"] if prof else [],
                "tables": bool(prof and (prof["table_rows"] or r.kind in ("csv", "xlsx"))),
                "pages": r.page_count,
                "scanned_pages": pages,
                "image_regions": areas,
                "quality": _quality(r, prof, issues.get(r.document_id, set())),
                "dated": dates.get(r.document_id),
                "newer": docs[older[r.document_id]].name if r.document_id in older else None,
                "similar_to": [docs[d].name for d, g in group.items() if g == root and d != r.document_id][:5],
            }
        )
    found = material_profile.conflicts(profiles)
    states = Counter(i["state"] for i in inputs)
    included = sum(states[x] for x in READ)
    excluded = [i for i in inputs if i["state"] not in (*READ, "pending")]
    usable = [d for d in details if d["state"] in READ]
    sizes = Counter(group.values())
    step = "wait" if states["pending"] else "goal" if usable else "recover" if inputs else "upload"
    return {
        "inputs": {
            "total": len(inputs),
            "included": included,
            "pending": states["pending"],
            "excluded": len(excluded),
            "by_state": dict(sorted(states.items())),
        },
        "excluded": [{**i, "retry": i["state"] in RETRY} for i in excluded[:200]],
        "documents": details[:500],
        "summary": {
            "documents": len(usable),
            "kinds": dict(Counter(d["kind"] for d in usable).most_common()),
            "languages": dict(Counter(d["language"] for d in usable).most_common()),
            "domains": dict(Counter(d["domain"] for d in usable).most_common()),
            "with_tables": sum(d["tables"] for d in usable),
            "scanned_pages": scanned,
            "image_regions": images,
            "unchecked_pdfs": unchecked,
            "quality": dict(Counter(d["quality"] for d in details)),
            "similar_groups": sum(n > 1 for n in sizes.values()),
            "independent_groups": len(sizes),
            "older_documents": len(older),
        },
        "conflicts": [{**c, "names": [docs[d].name for d in c["documents"]]} for c in found],
        "next": step,
        "external_calls": 0,
    }
