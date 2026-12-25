"""답변 노드의 추출형 답과 Reader Gate를 한 곳에서 실행한다. Studio·내보내기·MCP가 같은 코드를 쓴다."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import generate as gen
from .cross_encoder import installed_files
from .reader_gate import GateDecision
from .reader_onnx import PolicyReader, load_policy_reader, reader_files

ReaderFactory = Callable[[str], PolicyReader]
Checkpoint = Callable[[], None]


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
) -> gen.GenResult:
    """내보낸 패키지의 답. llm이 없으면 추출형, 있으면 판독기가 연 질문에만 LLM을 부른다."""
    reader = reader_of(p, factory)
    if llm is None:
        return extractive(question, evidence, p, reader)[0]
    if reader is not None:
        closed, _ = reader.judge(question, evidence)
        if closed is not None:
            return closed
    return llm()
