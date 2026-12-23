"""Actual local semantic extraction audit; extracted drafts are never approved automatically."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from studio_hotpot_audit import inputs, read_rows

from rag_studio.runtime import semantic_graph


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    raw, digest = read_rows(args.cache, sample=16)
    corpus, _ = inputs(raw)
    selected = sorted(
        (c for c in corpus if 50 <= len(c.text) <= 4000),
        key=lambda c: hashlib.sha256(("semantic-v1:" + c.id).encode()).hexdigest(),
    )[:8]
    if len(selected) != 8:
        raise ValueError("insufficient source chunks")
    chunks = [
        {"id": c.id, "text": c.text, "document_id": c.id, "revision_id": c.id, "page": 1, "char_start": 0}
        for c in selected
    ]
    graph = semantic_graph.extract(chunks)
    candidate = semantic_graph.extract(chunks, mode="sentence_index")
    source = {c["id"]: c for c in chunks}
    for arm in (graph, candidate):
        for edge in arm["edges"]:
            assert edge["status"] == "unverified_draft"
            assert semantic_graph.validate_edges([edge], source[edge["chunk_id"]]) == [edge]
    assert not semantic_graph.reviewed_expansion(graph, " ".join(c["text"] for c in chunks), set(source))
    report = {
        "dataset_sha256": digest,
        "scope": "eight public HotpotQA source chunks, no answer or supporting-fact labels in extraction",
        "model": graph["model"],
        "model_digest": graph["model_digest"],
        "chunk_ids": list(source),
        "edges": graph["edges"],
        "n_edges": len(graph["edges"]),
        "candidate_edges": candidate["edges"],
        "candidate_count": len(candidate["edges"]),
        "candidate_covered_chunks": len({e["chunk_id"] for e in candidate["edges"]}),
        "covered_chunks": len({e["chunk_id"] for e in graph["edges"]}),
        "exact_span_contract": True,
        "semantic_truth_reviewed": False,
        "automatic_promotion": False,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("edges", "candidate_edges")}, ensure_ascii=False))
    if not graph["edges"] or not candidate["edges"]:
        raise ValueError("baseline or candidate produced no valid relation drafts")
    assert not semantic_graph.reviewed_expansion(candidate, " ".join(c["text"] for c in chunks), set(source))


if __name__ == "__main__":
    main()
