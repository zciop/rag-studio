"""RAG Studio에서 내보낸 패키지의 MCP 서버(stdio).

Claude Code · Cursor · Claude Desktop 같은 MCP 클라이언트가 이 패키지의 검색·근거 기반 답변을
도구(tool)로 부를 수 있게 한다. 공식 Python `mcp` SDK(MIT)는 선택 의존성이며, 없으면 설치 방법을
안내하고 끝난다. 기본 실행은 표준 입출력(stdio)만 사용하고 외부 네트워크로 보내지 않으며,
색인·스펙·매니페스트는 읽기만 한다(외부 LLM 유료 호출은 MCP 도구에서 하지 않는다).

실행: uv run --with mcp python mcp_server.py
      (또는 python -m pip install -r requirements-mcp.txt 후 python mcp_server.py)
"""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import answer_evidence, answering, artifacts, engine, generate, portable_llm
from rag_studio.runtime.cross_encoder import CrossEncoder, installed_cross, load_cross
from rag_studio.runtime.dense import Embedder
from rag_studio.runtime.nodes import params_of
from rag_studio.runtime.reader_onnx import PolicyReader

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index"
DEFAULT_TOP_K = 5
MAX_TOP_K = 50
TOOL_NAMES = ("search_knowledge", "answer_question", "package_info")
DENSE_TYPES = frozenset(("retrieve.dense",))
LEXICAL_TYPES = frozenset(("retrieve.bm25", "retrieve.sparse"))
MCP_INSTALL_HINT = (
    "MCP 서버를 시작하려면 공식 mcp 패키지가 필요해요.\n"
    "  uv를 쓰면: uv run --with mcp python mcp_server.py\n"
    "  pip만 쓰면: python -m pip install -r requirements-mcp.txt 후 python mcp_server.py\n"
)


class MissingMcpDependency(RuntimeError):
    """선택 의존성 mcp가 설치되지 않았을 때."""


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


def _citation(chunk_id: str, rec: engine.ChunkRecord | None) -> dict[str, Any]:
    """청크 ID와 문서·리비전·쪽·문자 위치(원문 범위) 인용."""
    meta: dict[str, Any] = rec.meta if rec is not None else {}
    return {
        "chunk_id": chunk_id,
        "document_id": meta.get("document_id"),
        "document": meta.get("document"),
        "revision_id": meta.get("revision_id"),
        "page": meta.get("page"),
        "char_start": meta.get("char_start"),
        "char_end": meta.get("char_end"),
    }


def _clamp_top_k(top_k: Any) -> int:
    try:
        k = int(top_k)
    except (TypeError, ValueError):
        return DEFAULT_TOP_K
    return max(1, min(k, MAX_TOP_K))


def _history(history: Any) -> list[str] | None:
    """HTTP 서버와 같은 한도: 앞선 질문 5개, 하나에 2,000자."""
    turns = [str(h)[:2000] for h in history or [] if str(h).strip()] if isinstance(history, list) else []
    return turns[-5:] or None


def _retrieval_mode(spec: PipelineSpec) -> str:
    types = {n.type for n in spec.nodes if n.id in spec.lanes.online}
    dense = bool(types & DENSE_TYPES)
    lexical = bool(types & LEXICAL_TYPES)
    if dense and lexical:
        return "hybrid"
    if dense:
        return "dense"
    if lexical:
        return "lexical"
    return "other"


def _abstain(q: str, code: str, message: str, capability: str) -> dict[str, Any]:
    return {
        "query": q,
        "answer": None,
        "citations": [],
        "abstained": True,
        "answer_status": "abstained",
        "abstain_code": code,
        "reason": message,
        "answer_capability": capability,
    }


