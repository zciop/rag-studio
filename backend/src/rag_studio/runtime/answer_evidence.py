"""Shared legacy generation evidence selection for Studio and portable packages."""

from __future__ import annotations

from typing import Any

from ..domain.schemas import Candidate
from . import cell_evidence, engine
from . import generate as gen

LOCATOR_KEYS = ("document_id", "document", "revision_id", "page", "char_start", "char_end")


def evidence_text(rec: engine.ChunkRecord) -> str:
    """표·필드 셀 중 사람 검토 보류(저신뢰·미검증) 셀의 값은 답변 근거 글에서 지운다."""
    cells = rec.meta.get("cells") if isinstance(rec.meta, dict) else None
    if not isinstance(cells, list):
        return rec.text
    return cell_evidence.sanitize_text(
        rec.text, [cell_evidence.current_contract(c) for c in cells if isinstance(c, dict)]
    )


def locator(art: engine.Artifacts, chunk_id: str) -> dict[str, Any]:
    meta: dict[str, Any] = art.corpus[chunk_id].meta if chunk_id in art.corpus else {}
    return {"chunk_id": chunk_id, **{k: meta.get(k) for k in LOCATOR_KEYS}}


def citation_details(
    result: gen.GenResult, evidence: list[gen.EvidenceItem], art: engine.Artifacts
) -> list[dict[str, Any]]:
    """내보낸 패키지의 인용 정보. Studio와 같은 근거 번호와 뒷받침 위치를 쓴다."""
    return [
        {
            **locator(art, r["chunk_id"]),
            "evidence_no": r["evidence_no"],
            "support": [locator(art, cid) for cid in r["support"]],
        }
        for r in gen.citation_refs(result, evidence)
    ]


def collect(
    cands: list[Candidate], art: engine.Artifacts, notes: list[dict[str, Any]], k: int
) -> list[gen.EvidenceItem]:
    ctx = {g["chunk_id"]: g["context"] for n in notes if n["kind"] == "expansions" for g in n["groups"]}
    out = []
    for c in cands[:k]:
        ids = ctx.get(c.chunk_id, [c.chunk_id])
        members = tuple((i, evidence_text(art.corpus[i])) for i in ids if i in art.corpus)
        out.append(gen.EvidenceItem(c.chunk_id, "\n".join(text for _, text in members), members))
    return out
