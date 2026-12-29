"""Compare protected real-data graphs across old/new runtime on the same runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from statistics import mean
from typing import Any

from studio_cross_graph_quality import graph as cross_graph
from studio_generalization import RELEASES, load_hf, spec_for, write
from studio_hotpot_audit import evaluate_one, graph, inputs, read_rows

from rag_studio.application import model_library, pipelines
from rag_studio.runtime import engine

REFERENCE = "ea297eb97641f4e47b1d193f1a961c95259d22cb"


def rank_rows(spec, art, queries, qrels, k: int) -> dict[str, Any]:
    rows = {}
    for qid, question in queries.items():
        start = time.perf_counter()
        hits, _, _ = engine.run_online(
            spec, art, question, pipelines.embedder_factory, cross_encoder=pipelines.cross_factory
        )
        elapsed = (time.perf_counter() - start) * 1000
        ranked = [c.chunk_id for c in hits[:k]]
        if len(ranked) != len(set(ranked)) or not set(ranked) <= art.corpus.keys():
            raise ValueError("invalid ranking")
        grades = qrels[qid]
        gold = {cid for cid, grade in grades.items() if grade > 0}
        ideal = sum(v / math.log2(i + 2) for i, v in enumerate(sorted(grades.values(), reverse=True)[:k]))
        dcg = sum(grades.get(cid, 0) / math.log2(i + 2) for i, cid in enumerate(ranked))
        rows[qid] = {
            "ranked": ranked,
            "ndcg": dcg / ideal if ideal else 0.0,
            "recall": len(gold & set(ranked)) / len(gold) if gold else 0.0,
            "ms": elapsed,
        }
    return rows


def measure(args) -> None:
    runtime = Path(engine.__file__).resolve()
    if not runtime.is_relative_to(args.runtime_root.resolve()):
        raise ValueError(f"wrong runtime: {runtime}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "dataset": args.dataset,
        "runtime_sha256": hashlib.sha256(runtime.read_bytes()).hexdigest(),
        "protected": {},
    }
    model = model_library.download(args.models)
    pipelines.configure_models(args.models)
    report["model"] = model
    if args.dataset == "hotpot":
        source, digest = read_rows(args.cache)
        corpus, cases = inputs(source)
        report["provenance"] = {"file_sha256": digest, "ids": list(cases)}
        for name in ("bm25", "decompose", "adaptive", "multihop", "dense_hybrid"):
            spec = graph(name)
            art = engine.build_offline(spec, corpus, pipelines.embedder_factory)
            rows = {qid: evaluate_one(spec, art, case, qid) for qid, case in cases.items()}
            report["protected"][name] = {"config": spec.config_hash(), "rows": rows}
            print(f"{args.dataset} {name}: {len(rows)}", flush=True)
    else:
        corpus, queries, qrels, provenance = load_hf(args.dataset, RELEASES[args.dataset][0], args.cache)
        report["provenance"] = provenance
        report["cross_model"] = model_library.download_cross(args.models)
        k = 10 if args.dataset == "scifact" else 30
        configs = {
            "bm25": spec_for("bm25"),
            "sparse_hybrid": spec_for("sparse_hybrid"),
            "dense": spec_for("dense"),
            "dense_hybrid": spec_for("dense_hybrid"),
            "tuned_rrf": cross_graph(k, None),
            "tuned_cross": cross_graph(k, 0.25),
        }
        art = None
        for name, spec in configs.items():
            if art is None or art.offline_hash != spec.config_hash("offline"):
                art = engine.build_offline(spec, corpus, pipelines.embedder_factory)
            rows = rank_rows(spec, art, queries, qrels, 10)
            report["protected"][name] = {"config": spec.config_hash(), "rows": rows}
            print(f"{args.dataset} {name}: {len(rows)}", flush=True)
    write(args.out, report)


def paired(left: dict, right: dict, key: str) -> dict[str, Any]:
    if not left or left.keys() != right.keys():
        raise ValueError("paired query IDs differ")
    deltas = {qid: right[qid][key] - row[key] for qid, row in left.items()}
    if not all(math.isfinite(row[key]) and 0 <= row[key] <= 1 for rows in (left, right) for row in rows.values()):
        raise ValueError("invalid metric")
    if not all(math.isfinite(d) for d in deltas.values()):
        raise ValueError("nonfinite metric")
    return {
        "queries": len(left),
        "before": mean(row[key] for row in left.values()),
        "after": mean(row[key] for row in right.values()),
        "delta": mean(deltas.values()),
        "worse_ids": [qid for qid, d in deltas.items() if d < -1e-12],
        "improved_ids": [qid for qid, d in deltas.items() if d > 1e-12],
        "changed_ranking_ids": [qid for qid, row in left.items() if row["ranked"] != right[qid]["ranked"]],
    }


def compare(old: dict, new: dict) -> dict[str, Any]:
    for key in ("dataset", "provenance", "model", "cross_model"):
        if old.get(key) != new.get(key):
            raise ValueError(f"comparison input mismatch: {key}")
    expected = {
        "hotpot": ({"bm25", "decompose", "adaptive", "multihop", "dense_hybrid"}, 128),
        "nfcorpus": ({"bm25", "sparse_hybrid", "dense", "dense_hybrid", "tuned_rrf", "tuned_cross"}, 324),
        "scifact": ({"bm25", "sparse_hybrid", "dense", "dense_hybrid", "tuned_rrf", "tuned_cross"}, 809),
    }
    graphs, count = expected[old["dataset"]]
    if old["protected"].keys() != graphs or new["protected"].keys() != graphs:
        raise ValueError("protected graph coverage differs")
    hotpot = old["dataset"] == "hotpot"
    keys = ("ndcg5", "recall5", "all5") if hotpot else ("ndcg", "recall")
    report: dict[str, Any] = {"dataset": old["dataset"], "protected": {}, "passed": True}
    for name, left in old["protected"].items():
        right = new["protected"][name]
        if left["config"] != right["config"]:
            raise ValueError(f"protected graph config changed: {name}")
        if len(left["rows"]) != count or len(right["rows"]) != count:
            raise ValueError(f"protected query coverage differs: {name}")
        scores = {key: paired(left["rows"], right["rows"], key) for key in keys}
        passed = all(
            not (row["worse_ids"] or row["improved_ids"] or row["changed_ranking_ids"]) for row in scores.values()
        )
        report["protected"][name] = {"passed": passed, "scores": scores}
        report["passed"] &= passed
    return report


def main() -> None:
    if "--checklist" in sys.argv:  # 출시 전 전체 회귀 목록. 옛 런타임과 함께 쓰는 비교에는 필요 없어 여기서만 부른다
        from studio_release_checklist import main as checklist

        sys.exit(checklist([a for a in sys.argv[1:] if a != "--checklist"]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=(*RELEASES, "hotpot"))
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--models", type=Path)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--compare", nargs=2, type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.compare:
        old, new = [json.loads(p.read_text(encoding="utf-8")) for p in args.compare]
        result = compare(old, new)
        write(args.out, result)
        for name, row in result["protected"].items():
            print(json.dumps({"protected": name, **row}), flush=True)
        sys.exit(0 if result["passed"] else 1)
    measure(args)


if __name__ == "__main__":
    main()