def search_knowledge(query: str, top_k: int = DEFAULT_TOP_K, history: list[str] | None = None) -> dict[str, Any]:
    """검색 파이프라인으로 질문과 가까운 청크를 찾아 순위와 원문 위치 인용을 돌려준다.

    원문을 포함한 패키지면 청크 글(`text`)도 함께 돌려주고, 색인만 있는 패키지면 인용·점수만 돌려준다.
    history는 앞선 질문들이다. 대화 맥락을 쓰는 구성에서만 검색에 반영된다.
    """
    k = _clamp_top_k(top_k)
    q = (query or "").strip()
    if not q:
        return {
            "query": query,
            "top_k": k,
            "count": 0,
            "results": [],
            "error": {"code": "EMPTY_QUERY", "message": "query가 비어 있어요"},
        }
    try:
        spec, art, _ = _load()
        cands, _stages, _notes = engine.run_online(
            spec, art, q, _embedder, history=_history(history), cross_encoder=_cross
        )
    except Exception as exc:  # 도구 경계에서는 오류를 데이터로 돌려준다
        return {
            "query": q,
            "top_k": k,
            "count": 0,
            "results": [],
            "error": {"code": "RETRIEVAL_FAILED", "message": str(exc)[:500]},
        }
    results: list[dict[str, Any]] = []
    for c in cands[:k]:
        rec = art.corpus.get(c.chunk_id)
        item: dict[str, Any] = {
            "rank": c.rank,
            "chunk_id": c.chunk_id,
            "score": c.score,
            "citation": _citation(c.chunk_id, rec),
        }
        if rec is not None and rec.text:
            item["text"] = rec.text
        results.append(item)
    return {"query": q, "top_k": k, "count": len(results), "results": results}


def answer_question(query: str, history: list[str] | None = None) -> dict[str, Any]:
    """내보낸 근거 기반 답변 파이프라인으로 답한다. 반환: answer, citations, abstained.

    근거가 부족하거나 색인만 있는 패키지면 `abstained=true`, `answer=null`, 빈 인용을 돌려준다.
    외부 LLM(유료) 답변은 기본으로 실행하지 않아요.
    """
    q = (query or "").strip()
    if not q:
        return _abstain(q, "EMPTY_QUERY", "query가 비어 있어요", "none")
    try:
        spec, art, manifest = _load()
    except Exception as exc:
        return _abstain(q, "PACKAGE_LOAD_FAILED", str(exc)[:500], "none")
    capability = str(manifest.get("answer_capability") or "none")
    if capability == "external_llm":
        return _abstain(
            q,
            "EXTERNAL_LLM_NOT_RUN",
            "이 패키지는 외부 LLM 답변으로 내보내졌지만 여기서는 유료·외부 호출을 하지 않아요. "
            "외부 답변은 HTTP 서버의 /answer(소유자 인증)로 실행하고, 근거는 검색(search)으로 찾으세요.",
            capability,
        )
    if capability not in ("extractive", "local_llm") or manifest.get("data_policy") != "include_text":
        return _abstain(
            q,
            "NO_GROUNDED_TEXT",
            "색인만 있는 패키지라 근거 문장이 없어 답할 수 없어요. 검색(search)으로 후보와 인용을 찾으세요.",
            capability,
        )
    kind = "answer.llm" if capability == "local_llm" else "answer.extractive"
    node = next((n for n in spec.nodes if n.type == kind and n.id in spec.lanes.online), None)
    if node is None:
        return _abstain(q, "ANSWER_NODE_UNAVAILABLE", "답변 노드를 찾을 수 없어요", capability)
    try:
        cands, _stages, notes = engine.run_online(
            spec, art, q, _embedder, history=_history(history), cross_encoder=_cross
        )
        p: Any = params_of(spec, node.id)
        rewritten = next((n["question"] for n in notes if n["kind"] == "answer_query"), q)
        evidence = answer_evidence.collect(cands, art, notes, p.evidence_k)
        if capability == "local_llm":
            result = answering.portable(
                rewritten, evidence, p, _reader, lambda: portable_llm.answer(rewritten, evidence, p), art=art
            )
        else:
            result = answering.portable(rewritten, evidence, p, _reader, art=art, pull=not engine.filtered(spec))
    except Exception as exc:
        return _abstain(q, "ANSWER_FAILED", str(exc)[:500], capability)
    if result.status == "error":
        err = result.error or {}
        return _abstain(
            q, str(err.get("code") or "ANSWER_ERROR"), str(err.get("message") or "답변 생성에 실패했어요"), capability
        )
    if generate.verify_citations(result.citations, [item.chunk_id for item in evidence]):
        return _abstain(q, "CITATION_INVALID", "검색 근거에 없는 인용이 있어 답을 막았어요", capability)
    answered = result.status == "answered" and bool(result.answer) and bool(result.citations)
    if not answered:
        return {
            **_abstain(
                q,
                "INSUFFICIENT_EVIDENCE",
                str((result.notes or {}).get("reason") or "근거가 충분하지 않아 답하지 않았어요"),
                capability,
            ),
            "answer_status": result.status,
        }
    return {
        "query": q,
        "answer": result.answer,
        "citations": answer_evidence.citation_details(result, evidence, art),
        "abstained": False,
        "answer_status": result.status,
        "abstain_code": None,
        "reason": None,
        "answer_capability": capability,
    }


