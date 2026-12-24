"""제품 계약 저장·조회. 버전은 추가만 하고, 자료 스냅샷과 평가셋은 내용 지문으로 고정한다.

지문에는 내부 ID를 넣지 않는다. 백업을 다른 프로젝트로 복원하면 ID가 바뀌지만 내용은 같기 때문이다.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..domain.product_contract import LATENCY_P95, ProductContractInput
from ..errors import DomainError, NotFoundError
from ..runtime import metrics as M
from ..runtime.generate import ANSWER_RULES_VERSION
from ..secret_patterns import PATTERNS
from ..storage.models_data import (
    Dataset,
    DocumentRevision,
    EvalCaseRow,
    EvaluationRow,
    ProductContractRow,
    Snapshot,
)
from . import datasets, evaluations, jobs, pipelines
from .projects import get_project
from .snapshots import get_snapshot


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def dataset_digest(s: Session, d: Dataset) -> str:
    """문항 ID·순서·split·정답 근거의 지문. 근거 문서는 내부 ID 대신 원문 해시로 넣는다."""
    cases = datasets.cases_of(s, d.id)
    ids = {g["revision_id"] for c in cases for g in c.gold_locators}
    sha = {
        r.id: r.sha256
        for r in s.scalars(
            select(DocumentRevision).where(
                DocumentRevision.project_id == d.project_id, DocumentRevision.id.in_(sorted(ids))
            )
        )
    }

    def case(c: EvalCaseRow) -> list[Any]:
        gold = [[sha.get(g["revision_id"]), g.get("page"), g["char_start"], g["char_end"]] for g in c.gold_locators]
        return [
            c.seq,
            c.external_id,
            c.source_split,
            c.split,
            c.question,
            c.answerable,
            c.answer_only,
            c.reference_answer,
            c.qtype,
            c.group_id,
            c.review_status,
            gold,
        ]

    return _digest([d.split_policy, [case(c) for c in cases]])


def _snapshot_pin(snap: Snapshot) -> dict[str, Any]:
    return {
        "snapshot_id": snap.id,
        "seq": snap.seq,
        "content_hash": snap.content_hash,
        "provenance_hash": snap.provenance_hash,
        "documents": len(snap.revision_ids),
        "chunks": snap.chunk_count,
    }


def _dataset_pin(s: Session, d: Dataset) -> dict[str, Any]:
    cases = datasets.cases_of(s, d.id)
    manifest = d.import_manifest or {}
    return {
        "dataset_id": d.id,
        "name": d.name,
        "version": d.version,
        "digest": dataset_digest(s, d),
        "split_policy": d.split_policy,
        "source_sha256": manifest.get("source_sha256"),
        "cases": len(cases),
        "official_ids": sum(c.external_id is not None for c in cases),
        "splits": {sp: sum(c.split == sp for c in cases) for sp in datasets.SPLITS},
    }


def _check_metrics(body: ProductContractInput) -> None:
    catalog = {m["id"]: m for m in evaluations.METRIC_CATALOG}
    for c in body.criteria:
        meta = catalog.get(c.metric)
        if c.metric == LATENCY_P95:
            continue
        if meta is None:
            raise DomainError("VALIDATION_ERROR", f"알 수 없는 지표: {c.metric}", status_code=422)
        if c.target > 1:
            raise DomainError("VALIDATION_ERROR", f"{c.metric} 목표는 0~1이어야 해요", status_code=422)
        if body.evaluation and body.evaluation.mode == "retrieve" and meta["family"] != "retrieval":
            raise DomainError(
                "CONTRACT_METRIC_MODE", f"{c.metric}은 답변 생성 평가에서만 잴 수 있어요", status_code=422
            )


def latest(s: Session, pid: str) -> ProductContractRow | None:
    return s.scalars(
        select(ProductContractRow)
        .where(ProductContractRow.project_id == pid)
        .order_by(ProductContractRow.seq.desc())
        .limit(1)
    ).first()


def save(s: Session, pid: str, body: ProductContractInput) -> dict[str, Any]:
    get_project(s, pid)
    current = latest(s, pid)
    seq = current.seq if current else 0
    if body.base_seq != seq:
        raise DomainError(
            "CONTRACT_CHANGED", "다른 창에서 계약이 바뀌었어요. 새로고침한 뒤 다시 저장하세요", status_code=409
        )
    _check_metrics(body)
    content: dict[str, Any] = body.model_dump(mode="json", exclude={"base_seq", "snapshot_id", "evaluation"})
    if any(p.search(json.dumps(content, ensure_ascii=False)) for p in PATTERNS.values()):
        raise DomainError(
            "CONTRACT_SECRET", "계약 내용에 비밀값처럼 보이는 문자열이 있어요. 지우고 저장하세요", status_code=422
        )
    content["snapshot"] = _snapshot_pin(get_snapshot(s, pid, body.snapshot_id)) if body.snapshot_id else None
    content["evaluation"] = None
    if body.evaluation:
        d = datasets.get_dataset(s, pid, body.evaluation.dataset_id)
        if not d.frozen:
            raise DomainError(
                "CONTRACT_DATASET_UNFROZEN",
                "잠긴 평가셋 버전만 고정할 수 있어요. 평가셋에서 버전을 잠그세요",
                status_code=422,
            )
        pin = _dataset_pin(s, d)
        if body.evaluation.split and not pin["splits"][body.evaluation.split]:
            raise DomainError("CONTRACT_SPLIT_EMPTY", "고른 split에 문항이 없어요", status_code=422)
        content["evaluation"] = {
            "split": body.evaluation.split,
            "mode": body.evaluation.mode,
            "k": body.evaluation.k,
            "metric_def_version": M.METRIC_DEF_VERSION,
            "dataset": pin,
        }
    fingerprint = _digest(_portable(content))
    if current and current.content_hash == fingerprint:
        return out(s, current)  # 내용이 같으면 버전을 늘리지 않는다
    row = ProductContractRow(
        id=jobs.new_id("pct"), project_id=pid, seq=seq + 1, content=content, content_hash=fingerprint
    )
    s.add(row)
    try:
        s.flush()
    except IntegrityError as e:
        raise DomainError(
            "CONTRACT_CHANGED", "다른 창에서 계약이 바뀌었어요. 새로고침한 뒤 다시 저장하세요", status_code=409
        ) from e
    return out(s, row)


def _portable(content: dict[str, Any]) -> dict[str, Any]:
    """복원해도 바뀌지 않는 부분만 남긴다(내부 ID 제외)."""
    snapshot, evaluation = content["snapshot"], content["evaluation"]
    return {
        **content,
        "snapshot": snapshot and {k: v for k, v in snapshot.items() if k != "snapshot_id"},
        "evaluation": evaluation
        and {**evaluation, "dataset": {k: v for k, v in evaluation["dataset"].items() if k != "dataset_id"}},
    }


def _pins(s: Session, row: ProductContractRow) -> dict[str, Any]:
    """고정한 자료·평가셋이 지금도 같은 내용인지 다시 계산한다."""
    problems = []
    if _digest(_portable(row.content)) != row.content_hash:
        problems.append("contract")
    snapshot = row.content["snapshot"]
    if snapshot:
        snap = s.get(Snapshot, snapshot["snapshot_id"])
        if snap is None or snap.project_id != row.project_id or snap.content_hash != snapshot["content_hash"]:
            problems.append("snapshot")
    evaluation = row.content["evaluation"]
    if evaluation:
        d = s.get(Dataset, evaluation["dataset"]["dataset_id"])
        if (
            d is None
            or d.project_id != row.project_id
            or not d.frozen
            or dataset_digest(s, d) != evaluation["dataset"]["digest"]
        ):
            problems.append("dataset")
        if evaluation["metric_def_version"] != M.METRIC_DEF_VERSION:
            problems.append("metric_definition")
    return {"valid": not problems, "problems": problems}


def _matching_evaluation(s: Session, row: ProductContractRow) -> tuple[EvaluationRow, dict[str, Any]] | None:
    """계약 규격 그대로 끝까지 실행한 최신 평가. 조건이 다르면 쓰지 않고, 필요한 지표를 모두 잰 평가를 먼저 쓴다."""
    spec, snapshot = row.content["evaluation"], row.content["snapshot"]
    if not spec or not snapshot:
        return None
    rows = s.scalars(
        select(EvaluationRow)
        .where(
            EvaluationRow.project_id == row.project_id,
            EvaluationRow.dataset_id == spec["dataset"]["dataset_id"],
            EvaluationRow.snapshot_id == snapshot["snapshot_id"],
            EvaluationRow.mode == spec["mode"],
            EvaluationRow.k == spec["k"],
            EvaluationRow.metric_def_version == spec["metric_def_version"],
            EvaluationRow.ended_at.is_not(None),
        )
        .order_by(EvaluationRow.created_at.desc(), EvaluationRow.id.desc())
    )
    metrics = {c["metric"] for c in row.content["criteria"]} - {LATENCY_P95}
    timed = any(c["metric"] == LATENCY_P95 for c in row.content["criteria"])
    fallback = None
    for ev in rows:
        conditions = ev.preflight.get("conditions") or {}
        if ev.split != spec["split"] or conditions.get("external"):
            continue
        if spec["mode"] == "answer" and conditions.get("answer_rules_version") != ANSWER_RULES_VERSION:
            continue  # 이전 답변 규칙으로 잰 값은 지금 제품의 값이 아니다
        if timed and conditions.get("execution_cache"):
            continue  # 캐시로 줄어든 시간을 실제 지연으로 판정하지 않는다
        report = evaluations.summary(s, ev)
        if report["partial"]:
            continue
        if metrics <= report["metrics"].keys():
            return ev, report
        fallback = fallback or (ev, report)
    return fallback


def _judge(s: Session, row: ProductContractRow, valid: bool) -> dict[str, Any]:
    found = _matching_evaluation(s, row) if valid else None
    active = pipelines.get_pipeline(s, row.project_id).active_version_id
    results = []
    for c in row.content["criteria"]:
        value = n = None
        estimate = False
        if found:
            report = found[1]
            if c["metric"] == LATENCY_P95:
                value, n = report["latency_ms"]["p95"], report["executed"]
            elif metric := report["metrics"].get(c["metric"]):
                value, n, estimate = metric["value"], metric["eligible"], metric["is_estimate"]
        met = None if value is None else (value >= c["target"] if c["op"] == ">=" else value <= c["target"])
        results.append(
            {
                **c,
                "value": value,
                "n": n,
                "is_estimate": estimate,
                "status": "unmeasured" if met is None else "met" if met else "unmet",
            }
        )
    return {
        "evaluation_id": found[0].id if found else None,
        "version_id": found[0].target if found else None,
        "is_active_version": bool(found and found[0].target == active),
        "criteria": results,
        "counts": {st: sum(r["status"] == st for r in results) for st in ("met", "unmet", "unmeasured")},
    }


def out(s: Session, row: ProductContractRow, *, detail: bool = True) -> dict[str, Any]:
    base = {
        "id": row.id,
        "seq": row.seq,
        "content": row.content,
        "content_hash": row.content_hash,
        "created_at": row.created_at,
    }
    if not detail:
        return base
    pins = _pins(s, row)
    return {**base, "pins": pins, "judgement": _judge(s, row, pins["valid"])}


def get(s: Session, pid: str) -> dict[str, Any] | None:
    get_project(s, pid)
    row = latest(s, pid)
    return out(s, row) if row else None


def versions(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(ProductContractRow).where(ProductContractRow.project_id == pid).order_by(ProductContractRow.seq.desc())
    )
    return [out(s, r, detail=False) for r in rows]


def get_version(s: Session, pid: str, cid: str) -> dict[str, Any]:
    get_project(s, pid)
    row = s.get(ProductContractRow, cid)
    if row is None or row.project_id != pid:
        raise NotFoundError("제품 계약")
    return out(s, row)
