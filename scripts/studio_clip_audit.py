"""Public ChartQA retrieval audit; gold image indices never enter the model."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import tempfile
import time
from pathlib import Path

from PIL import Image
from studio_hotpot_audit import graph

from rag_studio.adapters import visual_retrieval
from rag_studio.adapters.parsers import parse
from rag_studio.application.visual_search import fuse_pages
from rag_studio.runtime import engine
from rag_studio.runtime.dense import hub_file
from rag_studio.storage.files import LocalFileStore

REPO = "HuggingFaceM4/ChartQA"
REVISION = "c9de78f4824a8bef114b3c12d52202ffdaf56d32"
FILE = "data/val-00000-of-00001-0f11003c77497969.parquet"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fusion", action="store_true")
    args = parser.parse_args()
    count = 20 if args.fusion else 8
    path = Path(hub_file(REPO, FILE, REVISION, repo_type="dataset"))
    rows = importlib.import_module("pyarrow.parquet").read_table(path).to_pylist()
    images, questions, hashes = [], [], []
    for row in sorted(rows, key=lambda r: hashlib.sha256(r["image"]["bytes"] + r["query"].encode()).hexdigest()):
        digest = hashlib.sha256(row["image"]["bytes"]).hexdigest()
        if digest in hashes:
            continue
        images.append(row["image"]["bytes"])
        questions.append(row["query"])
        hashes.append(digest)
        if len(images) == count:
            break
    assert len(images) == count
    with tempfile.TemporaryDirectory() as root:
        store = LocalFileStore(Path(root))
        start = time.perf_counter()
        matrix, digest, cold_hit = visual_retrieval.scores_with_cache(images, questions, store, "audit")
        cold_ms = (time.perf_counter() - start) * 1000
        start = time.perf_counter()
        warm, warm_digest, warm_hit = visual_retrieval.scores_with_cache(images, questions, store, "audit")
        warm_ms = (time.perf_counter() - start) * 1000
        assert not cold_hit and warm_hit and digest == warm_digest
        max_error = max(abs(a - b) for x, y in zip(matrix, warm, strict=True) for a, b in zip(x, y, strict=True))
        assert max_error <= 0.00001
        assert [visual_retrieval.rank(row, count) for row in matrix] == [
            visual_retrieval.rank(row, count) for row in warm
        ]
    ranks = [visual_retrieval.rank(scores, count).index(i) + 1 for i, scores in enumerate(matrix)]
    report = {
        "dataset": REPO,
        "revision": REVISION,
        "model_sha256": digest,
        "n": len(ranks),
        "recall_at_1": sum(r == 1 for r in ranks) / len(ranks),
        "recall_at_3": sum(r <= 3 for r in ranks) / len(ranks),
        "mrr": sum(1 / r for r in ranks) / len(ranks),
        "ranks": ranks,
        "cache": {"cold_ms": cold_ms, "warm_ms": warm_ms, "max_score_error": max_error, "rank_parity": True},
        "image_hashes": hashes,
        "scope": "distinct public validation charts; image retrieval only; no answer generation",
    }
    if args.fusion:
        report["fusion"] = fusion_audit(images, questions, matrix, ranks)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


def fusion_audit(images, questions, matrix, baseline_ranks):
    records = [{"revision_id": str(i), "page": 1} for i in range(len(images))]
    corpus = []
    for i, image in enumerate(images):
        buffer = io.BytesIO()
        with Image.open(io.BytesIO(image)) as source:
            source.convert("RGB").save(buffer, format="PNG")
        result = parse("png", buffer.getvalue(), {"image_psm": 11})
        if result.text.strip():
            corpus.append(engine.ChunkRecord(str(i), result.text))
    if not corpus:
        raise ValueError("OCR produced no indexable chart text")
    spec = graph("bm25")
    art = engine.build_offline(spec, corpus)
    fused_ranks, text_ranks, guarded_ranks = [], [], []
    for i, question in enumerate(questions):
        hits, _, _ = engine.run_online(spec, art, question)
        visual = {(str(j), 1): rank for rank, j in enumerate(visual_retrieval.rank(matrix[i], len(images)), 1)}
        text = {(hit.chunk_id, 1): rank for rank, hit in enumerate(hits, 1)}
        fused = fuse_pages(records, matrix[i], visual, text, True)
        fused_ranks.append(next(rank for rank, hit in enumerate(fused, 1) if hit["revision_id"] == str(i)))
        guarded = fuse_pages(records, matrix[i], visual, text, True, guarded=True)
        guarded_ranks.append(next(rank for rank, hit in enumerate(guarded, 1) if hit["revision_id"] == str(i)))
        text_ranks.append(text.get((str(i), 1), len(images) + 1))
    return {
        "ocr_indexed_pages": len(corpus),
        "visual_ranks": baseline_ranks,
        "text_ranks": text_ranks,
        "fused_ranks": fused_ranks,
        "guarded_ranks": guarded_ranks,
        "guarded_recall_at_3": sum(r <= 3 for r in guarded_ranks) / len(images),
        "guarded_regressed": sum(b > a for a, b in zip(baseline_ranks, guarded_ranks, strict=True)),
        "visual_recall_at_3": sum(r <= 3 for r in baseline_ranks) / len(images),
        "fused_recall_at_3": sum(r <= 3 for r in fused_ranks) / len(images),
        "improved": sum(b < a for a, b in zip(baseline_ranks, fused_ranks, strict=True)),
        "regressed": sum(b > a for a, b in zip(baseline_ranks, fused_ranks, strict=True)),
        "automatic_promotion": False,
        "scope": "CLIP + actual Tesseract + Studio BM25 + production page RRF; gold only scores",
    }


if __name__ == "__main__":
    main()
