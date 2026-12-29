"""P04-W 추천 및 G05 개념 도움말."""

from __future__ import annotations

import hashlib
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters import parsers
from ..application import (
    auto_design,
    budget,
    final_test,
    learning,
    learning_progress,
    pipelines,
    routing,
    semantic_graphs,
    snapshots,
    sources,
)
from ..application.projects import get_project
from ..errors import DomainError
from ..runtime import llm, topic_advisor
from ..runtime import route as route_rules
from ..runtime.assessment_plan import AssessmentInput, build_plan
from ..storage.files import FileStore
from ..storage.models_data import Document, DocumentRevision, IndexRow, PipelineVersion
from .deps import db_session, file_store

router = APIRouter(prefix="/api/v1", tags=["learning"])
DB = Annotated[Session, Depends(db_session, scope="function")]
FS = Annotated[FileStore | None, Depends(file_store)]


class RecommendationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: str | None = None
    profile: Literal["unknown", "low", "normal"] = "unknown"
    purpose: str = Field(default="", max_length=3000)
    task: Literal["auto", "technical", "temporal", "conversation", "complex", "semantic", "general"] = "auto"
    priority: Literal["balanced", "quality", "latency"] = "balanced"
    assessment: AssessmentInput | None = None


class CompareInput(RecommendationInput):
    dataset_id: str
    split: Literal["dev", "train"] = "dev"


class ParameterInput(CompareInput):
    node_id: str
    parameter: str
    etag: int


@router.get("/glossary/{term}:explain")
def glossary_explain(term: str, level: str | None = None) -> dict[str, Any]:
    """수준(beginner·intermediate·expert)에 맞춘 개념 도움말. 수준이 없으면 모두 보인다."""
    return {"data": learning_progress.explain(term, level)}


@router.get("/glossary/{term}")
def glossary(term: str) -> dict[str, Any]:
    return {"data": learning.concept(term)}


@router.get("/projects/{pid}/glossary/{term}:explain")
def project_glossary_explain(pid: str, term: str, s: DB, level: str | None = None) -> dict[str, Any]:
    """복습 문제 결과로 본 수준에 맞춘 개념 도움말. 역할로 수준을 짐작하지 않는다."""
    return {"data": learning_progress.explain_for_project(s, pid, term, level)}


@router.get("/projects/{pid}/learning-progress")
def learning_progress_report(pid: str, s: DB, self_report: str | None = None) -> dict[str, Any]:
    """개념별 진도·숙련(분리), 새 문서 전이, 스스로 말한 수준과 본 수준 비교."""
    return {"data": learning_progress.report(s, pid, self_report)}


@router.get("/projects/{pid}/insights")
def insights(pid: str, s: DB, term: str, evaluation_id: str | None = None) -> dict[str, Any]:
    return {"data": learning.insights(s, pid, term, evaluation_id)}


