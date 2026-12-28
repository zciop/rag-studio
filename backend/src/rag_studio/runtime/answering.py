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
    """표 질문이면 칸을 찾아 계산한 답과, 쓴 칸의 청크를 더한 근거. 맞는 칸을 확신하지 못하면 None."""
    from . import table_answer  # 표 계산을 켠 구성만 형태소 분석 패키지가 필요하다

    index = next(iter(art.bm25.values()), None)
    chunks = table_answer.table_chunks(question, [m for e in evidence for m in e.member_ids()], index, art.corpus)
    got = table_answer.answer(question, chunks, art.corpus)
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


def stop_wrong_period(
    question: str, res: gen.GenResult, evidence: Sequence[gen.EvidenceItem], art: engine.Artifacts
) -> gen.GenResult:
    """문장에서 고른 답의 숫자가 표에서 물은 해가 아닌 칸이면 보류한다. 표에서 계산한 답은 이미 연도를 맞췄다."""
    from . import period_guard, table_answer

    if res.status != "answered" or not res.answer or "table" in res.notes:
        return res
    index = next(iter(art.bm25.values()), None)
    chunks = table_answer.table_chunks(question, [m for e in evidence for m in e.member_ids()], index, art.corpus)
    found = period_guard.wrong_period(question, res.answer, chunks, art.corpus)
    if found is None:
        return res
    year = found["cells"][0]["column"] or found["cells"][0]["row"]
    asked = ", ".join(map(str, found["asked_years"]))
    reason = f"물은 연도({asked})의 값이 아니라 보류했어요 — {found['token']}은 표에서 '{year}' 칸의 값이에요"
    kept = {k: v for k, v in res.notes.items() if k != "reason"}
    return gen.GenResult(None, [], "abstained", notes={**kept, "reason": reason, "number_guard": found})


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
        return stop_wrong_period(question, res, evidence, art) if p.tables and art is not None else res
    if reader is not None:
        closed, _ = reader.judge(question, evidence)
        if closed is not None:
            return closed
    return llm()
