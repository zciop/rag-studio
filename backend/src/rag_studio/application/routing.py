"""라우팅에 쓸 사실을 모으고, 고른 구조를 바로 적용할 수 있는 PipelineSpec으로 바꾼다. 모델을 부르지 않는다."""

from __future__ import annotations

import copy
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..adapters import image_vision
from ..adapters.parsers import ParseError
from ..adapters.redact import PERSONAL, redact
from ..domain.providers import NEBIUS_MODELS
from ..errors import DomainError, NotFoundError
from ..runtime import design_advisor, llm, route
from ..runtime.nodes import validate_spec
from ..storage.files import FileStore
from ..storage.models_data import Chunk, DocumentRevision, RunRow, Snapshot
from . import budget, learning, pipelines, region_recovery, vision_parse

TRANSPORT: httpx.BaseTransport | None = None  # 시험에서 로컬 Ollama 목록을 재현할 때만 바꾼다
SAMPLE_CHUNKS = 1000
ANSWER_TOKENS = 512  # 답변 노드의 기본 출력 한도


class RouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: str | None = None
    question: str | None = Field(default=None, max_length=4000)
    run_id: str | None = Field(
        default=None, max_length=80, description="앞서 보류한 실행. 다음 단계 모델을 정할 때 쓴다"
    )
    purpose: str = Field(default="", max_length=3000)
    task: Literal["auto", "technical", "temporal", "conversation", "complex", "semantic", "general"] = "auto"
    priority: Literal["balanced", "quality", "latency"] = "balanced"
    profile: Literal["unknown", "low", "normal"] = "unknown"


def local_models(s: Session) -> tuple[str, ...] | None:
    """설치된 로컬 생성 모델. Ollama에 닿지 않으면 None(없다는 뜻이 아니다)."""
    try:
        p = budget.provider(s, "ollama")
        budget.gate(s, "", p, "", "", 1, False)
        names = llm.installed_ollama_models(p.base_url, transport=TRANSPORT)
    except (DomainError, llm.LLMError):
        return None
    return tuple(names)


def _high(s: Session, pid: str) -> tuple[str | None, tuple[str, ...]]:
    """고성능 모델과 지금 막는 이유. 호출하지 않고 전송 설정·키·한도·단가만 본다."""
    model = next(m for m in NEBIUS_MODELS if m != NEBIUS_MODELS[0])
    try:
        p = vision_parse.direct_provider(s)
        budget.gate(s, pid, p, model, "", ANSWER_TOKENS, True)
    except (DomainError, ParseError) as exc:
        return model, (exc.code,)
    return model, ()


def traits(s: Session, files: FileStore, pid: str, body: RouteRequest) -> tuple[route.Traits, dict[str, Any]]:
    stats = learning.stats_of(s, pid, body.snapshot_id)
    snap = s.get(Snapshot, stats["snapshot_id"])
    assert snap is not None
    revisions = list(
        s.scalars(
            select(DocumentRevision).where(
                DocumentRevision.project_id == pid, DocumentRevision.id.in_(snap.revision_ids)
            )
        )
    )
    mine = (
        Chunk.project_id == pid,
        Chunk.revision_id.in_(snap.revision_ids),
        Chunk.config_hash == snap.chunk_config_hash,
    )
    sample = "\n".join(
        s.scalars(select(Chunk.text).where(*mine).order_by(Chunk.revision_id, Chunk.seq).limit(SAMPLE_CHUNKS))
    )
    found = redact(sample)[1]
    regions = unchecked = 0
    for r in revisions:
        if r.kind != "pdf":
            continue
        saved = region_recovery.saved_analysis(files, pid, r.sha256)
        if saved is None:
            unchecked += 1
            continue
        done = ((r.parse_options or {}).get(region_recovery.OPTION) or {}).get("regions") or []
        regions += sum(x["need"] == "image" and x["id"] not in done for p in saved["pages"] for x in p["regions"])
    installed = local_models(s)
    high, blockers = _high(s, pid)
    task = design_advisor.classify(body.purpose, body.task)[0]
    return (
        route.Traits(
            documents=stats["documents"],
            chunks=stats["chunks"],
            chars=s.scalar(select(func.sum(func.length(Chunk.text))).where(*mine)),
            spreadsheets=sum(r.kind in ("csv", "xlsx") for r in revisions),
            table_signal=stats["table_signal"],
            references=stats["reference_signal_chunks"],
            image_regions=regions,
            unchecked_pdfs=unchecked,
            dense_ready=stats["dense_ready"] and body.profile != "low",
            vision_ready=image_vision.MODEL in (installed or ()),
            task=task,
            purpose=body.purpose,
            priority=body.priority,
            profile=body.profile,
            local_models=None if installed is None else tuple(m for m in installed if m != image_vision.MODEL),
            high_model=high,
            high_blockers=blockers,
            personal=sum(found.get(k, 0) for k in PERSONAL),
        ),
        stats,
    )


def specs(stats: dict[str, Any], t: route.Traits) -> dict[str, dict[str, Any]]:
    """바로 적용할 수 있는 구조의 구성. 기존 추천 구성에서 노드만 바꾼다."""
    made = {c["id"]: c["spec"] for c in learning.candidates_for(stats, t.profile)["candidates"]}
    out = {"basic": made["fast"], "hybrid": copy.deepcopy(made["balanced"])}
    if t.dense_ready:
        for node in out["hybrid"]["nodes"]:
            if node["type"] == "index.sparse":
                node.update(type="index.dense", params={"embedder": "onnx.e5_small_q8"})
            elif node["type"] == "retrieve.sparse":
                node["type"] = "retrieve.dense"
    for name, kind, extra in (
        ("corrective", "retrieve.corrective", {}),
        ("graph", "retrieve.graph", {"seed_k": 2, "max_depth": 2, "additions": 1}),
    ):
        raw = copy.deepcopy(made["fast"])
        node = next(n for n in raw["nodes"] if n["type"] == "retrieve.bm25")
        node["type"] = kind
        node["params"].update(extra)
        out[name] = raw
    for raw in out.values():
        if validate_spec(pipelines.parse_spec(raw)):
            raise DomainError("SPEC_INVALID", "추천 구성 검증에 실패했어요", status_code=500)
    return out


def _held(s: Session, pid: str, run_id: str | None) -> bool:
    if not run_id:
        return False
    row = s.get(RunRow, run_id)
    if row is None or row.project_id != pid:
        raise NotFoundError("실행 기록")
    return ((row.payload or {}).get("run") or {}).get("answer_status") == "abstained"


def plan(s: Session, files: FileStore, pid: str, body: RouteRequest) -> dict[str, Any]:
    if body.question is not None:
        body.question = body.question.strip() or None
    held = _held(s, pid, body.run_id)
    t, stats = traits(s, files, pid, body)
    out = route.decide(t, body.question, held)
    ready = specs(stats, t)
    for row in out["architectures"]:
        row["spec"] = ready.get(row["id"]) if row["status"] == "ready" else None
    return out | {
        "snapshot_id": stats["snapshot_id"],
        "traits": {
            "documents": t.documents,
            "chunks": t.chunks,
            "spreadsheets": t.spreadsheets,
            "references": t.references,
            "image_regions": t.image_regions,
            "unchecked_pdfs": t.unchecked_pdfs,
            "personal": t.personal,
            "task": t.task,
            "priority": t.priority,
        },
    }
