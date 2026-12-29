"""STEP 09 통합 API: 최적화(P16), 외부 RAG(P17)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..application import external_evaluation as ext
from ..application import official_scorer
from ..application import optimization as opt
from ..application.projects import get_project
from ..domain.step09 import (
    ApprovalInput,
    ConnectionInput,
    ExternalEvaluationInput,
    ImportInput,
    OfficialScorerInput,
    OptimizationInput,
    TestConnectionInput,
)
from ..storage.files import FileStore
from ..storage.models_data import ExternalConnection, OptimizationRow
from .deps import db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["optimization", "external-rag"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


@router.post("/projects/{pid}/optimizations:preview")
def preview(pid: str, s: DB, body: OptimizationInput) -> dict[str, Any]:
    return {"data": opt.preview(s, pid, body)}


@router.post("/projects/{pid}/optimizations", status_code=202)
def optimize(pid: str, s: DB, body: OptimizationInput) -> dict[str, Any]:
    return {"data": opt.summary(s, opt.submit(s, pid, body))}


@router.get("/projects/{pid}/optimizations")
def optimizations(pid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    rows = s.scalars(
        select(OptimizationRow).where(OptimizationRow.project_id == pid).order_by(OptimizationRow.created_at.desc())
    )
    return {"data": [opt.summary(s, row) for row in rows]}


@router.get("/projects/{pid}/optimizations/{oid}")
def optimization(pid: str, oid: str, s: DB) -> dict[str, Any]:
    return {"data": opt.summary(s, opt.get(s, pid, oid))}


@router.post("/projects/{pid}/optimizations/{oid}:apply")
def apply(pid: str, oid: str, s: DB, body: ApprovalInput) -> dict[str, Any]:
    return {"data": {"version_id": opt.apply(s, pid, oid, body.candidate_id, body.confirm, body.accept).id}}


@router.get("/projects/{pid}/connections")
def connections(pid: str, s: DB) -> dict[str, Any]:
    get_project(s, pid)
    rows = s.scalars(select(ExternalConnection).where(ExternalConnection.project_id == pid))
    return {"data": [ext.out(c) for c in rows]}


@router.post("/projects/{pid}/connections", status_code=201)
def connection(pid: str, s: DB, body: ConnectionInput) -> dict[str, Any]:
    return {"data": ext.out(ext.create(s, pid, body))}


@router.post("/projects/{pid}/connections/{cid}:test")
def connection_test(pid: str, cid: str, s: DB, fs: FS, body: TestConnectionInput) -> dict[str, Any]:
    return {"data": ext.test(s, fs, pid, cid, body)}


@router.post("/projects/{pid}/connections/{cid}:evaluate", status_code=202)
def connection_eval(pid: str, cid: str, s: DB, body: ExternalEvaluationInput) -> dict[str, Any]:
    ev = ext.submit(s, pid, cid, body)
    return {"data": {"evaluation_id": ev.id, "job_id": ev.job_id}}


@router.post("/projects/{pid}/imports", status_code=201)
def import_results(pid: str, s: DB, fs: FS, body: ImportInput) -> dict[str, Any]:
    get_project(s, pid)
    ev = ext.import_jsonl(s, fs, pid, body)
    return {"data": {"evaluation_id": ev.id}}


@router.post("/projects/{pid}/official-scores", status_code=201)
def score(pid: str, s: DB, body: OfficialScorerInput) -> dict[str, Any]:
    return {"data": official_scorer.create(s, pid, body)}


@router.get("/projects/{pid}/official-scores")
def scores(pid: str, s: DB) -> dict[str, Any]:
    return {"data": official_scorer.history(s, pid)}
