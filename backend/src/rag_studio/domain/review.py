"""밖으로 내보내기 전에 사용자가 보고 승인하는 입력들."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TracePreviewInput(_Strict):
    """기본은 시간·상태·단계만. 질문과 답은 include_text를 켰을 때만, 가린 뒤에 담는다."""

    include_text: bool = False


class TraceSendInput(TracePreviewInput):
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    region: Literal["us", "eu"] = "us"
    api_key_env: str = Field(default="RS_LANGSMITH_KEY", pattern=r"^RS_LANGSMITH_[A-Z0-9_]{1,40}$")
    session_name: str = Field(default="rag-studio", pattern=r"^[A-Za-z0-9 _.-]{1,80}$")
    confirm_external: bool = Field(default=False, strict=True)


class CrowdExportInput(_Strict):
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CrowdImportInput(_Strict):
    text: str = Field(min_length=1, max_length=5_000_000)
