"""RAG Studio 핵심 계약 스키마 (schema_version 1).

PLAN.md PART 11 'PipelineSpec', PART 12 '내부 JSON 스키마', PART 09 '지표 정의와 분모 정책'이 원천이다.
이 모듈의 모델이 API·엔진·내보내기의 단일 원천이며, docs/contracts/*.schema.json 은 여기서 생성한다.

표시 규칙(CLAUDE.md 절대 규칙 2): 미측정은 '—', 미지원은 'N/A', 실패는 0점. 셋을 섞지 않는다.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .evidence import CellEvidence, CellRef

SCHEMA_VERSION = 1
NOT_MEASURED = "—"
NOT_SUPPORTED = "N/A"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------- 원문 위치


class Locator(_Model):
    """정답 근거·인용·청크의 원문 범위. 청크 ID가 아니라 원문 위치로 저장한다(절대 규칙 4)."""

    document_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1, description="1부터 시작. 쪽 개념이 없는 형식은 null")
    char_start: int = Field(ge=0, description="리비전 정규화 텍스트 기준 시작 오프셋(포함)")
    char_end: int = Field(gt=0, description="끝 오프셋(제외)")

    @model_validator(mode="after")
    def _range(self) -> Locator:
        if self.char_end <= self.char_start:
            raise ValueError("char_end는 char_start보다 커야 합니다")
        return self

    def overlap(self, other: Locator) -> int:
        """같은 리비전에서 겹치는 글자 수. 다른 리비전이면 0."""
        if (self.document_id, self.revision_id) != (other.document_id, other.revision_id):
            return 0
        return max(0, min(self.char_end, other.char_end) - max(self.char_start, other.char_start))

    def matches(self, other: Locator, min_ratio: float = 0.0) -> bool:
        """gold 매핑 규칙: 기본 1자 이상 겹치면 찾은 것으로 본다. min_ratio는 gold 길이 대비 비율."""
        ov = self.overlap(other)
        if ov <= 0:
            return False
        return ov / (self.char_end - self.char_start) >= min_ratio


# ---------------------------------------------------------------- PipelineSpec


class NodeSpec(_Model):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    type: str = Field(pattern=r"^[a-z]+(\.[a-z0-9_]+)+$", description="예: chunk.paragraph, retrieve.hybrid")
    params: dict[str, Any] = Field(default_factory=dict)


class Lanes(_Model):
    offline: list[str] = Field(default_factory=list, description="구축 레인 노드 ID(색인까지)")
    online: list[str] = Field(default_factory=list, description="질문 레인 노드 ID")


class PipelineSpec(_Model):
    """Builder 캔버스가 저장하고, 엔진과 내보내기 패키지가 그대로 읽는 단일 실행 명세."""

    schema_version: Literal[1] = SCHEMA_VERSION
    nodes: list[NodeSpec]
    edges: list[tuple[str, str]] = Field(default_factory=list)
    lanes: Lanes

    @model_validator(mode="after")
    def _graph(self) -> PipelineSpec:
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("노드 ID가 중복되었습니다")
        known = set(ids)
        for a, b in self.edges:
            if a not in known or b not in known:
                raise ValueError(f"없는 노드를 잇는 간선: {a}→{b}")
            if a == b:
                raise ValueError(f"자기 자신으로 가는 간선: {a}")
        if len(self.edges) != len(set(self.edges)):
            raise ValueError("같은 연결이 중복되었습니다")
        lane_ids = self.lanes.offline + self.lanes.online
        if len(lane_ids) != len(set(lane_ids)) or set(lane_ids) != known:
            raise ValueError("모든 노드는 정확히 하나의 레인에 있어야 합니다")
        if set(lane_ids) - known:
            raise ValueError(f"레인에 없는 노드: {sorted(set(lane_ids) - known)}")
        if set(self.lanes.offline) & set(self.lanes.online):
            raise ValueError("한 노드가 두 레인에 동시에 있을 수 없습니다")
        self.topological_order()  # 순환이면 ValueError
        return self

    def topological_order(self) -> list[str]:
        indeg = {n.id: 0 for n in self.nodes}
        out: dict[str, list[str]] = {n.id: [] for n in self.nodes}
        for a, b in self.edges:
            out[a].append(b)
            indeg[b] += 1
        ready = sorted(k for k, v in indeg.items() if v == 0)
        order: list[str] = []
        while ready:
            cur = ready.pop(0)
            order.append(cur)
            for nxt in sorted(out[cur]):
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    ready.append(nxt)
            ready.sort()
        if len(order) != len(self.nodes):
            raise ValueError("파이프라인에 순환이 있습니다")
        return order

    def canonical_json(self, lane: Literal["offline", "online"] | None = None) -> str:
        """정규화 JSON. 키 정렬·노드 ID 정렬·간선 정렬로 저장 순서와 무관하게 같은 문자열을 만든다."""
        data = self.model_dump(mode="json")
        nodes = sorted(data["nodes"], key=lambda n: n["id"])
        edges = sorted(tuple(e) for e in data["edges"])
        if lane is not None:
            keep = set(getattr(self.lanes, lane))
            nodes = [n for n in nodes if n["id"] in keep]
            edges = [e for e in edges if e[0] in keep and e[1] in keep]
            data = {"schema_version": data["schema_version"], "lane": lane, "nodes": nodes, "edges": edges}
        else:
            data = {**data, "nodes": nodes, "edges": edges, "lanes": {k: sorted(v) for k, v in data["lanes"].items()}}
        return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def config_hash(self, lane: Literal["offline", "online"] | None = None) -> str:
        """정규화 JSON의 SHA-256. offline 레인 hash가 바뀌면 재색인이 필요하다."""
        return hashlib.sha256(self.canonical_json(lane).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- Run · Trace · Citation


class RunKind(StrEnum):
    QUERY = "query"
    EVAL_CASE = "eval_case"
    EXTERNAL = "external"


class RunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    PARTIAL = "partial"
    CANCELLED = "cancelled"


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    ABSTAINED = "abstained"  # 근거 부족으로 보류
    ERROR = "error"  # 시간 초과·오류는 보류로 세지 않는다


class ScoreType(StrEnum):
    BM25 = "bm25"
    COSINE = "cosine"
    RRF = "rrf"
    RERANK = "rerank"
    EXTERNAL = "external"


class Candidate(_Model):
    chunk_id: str
    rank: int = Field(ge=1)
    score: float
    score_type: ScoreType
    locator: Locator | None = None


class Stage(_Model):
    name: str
    latency_ms: float = Field(ge=0)
    candidates: list[Candidate] = Field(default_factory=list)


class Citation(_Model):
    """답의 근거 한 건. 이전 실행 기록에는 evidence_no·support가 없다(None·빈 목록)."""

    id: str
    chunk_id: str
    locator: Locator
    evidence_no: int | None = Field(default=None, ge=1, description="답 본문 [번호]와 같은 근거 번호")
    support: list[Locator] = Field(
        default_factory=list, description="답을 뒷받침하는 원문 위치. 앞뒤 문맥을 함께 읽었으면 여러 개"
    )

    def spans(self) -> list[Locator]:
        """실제 근거 위치. 이전 기록은 대표 위치만 있다."""
        return self.support or [self.locator]


class TokenUsage(_Model):
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)


class ErrorBody(_Model):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    message: str
    stage: str | None = None
    retryable: bool = False
    request_id: str
    details: dict[str, Any] | None = None


class ErrorResponse(_Model):
    error: ErrorBody


class Run(_Model):
    """실행 기록. 수정하지 않고 추가만 한다. cost=None은 미측정(—)이다."""

    schema_version: Literal[1] = SCHEMA_VERSION
    run_id: str
    project_id: str
    kind: RunKind
    target: str = Field(description="pipeline_version_id 또는 connection_id")
    config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: RunStatus
    question: str
    answer: str | None = None
    answer_status: AnswerStatus | None = None
    citations: list[Citation] = Field(default_factory=list)
    stages: list[Stage] = Field(default_factory=list)
    latency_ms: float | None = Field(default=None, ge=0)
    tokens: TokenUsage | None = None
    cost: float | None = Field(default=None, ge=0)
    cost_is_estimate: bool = False
    error: ErrorBody | None = None

    @model_validator(mode="after")
    def _consistency(self) -> Run:
        if self.status == RunStatus.SUCCEEDED and self.error is not None:
            raise ValueError("성공한 Run에는 error가 없어야 합니다")
        if self.status in (RunStatus.FAILED, RunStatus.TIMEOUT) and self.error is None:
            raise ValueError("실패·시간 초과 Run에는 error가 필요합니다")
        if self.answer_status == AnswerStatus.ANSWERED and not self.answer:
            raise ValueError("answered 상태에는 answer가 필요합니다")
        if self.cost is None and self.cost_is_estimate:
            raise ValueError("미측정 비용(null)은 추정 표시를 할 수 없습니다")
        return self

    def cited_chunk_ids_valid(self) -> bool:
        """인용 유효성: 인용한 chunk가 생성 입력 후보(마지막 단계 후보)에 있는가. 위조 1건이면 False."""
        if not self.citations:
            return True
        if not self.stages:
            return False
        pool = {c.chunk_id for c in self.stages[-1].candidates}
        return all(c.chunk_id in pool for c in self.citations)


# ---------------------------------------------------------------- 지표와 분모


class MetricStatus(StrEnum):
    SCORED = "scored"
    FAILED = "failed"  # 실행 실패 → 0점으로 분모에 포함
    UNSUPPORTED = "unsupported"  # 대상이 값을 주지 않음 → N/A, 분모 제외
    EXCLUDED = "excluded"  # 정의상 제외(예: gold 없음) → 분모 제외


class MetricValue(_Model):
    status: MetricStatus
    value: float | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _rule(self) -> MetricValue:
        if self.status == MetricStatus.SCORED and self.value is None:
            raise ValueError("scored에는 값이 필요합니다")
        if self.status == MetricStatus.FAILED and self.value != 0.0:
            raise ValueError("실패는 0점입니다(value=0.0)")
        if self.status in (MetricStatus.UNSUPPORTED, MetricStatus.EXCLUDED) and self.value is not None:
            raise ValueError("unsupported·excluded에는 값이 없어야 합니다")
        return self

    @classmethod
    def failed(cls, reason: str) -> MetricValue:
        return cls(status=MetricStatus.FAILED, value=0.0, reason=reason)


class MetricResult(_Model):
    """문항별 MetricValue를 모은 결과. 분모 5종과 N을 항상 함께 저장한다."""

    metric_id: str
    metric_def_version: str = "1.0"
    k: int | None = Field(default=None, ge=1)
    value: float | None = Field(description="eligible=0이면 null(—)")
    n: int = Field(ge=0)
    eligible: int = Field(ge=0)
    scored: int = Field(ge=0)
    failed: int = Field(ge=0)
    unsupported: int = Field(ge=0)
    excluded: int = Field(ge=0)

    @model_validator(mode="after")
    def _denominators(self) -> MetricResult:
        if self.eligible != self.scored + self.failed:
            raise ValueError("eligible = scored + failed 이어야 합니다")
        if self.n != self.eligible + self.unsupported + self.excluded:
            raise ValueError("n = eligible + unsupported + excluded 이어야 합니다")
        if self.eligible == 0 and self.value is not None:
            raise ValueError("평가 가능한 문항이 없으면 값은 null(—)입니다")
        if self.eligible > 0 and self.value is None:
            raise ValueError("평가 가능한 문항이 있으면 값이 필요합니다")
        return self

    @classmethod
    def aggregate(cls, metric_id: str, values: list[MetricValue], k: int | None = None) -> MetricResult:
        counts = {s: 0 for s in MetricStatus}
        total = 0.0
        for v in values:
            counts[v.status] += 1
            if v.status in (MetricStatus.SCORED, MetricStatus.FAILED):
                total += v.value or 0.0
        eligible = counts[MetricStatus.SCORED] + counts[MetricStatus.FAILED]
        return cls(
            metric_id=metric_id,
            k=k,
            value=(total / eligible) if eligible else None,
            n=len(values),
            eligible=eligible,
            scored=counts[MetricStatus.SCORED],
            failed=counts[MetricStatus.FAILED],
            unsupported=counts[MetricStatus.UNSUPPORTED],
            excluded=counts[MetricStatus.EXCLUDED],
        )


def display_metric(value: float | None, *, supported: bool = True, digits: int = 3) -> str:
    """화면 표기: 미지원 'N/A', 미측정 '—', 나머지는 숫자(실패 0점 포함)."""
    if not supported:
        return NOT_SUPPORTED
    if value is None:
        return NOT_MEASURED
    return f"{value:.{digits}f}"


# ---------------------------------------------------------------- Job · 체크포인트


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class JobCheckpoint(_Model):
    """긴 작업 조각마다 남기는 체크포인트(PART 11 '긴 작업'). 재실행은 (job_id, seq) 기준 멱등."""

    job_id: str
    seq: int = Field(ge=0)
    cursor: str | None = Field(description="다음 조각 시작 위치. null이면 완료")
    done_keys: list[str] = Field(default_factory=list)
    partial_ref: str | None = Field(default=None, description="부분 결과 위치(파일 키 등)")
    created_at: datetime

    @property
    def result_key(self) -> str:
        return f"{self.job_id}:{self.seq}"


# ---------------------------------------------------------------- 계약 스키마 내보내기

CONTRACT_MODELS: dict[str, type[BaseModel]] = {
    "locator": Locator,
    "pipeline_spec": PipelineSpec,
    "run": Run,
    "metric_value": MetricValue,
    "metric_result": MetricResult,
    "error_response": ErrorResponse,
    "job_checkpoint": JobCheckpoint,
    "cell_ref": CellRef,
    "cell_evidence": CellEvidence,
}