@router.post("/projects/{pid}/assessment:extract")
def extract_assessment(pid: str, s: DB, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    """공고문을 검색 원문에 넣지 않고 사용자 검토용 텍스트로만 반환한다."""
    get_project(s, pid)
    name = sources.safe_name(file.filename or "unnamed")
    data = file.file.read(5_000_001)
    if len(data) > 5_000_000:
        raise DomainError("FILE_TOO_LARGE", "공고문은 5MB까지 지원해요", status_code=413)
    try:
        kind = parsers.detect_kind(name, data)
        parsed = parsers.parse(kind, data)
    except parsers.ParseError as exc:
        raise DomainError(exc.code, exc.message, status_code=422) from exc
    if not parsed.text.strip():
        raise DomainError("ASSESSMENT_EMPTY", "텍스트를 추출하지 못했어요. OCR 후 텍스트를 입력하세요", status_code=422)
    return {
        "data": {
            "name": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "text": parsed.text[:24000],
            "truncated": len(parsed.text) > 24000,
            "needs_ocr_pages": parsed.needs_ocr_pages,
        }
    }


@router.get("/projects/{pid}/source-ideas")
def source_ideas(pid: str, s: DB, fs: FS, snapshot_id: str | None = None) -> dict[str, Any]:
    get_project(s, pid)
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    docs = sources.list_documents(s, pid)
    if snapshot_id is not None:
        snap = snapshots.get_snapshot(s, pid, snapshot_id)
        rows = s.execute(
            select(Document, DocumentRevision)
            .join(DocumentRevision, DocumentRevision.document_id == Document.id)
            .where(Document.project_id == pid, DocumentRevision.project_id == pid)
            .where(DocumentRevision.id.in_(snap.revision_ids))
            .order_by(Document.created_at, Document.id, DocumentRevision.seq)
        ).all()
        ready = [{"id": doc.id, "name": doc.name, "current_revision": sources.revision_out(rev)} for doc, rev in rows]
        excluded = len(snap.excluded)
    else:
        ready = [d for d in docs if d["status"] == "parsed" and d["current_revision"]]
        excluded = len(docs) - len(ready)
    sampled = []
    sampled_revisions: set[str] = set()
    total_chars = sum(d["current_revision"]["char_count"] or 0 for d in ready)
    for doc in ready:
        if len(sampled_revisions) >= 60:
            break
        rev = doc["current_revision"]
        if rev["char_count"] is None or rev["char_count"] > 1_000_000:
            continue
        text = sources.read_text(fs, pid, rev["id"])
        width = 4000
        offsets = [0] if len(text) <= width * 3 else [0, (len(text) - width) // 2, len(text) - width]
        if len(text) <= width * 3:
            width = len(text)
        for offset in offsets:
            part = text[offset : offset + width]
            if part.strip():
                sampled.append(
                    {
                        "document_id": doc["id"],
                        "revision_id": rev["id"],
                        "name": doc["name"],
                        "text": part,
                        "offset": offset,
                    }
                )
                sampled_revisions.add(rev["id"])
    return {
        "data": {
            "ideas": topic_advisor.suggest(sampled),
            "snapshot_id": snapshot_id,
            "ready_documents": len({d["id"] for d in ready}),
            "ready_revisions": len(ready),
            "sampled_documents": len({d["document_id"] for d in sampled}),
            "sampled_revisions": len(sampled_revisions),
            "sampled_chars": sum(len(d["text"]) for d in sampled),
            "total_chars": total_chars,
            "table_documents": len({d["id"] for d in ready if d["current_revision"]["kind"] in ("csv", "xlsx")}),
            "unready_documents": excluded,
            "external_calls": 0,
            "method": "local_keyword_sample_v2",
        }
    }


@router.get("/projects/{pid}/rag-brief")
def get_brief(pid: str, s: DB) -> dict[str, Any]:
    p = get_project(s, pid)
    return {"data": (p.settings or {}).get("rag_brief")}


@router.put("/projects/{pid}/rag-brief")
def save_brief(pid: str, s: DB, body: RecommendationInput) -> dict[str, Any]:
    p = get_project(s, pid)
    brief = body.model_dump(mode="json", exclude={"snapshot_id", "profile"})
    p.settings = {**(p.settings or {}), "rag_brief": brief}
    return {"data": brief}


@router.post("/projects/{pid}/assessment:plan")
def assessment_plan(pid: str, s: DB, body: AssessmentInput) -> dict[str, Any]:
    get_project(s, pid)
    return {"data": build_plan(body)}


def _design_purpose(body: RecommendationInput) -> str:
    # 공식 기준은 설계 신호로만 사용하며 공식 점수/준수 여부는 확정하지 않는다.
    criteria = body.assessment.official_criteria if body.assessment else ""
    return "\n".join(part for part in (body.purpose, criteria) if part)


@router.post("/projects/{pid}/recommendations")
def recommendations(pid: str, s: DB, body: RecommendationInput) -> dict[str, Any]:
    rec = learning.recommend(
        s,
        pid,
        body.snapshot_id,
        body.profile,
        _design_purpose(body),
        body.task,
        body.priority,
        k=body.assessment.k if body.assessment else 5,
    )
    if body.assessment is not None:
        rec["assessment"] = build_plan(body.assessment)
    return {"data": rec}


class NeedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=4000)


@router.post("/projects/{pid}/routing:need")
def route_need(pid: str, s: DB, body: NeedInput) -> dict[str, Any]:
    """질문 하나에 자료 검색이 필요한지만 빠르게 본다. 확실하지 않으면 필요하다고 답한다."""
    get_project(s, pid)
    return {"data": {"rag": route_rules.need(route_rules.Traits(), body.question)}}


@router.post("/projects/{pid}/routing")
def route(pid: str, s: DB, fs: FS, body: routing.RouteRequest) -> dict[str, Any]:
    """RAG가 필요한지, 어떤 구조와 어떤 급의 모델이 맞는지와 그 이유. 모델을 부르지 않는다."""
    get_project(s, pid)
    if fs is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", status_code=503)
    return {"data": routing.plan(s, fs, pid, body)}


class AutoDesignInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: str = Field(default="", max_length=2000)
    task: Literal["auto", "technical", "temporal", "conversation", "complex", "semantic", "general"] = "auto"
    priority: Literal["balanced", "quality", "latency"] = "balanced"


@router.get("/projects/{pid}/auto-design")
def auto_design_view(pid: str, s: DB) -> dict[str, Any]:
    """실행 조건과 가장 최근 자동 구성의 진행·결과."""
    return {"data": {"estimate": auto_design.estimate(s, pid), "run": auto_design.view(s, pid)}}


@router.post("/projects/{pid}/auto-design", status_code=202)
def auto_design_start(pid: str, s: DB, body: AutoDesignInput) -> dict[str, Any]:
    """자료 준비부터 후보 비교·첫 구성까지. 진행 중이면 같은 작업을 돌려준다. 외부 호출 0회."""
    return {"data": {"job_id": auto_design.start(s, pid, body.model_dump()).id}}


class FirstBuildInput(RecommendationInput):
    candidate_id: Literal["fast", "balanced", "quality"]
    phase: Literal["prepare", "finish"] = "prepare"
    ollama_model: str | None = Field(default=None, min_length=1, max_length=200)
    recover_missing_citation: bool = False


@router.post("/projects/{pid}/first-build")
def first_build(pid: str, s: DB, body: FirstBuildInput) -> dict[str, Any]:
    """First local RAG only. Existing drafts or versions are never replaced by this shortcut."""
    snapshot_id = body.snapshot_id
    if not snapshot_id:
        raise DomainError("SNAPSHOT_REQUIRED", "검색할 자료를 먼저 준비하세요", status_code=422)
    final_test.lock(s)
    p = pipelines.get_pipeline(s, pid)
    existing = s.scalar(select(PipelineVersion.id).where(PipelineVersion.pipeline_id == p.id).limit(1))
    if p.active_version_id or p.draft_etag != 1 or existing:
        raise DomainError(
            "FIRST_BUILD_EXISTS", "이미 만든 구성이 있어요. Builder에서 이어서 변경하세요.", status_code=409
        )
    rec = learning.recommend(
        s,
        pid,
        snapshot_id,
        body.profile,
        _design_purpose(body),
        body.task,
        body.priority,
        k=body.assessment.k if body.assessment else 5,
    )
    raw = next(item["spec"] for item in rec["candidates"] if item["id"] == body.candidate_id)
    sink = raw["lanes"]["online"][-1]
    question_node = next((n["id"] for n in raw["nodes"] if n["type"] == "query.input"), "q")
    answer_node: dict[str, Any] = {"id": "first_answer", "type": "answer.extractive", "params": {}}
    if body.recover_missing_citation and body.ollama_model is None:
        raise DomainError("LOCAL_PROVIDER_REQUIRED", "로컬 모델을 선택해야 재시도할 수 있어요", status_code=422)
    if body.ollama_model is not None:
        model = body.ollama_model.strip()
        if not model:
            raise DomainError("MODEL_REQUIRED", "설치된 로컬 모델 이름을 입력하세요", status_code=422)
        provider = budget.provider(s, "ollama")
        if provider.paid:
            raise DomainError("LOCAL_PROVIDER_REQUIRED", "간편 시작은 로컬 Ollama만 지원해요", status_code=403)
        budget.gate(s, pid, provider, model, "", 512, False)
        try:
            installed = llm.installed_ollama_models(provider.base_url)
        except llm.LLMError as exc:
            raise DomainError(exc.code, exc.message, status_code=409, stage="generate") from exc
        if model not in installed:
            alias = model + ":latest"
            if ":" not in model.rsplit("/", 1)[-1] and alias in installed:
                model = alias
            else:
                raise DomainError("OLLAMA_MODEL_NOT_INSTALLED", "설치된 모델 이름을 확인하세요", status_code=422)
        answer_node.update(
            type="answer.llm",
            params={
                "provider_id": "ollama",
                "model": model,
                "prompt_profile": "grounded",
                "recover_missing_citation": body.recover_missing_citation,
            },
        )
    raw["nodes"].append(answer_node)
    raw["edges"] += [[sink, "first_answer"], [question_node, "first_answer"]]
    raw["lanes"]["online"].append("first_answer")
    spec = pipelines.parse_spec(raw)
    ready = pipelines.find_index(s, pid, snapshot_id, spec.config_hash("offline"))
    if body.phase == "prepare":
        if ready is not None:
            return {"data": {"status": "ready", "index_id": ready.id, "job_id": None}}
        building = s.scalar(
            select(IndexRow)
            .where(
                IndexRow.project_id == pid,
                IndexRow.snapshot_id == snapshot_id,
                IndexRow.offline_hash == spec.config_hash("offline"),
                IndexRow.status == "building",
            )
            .limit(1)
        )
        if building is not None:
            return {"data": {"status": "building", "index_id": building.id, "job_id": building.job_id}}
        result = pipelines.request_index(s, pid, raw, snapshot_id)
        return {"data": {"status": "building", **result}}
    if ready is None:
        raise DomainError("INDEX_NOT_READY", "자료 준비가 끝난 후 다시 시도하세요.", status_code=409)
    pipelines.put_draft(s, pid, p.id, raw, p.draft_etag)
    method = "로컬 모델 생성" if body.ollama_model is not None else "로컬 근거 문장 추출"
    version = pipelines.freeze(s, pid, p.id, f"간편 시작 · {method} · 품질 미검증")
    pipelines.activate(s, pid, p.id, version.id, source="first_build")
    return {"data": {"status": "active", "version_id": version.id, "index_id": ready.id}}


@router.post("/projects/{pid}/recommendations:experiment", status_code=202)
def compare_recommendations(pid: str, s: DB, body: CompareInput) -> dict[str, Any]:
    rec = learning.recommend(
        s,
        pid,
        body.snapshot_id,
        body.profile,
        _design_purpose(body),
        body.task,
        body.priority,
        k=body.assessment.k if body.assessment else 5,
    )
    return {
        "data": learning.prepare_experiment(
            s,
            pid,
            body.dataset_id,
            body.split,
            rec["stats"]["snapshot_id"],
            rec["candidates"],
            "추천 구성 비교",
            k=body.assessment.k if body.assessment else 5,
            primary_metric=body.assessment.primary_metric if body.assessment else "ndcg",
        )
    }


@router.post("/projects/{pid}/learning:experiment", status_code=202)
def compare_parameter(pid: str, s: DB, body: ParameterInput) -> dict[str, Any]:
    p = pipelines.get_pipeline(s, pid)
    if p.draft_etag != body.etag:
        raise DomainError("DRAFT_CONFLICT", "초안이 바뀌었어요. 저장한 뒤 다시 시도하세요", status_code=409)
    spec = pipelines.parse_spec(p.draft_spec)
    snap = pipelines.resolve_snapshot(s, pid, spec, body.snapshot_id)
    variants = learning.parameter_variants(p.draft_spec, body.node_id, body.parameter)
    return {
        "data": learning.prepare_experiment(
            s, pid, body.dataset_id, body.split, snap.id, variants, f"설정 비교: {body.parameter}"
        )
    }


@router.post("/projects/{pid}/snapshots/{sid}/semantic-graph")
def build_semantic_graph(pid: str, sid: str, s: DB, fs: FS, body: dict[str, Any]) -> dict[str, Any]:
    return {"data": semantic_graphs.build(s, fs, pid, sid, body)}


@router.get("/projects/{pid}/snapshots/{sid}/semantic-graph")
def read_semantic_graph(pid: str, sid: str, s: DB, fs: FS, query: str | None = None) -> dict[str, Any]:
    return {"data": semantic_graphs.read(s, fs, pid, sid, query)}


@router.post("/projects/{pid}/snapshots/{sid}/semantic-graph:review")
def review_semantic_graph(pid: str, sid: str, s: DB, fs: FS, body: dict[str, Any]) -> dict[str, Any]:
    return {"data": semantic_graphs.review(s, fs, pid, sid, body)}
