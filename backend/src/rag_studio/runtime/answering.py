"""답변 노드의 추출형 답과 Reader Gate를 한 곳에서 실행한다. Studio·내보내기·MCP가 같은 코드를 쓴다."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import answer_evidence, engine
from . import generate as gen
from .cross_encoder import installed_files
from .reader_gate import GateDecision
from .reader_onnx import PolicyReader, load_policy_reader, reader_files

ReaderFactory = Callable[[str], PolicyReader]
Checkpoint = Callable[[], None]


TABLE_OPS = {
    "lookup": "값 찾기",
    "difference": "차이",
    "percent_change": "증감률",
    "average": "평균",
    "sum": "합계",
    "ratio": "비율",
    "percent_of": "비중",
    "count": "개수",
    "which": "기간 찾기",
    "extreme": "최댓값·최솟값",
    "range": "범위",
}


def table(
    question: str, evidence: Sequence[gen.EvidenceItem], art: engine.Artifacts
) -> tuple[gen.GenResult, list[gen.EvidenceItem]] | None:
    """표 질문이면 칸을 찾아 계산한 답과, 쓴 칸의 청크를 더한 근거. 맞는 칸을 확신하지 못하면 None.

    맞는 칸을 찾았는데 확인되지 않은 칸이면 보류를 돌려준다. 문장 고르기로 넘기면 다른 숫자를 답할 수 있다."""
    from . import table_answer  # 표 계산을 켠 구성만 형태소 분석 패키지가 필요하다

    index = next(iter(art.bm25.values()), None)
    chunks = table_answer.table_chunks(question, [m for e in evidence for m in e.member_ids()], index, art.corpus)
    got, withheld = table_answer.resolve(question, chunks, art.corpus)
    if withheld is not None:
        return _withhold(withheld.cells, art), list(evidence)
    if got is None:
        return None
    items = list(evidence)
    support: dict[str, list[str]] = {}
    for cid in dict.fromkeys(c.chunk_id for c in got.cells):
        owner = next((e.chunk_id for e in items if cid in e.member_ids()), None)
        if owner is None:
            items.append(gen.EvidenceItem(cid, answer_evidence.evidence_text(art.corpus[cid])))
            owner = cid
        support.setdefault(owner, []).append(cid)
    detail = {
        "operation": got.op,
        "label": TABLE_OPS[got.op],
        "result": got.text,
        "formula": got.formula,
        "unit": got.unit,
        "document": art.corpus[got.cells[0].chunk_id].meta.get("document"),
        "cells": [
            {"address": c.address, "row": c.label, "column": c.head, "value": c.text, "chunk_id": c.chunk_id}
            for c in got.cells[:40]
        ],
        "match": round(got.score, 3),
        "other_documents": got.others,
    }
    text = got.text + (f" (단위: {got.unit})" if got.unit else "")
    lines = [text, f"계산: {got.formula}" if got.op != "lookup" else f"표의 칸: {got.formula}"]
    return gen.GenResult("\n".join(lines), list(support), "answered", notes={"table": detail}, support=support), items


def _withhold(cells: Sequence[tuple[str, str]], art: engine.Artifacts) -> gen.GenResult:
    """확인되지 않은 칸 때문에 보류한 결과. 읽은 값과 원문 값을 함께 남긴다."""
    views = []
    for cid, address in cells[:5]:
        for c in art.corpus[cid].meta.get("cells") or []:
            if isinstance(c, dict) and (c.get("address") or (c.get("cell_ref") or {}).get("address")) == address:
                picked = {k: c.get(k) for k in ("value", "field", "evidence_state", "conflict")}
                views.append({"address": address, "chunk_id": cid, **picked})
                break
    first = views[0] if views else {"address": cells[0][1], "value": None}
    both = first.get("conflict") or {}
    if both.get("source"):
        reason = (
            f"읽은 값과 원문이 달라 보류했어요 — {first['address']} 칸: 읽은 값 {both['read']}, 원문 {both['source']}"
        )
    else:
        reason = f"표에서 찾은 칸을 아직 확인하지 못해 보류했어요 — {first['address']} 칸을 원본에서 확인하세요"
    guard = {"state": first.get("evidence_state") or "REVIEW", "kind": "unverified", "cells": views, "expected": []}
    held = [{"chunk_id": cid, "address": address} for cid, address in cells]
    return gen.GenResult(None, [], "abstained", notes={"reason": reason, "number_guard": guard, "withheld_cells": held})


def _guard_reason(found: dict[str, Any]) -> str:
    token, cell = found["token"], found["cells"][0]
    if "asked_years" in found:
        asked = ", ".join(map(str, found["asked_years"]))
        where = cell["column"] or cell["row"]
        return f"물은 연도({asked})의 값이 아니라 보류했어요 — {token}은 표에서 '{where}' 칸의 값이에요"
    if found["kind"] == "unverified":
        return f"확인하지 못한 칸의 값이라 보류했어요 — {token}({cell['address']})을 원본에서 확인하세요"
    right = found["expected"][0]
    value = right["value"] + (f" {right['unit']}" if right.get("unit") else "")
    return f"표의 값과 달라 보류했어요 — 답은 {token}, 표의 {right['address']} 칸은 {value}이에요"


def _without_wrong_period(
    question: str, res: gen.GenResult, chunks: Sequence[str], art: engine.Artifacts
) -> gen.GenResult | None:
    """고른 문장 가운데 다른 해의 값을 말한 문장만 뺀 답. 물은 해의 값이 남지 않으면 None.

    남긴 문장이 뺀 문장만큼 질문과 맞아야 한다. 덜 맞는 줄의 값으로 바꿔 답하지 않는다."""
    from . import period_guard

    kept, dropped = [], []
    for s in res.sentences:
        found = period_guard.wrong_period(question, s[1], chunks, art.corpus)
        if found is None:
            kept.append(s)
        else:
            dropped.append((s[0], found))
    if not kept or not dropped:
        return None
    least = max(share for share, _ in dropped)
    if not any(s[0] >= least and period_guard.says_asked_period(question, s[1], chunks, art.corpus) for s in kept):
        return None
    out = gen.from_sentences(kept, {**res.notes, "excluded_numbers": [f for _, f in dropped]})
    return out if period_guard.wrong_period(question, out.answer or "", chunks, art.corpus) is None else None


def stop_unverified_number(
    question: str,
    res: gen.GenResult,
    evidence: Sequence[gen.EvidenceItem],
    art: engine.Artifacts,
    *,
    generated: bool,
) -> gen.GenResult:
    """추출형·생성형 답이 함께 거치는 숫자 확인. 어긋나면 답 대신 양쪽 값을 남기고 보류한다.

    표에서 계산한 답은 이미 확인한 칸만 썼으므로 다시 보지 않는다. 표가 없는 문서면 아무것도 하지 않는다."""
    if res.status != "answered" or not res.answer or "table" in res.notes:
        return res
    from . import period_guard, table_answer

    members = [m for e in evidence for m in e.member_ids() if m in art.corpus]
    index = next(iter(art.bm25.values()), None)
    chunks = table_answer.table_chunks(question, members, index, art.corpus)
    found = None
    if generated:  # 생성한 답은 근거로 준 문서의 표하고만 견준다
        docs = {art.corpus[m].meta.get("document_id") for m in members}
        near = [c for c in chunks if art.corpus[c].meta.get("document_id") in docs]
        texts = [t for e in evidence for t in (e.text, *(text for _, text in e.members))]
        found = period_guard.wrong_number(question, res.answer, near, art.corpus, texts)
    found = found or period_guard.wrong_period(question, res.answer, chunks, art.corpus)
    if found is None:
        return res
    if not generated and (rest := _without_wrong_period(question, res, chunks, art)) is not None:
        return rest
    kept = {k: v for k, v in res.notes.items() if k != "reason"}
    return gen.GenResult(None, [], "abstained", notes={**kept, "reason": _guard_reason(found), "number_guard": found})


def reader_of(p: Any, factory: ReaderFactory) -> PolicyReader | None:
    """노드 설정의 판독기. 꺼져 있으면 None. 문턱을 직접 정했으면 그 값을 쓴다."""
    if p.reader_gate == "off":
        return None
    reader = factory(p.reader_gate)
    if p.reader_threshold > 0:
        return replace(reader, policy=replace(reader.policy, threshold=p.reader_threshold))
    return reader


def extractive(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    p: Any,
    reader: PolicyReader | None = None,
    checkpoint: Checkpoint | None = None,
) -> tuple[gen.GenResult, GateDecision | None]:
    """추출형 답. 판독기가 있으면 판정을 함께 돌려준다."""
    if reader is None:
        res = gen.extractive(
            question,
            evidence,
            p.max_sentences,
            p.min_overlap,
            deduplicate=p.deduplicate,
            rare_terms=p.rare_terms,
        )
        return res, None
    return reader.answer(
        question,
        evidence,
        max_sentences=p.max_sentences,
        min_overlap=p.min_overlap,
        deduplicate=p.deduplicate,
        rare_terms=p.rare_terms,
        checkpoint=checkpoint,
    )


def packaged_reader(root: Path, expected: dict[str, Any], language: str) -> PolicyReader:
    """내보낸 패키지의 models 폴더에서 판독기를 만든다. manifest와 다른 파일은 쓰지 않는다."""
    for m in reader_files(language):
        if installed_files(root / m.id, m.revision, m.files) != expected.get(m.id):
            raise ValueError("Reader Gate model missing or different from the export manifest. Run prepare_models.py")
    return load_policy_reader(root, language)


def portable(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    p: Any,
    factory: ReaderFactory,
    llm: Callable[[], gen.GenResult] | None = None,
    art: engine.Artifacts | None = None,
) -> gen.GenResult:
    """내보낸 패키지의 답. llm이 없으면 추출형, 있으면 판독기가 연 질문에만 LLM을 부른다.

    표 계산이 검색 근거 밖의 칸을 썼으면 evidence(목록)에 그 청크를 더한다."""
    if llm is None and p.tables and art is not None and (found := table(question, evidence, art)) is not None:
        if isinstance(evidence, list):
            evidence[:] = found[1]
        return found[0]
    reader = reader_of(p, factory)
    if llm is None:
        res = extractive(question, evidence, p, reader)[0]
        return stop_unverified_number(question, res, evidence, art, generated=False) if art is not None else res
    if reader is not None:
        closed, _ = reader.judge(question, evidence)
        if closed is not None:
            return closed
    res = llm()
    return stop_unverified_number(question, res, evidence, art, generated=True) if art is not None else res
