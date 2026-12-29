"""v6 인수 측정 수집기: 사람이 정한 정답(기대값)이 담긴 과업 묶음에 제품을 실제로 돌려 채점용 기록을 만든다.

- 수집기는 예측만 채운다. 기대값·출처(source)·수집자는 입력에서 그대로 옮기고 바꾸지 않는다.
- 모델·외부 호출 없음. 연구 실행(C03)은 이미 끝난 실행 기록만 읽는다.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..runtime import suitability, task_discovery
from ..storage.models_data import ResearchRunRow, ResearchStepRow
from .acceptance_kits import KitError
from .projects import get_project

DONE = ("completed", "awaiting_approval", "approved", "rolled_back")  # 계획을 끝까지 돈 상태


def _head(body: Any, kit: str) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise KitError("PAYLOAD_INVALID", "과업 묶음은 JSON 객체여야 해요")
    items = body.get("tasks") if "tasks" in body else body.get("cases")
    if not isinstance(items, list) or not items or len(items) > 5000 or not all(isinstance(x, dict) for x in items):
        raise KitError("PAYLOAD_INVALID", "tasks(또는 cases)는 1~5000개의 객체 목록이에요")
    return {
        "kit": kit,
        "source": body.get("source"),
        "collected_by": body.get("collected_by"),
        "collected_at": body.get("collected_at"),
        "description": body.get("description", ""),
        "items": items,
    }


def _text(x: dict[str, Any], key: str, limit: int = 2000) -> str:
    v = x.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise KitError("RECORD_INVALID", f"{key}를 적어 주세요")
    return v


def tasks_a02(body: Any) -> dict[str, Any]:
    """[{task_id, role, goal, expected:[도구]}] → top3 추천을 predicted로 채운다."""
    h = _head(body, "A02")
    records = []
    for x in h.pop("items"):
        role = _text(x, "role", 40)
        try:
            got = task_discovery.recommend(role, _text(x, "goal"), k=3)
        except ValueError as exc:
            raise KitError("RECORD_INVALID", f"역할이나 하려는 일이 올바르지 않아요: {exc}") from exc
        records.append(
            {
                "task_id": _text(x, "task_id", 200),
                "expected": x.get("expected"),
                "predicted": [t["tool"] for t in got["tools"]],
            }
        )
    return {**h, "records": records, "collector": {"name": "task_discovery", "version": task_discovery.VERSION}}


def cases_a04(body: Any) -> dict[str, Any]:
    """[{case_id, text, expected: rag|sql|agent|general}] → 판정을 predicted로 채운다(unsure는 그대로 틀림)."""
    h = _head(body, "A04")
    records = []
    for x in h.pop("items"):
        got = suitability.classify(_text(x, "text", 4000))
        records.append({"case_id": _text(x, "case_id", 200), "expected": x.get("expected"), "predicted": got["label"]})
    return {**h, "records": records, "collector": {"name": "suitability", "version": suitability.VERSION}}


def runs_c03(s: Session, pid: str, body: Any) -> dict[str, Any]:
    """[{task_id, research_run_id, necessary_steps}] → 끝난 연구 실행의 완료 여부와 단계 수를 채운다."""
    get_project(s, pid)
    h = _head(body, "C03")
    records = []
    for x in h.pop("items"):
        rid = _text(x, "research_run_id", 40)
        run = s.get(ResearchRunRow, rid)
        if run is None or run.project_id != pid:
            raise KitError("RECORD_INVALID", f"이 프로젝트의 연구 실행이 아니에요: {rid}")
        steps = s.scalar(select(func.count()).select_from(ResearchStepRow).where(ResearchStepRow.run_id == rid)) or 0
        records.append(
            {
                "task_id": _text(x, "task_id", 200),
                "completed": run.status in DONE,
                "steps": int(steps),
                "necessary_steps": x.get("necessary_steps"),
                "research_run_id": rid,
            }
        )
    return {**h, "records": records, "collector": {"name": "research_runs", "version": 1}}
