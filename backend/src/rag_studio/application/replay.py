"""저장된 연구 기록만 읽어 분모·회귀·비용·한계·재현 조건을 되살린다(P5-06).

조회는 아무것도 쓰지 않고 모델을 부르지 않는다. 기록에 없는 값은 None으로 두고 추측해 채우지 않는다.
다시 실행은 저장된 평가와 같은 조건(repeat_of)으로 새 평가를 만들고, 활성 구성은 바꾸지 않는다.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..runtime import improvement_guard
from ..storage.models_data import (
    Dataset,
    Document,
    DocumentRevision,
    EvalCaseRow,
    EvaluationRow,
    Job,
    PipelineVersion,
    ResearchRunRow,
    ResearchStepRow,
    Snapshot,
)
from . import adoption, budget, evaluations, final_test, jobs, reproduction, research
from . import research_models as models

SMALL_SAMPLE = 30  # 적용 판정이 '나아짐'이라고 쓰기 시작하는 문항 수와 같다
MAX_RERUNS = 10
MAX_REGRESSIONS = 100


# ---------------------------------------------------------------- 자료


def _documents(s: Session, pid: str) -> dict[str, dict[str, Any]]:
    """리비전 ID → 문서. 휴지통에 있는 문서도 이름을 남긴다."""
    rows = s.execute(
        select(DocumentRevision, Document)
        .join(Document, Document.id == DocumentRevision.document_id)
        .where(Document.project_id == pid)
    )
    return {
        rev.id: {
            "document_id": doc.id,
            "name": doc.name,
            "revision_id": rev.id,
            "seq": rev.seq,
            "sha256": rev.sha256,
            "deleted": doc.deleted_at is not None,
        }
        for rev, doc in rows
    }


def _sources(s: Session, pid: str, snapshot_id: str | None, known: dict[str, dict[str, Any]]) -> dict[str, Any]:
    snap = s.get(Snapshot, snapshot_id) if snapshot_id else None
    if snap is None or snap.project_id != pid:
        return {"snapshot_id": snapshot_id, "seq": None, "missing": True, "documents": [], "total": None, "deleted": 0}
    # 기록까지 지워진 문서는 이름을 모른다. 지어내지 않고 비워 둔다.
    gone = {"document_id": None, "name": None, "seq": None, "sha256": None, "deleted": True}
    documents = [known.get(r) or {**gone, "revision_id": r} for r in snap.revision_ids]
    return {
        "snapshot_id": snap.id,
        "seq": snap.seq,
        "missing": False,
        "documents": documents,
        "total": len(documents),
        "deleted": sum(d["deleted"] for d in documents),
    }


def _dataset(s: Session, pid: str, did: str | None) -> dict[str, Any] | None:
    d = s.get(Dataset, did) if did else None
    if d is None or d.project_id != pid:
        return None
    return {"id": d.id, "name": d.name, "version": d.version, "frozen": d.frozen}


# ---------------------------------------------------------------- 어떤 평가를 견줬는지


def _evaluation(s: Session, pid: str, eid: str | None) -> EvaluationRow | None:
    ev = s.get(EvaluationRow, eid) if eid else None
    return ev if ev is not None and ev.project_id == pid else None


def _utc(x: datetime | None) -> datetime | None:
    """SQLite는 시간대를 돌려주지 않는다. UTC라고 적지 않으면 화면이 9시간 어긋난 시각을 보인다."""
    return research._aware(x) if x else None


def sides(run: ResearchRunRow) -> dict[str, str]:
    """기준과 추천안의 DEV 평가. 진단은 읽은 평가 하나뿐이다."""
    if run.kind == "diagnose":
        return {"baseline": run.config["input"]["evaluation_id"]}
    state, out = run.state, {}
    if state.get("origin_evaluation_id"):
        out["baseline"] = state["origin_evaluation_id"]
    target = state.get("recommended_version_id") or state.get("current_version_id")
    for x in state.get("rounds") or []:
        for c in x["candidates"]:
            if c.get("evaluation_id") and c["outcome"] != "baseline" and c["version_id"] == target:
                out["candidate"] = c["evaluation_id"]
    return out


def _data_ids(s: Session, run: ResearchRunRow) -> tuple[str | None, str | None]:
    """(스냅샷 ID, 평가셋 ID)."""
    if run.kind != "diagnose":
        return run.config.get("snapshot_id"), run.config["input"].get("dataset_id")
    ev = _evaluation(s, run.project_id, run.config["input"]["evaluation_id"])
    return (ev.snapshot_id, ev.dataset_id) if ev else (None, None)


# ---------------------------------------------------------------- 분모와 회귀

NUMBERS = ("value", "eligible", "scored", "failed", "unsupported", "excluded")


def _recorded(run: ResearchRunRow) -> dict[str, dict[str, Any]]:
    """연구가 그때 적어 둔 수치. 문항 기록에서 다시 센 값과 맞는지 확인하는 데 쓴다."""
    found = {}
    for x in run.state.get("rounds") or []:
        for c in x["candidates"]:
            if c.get("evaluation_id"):
                found[c["evaluation_id"]] = c
    for role in ("baseline", "candidate"):
        side = (run.state.get("review") or {}).get(role)
        if side:
            found.setdefault(side["evaluation_id"], side)
    return found


def _measure(s: Session, pid: str, eid: str, role: str, recorded: dict[str, Any] | None) -> dict[str, Any]:
    """문항 기록에서 다시 센 분모와 점수. 평가 기록이 없으면 값은 모두 None이다."""
    base = {"evaluation_id": eid, "role": role, "label": (recorded or {}).get("label")}
    ev = _evaluation(s, pid, eid)
    if ev is None:
        return {**base, "missing": True}
    rows = evaluations.results_of(s, eid)
    k = ev.k
    metrics = {}
    for m in ev.metrics:
        got = evaluations._agg(rows, m, k).model_dump(mode="json")
        metrics[m] = {n: got.get(n) for n in NUMBERS}
    wrote = (recorded or {}).get("metrics")
    same = None
    if wrote:
        same = all(metrics.get(m, {}).get(n) == v.get(n) for m, v in wrote.items() for n in v)
    version = s.get(PipelineVersion, ev.target)
    spent = budget.evaluation_cost(s, eid)
    tracked = ev.preflight.get("budget_scope_version") == 1
    return {
        **base,
        "missing": False,
        "version_id": ev.target,
        "version_seq": version.seq if version else None,
        "dataset_id": ev.dataset_id,
        "snapshot_id": ev.snapshot_id,
        "split": ev.split,
        "mode": ev.mode,
        "k": ev.k,
        "total": len(ev.case_ids),
        "executed": len(rows),
        "counts": ev.preflight.get("eligible_counts"),
        "metrics": metrics,
        "matches_record": same,
        "outcomes": adoption.outcome_counts(s, ev),
        "p95_ms": evaluations.M.percentile([r.latency_ms for r in rows if r.latency_ms is not None], 0.95),
        "cost": round(spent["settled_est"] + spent["reserved_est"], 6) if tracked else None,
        "result_sha256": adoption.result_sha256(rows) if adoption.measured(s, ev) else None,
        "case_sha256": ev.preflight.get("case_input_sha256"),
        "conditions": ev.preflight.get("conditions"),
        "reproduction": ev.preflight.get("reproduction"),
        "ended_at": _utc(ev.ended_at),
    }


def _regressions(s: Session, pid: str, a: str, b: str) -> dict[str, Any] | None:
    """같은 문항에서 기준보다 나빠진 것. 두 평가를 문항마다 견줄 수 없으면 None(측정 안 됨)."""
    left, right = _evaluation(s, pid, a), _evaluation(s, pid, b)
    if left is None or right is None or not (adoption.measured(s, left) and adoption.measured(s, right)):
        return None
    if set(left.case_ids) != set(right.case_ids) or set(left.metrics) != set(right.metrics):
        return None
    rows = [{r.case_id: r for r in evaluations.results_of(s, x)} for x in (a, b)]
    values = [{i: r.values for i, r in x.items()} for x in rows]
    found = improvement_guard.compare(values[0], values[1], left.case_ids, left.metrics)["metrics"]
    cases: dict[str, dict[str, Any]] = {}
    for m, v in found.items():
        for cid in v["worsened_ids"]:
            row = rows[0][cid]
            asked = (row.diagnosis.get("evaluated_input") or {}).get("question")
            case = s.get(EvalCaseRow, cid)
            item = cases.setdefault(
                cid, {"case_id": cid, "seq": row.seq, "question": asked or (case and case.question), "metrics": []}
            )
            item["metrics"].append(
                {"metric": m, "before": values[0][cid][m].get("value"), "after": values[1][cid][m].get("value")}
            )
    worse = sorted(cases.values(), key=lambda c: c["seq"])
    return {
        "compared": len(left.case_ids),
        "worsened": len(worse),
        "improved": len({i for v in found.values() for i in v["improved_ids"]}),
        "invalid": len({i for v in found.values() for i in v["invalid_ids"]}),
        "cases": worse[:MAX_REGRESSIONS],
    }


# ---------------------------------------------------------------- 다시 실행할 수 있는지


def _calls_model(s: Session, ev: EvaluationRow) -> bool:
    version = s.get(PipelineVersion, ev.target)
    judge = (ev.preflight.get("conditions") or {}).get("judge")
    nodes = version.spec["nodes"] if version else []
    return bool(judge) or (ev.mode == "answer" and any(n["type"] == "answer.llm" for n in nodes))


def blockers(
    s: Session, pid: str, eid: str, known: dict[str, dict[str, Any]], *, deep: bool = True
) -> list[dict[str, Any]]:
    """다시 실행할 수 없는 이유. deep이면 실행 전 점검까지 돌린다(쓰기·모델 호출 없음)."""
    ev = _evaluation(s, pid, eid)
    if ev is None:
        return [{"code": "EVALUATION_MISSING"}]
    out = []
    if s.info.get("remote"):
        out.append("REMOTE_ONLY_VIEW")
    if (ev.preflight.get("conditions") or {}).get("external"):
        return [{"code": "EXTERNAL_SYSTEM"}]
    if not adoption.measured(s, ev):
        out.append("NOT_FINISHED")
    if ev.split != "dev":
        out.append("FINAL_TEST_ONCE" if ev.split == "test" else "NOT_DEV")
    if s.get(PipelineVersion, ev.target) is None:
        out.append("VERSION_MISSING")
    if _calls_model(s, ev):
        out.append("MODEL_CALL_NEEDED")
    src = _sources(s, pid, ev.snapshot_id, known)
    if src["missing"]:
        out.append("SNAPSHOT_MISSING")
    elif src["deleted"]:
        out.append("SOURCES_DELETED")
    if deep:
        if "CASES_CHANGED" in adoption.stale(s, pid, ev):
            out.append("CASES_CHANGED")
        d = _dataset(s, pid, ev.dataset_id)
        if d is None or not d["frozen"]:
            out.append("DATASET_UNLOCKED")
        if not out:
            checked = evaluations.preflight(s, pid, {"repeat_of": eid, "version_id": ev.target})
            return [{"code": b["code"], "message": b["message"]} for b in checked["blockers"]]
    return [{"code": c} for c in out]


def _notes(ev: EvaluationRow | None) -> list[str]:
    """막지는 않지만 결과가 달라질 수 있는 것."""
    if ev is None:
        return []
    made = ev.preflight.get("reproduction") or {}
    conditions = ev.preflight.get("conditions") or {}
    if not made:
        return ["NO_CONDITIONS_RECORD"]
    out = []
    if made.get("mixed"):
        out.append("MIXED_CODE")
    elif made.get("code_sha256") != reproduction.code_sha256():
        out.append("CODE_CHANGED")
    if made.get("environment_sha256") != reproduction.digest(reproduction.environment()):
        out.append("ENVIRONMENT_CHANGED")
    if ev.mode == "answer" and conditions.get("answer_rules_version") != evaluations.ANSWER_RULES_VERSION:
        out.append("RULES_CHANGED")
    if conditions.get("execution_cache_persistent"):
        out.append("PERSISTENT_CACHE")
    return out


def command(pid: str, rid: str) -> str:
    """데이터 폴더 경로는 적지 않는다. 보고서를 나눌 때 개인 경로가 나가지 않게 한다."""
    return f"uv run python -m rag_studio.replay --project {pid} --run {rid}"


def _reruns(s: Session, run: ResearchRunRow) -> list[dict[str, Any]]:
    out = []
    for item in run.state.get("reruns") or []:
        pairs = []
        for p in item["pairs"]:
            a, b = (_evaluation(s, run.project_id, p[x]) for x in ("original", "again"))
            row: dict[str, Any] = {**p, "status": "missing", "same": None, "changed_cases": None}
            if a is not None and b is not None:
                job = s.get(Job, b.job_id or "")
                if adoption.measured(s, b):
                    rows = [{r.case_id: r for r in evaluations.results_of(s, x.id)} for x in (a, b)]
                    hashes = [adoption.result_sha256(list(x.values())) for x in rows]
                    changed = [
                        i
                        for i in a.case_ids
                        if i not in rows[0]
                        or adoption.result_sha256([rows[0][i]]) != adoption.result_sha256([rows[1][i]])
                    ]
                    codes = [(x.preflight.get("reproduction") or {}).get("code_sha256") for x in (a, b)]
                    row.update(
                        status="done",
                        same=hashes[0] == hashes[1],
                        changed_cases=changed,
                        cases=len(a.case_ids),
                        result_sha256=hashes,
                        same_code=codes[0] == codes[1] if all(codes) else None,
                    )
                elif job is not None and job.status not in jobs.TERMINAL:
                    row["status"] = "running"
                else:
                    row["status"] = "failed"
                    row["error"] = job.error if job is not None else None
            pairs.append(row)
        out.append({"at": item["at"], "pairs": pairs})
    return out


# ---------------------------------------------------------------- 한 연구 되살리기


def _caveats(run: ResearchRunRow, measured: list[dict[str, Any]]) -> list[str]:
    """이 결과를 어디까지 믿을 수 있는지. 기록에서 확인되는 것만 적는다."""
    alive = [m for m in measured if not m["missing"]]
    out = []
    if models.source_of(run.config["planner"]) == "mock":
        out.append("MOCK_PLANNER")
    if run.kind == "diagnose":
        out.append("DIAGNOSIS_ONLY")
    elif not run.state.get("review"):
        out.append("NOT_REVIEWED_SEPARATELY")
    if any(m["total"] < SMALL_SAMPLE for m in alive):
        out.append("SMALL_SAMPLE")
    if any(m["executed"] < m["total"] for m in alive):
        out.append("INCOMPLETE")
    if alive and all(m["mode"] == "retrieve" for m in alive):
        out.append("RETRIEVAL_ONLY")
    if alive and all(m["split"] == "dev" for m in alive):
        out.append("DEV_ONLY")
    if any(m["cost"] is None for m in alive):
        out.append("COST_UNKNOWN")
    if len(alive) < len(measured):
        out.append("EVALUATION_MISSING")
    if any(m["matches_record"] is False for m in alive):
        out.append("RECORD_MISMATCH")
    return out


def _cost(run: ResearchRunRow, measured: list[dict[str, Any]]) -> dict[str, Any]:
    spent = [None if m["missing"] else m["cost"] for m in measured]
    return {
        "planner": research._usage(run),
        "evaluations": None if not spent or None in spent else round(sum(x for x in spent if x is not None), 6),
        "evaluations_counted": len(spent),
    }


def replay(s: Session, pid: str, rid: str) -> dict[str, Any]:
    run = research._get(s, pid, rid)
    known = _documents(s, pid)
    snapshot_id, dataset_id = _data_ids(s, run)
    pair, recorded = sides(run), _recorded(run)
    review = run.state.get("review_evaluations") or {}
    roles = {eid: "other" for eid in recorded}
    roles |= {eid: role for role, eid in pair.items()}
    roles |= {eid: f"review_{role}" for role, eid in review.items()}
    measured = [_measure(s, pid, eid, role, recorded.get(eid)) for eid, role in roles.items()]
    why = {eid: blockers(s, pid, eid, known) for eid in pair.values()}
    blocked = [{"evaluation_id": eid, **b} for eid, found in why.items() for b in found]
    notes = sorted({n for eid in pair.values() for n in _notes(_evaluation(s, pid, eid))})
    running = run.status == "running"
    possible = bool(pair) and not blocked and not running
    if not pair:
        blocked.append({"evaluation_id": None, "code": "NOTHING_MEASURED"})
    input_ = run.config["input"]
    return {
        "id": run.id,
        "kind": run.kind,
        "status": research.out(s, run, detail=False)["status"],
        "reason": run.state.get("reason"),
        "purpose": input_.get("purpose") or None,
        "source": models.source_of(run.config["planner"]),
        "created_at": _utc(run.created_at),
        "ended_at": _utc(run.ended_at),
        "sources": _sources(s, pid, snapshot_id, known),
        "dataset": _dataset(s, pid, dataset_id),
        "pair": pair,
        "primary_metric": next((x.get("primary_metric") for x in run.state.get("rounds") or []), None),
        "evaluations": measured,
        "regressions": _regressions(s, pid, pair["baseline"], pair["candidate"]) if len(pair) == 2 else None,
        "cost": _cost(run, measured),
        "limits": input_.get("limits"),
        "caveats": _caveats(run, measured),
        "reproduce": {
            "possible": possible,
            "blockers": blocked,
            "notes": notes,
            "command": command(pid, rid) if possible else None,
        },
        "reruns": _reruns(s, run),
    }


def rerun(s: Session, pid: str, rid: str) -> dict[str, Any]:
    """기준과 추천안을 같은 조건으로 한 번 더 잰다. 활성 구성과 연구 결과는 바꾸지 않는다."""
    final_test.lock(s)
    run = research._get(s, pid, rid)
    if any(p["status"] == "running" for x in _reruns(s, run)[:1] for p in x["pairs"]):
        return replay(s, pid, rid)  # 두 번 눌러도 한 번만 실행한다
    found = replay(s, pid, rid)["reproduce"]
    if run.status == "running" or not found["possible"]:
        raise DomainError(
            "REPLAY_BLOCKED",
            "이 기록은 다시 실행할 수 없어요. 화면에 적힌 이유를 확인하세요",
            status_code=409,
            details={"blockers": found["blockers"]},
        )
    pairs = []
    for role, eid in sides(run).items():
        ev = evaluations.get_evaluation(s, pid, eid)
        again, _ = evaluations.create(s, pid, {"repeat_of": eid, "version_id": ev.target})
        pairs.append({"role": role, "original": eid, "again": again.id})
    state = copy.deepcopy(run.state)
    state["reruns"] = [{"at": jobs.now().isoformat(), "pairs": pairs}, *state.get("reruns", [])][:MAX_RERUNS]
    run.state = state
    s.flush()
    return replay(s, pid, rid)


# ---------------------------------------------------------------- 기록 목록


def _when(value: str | None, name: str) -> datetime | None:
    if not value:
        return None
    try:
        return research._aware(datetime.fromisoformat(value))
    except ValueError as exc:
        raise DomainError("VALIDATION_ERROR", f"{name}: 날짜를 읽을 수 없어요", status_code=422) from exc


def _failures(steps: list[ResearchStepRow]) -> dict[str, Any] | None:
    """마지막으로 읽은 실패 기록. 실패를 살펴본 적이 없으면 0이 아니라 None이다."""
    found = next((x.detail for x in reversed(steps) if x.kind == "evidence"), None)
    if found is None:
        return None
    causes: dict[str, int] = {}
    for c in found["cases"]:
        key = c.get("cause") or "unknown"
        causes[key] = causes.get(key, 0) + 1
    return {"total": found["total"], "failed": found["failed"], "causes": causes}


def _haystack(run: ResearchRunRow, steps: list[ResearchStepRow]) -> str:
    parts = [run.config["input"].get("purpose"), run.state.get("reason")]
    for x in steps:
        if x.kind == "evidence":
            for c in x.detail["cases"]:
                parts += [c.get("question"), c.get("cause"), c.get("cause_label"), c.get("note")]
    for h in run.state.get("hypotheses") or []:
        parts += [h.get("statement"), h.get("problem")]
    return "\n".join(p for p in parts if p).casefold()


def history(
    s: Session,
    pid: str,
    *,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    snapshot: str | None = None,
    cause: str | None = None,
    q: str | None = None,
) -> list[dict[str, Any]]:
    """기간·상태·자료 버전·실패로 찾는 연구 기록. 조건이 없으면 전체다."""
    start, end = _when(since, "since"), _when(until, "until")
    known = _documents(s, pid)
    steps: dict[str, list[ResearchStepRow]] = {}
    for x in s.scalars(
        select(ResearchStepRow)
        .where(ResearchStepRow.project_id == pid, ResearchStepRow.kind == "evidence")
        .order_by(ResearchStepRow.seq)
    ):
        steps.setdefault(x.run_id, []).append(x)
    wanted = [w for w in (q or "").casefold().split() if w]
    out = []
    for base in research.list_runs(s, pid):
        made = research._aware(base["created_at"])
        if (start and made < start) or (end and made >= end):
            continue
        if status and base["status"] != status:
            continue
        run = research._get(s, pid, base["id"])
        mine = steps.get(run.id, [])
        failures = _failures(mine)
        if cause and cause not in (failures or {}).get("causes", {}):
            continue
        if wanted:
            text = _haystack(run, mine)
            if not all(w in text for w in wanted):
                continue
        snapshot_id, dataset_id = _data_ids(s, run)
        if snapshot and snapshot != snapshot_id:
            continue
        src = _sources(s, pid, snapshot_id, known)
        pair = sides(run)
        codes = {b["code"] for e in pair.values() for b in blockers(s, pid, e, known, deep=False)}
        if not pair and run.status != "running":
            codes.add("NOTHING_MEASURED")
        out.append(
            {
                **base,
                "created_at": made,
                "ended_at": _utc(base["ended_at"]),
                "sources": {
                    **{k: src[k] for k in ("snapshot_id", "seq", "missing", "total", "deleted")},
                    "deleted_names": [d["name"] for d in src["documents"] if d["deleted"]],
                },
                "dataset": _dataset(s, pid, dataset_id),
                "failures": failures,
                "blockers": sorted(codes),
            }
        )
    return out
