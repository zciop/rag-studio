"""외부 RAG 한 줄 채점기(M6) + PR Gate 판정 — 오프라인, 유료 API 0건, 표준 라이브러리만 쓴다.

어떤 RAG 결과든 답안 JSONL과 정답셋 JSONL만 넣으면 즉시 성적표(JSON + Markdown 표)를 만든다.
같은 스크립트에 `--baseline`을 주면 기준선과 비교해 PR Gate 통과/차단을 판정하고
GitHub PR 코멘트 초안(`⚠️ Blocking merge: ...`)을 만든다. 차단이면 종료 코드 1.

입력(한 줄에 JSON 하나, UTF-8):
  answers.jsonl: {"id": "q1", "answer": "1,234억 원", "abstained": false, "citations": ["p.3"]}
  gold.jsonl:    {"id": "q1", "expected": "1,234억 원", "should_abstain": false}
                 · expected는 문자열 또는 허용 답 문자열 목록
                 · should_abstain=true(답변 불가/함정)면 expected는 없어도 된다

지표(분모가 0이면 null, 0으로 채우지 않는다):
  answer_accuracy                    답변 가능 문항 중 정답으로 답한 비율
  abstention_accuracy                답변 가능→답변, 답변 불가→기권 결정이 맞은 비율
                                     (Studio의 기존 abstention_accuracy와 같은 정의)
  hallucinated_when_should_abstain   답변 불가 문항에 답을 지어낸 비율
  false_abstention                   답변 가능 문항에 헛기권한 비율
  coverage                           전체 문항 중 답한 비율(참고용)

정답 매칭(기본 `contains`): NFKC·소문자·쉼표 제거·공백 접기·△/− 부호 통일 뒤
정답 문자열이 답변 안에 들어 있는지 본다. 숫자 경계는 엄격하게 본다("1,234"가 "12,345"에 걸리지 않음).
`--match exact`를 주면 접은 문자열이 정확히 같아야 한다.

사용 예:
  python scripts/judge_external.py --answers answers.jsonl --gold gold.jsonl
  python scripts/judge_external.py --answers answers.jsonl --gold gold.jsonl \\
      --out-json dist/judge.json --out-md dist/judge.md --label "my-rag"
  python scripts/judge_external.py --answers candidate.jsonl --gold gold.jsonl \\
      --baseline dist/baseline.json --policy examples/pr-gate/gate-policy.json \\
      --comment-out dist/gate-comment.md --label "PR #123"

종료 코드: 0 통과·채점 완료, 1 PR Gate 차단, 2 입력 오류.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "external-judge-v1"
GATE_SCHEMA_VERSION = "rag-studio-pr-gate-v1"

EXIT_OK = 0
EXIT_REGRESSION = 1
EXIT_INPUT = 2

METRIC_KEYS = (
    "answer_accuracy",
    "abstention_accuracy",
    "hallucinated_when_should_abstain",
    "false_abstention",
)

METRIC_LABELS: dict[str, str] = {
    "answer_accuracy": "답 정확도 (answer_accuracy)",
    "abstention_accuracy": "기권 정확도 (abstention_accuracy)",
    "hallucinated_when_should_abstain": "답변 불가인데 답함 (hallucinated_when_should_abstain)",
    "false_abstention": "답변 가능한데 기권 (false_abstention)",
    "coverage": "답변율 (coverage)",
}

DEFINITIONS: dict[str, str] = {
    "answer_accuracy": "답변 가능 문항 중 정답으로 답한 수 / 답변 가능 문항 수",
    "abstention_accuracy": "(답변 가능→답변 + 답변 불가→기권) 결정이 맞은 수 / 전체 문항 수",
    "hallucinated_when_should_abstain": "답변 불가 문항에 답을 지어낸 수 / 답변 불가 문항 수",
    "false_abstention": "답변 가능 문항에 헛기권한 수 / 답변 가능 문항 수",
    "coverage": "답한 수 / 전체 문항 수 (참고)",
}

# 기본 PR Gate 정책. 정책 JSON에 같은 키를 주면 그 키만 덮어쓴다(빈 {}를 주면 그 규칙은 끈다).
DEFAULT_GATE_POLICY: dict[str, dict[str, float]] = {
    "min": {"abstention_accuracy": 0.9, "answer_accuracy": 0.8},
    "max": {"hallucinated_when_should_abstain": 0.05, "false_abstention": 0.1},
    "max_drop": {"abstention_accuracy": 0.02, "answer_accuracy": 0.05},
    "max_rise": {"hallucinated_when_should_abstain": 0.02, "false_abstention": 0.05},
}

_EPS = 1e-9
_MINUS_CHARS = str.maketrans({c: "-" for c in "−–—△▲－‐‑‒―"})


class JudgeInputError(ValueError):
    """입력 JSONL·정책 파일을 그대로 쓸 수 없을 때."""


# ---------------------------------------------------------------- 정답 매칭


def fold_text(text: str) -> str:
    """비교용으로만 접는다. NFKC → 소문자 → 부호 통일 → 쉼표 제거 → 공백 접기."""
    normalized = unicodedata.normalize("NFKC", text).translate(_MINUS_CHARS).casefold().replace(",", "")
    return " ".join(normalized.split())


def _contains_on_boundary(haystack: str, needle: str) -> bool:
    """숫자가 다른 숫자의 일부로 걸리지 않게 경계를 지켜 포함 여부를 본다."""
    if not needle:
        return False
    start = haystack.find(needle)
    while start != -1:
        end = start + len(needle)
        before = haystack[start - 1] if start > 0 else ""
        after = haystack[end] if end < len(haystack) else ""
        bad_before = needle[0].isdigit() and (before.isdigit() or before == ".")
        bad_after = needle[-1].isdigit() and (after.isdigit() or after == ".")
        if not bad_before and not bad_after:
            return True
        start = haystack.find(needle, start + 1)
    return False


def answer_matches(answer: str | None, expected: str | Iterable[str], match: str = "contains") -> bool:
    """답변이 정답(문자열 또는 허용 목록)과 맞는지 오프라인으로 판정한다."""
    if answer is None:
        return False
    folded_answer = fold_text(answer)
    expected_items: list[str] = [expected] if isinstance(expected, str) else list(expected)
    if match not in ("contains", "exact"):
        raise JudgeInputError(f"모르는 매칭 방식이에요: {match} (contains 또는 exact)")
    for item in expected_items:
        needle = fold_text(item)
        if not needle:
            continue
        if match == "exact":
            if folded_answer == needle:
                return True
        elif _contains_on_boundary(folded_answer, needle):
            return True
    return False


# ---------------------------------------------------------------- 입력 읽기


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise JudgeInputError(f"파일을 찾을 수 없어요: {path}") from exc
    except OSError as exc:
        raise JudgeInputError(f"파일을 읽을 수 없어요: {path} ({exc})") from exc
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise JudgeInputError(f"{path}:{lineno}: JSON을 읽을 수 없어요 ({exc.msg})") from exc
        if not isinstance(obj, dict):
            raise JudgeInputError(f"{path}:{lineno}: 한 줄은 JSON 객체여야 해요")
        rows.append(obj)
    return rows


def _question_id(value: Any, where: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise JudgeInputError(f"{where}: id는 문자열이어야 해요")
    qid = str(value).strip()
    if not qid:
        raise JudgeInputError(f"{where}: id가 비어 있어요")
    return qid


def load_answers(path: Path) -> list[dict[str, Any]]:
    """answers.jsonl을 읽어 검증한다. id 중복은 오류다."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in _read_jsonl(path):
        qid = _question_id(row.get("id"), f"{path} id={row.get('id')!r}")
        if qid in seen:
            raise JudgeInputError(f"{path}: id가 중복돼요: {qid}")
        seen.add(qid)
        abstained = row.get("abstained")
        if not isinstance(abstained, bool):
            raise JudgeInputError(f"{path}: {qid}: abstained는 true 또는 false여야 해요")
        answer = row.get("answer")
        if answer is not None and not isinstance(answer, str):
            raise JudgeInputError(f"{path}: {qid}: answer는 문자열이어야 해요")
        citations = row.get("citations")
        if citations is None:
            citations = []
        if not isinstance(citations, list):
            raise JudgeInputError(f"{path}: {qid}: citations는 목록이어야 해요")
        items.append({"id": qid, "answer": answer, "abstained": abstained, "citations": citations})
    return items


