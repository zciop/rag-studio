"""제품 계약: 무엇을 위해(목적·사용자), 어떤 자료로, 무엇을 만족하면 성공인지와 공식 평가 규격(P0-01)."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

LATENCY_P95 = "latency_p95_ms"


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Criterion(_Input):
    metric: str = Field(min_length=1, max_length=40)
    op: Literal[">=", "<="] = ">="
    target: float
    note: str = Field(default="", max_length=300)

    @field_validator("target")
    @classmethod
    def _finite(cls, v: float) -> float:
        if not math.isfinite(v) or v < 0:
            raise ValueError("목표값은 0 이상의 유한한 수여야 해요")
        return v


class EvaluationSpec(_Input):
    """공식 평가 규격. 평가셋은 잠긴 버전만 쓴다."""

    dataset_id: str = Field(min_length=1, max_length=40)
    split: Literal["train", "dev", "test"] | None = None
    mode: Literal["retrieve", "answer"] = "answer"
    k: int = Field(default=5, ge=1, le=100)


class ProductContractInput(_Input):
    base_seq: int = Field(ge=0, description="화면이 읽은 최신 버전 번호. 다르면 저장하지 않는다(동시 수정 방지)")
    purpose: str = Field(min_length=1, max_length=2000)
    users: str = Field(min_length=1, max_length=1000)
    materials: str = Field(default="", max_length=2000)
    snapshot_id: str | None = Field(default=None, max_length=40)
    criteria: list[Criterion] = Field(default_factory=list, max_length=20)
    evaluation: EvaluationSpec | None = None

    @model_validator(mode="after")
    def _unique(self) -> ProductContractInput:
        names = [c.metric for c in self.criteria]
        if len(names) != len(set(names)):
            raise ValueError("성공 조건의 지표가 중복돼요")
        if self.evaluation and not self.snapshot_id:
            raise ValueError("공식 평가 규격에는 고정할 스냅샷이 필요해요")
        return self
