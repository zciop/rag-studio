"""Track 3 P1 도구 테스트 — M6 외부 채점기 · M4 셀 영수증 체커 · M11 Abstention Tax Curve · M7 PR Gate 워크플로.

전부 오프라인(네트워크·LLM·유료 API 0건)으로 돈다. 스크립트는 `scripts/`에서 importlib으로 불러온다.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples"
PR_GATE = EXAMPLES / "pr-gate"
CURVE = EXAMPLES / "abstention-tax"
WORKFLOW = ROOT / "docs" / "workflows" / "rag-studio-gate.yml"
SCRIPTS = ("judge_external.py", "verify_receipt.py", "abstention_tax_curve.py")


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


judge = load("judge_external")
receipt = load("verify_receipt")
curve = load("abstention_tax_curve")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


# ================================================================ M6 · 외부 RAG 채점기


def test_judge_example_reports_expected_metrics():
    baseline = judge.judge_files(PR_GATE / "answers.baseline.jsonl", PR_GATE / "gold.jsonl", label="baseline")
    candidate = judge.judge_files(PR_GATE / "answers.candidate.jsonl", PR_GATE / "gold.jsonl", label="candidate")
    regressed = judge.judge_files(PR_GATE / "answers.regressed.jsonl", PR_GATE / "gold.jsonl", label="regressed")

    assert baseline["schema_version"] == "external-judge-v1"
    assert baseline["questions"] == 16
    assert baseline["paid_api_calls"] == 0
    # 기준선: q07 헛기권 1건
    assert baseline["metrics"]["answer_accuracy"] == pytest.approx(0.9)
    assert baseline["metrics"]["abstention_accuracy"] == pytest.approx(15 / 16, abs=1e-6)
    assert baseline["metrics"]["hallucinated_when_should_abstain"] == 0.0
    assert baseline["metrics"]["false_abstention"] == pytest.approx(0.1)
    assert baseline["failures"]["false_abstention"] == ["q07"]
    # 후보: 헛기권을 고침 → 전부 정답
    assert candidate["metrics"] == {
        "answer_accuracy": 1.0,
        "abstention_accuracy": 1.0,
        "hallucinated_when_should_abstain": 0.0,
        "false_abstention": 0.0,
        "coverage": 10 / 16,
    }
    # 회귀: 답변 불가 3문항에 없는 숫자를 지어냄
    assert regressed["metrics"]["answer_accuracy"] == 1.0
    assert regressed["metrics"]["abstention_accuracy"] == pytest.approx(13 / 16, abs=1e-6)
    assert regressed["metrics"]["hallucinated_when_should_abstain"] == pytest.approx(0.5)
    assert regressed["metrics"]["false_abstention"] == 0.0
    assert regressed["failures"]["hallucinated_when_should_abstain"] == ["q11", "q12", "q14"]

    md = judge.to_markdown(regressed)
    assert "answer_accuracy" in md and "abstention_accuracy" in md
    assert "hallucinated_when_should_abstain" in md and "false_abstention" in md
    assert "50.0%" in md and "3 / 6" in md
    assert "외부 RAG 채점표 — regressed" in md


def test_judge_matching_rules_are_normalized_and_numeric_safe():
    assert judge.answer_matches("매출은 1,234억 원입니다", "1,234억 원")
    assert judge.answer_matches("1,234원", "1234")  # 쉼표 제거
    assert not judge.answer_matches("12,345원", "1,234")  # 숫자 경계: 다른 숫자의 일부
    assert not judge.answer_matches("1,2345원", "1,234")
    assert judge.answer_matches("정산은 △5,000원입니다", "-5,000원")  # △는 음수 부호
    assert judge.answer_matches("정산은 −5,000원", "-5,000원")
    assert judge.answer_matches("월 20만 원 지원", ["20만 원", "200,000원"])
    assert judge.answer_matches("  ＡＢＣ  ", "abc")  # NFKC + 대소문자
    assert not judge.answer_matches("15일입니다", "15일", match="exact")
    assert judge.answer_matches("15일입니다", "15일", match="contains")
    assert not judge.answer_matches(None, "15일")
    assert not judge.answer_matches("", "15일")


def test_judge_missing_and_extra_answers_and_null_denominators(tmp_path: Path):
    gold = write_jsonl(
        tmp_path / "gold.jsonl",
        [
            {"id": "a", "expected": "1", "should_abstain": False},
            {"id": "b", "expected": "2", "should_abstain": False},
            {"id": "c", "expected": "3", "should_abstain": False},
        ],
    )
    answers = write_jsonl(
        tmp_path / "answers.jsonl",
        [
            {"id": "a", "answer": "1", "abstained": False, "citations": ["p1"]},
            {"id": "b", "answer": "2", "abstained": False, "citations": []},
            {"id": "zzz", "answer": "유령", "abstained": False, "citations": []},  # 정답에 없는 답안
        ],
    )
    report = judge.judge_files(answers, gold)
    # 답변 불가 문항이 없으니 환각률은 0이 아니라 미측정(None)
    assert report["metrics"]["hallucinated_when_should_abstain"] is None
    assert report["metrics"]["false_abstention"] == 0.0
    assert report["metrics"]["answer_accuracy"] == pytest.approx(2 / 3, abs=1e-6)
    assert report["metrics"]["abstention_accuracy"] == pytest.approx(2 / 3, abs=1e-6)
    assert report["counts"]["missing_answers"] == 1
    assert report["counts"]["extra_answers"] == 1
    assert report["extra_answer_ids"] == ["zzz"]
    assert report["counts"]["answered_without_citation"] == 1
    assert report["failures"]["missing"] == ["c"]
    md = judge.to_markdown(report)
    assert "| 답변 불가인데 답함 (hallucinated_when_should_abstain) | — | — |" in md
    assert "빠진 답안(오답 처리): `c`" in md

    # 함정만 있는 정답셋: 답 정확도·헛기권률은 미측정
    traps_only = write_jsonl(tmp_path / "traps.jsonl", [{"id": "t", "expected": None, "should_abstain": True}])
    trap_answers = write_jsonl(
        tmp_path / "trap_answers.jsonl", [{"id": "t", "answer": "모르겠어요", "abstained": True, "citations": []}]
    )
    trap_report = judge.judge_files(trap_answers, traps_only)
    assert trap_report["metrics"]["answer_accuracy"] is None
    assert trap_report["metrics"]["false_abstention"] is None
    assert trap_report["metrics"]["hallucinated_when_should_abstain"] == 0.0
    assert trap_report["metrics"]["abstention_accuracy"] == 1.0


def test_judge_rejects_bad_inputs(tmp_path: Path):
    gold = write_jsonl(tmp_path / "gold.jsonl", [{"id": "a", "expected": "1", "should_abstain": False}])
    with pytest.raises(judge.JudgeInputError, match="id가 중복"):
        judge.judge_files(
            write_jsonl(
                tmp_path / "dup.jsonl",
                [
                    {"id": "a", "answer": "1", "abstained": False, "citations": []},
                    {"id": "a", "answer": "1", "abstained": False, "citations": []},
                ],
            ),
            gold,
        )
    with pytest.raises(judge.JudgeInputError, match="abstained"):
        judge.judge_files(write_jsonl(tmp_path / "bad.jsonl", [{"id": "a", "answer": "1"}]), gold)
    with pytest.raises(judge.JudgeInputError, match="expected"):
        judge.load_gold(write_jsonl(tmp_path / "nogold.jsonl", [{"id": "a", "should_abstain": False}]))
    with pytest.raises(judge.JudgeInputError, match="JSON"):
        (tmp_path / "broken.jsonl").write_text("{not json\n", encoding="utf-8")
        judge.load_answers(tmp_path / "broken.jsonl")
    with pytest.raises(judge.JudgeInputError, match="모르는 지표"):
        judge.merge_policy({"min": {"not_a_metric": 0.5}})
    assert judge.main(["--answers", str(tmp_path / "nope.jsonl"), "--gold", str(gold)]) == judge.EXIT_INPUT


def test_judge_gate_pass_block_and_comment_drafts(tmp_path: Path):
    base_json = tmp_path / "baseline.json"
    assert (
        judge.main(
            [
                "--answers",
                str(PR_GATE / "answers.baseline.jsonl"),
                "--gold",
                str(PR_GATE / "gold.jsonl"),
                "--label",
                "baseline",
                "--out-json",
                str(base_json),
                "--quiet",
            ]
        )
        == 0
    )
    baseline = json.loads(base_json.read_text(encoding="utf-8"))

    # 통과 후보: 헛기권을 고쳐 기준선보다 좋아짐
    cand_json, cand_md, cand_comment = tmp_path / "cand.json", tmp_path / "cand.md", tmp_path / "cand-comment.md"
    code = judge.main(
        [
            "--answers",
            str(PR_GATE / "answers.candidate.jsonl"),
            "--gold",
            str(PR_GATE / "gold.jsonl"),
            "--label",
            "PR #42",
            "--baseline",
            str(base_json),
            "--policy",
            str(PR_GATE / "gate-policy.json"),
            "--out-json",
            str(cand_json),
            "--out-md",
            str(cand_md),
            "--comment-out",
            str(cand_comment),
            "--quiet",
        ]
    )
    assert code == 0
    report = json.loads(cand_json.read_text(encoding="utf-8"))
    assert report["gate"]["schema_version"] == "rag-studio-pr-gate-v1"
    assert report["gate"]["passed"] is True
    pass_comment = cand_comment.read_text(encoding="utf-8")
    assert pass_comment.startswith("✅ PR Gate 통과")
    assert "93.8% → 100.0%" in pass_comment

    # 회귀 후보: 함정 3문항을 지어냄 → 차단 + exit 1
    block_comment = tmp_path / "block-comment.md"
    code = judge.main(
        [
            "--answers",
            str(PR_GATE / "answers.regressed.jsonl"),
            "--gold",
            str(PR_GATE / "gold.jsonl"),
            "--label",
            "PR #43",
            "--baseline",
            str(base_json),
            "--policy",
            str(PR_GATE / "gate-policy.json"),
            "--comment-out",
            str(block_comment),
            "--quiet",
        ]
    )
    assert code == judge.EXIT_REGRESSION
    block_text = block_comment.read_text(encoding="utf-8")
    assert block_text.startswith("⚠️ Blocking merge: 기권 정확도 (abstention_accuracy) dropped 93.8% → 81.2% (−12.5pp)")
    assert "차단 사유" in block_text and "허용 하락 2.0pp" in block_text
    assert "50.0%" in block_text and "Receipt attached" in block_text
    assert "PR #43" in block_text

    # 정책 파일 없이도 기본 정책으로 판정한다
    gate = judge.evaluate_gate(baseline, report)
    assert gate["passed"] is True and all(c["ok"] for c in gate["checks"])
    regressed = judge.judge_files(PR_GATE / "answers.regressed.jsonl", PR_GATE / "gold.jsonl", label="regressed")
    gate = judge.evaluate_gate(baseline, regressed)
    assert gate["passed"] is False
    rules = {(b["metric"], b["rule"]) for b in gate["blocking"]}
    assert ("abstention_accuracy", "max_drop") in rules
    assert ("hallucinated_when_should_abstain", "max_rise") in rules
    assert ("hallucinated_when_should_abstain", "max") in rules


def test_judge_gate_fails_closed_when_candidate_metric_is_unmeasured():
    baseline = {
        "label": "b",
        "questions": 4,
        "metrics": {
            "answer_accuracy": 1.0,
            "abstention_accuracy": 1.0,
            "hallucinated_when_should_abstain": 0.0,
            "false_abstention": 0.0,
        },
    }
    candidate = {
        "label": "c",
        "questions": 4,
        "metrics": {
            "answer_accuracy": 1.0,
            "abstention_accuracy": None,
            "hallucinated_when_should_abstain": 0.0,
            "false_abstention": 0.0,
        },
    }
    gate = judge.evaluate_gate(baseline, candidate)
    assert gate["passed"] is False
    failed = [b for b in gate["blocking"] if b["metric"] == "abstention_accuracy"]
    assert failed and all("fail-closed" in b["detail"] for b in failed)
    comment = judge.gate_comment(baseline, candidate, gate, label="cand")
    assert comment.startswith("⚠️ Blocking merge: 기권 정확도 (abstention_accuracy)")


def test_judge_scores_thousand_questions_quickly(tmp_path: Path):
    gold_rows = [{"id": f"q{i}", "expected": str(i), "should_abstain": i % 5 == 0} for i in range(1000)]
    answer_rows = [
        {
            "id": f"q{i}",
            "answer": "" if i % 5 == 0 else f"정답은 {i}입니다",
            "abstained": i % 5 == 0,
            "citations": ["p1"],
        }
        for i in range(1000)
    ]
    gold = write_jsonl(tmp_path / "gold1000.jsonl", gold_rows)
    answers = write_jsonl(tmp_path / "answers1000.jsonl", answer_rows)
    # 메모리 정리 등으로 잠깐 멈춘 한 번을 채점기가 느린 것으로 읽지 않는다. 정말 느려졌으면 세 번 모두 넘는다.
    report: dict[str, Any] = {}
    runs: list[tuple[float, float]] = []
    for _ in range(3):
        started = time.perf_counter()
        report = judge.judge_files(answers, gold)
        assert report["elapsed_ms"] is not None
        runs.append((float(report["elapsed_ms"]), (time.perf_counter() - started) * 1000))
    assert report["metrics"]["answer_accuracy"] == 1.0
    assert report["metrics"]["abstention_accuracy"] == 1.0
    assert report["metrics"]["hallucinated_when_should_abstain"] == 0.0
    assert min(own for own, _ in runs) < 300
    assert min(total for _, total in runs) < 2000  # 느린 CI를 감안한 넉넉한 상한(파일 읽기 포함)


# ================================================================ M4 · 셀 영수증 체커


def make_pdf(path: Path) -> Path:
    fpdf = pytest.importorskip("fpdf")
    pdf = fpdf.FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "Table 1. Revenue by branch (unit: million)", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, "Seoul  1,234  2,345", new_x="LMARGIN", new_y="NEXT")
    pdf.add_page()
    pdf.cell(0, 10, "Page two  9,876", new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))
    return path


def test_receipt_valid_local_receipt(tmp_path: Path):
    pdf_path = make_pdf(tmp_path / "doc.pdf")
    rec = receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="local")
    assert rec["schema_version"] == "cell-receipt-v1"
    assert rec["cell_sha256"] == receipt.cell_digest("1,234")
    result = receipt.verify_receipt(rec, pdf_path)
    assert result["status"] == "VALID" and result["exit_code"] == 0
    assert result["text_guarantee"] == "verbatim"
    checks = {c["name"]: c for c in result["checks"]}
    assert checks["pdf_sha256"]["ok"] and checks["cell_sha256"]["ok"] and checks["page_in_range"]["ok"]
    assert result["pdf"]["page_count"] == 2


def test_receipt_detects_tampering(tmp_path: Path):
    pdf_path = make_pdf(tmp_path / "doc.pdf")
    rec = receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="local")

    # 1) cell_text만 바꿈 → cell_sha256 불일치
    edited_text = {**rec, "cell_text": "9,999"}
    result = receipt.verify_receipt(edited_text, pdf_path)
    assert result["status"] == "TAMPERED" and result["exit_code"] == 1
    assert any("cell_sha256" in p for p in result["problems"])

    # 2) 해시를 손으로 바꿈 → 불일치
    edited_hash = {**rec, "cell_sha256": "0" * 64}
    assert receipt.verify_receipt(edited_hash, pdf_path)["status"] == "TAMPERED"

    # 3) PDF 바이트가 바뀜 → pdf_sha256 불일치
    tampered_pdf = tmp_path / "doc-tampered.pdf"
    tampered_pdf.write_bytes(pdf_path.read_bytes() + b"\n% tampered\n")
    result = receipt.verify_receipt(rec, tampered_pdf)
    assert result["status"] == "TAMPERED"
    assert any("pdf_sha256" in p for p in result["problems"])

    # 4) 없는 쪽을 가리킴 → TAMPERED
    wrong_page = receipt.build_receipt(pdf_path, page=7, cell_text="9,876", source="local")
    assert receipt.verify_receipt(wrong_page, pdf_path)["status"] == "TAMPERED"


def test_receipt_missing_source_and_vl_estimated_honesty(tmp_path: Path):
    pdf_path = make_pdf(tmp_path / "doc.pdf")
    rec = receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="local")
    missing = receipt.verify_receipt(rec, tmp_path / "absent.pdf")
    assert missing["status"] == "MISSING_SOURCE" and missing["exit_code"] == 2
    assert any("원본 PDF" in p for p in missing["problems"])

    vl = receipt.build_receipt(pdf_path, page=2, cell_text="9,876", source="vl_estimated")
    result = receipt.verify_receipt(vl, pdf_path)
    assert result["status"] == "VALID"
    assert result["text_guarantee"] == "estimated"
    assert "vl_estimated" in result["honesty_note"] and "원본 쪽 이미지" in result["honesty_note"]
    advisory = next(c for c in result["checks"] if c["name"] == "page_text_contains_cell")
    assert advisory["advisory"] is True and advisory["ok"] is True

    # VL 추정값이 글자 층과 달라도 판정은 참고용(advisory)이라 TAMPERED로 만들지 않는다
    vl_diff = receipt.build_receipt(pdf_path, page=2, cell_text="8,976", source="vl_estimated")
    result = receipt.verify_receipt(vl_diff, pdf_path)
    assert result["status"] == "VALID"


def test_receipt_hash_scheme_and_schema_errors(tmp_path: Path):
    assert receipt.cell_digest("1,234") == receipt.cell_digest("  1,234 \n")
    assert receipt.cell_digest("ＡＢＣ　１２３") == receipt.cell_digest("ABC 123")  # NFKC + 공백 접기
    assert receipt.cell_digest("１２３") == receipt.cell_digest("123")  # 전각 숫자도 NFKC로 접힘

    pdf_path = make_pdf(tmp_path / "doc.pdf")
    rec = receipt.build_receipt(pdf_path, page=1, cell_text="1,234")
    broken = dict(rec)
    del broken["cell_sha256"]
    with pytest.raises(receipt.ReceiptInputError, match="필수 항목"):
        receipt.validate_receipt(broken)
    with pytest.raises(receipt.ReceiptInputError, match="source"):
        receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="gpt_guess")
    with pytest.raises(receipt.ReceiptInputError, match="pdf_sha256"):
        receipt.validate_receipt({**rec, "pdf_sha256": "abc"})
    with pytest.raises(receipt.ReceiptInputError, match="page"):
        receipt.validate_receipt({**rec, "page": 0})


def test_receipt_skips_page_text_check_without_pypdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pdf_path = make_pdf(tmp_path / "doc.pdf")
    rec = receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="local")
    monkeypatch.setitem(sys.modules, "pypdf", None)  # 설치 안 된 것처럼 만든다
    result = receipt.verify_receipt(rec, pdf_path)
    assert result["status"] == "VALID"
    checks = {c["name"]: c for c in result["checks"]}
    assert checks["page_text_contains_cell"]["skipped"] is True
    assert "pypdf" in checks["page_text_contains_cell"]["detail"]
    # pypdf가 없어도 해시가 틀리면 TAMPERED
    assert receipt.verify_receipt({**rec, "cell_text": "9,999"}, pdf_path)["status"] == "TAMPERED"


def test_receipt_cli_batch_and_exit_codes(tmp_path: Path):
    pdf_path = make_pdf(tmp_path / "doc.pdf")
    good = receipt.build_receipt(pdf_path, page=1, cell_text="1,234", source="local")
    bad = {**good, "cell_text": "9,999"}
    receipts_file = write_jsonl(tmp_path / "receipts.jsonl", [good, bad])
    out_json = tmp_path / "out" / "check.json"
    code = receipt.main(
        ["--receipt", str(receipts_file), "--pdf", str(pdf_path), "--out-json", str(out_json), "--quiet"]
    )
    assert code == 1
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["status"] == "TAMPERED"
    assert report["summary"] == {"total": 2, "VALID": 1, "TAMPERED": 1, "MISSING_SOURCE": 0}
    assert report["network_calls"] == 0 and report["llm_calls"] == 0
    assert [r["status"] for r in report["results"]] == ["VALID", "TAMPERED"]

    single = tmp_path / "one.json"
    single.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
    assert receipt.main(["--receipt", str(single), "--pdf", str(pdf_path), "--quiet"]) == 0
    assert receipt.main(["--receipt", str(single), "--pdf", str(tmp_path / "absent.pdf"), "--quiet"]) == 2
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert receipt.main(["--receipt", str(broken), "--pdf", str(pdf_path), "--quiet"]) == receipt.EXIT_INPUT

    # 실제 프로세스로도 같은 종료 코드가 나온다
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "verify_receipt.py"),
            "--receipt",
            str(receipts_file),
            "--pdf",
            str(pdf_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1
    assert "TAMPERED" in proc.stdout and "VALID" in proc.stdout


# ================================================================ M11 · Abstention Tax Curve


def test_curve_sweep_counts_and_monotonicity():
    items = curve.load_items(CURVE / "synthetic_scores.jsonl")
    assert len(items) == 40
    thresholds = curve.parse_thresholds(None, 0.05)
    assert thresholds[0] == 0.0 and thresholds[-1] == 1.0 and len(thresholds) == 21
    rows = curve.sweep(items, thresholds)
    assert len(rows) == 21

    low = next(r for r in rows if r["threshold"] == 0.0)
    assert low["coverage"] == 1.0 and low["hallucination_rate"] == 1.0
    assert low["overall_accuracy"] == pytest.approx(0.5)  # 맞게 답한 20개 + 기권한 함정 0개

    mid = next(r for r in rows if r["threshold"] == 0.65)
    assert mid["coverage"] == pytest.approx(0.6)  # 답변 가능 30개 중 18개
    assert mid["hallucination_rate"] == pytest.approx(0.1)  # 함정 10개 중 1개
    assert mid["answerable_accuracy"] == 1.0
    assert mid["overall_accuracy"] == pytest.approx((18 + 9) / 40)

    top = rows[-1]
    assert top["coverage"] == 0.0 and top["hallucination_rate"] == 0.0
    assert top["answerable_accuracy"] is None  # 0으로 채우지 않는다
    assert top["overall_accuracy"] == pytest.approx(10 / 40)  # 함정 10개만 기권으로 옳음

    # 문턱이 오를수록 답변율·환각률 모두 내려간다(Abstention Tax)
    for prev, nxt in zip(rows, rows[1:], strict=False):
        assert nxt["coverage"] <= prev["coverage"]
        assert nxt["hallucination_rate"] <= prev["hallucination_rate"]
        assert nxt["answered"] <= prev["answered"]


def test_curve_operating_point_selection():
    items = curve.load_items(CURVE / "synthetic_scores.jsonl")
    curve_rows = curve.sweep(items, curve.parse_thresholds(None, 0.05))
    op = curve.pick_operating_point(curve_rows, 0.10)
    assert op is not None
    assert op["threshold"] == 0.65
    assert op["coverage"] == pytest.approx(0.6) and op["hallucination_rate"] == pytest.approx(0.1)
    # 환각률 0을 요구하면 함정 최고점(0.74)을 넘겨야 한다
    strict = curve.pick_operating_point(curve_rows, 0.0)
    assert strict is not None and strict["threshold"] == 0.75 and strict["hallucination_rate"] == 0.0
    # 스윕 범위에 만족하는 문턱이 없으면 None (예: 0 미만)
    assert curve.pick_operating_point(curve_rows, -0.01) is None


def test_curve_reference_points_keep_measured_and_estimated_apart():
    report = curve.build_report(
        curve.load_items(CURVE / "synthetic_scores.jsonl"),
        curve.parse_thresholds(None, 0.05),
        label="synthetic demo",
        status="synthetic",
        target_hallucination=0.10,
    )
    points = report["reference_points"]
    assert [p["status"] for p in points] == ["measured", "estimated"]
    measured, estimated = points
    assert measured["coverage"] == 0.927 and measured["hallucination_rate"] == 0.055
    assert measured["counts"]["coverage"] == {"numerator": 278, "denominator": 300}
    assert measured["counts"]["hallucination_rate"] == {"numerator": 11, "denominator": 200}
    assert estimated["counts"] is None and estimated["coverage"] == 0.80 and estimated["hallucination_rate"] == 0.02
    assert any("87.7%" in note for note in report["notes"])
    assert report["operating_point"]["threshold"] == 0.65

    md = curve.to_markdown(report)
    assert "**measured (실측)**" in md and "*estimated (추정)*" in md
    assert "약 80.0%" in md and "약 2.0%" in md
    assert "92.7% (278/300)" in md and "5.5% (11/200)" in md
    assert "데이터 성격(status): `synthetic`" in md
    assert "▶ 운영점" in md

    # 예시 JSON 파일도 같은 두 점을 같은 라벨로 담는다
    ref_file = json.loads((CURVE / "pr29_reference_points.json").read_text(encoding="utf-8"))
    assert [p["status"] for p in ref_file["reference_points"]] == ["measured", "estimated"]
    assert ref_file["reference_points"] == points


def test_curve_writes_json_csv_svg_md_and_reference_only(tmp_path: Path):
    out_json, out_csv = tmp_path / "curve.json", tmp_path / "curve.csv"
    out_svg, out_md = tmp_path / "curve.svg", tmp_path / "curve.md"
    argv = [
        "--items",
        str(CURVE / "synthetic_scores.jsonl"),
        "--label",
        "synthetic demo",
        "--status",
        "synthetic",
        "--target-hallucination",
        "0.10",
        "--out-json",
        str(out_json),
        "--out-csv",
        str(out_csv),
        "--out-svg",
        str(out_svg),
        "--out-md",
        str(out_md),
        "--quiet",
    ]
    assert curve.main(argv) == 0
    for path in (out_json, out_csv, out_svg, out_md):
        assert path.exists() and path.stat().st_size > 0
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["schema_version"] == "abstention-tax-curve-v1"
    assert report["status"] == "synthetic" and report["source"] is None
    assert report["items"] == {"total": 40, "answerable": 30, "traps": 10}

    rows = list(csv.DictReader(out_csv.read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 21
    assert rows[0]["threshold"] == "0.0" and float(rows[0]["coverage"]) == 1.0
    assert rows[-1]["answerable_accuracy"] == ""  # 미측정은 빈 칸(0 아님)

    svg = out_svg.read_text(encoding="utf-8")
    assert svg.startswith("<svg ") and svg.rstrip().endswith("</svg>")
    assert "Abstention Tax Curve — synthetic demo" in svg
    assert svg.count("<polyline") == 1
    assert "measured 참고 점" in svg and "estimated 참고 점 (약)" in svg
    assert svg.count('stroke-dasharray="3 2"') >= 2  # 추정 점은 점선 테두리
    # 같은 입력이면 같은 SVG가 나온다(타임스탬프 없음)
    first = svg
    assert curve.main(argv) == 0
    assert out_svg.read_text(encoding="utf-8") == first

    # 참고 점만 출력(no items)
    only = curve.main(["--reference-only", "--label", "ref only", "--out-md", str(tmp_path / "ref.md"), "--quiet"])
    assert only == 0
    ref_md = (tmp_path / "ref.md").read_text(encoding="utf-8")
    assert "(items 없이 참고 데이터 점만 출력했습니다.)" in ref_md
    assert "**measured (실측)**" in ref_md and "*estimated (추정)*" in ref_md


def test_curve_rejects_bad_inputs(tmp_path: Path):
    bad_score = write_jsonl(tmp_path / "bad.jsonl", [{"id": "q", "score": 1.5, "trap": False, "correct": True}])
    with pytest.raises(curve.CurveInputError, match="score"):
        curve.load_items(bad_score)
    no_correct = write_jsonl(tmp_path / "nocorrect.jsonl", [{"id": "q", "score": 0.5, "trap": False}])
    with pytest.raises(curve.CurveInputError, match="correct"):
        curve.load_items(no_correct)
    trap_is_fine = write_jsonl(tmp_path / "trap.jsonl", [{"id": "t", "score": 0.5, "trap": True}])
    assert curve.load_items(trap_is_fine)[0]["trap"] is True
    with pytest.raises(curve.CurveInputError, match="thresholds"):
        curve.parse_thresholds("0.5,2", 0.05)
    with pytest.raises(curve.CurveInputError, match="status"):
        curve.build_report(None, [], label="x", status="guessed")
    assert curve.main(["--items", str(tmp_path / "absent.jsonl"), "--quiet"]) == curve.EXIT_INPUT


# ================================================================ M7 · PR Gate 워크플로


def test_pr_gate_workflow_is_valid_and_wired_to_examples():
    text = WORKFLOW.read_text(encoding="utf-8")
    doc: Any = yaml.safe_load(text)
    assert isinstance(doc, dict)
    assert doc["name"] == "rag-studio-gate"
    triggers: Any = doc.get("on") or doc.get(True)  # YAML 1.1에서는 bare on이 True로 읽힌다
    assert isinstance(triggers, dict)
    assert {"pull_request", "workflow_call", "workflow_dispatch"} <= set(triggers)
    assert doc["permissions"]["pull-requests"] == "write"
    assert doc["permissions"]["contents"] == "read"
    assert not doc.get("permissions", {}).get("actions")  # 최소 권한만

    job = doc["jobs"]["gate"]
    steps = job["steps"]
    uses = [s.get("uses", "") for s in steps]
    assert any(u.startswith("actions/checkout@") for u in uses)
    assert any(u.startswith("actions/setup-python@") for u in uses)
    assert any(u.startswith("actions/upload-artifact@") for u in uses)
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "scripts/judge_external.py" in runs
    assert "--baseline dist/pr-gate/baseline.json" in runs
    assert "--policy" in runs and "--comment-out dist/pr-gate/gate-comment.md" in runs
    assert "gh pr comment" in runs and "--body-file dist/pr-gate/gate-comment.md" in runs
    # 게이트 실패 시 exit 1로 머지를 막는다
    fail_steps = [s for s in steps if s.get("if", "").find("exit_code != '0'") >= 0]
    assert fail_steps and "exit 1" in fail_steps[-1]["run"]
    assert any(s.get("id") == "gate" for s in steps)

    # 기본 경로 4개는 저장소에 실제로 있는 예시 파일이어야 한다
    env = job["env"]
    for key, expected in (
        ("ANSWERS_PATH", "examples/pr-gate/answers.candidate.jsonl"),
        ("BASELINE_ANSWERS_PATH", "examples/pr-gate/answers.baseline.jsonl"),
        ("GOLD_PATH", "examples/pr-gate/gold.jsonl"),
        ("POLICY_PATH", "examples/pr-gate/gate-policy.json"),
    ):
        assert expected in env[key]
        assert (ROOT / expected).is_file(), expected

    # 워크플로가 기본값으로 도는 두 채점이 실제로 같은 종료 코드를 낸다
    base = judge.judge_files(PR_GATE / "answers.baseline.jsonl", PR_GATE / "gold.jsonl", label="baseline")
    cand = judge.judge_files(PR_GATE / "answers.candidate.jsonl", PR_GATE / "gold.jsonl", label="PR candidate")
    policy = judge.load_policy(PR_GATE / "gate-policy.json")
    assert judge.evaluate_gate(base, cand, policy)["passed"] is True
    regressed = judge.judge_files(PR_GATE / "answers.regressed.jsonl", PR_GATE / "gold.jsonl", label="PR regressed")
    assert judge.evaluate_gate(base, regressed, policy)["passed"] is False


def test_p1_scripts_are_offline_stdlib_only():
    forbidden = ("httpx", "requests", "openai", "anthropic", "urllib", "http.client", "socket", "subprocess")
    for name in SCRIPTS:
        source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in source, f"{name}에 네트워크·외부 호출 흔적({token})이 있으면 안 돼요"
        assert "paid_api_calls" in source or "유료 API" in source
