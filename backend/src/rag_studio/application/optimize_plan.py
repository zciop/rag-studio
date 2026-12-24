"""단계별 자동 최적화가 시험할 후보. 한 번에 한 단계만 바꾸고, 좋아질지는 실측이 정한다."""

from __future__ import annotations

import copy
from typing import Any

from ..runtime import improvement_graph
from ..runtime.chunking import ChunkConfig
from ..runtime.nodes import REGISTRY, validate_spec
from .pipelines import parse_spec

STAGES = ("chunking", "embedding", "search", "rerank", "generation")
LABELS = {"chunking": "청킹", "embedding": "토큰·임베딩", "search": "검색", "rerank": "재순위", "generation": "답변"}
LEXICAL = ("index.bm25", "index.sparse")


def _set(raw: dict[str, Any], node_id: str, **params: Any) -> dict[str, Any]:
    spec = copy.deepcopy(raw)
    next(n for n in spec["nodes"] if n["id"] == node_id)["params"].update(params)
    return spec


def _value(node: dict[str, Any], name: str) -> Any:
    return node["params"].get(name, REGISTRY[node["type"]].params.model_fields[name].default)


def chunk_configs(current: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """같은 원문을 다른 크기로 자른다. 지금보다 작은 것부터 시험한다."""
    cfg = ChunkConfig(**current)
    out = []
    for size in (cfg.max_chars // 2, cfg.max_chars * 3 // 2, cfg.max_chars * 2):
        if size < 100:
            continue
        overlap = min(cfg.overlap_chars, size // 4)
        out.append((f"청크 최대 {size}자", {**current, "max_chars": size, "overlap_chars": overlap}))
    return out


def with_dense(raw: dict[str, Any], k: int, embedder: str) -> dict[str, Any] | None:
    """단어 검색 하나뿐인 구성에 의미 검색을 RRF로 더한다."""
    types = [n["type"] for n in raw["nodes"]]
    if any(t.startswith(("retrieve.", "fuse.", "index.")) and t not in ("index.bm25", "retrieve.bm25") for t in types):
        return None
    if types.count("retrieve.bm25") != 1 or types.count("index.bm25") != 1:
        return None
    spec = copy.deepcopy(raw)
    node = {n["type"]: n["id"] for n in spec["nodes"]}
    bm, source, query = node["retrieve.bm25"], node["source.snapshot"], node["query.input"]
    pool = min(100, max(2 * k, 10))
    next(n for n in spec["nodes"] if n["id"] == bm)["params"]["k"] = pool
    spec["nodes"] += [
        {"id": "opt_dense_index", "type": "index.dense", "params": {"embedder": embedder}},
        {"id": "opt_dense", "type": "retrieve.dense", "params": {"k": pool}},
        {"id": "opt_rrf", "type": "fuse.rrf", "params": {"top": pool, "cross_language": "dense"}},
    ]
    spec["edges"] = [["opt_rrf" if a == bm else a, b] for a, b in spec["edges"]]
    spec["edges"] += [
        [source, "opt_dense_index"],
        ["opt_dense_index", "opt_dense"],
        [query, "opt_dense"],
        [bm, "opt_rrf"],
        ["opt_dense", "opt_rrf"],
    ]
    spec["lanes"]["offline"].append("opt_dense_index")
    spec["lanes"]["online"] += ["opt_dense", "opt_rrf"]
    return spec


def with_cross(raw: dict[str, Any], k: int, model: str) -> dict[str, Any] | None:
    """마지막 후보 노드 뒤에 교차 인코더 재순위를 붙인다."""
    if any(n["type"].startswith("rerank.") for n in raw["nodes"]):
        return None
    base = next((v for v in improvement_graph.variants(raw, k) if v["technique"] == "rerank.lexical"), None)
    if base is None:
        return None
    spec = copy.deepcopy(base["spec"])
    added = next(n for n in spec["nodes"] if n["type"] == "rerank.lexical")
    added.update(type="rerank.cross", params={"model": model, "prefix": min(50, max(2 * k, 10)), "weight": 0.5})
    return spec


def candidates(
    raw: dict[str, Any], stage: str, k: int, *, embedders: list[str], cross_models: list[str]
) -> list[dict[str, Any]]:
    """{label, spec}. 청킹은 자료 스냅샷이 바뀌므로 chunk_configs를 쓴다."""
    out: list[dict[str, Any]] = []

    def offer(label: str, spec: dict[str, Any] | None) -> None:
        if spec is not None and spec != raw and not validate_spec(parse_spec(spec)):
            out.append({"label": label, "spec": spec})

    nodes = raw["nodes"]
    if stage == "embedding":
        lexical = [n for n in nodes if n["type"] in LEXICAL]
        for tokenizer in ("multilingual", "kiwi", "char_bigram"):
            if lexical and any(_value(n, "tokenizer") != tokenizer for n in lexical):
                spec = copy.deepcopy(raw)
                for n in spec["nodes"]:
                    if n["type"] in LEXICAL:
                        n["params"]["tokenizer"] = tokenizer
                offer(f"토크나이저 {tokenizer}", spec)
        dense = next((n for n in nodes if n["type"] == "index.dense"), None)
        for name in embedders:
            if dense is None:
                offer(f"의미 검색 추가 {name}", with_dense(raw, k, name))
            elif _value(dense, "embedder") != name:
                offer(f"임베딩 {name}", _set(raw, dense["id"], embedder=name))
    elif stage == "search":
        for n in nodes:
            if n["type"] == "index.bm25":
                for k1, b in ((0.9, 0.4), (1.6, 0.75), (1.2, 0.3)):
                    offer(f"BM25 k1={k1} b={b}", _set(raw, n["id"], k1=k1, b=b))
            elif n["type"] == "fuse.rrf":
                offer("언어가 다르면 의미 검색만", _set(raw, n["id"], cross_language="dense"))
                if any(x["type"] == "retrieve.dense" for x in nodes):
                    offer("의미 검색 비중 0.7", _set(raw, n["id"], dense_weight=0.7))
                    offer("의미 검색 비중 0.3", _set(raw, n["id"], dense_weight=0.3))
        for v in improvement_graph.variants(raw, k):
            if v["technique"] in ("retrieve.sparse", "query.expand"):
                offer(v["label"], v["spec"])
    elif stage == "rerank":
        for name in cross_models:
            offer(f"교차 인코더 재순위 {name}", with_cross(raw, k, name))
        for v in improvement_graph.variants(raw, k):
            if v["technique"] in ("rerank.lexical", "expand.parent"):
                offer(v["label"], v["spec"])
    elif stage == "generation":
        answer = next((n for n in nodes if n["type"].startswith("answer.")), None)
        if answer is not None and answer["type"] == "answer.extractive":
            for value in (0.5, 0.6, 0.7):
                offer(f"보류 기준 {value}", _set(raw, answer["id"], min_overlap=value))
            offer("답변 문장 1개", _set(raw, answer["id"], max_sentences=1))
            offer("근거 3개", _set(raw, answer["id"], evidence_k=3))
        elif answer is not None:
            offer("근거를 엄격히 따르는 프롬프트", _set(raw, answer["id"], prompt_profile="grounded"))
            offer("근거 3개", _set(raw, answer["id"], evidence_k=3))
            offer("근거 8개", _set(raw, answer["id"], evidence_k=8))
    return out
