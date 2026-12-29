"""v6 C05 문맥 줄이기: 이미 끝낸 평가의 검색 후보로 '근거를 덜 넘겨도 정답 근거가 남는지'를 잰다.

- 문항마다 상위 k개 후보(전체 문맥)와 줄인 문맥을 비교한다. 줄인 문맥은 순위대로 고르되
  (1) 이미 고른 후보와 같은 원문 범위를 절반 넘게 겹치는 후보를 빼고, (2) 전체 글자 수의 `keep` 비율 안에서 멈춘다.
  첫 후보는 항상 남긴다. 조각을 자르지 않고 통째로만 넣거나 뺀다.
- 비용은 원문 범위의 글자 수로 센다. 모델 토큰 수와 다를 수 있어 `unit: chars`로 표시한다.
- 품질은 정답 근거 재현율(recall@k)을 전체 문맥과 줄인 문맥에서 같은 방식으로 계산해 비교한다.
  답변 품질은 생성기를 다시 돌려야 알 수 있어 여기서는 재지 않는다(`answer_quality: NOT_MEASURED`).
- 목표(글자 20% 감소, 재현율 하락 2%p 이내)는 문항이 30개 이상일 때만 판정한다. 외부 호출 0, 저장 없음.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.schemas import Locator
from ..errors import DomainError
from ..runtime import metrics as M
from ..storage.models_data import EvalCaseRow
from .evaluations import get_evaluation, results_of

TARGET_REDUCTION = 0.20
MAX_DROP = 0.02
MIN_CASES = 30
OVERLAP_SKIP = 0.5


def _keep(value: Any) -> float:
    if value is None:
        return 0.8
    try:
        keep = float(value)
    except (TypeError, ValueError):
        keep = -1.0
    if not 0.3 <= keep <= 1.0:
        raise DomainError("CONTEXT_KEEP_INVALID", "keep은 0.3에서 1.0 사이 숫자예요", status_code=422)
    return keep


def _size(loc: Locator) -> int:
    return loc.char_end - loc.char_start


def _redundant(loc: Locator, chosen: list[Locator]) -> bool:
    return any(c.revision_id == loc.revision_id and loc.overlap(c) > OVERLAP_SKIP * _size(loc) for c in chosen)


def pack(cands: list[Locator], keep: float) -> list[Locator]:
    """순위대로 겹치는 후보를 빼고 전체 글자 수의 keep 비율 안에서 멈춘다. 첫 후보는 항상 남긴다."""
    budget = keep * sum(_size(c) for c in cands)
    chosen: list[Locator] = []
    used = 0
    for loc in cands:
        if chosen and (_redundant(loc, chosen) or used + _size(loc) > budget):
            continue
        chosen.append(loc)
        used += _size(loc)
    return chosen


def _recall(case: EvalCaseRow, gold: list[Locator], cands: list[Locator], k: int) -> float | None:
    mv = M.case_values(M.CaseInput(case.id, case.answerable, gold, cands), k)["recall"]
    return mv.value if mv.status == M.MetricStatus.SCORED else None


def report(s: Session, pid: str, eid: str, keep: Any = None) -> dict[str, Any]:
    ratio = _keep(keep)
    ev = get_evaluation(s, pid, eid)
    if ev.results is None:
        raise DomainError("CONTEXT_EVAL_UNFINISHED", "끝난 평가에서만 문맥 줄이기를 잴 수 있어요", status_code=409)
    rows = results_of(s, ev.id)
    cases = {c.id: c for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_([r.case_id for r in rows])))}
    full_chars = packed_chars = 0
    full_sum = packed_sum = 0.0
    scored = skipped = 0
    for r in rows:
        case = cases.get(r.case_id)
        ranked = sorted(r.candidates or [], key=lambda c: c.get("rank", 0))
        if case is None or r.failed or not case.answerable or not case.gold_locators or not ranked:
            skipped += 1
            continue
        top = [Locator.model_validate(c["locator"]) for c in ranked[: ev.k]]
        short = pack(top, ratio)
        gold = [Locator.model_validate(g) for g in case.gold_locators]
        a, b = _recall(case, gold, top, ev.k), _recall(case, gold, short, ev.k)
        if a is None or b is None:
            skipped += 1
            continue
        scored += 1
        full_sum, packed_sum = full_sum + a, packed_sum + b
        full_chars += sum(_size(x) for x in top)
        packed_chars += sum(_size(x) for x in short)
    reduction = round(1 - packed_chars / full_chars, 4) if full_chars else None
    full_recall = round(full_sum / scored, 4) if scored else None
    packed_recall = round(packed_sum / scored, 4) if scored else None
    drop = round(full_recall - packed_recall, 4) if full_recall is not None and packed_recall is not None else None
    if scored < MIN_CASES:
        verdict = "small_sample"
    elif reduction is not None and drop is not None and reduction >= TARGET_REDUCTION and drop <= MAX_DROP:
        verdict = "meets_target"
    else:
        verdict = "below_target"
    return {
        "evaluation_id": ev.id,
        "keep": ratio,
        "k": ev.k,
        "unit": "chars",
        "cases": scored,
        "skipped": skipped,
        "full_chars": full_chars,
        "packed_chars": packed_chars,
        "reduction": reduction,
        "full_recall": full_recall,
        "packed_recall": packed_recall,
        "recall_drop": drop,
        "target": {"reduction": TARGET_REDUCTION, "max_drop": MAX_DROP, "min_cases": MIN_CASES},
        "verdict": verdict,
        "answer_quality": "NOT_MEASURED",
        "note": "검색 근거가 남는지만 쟀어요. 답변 품질은 줄인 문맥으로 생성기를 다시 돌려야 확인돼요.",
    }
