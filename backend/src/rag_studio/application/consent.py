"""프로젝트에서 답한 전송·비용 조건. 앱 설정보다 엄격하게만 만든다. '물어보기'라고 답해도 아무것도 켜지지 않는다."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..storage.models_data import PurposeSession

# 이 오류가 나면 남은 문항을 실패(0점)로 세지 않고 작업을 멈춘다
CODES = ("PROJECT_LOCAL_ONLY", "PROJECT_FREE_ONLY")


def answers(s: Session, pid: str) -> dict[str, Any]:
    # 대화를 멈춰도 이미 한 답은 지키므로 상태를 가리지 않는다
    row = s.scalars(
        select(PurposeSession)
        .where(PurposeSession.project_id == pid)
        .order_by(PurposeSession.created_at.desc(), PurposeSession.id.desc())
        .limit(1)
    ).first()
    return dict(row.answers) if row else {}


def require_external(s: Session, pid: str, *, paid: bool = False) -> None:
    said = answers(s, pid)
    if said.get("external") == "never":
        raise DomainError(
            "PROJECT_LOCAL_ONLY",
            "이 프로젝트는 자료를 밖으로 보내지 않기로 했어요. 바꾸려면 목적 화면에서 답을 고치세요",
            status_code=403,
        )
    if paid and said.get("budget") == "free":
        raise DomainError(
            "PROJECT_FREE_ONLY",
            "이 프로젝트는 돈을 쓰지 않기로 했어요. 바꾸려면 목적 화면에서 답을 고치세요",
            status_code=403,
        )
