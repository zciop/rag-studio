"""ST02 AI 모델·API 제공자와 ST06 단가표(사용자 편집, 날짜 기록). 키 값은 저장하지 않고 환경 변수 이름만."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")


class Provider(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    kind: Literal["ollama", "openai_compat", "anthropic"]
    base_url: str = Field(min_length=8, max_length=300)
    api_key_env: str | None = Field(default=None, description="키가 든 환경 변수 이름(값은 저장하지 않음)")
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("http:// 또는 https://로 시작해야 해요")
        return v.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        if v is not None and not ENV_NAME.match(v):
            raise ValueError("환경 변수 이름 형식이 아니에요(예: OPENAI_API_KEY) — 키 값 자체를 넣지 마세요")
        return v

    @property
    def paid(self) -> bool:
        return self.kind != "ollama"


# Phase 2 슬롯: Nebius Token Factory 직결 프리셋(제3자 라우터 없음).
# 기본 꺼짐 — 명시로 켜기 전까지 어떤 호출도 하지 않는다.
NEBIUS_BASE_URL = "https://api.tokenfactory.nebius.com/v1"
NEBIUS_API_KEY_ENV = "NEBIUS_API_KEY"
# 쓰려는 모델. Lightning은 자료마다 표기가 다르다(모델 페이지 '3.5', 카탈로그 주소 '3_5').
# 실제 ID는 키를 받은 뒤 GET /v1/models(연결 화면의 '모델 확인')로 확인한다 — 아직 확인하지 못했다.
NEBIUS_VL_MODEL = "nvidia/Nemotron-3.5-Super-VL"
NEBIUS_MODELS = (NEBIUS_VL_MODEL, "nvidia/Nemotron-3_5-Lightning")


def nebius_preset() -> Provider:
    """Nebius Token Factory 프리셋 — 기존 openai_compat 경로 재사용, 키는 환경 변수 이름만, 기본 꺼짐."""
    return Provider(
        id="nebius",
        kind="openai_compat",
        base_url=NEBIUS_BASE_URL,
        api_key_env=NEBIUS_API_KEY_ENV,
        enabled=False,
    )


class ProvidersSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Provider] = Field(
        default_factory=lambda: [Provider(id="ollama", kind="ollama", base_url="http://127.0.0.1:11434")]
    )

    @field_validator("items")
    @classmethod
    def _unique(cls, v: list[Provider]) -> list[Provider]:
        ids = [p.id for p in v]
        if len(ids) != len(set(ids)):
            raise ValueError("제공자 ID가 중복됐어요")
        return v


class Price(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_kind: Literal["openai_compat", "anthropic"]
    model: str
    input_per_1k: float = Field(ge=0, description="입력 1,000토큰당 원")
    output_per_1k: float = Field(ge=0, description="출력 1,000토큰당 원")
    updated_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="단가를 확인한 날짜")


class PricingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Price] = Field(default_factory=list)
