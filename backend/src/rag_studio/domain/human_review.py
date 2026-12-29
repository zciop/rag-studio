"""사람 검수(P5-05) 입력. 실제 참여자(study)와 지어낸 응답으로 하는 예행(rehearsal)을 처음부터 나눈다."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["study", "rehearsal"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewCreateInput(_Strict):
    kind: Kind
    raters: int = Field(default=3, ge=1, le=20, description="양식을 받을 사람 수")


class ReviewImportInput(_Strict):
    text: str = Field(min_length=1, max_length=5_000_000)
    confirm_people: bool = Field(default=False, strict=True, description="실제 사람이 직접 채운 파일임을 확인")
