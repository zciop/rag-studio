"""파이프라인 초안·버전·색인·dry-run(P04·P05, STEP 04).

- 프로젝트마다 기본 파이프라인 하나(가이드 모드 템플릿으로 시작). 초안은 etag로 동시 수정을 막는다.
- 색인은 (스냅샷, 구축 레인 hash)로 식별해 다시 쓴다. 임베딩 모델 ID·revision·차원을 기록하고,
  실행 때 지금 모델과 다르면 막는다(INDEX_MODEL_MISMATCH).
- dry-run: 초안을 그대로 실행 엔진(rag_runtime)에 넣어 결과를 보여 준다 → UI 설정 = 엔진 입력(절대 규칙 3).
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Collection
from dataclasses import replace
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.schemas import PipelineSpec
from ..errors import DomainError, NotFoundError
from ..runtime import answer_policy, artifacts, engine, evidence_graph, evidence_receipt, reader_onnx
from ..runtime.cross_encoder import CrossEncoder, cross_models_of, installed_cross, installed_files, load_cross
from ..runtime.dense import Embedder, IndexMismatchError, get_embedder, index_from_bytes, index_to_bytes
from ..runtime.incremental import PassageReuse
from ..runtime.nodes import REGISTRY, SpecError, validate_spec
from ..storage.files import BlobFileStore, FileStore, LocalFileStore, StorageError
from ..storage.models_data import (
    Chunk,
    Document,
    ExperimentRow,
    IndexRow,
    Job,
    Pipeline,
    PipelineVersion,
    ResearchRunRow,
    Snapshot,
)
from . import final_test, jobs, model_library, optional_models, snapshots
from .projects import get_project

DEFAULT_NAME = "기본 파이프라인"


def guided_template(embedder: str = "onnx.e5_small_q8") -> dict[str, Any]:
    """가이드 모드 기본 구성: 스냅샷 → BM25·Dense 색인 / 질문 → BM25·Dense 검색 → RRF."""
    return {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "bm25_idx", "type": "index.bm25", "params": {"tokenizer": "kiwi", "k1": 1.2, "b": 0.75}},
            {"id": "dense_idx", "type": "index.dense", "params": {"embedder": embedder}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 20}},
            {"id": "dense", "type": "retrieve.dense", "params": {"k": 20}},
            {"id": "fuse", "type": "fuse.rrf", "params": {"k": 60, "top": 10}},
        ],
        "edges": [
            ["src", "bm25_idx"],
            ["src", "dense_idx"],
            ["q", "bm25"],
            ["bm25_idx", "bm25"],
            ["q", "dense"],
            ["dense_idx", "dense"],
            ["bm25", "fuse"],
            ["dense", "fuse"],
        ],
        "lanes": {"offline": ["src", "bm25_idx", "dense_idx"], "online": ["q", "bm25", "dense", "fuse"]},
    }


_model_root: Path | None = None
_embedding_batch = 32


def configure_models(root: Path, batch_size: int = 32) -> None:
    global _model_root, _embedding_batch
    _model_root, _embedding_batch = root, batch_size
    _embedder.cache_clear()
    _cross_encoder.cache_clear()
    _reader.cache_clear()


@lru_cache(maxsize=4)
def _embedder(name: str) -> Embedder:
    if name == model_library.MODEL and _model_root is not None:
        meta = model_library.installed(_model_root, verify=True)
        if meta is None:
            raise ValueError("모델을 설치하거나 해시를 확인하세요")
        return get_embedder(name, revision=meta["revision"], local_dir=_model_root / name, batch_size=_embedding_batch)
    if name == optional_models.BGE_M3.id:
        if _model_root is None or optional_models.installed(_model_root, name, verify=True) is None:
            raise ValueError("모델을 설치하거나 해시를 확인하세요")
        return get_embedder(name, local_dir=_model_root / name)
    return get_embedder(name)


@lru_cache(maxsize=2)
def _cross_encoder(root: Path, model: str = CrossEncoder.MODEL) -> CrossEncoder:
    return load_cross(root, model)


def cross_export_metadata(model: str = CrossEncoder.MODEL) -> dict[str, Any] | None:
    return installed_cross(_model_root, verify=True, model=model) if _model_root is not None else None


def cross_available(model: str = CrossEncoder.MODEL) -> bool:
    return cross_export_metadata(model) is not None


def cross_ready(spec: PipelineSpec) -> bool:
    """구성의 재순위 노드가 쓰는 모델이 설치돼 있는지. 재순위 노드가 없으면 True."""
    return all(
        cross_available() if m == CrossEncoder.MODEL else cross_available(m) for m in cross_models_of(spec.nodes)
    )


def cross_factory(model: str = CrossEncoder.MODEL) -> CrossEncoder:
    try:
        if _model_root is None:
            raise ValueError("no local model directory")
        return _cross_encoder(_model_root, model)
    except Exception as exc:  # noqa: BLE001 — 모델 로딩 실패는 사용자에게 명시
        raise DomainError(
            "CROSS_ENCODER_UNAVAILABLE",
            f"모델 라이브러리에서 재순위 모델을 설치·검증하세요({model})",
            stage="rerank.cross",
            status_code=503,
        ) from exc


@lru_cache(maxsize=2)
def _reader(root: Path, language: str) -> reader_onnx.PolicyReader:
    return reader_onnx.load_policy_reader(root, language)


def reader_language(spec: PipelineSpec) -> str | None:
    """질문 레인의 답변 노드가 켠 Reader Gate 언어. 꺼져 있으면 None."""
    for n in spec.nodes:
        if n.type.startswith("answer.") and n.id in spec.lanes.online:
            language = str(n.params.get("reader_gate", "off"))
            return None if language == "off" else language
    return None


def reader_ready(language: str | None) -> bool:
    if language is None:
        return True
    return _model_root is not None and not reader_onnx.missing_models(_model_root, language)


def reader_factory(language: str) -> reader_onnx.PolicyReader:
    try:
        if _model_root is None:
            raise ValueError("no local model directory")
        return _reader(_model_root, language)
    except Exception as exc:  # noqa: BLE001 — 모델 로딩 실패는 사용자에게 명시
        raise DomainError(
            "READER_MODEL_UNAVAILABLE",
            READER_NEEDED,
            stage="generate",
            status_code=503,
        ) from exc


READER_NEEDED = "Reader Gate 모델이 없어요 — 설정 > 모델 라이브러리에서 설치하거나 Reader Gate를 끄세요"


def reader_export_metadata(language: str) -> dict[str, Any] | None:
    """내보낸 패키지가 같은 모델 파일을 받게 하는 고정 revision·해시. 하나라도 없으면 None."""
    if _model_root is None:
        return None
    root = _model_root
    metas = {m.id: installed_files(root / m.id, m.revision, m.files) for m in reader_onnx.reader_files(language)}
    return None if None in metas.values() else dict(metas)


def local_embedding_revision() -> str | None:
    # 자동 비교에서는 설치·해시 검증이 끝난 모델만 사용한다.
    meta = model_library.installed(_model_root, verify=True) if _model_root is not None else None
    return str(meta["revision"]) if meta else None


def bge_m3_available() -> bool:
    from . import optional_models

    return _model_root is not None and optional_models.installed(_model_root, "onnx.bge_m3_q8", verify=True) is not None


def embedder_factory(name: str) -> Embedder:
    try:
        return _embedder(name)
    except Exception as e:  # noqa: BLE001 — 모델 다운로드·로딩 실패를 사용자 문구로
        raise DomainError(
            "MODEL_UNAVAILABLE",
            f"임베딩 모델을 불러오지 못했어요({name}) — 모델 라이브러리에서 설치하거나 BM25만 쓰세요",
            stage="embed",
            retryable=True,
            status_code=503,
        ) from e


def parse_spec(raw: dict[str, Any]) -> PipelineSpec:
    try:
        return PipelineSpec.model_validate(raw)
    except ValidationError as e:
        issues = [
            {"node": None, "code": "SPEC_INVALID", "message": str(x["msg"]), "loc": [str(v) for v in x["loc"]]}
            for x in e.errors()
        ]
        raise DomainError(
            "SPEC_INVALID", "파이프라인 구조가 올바르지 않아요", status_code=422, details={"issues": issues}
        ) from e


def get_pipeline(s: Session, pid: str, pl: str = "default") -> Pipeline:
    get_project(s, pid)
    if pl == "default":
        p = s.scalars(select(Pipeline).where(Pipeline.project_id == pid).order_by(Pipeline.id)).first()
        if p is None:
            p = Pipeline(
                id=jobs.new_id("pl"), project_id=pid, name=DEFAULT_NAME, draft_spec=guided_template(), draft_etag=1
            )
            s.add(p)
            s.flush()
        return p
    p = s.get(Pipeline, pl)
    if p is None or p.project_id != pid:
        raise NotFoundError("파이프라인")
    return p


def draft_out(p: Pipeline) -> dict[str, Any]:
    spec = parse_spec(p.draft_spec)
    return {
        "pipeline_id": p.id,
        "name": p.name,
        "etag": p.draft_etag,
        "spec": p.draft_spec,
        "config_hash": spec.config_hash(),
        "offline_hash": spec.config_hash("offline"),
        "issues": validate_spec(spec),
        "active_version_id": p.active_version_id,
    }


def put_draft(s: Session, pid: str, pl: str, raw: dict[str, Any], if_match: int | None) -> Pipeline:
    p = get_pipeline(s, pid, pl)
    if if_match is not None and if_match != p.draft_etag:
        raise DomainError(
            "DRAFT_CONFLICT",
            "다른 창에서 초안이 바뀌었어요 — 차이를 확인한 뒤 다시 저장하세요",
            status_code=409,
            details={"current_etag": p.draft_etag, "current_spec": p.draft_spec},
        )
    parse_spec(raw)  # 구조 오류는 저장하지 않는다(레지스트리 문제는 issues로 보여 줌)
    p.draft_spec, p.draft_etag = raw, p.draft_etag + 1
    return p


def freeze(s: Session, pid: str, pl: str, note: str | None) -> PipelineVersion:
    p = get_pipeline(s, pid, pl)
    return add_version(s, p, p.draft_spec, note)


def add_version(s: Session, p: Pipeline, raw: dict[str, Any], note: str | None) -> PipelineVersion:
    """초안을 건드리지 않고 버전 하나를 남긴다. 적용은 하지 않는다."""
    spec = parse_spec(raw)
    issues = validate_spec(spec)
    if issues:
        raise DomainError(
            "SPEC_INVALID",
            "검증 오류가 있는 초안은 버전으로 저장할 수 없어요",
            status_code=422,
            details={"issues": issues},
        )
    seq = (s.scalar(select(func.max(PipelineVersion.seq)).where(PipelineVersion.pipeline_id == p.id)) or 0) + 1
    v = PipelineVersion(
        id=jobs.new_id("plv"),
        project_id=p.project_id,
        pipeline_id=p.id,
        seq=seq,
        spec=raw,
        config_hash=spec.config_hash(),
        offline_hash=spec.config_hash("offline"),
        note=note,
    )
    s.add(v)
    s.flush()
    return v


def refuse_experimental(before: dict[str, Any] | None, after: dict[str, Any]) -> None:
    """자동으로 찾은 후보가 새로 켠 실험 규칙이 있으면 적용하지 않는다. 사람이 이미 켜 둔 규칙은 그대로 둔다."""
    added = answer_policy.switched_on(after) - (answer_policy.switched_on(before) if before else frozenset())
    if added:
        raise DomainError(
            "EXPERIMENTAL_NOT_ADOPTABLE",
            "실험 중인 답변 규칙을 켠 후보는 자동으로 적용하지 않아요. 구성 화면에서 직접 켜세요",
            status_code=409,
            details={"rules": sorted(added)},
        )


def require_manual_activation_allowed(s: Session, pid: str, version_id: str) -> None:
    comparisons = s.scalars(select(Job).where(Job.project_id == pid, Job.kind == "learning.compare"))
    for job in comparisons:
        if version_id not in job.params.get("version_ids", []):
            continue
        exp = s.get(ExperimentRow, job.params.get("experiment_id"))
        if exp is not None and exp.project_id == pid and exp.limits.get("cycle_root_id"):
            raise DomainError(
                "CYCLE_REVIEW_REQUIRED", "반복 개선 후보는 별도 검증과 승인으로만 적용하세요", status_code=409
            )
        run = s.get(ResearchRunRow, exp.limits.get("research_run_id") or "") if exp is not None else None
        adopted = run is not None and (run.state.get("adoption") or {}).get("active_version_id") == version_id
        if run is not None and run.project_id == pid and not adopted:  # 한 번 승인한 버전은 다시 적용할 수 있다
            raise DomainError(
                "RESEARCH_REVIEW_REQUIRED", "연구 후보는 연구 에이전트 화면에서 승인하세요", status_code=409
            )


def activate(
    s: Session,
    pid: str,
    pl: str,
    version_id: str,
    *,
    source: str = "builder",
    accept: Collection[str] = (),
    **evidence: Any,
) -> Pipeline:
    """활성 버전을 바꾸는 한 곳. 나빠진 구성은 어느 화면이나 API로 와도 여기서 막힌다(application.adoption)."""
    from . import adoption

    final_test.lock(s)
    p = get_pipeline(s, pid, pl)
    s.refresh(p)  # 잠금을 기다리는 동안 다른 요청이 먼저 바꿨을 수 있다
    v = s.get(PipelineVersion, version_id)
    if v is None or v.pipeline_id != p.id:
        raise NotFoundError("버전")
    if p.active_version_id == v.id:
        return p
    require_manual_activation_allowed(s, pid, v.id)
    previous = p.active_version_id
    verdict = adoption.authorize(s, pid, v, previous, source, accept=accept, **evidence)
    p.active_version_id = v.id
    adoption.applied(s, pid, v, previous, source, verdict, accept)
    return p


# ---------------------------------------------------------------- 색인


def latest_snapshot(s: Session, pid: str) -> Snapshot:
    snap = snapshots.latest_regular(s, pid)
    if snap is None:
        raise DomainError(
            "SNAPSHOT_REQUIRED", "스냅샷이 없어요 — 자료 화면에서 스냅샷을 먼저 만드세요", status_code=422
        )
    return snap


def resolve_snapshot(s: Session, pid: str, spec: PipelineSpec, snapshot_id: str | None) -> Snapshot:
    sid = (
        snapshot_id or next((n.params.get("snapshot_id") for n in spec.nodes if n.type == "source.snapshot"), "") or ""
    )
    if not sid:
        return latest_snapshot(s, pid)
    snap = s.get(Snapshot, sid)
    if snap is None or snap.project_id != pid:
        raise NotFoundError("스냅샷")
    return snap


def corpus_of(s: Session, snap: Snapshot, files: FileStore | None = None) -> list[engine.ChunkRecord]:
    names = dict(s.execute(select(Document.id, Document.name).where(Document.project_id == snap.project_id)).all())
    rows = s.scalars(
        select(Chunk).where(Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash)
    ).all()
    # 표·필드 셀 근거(신뢰도·검증·사람 검토 보류)를 블록 메타에서 청크 범위로 옮긴다.
    # 블록은 원문 위치 순서라 끝 위치로 이분 탐색한다. 셀이 많은 엑셀에서 청크 × 셀을 모두 견주지 않는다.
    marked: dict[str, list[tuple[int, int, list[dict[str, Any]], str | None]]] = {}
    if files is not None:
        for rev_id in snap.revision_ids:
            found: list[tuple[int, int, list[dict[str, Any]], str | None]] = []
            for block in snapshots.read_blocks(files, snap.project_id, rev_id):
                loc = block.get("locator") or {}
                meta = block.get("meta")
                if not isinstance(meta, dict):
                    continue
                raw = meta.get("cells")
                cells = [c for c in raw if isinstance(c, dict) and c.get("address")] if isinstance(raw, list) else []
                # OCR·비전 모델이 읽은 글. 원본 이미지와 대조한 적이 없다는 사실을 청크까지 옮긴다.
                reader = str(meta.get("source") or "unknown") if meta.get("verified") is False else None
                if not cells and reader is None:
                    continue
                start, end = loc.get("char_start"), loc.get("char_end")
                if not isinstance(start, int) or not isinstance(end, int):
                    continue
                found.append((start, end, cells, reader))
            if found:
                marked[rev_id] = sorted(found, key=lambda x: (x[0], x[1]))
    ends = {rev: list(accumulate((x[1] for x in found), max)) for rev, found in marked.items()}
    # 점수가 같으면 색인에 넣은 순서로 정렬된다. 임의로 만든 ID가 아니라 문서 이름과 위치로 순서를 정한다.
    rows = sorted(rows, key=lambda c: (names.get(c.document_id) or "", c.document_id, c.seq))

    def extra(c: Chunk) -> dict[str, Any]:
        found = marked.get(c.revision_id)
        if not found:
            return {}
        cells: list[dict[str, Any]] = []
        reader: str | None = None
        for start, end, block_cells, source in found[bisect_right(ends[c.revision_id], c.char_start) :]:
            if start >= c.char_end:
                break
            if end > c.char_start:
                cells.extend(block_cells)
                reader = reader or source
        return ({"cells": cells} if cells else {}) | ({"machine_read": reader} if reader else {})

    return [
        engine.ChunkRecord(
            c.id,
            c.text,
            {
                "document_id": c.document_id,
                "document": names.get(c.document_id),
                "page": c.page,
                "revision_id": c.revision_id,
                "seq": c.seq,
            }
            | extra(c),
        )
        for c in rows
    ]


def find_index(s: Session, pid: str, snapshot_id: str, offline_hash: str) -> IndexRow | None:
    rows = s.scalars(
        select(IndexRow)
        .where(
            IndexRow.project_id == pid,
            IndexRow.snapshot_id == snapshot_id,
            IndexRow.offline_hash == offline_hash,
            IndexRow.status == "ready",
        )
        .order_by(IndexRow.created_at.desc())
    )
    return next((r for r in rows if not legacy_e5(r)), None)


def legacy_e5(row: IndexRow) -> bool:
    return any(m.get("model_id") == model_library.LEGACY_MODEL_ID for m in row.models)


def request_index(s: Session, pid: str, raw_spec: dict[str, Any], snapshot_id: str | None) -> dict[str, Any]:
    spec = parse_spec(raw_spec)
    issues = validate_spec(spec)
    if issues:
        raise DomainError("SPEC_INVALID", "검증 오류를 먼저 고치세요", status_code=422, details={"issues": issues})
    snap = resolve_snapshot(s, pid, spec, snapshot_id)
    existing = find_index(s, pid, snap.id, spec.config_hash("offline"))
    if existing:
        return {"index_id": existing.id, "job_id": None, "reused": True}
    row = IndexRow(
        id=jobs.new_id("idx"),
        project_id=pid,
        snapshot_id=snap.id,
        offline_hash=spec.config_hash("offline"),
        offline_spec=raw_spec,
        status="building",
        models=[],
        chunk_count=0,
    )
    s.add(row)
    s.flush()
    job = jobs.submit(s, pid, "index.build", {"index_id": row.id})
    row.job_id = job.id
    return {"index_id": row.id, "job_id": job.id, "reused": False}


def _key(index_id: str, name: str) -> str:
    return f"indexes/{index_id}/{name}"


@jobs.handler("index.build")
def _build(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="index")
    with ctx.db.session() as s:
        row = s.get(IndexRow, ctx.params["index_id"])
        assert row is not None
        spec = PipelineSpec.model_validate(row.offline_spec)
        snap = s.get(Snapshot, row.snapshot_id)
        assert snap is not None
        try:
            snapshots.verify_provenance(s, files, snap)
        except DomainError:
            # 세션이 rollback되지 않도록 오류 상태 기록은 아래 job 오류 처리와 분리한다.
            row.status = "failed"
            s.commit()
            raise
        corpus = corpus_of(s, snap, files)
        # 기존 프로젝트의 최근 준비 완료 색인만 참조한다. 다른 프로젝트·실패 색인은 사용하지 않는다.
        prior = list(
            s.scalars(
                select(IndexRow)
                .where(IndexRow.project_id == ctx.project_id, IndexRow.status == "ready", IndexRow.id != row.id)
                .order_by(IndexRow.created_at.desc(), IndexRow.id.desc())
                .limit(3)
            )
        )
    if not corpus:
        raise DomainError("SNAPSHOT_EMPTY", "스냅샷에 청크가 없어요", stage="index", retryable=False)
    art = engine.new_artifacts(spec, corpus)
    reuse_stats: dict[str, dict[str, Any]] = {}
    wanted = {c.text for c in corpus}
    try:
        for nid in ctx.items(engine.offline_order(spec)):  # 노드 단위 진행·취소·체크포인트
            node = next(n for n in spec.nodes if n.id == nid)
            if node.type != "index.dense":
                engine.build_node(spec, nid, art, embedder_factory)
                continue
            model = embedder_factory(str(node.params.get("embedder", model_library.MODEL)))
            reuse = PassageReuse(model, wanted)
            for previous in prior:
                matches = [
                    m
                    for m in previous.models
                    if m.get("kind") == "dense"
                    and (m.get("model_id"), m.get("revision"), m.get("dim"))
                    == (model.model_id, model.revision, model.dim)
                ]
                if not matches:
                    continue
                try:
                    old_corpus = json.loads(files.get(ctx.project_id, _key(previous.id, "corpus.json")))
                    texts = {c["id"]: c["text"] for c in old_corpus}
                    for m in matches:
                        vi = index_from_bytes(files.get(ctx.project_id, _key(previous.id, f"{m['node']}.dense.npz")))
                        if set(vi.ids) == set(texts):
                            reuse.seed(vi, texts)
                except (OSError, StorageError, ValueError, KeyError, TypeError):
                    # 재사용 불가한 이전 산출물은 새 임베딩으로 대체한다.
                    continue
                if wanted <= reuse.cached.keys():
                    break
            engine.build_node(spec, nid, art, lambda _name, reuse=reuse: reuse)
            reuse_stats[nid] = reuse.stats()
            ctx.event("log", f"{nid}: 변경분 임베딩", reuse_stats[nid])
    except Exception:
        with ctx.db.session() as s:
            r = s.get(IndexRow, ctx.params["index_id"])
            if r:
                r.status = "failed"
        raise
    models = save_artifacts(files, ctx.project_id, ctx.params["index_id"], art)
    for m in models:
        if m["node"] in reuse_stats:
            m.update(reuse_stats[m["node"]])
    with ctx.db.session() as s:
        r = s.get(IndexRow, ctx.params["index_id"])
        assert r is not None
        r.status, r.models, r.chunk_count = "ready", models, len(corpus)
    ctx.event("log", f"색인 완료 — 청크 {len(corpus)}개, 산출물 {len(models)}개")


def save_artifacts(files: FileStore, pid: str, index_id: str, art: engine.Artifacts) -> list[dict[str, Any]]:
    """일반 구축과 최적화에서 동일한 산출물 저장 형식을 공유한다."""
    models = []
    for nid, bm in art.bm25.items():
        files.put(pid, _key(index_id, f"{nid}.bm25.json"), bm.to_json().encode("utf-8"))
        models.append(
            {"node": nid, "kind": "bm25", "tokenizer": bm.tokenizer_name, "tokenizer_version": bm.tokenizer_version}
        )
    for nid, sx in art.sparse.items():
        files.put(pid, _key(index_id, f"{nid}.sparse.json"), sx.to_json().encode("utf-8"))
        models.append(
            {"node": nid, "kind": "sparse", "tokenizer": sx.tokenizer_name, "tokenizer_version": sx.tokenizer_version}
        )
    for nid, vi in art.dense.items():
        files.put(pid, _key(index_id, f"{nid}.dense.npz"), index_to_bytes(vi))
        models.append({"node": nid, "kind": "dense", "model_id": vi.model_id, "revision": vi.revision, "dim": vi.dim})
    for nid, graph in art.graphs.items():
        files.put(pid, _key(index_id, artifacts.file_name(nid, "graph")), evidence_graph.encode_edges(graph))
        models.append({"node": nid, "kind": "graph", "edges": sum(len(links) for links in graph.values())})
    files.put(
        pid,
        _key(index_id, "corpus.json"),
        json.dumps(
            [{"id": c.id, "text": c.text, "meta": c.meta} for c in art.corpus.values()], ensure_ascii=False
        ).encode("utf-8"),
    )
    return models


KEEP_INDEXES = 2  # 비교하는 두 구성의 색인을 메모리에 둔다
KEEP_BYTES = 256 * 1024 * 1024  # 이보다 큰 색인은 매번 파일에서 읽는다
_loaded: OrderedDict[tuple[Any, ...], engine.Artifacts] = OrderedDict()
_loaded_lock = Lock()


def _file_state(files: LocalFileStore, row: IndexRow) -> tuple[Any, ...] | None:
    """산출물 파일의 지금 상태. 내용이 바뀌거나 파일을 바꿔 놓으면 달라진다."""
    names = [artifacts.file_name(m["node"], m["kind"]) for m in row.models] + ["corpus.json"]
    try:
        found = [files.stat(row.project_id, _key(row.id, n)) for n in names]
    except (OSError, KeyError):
        return None
    return None if sum(x[1] for x in found) > KEEP_BYTES else tuple(found)


def load_artifacts(files: FileStore, row: IndexRow, *, fingerprint: bool = False) -> engine.Artifacts:
    """색인 산출물 읽기. 로컬에서는 파일이 그대로면 직전에 읽은 색인을 다시 쓴다(질문마다 다시 풀지 않는다)."""
    state = _file_state(files, row) if isinstance(files, LocalFileStore) else None
    if state is None or not isinstance(files, LocalFileStore):
        return _read_artifacts(files, row, fingerprint)
    models = json.dumps(row.models, sort_keys=True)
    key = (str(files.root), row.project_id, row.id, row.offline_hash, models, fingerprint, state)
    with _loaded_lock:
        art = _loaded.get(key)
        if art is not None:
            _loaded.move_to_end(key)
    if art is None:
        art = _read_artifacts(files, row, fingerprint)
        with _loaded_lock:
            for old in [k for k in _loaded if k[:3] == key[:3] and k[5] == fingerprint]:
                del _loaded[old]  # 파일이 바뀐 이전 상태
            _loaded[key] = art
            while len(_loaded) > KEEP_INDEXES:
                _loaded.popitem(last=False)
    # 받는 쪽이 묶음을 바꿔도(최적화가 색인을 갈아 끼울 때) 보관한 것은 그대로 둔다.
    return replace(
        art,
        bm25=dict(art.bm25),
        dense=dict(art.dense),
        sparse=dict(art.sparse),
        corpus=dict(art.corpus),
        graphs=dict(art.graphs),
        graph_titles={},
    )


def _read_artifacts(files: FileStore, row: IndexRow, fingerprint: bool) -> engine.Artifacts:
    """내보낸 패키지와 같은 함수(runtime.artifacts.load)를 쓴다."""
    art = artifacts.load(
        lambda name: files.get(row.project_id, _key(row.id, name)),
        row.models,
        row.offline_hash,
        fingerprint=fingerprint,
    )
    if isinstance(files, BlobFileStore) and files.db is not None:
        from ..storage.pg_vectors import RemoteIndex

        art.dense = {
            nid: RemoteIndex.from_index(idx, files.db, row.project_id, row.id, nid) for nid, idx in art.dense.items()
        }
    return art


def index_out(r: IndexRow) -> dict[str, Any]:
    return {
        "id": r.id,
        "snapshot_id": r.snapshot_id,
        "offline_hash": r.offline_hash,
        "status": "model_missing" if r.status == "ready" and legacy_e5(r) else r.status,
        "models": r.models,
        "chunk_count": r.chunk_count,
        "job_id": r.job_id,
        "created_at": r.created_at,
    }


# ---------------------------------------------------------------- dry-run


def dry_run(
    s: Session, files: FileStore, pid: str, raw_spec: dict[str, Any], question: str, snapshot_id: str | None = None
) -> dict[str, Any]:
    spec = parse_spec(raw_spec)
    issues = validate_spec(spec)
    base = {
        "config_hash": spec.config_hash(),
        "offline_hash": spec.config_hash("offline"),
        "issues": issues,
        "order": spec.topological_order(),
    }
    if issues:
        return {**base, "status": "invalid"}
    snap = resolve_snapshot(s, pid, spec, snapshot_id)
    row = find_index(s, pid, snap.id, spec.config_hash("offline"))
    if row is None:
        return {
            **base,
            "status": "needs_index",
            "snapshot_id": snap.id,
            "message": "구축 레인에 맞는 색인이 없어요 — 색인을 만들면 바로 실행할 수 있어요",
        }
    art = load_artifacts(files, row)
    try:
        cands, stages, notes = engine.run_online(spec, art, question, embedder_factory, cross_encoder=cross_factory)
    except IndexMismatchError as e:
        raise DomainError("INDEX_MODEL_MISMATCH", str(e), stage="retrieve.dense", status_code=409) from e
    except SpecError as e:
        raise DomainError("SPEC_INVALID", str(e), status_code=422, details={"issues": e.issues}) from e
    return {
        **base,
        "status": "ok",
        "snapshot_id": snap.id,
        "index_id": row.id,
        "stages": [
            {
                "name": st.name,
                "latency_ms": st.latency_ms,
                "candidates": [
                    {
                        "chunk_id": c.chunk_id,
                        "rank": c.rank,
                        "score": round(c.score, 6),
                        "score_type": c.score_type.value,
                        "text": art.corpus[c.chunk_id].text[:300],
                        "meta": art.corpus[c.chunk_id].meta,
                    }
                    for c in st.candidates
                ],
            }
            for st in stages
        ],
        "candidates": [c.chunk_id for c in cands],
        "stage_timings": evidence_receipt.stage_timings(stages),
        "filter_dropped": [n for n in notes if n["kind"] == "filter_dropped"],
        "queries": next((n["queries"] for n in notes if n["kind"] == "queries"), [question]),
        "expansions": [g for n in notes if n["kind"] == "expansions" for g in n["groups"]],
    }


def node_types() -> list[dict[str, Any]]:
    return [
        {
            "type": n.type,
            "lane": n.lane,
            "label": n.label,
            "description": n.description,
            "inputs": list(n.inputs),
            "output": n.output,
            "glossary": n.glossary,
            "params_schema": n.schema(),
        }
        for n in REGISTRY.values()
    ]
