"""P4-05 목적 파악: 하나씩 묻고, 답하지 않은 것은 UNKNOWN으로 둔 채 자료를 보고 추천한다.

- 대화는 서버에 저장한다. 새로고침하거나 다시 접속해도 이어진다.
- 구성은 여기서 만들지 않는다. 확인하면 기존 자동 구성(auto_design)을 부른다.
- 역할과 설명 깊이는 추천과 표시에만 쓴다. 전송·비용 답은 앱 설정보다 엄격하게만 적용한다(consent).
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.projects import ProjectCreate
from ..domain.workspace import PurposeComplete, PurposePatch
from ..errors import DomainError
from ..secret_patterns import PATTERNS
from ..storage.files import FileStore
from ..storage.models_data import EvaluationRow, PurposeSession
from . import adoption, auto_design, final_test, jobs, opportunities, pipelines, projects, routing, tools
from . import purpose_rules as rules
from .projects import get_project

UNKNOWN = "UNKNOWN"


def latest(s: Session, pid: str) -> PurposeSession | None:
    return s.scalars(
        select(PurposeSession)
        .where(PurposeSession.project_id == pid)
        .order_by(PurposeSession.created_at.desc(), PurposeSession.id.desc())
        .limit(1)
    ).first()


def _basis(s: Session, pid: str, design: dict[str, Any] | None) -> dict[str, Any]:
    """추천의 근거가 무엇인지. 재지 않았으면 규칙으로 골랐다고 말한다."""
    active = pipelines.get_pipeline(s, pid).active_version_id
    if active:
        for ev in s.scalars(
            select(EvaluationRow)
            .where(EvaluationRow.project_id == pid, EvaluationRow.target == active, EvaluationRow.split == "test")
            .order_by(EvaluationRow.created_at.desc())
        ):
            if adoption.measured(s, ev) and not adoption.stale(s, pid, ev):
                return {"kind": "confirmed", "evaluation_id": ev.id, "cases": len(ev.case_ids)}
    result = (design or {}).get("result")
    if result and result.get("measured"):
        m = result["measured"]
        return {"kind": "compared", "evaluation_id": None, "cases": m["answerable"] + m["unanswerable"]}
    return {"kind": "rule", "evaluation_id": None, "cases": 0}


def advise(s: Session, files: FileStore, pid: str, answers: dict[str, Any]) -> dict[str, Any]:
    text = answers.get("purpose") or ""
    design = auto_design.view(s, pid)
    estimate = auto_design.estimate(s, pid)
    out: dict[str, Any] = {
        "documents": estimate["documents"],
        "keeps_existing": estimate["keeps_existing"],
        "architecture": UNKNOWN,
        "approach": UNKNOWN,
        "reasons": [],
        "before": [],
        "unsupported": [{"id": x, "requested": True} for x in rules.unsupported(text)],
        "basis": _basis(s, pid, design),
        "design": {"status": design["status"], "job_id": design["job_id"]} if design else None,
    }
    try:
        plan = routing.plan(s, files, pid, routing.RouteRequest(purpose=text))
    except DomainError as e:
        # 자료를 아직 준비하지 않았다. 추측하지 않고 모른다고 둔다.
        out["reasons"] = [{"code": e.code, "values": {}}]
    else:
        out["architecture"] = plan["recommended"]
        out["approach"] = plan["rag"]["instead"] or "rag"
        out["reasons"] = [*plan["rag"]["reasons"], *plan["reasons"]]
        out["before"] = plan["before"]
        known = {x["id"] for x in out["unsupported"]}
        out["unsupported"] += [
            {"id": a["id"].upper(), "requested": False}
            for a in plan["architectures"]
            if a["status"] == "unsupported" and "AGENT" not in known
        ]
    picked = rules.tools(answers.get("role"), answers.get("goals") or [])
    ready = {t["id"]: t for t in tools.catalog(s, pid)}
    out["tools"] = [ready[x] for x in picked]
    return out


def view(s: Session, files: FileStore, pid: str) -> dict[str, Any]:
    get_project(s, pid)
    row = latest(s, pid)
    answers = dict(row.answers) if row else {}
    skipped = list((row.result or {}).get("skipped", [])) if row else []
    steps = [
        {
            "id": x,
            "state": "answered" if x in answers else "skipped" if x in skipped else "open",
            "value": answers.get(x, UNKNOWN),
        }
        for x in rules.STEPS
    ]
    return {
        "status": row.status if row else "new",
        "revision": row.revision if row else 0,
        "updated_at": row.updated_at if row else None,
        "steps": steps,
        "next": next((x["id"] for x in steps if x["state"] == "open"), None),
        "unknown": [x["id"] for x in steps if x["value"] == UNKNOWN],
        "suggested": rules.suggest(answers.get("purpose") or ""),
        # 자료를 읽고 찾은 쓰임새(v6 A01). 답으로 저장하지 않는다. 사람이 목표 질문에서 고른다.
        "discovered": opportunities.discover(s, files, pid),
        "advice": advise(s, files, pid, answers),
        "result": (row.result or {}).get("done") if row else None,
    }


def _current(s: Session, pid: str, revision: int) -> PurposeSession | None:
    """잠근 뒤 가장 최근 대화. 다른 창에서 먼저 고쳤으면 덮어쓰지 않는다."""
    get_project(s, pid)
    final_test.lock(s)
    row = latest(s, pid)
    if row is not None:
        s.refresh(row)
    if (row.revision if row else 0) != revision:
        raise DomainError("PURPOSE_CHANGED", "다른 창에서 답이 바뀌었어요. 새로고침한 뒤 이어 하세요", status_code=409)
    return row


def answer(s: Session, files: FileStore, pid: str, body: PurposePatch) -> dict[str, Any]:
    row = _current(s, pid, body.revision)
    given = body.answers.model_dump(exclude_unset=True)
    if any(p.search(json.dumps(given, ensure_ascii=False)) for p in PATTERNS.values()):
        raise DomainError("PURPOSE_SECRET", "비밀값처럼 보이는 글이 있어요. 지우고 저장하세요", status_code=422)
    if row is None or row.status == "completed":
        # 끝낸 대화는 그대로 두고 답을 이어받아 새로 연다. 자료와 구성은 건드리지 않는다.
        row = PurposeSession(
            id=jobs.new_id("pps"),
            project_id=pid,
            status="open",
            revision=body.revision,
            answers=dict(row.answers) if row else {},
            result={"skipped": list((row.result or {}).get("skipped", []))} if row else {},
            created_at=jobs.now(),
        )
        s.add(row)
    answers = {k: v for k, v in {**row.answers, **given}.items() if v not in (None, "", [])}
    skipped = set((row.result or {}).get("skipped", [])) | set(body.skip)
    for x in body.skip:
        answers.pop(x, None)
    row.answers = answers
    row.result = {"skipped": [x for x in rules.STEPS if x in skipped and x not in answers]}
    row.status = "open"
    row.revision += 1
    s.flush()
    return view(s, files, pid)


def cancel(s: Session, files: FileStore, pid: str, revision: int) -> dict[str, Any]:
    row = _current(s, pid, revision)
    if row is not None and row.status == "open":
        row.status = "cancelled"
        row.revision += 1
        s.flush()
    return view(s, files, pid)


def resume(s: Session, files: FileStore, pid: str, revision: int) -> dict[str, Any]:
    row = _current(s, pid, revision)
    if row is not None and row.status == "cancelled":
        row.status = "open"
        row.revision += 1
        s.flush()
    return view(s, files, pid)


def complete(s: Session, files: FileStore, pid: str, body: PurposeComplete) -> dict[str, Any]:
    get_project(s, pid)
    final_test.lock(s)
    row = latest(s, pid)
    if row is not None:
        s.refresh(row)
    if row is not None and row.status == "completed" and row.revision == body.revision + 1:
        return view(s, files, pid)  # 같은 단추를 두 번 눌렀다
    row = _current(s, pid, body.revision)
    if row is None or row.status != "open":
        raise DomainError(
            "PURPOSE_NOT_OPEN", "이어 할 대화가 없어요. 질문 하나 이상에 답하거나 건너뛰세요", status_code=409
        )
    done: dict[str, Any] = {"project_id": pid, "job_id": None, "target": row.answers.get("target", "current")}
    if done["target"] == "new":
        origin = get_project(s, pid)
        made = projects.create_project(
            s,
            files,
            ProjectCreate.model_validate({"name": body.name or f"{origin.name[:50]} 2", "language": origin.language}),
        )
        done["project_id"] = made.id
        kept = {k: v for k, v in row.answers.items() if k != "target"}
        s.add(
            PurposeSession(
                id=jobs.new_id("pps"),
                project_id=made.id,
                status="completed",
                revision=1,
                answers=kept,
                result={**row.result, "done": {"project_id": made.id, "job_id": None, "target": "current"}},
                created_at=jobs.now(),
            )
        )
    elif body.build:
        text = row.answers.get("purpose") or ""
        job = auto_design.start(s, pid, {"purpose": text, "task": "auto", "priority": body.priority})
        done["job_id"] = job.id
    row.status = "completed"
    row.result = {**row.result, "done": done}
    row.revision += 1
    s.flush()
    return view(s, files, pid)
