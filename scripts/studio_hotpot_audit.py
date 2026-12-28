"""Public HotpotQA distractor audit: exact Studio graph, no gold injected into retrieval."""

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

from studio_generalization import api_smoke, spec_for, write

from rag_studio.application import model_library, pipelines
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import engine, generate
from rag_studio.runtime.dense import hub_file

REPO = "hotpotqa/hotpot_qa"
REVISION = "1908d6afbbead072334abe2965f91bd2709910ab"
FILE = "distractor/validation-00000-of-00001.parquet"
SAMPLE = 128
CANDIDATES = ("bm25", "decompose", "adaptive", "multihop", "dense_hybrid")


def graph(kind: str) -> PipelineSpec:
    raw = spec_for("dense_hybrid" if kind == "dense_hybrid" else "bm25").model_dump(mode="json")
    bm = next(n for n in raw["nodes"] if n["id"] == "bm")
    bm["params"]["k"] = 20 if kind == "dense_hybrid" else 5
    if kind == "dense_hybrid":
        next(n for n in raw["nodes"] if n["id"] == "de")["params"]["k"] = 20
        next(n for n in raw["nodes"] if n["id"] == "fuse")["params"]["top"] = 5
    elif kind in ("adaptive", "multihop"):
        bm["type"] = f"retrieve.{kind}"
        bm["params"].update({"min_hits": 3, "focus_codes": True} if kind == "adaptive" else {"max_hops": 3})
    elif kind == "decompose":
        raw["nodes"].append({"id": "split", "type": "query.decompose", "params": {"max_queries": 3}})
        raw["edges"].remove(["q", "bm"])
        raw["edges"] += [["q", "split"], ["split", "bm"]]
        raw["lanes"]["online"].append("split")
    return PipelineSpec.model_validate(raw)


def read_rows(cache: Path, sample: int = SAMPLE) -> tuple[list[dict], str]:
    path = Path(hub_file(REPO, FILE, REVISION, cache, repo_type="dataset"))
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    parquet = importlib.import_module("pyarrow.parquet")
    rows = parquet.read_table(path).to_pylist()
    if len(rows) != 7405 or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("unexpected validation release")
    selected = sorted(rows, key=lambda row: hashlib.sha256(("rs-hotpot-audit-v1:" + row["id"]).encode()).hexdigest())
    if not 1 <= sample <= len(selected):
        raise ValueError("invalid audit sample size")
    return selected[:sample], digest


def validate_gold(rows: list[dict], *, sentence_level: bool) -> tuple[list[dict], list[dict]]:
    """Report annotation defects; never substitute gold or replace a sampled question."""
    eligible, issues = [], []
    for row in rows:
        context = row["context"]
        titles, sentences = context["title"], context["sentences"]
        facts = row["supporting_facts"]
        ft, fi = facts["title"], facts["sent_id"]
        reasons = []
        if len(titles) != len(sentences) or len(set(titles)) != len(titles):
            reasons.append("ambiguous_context")
        if not ft or len(ft) != len(fi) or any(t not in titles for t in ft):
            reasons.append("invalid_document_gold")
        if not reasons and any(not 0 <= i < len(sentences[titles.index(t)]) for t, i in zip(ft, fi, strict=True)):
            reasons.append("invalid_sentence_gold")
        exclude = any(reason != "invalid_sentence_gold" or sentence_level for reason in reasons)
        if reasons:
            issues.append({"id": row["id"], "reasons": reasons, "excluded": exclude})
        if not exclude:
            eligible.append(row)
    return eligible, issues


def inputs(
    rows: list[dict], *, document_gold_only: bool = False
) -> tuple[list[engine.ChunkRecord], dict[str, dict[str, Any]]]:
    corpus: dict[str, engine.ChunkRecord] = {}
    cases = {}
    for row in rows:
        context = row["context"]
        titles = context["title"]
        if len(set(titles)) != len(titles):
            raise ValueError("ambiguous context title")
        by_title = {}
        for title, sentences in zip(titles, context["sentences"], strict=True):
            text = title + "\n" + " ".join(sentences)
            cid = hashlib.sha256(text.encode()).hexdigest()
            corpus.setdefault(cid, engine.ChunkRecord(cid, text))
            by_title[title] = cid
        # Supporting facts are kept separately from the input graph.
        facts = row["supporting_facts"]
        for title, idx in zip(facts["title"], facts["sent_id"], strict=True):
            if title not in by_title or (
                not document_gold_only and not 0 <= idx < len(context["sentences"][titles.index(title)])
            ):
                raise ValueError("invalid supporting fact")
        gold = sorted({by_title[title] for title in facts["title"]})
        if not gold:
            raise ValueError("missing supporting documents")
        cases[row["id"]] = {
            "question": row["question"],
            "answer": row["answer"],
            "type": row["type"],
            "context_ids": list(by_title.values()),
            "gold": gold,
        }
    return sorted(corpus.values(), key=lambda doc: doc.id), cases