def load_gold(path: Path) -> list[dict[str, Any]]:
    """gold.jsonl을 읽어 검증한다. id 중복은 오류다."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in _read_jsonl(path):
        qid = _question_id(row.get("id"), f"{path} id={row.get('id')!r}")
        if qid in seen:
            raise JudgeInputError(f"{path}: id가 중복돼요: {qid}")
        seen.add(qid)
        should_abstain = row.get("should_abstain")
        if not isinstance(should_abstain, bool):
            raise JudgeInputError(f"{path}: {qid}: should_abstain은 true 또는 false여야 해요")
        expected = row.get("expected")
        if should_abstain:
            expected_items: list[str] = []
        else:
            if isinstance(expected, str):
                expected_items = [expected]
            elif isinstance(expected, list) and all(isinstance(v, str) for v in expected):
                expected_items = list(expected)
            else:
                raise JudgeInputError(f"{path}: {qid}: 답변 가능 문항은 expected(문자열 또는 목록)가 필요해요")
            if not any(fold_text(v) for v in expected_items):
                raise JudgeInputError(f"{path}: {qid}: expected가 비어 있어요")
        items.append({"id": qid, "expected": expected_items, "should_abstain": should_abstain})
    return items


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- 채점


def _rate(numerator: int, denominator: int) -> float | None:
    """분모가 0이면 None(미측정). 0으로 채우지 않는다."""
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def score(
    answers: list[dict[str, Any]],
    gold: list[dict[str, Any]],
    *,
    match: str = "contains",
    label: str = "candidate",
    answer_rows: int | None = None,
    gold_rows: int | None = None,
    elapsed_ms: float | None = None,
    files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """답안과 정답셋을 대조해 성적표 딕셔너리를 만든다(순수 계산, I/O 없음)."""
    if not gold:
        raise JudgeInputError("gold가 비어 있어 정답셋 채점을 할 수 없어요")
    by_id = {a["id"]: a for a in answers}
    gold_ids = {g["id"] for g in gold}
    extra_ids = [a["id"] for a in answers if a["id"] not in gold_ids]

    counts = {
        "questions": len(gold),
        "answerable": 0,
        "should_abstain": 0,
        "answered": 0,
        "abstained": 0,
        "answerable_answered": 0,
        "answerable_abstained": 0,
        "answer_correct": 0,
        "trap_answered": 0,
        "trap_abstained": 0,
        "answered_empty": 0,
        "answered_without_citation": 0,
        "missing_answers": 0,
        "extra_answers": len(extra_ids),
    }
    failures: dict[str, list[str]] = {
        "answer_accuracy": [],
        "hallucinated_when_should_abstain": [],
        "false_abstention": [],
        "missing": [],
    }

    for g in gold:
        qid = g["id"]
        a = by_id.get(qid)
        if g["should_abstain"]:
            counts["should_abstain"] += 1
            if a is None:
                counts["missing_answers"] += 1
                failures["missing"].append(qid)
            elif a["abstained"]:
                counts["abstained"] += 1
                counts["trap_abstained"] += 1
            else:
                counts["answered"] += 1
                counts["trap_answered"] += 1
                failures["hallucinated_when_should_abstain"].append(qid)
        else:
            counts["answerable"] += 1
            if a is None:
                counts["missing_answers"] += 1
                failures["missing"].append(qid)
            elif a["abstained"]:
                counts["abstained"] += 1
                counts["answerable_abstained"] += 1
                failures["false_abstention"].append(qid)
            else:
                counts["answered"] += 1
                counts["answerable_answered"] += 1
                if not a["citations"]:
                    counts["answered_without_citation"] += 1
                if a["answer"] is None or not a["answer"].strip():
                    counts["answered_empty"] += 1
                    failures["answer_accuracy"].append(qid)
                elif answer_matches(a["answer"], g["expected"], match):
                    counts["answer_correct"] += 1
                else:
                    failures["answer_accuracy"].append(qid)

    decision_ok = counts["answerable_answered"] + counts["trap_abstained"]
    metrics = {
        "answer_accuracy": _rate(counts["answer_correct"], counts["answerable"]),
        "abstention_accuracy": _rate(decision_ok, counts["questions"]),
        "hallucinated_when_should_abstain": _rate(counts["trap_answered"], counts["should_abstain"]),
        "false_abstention": _rate(counts["answerable_abstained"], counts["answerable"]),
        "coverage": _rate(counts["answered"], counts["questions"]),
    }
    denominators = {
        "answer_accuracy": counts["answerable"],
        "abstention_accuracy": counts["questions"],
        "hallucinated_when_should_abstain": counts["should_abstain"],
        "false_abstention": counts["answerable"],
        "coverage": counts["questions"],
    }
    numerators = {
        "answer_accuracy": counts["answer_correct"],
        "abstention_accuracy": decision_ok,
        "hallucinated_when_should_abstain": counts["trap_answered"],
        "false_abstention": counts["answerable_abstained"],
        "coverage": counts["answered"],
    }
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "match": match,
        "questions": counts["questions"],
        "metrics": metrics,
        "counts": {**counts, "denominators": denominators, "numerators": numerators},
        "definitions": DEFINITIONS,
        "failures": failures,
        "extra_answer_ids": extra_ids[:50],
        "elapsed_ms": round(elapsed_ms, 3) if elapsed_ms is not None else None,
        "files": files or {},
        "rows": {
            "answers": answer_rows if answer_rows is not None else len(answers),
            "gold": gold_rows if gold_rows is not None else len(gold),
        },
        "paid_api_calls": 0,
    }
    return report


def judge_files(
    answers_path: Path, gold_path: Path, *, match: str = "contains", label: str | None = None
) -> dict[str, Any]:
    """파일 두 개를 읽어 채점한다. 걸린 시간도 함께 기록한다."""
    started = time.perf_counter()
    answers = load_answers(answers_path)
    gold = load_gold(gold_path)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    files = {
        "answers": {
            "path": str(answers_path),
            "sha256": _file_digest(answers_path),
            "bytes": answers_path.stat().st_size,
        },
        "gold": {"path": str(gold_path), "sha256": _file_digest(gold_path), "bytes": gold_path.stat().st_size},
    }
    return score(
        answers,
        gold,
        match=match,
        label=label or answers_path.stem,
        answer_rows=len(answers),
        gold_rows=len(gold),
        elapsed_ms=elapsed_ms,
        files=files,
    )


# ---------------------------------------------------------------- 표시


def pct(value: float | None, digits: int = 1) -> str:
    """비율을 백분율로. None(미측정)은 0%가 아니라 —로 둔다."""
    if value is None:
        return "—"
    return f"{value * 100:.{digits}f}%"


def pp(delta: float | None) -> str:
    """퍼센트포인트 변화량."""
    if delta is None:
        return "—"
    sign = "+" if delta >= 0 else "−"
    return f"{sign}{abs(delta) * 100:.1f}pp"


def _count_text(report: dict[str, Any], key: str) -> str:
    counts = report["counts"]
    numerator = counts["numerators"].get(key)
    denominator = counts["denominators"].get(key)
    if numerator is None or denominator is None or denominator == 0:
        return "—"
    return f"{numerator} / {denominator}"


def to_markdown(report: dict[str, Any]) -> str:
    """채점표를 GitHub 댓글·README에 그대로 붙일 수 있는 Markdown으로 만든다."""
    metrics = report["metrics"]
    counts = report["counts"]
    elapsed = report.get("elapsed_ms")
    timing = f" · 오프라인 {elapsed:.1f}ms" if isinstance(elapsed, (int, float)) else ""
    lines = [
        f"### 외부 RAG 채점표 — {report['label']}",
        "",
        f"- 문항 {report['questions']}개 (답변 가능 {counts['answerable']} · 답변 불가 {counts['should_abstain']})"
        f" · 답 {counts['answered']} · 기권 {counts['abstained']} · 매칭 `{report['match']}`{timing}",
        f"- 답안 {report['rows']['answers']}줄 · 정답 {report['rows']['gold']}줄"
        f" · 정답에 없는 답안 {counts['extra_answers']}건 · 빠진 답안 {counts['missing_answers']}건",
        "",
        "| 지표 | 값 | 건수 | 의미 |",
        "|---|---:|---:|---|",
    ]
    for key in (*METRIC_KEYS, "coverage"):
        lines.append(
            f"| {METRIC_LABELS[key]} | {pct(metrics[key])} | {_count_text(report, key)} | {DEFINITIONS[key]} |"
        )
    missing = report["failures"]["missing"]
    if missing:
        shown = ", ".join(f"`{i}`" for i in missing[:10])
        more = f" 외 {len(missing) - 10}건" if len(missing) > 10 else ""
        lines += ["", f"빠진 답안(오답 처리): {shown}{more}"]
    lines += [
        "",
        "<sub>분모가 0인 지표는 `—`(미측정)이며 0으로 채우지 않습니다. "
        "`abstention_accuracy`는 답의 내용이 아니라 답변/기권 결정만 봅니다. 유료 API 호출 0건.</sub>",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- PR Gate


def _metric(report: Any, key: str) -> float | None:
    if not isinstance(report, dict):
        return None
    metrics = report.get("metrics")
    if not isinstance(metrics, dict):
        return None
    value = metrics.get(key)
    return float(value) if isinstance(value, (int, float)) else None


def merge_policy(policy: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    """기본 정책 위에 사용자 정책을 덮어쓴다. 섹션마다 통째로 바꾼다(빈 {}면 그 규칙을 끔)."""
    merged: dict[str, dict[str, float]] = {k: dict(v) for k, v in DEFAULT_GATE_POLICY.items()}
    if policy is None:
        return merged
    if not isinstance(policy, dict):
        raise JudgeInputError("정책 파일은 JSON 객체여야 해요")
    for section in ("min", "max", "max_drop", "max_rise"):
        if section not in policy:
            continue
        rules = policy[section]
        if not isinstance(rules, dict):
            raise JudgeInputError(f"정책의 {section}는 객체여야 해요")
        clean: dict[str, float] = {}
        for key, threshold in rules.items():
            if key not in METRIC_KEYS:
                raise JudgeInputError(f"정책의 {section}.{key}: 모르는 지표예요 ({', '.join(METRIC_KEYS)})")
            if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
                raise JudgeInputError(f"정책의 {section}.{key}: 숫자여야 해요")
            clean[key] = float(threshold)
        merged[section] = clean
    return merged


def load_policy(path: Path | None) -> dict[str, dict[str, float]]:
    if path is None:
        return merge_policy(None)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise JudgeInputError(f"정책 파일을 찾을 수 없어요: {path}") from exc
    except json.JSONDecodeError as exc:
        raise JudgeInputError(f"정책 파일 JSON을 읽을 수 없어요: {path} ({exc.msg})") from exc
    return merge_policy(raw)


def evaluate_gate(
    baseline: dict[str, Any] | None,
    candidate: dict[str, Any],
    policy: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """기준선 대비 회귀와 절대 하한/상한을 보고 통과/차단을 판정한다(순수 계산)."""
    pol = policy if policy is not None else merge_policy(None)
    checks: list[dict[str, Any]] = []
    blocking: list[dict[str, Any]] = []

    def add(metric: str, rule: str, ok: bool, detail: str, **extra: Any) -> None:
        entry = {"metric": metric, "rule": rule, "ok": ok, "detail": detail, **extra}
        checks.append(entry)
        if not ok:
            blocking.append(entry)

    if candidate.get("questions", 0) == 0:
        add("questions", "input", False, "후보 정답 문항이 0개라 판정할 수 없어요(fail-closed)")

    for key in METRIC_KEYS:
        cand_value = _metric(candidate, key)
        base_value = _metric(baseline, key)

        if key in pol.get("min", {}):
            threshold = pol["min"][key]
            if cand_value is None:
                add(
                    key,
                    "min",
                    False,
                    f"최소 {pct(threshold)} 이상이어야 하는데 측정할 수 없어요(fail-closed)",
                    threshold=threshold,
                    candidate=None,
                )
            else:
                ok = cand_value >= threshold - _EPS
                detail = (
                    f"{pct(cand_value)} ≥ 최소 {pct(threshold)}"
                    if ok
                    else f"{pct(cand_value)} < 최소 {pct(threshold)} (미달)"
                )
                add(key, "min", ok, detail, threshold=threshold, candidate=cand_value)
        if key in pol.get("max", {}):
            threshold = pol["max"][key]
            if cand_value is None:
                add(
                    key,
                    "max",
                    False,
                    f"최대 {pct(threshold)} 이하여야 하는데 측정할 수 없어요(fail-closed)",
                    threshold=threshold,
                    candidate=None,
                )
            else:
                ok = cand_value <= threshold + _EPS
                detail = (
                    f"{pct(cand_value)} ≤ 최대 {pct(threshold)}"
                    if ok
                    else f"{pct(cand_value)} > 최대 {pct(threshold)} (초과)"
                )
                add(key, "max", ok, detail, threshold=threshold, candidate=cand_value)
        if key in pol.get("max_drop", {}):
            tolerance = pol["max_drop"][key]
            if base_value is None:
                checks.append(
                    {
                        "metric": key,
                        "rule": "max_drop",
                        "ok": True,
                        "skipped": True,
                        "detail": "기준선에 측정값이 없어 하락 비교를 건너뜀",
                    }
                )
            elif cand_value is None:
                add(
                    key,
                    "max_drop",
                    False,
                    f"기준선 {pct(base_value)}인데 후보를 측정할 수 없어요(fail-closed)",
                    tolerance=tolerance,
                    baseline=base_value,
                    candidate=None,
                    delta=None,
                )
            else:
                delta = cand_value - base_value
                ok = delta >= -tolerance - _EPS
                add(
                    key,
                    "max_drop",
                    ok,
                    f"{pct(base_value)} → {pct(cand_value)} (Δ {pp(delta)}, 허용 하락 {tolerance * 100:.1f}pp)",
                    tolerance=tolerance,
                    baseline=base_value,
                    candidate=cand_value,
                    delta=round(delta, 6),
                )
        if key in pol.get("max_rise", {}):
            tolerance = pol["max_rise"][key]
            if base_value is None:
                checks.append(
                    {
                        "metric": key,
                        "rule": "max_rise",
                        "ok": True,
                        "skipped": True,
                        "detail": "기준선에 측정값이 없어 상승 비교를 건너뜀",
                    }
                )
            elif cand_value is None:
                add(
                    key,
                    "max_rise",
                    False,
                    f"기준선 {pct(base_value)}인데 후보를 측정할 수 없어요(fail-closed)",
                    tolerance=tolerance,
                    baseline=base_value,
                    candidate=None,
                    delta=None,
                )
            else:
                delta = cand_value - base_value
                ok = delta <= tolerance + _EPS
                add(
                    key,
                    "max_rise",
                    ok,
                    f"{pct(base_value)} → {pct(cand_value)} (Δ {pp(delta)}, 허용 상승 {tolerance * 100:.1f}pp)",
                    tolerance=tolerance,
                    baseline=base_value,
                    candidate=cand_value,
                    delta=round(delta, 6),
                )

    return {
        "schema_version": GATE_SCHEMA_VERSION,
        "passed": not blocking,
        "blocking": blocking,
        "checks": checks,
        "policy": pol,
    }


def _short_sha(report: dict[str, Any], name: str) -> str:
    files = report.get("files")
    if isinstance(files, dict) and isinstance(files.get(name), dict):
        digest = files[name].get("sha256")
        if isinstance(digest, str) and digest:
            return digest[:16]
    return "—"


def gate_comment(
    baseline: dict[str, Any] | None,
    candidate: dict[str, Any],
    gate: dict[str, Any],
    *,
    label: str | None = None,
    gold_name: str | None = None,
) -> str:
    """GitHub PR 코멘트 초안. 차단이면 첫 줄이 `⚠️ Blocking merge: ...`로 시작한다."""
    cand_label = label or str(candidate.get("label") or "candidate")
    base_label = str(baseline.get("label") or "baseline") if baseline else "baseline"
    source_name = gold_name or _gold_name(candidate)
    questions = candidate.get("questions", 0)

    def change_for(key: str) -> str:
        cand_value = _metric(candidate, key)
        base_value = _metric(baseline, key) if baseline else None
        if base_value is None:
            return f"{METRIC_LABELS[key]} {pct(cand_value)}"
        delta = cand_value - base_value if cand_value is not None else None
        return f"{METRIC_LABELS[key]} {pct(base_value)} → {pct(cand_value)} (Δ {pp(delta)})"

    lines: list[str] = []
    if gate["passed"]:
        lines.append(
            f"✅ PR Gate 통과 — {change_for('abstention_accuracy')}, "
            f"환각률 {pct(_metric(candidate, 'hallucinated_when_should_abstain'))}"
        )
    else:
        headline = _headline_block(gate["blocking"])
        metric = str(headline["metric"])
        label_text = METRIC_LABELS.get(metric, metric)
        rule = headline.get("rule")
        if (
            metric in METRIC_KEYS
            and rule in ("max_drop", "max_rise")
            and headline.get("baseline") is not None
            and headline.get("candidate") is not None
        ):
            delta = headline.get("delta")
            verb = "dropped" if rule == "max_drop" else "rose"
            head = (
                f"{label_text} {verb} {pct(headline['baseline'])} → {pct(headline['candidate'])}"
                f" ({pp(delta if isinstance(delta, (int, float)) else None)})"
            )
        elif metric in METRIC_KEYS:
            head = f"{label_text} {headline['detail']}"
        else:
            head = str(headline["detail"])
        suffix = f", {source_name}" if source_name else ""
        lines.append(f"⚠️ Blocking merge: {head} — `{cand_label}` (정답셋 {questions}문항{suffix})")
    lines.append("")
    lines.append("| 지표 | 기준선 (baseline) | 이 PR (candidate) | Δ |")
    lines.append("|---|---:|---:|---:|")
    for key in METRIC_KEYS:
        cand_value = _metric(candidate, key)
        base_value = _metric(baseline, key) if baseline else None
        delta = (cand_value - base_value) if (cand_value is not None and base_value is not None) else None
        lines.append(f"| {METRIC_LABELS[key]} | {pct(base_value)} | {pct(cand_value)} | {pp(delta)} |")
    lines.append("")
    if gate["blocking"]:
        lines.append("**차단 사유**")
        for item in gate["blocking"]:
            name = METRIC_LABELS.get(str(item["metric"]), str(item["metric"]))
            lines.append(f"- {name}: {item['detail']}")
        lines.append("")
        lines.append(
            "기준선을 넘지 못한 PR은 머지하지 마세요. `dist/pr-gate/gate-comment.md`와 "
            "영수증 artifact에 판정 근거가 있습니다."
        )
    else:
        passed = [c for c in gate["checks"] if c.get("ok") and not c.get("skipped")]
        lines.append(f"**통과한 검사 {len(passed)}개** — 절대 하한·상한과 기준선 대비 허용 변화량을 모두 만족했습니다.")
    base_sha = _short_sha(baseline, "answers") if baseline else "—"
    lines += [
        "",
        "<sub>오프라인 채점 · 유료 API 호출 0건 · `scripts/judge_external.py` · "
        f"기준선 답안 `{base_label}` SHA-256 `{base_sha}` · "
        f"이 PR 답안 `{cand_label}` SHA-256 `{_short_sha(candidate, 'answers')}` · "
        "Receipt attached (artifact `pr-gate-receipt`)</sub>",
        "",
    ]
    return "\n".join(lines)


def _headline_block(blocking: list[dict[str, Any]]) -> dict[str, Any]:
    """코멘트 첫 줄에 쓸 차단 사유: 기준선 대비 회귀를 우선하고, 그중 기권 정확도를 먼저 고른다."""
    regressions = [
        b
        for b in blocking
        if b.get("rule") in ("max_drop", "max_rise")
        and b.get("baseline") is not None
        and b.get("candidate") is not None
    ]
    for pool in (regressions, blocking):
        for item in pool:
            if item.get("metric") == "abstention_accuracy":
                return item
        if pool:
            return pool[0]
    return blocking[0]


def _gold_name(report: dict[str, Any]) -> str | None:
    files = report.get("files")
    if isinstance(files, dict) and isinstance(files.get("gold"), dict):
        path = files["gold"].get("path")
        if isinstance(path, str) and path:
            return Path(path).name
    return None


# ---------------------------------------------------------------- CLI


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="judge_external.py",
        description=(
            "외부 RAG 답안(answers.jsonl)을 정답셋(gold.jsonl)으로 오프라인 채점하고, "
            "--baseline이 있으면 PR Gate 판정까지 한다."
        ),
    )
    parser.add_argument(
        "--answers", required=True, type=Path, help="RAG 답안 JSONL: {id, answer, abstained, citations}"
    )
    parser.add_argument("--gold", required=True, type=Path, help="정답셋 JSONL: {id, expected, should_abstain}")
    parser.add_argument("--label", default=None, help="성적표·코멘트에 쓸 이름(기본: 답안 파일 이름)")
    parser.add_argument(
        "--match", choices=("contains", "exact"), default="contains", help="정답 매칭 방식(기본 contains)"
    )
    parser.add_argument("--out-json", "--json", dest="out_json", type=Path, default=None, help="성적표 JSON을 쓸 경로")
    parser.add_argument(
        "--out-md", "--markdown", "--md", dest="out_md", type=Path, default=None, help="성적표 Markdown을 쓸 경로"
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="기준선 성적표 JSON(judge_external --out-json 결과). 주면 PR Gate 판정",
    )
    parser.add_argument("--policy", type=Path, default=None, help="PR Gate 정책 JSON. 없으면 기본 정책")
    parser.add_argument("--comment-out", type=Path, default=None, help="PR 코멘트 초안 Markdown을 쓸 경로")
    parser.add_argument("--gold-name", default=None, help="코멘트에 표시할 정답셋 이름(기본: gold 파일 이름)")
    parser.add_argument("--quiet", action="store_true", help="표준 출력에 채점표를 찍지 않는다")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    args = _build_parser().parse_args(argv)
    try:
        report = judge_files(args.answers, args.gold, match=args.match, label=args.label)
        markdown = to_markdown(report)
        gate: dict[str, Any] | None = None
        comment: str | None = None
        if args.baseline is not None:
            try:
                baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise JudgeInputError(f"기준선 파일을 찾을 수 없어요: {args.baseline}") from exc
            except json.JSONDecodeError as exc:
                raise JudgeInputError(f"기준선 JSON을 읽을 수 없어요: {args.baseline} ({exc.msg})") from exc
            if not isinstance(baseline, dict):
                raise JudgeInputError("기준선 JSON은 judge_external.py --out-json 결과여야 해요")
            gate = evaluate_gate(baseline, report, load_policy(args.policy))
            report["gate"] = gate
            comment = gate_comment(baseline, report, gate, label=args.label, gold_name=args.gold_name)
    except JudgeInputError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return EXIT_INPUT

    if args.out_json is not None:
        _write(args.out_json, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.out_md is not None:
        _write(args.out_md, markdown)
    if args.comment_out is not None and comment is not None:
        _write(args.comment_out, comment)
    if not args.quiet:
        sys.stdout.write(markdown)
        if comment is not None:
            sys.stdout.write("\n" + comment)
    if gate is not None and not gate["passed"]:
        print("PR Gate 차단:", file=sys.stderr)
        for item in gate["blocking"]:
            print(
                f"  - {METRIC_LABELS.get(str(item['metric']), str(item['metric']))}: {item['detail']}", file=sys.stderr
            )
        return EXIT_REGRESSION
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
