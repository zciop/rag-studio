"""최종 평가 1회 정책: 명시적 예약, 동일 질문 재사용 방지, 구버전 이력 보수적 확인."""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..storage.models_data import (
    CaseResultRow,
    Dataset,
    EvalCaseRow,
    EvaluationGate,
    EvaluationRow,
    FinalTestUse,
    OptimizationRow,
)


def fingerprint(question: str) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", question).casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def hashes(cases: Iterable[EvalCaseRow]) -> set[str]:
    return {fingerprint(c.question) for c in cases}


def lock(s: Session) -> None:
    """접수 검사와 예약을 직렬화. 네트워크 호출은 이 트랜잭션에 없다."""
    s.execute(update(EvaluationGate).where(EvaluationGate.id == 1).values(epoch=EvaluationGate.epoch + 1))
    if s.get(EvaluationGate, 1) is None:
        raise DomainError("FINAL_STORAGE", "최종 평가 잠금 행이 없어요 — 마이그레이션을 확인하세요", status_code=503)


def used_question_hashes(s: Session, pid: str, question_hashes: set[str]) -> bool:
    if not question_hashes:
        return False
    keys = ["q:" + h for h in question_hashes]
    # 대용량 평가셋은 DB 바인딩 변수 제한을 피한다.
    return any(
        s.scalar(
            select(FinalTestUse.key)
            .where(FinalTestUse.project_id == pid, FinalTestUse.key.in_(keys[i : i + 400]))
            .limit(1)
        )
        is not None
        for i in range(0, len(keys), 400)
    )


def prior_exposure(s: Session, pid: str, question_hashes: set[str]) -> bool:
    """이전 평가에 접수된 질문은 최종 holdout으로 간주하지 않는다.

    신규 이력은 제출 시 해시, 이전 이력은 현재 남아 있는 case ID로 복원한다.
    이전에 수정된 질문 및 수동 질의·의역 노출은 완전하게 복원할 수 없다.
    """
    if not question_hashes:
        return False
    for opt in s.scalars(select(OptimizationRow).where(OptimizationRow.project_id == pid)):
        if question_hashes.intersection(opt.config.get("question_hashes", [])):
            return True
    legacy_ids: set[str] = set()
    for ev in s.scalars(select(EvaluationRow).where(EvaluationRow.project_id == pid)):
        stored = ev.preflight.get("question_hashes")
        if isinstance(stored, list):
            if question_hashes.intersection(stored):
                return True
        else:
            legacy_ids.update(ev.case_ids)
    ids = list(legacy_ids)
    for i in range(0, len(ids), 400):
        questions = s.scalars(
            select(EvalCaseRow.question).where(EvalCaseRow.project_id == pid, EvalCaseRow.id.in_(ids[i : i + 400]))
        )
        if any(fingerprint(q) in question_hashes for q in questions):
            return True
    return False


def status(s: Session, d: Dataset, cases: list[EvalCaseRow]) -> dict[str, Any]:
    test = [c for c in cases if c.review_status == "reviewed" and c.split == "test"]
    use = s.get(FinalTestUse, (d.project_id, "d:" + d.id))
    if use is not None:
        return {"state": "used", "evaluation_id": use.evaluation_id, "reserved_at": use.created_at}
    if not test:
        return {"state": "none", "evaluation_id": None, "reserved_at": None}
    qs = hashes(test)
    if used_question_hashes(s, d.project_id, qs) or prior_exposure(s, d.project_id, qs):
        return {"state": "exposed", "evaluation_id": None, "reserved_at": None}
    return {"state": "ready" if d.frozen else "unfrozen", "evaluation_id": None, "reserved_at": None}


def reserved_only_for(s: Session, d: Dataset, cases: list[EvalCaseRow], ev: EvaluationRow) -> bool:
    """이 test 문항이 ev 하나에만 예약돼 있고 아직 아무 결과도 나오지 않았는지."""
    use = s.get(FinalTestUse, (d.project_id, "d:" + d.id))
    ran = s.scalar(select(CaseResultRow.id).where(CaseResultRow.evaluation_id == ev.id).limit(1))
    if use is None or use.evaluation_id != ev.id or ran is not None or {c.id for c in cases} != set(ev.case_ids):
        return False
    keys = ["q:" + h for h in hashes(cases)]
    owners = {
        x
        for i in range(0, len(keys), 400)
        for x in s.scalars(
            select(FinalTestUse.evaluation_id).where(
                FinalTestUse.project_id == d.project_id, FinalTestUse.key.in_(keys[i : i + 400])
            )
        )
    }
    return owners == {ev.id}


def reserve(s: Session, ev: EvaluationRow, question_hashes: set[str]) -> None:
    keys = ["d:" + ev.dataset_id, *("q:" + h for h in sorted(question_hashes))]
    s.add_all(FinalTestUse(project_id=ev.project_id, key=key, evaluation_id=ev.id) for key in keys)
    s.flush()
