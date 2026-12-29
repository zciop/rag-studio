"""자료·Job 테이블(STEP 03). 모든 행은 project_id를 가진다(절대 규칙 5)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utcnow


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    current_revision_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DocumentRevision(Base):
    """원문·파싱 리비전. 완료된 파싱은 불변이며 재파싱은 새 리비전이다."""

    __tablename__ = "document_revisions"
    __table_args__ = (Index("ix_revision_project_sha", "project_id", "sha256"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    document_id: Mapped[str] = mapped_column(String(40), ForeignKey("documents.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # pdf | docx | txt | md | csv | json
    storage_key: Mapped[str] = mapped_column(String(400))
    parse_status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|parsed|needs_ocr|error
    parse_error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    parser: Mapped[str | None] = mapped_column(String(60), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parse_options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    text_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 0004: 정규화 텍스트 해시
    minhash: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)  # 0004: 유사 문서 감지
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    progress_done: Mapped[int] = mapped_column(Integer, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, default=0)
    failed_items: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    retry_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(40), ForeignKey("jobs.id"), index=True)
    project_id: Mapped[str] = mapped_column(String(40), index=True)
    type: Mapped[str] = mapped_column(String(16))  # progress | log | status
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JobCheckpointRow(Base):
    __tablename__ = "job_checkpoints"

    job_id: Mapped[str] = mapped_column(String(40), ForeignKey("jobs.id"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), index=True)
    cursor: Mapped[str | None] = mapped_column(String(200), nullable=True)
    done_keys: Mapped[list[str]] = mapped_column(JSON, default=list)
    partial_ref: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Chunk(Base):
    """청크: (리비전, 청킹 설정 hash)별로 한 벌. 내용은 정규화 텍스트 범위 그대로."""

    __tablename__ = "chunks"
    __table_args__ = (UniqueConstraint("revision_id", "config_hash", "seq", name="uq_chunk_rev_cfg_seq"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    document_id: Mapped[str] = mapped_column(String(40), index=True)
    revision_id: Mapped[str] = mapped_column(String(40), ForeignKey("document_revisions.id"), index=True)
    config_hash: Mapped[str] = mapped_column(String(64), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)


class SourceIntake(Base):
    """올린 파일 하나의 접수 결과. 문서로 남지 않는 거부·중복 파일도 센다."""

    __tablename__ = "source_intakes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(16))  # accepted | duplicate | rejected
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QualityIssue(Base):
    __tablename__ = "quality_issues"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    document_id: Mapped[str] = mapped_column(String(40), index=True)
    revision_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(8))  # warn | error
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(40), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Snapshot(Base):
    """불변 스냅샷: 리비전 목록 + 청킹 설정. 수정 API 없음."""

    __tablename__ = "snapshots"
    __table_args__ = (UniqueConstraint("project_id", "seq", name="uq_snapshot_project_seq"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    revision_ids: Mapped[list[str]] = mapped_column(JSON)
    chunk_config: Mapped[dict[str, Any]] = mapped_column(JSON)
    chunk_config_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    provenance_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer)
    excluded: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Pipeline(Base):
    """프로젝트의 파이프라인. 초안만 수정 가능하고(etag로 동시 수정 방지), 버전은 불변."""

    __tablename__ = "pipelines"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    draft_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    draft_etag: Mapped[int] = mapped_column(Integer, default=1)
    active_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PipelineVersion(Base):
    __tablename__ = "pipeline_versions"
    __table_args__ = (UniqueConstraint("pipeline_id", "seq", name="uq_pipeline_version_seq"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    pipeline_id: Mapped[str] = mapped_column(String(40), ForeignKey("pipelines.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    config_hash: Mapped[str] = mapped_column(String(64))
    offline_hash: Mapped[str] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IndexRow(Base):
    """색인: (스냅샷, 구축 레인 hash)별 산출물. 모델 ID·revision·차원을 기록해 불일치를 막는다."""

    __tablename__ = "indexes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    snapshot_id: Mapped[str] = mapped_column(String(40), index=True)
    offline_hash: Mapped[str] = mapped_column(String(64), index=True)
    offline_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="building")  # building | ready | failed | model_missing
    models: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunRow(Base):
    """실행 기록(Run·Trace). 수정하지 않고 추가만 한다. payload는 domain.schemas.Run JSON."""

    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    group_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    target: Mapped[str] = mapped_column(String(80))
    config_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    answer_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Dataset(Base):
    """평가셋 버전. frozen=True면 수정 불가(새 버전으로 잠그기)."""

    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("project_id", "name", "version", name="uq_dataset_name_version"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=1)
    frozen: Mapped[bool] = mapped_column(default=False)
    parent_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    split_seed: Mapped[int] = mapped_column(Integer, default=42)
    split_policy: Mapped[str] = mapped_column(String(16), default="internal", server_default="internal")
    generation_history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, server_default="[]")
    import_manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvalCaseRow(Base):
    __tablename__ = "eval_cases"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    dataset_id: Mapped[str] = mapped_column(String(40), ForeignKey("datasets.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_split: Mapped[str | None] = mapped_column(String(8), nullable=True)
    answer_only: Mapped[bool] = mapped_column(default=False)
    answerable: Mapped[bool] = mapped_column(default=True)
    gold_locators: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    reference_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    qtype: Mapped[str | None] = mapped_column(String(40), nullable=True)
    group_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    split: Mapped[str | None] = mapped_column(String(8), nullable=True)  # train | dev | test
    origin: Mapped[str] = mapped_column(String(16), default="human")  # human | generated | imported
    review_status: Mapped[str] = mapped_column(String(16), default="draft")  # draft | reviewed | excluded
    exclude_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvaluationRow(Base):
    """평가 실행(EvaluationRun, P12·P13). 조건을 고정 저장하고 결과(MetricResult)는 끝날 때 채운다."""

    __tablename__ = "evaluations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    dataset_id: Mapped[str] = mapped_column(String(40), ForeignKey("datasets.id"), index=True)
    split: Mapped[str | None] = mapped_column(String(8), nullable=True)
    target: Mapped[str] = mapped_column(String(80))  # pipeline_version_id
    config_hash: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(String(40))
    index_id: Mapped[str] = mapped_column(String(40))
    mode: Mapped[str] = mapped_column(String(16))  # retrieve | answer
    k: Mapped[int] = mapped_column(Integer)
    metrics: Mapped[list[str]] = mapped_column(JSON, default=list)
    metric_def_version: Mapped[str] = mapped_column(String(16))
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    preflight: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    case_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    results: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvaluationGate(Base):
    """평가 접수 직렬화: test 사용 이력 검사와 예약을 같은 트랜잭션에 둔다."""

    __tablename__ = "evaluation_gate"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer, default=0)


class FinalTestUse(Base):
    """프로젝트 안의 평가셋 및 정규화 질문별 최종 사용 예약. 자동 해제하지 않는다."""

    __tablename__ = "final_test_uses"

    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    evaluation_id: Mapped[str] = mapped_column(String(40), ForeignKey("evaluations.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OptimizationRow(Base):
    """조건·탐색 공간·실제 문항별 결과를 저장하는 최적화 실행."""

    __tablename__ = "optimizations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    results: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    applied_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExternalConnection(Base):
    """외부 RAG 읽기 전용 연결. 키 값이 아닌 환경 변수 이름만 저장한다."""

    __tablename__ = "external_connections"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    capability: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OfficialScoreRow(Base):
    """공식 지표의 로컬 실행 기록. Studio 지표와 섞지 않는다."""

    __tablename__ = "official_scores"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductContractRow(Base):
    """제품 계약 버전(목적·사용자·자료·성공 조건·공식 평가 규격). 수정하지 않고 새 버전을 추가한다."""

    __tablename__ = "product_contracts"
    __table_args__ = (UniqueConstraint("project_id", "seq", name="uq_product_contract_seq"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResearchRunRow(Base):
    """연구 에이전트 실행(P0-03). 시작할 때 정한 조건(config)은 바꾸지 않고 진행 상태만 갱신한다."""

    __tablename__ = "research_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # improve | diagnose
    status: Mapped[str] = mapped_column(String(24), index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ResearchStepRow(Base):
    """연구 단계 기록(추가 전용). source로 규칙·Mock·로컬 모델·외부 모델·실측 엔진을 구분한다."""

    __tablename__ = "research_steps"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_research_step_seq"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_runs.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(24))
    source: Mapped[str] = mapped_column(String(16))  # engine | rules | mock | local | external
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    model: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceFeed(Base):
    """프로젝트 밖의 자료를 읽기 전용으로 가져오는 연결(웹 주소 목록·커넥터). 키 값은 저장하지 않는다."""

    __tablename__ = "source_feeds"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    provider: Mapped[str] = mapped_column(String(16))  # web | tavily | folder | composio
    name: Mapped[str] = mapped_column(String(100))
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16))  # active | disconnected | permission
    last_sync: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceItem(Base):
    """가져온 자료 하나의 지금 상태. 원문은 문서 리비전에 있고 여기에는 출처와 해시만 둔다."""

    __tablename__ = "source_items"
    __table_args__ = (UniqueConstraint("feed_id", "key", name="uq_source_item_key"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    feed_id: Mapped[str] = mapped_column(String(40), ForeignKey("source_feeds.id"), index=True)
    key: Mapped[str] = mapped_column(String(64))  # 원본 식별자(주소·파일 ID)의 해시
    origin: Mapped[str] = mapped_column(String(2000))
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    version: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(40), ForeignKey("documents.id"), nullable=True, index=True)
    # 내용이 같아 다른 문서를 가리키기만 한다. 그 문서에는 새 리비전을 올리지 않는다.
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(16))  # current | missing | error | removed
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceChange(Base):
    """동기화에서 달라진 것만 남기는 기록(추가 전용)."""

    __tablename__ = "source_changes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(40), ForeignKey("source_items.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # new | changed | reverted | missing | returned | error
    before_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    after_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CaseResultRow(Base):
    """평가 문항 결과(CaseResult). 평가·문항 쌍마다 하나(재시도 시 이어서 실행)."""

    __tablename__ = "case_results"
    __table_args__ = (UniqueConstraint("evaluation_id", "case_id", name="uq_case_result"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    evaluation_id: Mapped[str] = mapped_column(String(40), ForeignKey("evaluations.id"), index=True)
    case_id: Mapped[str] = mapped_column(String(40))
    seq: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    failed: Mapped[bool] = mapped_column(default=False)  # 실행 실패(오류·시간 초과) → 0점
    failure_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    answer_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cause: Mapped[str | None] = mapped_column(String(24), nullable=True)
    diagnosis: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confirmed_cause: Mapped[str | None] = mapped_column(String(24), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExperimentRow(Base):
    """실험(P15): 비교 조건을 고정한다. 후보는 같은 조건의 평가 실행으로만 들어온다."""

    __tablename__ = "experiments"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    dataset_id: Mapped[str] = mapped_column(String(40), ForeignKey("datasets.id"))
    split: Mapped[str | None] = mapped_column(String(8), nullable=True)
    snapshot_id: Mapped[str] = mapped_column(String(40))
    mode: Mapped[str] = mapped_column(String(16))
    k: Mapped[int] = mapped_column(Integer)
    metrics: Mapped[list[str]] = mapped_column(JSON, default=list)
    metric_def_version: Mapped[str] = mapped_column(String(16))
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    seed: Mapped[int] = mapped_column(Integer, default=42)
    primary_metric: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExperimentCandidateRow(Base):
    """실험 후보: 구성 버전 + 그 조건으로 실행한 평가. 다시 실행하면 새 행(이전 결과는 남긴다)."""

    __tablename__ = "experiment_candidates"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    experiment_id: Mapped[str] = mapped_column(String(40), ForeignKey("experiments.id"), index=True)
    label: Mapped[str] = mapped_column(String(8))
    version_id: Mapped[str] = mapped_column(String(40))
    evaluation_id: Mapped[str] = mapped_column(String(40), ForeignKey("evaluations.id"))
    rerun_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExportRow(Base):
    """내보내기(P19): 구성 버전 + 스냅샷 색인으로 만든 독립 실행 패키지와 검증 결과."""

    __tablename__ = "exports"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    version_id: Mapped[str] = mapped_column(String(40))
    snapshot_id: Mapped[str] = mapped_column(String(40))
    index_id: Mapped[str] = mapped_column(String(40))
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|built|failed|verified|verify_failed
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdoptionEvent(Base):
    """구성 적용의 감사 기록(추가 전용): 승인·거절·적용·차단·되돌리기와 그때의 판정·근거."""

    __tablename__ = "adoption_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    action: Mapped[str] = mapped_column(String(16))  # approve | reject | apply | blocked | rollback | baseline
    source: Mapped[str] = mapped_column(String(24))
    version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    previous_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PurposeSession(Base):
    """목적을 묻고 답한 대화. 답하지 않은 항목은 answers에 없고 UNKNOWN으로 보인다."""

    __tablename__ = "purpose_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    status: Mapped[str] = mapped_column(String(16))  # open | cancelled | completed
    revision: Mapped[int] = mapped_column(Integer, default=0)  # 두 창에서 함께 고치는 것을 막는다
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ToolRun(Base):
    """작업 도구 실행. 결과 항목은 모두 원문 위치를 가지고, 근거가 없는 항목은 held에만 남는다."""

    __tablename__ = "tool_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    tool_id: Mapped[str] = mapped_column(String(40))
    tool_version: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # queued | running | succeeded | partial | failed | cancelled
    run_mode: Mapped[str] = mapped_column(String(16))
    snapshot_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    answer_rules_version: Mapped[str] = mapped_column(String(16))
    input: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    held: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    attempts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # 복습 문제를 푼 기록
    job_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HumanStudyRow(Base):
    """v6 사람 참여 평가(인수 측정). 프로토콜은 시작할 때 정하고 바꾸지 않는다.

    real_people은 닫을 때 소유자가 확인한다.
    """

    __tablename__ = "human_studies"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    kit: Mapped[str] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(String(200))
    protocol: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16))  # open | closed
    real_people: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HumanResponseRow(Base):
    """참여자 응답 하나. 참여자는 가명 번호만 쓴다(이름·연락처를 받지 않음)."""

    __tablename__ = "human_responses"
    __table_args__ = (UniqueConstraint("study_id", "participant", "item_id", "rater", name="uq_human_response"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), ForeignKey("projects.id"), index=True)
    study_id: Mapped[str] = mapped_column(String(40), ForeignKey("human_studies.id"), index=True)
    participant: Mapped[str] = mapped_column(String(64))
    item_id: Mapped[str] = mapped_column(String(80))
    rater: Mapped[str] = mapped_column(String(8), default="")
    answer: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
