"""후보 구성을 써도 되는지 정하는 기준 하나. 실험·최적화·연구·반복 개선·자동 구성·Builder가 모두 이 판정을 쓴다.

- blocked: 나빠졌다. 사람이 승인해도 적용하지 않는다.
- review: 잃은 것이 있거나 나아졌다고 확인하지 못했다. 자동으로 적용하지 않는다.
- adopt: 잃은 것 없이 나아졌고, 문항 수와 구간으로도 확인됐다.
- not_comparable: 문항이 다르거나 없어 견줄 수 없다.
- 이유는 코드와 값으로만 돌려준다. 화면이 한국어와 영어 문장으로 바꾼다.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from . import stats

POLICY_VERSION = "1"
EPSILON = 1e-9
SLOWER_RATIO = 1.2  # 측정 흔들림을 느려짐으로 읽지 않도록 비율과 최소 차이를 함께 본다
SLOWER_MS = 50.0

Decision = Literal["adopt", "review", "blocked", "not_comparable"]
Outcome = Literal["right", "mixed", "wrong", "answered", "held", "refused", "unsupported", "failed"]
OUTCOMES: tuple[Outcome, ...] = ("right", "mixed", "wrong", "answered", "held", "refused", "unsupported", "failed")

# 사람이 이유를 보고 하나씩 받아들여야 하는 것. 나머지 review 이유는 '개선을 확인하지 못함'이라 확인만 받는다.
MUST_ACCEPT = frozenset({"LOST_CORRECT", "LOST_EVIDENCE", "MORE_ABSTAINED", "SLOWER", "COSTLIER"})


@dataclass(frozen=True)
class Case:
    """문항 하나의 결과. outcome은 답변 평가에서만 있고, scores에는 채점된 값(실패는 0)만 넣는다."""

    id: str
    outcome: Outcome | None = None
    scores: Mapping[str, float] = field(default_factory=dict)
    latency_ms: float | None = None


def outcome(answerable: bool, status: str | None, grade: str | None, failed: bool) -> Outcome:
    if failed or status in (None, "error"):
        return "failed"
    if status == "abstained":
        return "held" if answerable else "refused"
    if not answerable:
        return "unsupported"
    return grade if grade in ("right", "mixed", "wrong") else "answered"  # type: ignore[return-value]


def _reason(code: str, count: int | None = None, cases: Sequence[str] = (), **values: Any) -> dict[str, Any]:
    return {"code": code, "count": count if count is not None else len(cases), "cases": list(cases), "values": values}


def _p95(rows: Sequence[Case]) -> float | None:
    times = sorted(r.latency_ms for r in rows if r.latency_ms is not None)
    return round(times[min(len(times) - 1, int(len(times) * 0.95))], 3) if times else None


def judge(
    before: Sequence[Case],
    after: Sequence[Case],
    primary: str,
    *,
    cost: tuple[float | None, float | None] = (None, None),
    seed: int = 42,
) -> dict[str, Any]:
    old, new = {c.id: c for c in before}, {c.id: c for c in after}
    base = {
        "policy_version": POLICY_VERSION,
        "primary_metric": primary,
        "total": len(old),
        "counts": None,
        "flips": [],
        "ci95": None,
        "improved": False,
    }
    if not old or old.keys() != new.keys() or len(old) != len(before) or len(new) != len(after):
        return {
            **base,
            "decision": "not_comparable",
            "reasons": [_reason("DIFFERENT_CASES", len(old.keys() ^ new.keys()))],
        }
    ids = [c.id for c in before]
    blocked: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []

    counts = {
        name: Counter(c.outcome for c in rows if c.outcome) for name, rows in (("before", before), ("after", after))
    }
    a, b = counts["before"], counts["after"]
    failed = [i for i in ids if new[i].outcome == "failed" != old[i].outcome]
    if failed:
        blocked.append(_reason("NEW_FAILURE", cases=failed))
    lost = [i for i in ids if old[i].outcome == "right" != new[i].outcome]
    if b["right"] < a["right"]:
        blocked.append(_reason("LESS_ACCURATE", a["right"] - b["right"], lost))
    elif lost:
        review.append(_reason("LOST_CORRECT", cases=lost))
    kinds: tuple[tuple[str, Outcome, list[dict[str, Any]]], ...] = (
        ("MORE_WRONG", "wrong", blocked),
        ("MORE_MIXED", "mixed", blocked),
        ("MORE_UNSUPPORTED", "unsupported", blocked),
        ("MORE_ABSTAINED", "held", review),
    )
    for code, kind, target in kinds:
        if b[kind] > a[kind]:
            cases = [i for i in ids if new[i].outcome == kind != old[i].outcome]
            target.append(_reason(code, b[kind] - a[kind], cases))

    shared = [i for i in ids if primary in old[i].scores and primary in new[i].scores]
    if any((primary in old[i].scores) != (primary in new[i].scores) for i in ids):
        return {**base, "decision": "not_comparable", "reasons": [_reason("DIFFERENT_SCORED_CASES")]}
    diff = stats.paired_bootstrap(
        [old[i].scores[primary] for i in shared], [new[i].scores[primary] for i in shared], seed=seed
    )
    if diff.diff < -EPSILON:
        cases = [i for i in shared if new[i].scores[primary] < old[i].scores[primary] - EPSILON]
        blocked.append(_reason("PRIMARY_LOWER", cases=cases, before=diff.mean_a, after=diff.mean_b))
    unseen = [i for i in ids if new[i].scores.get("recall", 0.0) < old[i].scores.get("recall", 0.0) - EPSILON]
    if unseen:
        review.append(_reason("LOST_EVIDENCE", cases=unseen))
    p95 = (_p95(before), _p95(after))
    if p95[0] is not None and p95[1] is not None and p95[1] > max(p95[0] * SLOWER_RATIO, p95[0] + SLOWER_MS):
        review.append(_reason("SLOWER", 1, before=p95[0], after=p95[1]))
    if cost[1] is not None and cost[1] > (cost[0] or 0.0) + EPSILON:
        review.append(_reason("COSTLIER", 1, before=cost[0], after=cost[1]))

    gain = diff.diff > EPSILON or b["right"] > a["right"]
    if not gain:
        review.append(_reason("NO_GAIN", 0))
    if diff.n < stats.SMALL_SAMPLE:
        review.append(_reason("SMALL_SAMPLE", diff.n, needed=stats.SMALL_SAMPLE))
    elif gain and diff.ci_low <= 0:
        review.append(_reason("NOT_CERTAIN", 0, low=diff.ci_low, high=diff.ci_high))
    decision: Decision = "blocked" if blocked else "review" if review else "adopt"
    return {
        **base,
        "decision": decision,
        "reasons": blocked + review,
        "counts": {name: {k: c[k] for k in OUTCOMES} for name, c in counts.items()} if a or b else None,
        "flips": [
            {"case_id": i, "before": old[i].outcome, "after": new[i].outcome}
            for i in ids
            if old[i].outcome != new[i].outcome
        ],
        "scores": {"n": diff.n, "before": diff.mean_a, "after": diff.mean_b, "diff": diff.diff},
        "ci95": [diff.ci_low, diff.ci_high] if diff.n else None,
        "p95_ms": {"before": p95[0], "after": p95[1]},
        "cost": {"before": cost[0], "after": cost[1]},
        "improved": decision == "adopt",
    }


def unaccepted(verdict: Mapping[str, Any], accepted: Collection[str]) -> list[str]:
    """사람이 아직 받아들이지 않은 이유."""
    return sorted({r["code"] for r in verdict["reasons"]} & MUST_ACCEPT - set(accepted))
