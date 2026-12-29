"""프로젝트 자료의 위험 보고(v6 A07): 개인정보·값 상충·빠진 자료를 한곳에 모은다.

- 개인정보: `runtime/pii_scan` 규칙. 찾은 값은 저장·기록·전송하지 않고, 가린 미리보기와 원문 locator만 낸다.
- 상충: P4-01 자료 분석(`source_analysis.analyze`)의 결과를 그대로 쓴다. 인용문은 가려서 낸다.
- 빠진 자료: 받지 못한 파일, 읽기 실패, 글자 없음, 글자 층이 없는 쪽, 쪽당 글자가 너무 적은 자료.

모델을 부르지 않는다. 사람이 표시한 사례로 잰 recall이 아직 없으므로 `recall_measured`는 False다.
"""

from __future__ import annotations

import bisect
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..runtime import material_profile, pii_scan
from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision
from . import source_analysis, sources

LIMIT = 200
#: 쪽당 평균 글자가 이보다 적으면 스캔본일 수 있다고 본다.
LOW_TEXT_PER_PAGE = 100
#: 글자 층이 있어도 이보다 적은 쪽은 그 쪽만 따로 적는다. 20자 미만은 파서가 이미 OCR 필요(ocr_pages)로 센다.
THIN_PAGE = 50
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
CATEGORY_RANK = {"missing": 0, "pii": 1, "conflict": 2}
MISSING = {
    "file_rejected": "high",
    "parse_failed": "high",
    "no_text": "high",
    "ocr_pages": "high",
    "low_text": "medium",
    "broken_text": "medium",
    "unread_images": "low",
}
_EXCLUDED = {"rejected": "file_rejected", "failed": "parse_failed", "unreadable": "no_text"}


class _Pages:
    """정규화 원문의 char 위치 → 쪽 번호. 블록 locator로 찾는다."""

    def __init__(self, blocks: list[dict[str, Any]]) -> None:
        rows = sorted(
            (
                (int((b.get("locator") or b).get("char_start", 0)), int((b.get("locator") or b).get("char_end", 0)), b)
                for b in blocks
            ),
            key=lambda r: (r[0], r[1]),
        )
        self.starts = [r[0] for r in rows]
        self.rows = rows

    def at(self, pos: int) -> int | None:
        i = bisect.bisect_right(self.starts, pos) - 1
        if i < 0:
            return None
        start, end, block = self.rows[i]
        return block.get("page") if start <= pos < max(end, start + 1) else None

    def chars_by_page(self) -> Counter[int]:
        out: Counter[int] = Counter()
        for start, end, block in self.rows:
            if block.get("page") is not None:
                out[int(block["page"])] += end - start
        return out


def _locator(rev: DocumentRevision | None, name: str, page: int | None, start: int | None, end: int | None):
    return {
        "document_id": rev.document_id if rev else None,
        "revision_id": rev.id if rev else None,
        "name": name,
        "page": page,
        "char_start": start,
        "char_end": end,
    }


def _missing(kind: str, rev: DocumentRevision | None, name: str, **extra: Any) -> dict[str, Any]:
    pages = extra.get("pages") or []
    return {
        "category": "missing",
        "kind": kind,
        "severity": MISSING[kind],
        **_locator(rev, name, pages[0] if pages else None, None, None),
        "preview": None,
        **extra,
    }


