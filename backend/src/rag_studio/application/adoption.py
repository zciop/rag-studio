"""구성 적용의 관문: 측정 기록을 찾아 runtime.adoption으로 판정하고, 승인·거절·적용·차단·되돌리기를 남긴다.

활성 버전을 바꾸는 코드는 모두 여기를 지난다(pipelines.activate, 연구·반복 개선의 _switch).
버튼이 아니라 구성의 해시로 판정하므로, 같은 구성을 새 버전으로 저장해도 결과는 같다.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime import adoption as policy
from ..storage.models_data import (
    AdoptionEvent,
    CaseResultRow,
    EvaluationRow,
    PipelineVersion,
    Snapshot,
)
from . import budget, datasets, evaluations, jobs, pipelines, reproduction, snapshots
from .projects import get_project

Pair = tuple[EvaluationRow, EvaluationRow]
ACTIVE_ACTIONS = ("apply", "rollback", "baseline")


# ---------------------------------------------------------------- 측정 기록 읽기


def cases(rows: Sequence[CaseResultRow], mode: str) -> list[policy.Case]:
    out = []
    for r in rows:
        given = (r.diagnosis or {}).get("evaluated_input") or {}
        scores = {
            m: float(v.get("value") or 0.0)
            for m, v in r.values.items()
            if v and v.get("status") in ("scored", "failed")
        }
        kind = None
        if mode == "answer" or r.failed:
            grade = (r.diagnosis or {}).get("answer_grade")
            kind = policy.outcome(bool(given.get("answerable", True)), r.answer_status, grade, r.failed)
        out.append(policy.Case(r.case_id, kind, scores, r.latency_ms))
    return out


def outcome_counts(s: Session, ev: EvaluationRow) -> dict[str, int] | None:
    """답변 평가의 결과 수. 검색만 잰 평가에는 없다."""
    found = Counter(c.outcome for c in cases(evaluations.results_of(s, ev.id), ev.mode) if c.outcome)
    return {k: found[k] for k in policy.OUTCOMES} if found else None


def result_sha256(rows: Sequence[CaseResultRow]) -> str:
    """같은 입력을 다시 재면 같은 값. 지연 시간과 새로 매긴 ID는 넣지 않는다."""
    return reproduction.digest(
        sorted(
            [
                r.case_id,
                r.failed,
                r.answer_status,
                (r.diagnosis or {}).get("answer_grade"),
                {m: [v.get("status"), v.get("value")] for m, v in sorted(r.values.items()) if v},
                [
                    [c["locator"]["revision_id"], c["locator"]["char_start"], c["locator"]["char_end"]]
                    for c in r.candidates
                    if c.get("locator")
                ],
            ]
            for r in rows
        )
    )


def measured(s: Session, ev: EvaluationRow) -> bool:
    return (
        ev.ended_at is not None
        and bool(ev.case_ids)
        and not (ev.preflight.get("conditions") or {}).get("external")
        and {r.case_id for r in evaluations.results_of(s, ev.id)} == set(ev.case_ids)
    )


def _cost(s: Session, ev: EvaluationRow) -> float:
    spent = budget.evaluation_cost(s, ev.id)
    return spent["settled_est"] + spent["reserved_est"]


def _revisions(s: Session, ev: EvaluationRow) -> list[str]:
    snap = s.get(Snapshot, ev.snapshot_id)
    return sorted(snap.revision_ids) if snap else []


def condition(s: Session, ev: EvaluationRow) -> str:
    """견줄 수 있는 조건. 조각을 자르는 방식은 바꾼 설정일 수 있어 스냅샷 대신 원문 묶음을 본다."""
    key = list(evaluations.comparison_key(ev))
    key[2] = _revisions(s, ev)
    made = ev.preflight.get("reproduction") or {}
    code = f"mixed:{ev.id}" if made.get("mixed") else made.get("code_sha256")
    return json.dumps([key, code], sort_keys=True, ensure_ascii=False)


def stale(s: Session, pid: str, ev: EvaluationRow) -> list[str]:
    """평가한 뒤에 달라진 것. 하나라도 있으면 이 평가로는 새 구성을 승인할 수 없다."""
    problems = []
    then = (ev.preflight.get("reproduction") or {}).get("source_revisions")
    if snapshots.current_revisions(s, pid) != set(_revisions(s, ev) if then is None else then):
        problems.append("SOURCES_CHANGED")
    kept = {c.id: c for c in datasets.cases_of(s, ev.dataset_id)}
    wanted = ev.preflight.get("case_input_hashes") or {}
    if any(i not in kept or (i in wanted and evaluations.case_input_hash(kept[i]) != wanted[i]) for i in ev.case_ids):
        problems.append("CASES_CHANGED")
    return problems


def _pairs(s: Session, pid: str, base_hash: str, new_hash: str) -> list[Pair]:
    """두 구성을 같은 조건에서 잰 기록. 조건마다 가장 최근 것 하나씩만 쓴다."""
    latest: dict[str, dict[str, EvaluationRow]] = {}
    rows = s.scalars(
        select(EvaluationRow)
        .where(EvaluationRow.project_id == pid, EvaluationRow.config_hash.in_([base_hash, new_hash]))
        .order_by(EvaluationRow.created_at.desc(), EvaluationRow.id.desc())
    )
    for ev in rows:
        if measured(s, ev):
            latest.setdefault(condition(s, ev), {}).setdefault(ev.config_hash, ev)
    return [(by[base_hash], by[new_hash]) for by in latest.values() if base_hash in by and new_hash in by]


def primary_metric(ev: EvaluationRow) -> str:
    wanted = ("answer_char_f1", "ndcg", "recall") if ev.mode == "answer" else ("ndcg", "recall")
    return next((m for m in wanted if m in ev.metrics), ev.metrics[0] if ev.metrics else "ndcg")


def compare(s: Session, pid: str, pair: Pair, primary: str | None = None, seed: int = 42) -> dict[str, Any]:
    """평가 두 개의 판정. 조건이 다르면 견주지 않는다."""
    left, right = pair
    rows = [evaluations.results_of(s, ev.id) for ev in pair]
    out = policy.judge(
        cases(rows[0], left.mode),
        cases(rows[1], right.mode),
        primary or primary_metric(left),
        cost=(_cost(s, left), _cost(s, right)),
        seed=seed,
    )
    if condition(s, left) != condition(s, right) or not all(measured(s, ev) for ev in pair):
        out = {
            **out,
            "decision": "not_comparable",
            "reasons": [{"code": "DIFFERENT_CONDITIONS", "count": 0, "cases": [], "values": {}}],
            "improved": False,
        }
    return {
        **out,
        "baseline_evaluation_id": left.id,
        "candidate_evaluation_id": right.id,
        "split": left.split,
        "final": left.split == "test",
        "result_sha256": {"baseline": result_sha256(rows[0]), "candidate": result_sha256(rows[1])},
        "stale": sorted({x for ev in pair for x in stale(s, pid, ev)}),
    }


# ---------------------------------------------------------------- 판정


def check(
    s: Session,
    pid: str,
    version: PipelineVersion,
    baseline: PipelineVersion | None,
    pairs: Sequence[Pair] = (),
    primary: str | None = None,
) -> dict[str, Any]:
    """이 구성을 지금 구성 대신 써도 되는지. 측정 기록이 없으면 unmeasured이고, 나아졌다고 말하지 않는다."""
    found = list(pairs)
    if baseline is not None and baseline.config_hash != version.config_hash:
        known = {(a.id, b.id) for a, b in found}
        found += [
            p for p in _pairs(s, pid, baseline.config_hash, version.config_hash) if (p[0].id, p[1].id) not in known
        ]
    verdicts = [compare(s, pid, p, primary) for p in found]
    fresh = [v for v in verdicts if not v["stale"]]
    # 오래된 기록은 승인의 근거가 되지 못한다. 나빠졌다는 기록은 새로 재기 전까지 그대로 막는다.
    used = fresh or [v for v in verdicts if v["decision"] == "blocked"]
    order = ("blocked", "not_comparable", "review", "adopt")
    worst = next((d for d in order if any(v["decision"] == d for v in used)), "stale" if verdicts else "unmeasured")
    if worst == "adopt" and not all(v["decision"] == "adopt" for v in used):
        worst = "review"
    return {
        "policy_version": policy.POLICY_VERSION,
        "decision": worst,
        "improved": worst == "adopt",
        "rejected": _rejection(s, pid, version.config_hash) is not None,
        "was_active": was_active(s, pid, version.config_hash),
        "must_accept": sorted({r["code"] for v in used for r in v["reasons"]} & policy.MUST_ACCEPT),
        "reasons": [r for v in used if v["decision"] == worst or worst == "adopt" for r in v["reasons"]],
        "stale": sorted({x for v in verdicts for x in v["stale"]}) if not fresh else [],
        "version_id": version.id,
        "baseline_version_id": baseline.id if baseline else None,
        "comparisons": verdicts,
    }


def was_active(s: Session, pid: str, config_hash: str) -> bool:
    return (
        s.scalar(
            select(AdoptionEvent.id)
            .where(
                AdoptionEvent.project_id == pid,
                AdoptionEvent.config_hash == config_hash,
                AdoptionEvent.action.in_(ACTIVE_ACTIONS),
            )
            .limit(1)
        )
        is not None
    )


def _rejection(s: Session, pid: str, config_hash: str) -> AdoptionEvent | None:
    """거절한 뒤 다시 잰 적이 없는 구성이면 그 거절 기록."""
    last = s.scalars(
        select(AdoptionEvent)
        .where(
            AdoptionEvent.project_id == pid,
            AdoptionEvent.config_hash == config_hash,
            AdoptionEvent.action.in_(("reject", "approve")),
        )
        .order_by(AdoptionEvent.created_at.desc(), AdoptionEvent.id.desc())
        .limit(1)
    ).first()
    if last is None or last.action != "reject":
        return None
    newer = s.scalar(
        select(EvaluationRow.id)
        .where(
            EvaluationRow.project_id == pid,
            EvaluationRow.config_hash == config_hash,
            EvaluationRow.created_at > last.created_at,
            EvaluationRow.ended_at.is_not(None),
        )
        .limit(1)
    )
    return None if newer else last


# ---------------------------------------------------------------- 기록


def record(
    s: Session,
    pid: str,
    action: str,
    source: str,
    version: PipelineVersion | None,
    previous_id: str | None,
    detail: dict[str, Any] | None = None,
) -> AdoptionEvent:
    last = s.scalar(select(func.max(AdoptionEvent.created_at)).where(AdoptionEvent.project_id == pid))
    at = jobs.now()
    if last is not None:  # 시계가 같은 값을 줘도 적은 순서대로 읽히게 한다
        at = max(at, (last if last.tzinfo else last.replace(tzinfo=UTC)) + timedelta(microseconds=1))
    row = AdoptionEvent(
        id=jobs.new_id("adp"),
        project_id=pid,
        action=action,
        source=source,
        version_id=version.id if version else None,
        previous_version_id=previous_id,
        config_hash=version.config_hash if version else None,
        detail=detail or {},
        created_at=at,
    )
    s.add(row)
    s.flush()
    return row


def _brief(verdict: dict[str, Any]) -> dict[str, Any]:
    """기록에 남길 만큼만. 문항별 변화는 평가 ID로 다시 찾는다."""
    keys = ("decision", "reasons", "counts", "scores", "ci95", "p95_ms", "cost", "stale", "split", "result_sha256")
    ids = ("baseline_evaluation_id", "candidate_evaluation_id")
    return {
        **{k: verdict[k] for k in ("policy_version", "decision", "improved", "reasons", "stale")},
        "comparisons": [{k: v.get(k) for k in (*ids, *keys)} for v in verdict["comparisons"]],
    }


def _refuse(
    s: Session,
    pid: str,
    source: str,
    version: PipelineVersion,
    previous_id: str | None,
    verdict: dict[str, Any],
    error: DomainError,
) -> None:
    """막은 사실은 남기고, 이 요청이 하던 변경은 모두 되돌린다."""
    vid = version.id
    s.rollback()
    kept = s.get(PipelineVersion, vid)  # 이 요청에서 만든 버전이면 되돌리면서 함께 사라진다
    record(s, pid, "blocked", source, kept, previous_id, {"code": error.code, "verdict": _brief(verdict)})
    s.commit()
    raise error


def authorize(
    s: Session,
    pid: str,
    version: PipelineVersion,
    previous_id: str | None,
    source: str,
    *,
    accept: Collection[str] = (),
    pairs: Sequence[Pair] = (),
    primary: str | None = None,
    needs_evidence: bool = False,
) -> dict[str, Any]:
    """적용해도 되는지 확인한다. 안 되면 막은 사실을 남기고 DomainError를 낸다.

    needs_evidence: 실험·연구처럼 측정한 결과를 근거로 적용하는 경로. 견줄 기록이 없거나 오래됐으면 적용하지 않는다.
    """
    previous = s.get(PipelineVersion, previous_id) if previous_id else None
    if was_active(s, pid, version.config_hash) and not needs_evidence:
        verdict = check(s, pid, version, previous, pairs, primary)
        return {**verdict, "rollback": True}  # 전에 쓰던 구성으로 돌아가는 길은 막지 않는다
    verdict = check(s, pid, version, previous, pairs, primary)
    code, message = "", ""
    if _rejection(s, pid, version.config_hash) is not None:
        code, message = "CANDIDATE_REJECTED", "거절한 후보예요. 다시 평가한 뒤 적용하세요"
    elif verdict["decision"] == "blocked":
        code, message = "ADOPTION_BLOCKED", "지금 구성보다 나빠진 후보라 적용하지 않아요"
    elif needs_evidence and verdict["decision"] == "stale":
        code, message = "EVIDENCE_STALE", "평가한 뒤에 자료나 문항이 바뀌었어요. 다시 평가한 뒤 적용하세요"
    elif needs_evidence and previous is not None and verdict["decision"] in ("unmeasured", "not_comparable"):
        code, message = "NOT_COMPARABLE", "지금 구성과 같은 조건에서 잰 기록이 없어요. 두 구성을 함께 평가하세요"
    elif left := policy.unaccepted(verdict, accept):
        code, message = "ADOPTION_REVIEW_REQUIRED", "잃은 것이 있는 후보예요. 이유를 확인하고 받아들인 뒤 적용하세요"
        verdict = {**verdict, "unaccepted": left}
    if code:
        details = {k: v for k, v in verdict.items()}
        _refuse(
            s, pid, source, version, previous_id, verdict, DomainError(code, message, status_code=409, details=details)
        )
    return {**verdict, "rollback": False}


def applied(
    s: Session,
    pid: str,
    version: PipelineVersion,
    previous_id: str | None,
    source: str,
    verdict: dict[str, Any],
    accept: Collection[str] = (),
) -> None:
    detail = {"verdict": _brief(verdict), "accepted": sorted(accept)}
    if verdict["rollback"]:
        record(s, pid, "rollback", source, version, previous_id, detail)
        return
    record(s, pid, "approve", source, version, previous_id, detail)
    record(s, pid, "apply", source, version, previous_id, {"decision": verdict["decision"]})


def reject(s: Session, pid: str, version_id: str, source: str, reason: str, detail: dict[str, Any]) -> dict[str, Any]:
    version = s.get(PipelineVersion, version_id)
    if version is None or version.project_id != pid:
        raise NotFoundError("파이프라인 버전")
    active = pipelines.get_pipeline(s, pid).active_version_id
    if active == version.id:
        raise DomainError("VERSION_IN_USE", "지금 쓰고 있는 구성이에요. 먼저 이전 버전으로 되돌리세요", status_code=409)
    if (last := _rejection(s, pid, version.config_hash)) is not None:
        return event_out(last)  # 두 번 눌러도 기록은 하나다
    return event_out(record(s, pid, "reject", source, version, active, {**detail, "note": reason[:400]}))


def event_out(e: AdoptionEvent) -> dict[str, Any]:
    keys = ("id", "action", "source", "version_id", "previous_version_id", "config_hash", "detail", "created_at")
    return {k: getattr(e, k) for k in keys}


def events(s: Session, pid: str, limit: int = 100) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(AdoptionEvent)
        .where(AdoptionEvent.project_id == pid)
        .order_by(AdoptionEvent.created_at.desc(), AdoptionEvent.id.desc())
        .limit(limit)
    )
    versions = list(
        s.scalars(select(PipelineVersion).where(PipelineVersion.project_id == pid).order_by(PipelineVersion.seq))
    )
    names = {v.id: v.seq for v in versions}
    same = {v.config_hash: v.seq for v in versions}  # 막혀서 저장하지 않은 되돌리기는 같은 설정의 버전으로 보인다
    return [
        {
            **event_out(e),
            "version_seq": names.get(e.version_id or "") or same.get(e.config_hash or ""),
            "previous_seq": names.get(e.previous_version_id or ""),
        }
        for e in rows
    ]
