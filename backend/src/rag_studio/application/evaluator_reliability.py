"""자동 채점이 사람 판정과 얼마나 맞는지 잰다(v6 D07 평가기 신뢰도를 v5 평가에 연결).

- 자동 판정: 답이 있는 문항은 `answer_grade`(right → 맞음, mixed·wrong → 틀림)와 보류, 답이 없는 문항은 보류 → 맞음,
  답함 → 틀림. 견줄 정답이 없거나 답을 만들지 않은 실행은 자동 판정이 없다(None).
- 사람 판정: 문항마다 소유자가 매긴 점수(1 맞음, 0 틀림, 0.5 일부). 여러 사람 점수(crowd)는 평균 0.75 이상 맞음,
  0.25 이하 틀림, 그 사이는 일부로 본다. 일부는 두 갈래 일치도에서 빼고 따로 센다.
- 지표: 단순 일치율, Cohen kappa, 자동이 맞다고 했는데 사람이 틀리다고 본 비율(잘못 받아들임), 그 반대(잘못 거절).
  짝이 없으면 모두 None(미측정)이다. 0으로 채우지 않는다.
- 짝 30개 이상이고 kappa 0.6 이상일 때만 `reliable`이다. 그 밖에는 참고용이다. 외부 호출 0.
"""

from __future__ import annotations

from typing import Any, Literal

from sqlalchemy.orm import Session

from ..storage.models_data import CaseResultRow
from .evaluations import get_evaluation, results_of

Verdict = Literal["correct", "incorrect", "partial"]
MIN_PAIRS = 30
MIN_KAPPA = 0.6


def auto_verdict(row: CaseResultRow) -> Verdict | None:
    if row.failed:
        return None
    evaluated = row.diagnosis.get("evaluated_input") or {}
    answerable = evaluated.get("answerable")
    status = row.answer_status
    if answerable is False:
        if status == "abstained":
            return "correct"
        return "incorrect" if status == "answered" else None
    if status == "abstained":
        return "incorrect"
    grade = row.diagnosis.get("answer_grade")
    if status != "answered" or grade is None:
        return None
    return "correct" if grade == "right" else "incorrect"


def _from_score(score: float) -> Verdict:
    if score >= 0.75:
        return "correct"
    if score <= 0.25:
        return "incorrect"
    return "partial"


def human_verdict(row: CaseResultRow, source: str) -> Verdict | None:
    if source == "human":
        human = row.diagnosis.get("human")
        return _from_score(float(human["score"])) if human else None
    crowd = row.diagnosis.get("crowd")
    return _from_score(float(crowd["mean"])) if crowd else None


def kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """두 갈래 Cohen kappa. 두 판정이 모두 한쪽뿐이라 우연 일치가 1이면 정의되지 않아 None이다."""
    n = len(pairs)
    if not n:
        return None
    observed = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    if expected >= 1:
        return None
    return round((observed - expected) / (1 - expected), 4)


def report(rows: list[CaseResultRow], source: str = "human") -> dict[str, Any]:
    if source not in ("human", "crowd"):
        raise ValueError(source)
    matrix = {"correct": {"correct": 0, "incorrect": 0}, "incorrect": {"correct": 0, "incorrect": 0}}
    pairs: list[tuple[bool, bool]] = []
    partial = no_auto = no_human = 0
    for r in rows:
        h, a = human_verdict(r, source), auto_verdict(r)
        if h is None:
            no_human += 1
            continue
        if a is None:
            no_auto += 1
            continue
        if h == "partial":
            partial += 1
            continue
        matrix[a][h] += 1
        pairs.append((a == "correct", h == "correct"))
    n = len(pairs)
    auto_yes_human_no = matrix["correct"]["incorrect"]
    auto_no_human_yes = matrix["incorrect"]["correct"]
    human_no = matrix["correct"]["incorrect"] + matrix["incorrect"]["incorrect"]
    human_yes = matrix["correct"]["correct"] + matrix["incorrect"]["correct"]
    k = kappa(pairs)
    return {
        "source": source,
        "pairs": n,
        "matrix": matrix,  # matrix[자동][사람]
        "agreement": round(sum(a == b for a, b in pairs) / n, 4) if n else None,
        "kappa": k,
        "false_accept_rate": round(auto_yes_human_no / human_no, 4) if human_no else None,
        "false_reject_rate": round(auto_no_human_yes / human_yes, 4) if human_yes else None,
        "partial": partial,
        "no_auto_verdict": no_auto,
        "no_human_verdict": no_human,
        "total": len(rows),
        "reliable": bool(n >= MIN_PAIRS and k is not None and k >= MIN_KAPPA),
        "thresholds": {"min_pairs": MIN_PAIRS, "min_kappa": MIN_KAPPA},
        "external_calls": 0,
    }


def evaluate(s: Session, pid: str, eid: str, source: str = "human") -> dict[str, Any]:
    ev = get_evaluation(s, pid, eid)
    return {"evaluation_id": ev.id, **report(results_of(s, ev.id), source)}
