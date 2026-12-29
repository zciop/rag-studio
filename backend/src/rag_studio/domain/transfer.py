"""외부 모델 전송 승인의 입력과 오류. 영어 문구는 frontend/src/i18n/catalog.transfer.ts에 코드별로 둔다."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from ..errors import DomainError

Purpose = Literal["answer", "judge", "vision", "research", "questions", "smoke"]


class ApproveInput(BaseModel):
    """미리보기에서 본 내용의 지문을 그대로 돌려줘야 승인된다. 기본값으로 승인되는 항목은 없다."""

    model_config = ConfigDict(extra="forbid")

    agree: StrictBool
    payload_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    budget_cap: float = Field(gt=0, allow_inf_nan=False, description="이 전송에 쓸 수 있는 최대 금액(원)")
    allow_images: StrictBool = False


class PurgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: str = Field(max_length=40, description="지울 프로젝트의 ID")
    delete_backups: StrictBool = Field(description="이 PC에 만들어 둔 이 프로젝트의 백업도 지울지")


# code: (상태 코드, 한국어)
ERRORS: dict[str, dict[str, str | int]] = {
    "TRANSFER_APPROVAL_REQUIRED": {"status": 409, "ko": "외부로 보내기 전에 내용을 확인하고 승인해 주세요"},
    "TRANSFER_NOT_AGREED": {"status": 422, "ko": "보내는 데 동의해야 승인할 수 있어요"},
    "TRANSFER_CHANGED": {"status": 409, "ko": "승인한 내용과 보낼 내용이 달라 보내지 않았어요. 다시 확인해 주세요"},
    "TRANSFER_PROVIDER_CHANGED": {"status": 409, "ko": "승인한 뒤 제공자 설정이 바뀌어 보내지 않았어요"},
    "TRANSFER_EXPIRED": {"status": 409, "ko": "승인 시간이 지나 보내지 않았어요. 다시 확인해 주세요"},
    "TRANSFER_CANCELLED": {"status": 409, "ko": "취소한 전송이에요"},
    "TRANSFER_USED": {"status": 409, "ko": "이미 한 번 쓴 승인이에요. 다시 보내려면 새로 승인해 주세요"},
    "TRANSFER_NOT_APPROVED": {"status": 409, "ko": "아직 승인하지 않은 전송이에요"},
    "TRANSFER_CAP_LOW": {"status": 422, "ko": "한도가 예상 최대 비용보다 작아요"},
    "TRANSFER_CAP_HIGH": {"status": 422, "ko": "한도가 남은 예산보다 커요"},
    "TRANSFER_IMAGES": {"status": 422, "ko": "그림 속 개인정보는 가릴 수 없어요. 그림 전송을 따로 확인해 주세요"},
    "TRANSFER_PAYLOAD": {"status": 422, "ko": "검사할 수 없는 형식이 들어 있어 보내지 않았어요"},
    "TRANSFER_NOT_RETRYABLE": {"status": 409, "ko": "끝나지 않았거나 이미 성공한 전송은 다시 시도할 수 없어요"},
    "PURGE_NOT_IN_TRASH": {"status": 409, "ko": "휴지통에 있는 프로젝트만 완전히 지울 수 있어요"},
    "PURGE_CONFIRM": {"status": 422, "ko": "확인용 프로젝트 ID가 일치하지 않아요"},
    "PURGE_BUSY": {"status": 423, "ko": "실행 중인 작업이나 전송이 있어 지울 수 없어요"},
    "PURGE_FILES": {"status": 503, "ko": "일부 파일을 지우지 못했어요. 열려 있는 파일을 닫고 다시 시도해 주세요"},
}


def fail(code: str, **details: object) -> DomainError:
    e = ERRORS[code]
    return DomainError(code, str(e["ko"]), status_code=int(e["status"]), stage="transfer", details=details or None)
