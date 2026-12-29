"""v6 A08 효과 추정: 끝난 평가에서 잰 실행 시간과 사용자가 적은 '손으로 할 때 걸리는 시간'을 나란히 보여 준다.

- 실측(`measured`)은 평가 문항별 실행 시간(latency_ms)에서만 낸다. 실패한 문항과 시간이 없는 문항은 빼고 수를 따로 센다.
- 손으로 할 때의 시간(`manual_minutes`)은 사용자가 적은 추정값이다. 적지 않으면 비교하지 않는다(`NOT_GIVEN`).
- 아낀 시간은 '추정'으로만 표시한다. 실측은 도구가 답을 내는 시간이고, 사람이 읽고 확인하는 시간은 들어 있지 않다.
- 저장·외부 호출 없음.
"""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy.orm import Session

from ..errors import DomainError
from ..runtime import metrics as M
from .evaluations import get_evaluation, results_of

MAX_MANUAL_MINUTES = 600.0


def _manual(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        minutes = math.nan
    if not math.isfinite(minutes) or not 0 < minutes <= MAX_MANUAL_MINUTES:
        raise DomainError(
            "IMPACT_MANUAL_INVALID", "손으로 할 때 걸리는 시간은 0분보다 크고 600분 이하로 적어 주세요", status_code=422
        )
    return minutes


def _seconds(ms: float | None) -> float | None:
    return None if ms is None else round(ms / 1000, 3)


def report(s: Session, pid: str, eid: str, manual_minutes: Any = None) -> dict[str, Any]:
    manual = _manual(manual_minutes)
    ev = get_evaluation(s, pid, eid)
    if ev.results is None:
        raise DomainError("IMPACT_EVAL_UNFINISHED", "끝난 평가에서만 효과를 잴 수 있어요", status_code=409)
    rows = results_of(s, ev.id)
    lat = [float(r.latency_ms) for r in rows if not r.failed and r.latency_ms is not None]
    measured = (
        {
            "cases": len(lat),
            "mean_seconds": round(sum(lat) / len(lat) / 1000, 3),
            "p50_seconds": _seconds(M.percentile(lat, 0.5)),
            "p95_seconds": _seconds(M.percentile(lat, 0.95)),
        }
        if lat
        else None
    )
    estimate: dict[str, Any]
    if manual is None:
        estimate = {"state": "NOT_GIVEN"}
    elif measured is None:
        estimate = {"state": "NOT_MEASURED", "manual_minutes": manual}
    else:
        saved = manual * 60 - measured["mean_seconds"]
        estimate = {
            "state": "ESTIMATED",
            "manual_minutes": manual,
            "saved_seconds_per_question": round(saved, 1),
            "saved_minutes_all": round(saved * len(lat) / 60, 1),
        }
    return {
        "evaluation_id": ev.id,
        "total_cases": len(rows),
        "excluded": len(rows) - len(lat),
        "measured": measured,
        "estimate": estimate,
        "independent": False,
        "scope": "도구가 답을 내는 시간만 쟀어요. 사람이 답을 읽고 확인하는 시간은 들어 있지 않아요.",
    }
