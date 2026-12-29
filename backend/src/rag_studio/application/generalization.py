"""개발 문항(dev)에서 얻은 점수가 잠근 최종 시험(test)에서도 유지되는지 본다(v6 D06 일반화 관문을 v5 평가에 연결).

- 같은 구성 버전·같은 스냅샷·같은 평가셋에서 split만 dev와 test로 다른 두 평가만 받는다. 다르면 거절한다.
- 지표마다 dev 값, test 값, 차이(dev − test)를 낸다. 한쪽이라도 미측정이면 차이도 None이다.
- 차이가 `GAP_WARN`(0.10)을 넘으면 '과적합 의심'으로 표시한다. 이 기준은 경고용이며 적용 관문(adoption)을 바꾸지 않는다.
- 어느 쪽이든 평가 문항이 30개보다 적으면 `small_sample`을 붙이고 판단하지 않는다. 외부 호출 0.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..errors import DomainError
from ..runtime import metrics as M
from .evaluations import _agg, get_evaluation, results_of

GAP_WARN = 0.10
MIN_CASES = 30


def _values(s: Session, ev: Any) -> dict[str, dict[str, Any]]:
    rows = results_of(s, ev.id)
    return {m: _agg(rows, m, ev.k if m in M.RETRIEVAL_METRICS else None).model_dump(mode="json") for m in ev.metrics}


def report(s: Session, pid: str, dev_id: str, test_id: str) -> dict[str, Any]:
    dev, test = get_evaluation(s, pid, dev_id), get_evaluation(s, pid, test_id)
    reasons = [
        name
        for name, ok in (
            ("split", dev.split == "dev" and test.split == "test"),
            ("version", dev.target == test.target),
            ("config_hash", dev.config_hash == test.config_hash),
            ("snapshot", dev.snapshot_id == test.snapshot_id),
            ("dataset", dev.dataset_id == test.dataset_id),
            ("mode", dev.mode == test.mode),
            ("k", dev.k == test.k),
            ("finished", dev.results is not None and test.results is not None),
        )
        if not ok
    ]
    if reasons:
        raise DomainError(
            "GENERALIZATION_UNPAIRED",
            "같은 구성·스냅샷·평가셋에서 dev와 test로 끝낸 평가끼리만 비교해요",
            status_code=409,
            details={"reasons": reasons},
        )
    dv, tv = _values(s, dev), _values(s, test)
    metrics = []
    for m in sorted(set(dev.metrics) & set(test.metrics)):
        a, b = dv[m].get("value"), tv[m].get("value")
        gap = round(a - b, 4) if isinstance(a, int | float) and isinstance(b, int | float) else None
        small = min(int(dv[m].get("eligible") or 0), int(tv[m].get("eligible") or 0)) < MIN_CASES
        metrics.append(
            {
                "metric": m,
                "dev": a,
                "test": b,
                "gap": gap,
                "dev_eligible": dv[m].get("eligible"),
                "test_eligible": tv[m].get("eligible"),
                "small_sample": small,
                "overfit_risk": None if gap is None or small else gap > GAP_WARN,
            }
        )
    return {
        "dev_evaluation_id": dev.id,
        "test_evaluation_id": test.id,
        "metrics": metrics,
        "overfit_risk": any(x["overfit_risk"] for x in metrics),
        "threshold": {"gap_warn": GAP_WARN, "min_cases": MIN_CASES},
        "note": "경고용 진단이에요. 구성 적용은 기존 적용 기준(adoption)으로만 판단해요.",
        "external_calls": 0,
    }
