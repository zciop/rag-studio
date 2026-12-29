"""외부 모델 전송 승인과 프로젝트 완전 삭제의 기록(P4-08).

보내는 글은 저장하지 않는다. 지문(SHA-256), 자료 ID, 글자 수, 가린 개수만 남긴다.
다른 표와 metadata를 나눈다. 백업(.rsproj)과 논리 백업은 공용 metadata의 표만 담으므로,
승인 기록이 다른 프로젝트나 다른 컴퓨터로 옮겨져 다시 쓰이지 않는다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .db import utcnow


class TransferBase(DeclarativeBase):
    pass


class TransferApproval(TransferBase):
    """전송 한 건. 승인 하나로 정해진 내용을 한 번만 보낸다."""

    __tablename__ = "transfer_approvals"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(40), index=True)
    # pending | approved | running | succeeded | failed | cancelled | expired | interrupted | unknown
    status: Mapped[str] = mapped_column(String(16), index=True)
    purpose: Mapped[str] = mapped_column(String(24))
    provider: Mapped[dict[str, Any]] = mapped_column(JSON)  # 승인할 때의 제공자 설정(키 값 없음)
    model: Mapped[str] = mapped_column(String(120))
    payload_sha256: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    price: Mapped[dict[str, Any]] = mapped_column(JSON)
    estimate: Mapped[float] = mapped_column(Float)
    budget_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # 자료가 컴퓨터를 떠났는지. None은 알 수 없음이다(떠나지 않았다고 말하지 않는다).
    sent: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    reservation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    retry_of: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TransferEvent(TransferBase):
    """추가만 하는 이력. 코드와 숫자만 담는다."""

    __tablename__ = "transfer_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(40), index=True)
    transfer_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PurgeRecord(TransferBase):
    """완전 삭제의 진행과 결과. 중간에 꺼지면 다음 시작 때 이어서 지운다."""

    __tablename__ = "purge_records"

    project_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))  # running | done
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
