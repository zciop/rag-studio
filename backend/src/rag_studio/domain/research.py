"""연구 에이전트(P0-03)의 입력 한도와 모델 출력 계약.

모델은 정해진 선택지의 번호와 값만 고른다. 구성 원문·코드·제공자·자료 범위는 출력 규격에 없어 바꿀 수 없다.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator

Task = Literal["technical", "temporal", "conversation", "complex", "semantic", "general"]
Priority = Literal["balanced", "quality", "latency"]
Stage = Literal["retrieval", "generation"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Planner(_Strict):
    """rules: 기존 규칙 진단(모델 없음) · mock: 규격 확인용 고정 응답 · provider: 등록한 제공자의 모델."""

    kind: Literal["rules", "mock", "provider"] = "rules"
    provider_id: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _complete(self) -> Planner:
        if (self.kind == "provider") != bool(self.provider_id and self.model):
            raise ValueError("제공자 방식에만 제공자 ID와 모델 이름을 함께 적어요")
        return self


class Limits(_Strict):
    max_rounds: int = Field(default=2, ge=1, le=3)
    max_candidates: int = Field(default=3, ge=1, le=4, description="라운드마다 비교할 새 후보 수")
    max_evaluations: int = Field(default=12, ge=2, le=24, description="기준 재실행을 포함한 DEV 평가 수")
    max_minutes: float = Field(default=30, gt=0, le=240, allow_inf_nan=False)
    max_p95_ms: float = Field(default=5000, gt=0, le=600_000, allow_inf_nan=False)
    max_model_calls: int = Field(default=12, ge=1, le=30, description="재시도와 형식 수정 요청을 포함한 호출 수")
    call_timeout_s: float = Field(default=120, ge=1, le=600, allow_inf_nan=False)
    max_cost: float = Field(default=0, ge=0, le=1_000_000, allow_inf_nan=False)


class ResearchInput(_Strict):
    purpose: str = Field(min_length=1, max_length=2000)
    dataset_id: str = Field(min_length=1, max_length=40)
    review_dataset_id: str | None = Field(default=None, max_length=40)
    snapshot_id: str | None = Field(default=None, max_length=40)
    mode: Literal["retrieve", "answer"] = "retrieve"
    k: int = Field(default=5, ge=1, le=20)
    planner: Planner = Field(default_factory=Planner)
    limits: Limits = Field(default_factory=Limits)


class ResearchStart(ResearchInput):
    confirmed: bool = False
    confirm_cost: bool = False


OptimizeStage = Literal["chunking", "embedding", "search", "rerank", "generation"]


class OptimizeLimits(Limits):
    max_candidates: int = Field(default=3, ge=1, le=6, description="단계마다 비교할 새 후보 수")
    max_evaluations: int = Field(default=20, ge=2, le=40, description="기준 재실행을 포함한 DEV 평가 수")
    max_minutes: float = Field(default=60, gt=0, le=720, allow_inf_nan=False)
    max_p95_ms: float = Field(default=5000, gt=0, le=600_000, allow_inf_nan=False)
    max_lost_answers: float = Field(
        default=0.1, ge=0, le=1, allow_inf_nan=False, description="기준이 답하던 문항 가운데 새로 보류해도 되는 비율"
    )


class OptimizeInput(_Strict):
    purpose: str = Field(default="", max_length=2000)
    dataset_id: str = Field(min_length=1, max_length=40)
    final_dataset_id: str = Field(min_length=1, max_length=40, description="test 문항이 있는 잠긴 평가셋")
    snapshot_id: str | None = Field(default=None, max_length=40)
    mode: Literal["retrieve", "answer"] = "retrieve"
    k: int = Field(default=5, ge=1, le=20)
    stages: list[OptimizeStage] = Field(
        default_factory=lambda: ["chunking", "embedding", "search", "rerank"], min_length=1, max_length=5
    )
    cache: bool = Field(
        default=True, description="DEV 탐색에서 같은 검색을 다시 계산하지 않음. 최종 평가에는 쓰지 않음"
    )
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    limits: OptimizeLimits = Field(default_factory=OptimizeLimits)

    @model_validator(mode="after")
    def _stages(self) -> OptimizeInput:
        if len(set(self.stages)) != len(self.stages):
            raise ValueError("같은 단계를 두 번 고를 수 없어요")
        if "generation" in self.stages and self.mode != "answer":
            raise ValueError("답변 단계는 답변까지 평가할 때만 고를 수 있어요")
        order = ("chunking", "embedding", "search", "rerank", "generation")
        self.stages = [x for x in order if x in self.stages]  # type: ignore[misc]
        return self


class OptimizeStart(OptimizeInput):
    confirmed: bool = False


class DiagnoseInput(_Strict):
    evaluation_id: str = Field(min_length=1, max_length=40)
    purpose: str = Field(default="", max_length=2000)
    planner: Planner = Field(default_factory=Planner)
    limits: Limits = Field(default_factory=Limits)
    confirm_cost: bool = False


class ApproveInput(_Strict):
    confirmed: bool = False
    accept_unreviewed: bool = Field(default=False, description="별도 검토 평가 없이 적용하는 것을 받아들임")
    accept_changed_sources: bool = Field(
        default=False, description="쓰지 않는다. 자료가 바뀌면 승인은 무효이고 다시 연구해야 한다", deprecated=True
    )
    accept: list[str] = Field(default_factory=list, max_length=10, description="받아들인 손실 이유 코드")


class ConfirmInput(_Strict):
    confirmed: bool = False


# ---------------------------------------------------------------- 모델 출력

Line = str


class GoalAnalysis(_Strict):
    task: Task
    priority: Priority
    constraints: list[Line] = Field(default_factory=list, max_length=6)
    risks: list[Line] = Field(default_factory=list, max_length=6)
    rationale: str = Field(min_length=1, max_length=1000)


class DesignPick(_Strict):
    candidate: str = Field(max_length=40)
    reason: str = Field(min_length=1, max_length=1000)


class DesignPlan(_Strict):
    picks: list[DesignPick] = Field(min_length=1, max_length=4)


class Change(_Strict):
    option: str = Field(max_length=8)
    value: StrictBool | StrictInt | StrictFloat | StrictStr | None = None


class HypothesisOut(_Strict):
    statement: str = Field(min_length=1, max_length=1000)
    stage: Stage
    cases: list[str] = Field(min_length=1, max_length=12)
    changes: list[Change] = Field(default_factory=list, max_length=3)


class HypothesisSet(_Strict):
    hypotheses: list[HypothesisOut] = Field(min_length=1, max_length=4)


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_TEXT: dict[str, Any] = {"type": "string"}


def _array(items: dict[str, Any], low: int, high: int) -> dict[str, Any]:
    return {"type": "array", "items": items, "minItems": low, "maxItems": high}


def goal_schema() -> dict[str, Any]:
    return _object(
        {
            "task": {"type": "string", "enum": list(Task.__args__)},
            "priority": {"type": "string", "enum": list(Priority.__args__)},
            "constraints": _array(_TEXT, 0, 4),
            "risks": _array(_TEXT, 0, 4),
            "rationale": _TEXT,
        }
    )


def design_schema(candidates: list[str], limit: int) -> dict[str, Any]:
    pick = _object({"candidate": {"type": "string", "enum": candidates}, "reason": _TEXT})
    return _object({"picks": _array(pick, 1, min(limit, len(candidates)))})


def hypothesis_schema(stages: list[str], cases: list[str], options: list[str], limit: int) -> dict[str, Any]:
    properties = {
        "statement": _TEXT,
        "stage": {"type": "string", "enum": stages},
        "cases": _array({"type": "string", "enum": cases}, 1, min(6, len(cases))),
    }
    if options:
        value = {"type": ["number", "string", "boolean", "null"]}
        change = _object({"option": {"type": "string", "enum": options}, "value": value})
        properties["changes"] = _array(change, 1, 3)
    return _object({"hypotheses": _array(_object(properties), 1, limit)})


def response_format(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}
