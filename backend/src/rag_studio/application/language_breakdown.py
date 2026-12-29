"""평가 결과를 질문 언어 → 정답 근거 언어 방향으로 나눈다(v6 교차 언어 진단을 v5 평가에 연결).

- 언어는 `runtime.language.detect`로 감지한다. 사람이 붙인 이름표가 아니므로 `labels="DETECTED"`로 적는다.
- 근거 언어는 문항의 정답 근거(원문 locator) 범위의 글자에서 감지한다.
  근거가 없으면 `none`, 근거끼리 언어가 다르면 `mixed`다.
- 근거 원문을 읽지 못하면(리비전 파일 없음) 추측하지 않고 `unknown`으로 둔다.
- 지표는 기존 `by_type`과 같은 집계(_agg)를 쓴다. 방향별 n의 합 = 전체 n.
- 번역·외부 호출은 하지 않는다. 이 표는 진단이며, 독립 자료에서 잰 성능 근거가 아니다.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..runtime import metrics as M
from ..runtime.language import LANGUAGE_RULES_VERSION, detect
from ..storage.files import FileStore
from ..storage.models_data import CaseResultRow, EvalCaseRow, EvaluationRow
from .sources import read_text

KNOWN = {"ko", "en", "ja", "zh", "latin"}


def evidence_language(locators: list[dict[str, Any]], text_of: Callable[[str], str]) -> str:
    """정답 근거 범위의 언어. 근거 없음 none, 읽지 못함 unknown, 근거끼리 다르면 mixed."""
    if not locators:
        return "none"
    found: set[str] = set()
    for loc in locators:
        text = text_of(str(loc.get("revision_id", "")))
        start, end = int(loc.get("char_start", 0)), int(loc.get("char_end", 0))
        span = text[start:end] if text and 0 <= start < end <= len(text) else ""
        if not span.strip():
            return "unknown"
        found.add(detect(span).language)
    return found.pop() if len(found) == 1 else "mixed"


def direction(question_language: str, document_language: str) -> str:
    """same: 같은 언어, cross: 서로 다른 언어, undetermined: 한쪽이라도 확정할 수 없음."""
    if question_language not in KNOWN or document_language not in KNOWN:
        return "undetermined"
    return "same" if question_language == document_language else "cross"


def breakdown(
    s: Session, files: FileStore, ev: EvaluationRow, rows: list[CaseResultRow] | None = None
) -> dict[str, Any]:
    from .evaluations import _agg, results_of

    rows = results_of(s, ev.id) if rows is None else rows
    cases = {c.id: c for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_(ev.case_ids)))}
    cache: dict[str, str] = {}

    def text_of(rev_id: str) -> str:
        if rev_id not in cache:
            cache[rev_id] = read_text(files, ev.project_id, rev_id) if rev_id else ""
        return cache[rev_id]

    groups: dict[tuple[str, str], list[CaseResultRow]] = {}
    for r in rows:
        case = cases.get(r.case_id)
        evaluated = r.diagnosis.get("evaluated_input") or {}
        question = evaluated.get("question") or (case.question if case else "")
        locators = evaluated.get("gold_locators")
        if locators is None:
            locators = case.gold_locators if case else []
        key = (detect(question).language if question.strip() else "unknown", evidence_language(locators, text_of))
        groups.setdefault(key, []).append(r)
    out = [
        {
            "query_language": ql,
            "evidence_language": dl,
            "direction": direction(ql, dl),
            "n": len(rs),
            "metrics": {
                m: _agg(rs, m, ev.k if m in M.RETRIEVAL_METRICS else None).model_dump(mode="json") for m in ev.metrics
            },
        }
        for (ql, dl), rs in sorted(groups.items())
    ]
    return {
        "groups": out,
        "n": len(rows),
        "labels": "DETECTED",
        "language_rules_version": LANGUAGE_RULES_VERSION,
        "translation": False,
        "external_calls": 0,
        "independent": False,
    }
