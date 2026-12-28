"""Conservative fifth-position evidence repair experiment; no production changes."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import re
import time
from pathlib import Path
from statistics import mean
from typing import Any

from studio_generalization import write
from studio_hotpot_audit import FILE, REPO, REVISION, SAMPLE, graph, inputs

from rag_studio.application import model_library, pipelines
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import engine
from rag_studio.runtime.dense import hub_file

ENTITY = re.compile(r"\b[A-Z][A-Za-z0-9'-]*(?:\s+[A-Z][A-Za-z0-9'-]*){0,4}\b")
COMPARISON = re.compile(r"\b(?:both|either|earlier|later|first|older|younger|same|different|versus|than)\b", re.I)
RELATION = re.compile(r"\b(?:who|which|whose|where|what)\b", re.I)
STOP = {"what", "which", "who", "whose", "when", "where", "why", "how", "did", "was", "were", "is", "are"}


def norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def mention(phrase: str, text: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {norm(text)} "


def anchor_phrases(question: str) -> list[str]:
    return list(
        dict.fromkeys(
            value
            for match in ENTITY.finditer(question)
            if (value := norm(match.group())) not in STOP and len(value) >= 4
        )
    )


def repair(question: str, ranked: list[str], texts: dict[str, str], method: str) -> tuple[list[str], str | None]:
    base = ranked[:5]
    if len(base) < 5:
        return base, None
    tail = ranked[5:15]
    titles = {cid: norm(texts[cid].split("\n", 1)[0]) for cid in ranked[:15]}
    candidate = None
    if method == "anchor" and COMPARISON.search(question):
        anchors = anchor_phrases(question)
        if len(anchors) >= 2:
            missing = [a for a in anchors if not any(mention(a, texts[cid]) for cid in base)]
            candidate = next((cid for cid in tail if any(mention(a, titles[cid]) for a in missing)), None)
    elif method == "bridge" and RELATION.search(question):
        body = texts[base[0]].split("\n", 1)[-1]
        candidate = next(
            (
                cid
                for cid in tail
                if (len(titles[cid].split()) >= 2 or len(titles[cid]) >= 7)
                and mention(titles[cid], body)
                and not mention(titles[cid], question)
                and not any(mention(titles[cid], texts[top]) for top in base[1:])
            ),
            None,
        )
    if candidate is None:
        return base, None
    return [*base[:4], candidate], candidate


def score(ids: list[str], gold: set[str]) -> dict[str, float]:
    ideal = sum(1 / math.log2(i + 2) for i in range(min(5, len(gold))))
    dcg = sum(1 / math.log2(i + 2) for i, cid in enumerate(ids) if cid in gold)
    return {
        "ndcg5": dcg / ideal,
        "recall5": len(set(ids) & gold) / len(gold),
        "all5": float(gold <= set(ids)),
    }


def compare(before: list[dict], after: list[dict]) -> dict[str, Any]:
    if [r["id"] for r in before] != [r["id"] for r in after]:
        raise ValueError("query IDs differ")
    result = {}
    for key in ("ndcg5", "recall5", "all5"):
        delta = [b[key] - a[key] for a, b in zip(before, after, strict=True)]
        result[key] = {
            "before": mean(a[key] for a in before),
            "after": mean(b[key] for b in after),
            "delta": mean(delta),
            "worsened": sum(d < -1e-12 for d in delta),
            "improved": sum(d > 1e-12 for d in delta),
        }
    result["triggered"] = sum(row["repair"] is not None for row in after)
    return result


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    file = Path(hub_file(REPO, FILE, REVISION, args.cache, repo_type="dataset"))
    with file.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    rows = importlib.import_module("pyarrow.parquet").read_table(file).to_pylist()
    if len(rows) != 7405 or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("unexpected public data")
    ordered = sorted(rows, key=lambda r: hashlib.sha256(("rs-hotpot-audit-v1:" + r["id"]).encode()).hexdigest())
    manifest = model_library.download(args.models)
    pipelines.configure_models(args.models)
    base = graph("dense_hybrid")
    raw = base.model_dump(mode="json")
    next(n for n in raw["nodes"] if n["id"] == "fuse")["params"]["top"] = 20
    wide = PipelineSpec.model_validate(raw)
    report: dict[str, Any] = {
        "revision": REVISION,
        "source_sha256": digest,
        "model": manifest,
        "scope": "public validation, original 128 and disjoint next 128; not blind test",
        "automatic_activation": False,
        "groups": {},
    }
    for label, selection in (("original", ordered[:SAMPLE]), ("new", ordered[SAMPLE : 2 * SAMPLE])):
        corpus, cases = inputs(selection)
        art = engine.build_offline(base, corpus, pipelines.embedder_factory)
        texts = {c.id: c.text for c in corpus}
        records: dict[str, list[dict]] = {method: [] for method in ("baseline", "anchor", "bridge")}
        for qid, case in cases.items():
            start = time.perf_counter()
            hits, _, _ = engine.run_online(wide, art, case["question"], pipelines.embedder_factory)
            ranked = [h.chunk_id for h in hits]
            original, _, _ = engine.run_online(base, art, case["question"], pipelines.embedder_factory)
            if [h.chunk_id for h in original] != ranked[:5]:
                raise ValueError("wide retrieval changed original prefix")
            for method in records:
                ids, repaired = (
                    (ranked[:5], None) if method == "baseline" else repair(case["question"], ranked, texts, method)
                )
                if ids[:4] != ranked[:4] or len(ids) != len(set(ids)) or not set(ids) <= set(ranked):
                    raise ValueError("unsafe evidence repair")
                # Gold only enters evaluation here.
                records[method].append(
                    {
                        "id": qid,
                        "ranked": ids,
                        "repair": repaired,
                        "type": case["type"],
                        **score(ids, set(case["gold"])),
                        "ms": (time.perf_counter() - start) * 1000,
                    }
                )
        comparisons = {method: compare(records["baseline"], records[method]) for method in ("anchor", "bridge")}
        report["groups"][label] = {"queries": len(cases), "ids": list(cases), "comparisons": comparisons}
        write(args.out / f"{label}-details.json", records)
        write(args.out / "summary.json", report)
        print(json.dumps({"group": label, **comparisons}), flush=True)
    report["accepted"] = {
        method: all(
            group["comparisons"][method]["ndcg5"]["delta"] > 0
            and group["comparisons"][method]["all5"]["delta"] >= 0
            and group["comparisons"][method]["ndcg5"]["worsened"] / group["queries"] <= 0.10
            for group in report["groups"].values()
        )
        for method in ("anchor", "bridge")
    }
    write(args.out / "summary.json", report)
    print(json.dumps({"accepted": report["accepted"], "automatic_activation": False}), flush=True)


if __name__ == "__main__":
    main()
