"""A/B 설정 비교 리포트 카드(Shareable Eval Card)와 마크다운 내보내기 — 순수 결정론적 계산.

두 실행 결과(Run A vs Run B)를 받아 정확도·출처 정밀도·속도·예상 비용($)과 델타(Δ = B − A),
우세 요약을 만들고 PR 코멘트·README에 붙일 수 있는 Markdown 표로 내보낸다.
측정되지 않은 값은 0으로 채우지 않고 None → ``N/A``로 표기한다. 유료 API·네트워크 호출은 없다.
"""

from __future__ import annotations

import math
from typing import Any

RUN_SCHEMA_VERSION = "eval-compare-run-v1"
CARD_SCHEMA_VERSION = "eval-ab-compare-card-v1"
EPSILON = 1e-9

# 정확도 지표 표시 순서(모두 높을수록 좋다). 측정된 지표만 표에 올린다.
ACCURACY_ORDER: tuple[str, ...] = (
    "em",
    "char_f1",
    "hit_at_1",
    "hit_at_3",
    "hit_at_5",
    "recall_at_3",
    "recall_at_5",
    "mrr",
    "ndcg_at_5",
    "ndcg_at_10",
    "recall_at_10",
    "precision_at_5",
    "map_at_5",
)
_FIXED_LABELS = {
    "em": "EM",
    "char_f1": "F1",
    "hit_at_1": "Hit@1",
    "hit_at_3": "Hit@3",
    "hit_at_5": "Hit@5",
    "recall_at_3": "Recall@3",
    "recall_at_5": "Recall@5",
    "mrr": "MRR",
    "ndcg_at_5": "nDCG@5",
    "ndcg_at_10": "nDCG@10",
    "recall_at_10": "Recall@10",
    "precision_at_5": "Precision@5",
    "map_at_5": "MAP@5",
}
_K_NAMES = {
    "hit_at_": "Hit",
    "recall_at_": "Recall",
    "ndcg_at_": "nDCG",
    "precision_at_": "Precision",
    "map_at_": "MAP",
}
_METRIC_ALIASES = {
    "exact_match": "em",
    "em_score": "em",
    "answer_exact_match": "em",
    "f1": "char_f1",
    "f1_score": "char_f1",
    "answer_char_f1": "char_f1",
    "charf1": "char_f1",
}
# 기본 회귀 게이트 지표(있는 쪽만 사용). --fail-on-regression 설명 참고.
DEFAULT_GATE_METRICS: tuple[str, ...] = ("hit_at_1", "em")
FALLBACK_GATE_METRICS: tuple[str, ...] = ("hit_at_5", "ndcg_at_5", "char_f1", "mrr")

CITATION_ANSWERED_KEY = "citation_precision_answered"
CITATION_ALL_KEY = "citation_accuracy_all"
CITATION_LABELS = {
    CITATION_ANSWERED_KEY: "인용 정밀도 (답변 기준)",
    CITATION_ALL_KEY: "인용 정밀도 (전체 기준)",
}


class CompareInputError(ValueError):
    """비교 입력이 올바르지 않을 때(CLI 종료 코드 2)."""


# ---------------------------------------------------------------- 값 정리


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def canonical_metric_key(raw: str) -> str:
    key = raw.strip().lower().replace("@", "_at_")
    return _METRIC_ALIASES.get(key, key)


def accuracy_label(key: str) -> str:
    if key in _FIXED_LABELS:
        return _FIXED_LABELS[key]
    for prefix, name in _K_NAMES.items():
        if key.startswith(prefix) and key[len(prefix) :].isdigit():
            return f"{name}@{key[len(prefix) :]}"
    return key


def _accuracy_sort_key(key: str) -> tuple[int, str]:
    return (ACCURACY_ORDER.index(key) if key in ACCURACY_ORDER else len(ACCURACY_ORDER), key)


def _ordered_accuracy(values: dict[str, float]) -> list[dict[str, Any]]:
    return [
        {"key": key, "label": accuracy_label(key), "value": values[key]}
        for key in sorted(values, key=_accuracy_sort_key)
    ]


