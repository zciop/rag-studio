"""v6.1 Evidence DNA — 표·필드 셀 근거 타입(좌표·신뢰도·검증·사람 검토 보류).

셀 검증 패턴(P2_02_REAL_CALL_PREP.md): 셀·필드마다 신뢰도(0~1)와 근거 좌표를 저장하고,
결정적 대조를 통과한 셀만 verified=true로 둔다. 신뢰도가 0.8 미만이거나 미검증(신뢰도 없음)인
항목은 답변 근거로 쓰지 않고 사람 검토 목록(보류)으로 넘긴다 — usable_as_evidence=false.

엑셀이 파일에 저장해 둔 수식 결과(value_basis="stored_formula")는 따로 다룬다. 다시 계산해 확인하지 못했으므로
verified=false로 두되, 파일에 적힌 값 그대로라서 답에는 쓰고 "저장된 수식 결과"라고 밝힌다.
표 다시 읽기에서 직접 계산한 값(value_basis="filled_formula")도 견줄 값이 없으므로 같은 규칙을 쓴다.
비전 모델이 읽었고 견줄 글자 층도 계산도 없는 칸(value_basis="vision_unconfirmed")은 답에 쓰지 않고
사람 검토로 넘긴다. 사람이 원본과 견줘 승인한 칸(value_basis="human_approved")은 답에 쓰되, 자동 검증과
구분하려고 verified=false로 둔다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: 이 값 미만의 신뢰도는 사람 검토로 넘긴다.
CONFIDENCE_THRESHOLD = 0.8

ReviewReason = Literal["unverified", "low_confidence", "no_confidence"]
#: literal=셀에 적힌 값, recalculated=다시 계산해 같음을 확인한 수식, stored_formula=저장된 결과를 그대로 읽은 수식
#: filled_formula=저장된 결과가 없어 다시 읽을 때 직접 계산한 수식
#: vision_unconfirmed=비전 모델이 읽었고 견줄 원문 글자나 계산이 없는 칸
#: human_approved=사람이 원본과 견줘 승인한 칸
ValueBasis = Literal[
    "literal", "recalculated", "stored_formula", "filled_formula", "vision_unconfirmed", "human_approved"
]
UNCONFIRMED: tuple[str, ...] = (
    "stored_formula",
    "filled_formula",
    "vision_unconfirmed",
    "human_approved",
)  # 검증됨으로 두지 않는 값
#: 그 가운데 밝히고 답에 쓰는 값
USABLE_UNCONFIRMED: tuple[str, ...] = ("stored_formula", "filled_formula", "human_approved")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CellRef(_Model):
    """표·필드 셀의 행/열 좌표. address는 Excel A1 표기(예: B4)다."""

    sheet: str | None = None
    row: int = Field(ge=1, description="Excel 행 번호(1부터)")
    col: int = Field(ge=1, description="열 번호(1부터, A=1)")
    address: str = Field(min_length=1, max_length=16, description="A1 표기 셀 주소")


class CellEvidence(_Model):
    """표·필드 셀 근거 한 건. confidence는 0~1, 없으면 None(미측정·미신뢰)."""

    cell_ref: CellRef
    field: str | None = Field(default=None, max_length=200, description="열/필드 이름")
    value: str | None = Field(default=None, max_length=4000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    verified: bool = False
    needs_human_review: bool = False
    usable_as_evidence: bool = False
    reason: ReviewReason | None = None
    used_in_answer: bool = False
    value_basis: ValueBasis | None = None

    @model_validator(mode="after")
    def _rule(self) -> CellEvidence:
        """<0.8 또는 미검증(또는 신뢰도 없음) → 사람 검토 보류 + 답변 근거 미사용. 저장된 수식 결과만 예외."""
        if self.value_basis in UNCONFIRMED and self.verified:
            raise ValueError("다시 계산하지 않은 수식 결과를 검증됨으로 둘 수 없습니다")
        review = review_reason(self.confidence, self.verified, self.value_basis)
        if self.needs_human_review != (review is not None):
            raise ValueError("needs_human_review는 신뢰도·검증 판정과 같아야 합니다")
        if self.usable_as_evidence == self.needs_human_review:
            raise ValueError("사람 검토 보류 항목은 답변 근거로 쓸 수 없습니다")
        if self.reason != review:
            raise ValueError("reason은 판정 사유와 같아야 합니다")
        return self


def review_reason(confidence: float | None, verified: bool, basis: ValueBasis | None = None) -> ReviewReason | None:
    """결정론 판정: <0.8 → low_confidence, 미검증 → unverified, 신뢰도 없음 → no_confidence."""
    if basis in USABLE_UNCONFIRMED and not verified:
        return None
    if not verified:
        return "unverified"
    if confidence is None:
        return "no_confidence"
    if confidence < CONFIDENCE_THRESHOLD:
        return "low_confidence"
    return None
