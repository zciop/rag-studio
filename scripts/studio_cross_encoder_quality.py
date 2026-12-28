"""Compare local cross-encoder reranking against the actual Studio E5 hybrid baseline."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import time
from pathlib import Path
from statistics import mean
from typing import Any

from studio_generalization import RELEASES, load_hf, spec_for, write

from rag_studio.application import model_library, pipelines
from rag_studio.runtime import engine
from rag_studio.runtime.cross_encoder import CrossEncoder, rerank_prefix
from rag_studio.runtime.dense import hub_file

WEIGHTS = (0.0, 0.25, 0.5, 1.0)
PREFIX = 20


def benchmark(dataset: str, cache: Path, models: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=False)
    split = RELEASES[dataset][0]
    corpus, queries, qrels, provenance = load_hf(dataset, split, cache)
    report: dict[str, Any] = {
        "status": "running",
        "dataset": dataset,
        "split": split,
        "scope": "public development only; previously exposed split; not blind test",
        "documents": len(corpus),
        "queries": len(queries),
        "provenance": provenance,
        "results": [],
    }
    summary = out / "summary.json"
    write(summary, report)
    try:
        manifest = model_library.download(models)
        if model_library.installed(models, verify=True) != manifest:
            raise ValueError("embedding model manifest mismatch")
        pipelines.configure_models(models)
        emb = pipelines.embedder_factory(model_library.MODEL)
        model_files = {
            filename: Path(hub_file(CrossEncoder.REPO, filename, CrossEncoder.REVISION, cache))
            for filename in (CrossEncoder.FILE, "tokenizer.json")
        }
        report["model"] = {
            "repo": CrossEncoder.REPO,
            "revision": CrossEncoder.REVISION,
            "sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in model_files.items()},
            "max_length": 256,
            "batch_size": 8,
            "prefix": PREFIX,
            "embedding": {"id": emb.model_id, "revision": emb.revision, "dim": emb.dim},
        }
        reranker = CrossEncoder(model_files[CrossEncoder.FILE], model_files["tokenizer.json"])
        spec = spec_for("dense_hybrid")
        art = engine.build_offline(spec, corpus, pipelines.embedder_factory)
        report["config_hash"] = spec.config_hash()
        rankings = {w: {} for w in WEIGHTS}
        times = []
        for i, (qid, question) in enumerate(queries.items(), 1):
            start = time.perf_counter()
            candidates, _, _ = engine.run_online(spec, art, question, pipelines.embedder_factory)
            retrieved = time.perf_counter()
            ids = [c.chunk_id for c in candidates]
            scores = reranker.scores(question, [art.corpus[cid].text for cid in ids[:PREFIX]])
            ended = time.perf_counter()
            if len(scores) != min(PREFIX, len(ids)):
                raise ValueError("rerank output count mismatch")
            for w in WEIGHTS:
                ranked = rerank_prefix(ids, scores, w)
                if len(ranked) != len(ids) or set(ranked) != set(ids):
                    raise ValueError("candidate set changed")
                rankings[w][qid] = ranked
            times.append(((retrieved - start) * 1000, (ended - retrieved) * 1000))
            if i % 20 == 0 or i == len(queries):
                print(f"{dataset}: {i}/{len(queries)} queries", flush=True)

        def p95(vals):
            ordered = sorted(vals)
            return ordered[math.ceil(len(ordered) * 0.95) - 1]

        report["retrieval_p95_ms"] = p95([x[0] for x in times])
        report["rerank_p95_ms"] = p95([x[1] for x in times])
        report["combined_p95_ms"] = p95([a + b for a, b in times])
        scorer = importlib.import_module("pytrec_eval").RelevanceEvaluator(qrels, {"ndcg_cut.10", "recall.10"})
        baseline = {}
        ordered = sorted(queries, key=lambda q: (hashlib.sha256(("rs-cross-v1:" + q).encode()).hexdigest(), q))
        cut = round(len(ordered) * 0.7)
        tune, confirm = ordered[:cut], ordered[cut:]
        report["partition"] = {"tuning": tune, "confirmation": confirm}
        for w in WEIGHTS:
            run = {qid: {cid: 1 / rank for rank, cid in enumerate(ids, 1)} for qid, ids in rankings[w].items()}
            scored = scorer.evaluate(run)
            details = {}
            for qid, judgments in qrels.items():
                ranked = rankings[w][qid][:10]
                ideal = sorted(judgments.values(), reverse=True)[:10]
                dcg = sum(judgments.get(cid, 0) / math.log2(i + 2) for i, cid in enumerate(ranked))
                idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
                val = dcg / idcg if idcg else 0.0
                if not math.isclose(val, scored.get(qid, {}).get("ndcg_cut_10", 0.0), abs_tol=1e-12):
                    raise ValueError("independent score mismatch")
                details[qid] = {
                    "ndcg": val,
                    "recall": float(scored.get(qid, {}).get("recall_10", 0.0)),
                    "gold_missing": [cid for cid, rel in judgments.items() if rel > 0 and cid not in ranked],
                }
            if w == 0:
                baseline = details

            def paired(ids, details=details, baseline=baseline):
                deltas = [details[q]["ndcg"] - baseline[q]["ndcg"] for q in ids]
                return {
                    "delta": mean(deltas),
                    "worsened": sum(x < -1e-12 for x in deltas),
                    "regression_ratio": sum(x < -1e-12 for x in deltas) / len(deltas),
                    "improved": sum(x > 1e-12 for x in deltas),
                }

            row = {
                "weight": w,
                "ndcg_at_10": mean(x["ndcg"] for x in details.values()),
                "recall_at_10": mean(x["recall"] for x in details.values()),
                "tuning": paired(tune),
                "confirmation": paired(confirm),
                "all": paired(ordered),
                "independent_ndcg_parity": True,
            }
            write(out / f"weight-{w}.json", details)
            report["results"].append(row)
            write(summary, report)
            print(json.dumps(row), flush=True)
        eligible = [
            r for r in report["results"] if r["tuning"]["delta"] > 1e-12 and r["tuning"]["regression_ratio"] <= 0.1
        ]
        selected = max(eligible, key=lambda r: r["tuning"]["delta"], default=None)
        report["selected"] = selected
        report["confirmed_improvement"] = bool(
            selected
            and selected["confirmation"]["delta"] > 1e-12
            and selected["confirmation"]["regression_ratio"] <= 0.1
            and selected["all"]["delta"] > 1e-12
        )
        report["status"] = "passed"
        print(json.dumps({"selected": selected, "confirmed_improvement": report["confirmed_improvement"]}), flush=True)
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        write(summary, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=sorted(RELEASES), required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    benchmark(args.dataset, args.cache, args.models, args.out)


if __name__ == "__main__":
    main()