def _accuracy_map(run: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in run.get("accuracy", []):
        value = _finite(item.get("value"))
        if value is not None:
            out[str(item["key"])] = value
    return out


def _normalize_tokens(tokens: Any) -> dict[str, int] | None:
    if not isinstance(tokens, dict):
        return None
    tin = _nonneg_int(tokens.get("input", tokens.get("tokens_in")))
    tout = _nonneg_int(tokens.get("output", tokens.get("tokens_out")))
    if tin is None or tout is None:
        return None
    return {"input": tin, "output": tout}


def normalize_pricing(pricing: Any) -> dict[str, float] | None:
    """1M 토큰당 USD 단가. 둘 다 유한한 0 이상 수여야 한다."""
    if not isinstance(pricing, dict):
        return None
    tin = _finite(pricing.get("input_per_1m_usd"))
    tout = _finite(pricing.get("output_per_1m_usd"))
    if tin is None or tout is None or tin < 0 or tout < 0:
        return None
    return {"input_per_1m_usd": tin, "output_per_1m_usd": tout}


def estimate_cost_usd(
    tokens: dict[str, int] | None, pricing: dict[str, float] | None
) -> tuple[float | None, str | None]:
    """토큰 사용량과 단가표가 모두 있을 때만 예상 비용($)을 계산한다. 없으면 (None, 사유)."""
    if tokens is None:
        return None, "토큰 사용량 미기록"
    if pricing is None:
        return None, "단가표 없음"
    cost = (
        tokens["input"] / 1_000_000 * pricing["input_per_1m_usd"]
        + tokens["output"] / 1_000_000 * pricing["output_per_1m_usd"]
    )
    basis = (
        f"단가표 기반 추정: 입력 {tokens['input']:,}tok × ${pricing['input_per_1m_usd']:g}/1M"
        f" + 출력 {tokens['output']:,}tok × ${pricing['output_per_1m_usd']:g}/1M"
    )
    return cost, basis


def _cost_block(value: float | None, currency: str | None, basis: str | None, *, is_estimate: bool) -> dict[str, Any]:
    return {"value": value, "currency": currency, "basis": basis, "is_estimate": is_estimate}


def make_run(
    *,
    label: str,
    accuracy: dict[str, float] | None = None,
    citation_precision_answered: float | None = None,
    citation_accuracy_all: float | None = None,
    latency_ms: float | None = None,
    latency_stat: str = "p95",
    cost: dict[str, Any] | None = None,
    tokens: dict[str, int] | None = None,
    n: int | None = None,
    mode: str | None = None,
    source: str = "input",
    run_id: str | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """정규화된 단일 실행(eval-compare-run-v1). 측정되지 않은 값은 None으로 둔다."""
    clean: dict[str, float] = {}
    for raw_key, raw_value in (accuracy or {}).items():
        value = _finite(raw_value)
        if value is not None:
            clean[canonical_metric_key(raw_key)] = value
    return {
        "schema_version": RUN_SCHEMA_VERSION,
        "label": label,
        "id": run_id,
        "n": n,
        "mode": mode,
        "source": source,
        "accuracy": _ordered_accuracy(clean),
        CITATION_ANSWERED_KEY: _finite(citation_precision_answered),
        CITATION_ALL_KEY: _finite(citation_accuracy_all),
        "latency_ms": _finite(latency_ms),
        "latency_stat": latency_stat,
        "cost": cost if cost is not None else _cost_block(None, None, None, is_estimate=False),
        "tokens": tokens,
        "notes": list(notes or []),
    }


def _apply_cost(
    run: dict[str, Any], *, pricing: dict[str, float] | None, measured_cost_usd: float | None = None
) -> dict[str, Any]:
    if measured_cost_usd is not None and measured_cost_usd >= 0:
        run["cost"] = _cost_block(measured_cost_usd, "USD", "실측·보고된 비용", is_estimate=False)
        return run
    cost, basis = estimate_cost_usd(run.get("tokens"), pricing)
    run["cost"] = _cost_block(cost, "USD" if cost is not None else None, basis, is_estimate=cost is not None)
    return run


# ---------------------------------------------------------------- 입력 어댑터


def _retrieval_accuracy(aggregate: dict[str, Any]) -> dict[str, float]:
    keys = (
        "hit_at_1",
        "hit_at_3",
        "hit_at_5",
        "recall_at_1",
        "recall_at_3",
        "recall_at_5",
        "mrr",
        "ndcg_at_5",
        "ndcg_at_10",
    )
    return {key: float(aggregate[key]) for key in keys if _finite(aggregate.get(key)) is not None}


def run_from_bilingual_manifest(manifest: dict[str, Any], candidate: str) -> dict[str, Any]:
    """``benchmarks/bilingual-retrieval-v1.json`` 초기 기준선 측정에서 후보 하나를 읽는다."""
    korean = manifest.get("korean") if isinstance(manifest, dict) else None
    baseline = korean.get("initial_baseline_measurement") if isinstance(korean, dict) else None
    candidates = baseline.get("candidates") if isinstance(baseline, dict) else None
    if not isinstance(candidates, dict):
        raise CompareInputError("매니페스트에 korean.initial_baseline_measurement.candidates가 없어요")
    entry = candidates.get(candidate)
    if not isinstance(entry, dict):
        raise CompareInputError(
            f"매니페스트 기준선에 '{candidate}' 후보가 없어요 — 사용 가능: {', '.join(sorted(candidates))}"
        )
    generation_mode = baseline.get("generation_mode") if isinstance(baseline, dict) else None
    notes = []
    if generation_mode == "retrieval_only":
        notes.append("생성 모드 retrieval_only — EM·F1·인용 정밀도는 측정하지 않아 N/A")
    notes.append("지연 시간은 실행 환경에 따라 달라지며 게이트하지 않아요")
    return make_run(
        label=candidate,
        accuracy=_retrieval_accuracy(entry),
        citation_precision_answered=None,
        citation_accuracy_all=None,
        latency_ms=_finite(entry.get("p95_ms")),
        latency_stat="p95",
        cost=_cost_block(None, None, "토큰 사용량 미기록(검색 전용 기준선)", is_estimate=False),
        n=_nonneg_int(entry.get("n")),
        mode=str(generation_mode) if generation_mode else None,
        source="bilingual-retrieval-v1",
        run_id=f"korean:{candidate}",
        notes=notes,
    )


def run_from_bilingual_report(
    report: dict[str, Any], candidate: str, *, pricing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``studio_korean_retrieval_audit.py`` 감사 보고서의 후보 하나를 읽는다."""
    candidates = report.get("candidates") if isinstance(report, dict) else None
    if not isinstance(candidates, dict):
        raise CompareInputError("보고서에 candidates가 없어요 — 한국어 검색 감사 보고서인지 확인하세요")
    entry = candidates.get(candidate)
    if not isinstance(entry, dict):
        raise CompareInputError(f"보고서에 '{candidate}' 후보가 없어요 — 사용 가능: {', '.join(sorted(candidates))}")
    status = entry.get("status")
    if status != "measured":
        reason = entry.get("reason") or "사유 없음"
        raise CompareInputError(f"'{candidate}' 후보는 측정되지 않았어요(status={status}: {reason})")
    raw_retrieval = entry.get("retrieval")
    retrieval: dict[str, Any] = raw_retrieval if isinstance(raw_retrieval, dict) else {}
    raw_aggregate = retrieval.get("aggregate")
    aggregate: dict[str, Any] = raw_aggregate if isinstance(raw_aggregate, dict) else {}
    raw_generation = entry.get("generation")
    generation: dict[str, Any] = raw_generation if isinstance(raw_generation, dict) else {}
    accuracy = _retrieval_accuracy(aggregate)
    for key in ("em", "char_f1"):
        value = _finite(generation.get(key))
        if value is not None:
            accuracy[key] = value
    tokens = None
    partial_tokens: str | None = None
    raw_llm = generation.get("llm")
    llm: dict[str, Any] | None = raw_llm if isinstance(raw_llm, dict) else None
    rows = llm.get("rows") if llm is not None else None
    if isinstance(rows, list) and rows:
        totals = [0, 0]
        counted = 0
        for row in rows:
            pair = row.get("tokens") if isinstance(row, dict) else None
            if isinstance(pair, list) and len(pair) == 2 and all(_nonneg_int(x) is not None for x in pair):
                totals[0] += int(pair[0])
                totals[1] += int(pair[1])
                counted += 1
        # 일부 문항만 토큰이 기록됐으면 합계가 실제보다 작아 비용을 낮게 보이게 한다. 이때는 미측정으로 둔다.
        if counted == len(rows):
            tokens = {"input": totals[0], "output": totals[1]}
        elif counted:
            partial_tokens = f"토큰 사용량이 {counted}/{len(rows)}문항에만 있어 예상 비용을 계산하지 않아요"
    notes = [partial_tokens] if partial_tokens else []
    mode = generation.get("mode")
    if mode == "retrieval_only":
        notes.append("생성 모드 retrieval_only — EM·F1·인용 정밀도는 측정하지 않아 N/A")
    run = make_run(
        label=candidate,
        accuracy=accuracy,
        citation_precision_answered=_finite(generation.get(CITATION_ANSWERED_KEY)),
        citation_accuracy_all=_finite(generation.get(CITATION_ALL_KEY)),
        latency_ms=_finite(aggregate.get("p95_ms")),
        latency_stat="p95",
        tokens=tokens,
        n=_nonneg_int(aggregate.get("n")),
        mode=str(mode) if mode else None,
        source="bilingual-retrieval-report",
        run_id=f"{report.get('benchmark', 'report')}:{candidate}",
        notes=notes,
    )
    return _apply_cost(run, pricing=normalize_pricing(pricing))


def run_from_generation_summary(summary: dict[str, Any], label: str) -> dict[str, Any]:
    """한국어 생성 감사 보고서의 프로파일 요약(summary[profile])을 읽는다."""
    accuracy = {}
    for key in ("em", "char_f1"):
        value = _finite(summary.get(key))
        if value is not None:
            accuracy[key] = value
    latency = _finite(summary.get("ms"))
    return make_run(
        label=label,
        accuracy=accuracy,
        citation_precision_answered=_finite(summary.get("citation_precision_answered")),
        citation_accuracy_all=_finite(summary.get(CITATION_ALL_KEY)),
        latency_ms=latency,
        latency_stat="mean",
        cost=_cost_block(None, None, "토큰 사용량 미기록", is_estimate=False),
        n=_nonneg_int(summary.get("n")),
        mode="ollama" if summary.get("answered") is not None else None,
        source="korean-generation-audit",
        run_id=label,
    )


def _metrics_from_generic(payload: dict[str, Any]) -> dict[str, float]:
    raw_metrics = payload.get("metrics")
    raw: dict[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else payload
    out: dict[str, float] = {}
    for key, value in raw.items():
        if isinstance(value, dict):  # {"value": 0.5, ...} 모양도 허용
            value = value.get("value")
        number = _finite(value)
        if number is not None:
            out[canonical_metric_key(str(key))] = number
    return out


def run_from_generic(
    payload: dict[str, Any], *, label: str | None = None, pricing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """일반 실행 JSON(eval-compare-run-v1 또는 평평한 지표 JSON)을 읽는다.

    지원 키: label, id, n, mode, metrics{...}, citation_precision_answered, citation_accuracy_all,
    latency_ms(또는 latency{p95_ms|p50_ms|ms}), tokens{input,output}, pricing{input_per_1m_usd,output_per_1m_usd},
    cost_usd(실측 비용), notes[].
    """
    if not isinstance(payload, dict):
        raise CompareInputError("실행 JSON은 객체여야 해요")
    if payload.get("schema_version") == RUN_SCHEMA_VERSION and isinstance(payload.get("accuracy"), list):
        given: str = str(payload.get("label") or "run")
        accuracy = {
            str(item["key"]): float(item["value"])
            for item in payload["accuracy"]
            if isinstance(item, dict) and _finite(item.get("value")) is not None
        }
        tokens = _normalize_tokens(payload.get("tokens"))
        raw_cost = payload.get("cost")
        cost_block: dict[str, Any] | None = raw_cost if isinstance(raw_cost, dict) else None
        measured = (
            _finite(cost_block.get("value")) if cost_block is not None and cost_block.get("currency") == "USD" else None
        )
        run = make_run(
            label=label or given,
            accuracy=accuracy,
            citation_precision_answered=payload.get(CITATION_ANSWERED_KEY),
            citation_accuracy_all=payload.get(CITATION_ALL_KEY),
            latency_ms=payload.get("latency_ms"),
            latency_stat=str(payload.get("latency_stat") or "p95"),
            tokens=tokens,
            n=_nonneg_int(payload.get("n")),
            mode=payload.get("mode") if isinstance(payload.get("mode"), str) else None,
            source=str(payload.get("source") or "input"),
            run_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
            notes=payload.get("notes") if isinstance(payload.get("notes"), list) else None,
        )
        if cost_block is not None and cost_block.get("value") is not None and measured is None:
            run["cost"] = cost_block
            return run
        return _apply_cost(
            run,
            pricing=normalize_pricing(pricing) or normalize_pricing(payload.get("pricing")),
            measured_cost_usd=measured,
        )
    latency = _finite(payload.get("latency_ms"))
    stat = "p95"
    raw_latency = payload.get("latency")
    lat: dict[str, Any] = raw_latency if isinstance(raw_latency, dict) else {}
    if latency is None and lat:
        for key, name in (("p95_ms", "p95"), ("p50_ms", "p50"), ("mean_ms", "mean"), ("ms", "mean")):
            value = _finite(lat.get(key))
            if value is not None:
                latency, stat = value, name
                break
    accuracy = _metrics_from_generic(payload)
    run = make_run(
        label=label or str(payload.get("label") or "run"),
        accuracy=accuracy,
        citation_precision_answered=payload.get(CITATION_ANSWERED_KEY),
        citation_accuracy_all=payload.get(CITATION_ALL_KEY),
        latency_ms=latency,
        latency_stat=str(payload.get("latency_stat") or stat),
        tokens=_normalize_tokens(payload.get("tokens")),
        n=_nonneg_int(payload.get("n")),
        mode=payload.get("mode") if isinstance(payload.get("mode"), str) else None,
        source="input",
        run_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
        notes=payload.get("notes") if isinstance(payload.get("notes"), list) else None,
    )
    return _apply_cost(
        run,
        pricing=normalize_pricing(pricing) or normalize_pricing(payload.get("pricing")),
        measured_cost_usd=_finite(payload.get("cost_usd")),
    )


def run_from_studio_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Studio 평가 요약(evaluations.summary)을 비교용 실행으로 바꾼다."""
    eid = str(summary.get("id") or "")
    raw_conditions = summary.get("conditions")
    conditions: dict[str, Any] = raw_conditions if isinstance(raw_conditions, dict) else {}
    raw_metrics = summary.get("metrics")
    metrics: dict[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}
    accuracy: dict[str, float] = {}
    k_default = conditions.get("k") if isinstance(conditions.get("k"), int) else 5
    for metric_id, raw in metrics.items():
        if not isinstance(raw, dict):
            continue
        value = _finite(raw.get("value"))
        scored = raw.get("scored")
        if value is None or (isinstance(scored, int) and scored <= 0):
            continue
        if metric_id == "answer_exact_match":
            accuracy["em"] = value
        elif metric_id == "answer_char_f1":
            accuracy["char_f1"] = value
        elif metric_id in ("recall", "hit", "precision", "map", "ndcg"):
            k = raw.get("k") if isinstance(raw.get("k"), int) else k_default
            accuracy[f"{metric_id}_at_{k}"] = value
        elif metric_id == "mrr":
            accuracy["mrr"] = value
    raw_latency = summary.get("latency_ms")
    latency: dict[str, Any] = raw_latency if isinstance(raw_latency, dict) else {}
    raw_cost = summary.get("cost")
    cost: dict[str, Any] = raw_cost if isinstance(raw_cost, dict) else {}
    tracked = bool(cost.get("tracked")) or int(cost.get("tracked_calls") or 0) > 0
    if tracked:
        value = float(cost.get("settled_est") or 0.0) + float(cost.get("reserved_est") or 0.0)
        cost_block = _cost_block(value, "KRW", "원장 정산 추정(원) — 실제 청구와 다를 수 있어요", is_estimate=True)
    else:
        cost_block = _cost_block(None, None, "비용 이력 미확인(이전 평가 원장)", is_estimate=False)
    revision = conditions.get("revision_label")
    label = f"{revision} · {eid}" if isinstance(revision, str) and revision else eid
    mode_bits = [str(conditions.get("mode") or "eval"), f"split {conditions.get('split') or '전체'}"]
    if conditions.get("k") is not None:
        mode_bits.append(f"k={conditions.get('k')}")
    notes = []
    if summary.get("partial"):
        notes.append(f"부분 실행: {summary.get('executed')} / {summary.get('total')}문항 — 결과 해석에 주의하세요")
    return make_run(
        label=label,
        accuracy=accuracy,
        citation_precision_answered=None,
        citation_accuracy_all=None,
        latency_ms=_finite(latency.get("p95")),
        latency_stat="p95",
        cost=cost_block,
        n=_nonneg_int(summary.get("total")),
        mode=" · ".join(mode_bits),
        source="studio-evaluation",
        run_id=eid,
        notes=notes,
    )


# ---------------------------------------------------------------- 비교 카드


def _winner(a: float | None, b: float | None, better: str) -> str | None:
    if a is None or b is None:
        return None
    delta = b - a
    if abs(delta) <= EPSILON:
        return "tie"
    if better == "higher":
        return "B" if delta > 0 else "A"
    return "B" if delta < 0 else "A"


def _row(key: str, label: str, unit: str, better: str, a: float | None, b: float | None) -> dict[str, Any]:
    delta = None if a is None or b is None else b - a
    return {
        "key": key,
        "label": label,
        "unit": unit,
        "better": better,
        "a": a,
        "b": b,
        "delta": delta,
        "winner": _winner(a, b, better),
    }


def _section(key: str, title: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    measured = [row for row in rows if row["winner"] is not None]
    a_wins = sum(1 for row in measured if row["winner"] == "A")
    b_wins = sum(1 for row in measured if row["winner"] == "B")
    ties = sum(1 for row in measured if row["winner"] == "tie")
    if not measured:
        return {"key": key, "title": title, "rows": rows, "winner": None, "verdict": "측정 안 됨"}
    total = len(measured)
    if a_wins > b_wins:
        winner: str | None = "A"
        verdict = f"A 우세 ({a_wins}/{total})"
    elif b_wins > a_wins:
        winner = "B"
        verdict = f"B 우세 ({b_wins}/{total})"
    else:
        winner = "tie"
        verdict = f"동률 ({ties}/{total})" if ties == total else f"무승부 (A {a_wins} · B {b_wins} · 동률 {ties})"
    if ties and winner in ("A", "B"):
        verdict = f"{verdict}, 동률 {ties}"
    return {"key": key, "title": title, "rows": rows, "winner": winner, "verdict": verdict}


def _run_meta(run: dict[str, Any]) -> dict[str, Any]:
    cost = run.get("cost") or {}
    return {
        "label": run.get("label"),
        "id": run.get("id"),
        "n": run.get("n"),
        "mode": run.get("mode"),
        "source": run.get("source"),
        "cost_basis": cost.get("basis"),
    }


def compare_runs(run_a: dict[str, Any], run_b: dict[str, Any]) -> dict[str, Any]:
    """두 실행의 비교 카드(eval-ab-compare-card-v1)를 만든다. Δ = Run B − Run A."""
    acc_a, acc_b = _accuracy_map(run_a), _accuracy_map(run_b)
    accuracy_rows = [
        _row(key, accuracy_label(key), "ratio", "higher", acc_a.get(key), acc_b.get(key))
        for key in sorted(set(acc_a) | set(acc_b), key=_accuracy_sort_key)
    ]
    citation_rows = [
        _row(key, CITATION_LABELS[key], "ratio", "higher", _finite(run_a.get(key)), _finite(run_b.get(key)))
        for key in (CITATION_ANSWERED_KEY, CITATION_ALL_KEY)
    ]
    lat_a, lat_b = _finite(run_a.get("latency_ms")), _finite(run_b.get("latency_ms"))
    stats = {str(run_a.get("latency_stat") or "p95"), str(run_b.get("latency_stat") or "p95")}
    stat_label = stats.pop() if len(stats) == 1 else "지연"
    speed_rows = [_row("latency_ms", f"지연 시간 ({stat_label})", "ms", "lower", lat_a, lat_b)]
    cost_a, cost_b = run_a.get("cost") or {}, run_b.get("cost") or {}
    cur_a, cur_b = cost_a.get("currency"), cost_b.get("currency")
    same_currency = cur_a == cur_b or not cur_a or not cur_b
    if not same_currency:
        # 통화가 다르면 환산하지 않고 각각 표기한다.
        cost_row = _row("cost", "추정 비용", "mixed", "lower", None, None)
        cost_row["a"], cost_row["b"] = _finite(cost_a.get("value")), _finite(cost_b.get("value"))
        cost_row["a_currency"], cost_row["b_currency"] = cur_a, cur_b
    else:
        currency = cur_a or cur_b
        unit = str(currency).lower() if currency else "usd"
        cost_row = _row("cost", "추정 비용", unit, "lower", _finite(cost_a.get("value")), _finite(cost_b.get("value")))
    sections = [
        _section("accuracy", "정확도", accuracy_rows),
        _section("citation_precision", "출처 정밀도", citation_rows),
        _section("speed", "속도", speed_rows),
        _section("cost", "예상 비용", [cost_row]),
    ]
    decided = [sec for sec in sections if sec["winner"] in ("A", "B")]
    measured_any = any(sec["winner"] is not None for sec in sections)
    a_sec = sum(1 for sec in decided if sec["winner"] == "A")
    b_sec = sum(1 for sec in decided if sec["winner"] == "B")
    overall: str | None
    if not decided:
        overall = "tie" if measured_any else None
    elif a_sec > b_sec:
        overall = "A"
    elif b_sec > a_sec:
        overall = "B"
    else:
        overall = "tie"
    label_a, label_b = str(run_a.get("label") or "Run A"), str(run_b.get("label") or "Run B")
    if overall == "A":
        head = f"Run A(`{label_a}`) 우세"
    elif overall == "B":
        head = f"Run B(`{label_b}`) 우세"
    elif overall == "tie":
        head = "우세 동률"
    else:
        head = "우세 판정 불가(측정된 항목 없음)"
    detail = " · ".join(f"{sec['title']}: {sec['verdict']}" for sec in sections)
    summary = {
        "overall": overall,
        "line": f"{head} — {detail}",
        "sections": [
            {"key": sec["key"], "title": sec["title"], "winner": sec["winner"], "verdict": sec["verdict"]}
            for sec in sections
        ],
    }
    grouped: dict[str, list[str]] = {}
    for step, run in (("A", run_a), ("B", run_b)):
        for note in run.get("notes") or []:
            steps = grouped.setdefault(str(note), [])
            if step not in steps:
                steps.append(step)
    notes = [f"Run {'·'.join(steps)}: {note}" for note, steps in grouped.items()]
    return {
        "schema_version": CARD_SCHEMA_VERSION,
        "title": f"A/B 평가 비교 카드 — {label_a} vs {label_b}",
        "left": _run_meta(run_a),
        "right": _run_meta(run_b),
        "sections": sections,
        "summary": summary,
        "warnings": [],
        "notes": notes,
    }


def withhold_winner(card: dict[str, Any]) -> None:
    """조건이 다른 두 실행이다. 값과 차이는 그대로 두고 우세 표시만 모두 거둔다."""
    for part in [*card["sections"], *card["summary"]["sections"]]:
        part.update(winner=None, verdict="판정 안 함")
        for row in part.get("rows", []):
            row["winner"] = None
    card["summary"].update(overall=None, line="우세를 판정하지 않았어요 — 두 평가의 조건이 달라요")


# ---------------------------------------------------------------- 표기·Markdown


def _signed(number: float, digits: int) -> str:
    text = f"{number:+.{digits}f}"
    return text[1:] if abs(number) < 0.5 * 10**-digits else text


def format_value(value: float | None, unit: str, currency: str | None = None) -> str:
    if value is None:
        return "N/A"
    if unit == "ratio":
        return f"{value * 100:.2f}%"
    if unit == "ms":
        return f"{value:.2f} ms"
    if unit == "usd":
        return f"${value:,.4f}" if abs(value) < 1 else f"${value:,.2f}"
    if unit == "krw":
        return f"{value:,.0f}원"
    if unit == "mixed":
        cur = (currency or "").upper()
        if cur == "KRW":
            return f"{value:,.0f}원"
        if cur == "USD":
            return f"${value:,.4f}" if abs(value) < 1 else f"${value:,.2f}"
    return f"{value:.4f}"


def format_delta(delta: float | None, unit: str, currency: str | None = None) -> str:
    if delta is None:
        return "—"
    if unit == "ratio":
        return f"{_signed(delta * 100, 2)}pp"
    if unit == "ms":
        return f"{_signed(delta, 2)} ms"
    if unit == "usd":
        return f"{_signed(delta, 4)} USD" if abs(delta) < 1 else f"{_signed(delta, 2)} USD"
    if unit == "krw":
        return f"{_signed(delta, 0)}원"
    return _signed(delta, 4)


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _md_code(label: str) -> str:
    return "`" + label.replace("`", "'").replace("|", "\\|") + "`"


def to_markdown(card: dict[str, Any]) -> str:
    """PR 코멘트·README에 바로 붙일 수 있는 결정론적 Markdown 비교 표."""
    left, right = card.get("left") or {}, card.get("right") or {}
    label_a = str(left.get("label") or "Run A")
    label_b = str(right.get("label") or "Run B")
    lines = [
        f"### {_md_cell(str(card.get('title') or f'A/B 평가 비교 카드 — {label_a} vs {label_b}'))}",
        "",
    ]

    def meta_line(tag: str, meta: dict[str, Any]) -> str:
        bits = [_md_code(str(meta.get("label") or tag))]
        if meta.get("n") is not None:
            bits.append(f"{meta['n']}문항")
        if meta.get("mode"):
            bits.append(str(meta["mode"]))
        if meta.get("source"):
            bits.append(str(meta["source"]))
        if meta.get("cost_basis"):
            bits.append(f"비용 근거: {meta['cost_basis']}")
        return f"- **{tag}**: " + " · ".join(bits)

    lines += [meta_line("Run A", left), meta_line("Run B", right), ""]
    lines += [
        "| 구분 | 지표 | Run A | Run B | Δ (B−A) | 우세 |",
        "|---|---|---:|---:|---:|:---:|",
    ]
    winner_text = {"A": "A", "B": "B", "tie": "동률", None: "—"}
    mixed_seen = False
    for section in card.get("sections") or []:
        for row in section.get("rows") or []:
            unit = row.get("unit")
            if unit == "mixed":
                mixed_seen = True
                a_text = format_value(row.get("a"), "mixed", row.get("a_currency"))
                b_text = format_value(row.get("b"), "mixed", row.get("b_currency"))
                delta_text = "—"
                win = "—"
            else:
                a_text = format_value(row.get("a"), str(unit))
                b_text = format_value(row.get("b"), str(unit))
                delta_text = format_delta(row.get("delta"), str(unit))
                win = winner_text.get(row.get("winner"), "—")
            lines.append(
                f"| {_md_cell(str(section.get('title') or ''))} | {_md_cell(str(row.get('label') or ''))} | "
                f"{a_text} | {b_text} | {delta_text} | {win} |"
            )
    lines += ["", f"**요약** — {(card.get('summary') or {}).get('line', '')}", ""]
    for warning in card.get("warnings") or []:
        lines.append(f"- ⚠️ {warning}")
    for note in card.get("notes") or []:
        lines.append(f"- {note}")
    if mixed_seen:
        lines.append("- Run A와 Run B의 통화가 달라 비용은 환산하지 않고 각각 표기했어요.")
    gate = card.get("gate")
    if isinstance(gate, dict):
        lines += ["", "#### 회귀 게이트", ""]
        status = "통과" if gate.get("passed") else "실패"
        baseline_tag = str(gate.get("baseline", "a")).upper()
        lines.append(f"- 결과: **{status}** · 기준 Run {baseline_tag} · 허용 하락 {gate.get('tolerance', 0)}")
        if gate.get("passed"):
            checked = ", ".join(f"`{m['metric']}`" for m in gate.get("checked") or [])
            lines.append(f"- 확인한 지표: {checked or '없음'}")
        for failure in gate.get("failures") or []:
            metric = failure.get("metric")
            if failure.get("reason") == "missing":
                lines.append(f"- `{metric}`: 지표를 양쪽에서 측정할 수 없어 실패 처리(fail-closed)")
            else:
                base = format_value(failure.get("baseline"), "ratio")
                cand = format_value(failure.get("candidate"), "ratio")
                delta_text = format_delta(failure.get("delta"), "ratio")
                drop_text = format_value(failure.get("drop"), "ratio")
                lines.append(f"- `{metric}`: {base} → {cand} ({delta_text}, 하락 {drop_text})")
    lines += [
        "",
        "> N/A는 측정되지 않은 값이며 0으로 채우지 않습니다. Δ = Run B − Run A. 속도·비용은 낮을수록 우세합니다.",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- CI 회귀 게이트


def _resolve_gate_metrics(acc_a: dict[str, float], acc_b: dict[str, float], requested: list[str] | None) -> list[str]:
    common = [k for k in sorted(set(acc_a) | set(acc_b), key=_accuracy_sort_key)]
    if requested:
        return [canonical_metric_key(m) for m in requested]
    picked = [m for m in DEFAULT_GATE_METRICS if m in acc_a or m in acc_b]
    if picked:
        return picked
    for metric in FALLBACK_GATE_METRICS:
        if metric in acc_a or metric in acc_b:
            return [metric]
    return common[:1]


def evaluate_gate(
    run_a: dict[str, Any],
    run_b: dict[str, Any],
    *,
    baseline: str = "a",
    metrics: list[str] | None = None,
    tolerance: float = 0.0,
) -> dict[str, Any]:
    """기준 대비 후보의 정확도 지표 하락을 판정한다(fail-closed: 측정 불가 지표는 실패)."""
    if baseline not in ("a", "b"):
        raise CompareInputError("baseline은 'a' 또는 'b'여야 해요")
    if not math.isfinite(tolerance) or tolerance < 0:
        raise CompareInputError("허용 하락(tolerance)은 0 이상의 유한한 수여야 해요")
    base_run, cand_run = (run_a, run_b) if baseline == "a" else (run_b, run_a)
    base_map, cand_map = _accuracy_map(base_run), _accuracy_map(cand_run)
    gate_metrics = _resolve_gate_metrics(base_map, cand_map, metrics)
    checked: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    if not gate_metrics:
        # 측정된 지표가 하나도 없으면 통과가 아니라 fail-closed 실패다.
        failures.append(
            {
                "metric": "*",
                "reason": "missing",
                "baseline": None,
                "candidate": None,
                "delta": None,
                "tolerance": tolerance,
            }
        )
        checked.append({"metric": "*", "passed": False})
    for metric in gate_metrics:
        base_val, cand_val = base_map.get(metric), cand_map.get(metric)
        if base_val is None or cand_val is None:
            failures.append(
                {
                    "metric": metric,
                    "reason": "missing",
                    "baseline": base_val,
                    "candidate": cand_val,
                    "delta": None,
                    "tolerance": tolerance,
                }
            )
            checked.append({"metric": metric, "passed": False})
            continue
        delta = cand_val - base_val
        drop = base_val - cand_val
        passed = drop <= tolerance + EPSILON
        checked.append({"metric": metric, "passed": passed})
        if not passed:
            failures.append(
                {
                    "metric": metric,
                    "reason": "regressed",
                    "baseline": base_val,
                    "candidate": cand_val,
                    "delta": delta,
                    "drop": drop,
                    "tolerance": tolerance,
                }
            )
    return {
        "enabled": True,
        "baseline": baseline,
        "tolerance": tolerance,
        "metrics": gate_metrics,
        "passed": not failures,
        "checked": checked,
        "failures": failures,
    }
