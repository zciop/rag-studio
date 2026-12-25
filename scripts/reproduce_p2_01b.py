"""P2-01b 독해 게이트(Reader gate) 정책 확인. 문턱, 점수 경계, 문서 수치를 오프라인으로 대조한다(결과 재현이 아니다).

유료 API 호출 0회 · ONNX 모델 다운로드 0회 · 네트워크 호출 0회.
`runtime/reader_gate.py`의 결정적 정책(ko cross-encoder logit ≥ 1.026, en QA margin ≥ 6.33)을
합성 샘플에 실제로 실행하고, `docs/P2_01B_READER_GATE.md`에 적힌 벤치 수치(분수 → 백분율)와
정책 값이 코드와 일치하는지 확인한 뒤 JSON 영수증(`reproduced_at`, `paid_calls`, `cost_usd`)을 낸다.

정직한 범위: 이것은 **정책·문턱·영수증 검증**이지 KorQuAD 1.0 / SQuAD 2.0 전체 벤치 재실행이
아니다. 점수를 만든 exp/reader-probe 실행(CI run 51736124008)의 로그는 저장소에 없고 다시
호출하지도 않는다(`docs/P2_01B_READER_GATE.md` §10).

사용: uv run python scripts/reproduce_p2_01b.py --verify
      uv run python scripts/reproduce_p2_01b.py --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rag_studio.runtime import generate as gen
from rag_studio.runtime import reader_gate as gate

ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = ROOT / "docs" / "P2_01B_READER_GATE.md"
POLICY_PATH = ROOT / "backend" / "src" / "rag_studio" / "runtime" / "reader_gate.py"

# docs/P2_01B_READER_GATE.md에 실제로 적힌 문장·표 행. 하나라도 없어지거나 값이 바뀌면 실패한다.
DOC_CLAIMS: tuple[tuple[str, str], ...] = (
    (
        "goal_row_abstain",
        "| 함정·없는 글에 답하지 않기 (en 함정 ≤10/100, ko 없는 글 ≤2/100) | 없는 글 **1/100** | "
        "함정 **8/100** (없는 글 5/100) | 달성 |",
    ),
    (
        "goal_row_key_facts",
        "| 핵심 사실 유지 (ko 85.3%→≥90%, en 80.3%→≥88%) | **278/300 (92.7%)** | **266/300 (88.7%)** | 달성 |",
    ),
    (
        "goal_row_abstention",
        "| 정답 문항 보류 증가 ≤5%p | **3.7%** (기준 3.3%, **+0.4%p**) | **9.0%** (기준 9.3%, **−0.3%p**) | 달성 |",
    ),
    (
        "ko_policy",
        "- **ko**: 게이트 `onnx-community/bge-reranker-v2-m3-ONNX`(q8) cross logit ≥ **1.026** + 문장 선택 "
        "`onnx-community/mdeberta-v3-base-squad2-ONNX`(fp32) 최고 span 문장",
    ),
    (
        "en_policy",
        "- **en**: 게이트·문장 선택 모두 `holisticon/deberta-v3-large-squad2-onnx`(fp32) **margin ≥ 6.33**",
    ),
    ("p2_01_baseline_key_facts", "| 기준(추출형, 0.34) 핵심 사실 | 256/300 (85.3%) ✓ | 241/300 (80.3%) ✓ |"),
    ("p2_01_baseline_abstain", "| 기준 없는 글에 답함 · 함정에 답함 | 17/100 | 19/100 · 86/100 ✓ |"),
    ("bench_ko", "| ko | 1.026 | 11/300 = 3.7% | **1/100** | — | **278/300 = 92.7%** | 254/300 = 84.7% |"),
    ("bench_en", "| en | 6.33 | 27/300 = 9.0% | 5/100 | **8/100** | **266/300 = 88.7%** | 256/300 = 85.3% |"),
    ("abstention_ko", "| ko 정답 300 중 보류 | 10 (3.3%) | 25 (8.3%) | 11 (3.7%) — 기준 대비 +0.4%p |"),
    ("abstention_en", "| en 정답 300 중 보류 | 28 (9.3%) | 52 (17.3%) | 27 (9.0%) — 기준 대비 −0.3%p |"),
    ("license_none", "**라이선스**: 세 저장소 모두 Hugging Face 모델 카드의 `license` 필드가 **None(미표기)** 다."),
    ("local_7b_blocked", "- **로컬 7B 생성 모델 BLOCKED** (P2-01 그대로): 60초 한도 초과, CPU 4코어에서 못 잰다."),
    ("paid_calls_zero", "**유료 외부 API 호출 0회, Nebius 키·크레딧 사용 0.**"),
)

# (이름, 분자, 분모, 문서가 적은 백분율). 분수→백분율을 스크립트가 다시 계산해 맞춘다.
RATIOS: tuple[tuple[str, int, int, str], ...] = (
    ("ko key facts — P2-01 baseline", 256, 300, "85.3%"),
    ("ko key facts — Reader Gate", 278, 300, "92.7%"),
    ("en key facts — P2-01 baseline", 241, 300, "80.3%"),
    ("en key facts — Reader Gate", 266, 300, "88.7%"),
    ("ko abstention — P2-01 baseline", 10, 300, "3.3%"),
    ("ko abstention — Reader Gate", 11, 300, "3.7%"),
    ("en abstention — P2-01 baseline", 28, 300, "9.3%"),
    ("en abstention — Reader Gate", 27, 300, "9.0%"),
    ("ko key facts — reader sentence only", 254, 300, "84.7%"),
    ("en key facts — reader sentence only", 256, 300, "85.3%"),
    ("en key facts — tune", 251, 278, "90.3%"),
)

KO_TEXT = "직원은 매년 15일의 연차 유급휴가를 받는다. 신청은 하루 전까지 한다."
KO_EVIDENCE = (
    gen.EvidenceItem("ko-c1", KO_TEXT),
    gen.EvidenceItem("ko-c2", "회식비는 팀별로 월 10만 원까지 지원한다."),
)
KO_QUESTION = "연차 휴가는 1년에 며칠인가요?"
KO_SPAN = (KO_TEXT.index("15일"), KO_TEXT.index("15일") + len("15일"))

EN_TEXT = "Employees receive 15 days of paid annual leave each year. Requests must be filed one day in advance."
EN_EVIDENCE = (
    gen.EvidenceItem("en-c1", EN_TEXT),
    gen.EvidenceItem("en-c2", "Team dinners are reimbursed up to 100 dollars per month."),
)
EN_QUESTION = "How many days of annual leave do employees receive each year?"
EN_SPAN = (EN_TEXT.index("15 days"), EN_TEXT.index("15 days") + len("15 days"))


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_doc(doc_text: str) -> list[dict[str, Any]]:
    return [_check(key, needle in doc_text, "docs/P2_01B_READER_GATE.md") for key, needle in DOC_CLAIMS]


def check_arithmetic(doc_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for label, num, den, doc_pct in RATIOS:
        computed = round(num / den * 100, 1)
        doc_value = float(doc_pct.rstrip("%"))
        ok = computed == doc_value and f"{num}/{den}" in doc_text and doc_pct in doc_text
        out.append(
            {
                "name": label,
                "fraction": f"{num}/{den}",
                "computed_pct": f"{computed:.1f}%",
                "doc_pct": doc_pct,
                "ok": ok,
            }
        )
    return out


def check_runtime(doc_text: str) -> list[dict[str, Any]]:
    ko, en = gate.policy_for("ko"), gate.policy_for("en")
    unknown_rejected = False
    try:
        gate.policy_for("fr")
    except ValueError:
        unknown_rejected = True
    return [
        _check("languages", sorted(gate.POLICIES) == ["en", "ko"], f"POLICIES={sorted(gate.POLICIES)}"),
        _check("score_kinds", gate.SCORE_KINDS == ("margin", "span", "p_ans", "logit"), f"{gate.SCORE_KINDS}"),
        _check(
            "ko_policy",
            ko.language == "ko"
            and ko.score == "logit"
            and ko.threshold == 1.026
            and ko.model == "onnx-community/bge-reranker-v2-m3-ONNX"
            and ko.sentence_model == "onnx-community/mdeberta-v3-base-squad2-ONNX",
            f"score={ko.score} threshold={ko.threshold} model={ko.model} sentence_model={ko.sentence_model}",
        ),
        _check(
            "en_policy",
            en.language == "en"
            and en.score == "margin"
            and en.threshold == 6.33
            and en.model == "holisticon/deberta-v3-large-squad2-onnx"
            and en.sentence_model is None,
            f"score={en.score} threshold={en.threshold} model={en.model} sentence_model={en.sentence_model}",
        ),
        _check(
            "thresholds_match_doc",
            str(ko.threshold) in doc_text and str(en.threshold) in doc_text,
            f"ko={ko.threshold} en={en.threshold}",
        ),
        _check("unknown_language_rejected", unknown_rejected, "policy_for('fr') raises ValueError"),
    ]


def check_boundaries() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for label, threshold in (("ko", 1.026), ("en", 6.33)):
        at = gate.decide([threshold], threshold)
        below = gate.decide([math.nextafter(threshold, -math.inf)], threshold)
        out.append(
            _check(
                f"decide[{label}]_opens_at_exact_threshold",
                at.open and at.score == threshold and at.best_index == 0,
                f"score={at.score} threshold={at.threshold} open={at.open}",
            )
        )
        out.append(
            _check(
                f"decide[{label}]_closes_just_below_threshold",
                not below.open and below.score < threshold,
                f"score={below.score!r} threshold={below.threshold} open={below.open}",
            )
        )
    empty = gate.decide([], 1.026)
    out.append(
        _check(
            "decide_empty_closes_without_infinity_in_json",
            not empty.open
            and empty.best_index is None
            and empty.score == float("-inf")
            and empty.note()["score"] is None,
            f"note={empty.note()}",
        )
    )
    out.append(
        _check(
            "question_score_takes_max",
            gate.question_score([0.2, 1.026, 0.4]) == 1.026 and gate.question_score([]) == float("-inf"),
            "max([0.2, 1.026, 0.4]) = 1.026, max([]) = -inf",
        )
    )
    margin = gate.qa_score("margin", span_logit=10.0, null_logit=3.67, p_null=0.0243)
    out.append(
        _check(
            "qa_score_margin_boundary_opens_en_gate",
            margin == 6.33 and gate.decide([margin], gate.policy_for("en").threshold).open,
            f"span_logit=10.0 null_logit=3.67 -> margin={margin!r}",
        )
    )
    out.append(
        _check(
            "qa_score_span_and_p_ans",
            gate.qa_score("span", span_logit=4.0, null_logit=-1.5, p_null=0.2) == 4.0
            and gate.qa_score("p_ans", span_logit=4.0, null_logit=-1.5, p_null=0.2) == 0.8,
            "span=4.0, p_ans=0.8",
        )
    )
    rejected: list[str] = []
    for name, call in (
        ("qa_score_logit", lambda: gate.qa_score("logit", span_logit=1.0, null_logit=0.0, p_null=0.5)),
        (
            "gated_extractive_scores",
            lambda: gate.gated_extractive(KO_QUESTION, KO_EVIDENCE, [1.0], gate.policy_for("ko")),
        ),
        (
            "gated_extractive_spans",
            lambda: gate.gated_extractive(KO_QUESTION, KO_EVIDENCE, [1.0, 2.0], gate.policy_for("ko"), spans=[None]),
        ),
    ):
        try:
            call()
        except ValueError:
            rejected.append(name)
    out.append(
        _check(
            "invalid_inputs_rejected",
            len(rejected) == 3,
            f"ValueError raised for: {', '.join(rejected)}",
        )
    )
    return out


def run_cases() -> list[dict[str, Any]]:
    multi_chunk = (
        gen.EvidenceItem("ko-m1", KO_TEXT, members=(("ko-m1", KO_TEXT), ("ko-m2", "신청은 하루 전까지 한다."))),
        KO_EVIDENCE[1],
    )
    just_below_ko = math.nextafter(1.026, -math.inf)
    just_below_en = math.nextafter(6.33, -math.inf)
    en_margin = gate.qa_score("margin", span_logit=10.0, null_logit=3.67, p_null=0.0243)
    specs: tuple[tuple[Any, ...], ...] = (
        ("ko_open_at_threshold", "ko", KO_QUESTION, KO_EVIDENCE, [1.026, 0.41], [KO_SPAN, None], "answered", True),
        (
            "ko_closed_below_threshold",
            "ko",
            KO_QUESTION,
            KO_EVIDENCE,
            [just_below_ko, 0.41],
            [KO_SPAN, None],
            "abstained",
            False,
        ),
        ("ko_cross_encoder_no_spans", "ko", KO_QUESTION, KO_EVIDENCE, [2.5, 0.1], None, "answered", False),
        (
            "ko_multi_chunk_evidence_ignores_span",
            "ko",
            KO_QUESTION,
            multi_chunk,
            [5.0, 0.1],
            [KO_SPAN, None],
            "answered",
            False,
        ),
        ("ko_no_evidence", "ko", KO_QUESTION, (), [], [], "abstained", False),
        (
            "en_open_at_margin_threshold",
            "en",
            EN_QUESTION,
            EN_EVIDENCE,
            [en_margin, 0.2],
            [EN_SPAN, None],
            "answered",
            True,
        ),
        (
            "en_closed_below_margin_threshold",
            "en",
            EN_QUESTION,
            EN_EVIDENCE,
            [just_below_en, 0.2],
            [EN_SPAN, None],
            "abstained",
            False,
        ),
    )
    cases: list[dict[str, Any]] = []
    for name, language, question, evidence, scores, spans, expect_status, expect_reader_sentence in specs:
        policy = gate.policy_for(language)
        result, decision = gate.gated_extractive(question, evidence, scores, policy, spans)
        reader_sentence = bool(result.notes.get("reader_sentence", False))
        abstain_reason = None if result.status == "answered" else result.notes.get("reason")
        cases.append(
            {
                "name": name,
                "language": language,
                "policy_score": policy.score,
                "threshold": policy.threshold,
                "evidence_scores": [float(s) for s in scores],
                "decision_open": decision.open,
                "best_index": decision.best_index,
                "status": result.status,
                "reader_sentence": reader_sentence,
                "citations": list(result.citations),
                "answer": result.answer,
                "reason": abstain_reason,
                "extractive_without_gate": gen.extractive(question, evidence, 3, 0.5).status
                if evidence
                else "abstained",
                "expected_status": expect_status,
                "expected_reader_sentence": expect_reader_sentence,
                "ok": result.status == expect_status and reader_sentence == expect_reader_sentence,
            }
        )
    return cases


def build_receipt(doc_path: Path) -> dict[str, Any]:
    doc_text = doc_path.read_text(encoding="utf-8")
    doc_checks = check_doc(doc_text)
    arithmetic = check_arithmetic(doc_text)
    runtime_checks = check_runtime(doc_text)
    boundaries = check_boundaries()
    cases = run_cases()
    all_ok = (
        all(c["ok"] for c in doc_checks)
        and all(a["ok"] for a in arithmetic)
        and all(r["ok"] for r in runtime_checks)
        and all(b["ok"] for b in boundaries)
        and all(c["ok"] for c in cases)
    )
    return {
        "kind": "p2-01b-policy-repro",
        "schema_version": 1,
        "reproduced_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "paid_calls": 0,
        "cost_usd": 0.0,
        "model_downloads": 0,
        "network_calls": 0,
        "counters_note": "Constants: this script has no code that calls a model, the network or a paid API.",
        "scope": (
            "Deterministic policy, threshold and score-boundary checks for runtime/reader_gate.py plus a "
            "consistency check of the numbers printed in docs/P2_01B_READER_GATE.md. NOT a rerun of the "
            "KorQuAD 1.0 / SQuAD 2.0 benchmark: the exp/reader-probe score logs (CI run 51736124008) are not "
            "stored in this repository and no reader model is executed."
        ),
        "sources": {
            "doc": "docs/P2_01B_READER_GATE.md",
            "doc_sha256": _sha256(doc_path),
            "policy_module": "backend/src/rag_studio/runtime/reader_gate.py",
            "policy_module_sha256": _sha256(POLICY_PATH),
        },
        "policies": {
            lang: {
                "language": p.language,
                "model": p.model,
                "score": p.score,
                "threshold": p.threshold,
                "sentence_model": p.sentence_model,
            }
            for lang, p in sorted(gate.POLICIES.items())
        },
        "doc_claims": doc_checks,
        "arithmetic": arithmetic,
        "runtime_checks": runtime_checks,
        "boundaries": boundaries,
        "cases": cases,
        "verified": all_ok,
        "limitations": [
            "Policy/receipt verification only — no KorQuAD/SQuAD question is downloaded and no ONNX reader model runs.",
            "The benchmark numbers are checked against docs/P2_01B_READER_GATE.md arithmetic, not re-measured here.",
            "The benchmark was scored offline from exp/reader-probe logs and is a same-seed validation set, "
            "not a held-out test (§6). The original goals (90% / 2%) are missed in English.",
            "Local 7B generation is still BLOCKED (60 s limit on 4-core CPU); the model cards declare "
            "license: None (opt-in install only).",
            "Paid Nebius cross-check has 0 calls so far; P2-02 real calls are scheduled for January 2027 "
            "(docs/P2_02_REAL_CALL_PREP.md).",
        ],
    }


def _print_human(receipt: dict[str, Any]) -> None:
    doc_ok = sum(1 for c in receipt["doc_claims"] if c["ok"])
    arith_ok = sum(1 for a in receipt["arithmetic"] if a["ok"])
    runtime_ok = sum(1 for r in receipt["runtime_checks"] if r["ok"])
    boundary_ok = sum(1 for b in receipt["boundaries"] if b["ok"])
    case_ok = sum(1 for c in receipt["cases"] if c["ok"])

    print("P2-01B Reader Gate: policy check (offline). This does NOT reproduce the benchmark.")
    print(f"[document] {receipt['sources']['doc']}  sha256={receipt['sources']['doc_sha256'][:16]}…")
    print(
        f"  figures and policy lines found {doc_ok}/{len(receipt['doc_claims'])} · "
        f"fraction to percentage {arith_ok}/{len(receipt['arithmetic'])}"
    )
    print(f"[policy] {receipt['sources']['policy_module']}  sha256={receipt['sources']['policy_module_sha256'][:16]}…")
    for lang, p in receipt["policies"].items():
        print(
            f"  {lang}  score={p['score']}  threshold≥{p['threshold']}  model={p['model']}  "
            f"sentence_model={p['sentence_model']}"
        )
    print(
        f"  policy matches document {runtime_ok}/{len(receipt['runtime_checks'])} · "
        f"threshold boundaries {boundary_ok}/{len(receipt['boundaries'])}"
    )
    print(f"[samples] gate rule on made-up evidence {case_ok}/{len(receipt['cases'])}")
    for case in receipt["cases"]:
        mark = "✓" if case["ok"] else "✗"
        answer = (case["answer"] or "").replace("\n", " ")
        if len(answer) > 44:
            answer = answer[:44] + "…"
        tail = f"answer={answer!r}" if case["status"] == "answered" else "refused"
        print(
            f"  {mark} {case['name']}: {case['language']} {case['policy_score']} {case['evidence_scores']} "
            f"open={case['decision_open']} -> {case['status']} reader_sentence={case['reader_sentence']} {tail}"
        )
    for group, keys in (
        ("document", receipt["doc_claims"]),
        ("arithmetic", receipt["arithmetic"]),
        ("policy", receipt["runtime_checks"]),
        ("boundary", receipt["boundaries"]),
    ):
        failed = [item["name"] for item in keys if not item["ok"]]
        if failed:
            print(f"  ✗ {group} failed: {', '.join(failed)}")
    failed_cases = [c["name"] for c in receipt["cases"] if not c["ok"]]
    if failed_cases:
        print(f"  ✗ samples failed: {', '.join(failed_cases)}")
    print(
        "This script calls no model, network or paid API, so the zeros in the JSON output are constants, "
        "not measurements."
    )
    print("To measure again, run the 'Studio Reader Gate benchmark' workflow.")
    print(f"Policy check: {'passed' if receipt['verified'] else 'FAILED'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the Reader Gate rule, thresholds and documented figures offline. Not a benchmark run.",
    )
    parser.add_argument("--verify", action="store_true", help="Run the checks (same as the default).")
    parser.add_argument("--json", action="store_true", help="Print JSON only.")
    parser.add_argument(
        "--doc", type=Path, default=DOC_PATH, help="Document to check (default docs/P2_01B_READER_GATE.md)."
    )
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    receipt = build_receipt(args.doc)
    if args.json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    else:
        _print_human(receipt)
    return 0 if receipt["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
