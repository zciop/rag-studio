"""/api/v1/projects/{pid}/datasets · cases (P10·P11)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from importlib import resources
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..adapters import parsers
from ..application import ai_questions, auto_evaluation, semantic_scan
from ..application import datasets as svc
from ..application.projects import get_project
from ..errors import DomainError
from ..runtime import question_import, question_profiles
from ..storage.files import FileStore
from .deps import JsonBody, db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["datasets"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


def _fs(fs: FileStore | None) -> FileStore:
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return fs


@router.get("/projects/{pid}/datasets")
def list_datasets(pid: str, s: DB) -> dict[str, Any]:
    return {"data": svc.list_datasets(s, pid)}


@router.post("/projects/{pid}/datasets", status_code=201)
def create_dataset(pid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    d = svc.create_dataset(s, pid, str(body.get("name", "")), int(body.get("seed", 42)))
    return {"data": svc.dataset_out(s, d)}


@router.get("/projects/{pid}/datasets/{did}")
def get_dataset(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": svc.dataset_out(s, svc.get_dataset(s, pid, did))}


class AutoQuestionsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(default=auto_evaluation.DEFAULT_COUNT, ge=1, le=auto_evaluation.MAX_COUNT)
    snapshot_id: str | None = None


@router.post("/projects/{pid}/auto-evaluation", status_code=202)
def auto_questions(pid: str, s: DB, body: AutoQuestionsInput) -> dict[str, Any]:
    """자료에 맞는 문항 초안을 만든다. 진행 중이면 같은 작업을 돌려준다. 외부 호출 0회."""
    return {"data": {"job_id": auto_evaluation.start(s, pid, body.count, body.snapshot_id).id}}


@router.get("/projects/{pid}/datasets/{did}/readiness")
def readiness(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": auto_evaluation.readiness(s, pid, did)}


@router.get("/projects/{pid}/datasets/{did}/coverage-plan")
def coverage_plan(pid: str, did: str, s: DB, profile: str = "general", target: int = 30) -> dict[str, Any]:
    dataset = svc.get_dataset(s, pid, did)
    rows = [
        {"qtype": c.qtype, "split": c.split, "source_split": c.source_split, "review_status": c.review_status}
        for c in svc.cases_of(s, did)
    ]
    try:
        report = question_profiles.coverage_plan(profile, target, rows)
    except ValueError as exc:
        raise DomainError("COVERAGE_INVALID", str(exc), status_code=422) from exc
    return {"data": {**report, "can_generate": not dataset.frozen and dataset.split_policy != "official"}}


@router.get("/projects/{pid}/datasets/{did}/cases")
def list_cases(pid: str, did: str, s: DB, status: str | None = None, split: str | None = None) -> dict[str, Any]:
    svc.get_dataset(s, pid, did)
    rows = [
        c for c in svc.cases_of(s, did) if (not status or c.review_status == status) and (not split or c.split == split)
    ]
    return {"data": [svc.case_out(c) for c in rows]}


@router.post("/projects/{pid}/datasets/{did}/cases", status_code=201)
def add_case(pid: str, did: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.case_out(svc.add_case(s, pid, did, body))}


@router.get("/projects/{pid}/cases/{cid}")
def get_case(pid: str, cid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.case_out(svc.get_case(s, pid, cid))}


@router.patch("/projects/{pid}/cases/{cid}")
def patch_case(pid: str, cid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.case_out(svc.update_case(s, pid, cid, body))}


@router.post("/projects/{pid}/cases/{cid}/gold-locators", status_code=201)
def add_gold(pid: str, cid: str, s: DB, body: JsonBody) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.case_out(svc.add_gold(s, pid, cid, body))}


@router.delete("/projects/{pid}/cases/{cid}/gold-locators/{index}")
def remove_gold(pid: str, cid: str, index: int, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.case_out(svc.remove_gold(s, pid, cid, index))}


@router.get("/projects/{pid}/cases/{cid}/mapping")
def mapping(pid: str, cid: str, snapshot_id: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": svc.gold_mapping(s, pid, cid, snapshot_id)}


def _rows_from(body: dict[str, Any]) -> list[dict[str, Any]]:
    if "rows" in body:
        return list(body["rows"])
    fmt, text = body.get("format"), str(body.get("text", ""))
    if fmt == "jsonl":
        out = []
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as e:
                    raise DomainError("IMPORT_INVALID", f"{n}행이 JSON이 아니에요", status_code=422) from e
        return out
    if fmt == "csv":
        out = []
        for r in csv.DictReader(io.StringIO(text)):
            row: dict[str, Any] = {
                "question": r.get("question"),
                "type": r.get("type") or None,
                "group": r.get("group") or None,
                "reference_answer": r.get("reference_answer") or None,
                "answerable": r.get("answerable") or "true",
            }
            if r.get("gold_doc") and r.get("gold_quote"):
                row["gold_quotes"] = [{"doc": r["gold_doc"], "quote": r["gold_quote"]}]
            out.append(row)
        return out
    raise DomainError("VALIDATION_ERROR", "rows 또는 format(jsonl|csv)+text를 보내세요", status_code=422)


@router.post("/projects/{pid}/datasets/{did}:import")
def import_rows(pid: str, did: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.import_rows(s, _fs(fs), pid, did, _rows_from(body))}


@router.post("/projects/{pid}/datasets/{did}:import-sample")
def import_sample(pid: str, did: str, s: DB, fs: FS) -> dict[str, Any]:
    """샘플 프로젝트용: 앱에 들어 있는 가상 규정 평가 질문 20개를 가져온다(인용문 → 원문 위치)."""
    data = json.loads(resources.files("rag_studio.samples").joinpath("questions.json").read_text(encoding="utf-8"))
    rows = [
        {"question": q["question"], "answerable": q["answerable"], "type": q["type"], "gold_quotes": q["gold_quotes"]}
        for q in data["questions"]
    ]
    return {"data": svc.import_rows(s, _fs(fs), pid, did, rows)}


@router.post("/projects/{pid}/datasets/{did}:bulk-review-preview")
def bulk_review_preview(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": svc.bulk_review_preview(s, pid, did)}


@router.post("/projects/{pid}/datasets/{did}:bulk-review")
def bulk_review(pid: str, did: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": svc.bulk_review(s, pid, did, str(body.get("token", "")), body.get("confirmed") is True)}


@router.post("/projects/{pid}/datasets/{did}:split")
def split(pid: str, did: str, s: DB) -> dict[str, Any]:
    d = svc.get_dataset(s, pid, did)
    svc.editable(d)
    return {"data": svc.assign_splits(s, d)}


@router.get("/projects/{pid}/datasets/{did}/leaks")
def leaks(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": svc.leak_report(s, pid, did)}


@router.post("/projects/{pid}/datasets/{did}:freeze")
def freeze(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": svc.freeze(s, pid, did)}


@router.post("/projects/{pid}/datasets/{did}:generate")
def generate(pid: str, did: str, s: DB, body: JsonBody) -> dict[str, Any]:
    """규칙 기반 빈칸형 질문 초안 생성(LLM 없음). 만든 문항은 draft — 검수해야 평가에 들어간다."""
    return {"data": svc.generate_questions(s, pid, did, body.get("snapshot_id"), int(body.get("count", 10)))}


@router.post("/projects/{pid}/datasets/{did}:import-questions")
def import_questions(pid: str, did: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    original = str(body.get("text", ""))
    rows = question_import.convert(original, str(body.get("format", "text")))
    if body.get("preview") is True:
        digest = hashlib.sha256(original.encode()).hexdigest()
        _fs(fs).put(pid, f"assessment-originals/{digest}", original.encode())
        svc.record_preview(s, pid, did, rows, digest, "붙여넣기")
        return {"data": {"rows": rows}}
    return {"data": svc.import_rows(s, _fs(fs), pid, did, rows, official_split=body.get("official_split"))}


@router.post("/projects/{pid}/datasets/{did}:import-question-file")
def import_question_file(
    pid: str, did: str, s: DB, fs: FS, file: Annotated[UploadFile, File()], preview: bool = False
) -> dict[str, Any]:
    svc.editable(svc.get_dataset(s, pid, did))
    data = file.file.read(5_000_001)
    if len(data) > 5_000_000:
        raise DomainError("FILE_TOO_LARGE", "질문 파일은 5MB까지 지원해요", status_code=413)
    name = file.filename or ""
    ext = name.rsplit(".", 1)[-1].lower()
    try:
        if ext in ("jsonl", "csv", "json"):
            text, fmt = parsers.decode_text(data), ext
        else:
            parsed = parsers.parse(parsers.detect_kind(name, data), data)
            if parsed.needs_ocr_pages:
                raise DomainError(
                    "OCR_REQUIRED", "OCR이 필요한 페이지가 있어요. 텍스트 변환 후 가져오세요", status_code=422
                )
            text, fmt = parsed.text, "text"
    except parsers.ParseError as exc:
        raise DomainError(exc.code, exc.message, status_code=422) from exc
    # 문서의 줄을 그대로 초안으로 변환한다. 제목·줄바꿈은 사람이 확인한다.
    rows = question_import.convert(text, fmt)
    if preview:
        digest = hashlib.sha256(data).hexdigest()
        _fs(fs).put(pid, f"assessment-originals/{digest}", data)
        svc.record_preview(s, pid, did, rows, digest, name[:255])
        return {"data": {"rows": rows}}
    return {"data": svc.import_rows(s, _fs(fs), pid, did, rows)}


@router.post("/projects/{pid}/datasets/{did}:commit-questions")
def commit_questions(pid: str, did: str, s: DB, fs: FS, body: JsonBody) -> dict[str, Any]:
    rows = question_import.convert(json.dumps(body.get("rows", []), ensure_ascii=False), "json")
    return {"data": svc.import_rows(s, _fs(fs), pid, did, rows, official_split=body.get("official_split"))}


@router.post("/projects/{pid}/datasets/{did}:generate-ai-preflight")
def generate_ai_preflight(pid: str, did: str, s: DB, body: ai_questions.GenerateInput) -> dict[str, Any]:
    return {"data": ai_questions.preflight(s, pid, did, body)}


@router.post("/projects/{pid}/datasets/{did}:generate-ai")
def generate_ai(pid: str, did: str, s: DB, fs: FS, body: ai_questions.GenerateInput) -> dict[str, Any]:
    return {"data": ai_questions.generate(s, _fs(fs), pid, did, body)}


@router.post("/projects/{pid}/datasets/{did}:generate-ai-batch", status_code=202)
def generate_ai_batch(pid: str, did: str, s: DB, body: ai_questions.BatchInput) -> dict[str, Any]:
    return {"data": {"job_id": ai_questions.submit_batch(s, pid, did, body).id}}


@router.post("/projects/{pid}/datasets/{did}:recover-ai")
def recover_ai(pid: str, did: str, s: DB, body: JsonBody) -> dict[str, Any]:
    return {"data": ai_questions.recover(s, pid, did, body.get("confirmed") is True)}


@router.get("/projects/{pid}/datasets/{did}/semantic-scan")
def semantic_scan_status(pid: str, did: str, s: DB) -> dict[str, Any]:
    return {"data": semantic_scan.status(s, pid, did)}


@router.post("/projects/{pid}/datasets/{did}/semantic-scan", status_code=202)
def semantic_scan_submit(pid: str, did: str, s: DB, body: JsonBody) -> dict[str, Any]:
    try:
        threshold = float(body.get("threshold", 0.9))
    except (TypeError, ValueError) as exc:
        raise DomainError("VALIDATION_ERROR", "유사도 기준을 숫자로 입력하세요", status_code=422) from exc
    return {"data": {"job_id": semantic_scan.submit(s, pid, did, threshold).id}}
