"""목적 대화(P4-05)와 작업 도구(P4-06)의 입력."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Role = Literal["student", "teacher", "researcher", "developer", "designer_pm", "worker", "general"]
Goal = Literal["ask", "practice", "compare", "build", "plan", "numbers", "changes"]
Step = Literal["target", "purpose", "role", "goals", "personal", "external", "budget", "expertise"]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PurposeAnswers(_Input):
    """보낸 항목만 고친다. null로 보내면 그 답을 지워 다시 UNKNOWN이 된다."""

    target: Literal["current", "new"] | None = None
    purpose: str | None = Field(default=None, max_length=2000)
    role: Role | None = None
    goals: list[Goal] | None = Field(default=None, max_length=7)
    personal: Literal["yes", "no"] | None = None
    external: Literal["never", "ask"] | None = None
    budget: Literal["free", "ask"] | None = None
    expertise: Literal["simple", "detailed"] | None = None


class PurposePatch(_Input):
    revision: int = Field(ge=0, description="화면이 읽은 번호. 다르면 저장하지 않는다")
    answers: PurposeAnswers = Field(default_factory=PurposeAnswers)
    skip: list[Step] = Field(default_factory=list, max_length=8)


class PurposeAct(_Input):
    revision: int = Field(ge=0)


class PurposeComplete(PurposeAct):
    name: str | None = Field(default=None, max_length=60, description="새 프로젝트로 시작할 때의 이름")
    build: bool = Field(default=False, description="이어서 자동 구성을 시작할지")
    priority: Literal["balanced", "quality", "latency"] = "balanced"


class PracticeInput(_Input):
    count: int = Field(default=10, ge=1, le=30)


class ClaimsInput(_Input):
    claims: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("claims")
    @classmethod
    def _short(cls, v: list[str]) -> list[str]:
        out = list(dict.fromkeys(x.strip() for x in v if x.strip()))
        if any(len(x) > 500 for x in out):
            raise ValueError("주장은 한 줄에 500자까지예요")
        return out


class PipelineInput(_Input):
    evaluation_id: str | None = Field(default=None, max_length=40)


class NeedsInput(_Input):
    pass


class Attempt(_Input):
    item: str = Field(min_length=1, max_length=20)
    response: str = Field(default="", max_length=500)
