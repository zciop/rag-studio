"""내보내기(P19, Export): 평가된 구성을 RAG Studio 없이 실행되는 폴더로 만든다.

패키지 = 같은 PipelineSpec(spec.json) + 같은 rag_runtime 코드(rag_studio/runtime, domain/schemas) + 같은 색인(index/)
+ 독립 실행 서버(server.py) + README·pyproject·requirements·Dockerfile + manifest(파일 해시·라이선스·모델) +
fixtures/expected.json(Studio에서 같은 질문으로 낸 검색 순위 — 독립 실행 검증의 기준).

데이터 정책: 기본은 '색인만'(청크 글·원본 문서 제외).
청크 글이 필요한 노드(재순위·부모 확장)는 '원문 포함' 동의가 있어야 한다.
원본 문서 파일은 어떤 정책에서도 넣지 않는다. API 키는 넣지 않는다(환경 변수 이름만).
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import io
import json
import platform
import re
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import __version__, secret_patterns
from ..domain.schemas import PipelineSpec
from ..errors import DomainError, NotFoundError
from ..runtime import answer_evidence, answering, artifacts, engine, portable_external, portable_llm
from ..runtime.cross_encoder import cross_model_of, cross_models_of
from ..runtime.generate import ANSWER_RULES_VERSION
from ..runtime.nodes import params_of
from ..storage.files import FileStore, LocalFileStore
from ..storage.models_data import (
    Chunk,
    Document,
    DocumentRevision,
    EvalCaseRow,
    ExportRow,
    IndexRow,
    PipelineVersion,
    Snapshot,
)
from . import adoption, budget, export_plugin, export_readme, final_test, jobs, pipelines, skill_generator, snapshots
from .projects import get_project

PKG_ROOT = Path(__file__).resolve().parents[1]  # backend/src/rag_studio
TEMPLATE = PKG_ROOT / "export_template"
RUNTIME_FILES = sorted(p.name for p in (PKG_ROOT / "runtime").glob("*.py"))
NEEDS_TEXT = ("rerank.", "expand.parent", "retrieve.multihop", "retrieve.graph")
BASE_DEPS = ("fastapi", "uvicorn", "pydantic", "numpy", "httpx")
KIWI_DEPS = ("kiwipiepy", "kiwipiepy_model")
MULTILINGUAL_DEPS = (*KIWI_DEPS, "snowballstemmer")
ONNX_DEPS = ("onnxruntime", "tokenizers", "huggingface_hub")
MODEL_INFO = {
    "hash": {"license": "자체 코드(해시 임베딩)", "download": False},
    "onnx.bge_m3_q8": {"license": "MIT (BAAI/bge-m3)", "download": True},
    "onnx.e5_small_q8": {"license": "MIT (intfloat/multilingual-e5-small)", "download": True},
}
FIXTURE_LIMIT = 10
POLICIES = ("index_only", "include_text")
# '원문 제외' 패키지의 청크 메타. 여기 없는 키는 넣지 않는다 — 새 메타가 생겨도 원문이 따라 나가지 않게 한다.
INDEX_ONLY_META = frozenset(
    {"document_id", "document", "page", "revision_id", "seq", "char_start", "char_end", "machine_read"}
)
FORMAT = "rag-studio-export/1"
PYTHON = ">=3.12"
# 이 PC 사용자의 폴더 경로. 패키지를 받는 사람에게 이름이 드러난다.
HOME_PATH = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"']+|(?<![\w.])/(?:home|Users)/[^/\s\"']+")
CODE_FILES = ("server.py", "rag.py", "mcp_server.py", "prepare_models.py")
MCP_DEPENDENCY = "mcp>=1.30,<3"
MCP_TOOLS = ("search_knowledge", "answer_question", "package_info")


def slug(name: str) -> str:
    s = re.sub(r"[^0-9A-Za-z가-힣_-]+", "-", name.strip()).strip("-")
    return (s or "rag")[:60]


def _version(s: Session, pid: str, version_id: str | None) -> PipelineVersion:
    if version_id:
        v = s.get(PipelineVersion, version_id)
    else:
        p = pipelines.get_pipeline(s, pid)
        v = s.get(PipelineVersion, p.active_version_id) if p.active_version_id else None
    if v is None or v.project_id != pid:
        raise DomainError(
            "VERSION_REQUIRED", "내보낼 구성 버전이 없어요 — Builder에서 버전을 저장·적용하세요", status_code=422
        )
    return v


def _dep_versions(spec: PipelineSpec) -> list[tuple[str, str, str]]:
    """(패키지, 버전, 라이선스). Studio와 같은 버전으로 고정한다."""
    names: list[str] = list(BASE_DEPS)
    tokenizers = {
        str(n.params.get("tokenizer", "kiwi"))
        for n in spec.nodes
        if n.type in ("index.bm25", "index.sparse", "rerank.lexical")
    }
    if "multilingual" in tokenizers or any(n.type.startswith("answer.") for n in spec.nodes):
        names += MULTILINGUAL_DEPS
    elif "kiwi" in tokenizers or any(n.type in ("query.expand", "retrieve.adaptive") for n in spec.nodes):
        names += KIWI_DEPS
    if any(
        n.type == "rerank.cross"
        or n.params.get("reader_gate", "off") != "off"
        or (n.type == "index.dense" and str(n.params.get("embedder", "onnx.e5_small_q8")).startswith("onnx"))
        for n in spec.nodes
    ):
        names += ONNX_DEPS
    out = []
    for n in names:
        try:
            meta = md.metadata(n)
        except md.PackageNotFoundError:
            out.append((n, "", "확인 필요(설치되지 않음)"))
            continue
        lic = meta.get("License-Expression") or ""
        if not lic:
            raw = meta.get("License") or ""
            lic = raw.splitlines()[0][:60] if raw and len(raw) < 200 else ""
        if not lic:
            lic = next(
                (c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")), ""
            )
        out.append((n, md.version(n), lic or "확인 필요"))
    return out


def runtime_info() -> dict[str, str]:
    """패키지를 실행할 버전들. 답변 규칙 버전이 같아야 Studio와 같은 답이 나온다."""
    return {
        "package_format": FORMAT,
        "studio_version": __version__,
        "answer_rules_version": ANSWER_RULES_VERSION,
        "python": PYTHON,
        "built_with_python": platform.python_version(),
    }


def contents(snap: Snapshot, include_text: bool, questions: int) -> dict[str, Any]:
    """패키지에 들어가는 자료. 원본 파일·키·모델은 어떤 정책에서도 넣지 않는다."""
    return {
        "chunk_text": include_text,
        "source_files": False,
        "document_names": len(snap.revision_ids),
        "test_questions": questions,
        "api_keys": False,
        "models": False,
    }


def preview(s: Session, pid: str, body: dict[str, Any]) -> dict[str, Any]:
    """미리보기: 조건·점검·패키지 구성. 아무것도 쓰지 않는다."""
    get_project(s, pid)
    v = _version(s, pid, body.get("version_id"))
    spec = pipelines.parse_spec(v.spec)
    policy = body.get("data_policy", "index_only")
    if policy not in POLICIES:
        raise DomainError("VALIDATION_ERROR", "데이터 정책은 index_only 또는 include_text예요", status_code=422)
    checks: list[dict[str, Any]] = []
    blockers: list[dict[str, str]] = []
    active_id = pipelines.get_pipeline(s, pid).active_version_id
    if active_id != v.id:
        gate = adoption.check(s, pid, v, s.get(PipelineVersion, active_id) if active_id else None)
        if gate["rejected"]:
            blockers.append({"code": "CANDIDATE_REJECTED", "message": "거절한 후보예요. 다시 평가한 뒤 내보내세요"})
        elif gate["decision"] == "blocked" and not gate["was_active"]:
            blockers.append({"code": "ADOPTION_BLOCKED", "message": "지금 구성보다 나빠진 후보라 내보내지 않아요"})
        else:
            checks.append(
                {
                    "key": "adoption",
                    "status": "ok" if gate["improved"] else "warn",
                    "message": "지금 쓰는 구성보다 나아진 것을 확인한 버전이에요"
                    if gate["improved"]
                    else "지금 쓰는 구성이 아니에요. 더 나은지 확인하지 못한 버전이에요",
                }
            )
    snap: Snapshot | None = None
    row: IndexRow | None = None
    try:
        snap = pipelines.resolve_snapshot(s, pid, spec, None)
    except DomainError as e:
        blockers.append({"code": e.code, "message": e.message})
    if snap is not None:
        row = pipelines.find_index(s, pid, snap.id, spec.config_hash("offline"))
        if row is None or row.status != "ready":
            blockers.append(
                {"code": "INDEX_REQUIRED", "message": "이 버전에 맞는 색인이 없어요 — Builder에서 색인을 만드세요"}
            )
    online = [n for n in spec.nodes if n.id in spec.lanes.online]
    text_nodes = [n.id for n in spec.nodes if n.type.startswith(NEEDS_TEXT) or n.type == "index.graph"]
    answer_nodes = [n.id for n in online if n.type.startswith("answer.")]
    cross_model = cross_model_of(online)
    cross = cross_model is not None
    cross_meta = pipelines.cross_export_metadata(cross_model) if cross_model else None
    if cross and cross_meta is None:
        blockers.append(
            {"code": "CROSS_ENCODER_UNAVAILABLE", "message": "Cross-Encoder 모델 설치 및 해시 검증이 필요해요"}
        )
    if len(cross_models_of(online)) > 1:
        blockers.append(
            {"code": "CROSS_ENCODER_MULTIPLE", "message": "서로 다른 재순위 모델 두 개를 쓰는 구성은 내보낼 수 없어요"}
        )
    if cross_meta is not None:
        checks.append(
            {
                "key": "cross_model",
                "status": "warn",
                "message": "독립 환경에서 고정 리비전과 SHA256을 확인하세요. 모델 파일은 배포하지 않아요.",
            }
        )
    language = pipelines.reader_language(spec) if policy == "include_text" else None
    reader_meta = pipelines.reader_export_metadata(language) if language else None
    if language and reader_meta is None:
        blockers.append({"code": "READER_MODEL_UNAVAILABLE", "message": pipelines.READER_NEEDED})
    if reader_meta is not None:
        checks.append(
            {
                "key": "reader_model",
                "status": "warn",
                "message": "Reader Gate 모델은 넣지 않아요 — prepare_models.py로 내려받고 SHA256을 확인하세요",
            }
        )
    if text_nodes and policy == "index_only":
        blockers.append(
            {
                "code": "TEXT_REQUIRED",
                "message": f"{', '.join(text_nodes)} 노드는 청크 글이 있어야 동작해요"
                " — '원문 포함'을 고르고 동의하세요",
            }
        )
    if policy == "include_text" and not body.get("confirm_include_text"):
        blockers.append(
            {"code": "CONSENT_REQUIRED", "message": "청크 글(원문 일부)을 패키지에 넣으려면 동의가 필요해요"}
        )
    checks.append(
        {
            "key": "data",
            "status": "ok" if policy == "index_only" else "warn",
            "message": "원문 미포함: 색인(단어 빈도·벡터)과 청크 ID·메타만 넣어요"
            if policy == "index_only"
            else "원문 포함: 청크 글이 패키지에 들어가요(원본 문서 파일은 넣지 않아요)",
        }
    )
    checks.append(
        {"key": "secrets", "status": "ok", "message": "API 키는 넣지 않아요 — 생성 후 비밀값 패턴을 검사해요"}
    )
    questions: list[str] = []
    if snap is not None:
        try:
            questions = _fixture_questions(s, pid)
        except DomainError as e:
            blockers.append({"code": e.code, "message": e.message})
        checks.append(
            {
                "key": "contents",
                "status": "ok",
                "message": f"파일 이름 {len(snap.revision_ids)}개와 확인용 질문 {len(questions)}개가 들어가요"
                " (최종 시험 질문은 제외)",
            }
        )
    local_requested = body.get("enable_local_answer") is True
    local_node = next((n for n in online if n.type == "answer.llm"), None)
    if local_requested:
        local_ok = False
        if local_node is not None:
            p: Any = params_of(spec, local_node.id)
            try:
                provider = budget.provider(s, p.provider_id)
                local_ok = (
                    provider.kind == "ollama"
                    and provider.base_url == portable_llm.BASE_URL
                    and portable_llm.model_allowed(p.model)
                )
            except DomainError:
                pass
        if not local_ok or policy != "include_text" or body.get("confirm_include_text") is not True:
            blockers.append(
                {"code": "LOCAL_ANSWER_REQUIRED", "message": "원문 동의와 지원되는 로컬 Ollama Qwen 구성이 필요해요"}
            )
        else:
            checks.append(
                {"key": "answer", "status": "warn", "message": "로컬 LLM 답변 · 인용 계약 검사 (문자열 동등성 아님)"}
            )
    external_requested = body.get("enable_external_answer") is True
    external_config = None
    if external_requested and local_node is not None:
        ep: Any = params_of(spec, local_node.id)
        try:
            provider = budget.provider(s, ep.provider_id)
            external_config = portable_external.configuration(provider.kind, provider.base_url, ep.model, ep.max_tokens)
        except DomainError:
            pass
    if external_requested:
        if (
            local_requested
            or external_config is None
            or policy != "include_text"
            or body.get("confirm_include_text") is not True
            or body.get("confirm_external_export") is not True
        ):
            blockers.append(
                {"code": "EXTERNAL_ANSWER_REQUIRED", "message": "공식 API 구성·원문 및 외부 실행 동의가 필요해요"}
            )
        else:
            checks.append(
                {
                    "key": "external_answer",
                    "status": "warn",
                    "message": "독립 실행 때 별도 키·소유자 인증·호출 한도·매 요청 동의 필요. 실제 과금은 별도예요.",
                }
            )
    extractive = any(n.type == "answer.extractive" for n in online) and policy == "include_text"
    if extractive:
        checks.append({"key": "answer", "status": "ok", "message": "추출형 /answer 지원 · 답변·인용 ID까지 검증해요"})
    elif answer_nodes and not local_requested and not external_requested:
        checks.append(
            {
                "key": "answer",
                "status": "warn",
                "message": f"답변 노드({', '.join(answer_nodes)})는 이번 패키지에서 실행하지 않아요"
                " — /query는 검색 결과까지 돌려줘요",
            }
        )
    models = []
    for n in spec.nodes:
        if n.type == "index.dense":
            name = str(n.params.get("embedder", ""))
            info = MODEL_INFO.get(name, {"license": "확인 필요", "download": True})
            models.append({"node": n.id, "embedder": name, **info})
            if info["download"]:
                checks.append(
                    {
                        "key": "model",
                        "status": "warn",
                        "message": f"{name} 모델은 패키지에 넣지 않고 첫 실행 때 내려받아요(인터넷 필요)",
                    }
                )
    if cross_meta is not None:
        models.append(
            {
                "node": "rerank.cross",
                "embedder": cross_model,
                "download": True,
                "license": cross_meta.get("license") or "확인 필요",
                "revision": cross_meta["revision"],
            }
        )
    for mid, meta in (reader_meta or {}).items():
        models.append(
            {
                "node": "reader_gate",
                "embedder": mid,
                "download": True,
                "license": meta.get("license") or "확인 필요",
                "revision": meta["revision"],
            }
        )
    deps = _dep_versions(spec)
    unknown = [d[0] for d in deps if d[2].startswith("확인 필요")]
    agpl = [d[0] for d in deps if "AGPL" in d[2].upper()]
    if agpl:
        blockers.append({"code": "LICENSE_AGPL", "message": f"AGPL 의존성은 넣을 수 없어요: {', '.join(agpl)}"})
    checks.append(
        {
            "key": "licenses",
            "status": "warn" if unknown else "ok",
            "message": f"의존성 {len(deps)}개 라이선스 확인"
            + (f" — 확인 필요: {', '.join(unknown)}" if unknown else ""),
        }
    )
    checks.append({"key": "cost", "status": "ok", "message": "생성·자동 검증·검색은 유료 API를 부르지 않아요"})
    checks.append(
        {
            "key": "mcp",
            "status": "ok",
            "message": "MCP 서버(mcp_server.py) 포함 · stdio · 선택 의존성 mcp(설치할 때만 동작) · 외부 전송 없음",
        }
    )
    files = (
        [
            "README.md",
            "README.en.md",
            "pyproject.toml",
            "requirements.txt",
            "requirements-mcp.txt",
            "Dockerfile",
            "manifest.json",
            "spec.json",
            "server.py",
            "rag.py",
            "mcp_server.py",
            "mcp.config.example.json",
            "plugin.json",
        ]
        + [
            "fixtures/expected.json",
            "rag_studio/__init__.py",
            "rag_studio/domain/__init__.py",
            "rag_studio/domain/schemas.py",
            "rag_studio/domain/evidence.py",
        ]
        + [f"rag_studio/runtime/{f}" for f in RUNTIME_FILES]
        + ([f"index/{m['node']}.{m['kind']}" for m in row.models] + ["index/corpus.json"] if row else [])
    )
    if cross or reader_meta:
        files.append("prepare_models.py")
    name = slug(str(body.get("name") or f"rag-v{v.seq}"))
    files.append(export_plugin.skill_path(export_plugin.skill_name({"name": name, "spec": {"version_seq": v.seq}})))
    return {
        "conditions": {
            "version_id": v.id,
            "version_seq": v.seq,
            "config_hash": v.config_hash,
            "snapshot_id": snap.id if snap else None,
            "index_id": row.id if row else None,
            "data_policy": policy,
            "enable_local_answer": local_requested,
            "external_config": external_config if external_requested else None,
        },
        "name": name,
        "checks": checks,
        "blockers": blockers,
        "models": models,
        "dependencies": [{"name": n, "version": ver, "license": lic} for n, ver, lic in deps],
        "files": files,
        "runtime": runtime_info(),
        "contents": contents(snap, policy == "include_text", len(questions)) if snap else None,
    }


def create(s: Session, files: FileStore | None, pid: str, body: dict[str, Any]) -> ExportRow:
    if not isinstance(files, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "내보내기 패키지 생성·검증은 로컬 모드에서만 할 수 있어요", status_code=409)
    skill_request = skill_generator.parse(body.get("skill"))  # v6 F07: 쓰는 때 문장만, 권한은 manifest에서
    pv = preview(s, pid, body)
    if pv["blockers"]:
        raise DomainError(
            "EXPORT_BLOCKED",
            "사전 점검을 통과하지 못했어요: " + " · ".join(b["message"] for b in pv["blockers"]),
            status_code=409,
            details={"blockers": pv["blockers"]},
        )
    c = pv["conditions"]
    x = ExportRow(
        id=jobs.new_id("exp"),
        project_id=pid,
        name=pv["name"],
        version_id=c["version_id"],
        snapshot_id=c["snapshot_id"],
        index_id=c["index_id"],
        options={
            "data_policy": c["data_policy"],
            "consented": bool(body.get("confirm_include_text")),
            "enable_local_answer": c["enable_local_answer"],
            "external_config": c["external_config"],
            "skill": skill_request,
        },
        status="queued",
        checks=pv["checks"],
        verification={"status": "not_run", "steps": []},
    )
    s.add(x)
    s.flush()
    job = jobs.submit(s, pid, "export.build", {"export_id": x.id, "verify": bool(body.get("verify", True))})
    x.job_id = job.id
    return x


def package_dir(files: LocalFileStore, x: ExportRow) -> Path:
    return files.local_dir(x.project_id, f"exports/{x.id}/{x.name}")


def _fixture_questions(s: Session, pid: str) -> list[str]:
    """Never expose test or normalized copies of test questions in an export."""
    protected = {
        final_test.fingerprint(q)
        for q in s.scalars(
            select(EvalCaseRow.question).where(
                EvalCaseRow.project_id == pid,
                or_(EvalCaseRow.split == "test", EvalCaseRow.source_split == "test"),
            )
        )
    }
    questions = s.scalars(
        select(EvalCaseRow.question)
        .where(EvalCaseRow.project_id == pid, EvalCaseRow.review_status == "reviewed")
        .order_by(EvalCaseRow.created_at, EvalCaseRow.seq, EvalCaseRow.id)
    )
    out: list[str] = []
    seen: set[str] = set()
    for q in questions:
        fp = final_test.fingerprint(q)
        if fp in protected or fp in seen or final_test.used_question_hashes(s, pid, {fp}):
            continue
        out.append(q)
        seen.add(fp)
        if len(out) == FIXTURE_LIMIT:
            break
    if not out:
        for q in ("RAG Studio export smoke check", "검색 패키지 연결 확인"):
            fp = final_test.fingerprint(q)
            if fp not in protected and not final_test.used_question_hashes(s, pid, {fp}):
                return [q]
        raise DomainError("EXPORT_FIXTURE_REQUIRED", "최종 평가에 속하지 않는 검증 질문을 추가하세요", status_code=409)
    return out


def _write(root: Path, rel: str, data: bytes) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def build(s: Session, files: LocalFileStore, x: ExportRow) -> dict[str, Any]:
    """패키지를 쓰고 manifest를 돌려준다(검사는 scan_package)."""
    v = s.get(PipelineVersion, x.version_id)
    row = s.get(IndexRow, x.index_id)
    assert v is not None and row is not None
    spec = pipelines.parse_spec(v.spec)
    root = package_dir(files, x)
    include_text = x.options.get("data_policy") == "include_text"
    cross_model = cross_model_of(spec.nodes)
    cross = cross_model is not None
    cross_meta = pipelines.cross_export_metadata(cross_model) if cross_model else None
    if cross and (cross_meta is None or not include_text or not x.options.get("consented")):
        raise DomainError("EXPORT_BLOCKED", "Cross-Encoder 설치와 원문 포함 동의가 필요해요", status_code=409)

    language = pipelines.reader_language(spec) if include_text else None
    reader_meta = pipelines.reader_export_metadata(language) if language else None
    if language and reader_meta is None:
        raise DomainError("EXPORT_BLOCKED", pipelines.READER_NEEDED, status_code=409)
    prepare = cross or reader_meta is not None

    # 1) rag_runtime(같은 코드)
    _write(root, "rag_studio/__init__.py", b'"""RAG Studio rag_runtime (exported)."""\n')
    _write(root, "rag_studio/domain/__init__.py", (PKG_ROOT / "domain" / "__init__.py").read_bytes())
    _write(root, "rag_studio/domain/schemas.py", (PKG_ROOT / "domain" / "schemas.py").read_bytes())
    _write(root, "rag_studio/domain/evidence.py", (PKG_ROOT / "domain" / "evidence.py").read_bytes())
    for f in RUNTIME_FILES:
        _write(root, f"rag_studio/runtime/{f}", (PKG_ROOT / "runtime" / f).read_bytes())
    _write(root, "server.py", (TEMPLATE / "server.py").read_bytes())
    _write(root, "rag.py", (TEMPLATE / "rag.py").read_bytes())
    _write(root, "mcp_server.py", (TEMPLATE / "mcp_server.py").read_bytes())
    _write(root, "mcp.config.example.json", _mcp_config(x.name).encode("utf-8"))
    if prepare:
        _write(root, "prepare_models.py", (TEMPLATE / "prepare_models.py").read_bytes())

    # 2) 같은 색인(색인만 정책이면 청크 글을 비운다)
    for m in row.models:
        name = artifacts.file_name(m["node"], m["kind"])
        _write(root, f"index/{name}", files.get(x.project_id, f"indexes/{row.id}/{name}"))
    corpus = json.loads(files.get(x.project_id, f"indexes/{row.id}/corpus.json"))
    if not include_text:
        corpus = [
            {
                "id": c["id"],
                "text": "",
                "meta": {k: v for k, v in (c.get("meta") or {}).items() if k in INDEX_ONLY_META},
            }
            for c in corpus
        ]
    # 인용(문서·리비전·쪽·문자 위치)용 원문 범위. 글 내용이 아니라 숫자 좌표만 더한다.
    snap = s.get(Snapshot, x.snapshot_id)
    assert snap is not None
    spans: dict[str, tuple[int, int]] = {}
    for cid, char_start, char_end in s.execute(
        select(Chunk.id, Chunk.char_start, Chunk.char_end).where(
            Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash
        )
    ):
        spans[str(cid)] = (int(char_start), int(char_end))
    for c in corpus:
        span = spans.get(c["id"])
        if span is not None:
            meta = c.setdefault("meta", {})
            meta["char_start"], meta["char_end"] = span
    _write(root, "index/corpus.json", json.dumps(corpus, ensure_ascii=False).encode("utf-8"))
    _write(root, "spec.json", json.dumps(v.spec, ensure_ascii=False, indent=2).encode("utf-8"))

    # 3) 검증 기준: Studio에서 같은 질문으로 낸 순위(패키지와 같은 색인 파일로 계산)
    art = pipelines.load_artifacts(files, row)
    # 패키지의 corpus.json과 같은 내용(원문 정책·원문 위치)으로 맞춘다. 검색 순위에는 쓰이지 않는 값이다.
    exported = {c["id"]: c for c in corpus}
    art.corpus = {
        k: engine.ChunkRecord(r.id, r.text if include_text else "", exported[k].get("meta", {}))
        for k, r in art.corpus.items()
    }
    answer_node = next((n for n in spec.nodes if n.type == "answer.extractive" and n.id in spec.lanes.online), None)
    answer_enabled = bool(answer_node and include_text and x.options.get("consented"))
    local_node = next((n for n in spec.nodes if n.type == "answer.llm" and n.id in spec.lanes.online), None)
    local_enabled = bool(
        local_node and include_text and x.options.get("consented") and x.options.get("enable_local_answer")
    )
    if x.options.get("enable_local_answer") and not local_enabled:
        raise ValueError("local answer consent or node unavailable")
    external_config = x.options.get("external_config")
    external_enabled = bool(external_config)
    if external_enabled:
        if local_node is None or local_enabled or not include_text or not x.options.get("consented"):
            raise ValueError("external answer consent or node unavailable")
        external_params: Any = params_of(spec, local_node.id)
        provider = budget.provider(s, external_params.provider_id)
        if (
            portable_external.configuration(
                provider.kind, provider.base_url, external_params.model, external_params.max_tokens
            )
            != external_config
        ):
            raise ValueError("external answer configuration changed")
    fixtures = []
    for q in _fixture_questions(s, x.project_id):
        cands, _st, notes = engine.run_online(
            spec, art, q, pipelines.embedder_factory, cross_encoder=pipelines.cross_factory if cross else None
        )
        fixture: dict[str, Any] = {
            "question": q,
            "ranking": [c.chunk_id for c in cands],
            "evidence": [answer_evidence.locator(art, c.chunk_id) for c in cands],
        }
        if answer_enabled and answer_node is not None:
            p: Any = params_of(spec, answer_node.id)
            rewritten = next((n["question"] for n in notes if n["kind"] == "answer_query"), q)
            evidence = answer_evidence.collect(cands, art, notes, p.evidence_k)
            result = answering.portable(
                rewritten, evidence, p, pipelines.reader_factory, art=art, pull=not engine.filtered(spec)
            )
            fixture["answer_result"] = {
                "answer": result.answer,
                "answer_status": result.status,
                "citations": result.citations,
            }
            answered = result.status == "answered" and result.answer and result.citations
            fixture["answer_citations"] = answer_evidence.citation_details(result, evidence, art) if answered else []
        if local_enabled and local_node is not None:
            local_params: Any = params_of(spec, local_node.id)
            evidence = answer_evidence.collect(cands, art, notes, local_params.evidence_k)
            fixture["local_answer_evidence"] = [item.chunk_id for item in evidence]
        fixtures.append(fixture)
    _write(
        root,
        "fixtures/expected.json",
        json.dumps({"questions": fixtures}, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    # 4) 실행 파일들
    deps = _dep_versions(spec)
    pins = [f"{n}=={ver}" for n, ver, _ in deps if ver]
    title = f"{x.name} (RAG Studio 내보내기 · 구성 v{v.seq})"
    _write(root, "requirements.txt", ("\n".join(pins) + "\n").encode("utf-8"))
    _write(root, "requirements-mcp.txt", (MCP_DEPENDENCY + "\n").encode("utf-8"))
    pyproject = (
        "[project]\n"
        f'name = "{re.sub(r"[^a-z0-9-]+", "-", x.name.lower()).strip("-") or "rag"}-export"\n'
        'version = "1.0.0"\n'
        f'requires-python = "{PYTHON}"\n'
        "dependencies = [\n" + "".join(f'    "{p}",\n' for p in pins) + "]\n\n"
        "[project.optional-dependencies]\n"
        f'mcp = ["{MCP_DEPENDENCY}"]\n\n'
        "[tool.uv]\npackage = false\n"
    )
    _write(root, "pyproject.toml", pyproject.encode("utf-8"))
    _write(root, "Dockerfile", _dockerfile(prepare).encode("utf-8"))
    about = (v.seq, v.config_hash, x, include_text, prepare, answer_enabled, local_enabled, external_enabled)
    _write(root, "README.md", export_readme.korean(title, *about).encode("utf-8"))
    english = f"{x.name} (RAG Studio export, setup v{v.seq})"
    _write(root, "README.en.md", export_readme.english(english, *about).encode("utf-8"))

    # 5) manifest(파일 해시·라이선스·모델). 파일 해시는 Skill을 쓴 뒤 채운다.
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "runtime": runtime_info(),
        "name": x.name,
        "spec": {"version_id": v.id, "version_seq": v.seq, "config_hash": v.config_hash},
        "snapshot_id": x.snapshot_id,
        "index": {"id": row.id, "offline_hash": row.offline_hash, "models": row.models, "chunk_count": row.chunk_count},
        "data_policy": x.options.get("data_policy"),
        "contents": contents(snap, include_text, len(fixtures)),
        "dependencies": [{"name": n, "version": ver, "license": lic} for n, ver, lic in deps],
        "models": [
            {"node": n.id, "embedder": n.params.get("embedder"), **MODEL_INFO.get(str(n.params.get("embedder")), {})}
            for n in spec.nodes
            if n.type == "index.dense"
        ],
        "files": {},
        "cross_model": cross_meta,
        "reader_models": reader_meta or {},
        "fixture_questions": len(fixtures),
        "answer_capability": (
            "external_llm"
            if external_enabled
            else "local_llm"
            if local_enabled
            else "extractive"
            if answer_enabled
            else "none"
        ),
        "skill_request": x.options.get("skill"),
        "external_config": external_config,
        "sdk": {
            "module": "rag.py",
            "contract": "rag-studio-package/1",
            "commands": ["search", "answer", "info", "verify"],
        },
        "mcp": {
            "server": "mcp_server.py",
            "config_example": "mcp.config.example.json",
            "requirements": "requirements-mcp.txt",
            "transport": "stdio",
            "tools": list(MCP_TOOLS),
            "optional_dependency": MCP_DEPENDENCY,
            "network_egress": "none_by_default",
        },
    }
    # 6) 에이전트 Skill(F08): manifest에 적힌 사실로만 만든다.
    skill_name = export_plugin.skill_name(manifest)
    manifest["plugin"] = {
        "manifest": export_plugin.PLUGIN_FILE,
        "schema": export_plugin.SCHEMA,
        "skill": export_plugin.skill_path(skill_name),
        "permissions": export_plugin.permissions(manifest),
    }
    _write(root, export_plugin.skill_path(skill_name), export_plugin.skill_markdown(manifest).encode("utf-8"))
    manifest["files"] = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name not in ("manifest.json", export_plugin.PLUGIN_FILE) and "__pycache__" not in p.parts
    }
    _write(root, "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    # 7) 플러그인 계약(F13): manifest.json까지 모든 파일의 SHA256 · 진입점 · 선언 권한
    plugin = export_plugin.plugin_manifest(root, x.id, manifest)
    _write(root, export_plugin.PLUGIN_FILE, json.dumps(plugin, ensure_ascii=False, indent=2).encode("utf-8"))
    return manifest


def _inside(raw: str, hay: str) -> bool:
    return raw in hay or json.dumps(raw, ensure_ascii=False)[1:-1] in hay


def _cell_parts(files: FileStore, snap: Snapshot) -> set[str]:
    """스냅샷 원문의 엑셀 셀 조각('B2 (매출): 100'). 짧아서 문장 검사로는 찾지 못한다."""
    parts: set[str] = set()
    for rev_id in snap.revision_ids:
        for block in snapshots.read_blocks(files, snap.project_id, rev_id):
            meta = block.get("meta")
            cells = meta.get("cells") if isinstance(meta, dict) else None
            for cell in cells if isinstance(cells, list) else []:
                part = cell.get("part") if isinstance(cell, dict) else None
                if isinstance(part, str) and part.strip():
                    parts.add(part)
    return parts


def _corpus_extras(raw: str) -> list[str]:
    """'원문 제외' corpus.json에 있으면 안 되는 것: 비우지 않은 글과 허용 목록 밖의 메타 키."""
    try:
        corpus = json.loads(raw)
    except json.JSONDecodeError:
        return ["corpus.json"]
    found: set[str] = set()
    for item in corpus if isinstance(corpus, list) else []:
        if item.get("text"):
            found.add("text")
        found |= {f"meta.{k}" for k in (item.get("meta") or {}) if k not in INDEX_ONLY_META}
    return sorted(found)


def _secret_sources(s: Session, snap: Snapshot) -> list[str]:
    """비밀값이 적힌 자료. 원문을 빼도 색인의 낱말에 조각이 남으므로 정책과 관계없이 막는다."""
    names = {
        rid: name
        for rid, name in s.execute(
            select(DocumentRevision.id, Document.name)
            .join(Document, Document.id == DocumentRevision.document_id)
            .where(DocumentRevision.id.in_(snap.revision_ids))
        )
    }
    found: dict[str, None] = {}
    for rid, text in s.execute(
        select(Chunk.revision_id, Chunk.text).where(
            Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash
        )
    ):
        name = names.get(rid, rid)
        for kind in secret_patterns.find(text):
            found[f"자료 {'(이름 가림)' if secret_patterns.find(name) else name}: {kind} 의심"] = None
    return list(found)


def _personal_paths(files: FileStore, texts: dict[str, str], include_text: bool) -> list[str]:
    """이 PC의 폴더 경로가 든 파일. 동의하고 넣은 원문과 그 답은 자료 내용이라 보지 않는다."""
    own = [str(Path.home())] + ([str(files.root)] if isinstance(files, LocalFileStore) else [])
    allowed = ("index/", "fixtures/") if include_text else ()
    return [
        rel
        for rel, text in texts.items()
        if not rel.startswith(("rag_studio/", *allowed))
        and (HOME_PATH.search(text) or any(_inside(path, text) or Path(path).as_posix() in text for path in own))
    ]


def scan_package(s: Session, files: FileStore, root: Path, x: ExportRow) -> list[dict[str, Any]]:
    """비밀값 패턴·금지 파일 · 이 PC의 경로 · (색인만 정책이면) 원문 문장과 표 셀 포함 여부."""
    results: list[dict[str, Any]] = []
    snap = s.get(Snapshot, x.snapshot_id)
    assert snap is not None
    found = _secret_sources(s, snap)
    texts: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        if secret_patterns.forbidden_path(rel):
            found.append(f"{rel}: 금지 파일")
            continue
        data = p.read_bytes()
        if b"\0" in data[:4096]:
            continue
        text = data.decode("utf-8", errors="replace")
        texts[rel] = text
        code = rel.startswith("rag_studio/") or rel in CODE_FILES  # 이 저장소가 쓴 코드
        for i, line in enumerate(text.splitlines(), 1):
            for name in secret_patterns.scan_line(line) if code else secret_patterns.find(line):
                found.append(f"{rel}:{i}: {name} 의심")
    results.append(
        {
            "key": "secrets",
            "status": "fail" if found else "ok",
            "message": "비밀값·금지 파일 없음" if not found else f"비밀값 의심 {len(found)}건: {'; '.join(found[:5])}",
        }
    )
    paths = _personal_paths(files, texts, x.options.get("data_policy") == "include_text")
    results.append(
        {
            "key": "private",
            "status": "fail" if paths else "ok",
            "message": "이 PC의 폴더 경로 없음" if not paths else f"이 PC의 폴더 경로가 있어요: {', '.join(paths[:5])}",
        }
    )
    if x.options.get("data_policy") == "index_only":
        sentences: set[str] = set()
        for t in s.scalars(
            select(Chunk.text).where(
                Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash
            )
        ):
            sentences |= {seg.strip() for seg in re.split(r"[.!?。\n]", t) if len(seg.strip()) >= 15}
        hay = "\n".join(v for k, v in texts.items() if not k.startswith("rag_studio/"))
        cells = _cell_parts(files, snap)
        # JSON 안의 따옴표·역슬래시는 바뀐 모양으로 들어 있으므로 두 모양을 모두 찾는다.
        leaked = [seg for seg in sentences if _inside(seg, hay)]
        leaked_cells = [part for part in cells if _inside(part, hay)]
        extra = _corpus_extras(texts.get("index/corpus.json", "[]"))
        found_raw = [*leaked, *leaked_cells]
        results.append(
            {
                "key": "raw_text",
                "status": "fail" if found_raw or extra else "ok",
                "message": f"원문 문장 0개 · 표 셀 0개 포함(검사 {len(sentences)}문장 · {len(cells)}셀)"
                if not found_raw and not extra
                else f"원문 {len(found_raw)}건이 패키지에 있어요: {found_raw[0][:40]}…"
                if found_raw
                else f"허용하지 않은 청크 정보가 있어요: {', '.join(extra[:5])}",
            }
        )
    else:
        results.append({"key": "raw_text", "status": "warn", "message": "원문 포함(동의함) — 청크 글이 들어 있어요"})
    return results


SCAN_LABELS = {
    "secrets": "비밀값 검사",
    "private": "개인 경로 검사",
    "raw_text": "원문 포함 검사",
    "plugin": "플러그인 계약 검사",
}


def plugin_scan(root: Path, export_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """막 만든 패키지의 plugin.json·Skill을 같은 검사기로 확인한다(코드 실행 없음)."""
    problems = export_plugin.validate(root, export_id, manifest)
    return {
        "key": "plugin",
        "status": "fail" if problems else "ok",
        "message": f"플러그인 계약 문제 {len(problems)}건: {'; '.join(problems[:3])}"
        if problems
        else "plugin.json · SKILL.md · 파일 SHA256 · 읽기 전용 권한 확인",
    }


@jobs.handler("export.build")
def _build(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if not isinstance(files, LocalFileStore):
        raise DomainError("LOCAL_ONLY", "내보내기는 로컬 모드에서만 할 수 있어요", stage="export", retryable=False)
    with ctx.db.session() as s:
        x = s.get(ExportRow, ctx.params["export_id"])
        assert x is not None
        steps = []
        manifest = build(s, files, x)
        steps.append(
            {
                "key": "generate",
                "label": "패키지 생성",
                "status": "ok",
                "detail": f"파일 {len(manifest['files']) + 2}개",
            }
        )
        scans = scan_package(s, files, package_dir(files, x), x)
        scans.append(plugin_scan(package_dir(files, x), x.id, manifest))
        for r in scans:
            steps.append({"label": SCAN_LABELS[r["key"]], **r})
        failed = any(r["status"] == "fail" for r in scans)
        x.manifest = manifest
        x.status = "failed" if failed else "built"
        x.verification = {
            "status": "failed" if failed else "not_run",
            "steps": steps
            + [
                {
                    "key": "venv",
                    "label": "새 venv 설치",
                    "status": "not_run",
                    "message": "독립 실행 검증은 아직 실행하지 않았어요",
                },
                {"key": "contract", "label": "명령줄·파이썬으로 같은 결과 확인", "status": "not_run", "message": ""},
                {"key": "serve", "label": "/health · /query", "status": "not_run", "message": ""},
                {"key": "compare", "label": "Studio 순위와 비교", "status": "not_run", "message": ""},
            ],
        }
    ctx.event("log", "내보내기 패키지 생성 " + ("— 검사 실패" if failed else "완료"))
    if not failed and ctx.params.get("verify", True):
        with ctx.db.session() as s:
            jobs.submit(s, ctx.project_id, "export.verify", {"export_id": ctx.params["export_id"]})
    if failed:
        raise DomainError(
            "EXPORT_SCAN_FAILED",
            "패키지 검사에서 비밀값, 개인 경로 또는 원문이 발견됐어요",
            stage="export",
            retryable=False,
        )


def get_export(s: Session, pid: str, xid: str) -> ExportRow:
    x = s.get(ExportRow, xid)
    if x is None or x.project_id != pid:
        raise NotFoundError("내보내기")
    return x


def export_out(x: ExportRow) -> dict[str, Any]:
    return {
        "id": x.id,
        "name": x.name,
        "version_id": x.version_id,
        "snapshot_id": x.snapshot_id,
        "index_id": x.index_id,
        "options": x.options,
        "status": x.status,
        "checks": x.checks,
        "manifest": x.manifest,
        "verification": x.verification,
        "job_id": x.job_id,
        "created_at": x.created_at,
    }


def list_exports(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(select(ExportRow).where(ExportRow.project_id == pid).order_by(ExportRow.created_at.desc()))
    return [export_out(x) for x in rows]


def zip_package(files: LocalFileStore, x: ExportRow) -> bytes:
    if x.status not in ("built", "verified", "verify_failed"):
        raise DomainError("EXPORT_NOT_READY", "아직 받을 수 있는 패키지가 없어요", status_code=409)
    root = package_dir(files, x)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and ".venv" not in p.parts:
                z.write(p, f"{x.name}/{p.relative_to(root).as_posix()}")
    return buf.getvalue()


def _mcp_config(name: str) -> str:
    """Claude Desktop · Claude Code · Cursor MCP 설정에 붙여 넣을 예시(절대 경로만 바꾼다)."""
    config = {
        "mcpServers": {
            f"rag-studio-{name}": {
                "command": "uv",
                "args": [
                    "run",
                    "--with",
                    "mcp",
                    "--directory",
                    f"/ABSOLUTE/PATH/TO/{name}",
                    "python",
                    "mcp_server.py",
                ],
            }
        }
    }
    return json.dumps(config, ensure_ascii=False, indent=2) + "\n"


def _dockerfile(cross: bool = False) -> str:
    return (
        "FROM python:3.12-slim\n"
        "WORKDIR /app\n"
        "COPY requirements.txt .\n"
        "RUN pip install --no-cache-dir -r requirements.txt\n"
        "COPY . .\n" + ("RUN python prepare_models.py\n" if cross else "") + "EXPOSE 8000\n"
        'CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]\n'
    )