def aggregate(details: list[dict]) -> dict[str, Any]:
    return {
        "queries": len(details),
        "support_recall_at_3": mean(d["recall3"] for d in details),
        "all_support_at_3": mean(d["all3"] for d in details),
        "support_recall_at_5": mean(d["recall5"] for d in details),
        "all_support_at_5": mean(d["all5"] for d in details),
        "ndcg_at_5": mean(d["ndcg5"] for d in details),
        "extra_search_rate": mean(d["extra_search"] for d in details),
        "extractive_answer_containment": (
            mean(d["answer_contains"] for d in details if d["answer_contains"] is not None)
            if any(d["answer_contains"] is not None for d in details)
            else None
        ),
        "answer_containment_eligible": sum(d["answer_contains"] is not None for d in details),
        "p95_ms": sorted(d["ms"] for d in details)[math.ceil(len(details) * 0.95) - 1],
    }


def evaluate_one(spec, art, case: dict[str, Any], qid: str, *, include_bridge: bool = False) -> dict[str, Any]:
    question = case["question"]
    start = time.perf_counter()
    hits, _, notes = engine.run_online(spec, art, question, pipelines.embedder_factory)
    ms = (time.perf_counter() - start) * 1000
    ids = [hit.chunk_id for hit in hits]
    gold = set(case["gold"])
    assert len(ids) == len(set(ids)) and set(ids) <= art.corpus.keys()
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(gold), 5)))
    dcg = sum(1 / math.log2(i + 2) for i, cid in enumerate(ids[:5]) if cid in gold)
    result = generate.extractive(
        question, [generate.EvidenceItem(cid, art.corpus[cid].text) for cid in ids[:5]], tokenizer="char_bigram"
    )
    answer = case["answer"].casefold().strip()
    # This is a literal containment proxy, not exact-match QA accuracy or semantic correctness.
    contains = None if answer in ("yes", "no") or not answer else answer in (result.answer or "").casefold()
    extra = any(len(n.get("steps", [])) > 1 or len(n.get("queries", [])) > 1 for n in notes)
    report = {
        "id": qid,
        "type": case["type"],
        "ranked": ids,
        "gold": sorted(gold),
        "recall3": len(gold & set(ids[:3])) / len(gold),
        "all3": gold <= set(ids[:3]),
        "recall5": len(gold & set(ids[:5])) / len(gold),
        "all5": gold <= set(ids[:5]),
        "ndcg5": dcg / ideal,
        "extra_search": extra,
        "answer_contains": contains,
        "ms": ms,
    }
    if include_bridge:
        report["bridge_decision"] = next((n for n in notes if n["kind"] == "bridge_decision"), None)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    rows, digest = read_rows(args.cache)
    corpus, cases = inputs(rows)
    report: dict[str, Any] = {
        "status": "running",
        "dataset": REPO,
        "revision": REVISION,
        "file_sha256": digest,
        "split": "distractor/validation",
        "license": "CC BY-SA 4.0",
        "scope": "fixed 128 validation rows; pooled observed passages, not fullwiki or official QA score",
        "sample_ids": list(cases),
        "unique_passages": len(corpus),
        "results": [],
    }
    write(args.out / "summary.json", report)
    model = model_library.download(args.models)
    pipelines.configure_models(args.models)
    report["embedding_model"] = model
    by_id = {doc.id: doc for doc in corpus}
    specs = {kind: graph(kind) for kind in CANDIDATES}
    # Local distractor setting uses all supplied passages, including negatives.
    # Pooled setting is harder: all selected questions' supplied passages together.
    base = specs["bm25"]
    pooled = engine.build_offline(base, corpus, pipelines.embedder_factory)
    local = {
        qid: engine.build_offline(base, [by_id[cid] for cid in case["context_ids"]]) for qid, case in cases.items()
    }
    previous: dict[str, list[dict]] = {}
    for scope in ("local", "pooled"):
        for kind in CANDIDATES:
            if scope == "local" and kind == "dense_hybrid":
                continue
            spec = specs[kind]
            shared = (
                engine.build_offline(spec, corpus, pipelines.embedder_factory) if kind == "dense_hybrid" else pooled
            )
            details = [
                evaluate_one(spec, local[qid] if scope == "local" else shared, case, qid) for qid, case in cases.items()
            ]
            if kind == "bm25":
                previous[scope] = details
            deltas = [a["ndcg5"] - b["ndcg5"] for a, b in zip(details, previous[scope], strict=True)]
            row = {
                "scope": scope,
                "candidate": kind,
                **aggregate(details),
                "by_type": {
                    name: aggregate([d for d in details if d["type"] == name])
                    for name in sorted({d["type"] for d in details})
                },
                "improved": sum(d > 1e-12 for d in deltas),
                "worsened": sum(d < -1e-12 for d in deltas),
                "config_hash": spec.config_hash(),
            }
            report["results"].append(row)
            write(args.out / f"{scope}-{kind}.json", details)
            write(args.out / "summary.json", report)
            print(json.dumps(row), flush=True)
    # This seeded upload smoke is independent of the retrieval metrics above.
    report["api_smoke"] = api_smoke(
        corpus,
        {qid: case["question"] for qid, case in cases.items()},
        {qid: {cid: 1 for cid in case["gold"]} for qid, case in cases.items()},
        "dev",
    )
    report["status"] = "passed"
    write(args.out / "summary.json", report)
    print(json.dumps({"api_smoke": report["api_smoke"], "status": report["status"]}), flush=True)


if __name__ == "__main__":
    main()
