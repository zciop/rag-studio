"""평가셋(P10·P11, Benchmark Engine): 버전·잠금, 문항, gold locator, split(누수 방지), 가져오기, 청크 재매핑.

- 잠근(frozen) 버전은 수정할 수 없다(423). '새 버전으로 잠그기'는 지금 버전을 잠그고 편집용 다음 버전을 복사해 만든다.
- split은 그룹 단위: group_id가 같거나 질문이 거의 같은(MinHash 0.9 이상) 문항은 한 그룹으로 묶어 같은 split에 둔다.
  seed로 결정적이다. 검수 전(draft) 자동 생성 문항은 split·기준 평가에서 빠진다.
- gold는 원문 범위(locator)로만 저장하고(절대 규칙 4), 청크 매핑은 스냅샷별로 계산한다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.schemas import Locator
from ..errors import DomainError, NotFoundError
from ..runtime import qgen, question_design
from ..runtime.question_import import answerable_of
from ..storage.files import FileStore
from ..storage.models_data import Chunk, Dataset, Document, DocumentRevision, EvalCaseRow, Job, Snapshot
from . import final_test, jobs, similarity, source_analysis
from .projects import get_project
from .sources import read_text

SPLITS = ("train", "dev", "test")
SIMILAR_SPLIT = 0.9
#: 자동 구성이 후보를 고를 때 쓴 문서. 이 문서의 문항은 최종 시험에 넣지 않는다.
DESIGNED = "design_documents"


def _about(c: EvalCaseRow) -> str | None:
    """근거가 없는 문항이 어느 문서를 두고 물었는지. 자동 설계가 group_id에 'd:문서 ID'로 남긴다."""
    return c.group_id[2:] if (c.group_id or "").startswith("d:doc_") else None  # type: ignore[index]


def now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- 평가셋


def create_dataset(s: Session, pid: str, name: str, seed: int = 42) -> Dataset:
    get_project(s, pid)
    name = name.strip()
    if not name or len(name) > 100:
        raise DomainError("VALIDATION_ERROR", "평가셋 이름은 1~100자예요", status_code=422)
    if s.scalars(select(Dataset).where(Dataset.project_id == pid, Dataset.name == name)).first():
        raise DomainError("DATASET_EXISTS", "같은 이름의 평가셋이 있어요", status_code=409)
    d = Dataset(id=jobs.new_id("ds"), project_id=pid, name=name, version=1, frozen=False, split_seed=seed)
    s.add(d)
    s.flush()
    return d


def get_dataset(s: Session, pid: str, did: str) -> Dataset:
    d = s.get(Dataset, did)
    if d is None or d.project_id != pid:
        raise NotFoundError("평가셋")
    return d


def editable(d: Dataset) -> None:
    if d.frozen:
        raise DomainError(
            "DATASET_FROZEN",
            f"v{d.version}은 잠긴 버전이라 고칠 수 없어요 — 편집용 다음 버전에서 고치세요",
            status_code=423,
        )


def cases_of(s: Session, did: str) -> list[EvalCaseRow]:
    return list(s.scalars(select(EvalCaseRow).where(EvalCaseRow.dataset_id == did).order_by(EvalCaseRow.seq)))


def case_fingerprint(c: EvalCaseRow) -> str:
    payload = [c.question, c.reference_answer, c.answerable, c.gold_locators, c.group_id, c.qtype, c.seq]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def dataset_out(s: Session, d: Dataset) -> dict[str, Any]:
    cs = cases_of(s, d.id)
    count = {st: sum(1 for c in cs if c.review_status == st) for st in ("draft", "reviewed", "excluded")}
    splits = {sp: sum(1 for c in cs if c.split == sp and c.review_status == "reviewed") for sp in SPLITS}
    fingerprints = {c.id: case_fingerprint(c) for c in cs}
    history = []
    for h in d.generation_history:
        copied = dict(h)
        if h.get("quality_reviews"):
            hashes = h.get("audit_hashes") or {}
            copied["audit_stale"] = not hashes or any(fingerprints.get(cid) != digest for cid, digest in hashes.items())
        history.append(copied)
    requested: dict[str, int] = {}
    generated: dict[str, int] = {}
    for h in history:
        if h.get("mode") != "generate" or h.get("status") not in (None, "succeeded"):
            continue
        for key, n in h.get("quota", {}).items():
            requested[key] = requested.get(key, 0) + n
        for key, n in h.get("by_type", {}).items():
            generated[key] = generated.get(key, 0) + n
    active_jobs = [
        j.id
        for j in s.scalars(
            select(Job).where(
                Job.project_id == d.project_id, Job.kind == "questions.batch", Job.status.in_(("queued", "running"))
            )
        )
        if j.params.get("dataset_id") == d.id
    ]
    return {
        "id": d.id,
        "name": d.name,
        "version": d.version,
        "frozen": d.frozen,
        "parent_id": d.parent_id,
        "split_seed": d.split_seed,
        "split_policy": d.split_policy,
        "generation_history": history,
        "active_ai_jobs": active_jobs,
        "generation_totals": {
            "requested": requested,
            "generated": generated,
            "missing": {key: max(0, value - generated.get(key, 0)) for key, value in requested.items()},
        },
        "import_manifest": d.import_manifest,
        "created_at": d.created_at,
        "frozen_at": d.frozen_at,
        "case_count": len(cs),
        "review": count,
        "splits": splits,
        "final_test": final_test.status(s, d, cs),
        "generated": sum(1 for c in cs if c.origin == "generated"),
        "no_gold": sum(1 for c in cs if c.answerable and not c.gold_locators and c.review_status != "excluded"),
    }


def list_datasets(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(select(Dataset).where(Dataset.project_id == pid).order_by(Dataset.name, Dataset.version.desc()))
    return [dataset_out(s, d) for d in rows]


def freeze(s: Session, pid: str, did: str) -> dict[str, Any]:
    """이 버전을 잠그고(split 고정), 편집용 다음 버전을 복사해 만든다."""
    final_test.lock(s)
    d = get_dataset(s, pid, did)
    editable(d)
    queued = any(
        j.params.get("dataset_id") == did
        for j in s.scalars(
            select(Job).where(
                Job.project_id == pid, Job.kind == "questions.batch", Job.status.in_(("queued", "running"))
            )
        )
    )
    if queued or any(h.get("status") == "running" for h in d.generation_history):
        raise DomainError("AI_BUSY", "AI 문항 작업이 끝난 뒤 평가셋을 잠그세요", status_code=409)
    reviewed = [c for c in cases_of(s, d.id) if c.review_status == "reviewed"]
    if not reviewed:
        raise DomainError("DATASET_EMPTY", "검수 완료된 문항이 없어 잠글 수 없어요", status_code=422)
    if d.split_policy == "official" and len(reviewed) != len(cases_of(s, d.id)):
        raise DomainError("OFFICIAL_INCOMPLETE", "공식 문항은 모두 검수해야 잠글 수 있어요", status_code=422)
    assign_splits(s, d)
    if d.split_policy == "official" and leak_report(s, pid, did)["leaks"]:
        raise DomainError("OFFICIAL_SPLIT_LEAK", "공식 split 간 중복·그룹 누수를 확인하세요", status_code=422)
    if d.split_policy == "documents" and leak_report(s, pid, did)["leaks"]:
        raise DomainError(
            "SPLIT_LEAK", "나눈 문항 사이에 같은 자료나 질문이 겹쳐요. 문항을 확인하세요", status_code=422
        )
    d.frozen, d.frozen_at = True, now()
    nxt = Dataset(
        id=jobs.new_id("ds"),
        project_id=pid,
        name=d.name,
        version=d.version + 1,
        frozen=False,
        parent_id=d.id,
        split_seed=d.split_seed,
        split_policy=d.split_policy,
        generation_history=[],
        import_manifest=d.import_manifest,
    )
    s.add(nxt)
    s.flush()
    copied_ids: dict[str, str] = {}
    for c in cases_of(s, d.id):
        new_id = jobs.new_id("case")
        copied_ids[c.id] = new_id
        s.add(
            EvalCaseRow(
                id=new_id,
                project_id=pid,
                dataset_id=nxt.id,
                seq=c.seq,
                question=c.question,
                external_id=c.external_id,
                source_split=c.source_split,
                answer_only=c.answer_only,
                answerable=c.answerable,
                gold_locators=list(c.gold_locators),
                reference_answer=c.reference_answer,
                qtype=c.qtype,
                group_id=c.group_id,
                split=c.split,
                origin=c.origin,
                review_status=c.review_status,
                exclude_reason=c.exclude_reason,
                reviewed_at=c.reviewed_at,
            )
        )
    history = []
    for record in d.generation_history:
        copied = dict(record)
        for key in ("target_ids", "unresolved_ids", "case_ids", "bulk_reviewed"):
            if key in copied:
                copied[key] = [copied_ids[cid] for cid in copied[key] if cid in copied_ids]
        for key in ("quality_flags", "quality_reviews", "audit_hashes", "difficulty"):
            if key in copied:
                copied[key] = {copied_ids[cid]: value for cid, value in copied[key].items() if cid in copied_ids}
        for cid, verdict in copied.get("quality_reviews", {}).items():
            copied["quality_reviews"][cid] = {
                **verdict,
                "case_id": cid,
                "duplicate_of": copied_ids.get(verdict.get("duplicate_of")),
            }
        history.append(copied)
    nxt.generation_history = history
    s.flush()
    return {"frozen": dataset_out(s, d), "next": dataset_out(s, nxt)}


# ---------------------------------------------------------------- 문항


def case_out(c: EvalCaseRow) -> dict[str, Any]:
    return {
        "id": c.id,
        "dataset_id": c.dataset_id,
        "seq": c.seq,
        "question": c.question,
        "external_id": c.external_id,
        "source_split": c.source_split,
        "answer_only": c.answer_only,
        "answerable": c.answerable,
        "gold_locators": c.gold_locators,
        "reference_answer": c.reference_answer,
        "qtype": c.qtype,
        "group_id": c.group_id,
        "split": c.split,
        "origin": c.origin,
        "review_status": c.review_status,
        "exclude_reason": c.exclude_reason,
        "reviewed_at": c.reviewed_at,
    }


def get_case(s: Session, pid: str, cid: str) -> EvalCaseRow:
    c = s.get(EvalCaseRow, cid)
    if c is None or c.project_id != pid:
        raise NotFoundError("문항")
    return c


def add_case(s: Session, pid: str, did: str, data: dict[str, Any], origin: str = "human") -> EvalCaseRow:
    d = get_dataset(s, pid, did)
    editable(d)
    q = str(data.get("question", "")).strip()
    if not q:
        raise DomainError("VALIDATION_ERROR", "질문을 입력하세요", status_code=422)
    if d.split_policy == "official" and origin != "imported":
        raise DomainError("OFFICIAL_IMMUTABLE", "공식 평가셋에는 자체 문항을 추가할 수 없어요", status_code=422)
    seq = (s.scalar(select(func.max(EvalCaseRow.seq)).where(EvalCaseRow.dataset_id == did)) or 0) + 1
    c = EvalCaseRow(
        id=jobs.new_id("case"),
        project_id=pid,
        dataset_id=did,
        seq=seq,
        question=q,
        external_id=data.get("external_id") if origin == "imported" else None,
        source_split=data.get("source_split") if origin == "imported" else None,
        answerable=bool(data.get("answerable", True)),
        gold_locators=[],
        qtype=data.get("qtype"),
        reference_answer=data.get("reference_answer"),
        group_id=data.get("group_id"),
        origin=origin,
        review_status="draft",
    )
    s.add(c)
    s.flush()
    for g in data.get("gold_locators", []) or []:
        add_gold(s, pid, c.id, g)
    return c


EDITABLE_FIELDS = {"question", "answerable", "reference_answer", "qtype", "group_id", "answer_only"}


def update_case(s: Session, pid: str, cid: str, patch: dict[str, Any]) -> EvalCaseRow:
    c = get_case(s, pid, cid)
    d = get_dataset(s, pid, c.dataset_id)
    editable(d)
    if d.split_policy == "official" and "question" in patch and str(patch["question"]).strip() != c.question:
        raise DomainError("OFFICIAL_IMMUTABLE", "공식 질문 원문은 변경할 수 없어요", status_code=422)
    if d.split_policy == "official":
        if "answerable" in patch and patch["answerable"] != c.answerable:
            raise DomainError("OFFICIAL_IMMUTABLE", "공식 답변 가능 여부는 자체 평가셋에서 변경하세요", status_code=422)
        if c.reference_answer and "reference_answer" in patch and patch["reference_answer"] != c.reference_answer:
            manifest = d.import_manifest or {}
            original = next(
                (
                    r
                    for i, r in enumerate(manifest.get("rows", []), 1)
                    if str(r.get("external_id") or f"row-{i}") == c.external_id
                ),
                {},
            )
            if original.get("reference_answer") is not None:
                raise DomainError("OFFICIAL_IMMUTABLE", "공식 정답은 변경할 수 없어요", status_code=422)
    if "answer_only" in patch and not isinstance(patch["answer_only"], bool):
        raise DomainError("VALIDATION_ERROR", "answer_only는 참·거짓으로 지정하세요", status_code=422)
    # 검수 상태는 다른 필드 변경 후 검사한다.
    ordered = [(k, v) for k, v in patch.items() if k != "review_status"]
    if "review_status" in patch:
        ordered.append(("review_status", patch["review_status"]))
    for k, v in ordered:
        if k in EDITABLE_FIELDS:
            setattr(c, k, v.strip() if isinstance(v, str) else v)
        elif k == "review_status":
            if v not in ("draft", "reviewed", "excluded"):
                raise DomainError("VALIDATION_ERROR", "검수 상태는 draft·reviewed·excluded예요", status_code=422)
            if v == "excluded" and not str(patch.get("exclude_reason") or c.exclude_reason or "").strip():
                raise DomainError("VALIDATION_ERROR", "제외 사유를 입력하세요", status_code=422)
            if v == "reviewed" and c.answerable and not c.gold_locators and not _answer_only_ready(c):
                raise DomainError(
                    "GOLD_REQUIRED",
                    "답변 가능 문항은 정답 근거를 하나 이상 지정해야 검수를 마칠 수 있어요",
                    status_code=422,
                )
            c.review_status = v
            c.reviewed_at = now() if v == "reviewed" else c.reviewed_at
            _mark_bulk(d, {cid}, False)  # 문항을 하나씩 확인했거나 되돌렸다
        elif k == "exclude_reason":
            c.exclude_reason = v
    if c.answerable is False:
        c.gold_locators = []
    _demote_if_gold_missing(c)
    return c


def _answer_only_ready(c: EvalCaseRow) -> bool:
    return c.answer_only and bool((c.reference_answer or "").strip())


def _demote_if_gold_missing(c: EvalCaseRow) -> None:
    """검수 완료였더라도 답변 가능인데 근거가 없어지면 다시 검수 전(draft)으로."""
    if c.review_status == "reviewed" and c.answerable and not c.gold_locators and not _answer_only_ready(c):
        c.review_status, c.split = "draft", None


def add_gold(s: Session, pid: str, cid: str, raw: dict[str, Any]) -> EvalCaseRow:
    """gold locator 추가: 같은 프로젝트의 리비전이어야 하고, 범위가 원문 길이 안이어야 한다."""
    c = get_case(s, pid, cid)
    editable(s.get(Dataset, c.dataset_id))  # type: ignore[arg-type]
    if not c.answerable:
        raise DomainError("VALIDATION_ERROR", "‘자료에 없음’ 문항에는 근거를 넣을 수 없어요", status_code=422)
    loc = Locator.model_validate(raw)
    rev = s.get(DocumentRevision, loc.revision_id)
    if rev is None or rev.project_id != pid or rev.document_id != loc.document_id:
        raise NotFoundError("리비전")
    if rev.char_count is not None and loc.char_end > rev.char_count:
        raise DomainError("VALIDATION_ERROR", "근거 범위가 원문 길이를 넘어요", status_code=422)
    gl = list(c.gold_locators)
    d = loc.model_dump()
    if d not in gl:
        gl.append(d)
    c.gold_locators = gl
    return c


def remove_gold(s: Session, pid: str, cid: str, index: int) -> EvalCaseRow:
    c = get_case(s, pid, cid)
    editable(s.get(Dataset, c.dataset_id))  # type: ignore[arg-type]
    gl = list(c.gold_locators)
    if not 0 <= index < len(gl):
        raise NotFoundError("근거")
    gl.pop(index)
    c.gold_locators = gl
    _demote_if_gold_missing(c)
    return c


def gold_mapping(s: Session, pid: str, cid: str, snapshot_id: str) -> list[dict[str, Any]]:
    """gold별로 이 스냅샷에서 겹치는 청크(재매핑). 스냅샷에 리비전이 없으면 '재매핑 필요'."""
    c = get_case(s, pid, cid)
    snap = s.get(Snapshot, snapshot_id)
    if snap is None or snap.project_id != pid:
        raise NotFoundError("스냅샷")
    out = []
    for g in c.gold_locators:
        loc = Locator.model_validate(g)
        if loc.revision_id not in snap.revision_ids:
            out.append({"gold": g, "status": "remap_needed", "chunks": []})
            continue
        rows = s.scalars(
            select(Chunk)
            .where(
                Chunk.revision_id == loc.revision_id,
                Chunk.config_hash == snap.chunk_config_hash,
                Chunk.char_start < loc.char_end,
                Chunk.char_end > loc.char_start,
            )
            .order_by(Chunk.seq)
        )
        out.append({"gold": g, "status": "ok", "chunks": [{"id": r.id, "seq": r.seq} for r in rows]})
    return out


def _flagged(d: Dataset) -> tuple[set[str], set[str]]:
    """(자동 설계 문항, 그중 자동 확인에서 어긋난 문항)."""
    made: set[str] = set()
    flagged: set[str] = set()
    for h in d.generation_history:
        if h.get("method") == question_design.METHOD:
            made |= set(h.get("case_ids", []))
            flagged |= {k for k, v in (h.get("quality_flags") or {}).items() if v}
    return made, flagged


def bulk_reviewed(d: Dataset) -> set[str]:
    """목록으로 한꺼번에 승인한 자동 문항. 하나씩 원문과 대조한 문항과 구분한다."""
    return {x for h in d.generation_history for x in h.get("bulk_reviewed", [])}


def _mark_bulk(d: Dataset, ids: set[str], on: bool) -> None:
    history = []
    for h in d.generation_history:
        before = set(h.get("bulk_reviewed", []))
        after = before | (ids & set(h.get("case_ids", []))) if on else before - ids
        history.append(h if after == before else {**h, "bulk_reviewed": sorted(after)})
    if history != d.generation_history:
        d.generation_history = history


def bulk_review_preview(s: Session, pid: str, did: str) -> dict[str, Any]:
    """가져온 문항과 자동 확인을 통과한 자동 설계 문항의 구조만 검증한다. 뜻과 정답은 사용자가 승인한다."""
    d = get_dataset(s, pid, did)
    editable(d)
    snap = s.scalars(select(Snapshot).where(Snapshot.project_id == pid).order_by(Snapshot.seq.desc())).first()
    eligible: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    fingerprints: list[list[str]] = []
    made, flagged = _flagged(d)
    for c in cases_of(s, did):
        if c.review_status != "draft":
            continue
        reason = ""
        if c.id in flagged:
            reason = "자동 확인에서 어긋나 개별 확인"
        elif c.origin != "imported" and c.id not in made:
            reason = "가져온 문항만 대상"
        elif not c.answerable or c.answer_only:
            reason = "답변 불가 또는 정답만 검수는 개별 확인"
        elif not c.reference_answer or not c.reference_answer.strip():
            reason = "기준 정답 없음"
        elif not c.gold_locators or snap is None:
            reason = "근거 또는 스냅샷 없음"
        elif any(m["status"] != "ok" or not m["chunks"] for m in gold_mapping(s, pid, c.id, snap.id)):
            reason = "근거 재매핑 필요"
        if reason:
            skipped.append({"id": c.id, "reason": reason})
        else:
            eligible.append({"id": c.id, "question": c.question, "answer": c.reference_answer or ""})
            fingerprints.append([c.id, case_fingerprint(c)])
    token = hashlib.sha256(
        json.dumps([did, snap.id if snap else None, fingerprints, skipped], ensure_ascii=False).encode()
    ).hexdigest()
    return {"token": token, "eligible": eligible, "skipped": skipped}


def bulk_review(s: Session, pid: str, did: str, token: str, confirmed: bool) -> dict[str, int]:
    final_test.lock(s)
    preview = bulk_review_preview(s, pid, did)
    if not confirmed or not token or token != preview["token"]:
        raise DomainError("REVIEW_STALE", "후보를 다시 확인하고 일괄 승인을 선택하세요", status_code=409)
    for row in preview["eligible"]:
        update_case(s, pid, row["id"], {"review_status": "reviewed"})
    d = get_dataset(s, pid, did)
    _mark_bulk(d, {row["id"] for row in preview["eligible"]} & _flagged(d)[0], True)
    return {"approved": len(preview["eligible"])}


# ---------------------------------------------------------------- split (누수 방지)


def _document_groups(s: Session, d: Dataset, cases: list[EvalCaseRow]) -> dict[str, set[str]]:
    """case_id → 정답 근거가 속한 문서 묶음.

    거의 같은 문서는 어느 평가셋이든 한 묶음이다. 자동 설계 평가셋(split_policy=documents)은 같은 문서의 문항도
    한 묶음으로 본다. 사람이 만든 기존 평가셋은 문서가 하나뿐인 경우가 많아 그대로 둔다."""
    ids = {g["revision_id"] for c in cases for g in c.gold_locators}
    ids |= {x for c in cases if (x := _about(c)) is not None}
    revisions = s.scalars(
        select(DocumentRevision).where(DocumentRevision.project_id == d.project_id).order_by(DocumentRevision.seq)
    )
    current = [r for r in revisions if r.id in ids or r.document_id in ids]
    # 같은 문서의 옛 리비전까지 견주지 않도록 문서마다 하나만 쓴다.
    root = source_analysis.clusters(list({r.document_id: r for r in current}.values()))
    size = Counter(root.values())
    out: dict[str, set[str]] = {}
    for c in cases:
        found = {root[g["document_id"]] for g in c.gold_locators if g["document_id"] in root}
        if (named := _about(c)) is not None:
            found.add(root.get(named, named))
        out[c.id] = found if d.split_policy == "documents" else {x for x in found if size[x] > 1}
    return out


def _groups(cases: list[EvalCaseRow], documents: dict[str, set[str]] | None = None) -> dict[str, str]:
    """case_id → 그룹 키. group_id나 근거 문서 묶음이 같거나 질문이 거의 같으면 같은 그룹(union-find)."""
    parent = {c.id: c.id for c in cases}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    by_group: dict[str, str] = {}
    by_question: dict[str, str] = {}
    for c in cases:
        qhash = final_test.fingerprint(c.question)
        if qhash in by_question:
            union(c.id, by_question[qhash])
        else:
            by_question[qhash] = c.id
        keys = {f"doc:{x}" for x in (documents or {}).get(c.id, ())}
        if c.group_id and _about(c) is None:
            keys.add(c.group_id)
        for key in keys:
            if key in by_group:
                union(c.id, by_group[key])
            else:
                by_group[key] = c.id
    sigs = {c.id: similarity.minhash(c.question) for c in cases}
    ids = [c.id for c in cases]
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            if similarity.estimate_jaccard(sigs[a], sigs[b]) >= SIMILAR_SPLIT:
                union(a, b)
    # 새 버전 복사에서 case_id가 바뀌어도 같은 질문 그룹은 같은 키를 가진다.
    members: dict[str, set[str]] = {}
    for c in cases:
        members.setdefault(find(c.id), set()).add(final_test.fingerprint(c.question))
    stable = {
        root: hashlib.sha256(":".join(sorted(question_hashes)).encode()).hexdigest()
        for root, question_hashes in members.items()
    }
    return {c.id: stable[find(c.id)] for c in cases}


def assign_splits(s: Session, d: Dataset, ratios: tuple[float, float, float] = (0.6, 0.2, 0.2)) -> dict[str, int]:
    """검수 완료 문항에 split을 정한다(그룹 단위, seed 결정적). 검수 전·제외 문항은 split 없음."""
    reviewed = [c for c in cases_of(s, d.id) if c.review_status == "reviewed"]
    for c in cases_of(s, d.id):
        if c.review_status != "reviewed":
            c.split = None
    if d.split_policy == "official":
        for c in reviewed:
            if c.source_split not in SPLITS:
                raise DomainError("OFFICIAL_SPLIT", "공식 문항의 원래 split을 확인하세요", status_code=422)
            c.split = c.source_split
        s.flush()
        return {sp: sum(1 for c in reviewed if c.split == sp) for sp in SPLITS}
    split_of = plan_splits(s, d, reviewed, ratios)
    for c in reviewed:
        c.split = split_of[c.id]
    s.flush()
    return {sp: sum(1 for c in reviewed if c.split == sp) for sp in SPLITS}


def plan_splits(
    s: Session, d: Dataset, cases: list[EvalCaseRow], ratios: tuple[float, float, float] = (0.6, 0.2, 0.2)
) -> dict[str, str]:
    """case_id → split. 저장하지 않는다."""
    about = _document_groups(s, d, cases)
    groups = _groups(cases, about)
    seen: set[str] = set()
    if d.split_policy == "documents":
        used = set((get_project(s, d.project_id).settings or {}).get(DESIGNED, []))
        current = s.scalars(
            select(DocumentRevision).where(DocumentRevision.project_id == d.project_id).order_by(DocumentRevision.seq)
        )
        root = source_analysis.clusters(list({r.document_id: r for r in current}.values())) if used else {}
        # about의 묶음 대표는 문항이 다루는 문서 안에서 정한 것이라 전체에서 다시 찾아 견준다.
        tuned = {root[x] for x in used if x in root}
        seen = {groups[c.id] for c in cases if any(root.get(x) in tuned for x in about[c.id])}
    keys = sorted(set(groups.values()), key=lambda g: hashlib.sha256(f"{d.split_seed}:{g}".encode()).hexdigest())
    n = len(keys)
    cut1, cut2 = round(n * ratios[0]), round(n * (ratios[0] + ratios[1]))
    if d.split_policy == "documents" and n >= 3:
        # 묶음이 적어도 세 split이 모두 문항을 갖게 한다. 묶음을 쪼개지는 않는다.
        cut1 = max(1, min(cut1, n - 2))
        cut2 = max(cut1 + 1, min(cut2, n - 1))
    split_of = {g: ("train" if i < cut1 else "dev" if i < cut2 else "test") for i, g in enumerate(keys)}
    if seen:
        # 구성을 고를 때 본 묶음은 앞쪽(train·dev)에, 보지 않은 묶음은 뒤쪽(test)에 둔다.
        order = [k for k in keys if k in seen] + [k for k in keys if k not in seen]
        split_of = {g: ("train" if i < cut1 else "dev" if i < cut2 else "test") for i, g in enumerate(order)}
        split_of |= {g: "dev" for g in seen if split_of[g] == "test"}
    return {c.id: split_of[groups[c.id]] for c in cases}


def designed_cases(s: Session, d: Dataset, cases: list[EvalCaseRow]) -> set[str]:
    """자동 구성이 후보를 고를 때 본 자료(거의 같은 문서까지)로 만든 문항. 최종 시험에 있으면 점수가 부풀 수 있다."""
    used = set((get_project(s, d.project_id).settings or {}).get(DESIGNED, []))
    if not used or not cases:
        return set()
    revisions = s.scalars(
        select(DocumentRevision).where(DocumentRevision.project_id == d.project_id).order_by(DocumentRevision.seq)
    )
    root = source_analysis.clusters(list({r.document_id: r for r in revisions}.values()))
    seen = {root.get(x, x) for x in used}
    out = set()
    for c in cases:
        about = {g["document_id"] for g in c.gold_locators} | ({_about(c)} - {None})
        if any(root.get(x, x) in seen for x in about if x):
            out.add(c.id)
    return out


def used_test_documents(s: Session, pid: str) -> set[str]:
    """어느 평가셋에서든 최종 시험에 든 문항의 근거 문서."""
    rows = s.scalars(select(EvalCaseRow).where(EvalCaseRow.project_id == pid, EvalCaseRow.split == "test"))
    return {x for c in rows for x in ({g["document_id"] for g in c.gold_locators} | ({_about(c)} - {None})) if x}


def document_groups(s: Session, d: Dataset, cases: list[EvalCaseRow]) -> set[str]:
    """문항이 다루는 서로 다른 유사 문서 묶음."""
    ids = {g["document_id"] for c in cases for g in c.gold_locators} | {x for c in cases if (x := _about(c))}
    revisions = s.scalars(
        select(DocumentRevision).where(DocumentRevision.document_id.in_(ids)).order_by(DocumentRevision.seq)
    )
    return set(source_analysis.clusters(list({r.document_id: r for r in revisions}.values())).values())


def leak_report(s: Session, pid: str, did: str) -> dict[str, Any]:
    """split 누수 검사: 같은 그룹이 여러 split에 있거나 거의 같은 질문(0.9 이상)이 다른 split에 있으면 보고."""
    d = get_dataset(s, pid, did)
    rows = [c for c in cases_of(s, d.id) if c.split]
    group_split: dict[str, set[str]] = {}
    split_by_id = {c.id: c.split for c in rows}
    for c in rows:
        if c.group_id and _about(c) is None:
            group_split.setdefault(c.group_id, set()).add(c.split or "")
    for cid, keys in _document_groups(s, d, rows).items():
        for key in keys:
            group_split.setdefault(f"doc:{key}", set()).add(split_by_id[cid] or "")
    groups = {g: sorted(v) for g, v in group_split.items() if len(v) > 1}
    sigs = {c.id: similarity.minhash(c.question) for c in rows}
    similar = []
    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            if a.split != b.split and similarity.estimate_jaccard(sigs[a.id], sigs[b.id]) >= SIMILAR_SPLIT:
                similar.append({"a": a.id, "b": b.id, "splits": [a.split, b.split]})
    return {"group_leaks": groups, "similar_across_splits": similar, "leaks": len(groups) + len(similar)}


# ---------------------------------------------------------------- 가져오기 (인용문 → locator)


def locate_quote(s: Session, files: FileStore, pid: str, doc_name: str, quote: str) -> dict[str, Any] | None:
    """문서 이름 + 인용문으로 현재 리비전 정규화 텍스트에서 위치를 찾는다(공백 차이 무시). 못 찾으면 None."""
    doc = s.scalars(
        select(Document).where(Document.project_id == pid, Document.name == doc_name, Document.deleted_at.is_(None))
    ).first()
    if doc is None or not doc.current_revision_id:
        return None
    rev = s.get(DocumentRevision, doc.current_revision_id)
    if rev is None or rev.parse_status != "parsed":
        return None
    text = read_text(files, pid, rev.id)
    words = quote.split()
    if not words:
        return None
    m = re.search(r"\s+".join(re.escape(w) for w in words), text)  # 줄바꿈·공백 차이는 무시하고 원문 위치를 그대로
    if m is None:
        return None
    start, end = m.start(), m.end()
    page = None
    blocks = (
        json.loads(files.get(pid, f"parsed/{rev.id}/blocks.json"))
        if files.exists(pid, f"parsed/{rev.id}/blocks.json")
        else []
    )
    for b in blocks:
        if b["locator"]["char_start"] <= start < b["locator"]["char_end"]:
            page = b.get("page")
            break
    return {"document_id": doc.id, "revision_id": rev.id, "page": page, "char_start": start, "char_end": end}


def record_preview(
    s: Session, pid: str, did: str, rows: list[dict[str, Any]], source_hash: str, source_name: str
) -> None:
    final_test.lock(s)
    d = get_dataset(s, pid, did)
    editable(d)
    if d.split_policy == "official":
        raise DomainError("OFFICIAL_IMMUTABLE", "공식 문항 목록은 변경할 수 없어요", status_code=422)
    d.import_manifest = {
        "status": "preview",
        "source_sha256": source_hash,
        "source_path": f"assessment-originals/{source_hash}",
        "source_name": source_name,
        "rows": rows,
        "count": len(rows),
    }


def import_rows(
    s: Session,
    files: FileStore,
    pid: str,
    did: str,
    rows: list[dict[str, Any]],
    *,
    official_split: str | None = None,
) -> dict[str, Any]:
    """행: {question, answerable?, type?, group?, reference_answer?, gold_quotes?[{doc, quote}]}.
    질문 없는 행은 건너뛰고 수를 보고한다. 찾지 못한 인용문도 보고한다(문항은 근거 없이 draft로)."""
    d = get_dataset(s, pid, did)
    editable(d)
    if official_split is not None:
        final_test.lock(s)
        s.refresh(d)
        editable(d)
        if official_split not in SPLITS:
            raise DomainError("OFFICIAL_SPLIT", "공식 split을 지정하세요", status_code=422)
        if cases_of(s, did) or d.split_policy == "official":
            raise DomainError("OFFICIAL_EMPTY_REQUIRED", "빈 평가셋에서 공식 문항을 가져오세요", status_code=409)
        original = d.import_manifest
        if original and original.get("source_path"):
            data = files.get(pid, original["source_path"])
            if hashlib.sha256(data).hexdigest() != original.get("source_sha256"):
                raise DomainError("OFFICIAL_SOURCE_CHANGED", "원본 파일 해시가 달라요", status_code=422)
        if original and original.get("status") == "preview" and rows != original.get("rows"):
            raise DomainError(
                "OFFICIAL_SOURCE_CHANGED", "원본 변환 결과와 달라요. 원본부터 다시 가져오세요", status_code=422
            )
        d.import_manifest = {
            **(original or {}),
            "status": "accepted",
            "rows": [dict(r) for r in rows],
            "count": len(rows),
            "default_split": official_split,
        }
        ids = [str(r.get("external_id") or f"row-{i}") for i, r in enumerate(rows, 1)]
        if not rows or len(ids) != len(set(ids)) or any(not r.get("question") for r in rows):
            raise DomainError("OFFICIAL_INVALID", "공식 문항의 중복 ID 또는 빈 질문을 확인하세요", status_code=422)
        d.split_policy = "official"
        for r, external_id in zip(rows, ids, strict=True):
            r["external_id"] = external_id
            r["source_split"] = r.get("source_split") or official_split
            if r["source_split"] not in SPLITS:
                raise DomainError("OFFICIAL_SPLIT", "원본 split을 확인하세요", status_code=422)
    elif d.split_policy == "official":
        raise DomainError("OFFICIAL_IMMUTABLE", "공식 문항 목록은 변경할 수 없어요", status_code=422)
    else:
        d.import_manifest = None
    added, missing_q, unresolved = 0, 0, []
    for i, r in enumerate(rows, 1):
        q = str(r.get("question") or "").strip()
        if not q:
            missing_q += 1
            continue
        try:
            answerable = answerable_of(r.get("answerable", True))
        except ValueError as exc:
            raise DomainError(
                "VALIDATION_ERROR", f"{i}번째 문항의 answerable은 true 또는 false로 적어 주세요", status_code=422
            ) from exc
        c = add_case(
            s,
            pid,
            did,
            {
                "question": q,
                "answerable": answerable,
                "qtype": r.get("type"),
                "group_id": r.get("group") or r.get("group_id"),
                "reference_answer": r.get("reference_answer"),
                "external_id": r.get("external_id"),
                "source_split": r.get("source_split"),
            },
            origin="imported",
        )
        for gq in r.get("gold_quotes") or []:
            loc = locate_quote(s, files, pid, str(gq.get("doc", "")), str(gq.get("quote", "")))
            if loc is None:
                unresolved.append({"row": i, "doc": gq.get("doc"), "quote": str(gq.get("quote", ""))[:60]})
            elif c.answerable:
                add_gold(s, pid, c.id, loc)
        added += 1
    return {"added": added, "missing_question_rows": missing_q, "unresolved_quotes": unresolved}


# ---------------------------------------------------------------- 자동 질문 생성 (규칙 기반, 검수 필수)


def generate_questions(s: Session, pid: str, did: str, snapshot_id: str | None, count: int) -> dict[str, Any]:
    """스냅샷 청크에서 빈칸형 질문 초안을 만든다. origin=generated · draft라 검수 전에는 split·평가에서 빠진다."""
    d = get_dataset(s, pid, did)
    editable(d)
    if d.split_policy == "official":
        raise DomainError("OFFICIAL_IMMUTABLE", "공식 평가셋은 질문 보완만 할 수 있어요", status_code=422)
    if not 1 <= count <= 200:
        raise DomainError("VALIDATION_ERROR", "생성 개수는 1~200개예요", status_code=422)
    if snapshot_id:
        snap = s.get(Snapshot, snapshot_id)
        if snap is None or snap.project_id != pid:
            raise NotFoundError("스냅샷")
    else:
        snap = s.scalars(select(Snapshot).where(Snapshot.project_id == pid).order_by(Snapshot.seq.desc())).first()
        if snap is None:
            raise DomainError(
                "SNAPSHOT_REQUIRED", "스냅샷이 없어요 — 자료 화면에서 스냅샷을 먼저 만드세요", status_code=422
            )
    names = dict(s.execute(select(Document.id, Document.name).where(Document.project_id == pid)).all())
    rows = s.scalars(
        select(Chunk)
        .where(Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash)
        .order_by(Chunk.document_id, Chunk.seq)
    )
    chunks = [
        qgen.SourceChunk(r.id, r.document_id, r.revision_id, r.page, r.char_start, r.text, names.get(r.document_id, ""))
        for r in rows
    ]
    existing = {c.question for c in cases_of(s, did)}
    drafts = [x for x in qgen.generate(chunks, count + len(existing), seed=d.split_seed) if x.question not in existing]
    added = []
    for x in drafts[:count]:
        c = add_case(
            s, pid, did, {"question": x.question, "qtype": "cloze", "reference_answer": x.answer}, origin="generated"
        )
        gold = {
            "document_id": x.document_id,
            "revision_id": x.revision_id,
            "page": x.page,
            "char_start": x.char_start,
            "char_end": x.char_end,
        }
        add_gold(s, pid, c.id, gold)
        added.append(c.id)
    return {"added": len(added), "case_ids": added, "snapshot_id": snap.id, "method": "rule_cloze_v1"}
