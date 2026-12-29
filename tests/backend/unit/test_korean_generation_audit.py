from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from rag_studio.runtime import focused_answer, generate

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))  # 스크립트끼리 가져오는 studio_hub


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


audit = load("studio_korean_generation_audit")


def _row(row_id: str, profile: str, status: str, *, correct: bool, error: str | None = None) -> dict:
    return {
        "id": row_id,
        "profile": profile,
        "status": status,
        "error": error,
        "em": 1.0 if correct else 0.0,
        "char_f1": 1.0 if correct else 0.0,
        "correct_source": correct,
        "ms": 10.0,
    }


def test_summary_separates_coverage_precision_and_accuracy():
    results = [
        _row("q1", "focused_unique_span", "answered", correct=True),
        _row("q2", "focused_unique_span", "answered", correct=True),
        _row("q3", "focused_unique_span", "answered", correct=False),
        _row("q4", "focused_unique_span", "error", correct=False, error="ANSWER_SPAN_MISSING"),
    ]
    summary = audit.summarize(results)["focused_unique_span"]
    assert summary["n"] == 4
    assert summary["answered"] == 3
    assert summary["coverage"] == 0.75
    assert summary["citation_precision_answered"] == 2 / 3
    assert summary["citation_accuracy_all"] == 0.5
    assert summary["correct_source"] == summary["citation_accuracy_all"]
    assert summary["answered_with_wrong_source"] == 1
    assert summary["error_counts"] == {"ANSWER_SPAN_MISSING": 1}
    assert summary["status"] == {"answered": 3, "error": 1}


def test_summary_precision_is_none_when_no_answers_but_coverage_is_zero():
    results = [
        _row("q1", "focused_unique_span", "error", correct=False, error="CITATION_MISSING"),
        _row("q2", "focused_unique_span", "error", correct=False, error="CITATION_MISSING"),
    ]
    summary = audit.summarize(results)["focused_unique_span"]
    assert summary["coverage"] == 0.0
    assert summary["citation_precision_answered"] is None
    assert summary["citation_accuracy_all"] == 0.0
    assert summary["answered_with_wrong_source"] == 0
    assert summary["error_counts"] == {"CITATION_MISSING": 2}


def test_summary_paired_bootstrap_compares_each_arm_with_grounded():
    results = []
    for i in range(4):
        results.append(_row(f"q{i}", "grounded", "answered", correct=i < 2))
        results.append(_row(f"q{i}", "focused_unique_span", "answered" if i < 3 else "error", correct=i < 3))
    paired = audit.paired_vs_grounded(results)
    assert set(paired) == {"focused_unique_span"}
    for metric in ("em", "char_f1", "correct_source", "answered"):
        assert set(paired["focused_unique_span"][metric]) >= {
            "n",
            "diff",
            "ci_low",
            "ci_high",
            "p_value",
            "small_sample",
        }
        assert paired["focused_unique_span"][metric]["n"] == 4
        assert paired["focused_unique_span"][metric]["small_sample"] is True
    assert paired["focused_unique_span"]["answered"]["diff"] == -0.25


def test_record_stores_answer_and_bounded_raw_response_with_error_raw():
    row = {"id": "g1", "answers": {"text": ["15일"]}}
    evidence = [
        generate.EvidenceItem("g1", "연차 휴가는 15일입니다."),
        generate.EvidenceItem("d1", "주차장은 지하에 있다."),
    ]
    missing = focused_answer.parse("30일 [1]", evidence)
    assert missing.notes["raw"] == "30일 [1]"
    record = audit.make_record(
        row, "focused_span", missing, "30일 [1]" + "x" * 3000, evidence, evidence[:1], [1, 2], 5.0
    )
    assert record["raw_response"].startswith("30일 [1]")
    assert len(record["raw_response"]) == audit.RAW_LIMIT
    assert record["answer"] is None
    assert record["error"] == "ANSWER_SPAN_MISSING"
    assert record["selected_ids"] == ["g1"]
    assert record["gold_span_in_selected"] is True

    answered = focused_answer.parse("15일 [1]", evidence)
    ok_record = audit.make_record(row, "focused_span", answered, "15일 [1]", evidence, evidence[:1], [1, 2], 5.0)
    assert ok_record["answer"] == "15일"
    assert ok_record["raw_response"] == "15일 [1]"
    assert ok_record["status"] == "answered"
