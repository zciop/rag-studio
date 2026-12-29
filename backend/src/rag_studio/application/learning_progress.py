"""v6 E07 개념별 진도·E08 새 문서 전이·A06 숙련도 비교·E03 수준별 설명.

복습 문제(작업 도구 `practice`)를 푼 기록만 근거로 쓴다.
역할(학생·교사 등)이나 목적 대화의 답으로 숙련도를 짐작하지 않는다.

- 문항마다 **처음 푼 결과**만 센다(여러 번 고쳐 푼 결과는 숙련으로 보지 않는다).
  채점을 못 한 답(NEEDS_REVIEW)은 따로 센다.
- E07: 개념(문항 유형)별로 진도(받은 문항 중 푼 비율)와 숙련(처음 푼 정답률)을 따로 낸다. 가장 먼저 푼 복습 묶음을
  사전(pre), 그 뒤에 새로 받은 묶음을 사후(post)로 본다. 사후 문항은 처음 보는 문항이라 전이 문항이다.
- E08: 문항 근거 문서가 앞서 푼 어느 문항의 근거 문서와도 겹치지 않으면 '새 문서' 문항이다. 새 문서와 본 문서의
  처음 정답률을 나란히 낸다.
- A06: 사용자가 말한 수준(`self_report`)과 처음 정답률로 본 수준을 비교한다.
  처음 푼 문항이 10개 미만이면 판단하지 않는다.
- E03: 개념 도움말을 수준에 맞게 고른다(처음: 뜻·비유, 중간: 뜻·바꿀 때, 숙련: 뜻·바꿀 때·관련 개념).
- 저장·외부 호출 없음. 이 수치는 학습 효과의 독립 근거가 아니다(`independent: false`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..storage.models_data import ToolRun
from .learning import concept
from .projects import get_project

LEVELS = ("beginner", "intermediate", "expert")
MIN_ATTEMPTS = 5
MIN_PROFILE = 10


@dataclass(frozen=True)
class _Try:
    run_id: str
    run_at: datetime
    concept: str
    documents: frozenset[str]
    grade: str  # right | wrong | NEEDS_REVIEW 등


def _level(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if value not in LEVELS:
        raise DomainError("LEVEL_INVALID", "수준은 beginner, intermediate, expert 중 하나예요", status_code=422)
    return str(value)


def _runs(s: Session, pid: str) -> list[ToolRun]:
    get_project(s, pid)
    rows = s.scalars(
        select(ToolRun)
        .where(ToolRun.project_id == pid, ToolRun.tool_id == "practice")
        .order_by(ToolRun.created_at, ToolRun.id)
    )
    return [r for r in rows if r.status in ("succeeded", "partial")]


def _given_and_tries(runs: list[ToolRun]) -> tuple[dict[str, int], list[_Try]]:
    given: dict[str, int] = {}
    tries: list[_Try] = []
    for run in runs:
        items = {x["id"]: x for x in run.result.get("items", [])}
        answers = run.result.get("answers") or {}
        for item in items.values():
            given[item["type"]] = given.get(item["type"], 0) + 1
        first: dict[str, dict[str, Any]] = {}
        for a in run.attempts:
            first.setdefault(a["item"], a)
        for key, a in first.items():
            if key not in items:
                continue
            docs = frozenset(e["document_id"] for e in (answers.get(key) or {}).get("evidence", []))
            tries.append(_Try(run.id, run.created_at, items[key]["type"], docs, str(a.get("grade"))))
    return given, tries


def _rate(tries: list[_Try]) -> dict[str, Any]:
    graded = [t for t in tries if t.grade in ("right", "wrong")]
    right = sum(t.grade == "right" for t in graded)
    return {
        "first_tries": len(graded),
        "right": right,
        "rate": round(right / len(graded), 4) if graded else None,
        "needs_review": len(tries) - len(graded),
        "small_sample": len(graded) < MIN_ATTEMPTS,
    }


def _concepts(given: dict[str, int], tries: list[_Try]) -> list[dict[str, Any]]:
    out = []
    for name in sorted(given):
        mine = [t for t in tries if t.concept == name]
        first_run = min((t.run_at, t.run_id) for t in mine)[1] if mine else None
        pre = [t for t in mine if t.run_id == first_run]
        post = [t for t in mine if t.run_id != first_run]
        pre_rate, post_rate = _rate(pre), _rate(post)
        change = (
            round(post_rate["rate"] - pre_rate["rate"], 4)
            if pre_rate["rate"] is not None and post_rate["rate"] is not None
            else None
        )
        out.append(
            {
                "concept": name,
                "given": given[name],
                "attempted": len(mine),
                "progress": round(len(mine) / given[name], 4),
                "pre": pre_rate,
                "post": post_rate,
                "mastery": post_rate["rate"],  # 처음 보는 문항(사후)에서만 숙련을 낸다. 진도와 섞지 않는다.
                "change": change,
            }
        )
    return out


def _transfer(tries: list[_Try]) -> dict[str, Any]:
    seen: set[str] = set()
    new, old = [], []
    for t in sorted(tries, key=lambda t: (t.run_at, t.run_id)):
        (new if t.documents and not (t.documents & seen) else old).append(t)
        seen |= t.documents
    a, b = _rate(new), _rate(old)
    gap = round(a["rate"] - b["rate"], 4) if a["rate"] is not None and b["rate"] is not None else None
    return {"new_documents": a, "seen_documents": b, "gap": gap}


def observed_level(tries: list[_Try]) -> str | None:
    rate = _rate(tries)
    if rate["first_tries"] < MIN_PROFILE or rate["rate"] is None:
        return None
    return "beginner" if rate["rate"] < 0.5 else "intermediate" if rate["rate"] < 0.8 else "expert"


def report(s: Session, pid: str, self_report: Any = None) -> dict[str, Any]:
    claimed = _level(self_report)
    given, tries = _given_and_tries(_runs(s, pid))
    seen = observed_level(tries)
    if seen is None:
        verdict = "NOT_ENOUGH_EVIDENCE"
    elif claimed is None:
        verdict = "NOT_GIVEN"
    else:
        diff = LEVELS.index(claimed) - LEVELS.index(seen)
        verdict = "matches" if diff == 0 else "self_higher" if diff > 0 else "self_lower"
    return {
        "concepts": _concepts(given, tries),
        "transfer": _transfer(tries),
        "overall": _rate(tries),
        "expertise": {
            "self_report": claimed,
            "observed": seen,
            "verdict": verdict,
            "min_first_tries": MIN_PROFILE,
            "role_used": False,
        },
        "independent": False,
        "note": "복습 문제를 처음 푼 결과만 셌어요. 학습 효과를 따로 확인한 수치는 아니에요.",
    }


SECTIONS = {
    "beginner": ("short", "analogy"),
    "intermediate": ("short", "when_to_change"),
    "expert": ("short", "when_to_change", "related_terms"),
}


def explain(term: str, level: Any = None, *, observed: str | None = None) -> dict[str, Any]:
    """개념 도움말을 수준에 맞게 고른다. 수준을 모르면 지금처럼 모두 보인다."""
    entry = concept(term)
    chosen = _level(level) or observed
    keys = SECTIONS[chosen] if chosen else ("short", "analogy", "when_to_change", "related_terms")
    return {
        "key": entry["key"],
        "term": entry["term"],
        "level": chosen,
        "level_source": "asked" if _level(level) else "observed" if observed else "default",
        "sections": {k: entry[k] for k in keys if entry.get(k)},
        "en": {k: entry["en"][k] for k in keys if k in entry.get("en", {})},
    }


def explain_for_project(s: Session, pid: str, term: str, level: Any = None) -> dict[str, Any]:
    _, tries = _given_and_tries(_runs(s, pid))
    return explain(term, level, observed=observed_level(tries))
