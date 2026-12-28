"""구성 하나를 색인하고 질문을 돌려 보는 로컬 실행기. 기록을 남기지 않고 외부를 부르지 않는다."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import answer_evidence, answering, engine
from . import generate as gen
from .nodes import params_of


def no_reader(language: str) -> Any:
    raise ValueError(f"reader gate is not used here: {language}")


@dataclass(frozen=True)
class Outcome:
    result: gen.GenResult
    evidence: tuple[str, ...]  # 근거로 준 청크, 순위 순서
    cited: tuple[str, ...]


@dataclass
class Runner:
    """spec에는 answer.extractive 노드가 있어야 한다."""

    spec: Any
    art: engine.Artifacts
    embedders: Any = None
    cross_encoder: Any = None

    def ask(self, question: str) -> Outcome:
        kwargs = {"cross_encoder": self.cross_encoder} if self.cross_encoder is not None else {}
        args = (self.embedders,) if self.embedders is not None else ()
        cands, _, notes = engine.run_online(self.spec, self.art, question, *args, **kwargs)
        node = next(n for n in self.spec.nodes if n.type == "answer.extractive" and n.id in self.spec.lanes.online)
        p: Any = params_of(self.spec, node.id)
        rewritten = next((n["question"] for n in notes if n["kind"] == "answer_query"), question)
        evidence = answer_evidence.collect(cands, self.art, notes, p.evidence_k)
        pull = not engine.filtered(self.spec)
        res = answering.portable(rewritten, evidence, p, no_reader, art=self.art, pull=pull)
        members = tuple(dict.fromkeys(m for e in evidence for m in e.member_ids()))
        return Outcome(res, members, tuple(res.citations))


def with_answer(raw: dict[str, Any], *, tables: bool) -> dict[str, Any]:
    """검색 구성 끝에 근거 문장 추출 답변을 붙인 사본."""
    sink = raw["lanes"]["online"][-1]
    question = next((n["id"] for n in raw["nodes"] if n["type"] == "query.input"), "q")
    node = {"id": "first_answer", "type": "answer.extractive", "params": {"tables": True} if tables else {}}
    return {
        **raw,
        "nodes": [*raw["nodes"], node],
        "edges": [*raw["edges"], [sink, "first_answer"], [question, "first_answer"]],
        "lanes": {**raw["lanes"], "online": [*raw["lanes"]["online"], "first_answer"]},
    }


def bm25_spec(tokenizer: str, *, tables: bool = True, k: int = 10) -> dict[str, Any]:
    """문항 확인에 쓰는 기준 구성. 추천 구성과 상관없이 늘 같다."""
    raw = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {"tokenizer": tokenizer}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": k}},
        ],
        "edges": [["src", "bm25_idx"], ["bm25_idx", "bm25"], ["q", "bm25"]],
        "lanes": {"offline": ["src", "bm25_idx"], "online": ["q", "bm25"]},
    }
    return with_answer(raw, tables=tables)


def build(spec: Any, corpus: Sequence[engine.ChunkRecord], embedders: Any = None) -> engine.Artifacts:
    art = engine.new_artifacts(spec, corpus)
    for nid in engine.offline_order(spec):
        engine.build_node(spec, nid, art, *((embedders,) if embedders is not None else ()))
    return art
