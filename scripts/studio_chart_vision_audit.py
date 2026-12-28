"""Fixed public ChartQA validation subset. No gold in visual-model requests."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import time
from pathlib import Path

from rag_studio.adapters import image_vision
from rag_studio.adapters.parsers import ParseError
from rag_studio.runtime.dense import hub_file

REPO = "HuggingFaceM4/ChartQA"
REVISION = "c9de78f4824a8bef114b3c12d52202ffdaf56d32"
FILE = "data/val-00000-of-00001-0f11003c77497969.parquet"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    path = Path(hub_file(REPO, FILE, REVISION, args.cache, repo_type="dataset"))
    parquet = importlib.import_module("pyarrow.parquet")
    rows = parquet.read_table(path).to_pylist()
    selected = sorted(rows, key=lambda row: hashlib.sha256(row["image"]["bytes"] + row["query"].encode()).hexdigest())
    reports = []
    seen = set()
    for row in selected:
        raw = row["image"]["bytes"]
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        start = time.perf_counter()
        try:
            result = image_vision.ask(raw, row["query"])
        except ParseError as exc:
            result = {"answer": None, "status": "error", "error": exc.code}
        label = row["label"]
        gold = label if isinstance(label, list) else [label]
        pred = (result["answer"] or "").strip().casefold()
        exact = bool(pred) and pred in {str(x).strip().casefold() for x in gold}
        reports.append(
            {
                "image_sha256": digest,
                "query": row["query"],
                "gold": gold,
                **result,
                "exact": exact,
                "ms": (time.perf_counter() - start) * 1000,
            }
        )
        if len(reports) == 6:
            break
    if len(reports) != 6:
        raise ValueError("missing fixed images")
    report = {
        "dataset": REPO,
        "revision": REVISION,
        "model": image_vision.MODEL,
        "questions": len(reports),
        "exact": sum(r["exact"] for r in reports),
        "errors": sum(r["status"] == "error" for r in reports),
        "reports": reports,
        "scope": "direct image question answering, not multimodal retrieval",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if all(r["status"] == "error" for r in reports):
        raise ValueError("all visual model requests failed")


if __name__ == "__main__":
    main()
