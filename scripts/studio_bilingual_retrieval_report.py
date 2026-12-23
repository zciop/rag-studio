"""Aggregate the frozen bilingual (KO+EN) retrieval benchmark report and enforce manifest gates.

Korean metrics come from ``studio_korean_retrieval_audit.py``. English metrics are the existing
``studio_release_regression.py`` protected results when their protected-* directories are supplied;
otherwise the report marks English as delegated to ``studio-protected-regression.yml`` and keeps the
manifest's frozen thresholds and verified reference measurement without claiming a fresh run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "bilingual-retrieval-v1"
KOREAN_REQUIRED_FIELDS = ("dataset", "selection", "chunking", "candidates", "config_hash_manifest")
ENGLISH_DATASETS = ("hotpot", "nfcorpus", "scifact")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def nonfinite_paths(value: Any, prefix: str = "") -> list[str]:
    """Return dotted paths of NaN/Inf numeric values (bools are not considered numbers)."""

    if isinstance(value, dict):
        paths: list[str] = []
        for key, item in value.items():
            paths.extend(nonfinite_paths(item, f"{prefix}.{key}" if prefix else str(key)))
        return paths
    if isinstance(value, list):
        paths = []
        for index, item in enumerate(value):
            paths.extend(nonfinite_paths(item, f"{prefix}[{index}]"))
        return paths
    if isinstance(value, float) and not math.isfinite(value):
        return [prefix]
    return []


def _check(name: str, passed: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "detail": detail}


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    issues = []
    if manifest.get("schema_version") != SCHEMA_VERSION:
        issues.append("schema_version")
    if manifest.get("automatic_promotion") is not False:
        issues.append("automatic_promotion must be false")
    for key in ("metric_definitions", "korean", "english"):
        if key not in manifest:
            issues.append(f"missing {key}")
    korean = manifest.get("korean", {})
    for key in ("dataset", "revision", "file", "file_sha256", "file_bytes", "question_ids", "distractor_ids"):
        if key not in korean:
            issues.append(f"korean.{key}")
    if issues:
        return issues
    if len(korean["question_ids"]) != manifest["korean"].get("selection", {}).get("questions"):
        issues.append("korean question_ids count")
    if len(korean["distractor_ids"]) != manifest["korean"].get("selection", {}).get("distractors"):
        issues.append("korean distractor_ids count")
    for candidate in korean.get("required_candidates", []):
        if candidate not in korean.get("candidates", {}):
            issues.append(f"korean candidate missing: {candidate}")
    for dataset in ENGLISH_DATASETS:
        spec = manifest["english"].get("datasets", {}).get(dataset)
        if not spec:
            issues.append(f"english dataset missing: {dataset}")
            continue
        for candidate in spec.get("required_candidates", []):
            if candidate not in spec.get("thresholds", {}):
                issues.append(f"english thresholds missing: {dataset}/{candidate}")
    return issues


def check_korean(manifest: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    spec = manifest["korean"]
    checks: list[dict[str, Any]] = []
    missing = [field for field in KOREAN_REQUIRED_FIELDS if field not in report]
    checks.append(
        _check("report_schema", not missing and report.get("schema_version") == SCHEMA_VERSION, missing or None)
    )
    dataset = report.get("dataset", {})
    checks.append(_check("dataset_name", dataset.get("dataset") == spec["dataset"], dataset.get("dataset")))
    checks.append(_check("dataset_revision", dataset.get("revision") == spec["revision"], dataset.get("revision")))
    checks.append(_check("dataset_file", dataset.get("file") == spec["file"], dataset.get("file")))
    checks.append(
        _check("dataset_sha256", dataset.get("file_sha256") == spec["file_sha256"], dataset.get("file_sha256"))
    )
    checks.append(_check("dataset_bytes", dataset.get("file_bytes") == spec["file_bytes"], dataset.get("file_bytes")))
    selection = report.get("selection", {})
    checks.append(
        _check(
            "question_ids",
            selection.get("question_ids") == spec["question_ids"],
            len(selection.get("question_ids", [])),
        )
    )
    checks.append(
        _check(
            "distractor_ids",
            selection.get("distractor_ids") == spec["distractor_ids"],
            len(selection.get("distractor_ids", [])),
        )
    )
    if "context_sha256" in spec:
        checks.append(
            _check(
                "context_sha256",
                selection.get("context_sha256") == spec["context_sha256"],
                len(selection.get("context_sha256", {})),
            )
        )
    chunking = report.get("chunking", {})
    pins = spec.get("chunking", {})
    checks.append(
        _check(
            "chunking_config_hash", chunking.get("config_hash") == pins.get("config_hash"), chunking.get("config_hash")
        )
    )
    checks.append(_check("chunking_config", chunking.get("config") == pins.get("config"), chunking.get("config")))
    bad_numbers = nonfinite_paths(report.get("candidates", {}), "candidates")
    checks.append(_check("finite_metrics", not bad_numbers, bad_numbers[:10] or None))
    candidates = report.get("candidates", {})
    measured: dict[str, Any] = {}
    for name in spec.get("required_candidates", []):
        pin = spec["candidates"][name]
        candidate = candidates.get(name, {})
        if candidate.get("status") != "measured":
            checks.append(_check(f"candidate:{name}:measured", False, candidate.get("reason", "missing")))
            continue
        checks.append(_check(f"candidate:{name}:measured", True))
        checks.append(
            _check(
                f"candidate:{name}:config_hash",
                candidate.get("config_hash") == pin["config_hash"],
                candidate.get("config_hash"),
            )
        )
        retrieval = candidate.get("retrieval", {})
        aggregate = retrieval.get("aggregate", {})
        rows = retrieval.get("rows", [])
        row_ids = [row.get("id") for row in rows]
        checks.append(
            _check(
                f"candidate:{name}:question_coverage",
                len(rows) == len(spec["question_ids"]) and row_ids == spec["question_ids"],
                len(rows),
            )
        )
        for metric, threshold in pin.get("thresholds", {}).items():
            value = aggregate.get(metric)
            ok = isinstance(value, (int, float)) and math.isfinite(value) and value + 1e-12 >= threshold
            checks.append(_check(f"gate:{name}:{metric}>={threshold}", ok, value))
        generation = candidate.get("generation", {})
        mode = generation.get("mode")
        if mode == "retrieval_only":
            nulls = all(
                generation.get(key) is None
                for key in ("coverage", "citation_precision_answered", "citation_accuracy_all")
            )
            checks.append(_check(f"candidate:{name}:retrieval_only_honest", nulls, None))
        elif mode == "ollama":
            numbers = [
                generation.get(key) for key in ("coverage", "citation_precision_answered", "citation_accuracy_all")
            ]
            ok = all(isinstance(num, (int, float)) and math.isfinite(num) for num in numbers)
            checks.append(_check(f"candidate:{name}:ollama_metrics", ok, numbers))
        else:
            checks.append(_check(f"candidate:{name}:generation_mode", False, mode))
        extractive = generation.get("extractive", {}).get("summary", {})
        checks.append(
            _check(
                f"candidate:{name}:extractive_metrics",
                isinstance(extractive.get("coverage"), (int, float))
                and isinstance(extractive.get("citation_accuracy_all"), (int, float)),
                extractive.get("coverage"),
            )
        )
        measured[name] = {
            "config_hash": candidate.get("config_hash"),
            "offline_hash": candidate.get("offline_hash"),
            "retrieval": aggregate,
            "generation": {
                "mode": mode,
                "coverage": generation.get("coverage"),
                "citation_precision_answered": generation.get("citation_precision_answered"),
                "citation_accuracy_all": generation.get("citation_accuracy_all"),
                "em": generation.get("em"),
                "char_f1": generation.get("char_f1"),
                "extractive": extractive,
            },
        }
    passed = all(check["passed"] for check in checks)
    return {
        "evaluated": True,
        "passed": passed,
        "n": len(spec["question_ids"]),
        "candidates": measured,
        "checks": checks,
        "failed_checks": [check["name"] for check in checks if not check["passed"]],
    }


def _english_measurement(summary: dict[str, Any], candidate: str, metric: str) -> float | None:
    try:
        value = summary["protected"][candidate]["scores"][metric]["after"]
    except (KeyError, TypeError):
        return None
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def check_english(manifest: dict[str, Any], protected_root: Path | None) -> dict[str, Any]:
    spec = manifest["english"]
    reference = spec.get("reference_measurement")
    if protected_root is None:
        return {
            "evaluated": False,
            "passed": None,
            "status": "delegated_to_protected_regression",
            "reason": "English protected artifacts were not supplied; studio-protected-regression.yml owns this gate.",
            "datasets": {},
            "thresholds": {
                name: spec["datasets"][name]["thresholds"] for name in ENGLISH_DATASETS if name in spec["datasets"]
            },
            "reference_measurement": reference,
            "checks": [],
        }
    checks: list[dict[str, Any]] = []
    measured: dict[str, Any] = {}
    for name in ENGLISH_DATASETS:
        dataset_spec = spec["datasets"][name]
        folder = protected_root / f"protected-{name}"
        summary_path = folder / "summary.json"
        after_path = folder / "after.json"
        if not summary_path.is_file() or not after_path.is_file():
            checks.append(_check(f"english:{name}:artifacts", False, str(folder)))
            continue
        summary = load_json(summary_path)
        after = load_json(after_path)
        checks.append(
            _check(f"english:{name}:fail_closed_passed", summary.get("passed") is True, summary.get("passed"))
        )
        checks.append(_check(f"english:{name}:summary_dataset", summary.get("dataset") == name, summary.get("dataset")))
        provenance = after.get("provenance", {})
        pin = dataset_spec.get("provenance", {})
        if "file_sha256" in pin:
            checks.append(
                _check(
                    f"english:{name}:file_sha256",
                    provenance.get("file_sha256") == pin["file_sha256"],
                    provenance.get("file_sha256"),
                )
            )
        for key, value in pin.items():
            if key == "file_sha256":
                continue
            checks.append(_check(f"english:{name}:{key}", provenance.get(key) == value, provenance.get(key)))
        if "query_ids_sha256" in dataset_spec:
            ids = provenance.get("ids", [])
            digest = hashlib.sha256(",".join(ids).encode()).hexdigest() if isinstance(ids, list) else None
            checks.append(
                _check(f"english:{name}:query_ids_sha256", digest == dataset_spec["query_ids_sha256"], digest)
            )
        rows_total = {candidate: len(info.get("rows", {})) for candidate, info in after.get("protected", {}).items()}
        checks.append(
            _check(
                f"english:{name}:query_count",
                all(count == dataset_spec["queries"] for count in rows_total.values()) and bool(rows_total),
                rows_total,
            )
        )
        bad_numbers = nonfinite_paths(after.get("protected", {}), f"{name}.protected")
        checks.append(_check(f"english:{name}:finite_metrics", not bad_numbers, bad_numbers[:10] or None))
        measured[name] = {}
        for candidate, thresholds in dataset_spec["thresholds"].items():
            measured[name][candidate] = {}
            for metric, threshold in thresholds.items():
                value = _english_measurement(summary, candidate, metric)
                measured[name][candidate][metric] = value
                ok = value is not None and value + 1e-12 >= threshold
                checks.append(_check(f"gate:{name}:{candidate}:{metric}>={threshold}", ok, value))
    passed = bool(checks) and all(check["passed"] for check in checks)
    return {
        "evaluated": True,
        "passed": passed,
        "status": "measured",
        "datasets": measured,
        "thresholds": {
            name: spec["datasets"][name]["thresholds"] for name in ENGLISH_DATASETS if name in spec["datasets"]
        },
        "reference_measurement": reference,
        "checks": checks,
        "failed_checks": [check["name"] for check in checks if not check["passed"]],
    }


def build_report(
    manifest: dict[str, Any],
    manifest_path: Path,
    korean_report: dict[str, Any],
    protected_root: Path | None,
) -> dict[str, Any]:
    issues = validate_manifest(manifest)
    if issues:
        raise ValueError(f"invalid manifest: {', '.join(issues)}")
    korean = check_korean(manifest, korean_report)
    english = check_english(manifest, protected_root)
    evaluated = ["korean"] + (["english"] if english["evaluated"] else [])
    overall_passed = korean["passed"] and (english["passed"] if english["evaluated"] else True)
    return {
        "schema_version": SCHEMA_VERSION,
        "manifest": {
            "path": manifest_path.as_posix(),
            "sha256": sha256_file(manifest_path),
            "frozen_at": manifest.get("frozen_at"),
        },
        "scope": manifest.get("scope"),
        "automatic_promotion": False,
        "korean": {
            "status": "measured",
            "scope": korean_report.get("scope"),
            "dataset": korean_report.get("dataset"),
            "selection": korean_report.get("selection"),
            "chunking": korean_report.get("chunking"),
            "embedding_model": korean_report.get("embedding_model"),
            "ollama": korean_report.get("ollama"),
            "config_manifest_sha256": korean_report.get("config_manifest_sha256"),
            "candidates": korean["candidates"],
            "gates": {key: korean[key] for key in ("evaluated", "passed", "n", "failed_checks")},
        },
        "english": {
            "status": english["status"],
            "source_workflow": manifest["english"].get("source_workflow"),
            "datasets": english["datasets"],
            "thresholds": english["thresholds"],
            "reference_measurement": english["reference_measurement"],
            "gates": {
                "evaluated": english["evaluated"],
                "passed": english["passed"],
                "failed_checks": english.get("failed_checks", []),
            },
        },
        "gates": {
            "passed": overall_passed,
            "evaluated": evaluated,
            "korean": {key: korean[key] for key in ("evaluated", "passed", "failed_checks")},
            "english": {
                "evaluated": english["evaluated"],
                "passed": english["passed"],
                "failed_checks": english.get("failed_checks", []),
            },
            "checks": korean["checks"] + english.get("checks", []),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--korean", required=True, type=Path)
    parser.add_argument("--protected-root", type=Path, default=None)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--enforce-gates", action="store_true")
    args = parser.parse_args(argv)
    manifest = load_json(args.manifest)
    korean_report = load_json(args.korean)
    report = build_report(manifest, args.manifest, korean_report, args.protected_root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(args.out)
    print(
        json.dumps(
            {
                "out": str(args.out),
                "passed": report["gates"]["passed"],
                "evaluated": report["gates"]["evaluated"],
                "english": report["english"]["status"],
                "failed_checks": report["gates"]["korean"]["failed_checks"]
                + report["gates"]["english"]["failed_checks"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if args.enforce_gates and not report["gates"]["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
