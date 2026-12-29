"""화면 18(비교)과 19(쉬운 결과)의 읽기 전용 계산. 채점과 판정 기준은 adoption의 것을 그대로 쓴다.

- 조건이 다르면 차이는 보여 주되 우세를 말하지 않는다.
- 채점하지 못한 문항과 검색만 잰 평가는 0점이 아니라 미측정이다.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..runtime import eval_compare, stats
from ..storage.models_data import CaseResultRow, EvaluationRow
from . import adoption, evaluations

CORRECT = ("right", "refused")  # refused: 자료에 답이 없는 질문을 맞게 보류했다
WRONG = ("wrong", "mixed", "unsupported")


def _external(ev: EvaluationRow) -> bool:
    return bool((ev.preflight.get("conditions") or {}).get("external"))


def _complete(rows: list[CaseResultRow], ev: EvaluationRow) -> bool:
    return ev.ended_at is not None and bool(ev.case_ids) and {r.case_id for r in rows} == set(ev.case_ids)


def _same_conditions(s: Session, a: EvaluationRow, b: EvaluationRow) -> bool:
    """평가셋·문항·스냅샷·지표 정의·채점 규칙이 같은지. 앱에서 돌린 평가는 실행한 코드도 본다."""
    if evaluations.comparison_key(a) != evaluations.comparison_key(b):
        return False
    return _external(a) or adoption.condition(s, a) == adoption.condition(s, b)


def _changes(s: Session, a: EvaluationRow, b: EvaluationRow, metric: str) -> list[dict[str, Any]]:
    """결과나 주 지표가 달라진 문항. 두 평가의 문항 화면으로 갈 수 있게 결과 ID를 함께 준다."""
    rows = [evaluations.results_of(s, ev.id) for ev in (a, b)]
    judged = [
        {c.id: (r, c) for r, c in zip(rs, adoption.cases(rs, ev.mode), strict=True)}
        for rs, ev in zip(rows, (a, b), strict=True)
    ]
    out = []
    for case_id, (old_row, old) in judged[0].items():
        new_row, new = judged[1][case_id]
        scores = old.scores.get(metric), new.scores.get(metric)
        if old.outcome == new.outcome and scores[0] == scores[1]:
            continue
        out.append(
            {
                "case_id": case_id,
                "seq": new_row.seq,
                "before": {"id": old_row.id, "outcome": old.outcome, "score": scores[0]},
                "after": {"id": new_row.id, "outcome": new.outcome, "score": scores[1]},
            }
        )
    return out


def paired(s: Session, pid: str, a: EvaluationRow, b: EvaluationRow) -> dict[str, Any] | None:
    """같은 문항끼리 짝지어 본 b - a. 문항별 결과가 없는 외부 대상은 판정하지 않는다."""
    if _external(a) or _external(b):
        return None
    verdict = adoption.compare(s, pid, (a, b))
    if verdict["decision"] == "not_comparable":
        return None
    keys = ("primary_metric", "total", "counts", "scores", "ci95", "p95_ms", "cost", "decision", "reasons")
    return {
        **{k: verdict[k] for k in keys},
        "small_sample": verdict["scores"]["n"] < stats.SMALL_SAMPLE,
        "changes": _changes(s, a, b, verdict["primary_metric"]),
    }


def compare(s: Session, pid: str, a: str, b: str) -> dict[str, Any]:
    """비교 카드에 조건 확인과 문항별 비교를 더한다. 조건이 다르면 카드의 우세 표시를 모두 거둔다."""
    out = evaluations.compare_evaluations(s, pid, a, b)
    left, right = (evaluations.get_evaluation(s, pid, x) for x in (a, b))
    complete = all(_complete(evaluations.results_of(s, ev.id), ev) for ev in (left, right))
    same = _same_conditions(s, left, right)
    old, new = (ev.preflight.get("conditions") or {} for ev in (left, right))
    card = out["card"]
    if complete and not same and evaluations.comparison_key(left) == evaluations.comparison_key(right):
        card["warnings"].append("두 평가를 실행한 앱 코드가 달라요. 같은 버전에서 다시 평가하세요.")
    comparable = complete and same
    if not comparable:
        eval_compare.withhold_winner(card)
    return {
        **out,
        "markdown": eval_compare.to_markdown(card),
        "comparable": comparable,
        "conditions": [
            {"key": key, "label": label, "a": old.get(key), "b": new.get(key), "same": old.get(key) == new.get(key)}
            for key, label in evaluations.COMPARE_CONDITION_FIELDS
            if key in old or key in new
        ],
        "paired": paired(s, pid, left, right) if comparable else None,
    }


def _previous(s: Session, ev: EvaluationRow) -> EvaluationRow | None:
    """같은 조건으로 끝까지 잰 바로 앞 평가."""
    earlier = s.scalars(
        select(EvaluationRow)
        .where(
            EvaluationRow.project_id == ev.project_id,
            EvaluationRow.dataset_id == ev.dataset_id,
            EvaluationRow.id != ev.id,
            EvaluationRow.created_at < ev.created_at,
        )
        .order_by(EvaluationRow.created_at.desc(), EvaluationRow.id.desc())
    )
    return next((x for x in earlier if _same_conditions(s, x, ev) and adoption.measured(s, x)), None)


def easy_result(s: Session, pid: str, eid: str) -> dict[str, Any]:
    """맞힌 수, 틀린 답, 바로 앞 평가와의 차이. 재지 못한 것은 null로 둔다."""
    ev = evaluations.get_evaluation(s, pid, eid)
    rows = evaluations.results_of(s, ev.id)
    complete = _complete(rows, ev)
    judged = [(r, c.outcome) for r, c in zip(rows, adoption.cases(rows, ev.mode), strict=True)]
    counts = adoption.outcome_counts(s, ev) if ev.mode == "answer" and not _external(ev) else None
    graded = sum(n for k, n in counts.items() if k != "answered") if counts else 0
    before = _previous(s, ev) if complete and graded else None
    pair = paired(s, pid, before, ev) if before else None
    fresh = {
        c["after"]["id"]
        for c in (pair or {}).get("changes", [])
        if c["after"]["outcome"] in WRONG and c["before"]["outcome"] not in WRONG
    }
    return {
        "evaluation_id": ev.id,
        "status": "measured" if complete and graded else "partial" if not complete else "unmeasured",
        "total": len(ev.case_ids),
        "graded": graded,
        "counts": counts,
        "correct": sum(counts[k] for k in CORRECT) if counts and graded else None,
        "small_sample": graded < stats.SMALL_SAMPLE,
        "needed": stats.SMALL_SAMPLE,
        "wrong": [
            {"id": r.id, "seq": r.seq, "outcome": kind, "new": r.id in fresh if pair else None}
            for r, kind in judged
            if counts and kind in WRONG
        ],
        "new_wrong": len(fresh) if pair else None,
        "previous": (
            {"evaluation_id": before.id, "same_setup": before.config_hash == ev.config_hash, "paired": pair}
            if before and pair
            else None
        ),
    }
