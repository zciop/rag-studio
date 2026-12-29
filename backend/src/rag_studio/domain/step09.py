"""STEP 09 입력 계약. 탐색·연결의 범위와 상한을 API에서 먼저 제한한다."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..secret_patterns import PATTERNS, SERVICES
from .schemas import Locator


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SearchVariable(_Input):
    node_id: str = Field(min_length=1, max_length=64)
    parameter: str = Field(min_length=1, max_length=32)
    values: list[int | float] = Field(min_length=1, max_length=8)


class OptimizationInput(_Input):
    dataset_id: str
    version_id: str
    strategy: Literal["grid", "bayesian"] = "grid"
    space: list[SearchVariable] = Field(min_length=1, max_length=4)
    metric: Literal["ndcg", "recall", "mrr", "hit", "precision", "map"] = "ndcg"
    k: int = Field(default=5, ge=1, le=100)
    max_candidates: int = Field(default=16, ge=1, le=32)
    max_case_runs: int = Field(default=200, ge=1, le=10000)
    max_seconds: float = Field(default=120, gt=0, le=600)
    timeout_s: float = Field(default=30, gt=0, le=60)
    min_quality: float = Field(default=0, ge=0, le=1)
    max_p95_ms: float = Field(default=30000, gt=0, le=600000)
    max_cost: Literal[0] = 0  # 검색만: 유료 생성 및 판정을 지원하지 않는다.
    seed: int = Field(default=42, ge=0, le=2**31 - 1)


class ApprovalInput(_Input):
    candidate_id: str
    confirm: bool = Field(strict=True)
    accept: list[str] = Field(default_factory=list, max_length=10, description="받아들인 손실 이유 코드")


class ResponseMapping(_Input):
    answer_path: str | None = Field(default="answer", max_length=120)
    candidates_path: str | None = Field(default=None, max_length=120)
    status_path: str | None = Field(default=None, max_length=120)
    candidate_id_path: str | None = Field(default=None, min_length=1, max_length=120)
    candidate_id_map: dict[str, Locator] = Field(default_factory=dict, max_length=2000)
    candidate_document_path: str | None = Field(default=None, min_length=1, max_length=120)
    candidate_quote_path: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def validate_id_mapping(self) -> ResponseMapping:
        if self.candidate_id_map and not self.candidates_path:
            raise ValueError("ID 매핑에는 후보 배열 경로가 필요해요")
        if self.candidate_id_path and not self.candidate_id_map:
            raise ValueError("ID 경로에는 검수된 원문 위치 매핑이 필요해요")
        if self.candidate_document_path and (not self.candidates_path or self.candidate_id_map):
            raise ValueError("문서 이름 매핑에는 후보 배열 경로가 필요하고 ID 매핑과 함께 쓸 수 없어요")
        if self.candidate_quote_path and not self.candidate_document_path:
            raise ValueError("인용문 경로에는 문서 이름 경로가 필요해요")
        if any(not key.strip() or len(key) > 200 for key in self.candidate_id_map):
            raise ValueError("외부 후보 ID는 1~200자예요")
        return self


class ConnectionInput(_Input):
    kind: Literal["http", "program"] = "http"
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(default="", max_length=500)
    command: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(default_factory=list, max_length=20)
    env_names: list[Annotated[str, Field(pattern=r"^RS_EXT_RAG_[A-Z0-9_]{1,40}$")]] = Field(
        default_factory=list, max_length=10
    )
    question_field: str = Field(default="question", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    api_key_env: str | None = Field(default=None, pattern=r"^RS_EXT_RAG_[A-Z0-9_]{1,40}$")
    mapping: ResponseMapping = Field(default_factory=ResponseMapping)
    timeout_s: float = Field(default=20, gt=0, le=300)

    @model_validator(mode="after")
    def validate_target(self) -> ConnectionInput:
        if self.kind == "http" and (len(self.url) < 8 or self.command or self.env_names):
            raise ValueError("HTTP 연결에는 주소만 필요해요")
        if self.kind == "program" and (not self.command or self.url or self.api_key_env):
            raise ValueError("프로그램 연결에는 실행할 명령만 필요해요")
        if any(p.search(arg) for arg in self.command for p in (*PATTERNS.values(), *SERVICES.values())):
            raise ValueError("명령에 키를 넣지 마세요. 환경 변수로 넘기고 이름만 적으세요")
        if self.kind == "http" and self.timeout_s > 30:
            raise ValueError("HTTP 제한 시간은 30초까지예요")
        return self


class TestConnectionInput(_Input):
    question: str = Field(min_length=1, max_length=4000)
    confirm_external: bool = Field(default=False, strict=True)
    confirm_no_cost: bool = Field(default=False, strict=True)


class ExternalEvaluationInput(_Input):
    dataset_id: str
    repeat_of: str | None = None
    revision_label: str = Field(default="", max_length=100)
    split: Literal["dev", "train"] = "dev"
    k: int = Field(default=5, ge=1, le=100)
    confirm_external: bool = Field(default=False, strict=True)
    confirm_no_cost: bool = Field(default=False, strict=True)


class ImportInput(_Input):
    dataset_id: str
    repeat_of: str | None = None
    revision_label: str = Field(default="", max_length=100)
    split: Literal["dev", "train"] = "dev"
    k: int = Field(default=5, ge=1, le=100)
    mapping: ResponseMapping = Field(default_factory=ResponseMapping)
    text: str = Field(min_length=1, max_length=1000000)


class ScorerDomain(_Input):
    name: str = Field(min_length=1, max_length=80)
    qrels: str = Field(min_length=1, max_length=1000000)
    run: str = Field(max_length=1000000)
    corpus_ids: str | None = Field(default=None, min_length=1, max_length=1000000)


class OfficialScorerInput(_Input):
    benchmark: Literal["reteco"] = "reteco"
    subtrack: Literal["1a", "1b", "2a", "2c"]
    split: Literal["train", "dev"] = "dev"
    release: str = Field(min_length=1, max_length=80)
    domains: list[ScorerDomain] = Field(min_length=1, max_length=20)