def package_info() -> dict[str, Any]:
    """파이프라인 구성·매니페스트 해시, 검색 모드, 문서 수를 돌려준다(비밀값·API 키 없음)."""
    try:
        spec, art, manifest = _load()
    except Exception as exc:
        return {"error": {"code": "PACKAGE_LOAD_FAILED", "message": str(exc)[:500]}}
    manifest_bytes = (ROOT / "manifest.json").read_bytes()
    docs = {str(rec.meta["document_id"]) for rec in art.corpus.values() if rec.meta.get("document_id")}
    models = manifest.get("index", {}).get("models", [])
    embedders = [
        {
            "node": m.get("node"),
            "kind": m.get("kind"),
            "model_id": m.get("model_id"),
            "revision": m.get("revision"),
            "dim": m.get("dim"),
        }
        for m in models
        if m.get("kind") == "dense"
    ]
    indexes = [
        {"node": m.get("node"), "kind": m.get("kind")} for m in models if m.get("kind") in ("bm25", "sparse", "graph")
    ]
    return {
        "name": manifest.get("name"),
        "format": manifest.get("format"),
        "config_hash": manifest["spec"]["config_hash"],
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "version_seq": manifest["spec"].get("version_seq"),
        "index_offline_hash": manifest.get("index", {}).get("offline_hash"),
        "retrieval_mode": _retrieval_mode(spec),
        "embedders": embedders,
        "indexes": indexes,
        "online_nodes": [{"id": n.id, "type": n.type} for n in spec.nodes if n.id in spec.lanes.online],
        "answer_capability": manifest.get("answer_capability", "none"),
        "data_policy": manifest.get("data_policy"),
        "document_count": len(docs),
        "chunk_count": len(art.corpus),
        "mcp_tools": list(TOOL_NAMES),
        "transport": "stdio",
        "read_only": True,
        "network_egress": "none_by_default",
    }


def _server_class() -> Any:
    """공식 mcp SDK의 서버 클래스. v2는 MCPServer, v1은 FastMCP다."""
    for module_name, class_name in (("mcp.server.mcpserver", "MCPServer"), ("mcp.server.fastmcp", "FastMCP")):
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError:
            continue
        cls = getattr(module, class_name, None)
        if cls is not None:
            return cls
    raise MissingMcpDependency(MCP_INSTALL_HINT)


def build_server() -> Any:
    """공식 mcp SDK 서버에 세 도구를 등록해 돌려준다(직접 호출 함수는 위의 search_knowledge 등)."""
    server = _server_class()(name="rag-studio-export")

    @server.tool(
        name="search_knowledge",
        description="검색 파이프라인으로 질문과 가까운 청크를 찾아 순위와 문서·리비전·쪽·문자 위치 인용을 돌려줍니다.",
    )
    def _search_knowledge_tool(
        query: str, top_k: int = DEFAULT_TOP_K, history: list[str] | None = None
    ) -> dict[str, Any]:
        return search_knowledge(query, top_k, history)

    @server.tool(
        name="answer_question",
        description=(
            "내보낸 근거 기반 답변 파이프라인으로 답합니다. answer, citations, abstained를 돌려주며 "
            "근거가 부족하면 abstained=true, answer=null입니다."
        ),
    )
    def _answer_question_tool(query: str, history: list[str] | None = None) -> dict[str, Any]:
        return answer_question(query, history)

    @server.tool(
        name="package_info",
        description="파이프라인 구성 해시·매니페스트 해시, 검색 모드, 문서 수를 돌려줍니다(비밀값 없음).",
    )
    def _package_info_tool() -> dict[str, Any]:
        return package_info()

    return server


def main() -> int:
    try:
        server = build_server()
    except MissingMcpDependency:
        print(MCP_INSTALL_HINT, file=sys.stderr)
        return 1
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
