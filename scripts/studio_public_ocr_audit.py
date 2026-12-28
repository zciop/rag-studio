"""Compare real Korean official-gazette images through the actual PDF parsing entry point."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from PIL import Image

from rag_studio.adapters.parsers import ParseError, parse
from rag_studio.runtime.dense import hub_file
from rag_studio.runtime.ocr_metrics import evaluate

REPO = "schift-io/koocr-bench-v2"
REVISION = "1493187d0a8cfaeb86eb1a51a76b9b1dc2904878"
SAMPLE = 3


def download(path: str, cache: Path) -> Path:
    if Path(path).is_absolute() or ".." in Path(path).parts:
        raise ValueError("unsafe manifest path")
    return Path(hub_file(REPO, path, REVISION, cache, repo_type="dataset"))


def layout_projection(text: str) -> str:
    """Diagnostic only: remove Markdown table separators and normalize whitespace on BOTH sides."""
    lines = []
    for line in text.splitlines():
        if re.fullmatch(r"\s*\|?[\s:|\-]+\|?\s*", line) and "-" in line and "|" in line:
            continue
        lines.append(line.replace("|", " "))
    return " ".join(" ".join(lines).split())


def run(cache: Path) -> dict[str, Any]:
    manifest = download("manifest.jsonl", cache)
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
    eligible = [r for r in rows if r["slice"] == "gwanbo_table" and r["truth"].get("type") == "page_text"]
    selected = sorted(eligible, key=lambda r: hashlib.sha256(("rs-ocr-v1:" + r["id"]).encode()).hexdigest())[:SAMPLE]
    if len(selected) != SAMPLE:
        raise ValueError("not enough public official-gazette page_text samples")
    profiles = {
        "text_layer": {},
        "docling_default": {"ocr": True},
        "korean": {"ocr": True, "ocr_profile": "ko-tesseract"},
    }
    native_profiles = {"native_kor_psm3": "3", "native_kor_psm6": "6", "native_kor_psm11": "11"}
    samples: dict[str, list[dict[str, Any]]] = {profile: [] for profile in (*profiles, *native_profiles)}
    details = []
    for row in selected:
        image = download(row["image"], cache)
        truth = download(row["truth"]["text"], cache).read_text(encoding="utf-8")
        if not truth.strip() or len(truth) > 10000:
            raise ValueError("invalid reference length")
        with Image.open(image) as source:
            output = io.BytesIO()
            source.convert("RGB").save(output, format="PDF", resolution=150)
            data = output.getvalue()
        for profile, options in profiles.items():
            start = time.perf_counter()
            error = None
            try:
                result = parse("pdf", data, options)
                prediction = result.text
                assert result.page_count == 1
                assert all(result.text[b.char_start : b.char_end] == b.text for b in result.blocks)
                boxes = sum(bool(b.meta.get("bbox")) for b in result.blocks)
                missing = result.needs_ocr_pages
            except ParseError as exc:
                prediction, error, boxes, missing = "", exc.code, 0, [1]
            samples[profile].append({"id": row["id"], "group": "printed", "reference": truth, "prediction": prediction})
            details.append(
                {
                    "id": row["id"],
                    "profile": profile,
                    "source_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                    "pdf_sha256": hashlib.sha256(data).hexdigest(),
                    "error": error,
                    "bbox_blocks": boxes,
                    "missing_pages": missing,
                    "ms": (time.perf_counter() - start) * 1000,
                }
            )
        # Isolate raw recognition from the PDF rendering and Docling table serialization stages.
        # Native image runs are diagnostic only, not a replacement PDF parser.
        for profile, psm in native_profiles.items():
            start = time.perf_counter()
            error = None
            try:
                run_result = subprocess.run(
                    ["tesseract", str(image), "stdout", "-l", "kor+eng", "--psm", psm],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=90,
                    check=True,
                )
                prediction = run_result.stdout
            except (subprocess.SubprocessError, OSError, UnicodeError):
                prediction, error = "", "NATIVE_OCR_FAILED"
            samples[profile].append({"id": row["id"], "group": "printed", "reference": truth, "prediction": prediction})
            details.append(
                {
                    "id": row["id"],
                    "profile": profile,
                    "source_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                    "pdf_sha256": None,
                    "error": error,
                    "bbox_blocks": None,
                    "missing_pages": None,
                    "ms": (time.perf_counter() - start) * 1000,
                }
            )
    projected = {
        profile: [
            row | {"reference": layout_projection(row["reference"]), "prediction": layout_projection(row["prediction"])}
            for row in items
        ]
        for profile, items in samples.items()
    }
    return {
        "dataset": REPO,
        "revision": REVISION,
        "scope": "3 gazette images; PDF and native-image OCR; strict CER/WER/numeric errors",
        "metrics": {profile: evaluate(rows)["all"] for profile, rows in samples.items()},
        "layout_diagnostic": {profile: evaluate(rows)["all"] for profile, rows in projected.items()},
        "layout_diagnostic_scope": "Remove Markdown separators and collapse whitespace; diagnostic only",
        "details": details,
        "automatic_promotion": False,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    report = run(args.cache)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if any(row["error"] for row in report["details"] if row["profile"] != "text_layer"):
        raise RuntimeError("OCR engine failures recorded; review the report")


if __name__ == "__main__":
    main()
