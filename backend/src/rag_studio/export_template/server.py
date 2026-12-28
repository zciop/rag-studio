"""RAG Studio에서 내보낸 독립 실행 RAG 서버(검색).

Studio와 같은 PipelineSpec(spec.json)·같은 rag_runtime 코드(rag_studio/)·같은 색인(index/)을 쓰므로
같은 질문에 같은 검색 순위를 낸다. 실행 방법은 README.md를 보세요.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import (
    answer_evidence,
    answering,
    artifacts,
    engine,
    generate,
    portable_external,
    portable_frameworks,
    portable_llm,
)
from rag_studio.runtime.cross_encoder import CrossEncoder, installed_cross, load_cross
from rag_studio.runtime.dense import Embedder
from rag_studio.runtime.local_host import host_name, local_host
from rag_studio.runtime.nodes import params_of
from rag_studio.runtime.reader_onnx import PolicyReader

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index"


@lru_cache(maxsize=1)
def _load() -> tuple[PipelineSpec, engine.Artifacts, dict[str, Any]]:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    spec = PipelineSpec.model_validate_json((ROOT / "spec.json").read_text(encoding="utf-8"))
    idx = manifest["index"]
    art = artifacts.load(lambda name: (INDEX / name).read_bytes(), idx["models"], idx["offline_hash"])
    return spec, art, manifest


@lru_cache(maxsize=4)
def _embedder(name: str) -> Embedder:
    return artifacts.package_embedder(_load()[1], name)


@lru_cache(maxsize=1)
def _cross(model: str = CrossEncoder.MODEL) -> CrossEncoder:
    _, _, manifest = _load()
    if installed_cross(ROOT / "models", model=model) != manifest.get("cross_model"):
        raise ValueError("Cross-Encoder model does not match export manifest")
    return load_cross(ROOT / "models", model)


@lru_cache(maxsize=1)
def _reader(language: str) -> PolicyReader:
    _, _, manifest = _load()
    return answering.packaged_reader(ROOT / "models", manifest.get("reader_models") or {}, language)


def search(question: str, history: list[str] | None = None) -> list[dict[str, Any]]:
    """질문 → 최종 검색 후보(순위대로). 원문을 포함한 패키지면 청크 글도 돌려준다."""
    spec, art, _ = _load()
    question = question.strip()  # LangChain·LangGraph 연결은 HTTP 검사를 거치지 않고 여기로 온다
    cands, _stages, _notes = engine.run_online(spec, art, question, _embedder, history=history, cross_encoder=_cross)
    out = []
    for c in cands:
        rec = art.corpus.get(c.chunk_id)
        item: dict[str, Any] = {
            "rank": c.rank,
            "chunk_id": c.chunk_id,
            "score": c.score,
            "meta": rec.meta if rec else {},
        }
        if rec and rec.text:
            item["text"] = rec.text
        out.append(item)
    return out


def langchain_retriever() -> Any:
    return portable_frameworks.as_langchain(search)


def langgraph_search() -> Any:
    return portable_frameworks.as_langgraph(search)


app = FastAPI(title="RAG Studio 내보내기 — 검색 서버")


@app.middleware("http")
async def this_pc_only(request: Request, call_next: Any) -> Any:
    """로그인이 없는 서버라 이 PC의 주소로 온 요청만 받는다. 다른 이름은 RS_EXPORT_ALLOWED_HOSTS에 직접 적는다."""
    names = os.environ.get("RS_EXPORT_ALLOWED_HOSTS", "").split(",")
    allowed = {name for h in names if (name := host_name(h.strip()))}  # 포트까지 적어도 이름으로 견준다
    if not local_host(request, allowed):
        return JSONResponse({"detail": "Host not allowed"}, status_code=403)
    return await call_next(request)


# Studio처럼 앞뒤 공백을 뺀다. 남겨 두면 의미 검색의 순위가 Studio와 달라진다.
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Query(BaseModel):
    question: Text
    history: list[Text] = Field(default_factory=list, max_length=5)
    confirm_paid: bool = False
    include_citation_details: bool = False  # true면 인용 번호·원문 위치를 함께 준다(기본 응답 형식은 그대로)


@app.get("/health")
def health() -> dict[str, Any]:
    spec, art, manifest = _load()
    return {
        "ok": True,
        "config_hash": manifest["spec"]["config_hash"],
        "chunks": len(art.corpus),
        "answer_capability": manifest.get("answer_capability", "none"),
    }


@app.post("/query")
def query(q: Query) -> dict[str, Any]:
    return {"question": q.question, "candidates": search(q.question, q.history)}


@app.post("/answer")
def answer(q: Query, owner: Annotated[str | None, Header(alias="X-Export-Owner")] = None) -> dict[str, Any]:
    spec, art, manifest = _load()
    capability = manifest.get("answer_capability")
    if capability not in ("extractive", "local_llm", "external_llm") or manifest.get("data_policy") != "include_text":
        raise HTTPException(status_code=409, detail="Answer requires an explicitly consented text export")
    if capability == "external_llm" and not portable_external.authorized(owner, q.confirm_paid):
        raise HTTPException(status_code=403, detail="Explicit owner approval is required")
    kind = "answer.llm" if capability in ("local_llm", "external_llm") else "answer.extractive"
    node = next((n for n in spec.nodes if n.type == kind and n.id in spec.lanes.online), None)
    if node is None:
        raise HTTPException(status_code=409, detail="Extractive answer node unavailable")
    cands, _, notes = engine.run_online(spec, art, q.question, _embedder, history=q.history, cross_encoder=_cross)
    p: Any = params_of(spec, node.id)
    rewritten = next((n["question"] for n in notes if n["kind"] == "answer_query"), q.question)
    evidence = answer_evidence.collect(cands, art, notes, p.evidence_k)
    if capability == "external_llm":
        config = manifest.get("external_config")
        if not isinstance(config, dict):
            raise HTTPException(status_code=409, detail="External configuration unavailable")
        result = answering.portable(
            rewritten,
            evidence,
            p,
            _reader,
            lambda: portable_external.answer(rewritten, evidence, p, config, owner, q.confirm_paid),
            art=art,
        )
        if result.status == "error":
            raise HTTPException(status_code=503, detail=(result.error or {}).get("code", "EXTERNAL_MODEL_FAILED"))
    elif capability == "local_llm":
        result = answering.portable(
            rewritten, evidence, p, _reader, lambda: portable_llm.answer(rewritten, evidence, p), art=art
        )
        if result.status == "error":
            raise HTTPException(status_code=503, detail=(result.error or {}).get("code", "LOCAL_MODEL_FAILED"))
    else:
        result = answering.portable(rewritten, evidence, p, _reader, art=art, pull=not engine.filtered(spec))
    if generate.verify_citations(result.citations, [item.chunk_id for item in evidence]):
        raise HTTPException(status_code=500, detail="Invalid citation")
    out: dict[str, Any] = {
        "answer": result.answer,
        "answer_status": result.status,
        "citations": result.citations,
    }
    if q.include_citation_details:
        out["citation_details"] = answer_evidence.citation_details(result, evidence, art)
    if capability == "external_llm":
        out["usage"] = result.notes.get("usage")
    return out