def report(s: Session, files: FileStore, pid: str) -> dict[str, Any]:
    analysis = source_analysis.analyze(s, files, pid)  # 프로젝트가 없으면 여기서 404
    docs = {d.id: d for d in s.scalars(select(Document).where(Document.project_id == pid))}
    revs = {r.id: r for r in s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == pid))}

    def current(doc_id: str | None) -> DocumentRevision | None:
        doc = docs.get(doc_id or "")
        return revs.get(doc.current_revision_id or "") if doc else None

    items: list[dict[str, Any]] = []

    # 1) 빠진 자료: 올린 파일 중 검색에 들어가지 못한 것
    for x in analysis["excluded"]:
        if (kind := _EXCLUDED.get(x["state"])) is None:
            continue
        rev = current(x["document_id"]) if x["state"] != "rejected" else None
        code = (x.get("error") or {}).get("code")
        items.append(_missing(kind, rev, x["name"], error_code=code))

    pages_of: dict[str, _Pages] = {}
    scanned = 0
    for d in analysis["documents"]:
        if d["state"] not in source_analysis.READ:
            continue
        rev = current(d["document_id"])
        if rev is None:
            continue
        name = d["name"]
        pages = pages_of[rev.document_id] = _Pages(sources.read_blocks(files, pid, rev.id))
        ocr = sorted(int(p) for p in (rev.parse_error or {}).get("pages") or [])
        if ocr:
            items.append(_missing("ocr_pages", rev, name, pages=ocr[:50], page_total=len(ocr)))
        # 글자 층은 있는데 글자가 거의 없는 쪽(쪽 번호·머리글만 남은 스캔본). 글자 층이 없는 쪽은 위에서 셌다.
        texted = [p for p in range(1, (rev.page_count or 0) + 1) if p not in ocr] if rev.kind == "pdf" else []
        if texted:
            chars = pages.chars_by_page()
            average = sum(chars.get(p, 0) for p in texted) / len(texted)
            thin = [p for p in texted if chars.get(p, 0) < THIN_PAGE]
            if thin and average < LOW_TEXT_PER_PAGE:
                items.append(_missing("low_text", rev, name, pages=thin[:50], chars_per_page=round(average, 1)))
        if d["quality"] == "poor":
            items.append(_missing("broken_text", rev, name))
        if d.get("image_regions"):
            items.append(_missing("unread_images", rev, name, regions=d["image_regions"]))

        # 2) 개인정보: 정규화 원문 전체를 훑는다. 원래 값은 변수 밖으로 내보내지 않는다.
        text = sources.read_text(files, pid, rev.id)
        scanned += 1
        for h in pii_scan.scan(text):
            items.append(
                {
                    "category": "pii",
                    "kind": h.kind,
                    "severity": h.severity,
                    **_locator(rev, name, pages.at(h.start), h.start, h.end),
                    "preview": h.preview,
                    "checked": h.checked,
                }
            )

    # 3) 상충: 자료 분석이 찾은 쌍을 그대로 쓰고, 인용문 속 개인정보는 가린다.
    for c in analysis["conflicts"]:
        a_id, b_id = c["documents"]
        a_rev, b_rev = current(a_id), current(b_id)
        ex = c["examples"][0]

        def side(rev: DocumentRevision | None, doc_id: str, name: str, e: dict[str, Any]) -> dict[str, Any]:
            page = pages_of[doc_id].at(e["char_start"]) if doc_id in pages_of else None
            return {
                **_locator(rev, name, page, e["char_start"], e["char_end"]),
                "preview": pii_scan.mask_text(e["quote"]),
                "value": pii_scan.mask_text(e["value"]),
            }

        a, b = side(a_rev, a_id, c["names"][0], ex["a"]), side(b_rev, b_id, c["names"][1], ex["b"])
        items.append(
            {
                "category": "conflict",
                "kind": "value_conflict",
                "severity": "medium",
                **{k: a[k] for k in ("document_id", "revision_id", "name", "page", "char_start", "char_end")},
                "preview": a["preview"],
                "value": a["value"],
                "other": b,
                "count": c["count"],
            }
        )

    items.sort(
        key=lambda i: (
            SEVERITY_RANK[i["severity"]],
            CATEGORY_RANK[i["category"]],
            i["name"],
            i["document_id"] or "",
            -1 if i["char_start"] is None else i["char_start"],
            i["kind"],
        )
    )
    by_category = Counter(i["category"] for i in items)
    return {
        "counts": {k: by_category[k] for k in ("pii", "conflict", "missing")} | {"total": len(items)},
        "kinds": dict(sorted(Counter(i["kind"] for i in items).items())),
        "severity": {k: sum(i["severity"] == k for i in items) for k in SEVERITY_RANK},
        "items": items[:LIMIT],
        "truncated": len(items) > LIMIT,
        "documents_scanned": scanned,
        # 자료 분석이 앞의 문서 500개·상충 20쌍만 돌려주므로, 그보다 많으면 그 뒤는 보지 못했다.
        "documents_limited": len(analysis["documents"]) >= 500,
        "conflict_pairs_limited": len(analysis["conflicts"]) >= 20,
        "detector": {"pii": f"rules-v{pii_scan.VERSION}", "conflict": f"material_profile-v{material_profile.VERSION}"},
        "recall_measured": False,
        "external_calls": 0,
    }
