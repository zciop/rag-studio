"""앱 설정 섹션(ST01 일반 · ST06 비용 · ST09 보안). 값이 없으면 기본값을 쓴다."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .providers import PricingSettings, ProvidersSettings

HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GeneralSettings(_Section):
    """ST01 일반."""

    ui_language: Literal["ko", "en"] = "ko"
    theme: Literal["light", "dark", "system"] = "light"
    term_order: Literal["plain_first", "term_first"] = Field(
        "plain_first", description="쉬운 말 먼저 · 기술 용어 병기 순서"
    )
    default_project_language: Literal["ko", "en", "mixed"] = "ko"
    start_page: Literal["continue", "projects"] = "continue"


class BudgetSettings(_Section):
    """ST06 비용. 기본 0원 — 유료 호출 0회."""

    app_limit: float = Field(0.0, ge=0, description="월 앱 전체 한도(원)")
    currency: Literal["KRW"] = "KRW"
    on_limit: Literal["stop_save_partial"] = "stop_save_partial"
    warn_ratio: float = Field(0.7, gt=0, lt=1)
    krw_per_usd: float = Field(0.0, ge=0, le=100_000, description="달러 병기용 환율. 0이면 원화만 보여 준다")


class SecuritySettings(_Section):
    """ST09 보안·개인정보. bind는 로컬 모드에서 바꿀 수 없다(읽기 전용 표시)."""

    external_transfer: Literal["block", "ask"] = "block"
    log_scope: Literal["codes_only", "with_inputs"] = "codes_only"
    url_allowlist: list[str] = Field(default_factory=list, description="외부 RAG 연결 허용 host")
    usage_stats: bool = False
    folder_roots: list[str] = Field(default_factory=list, max_length=20, description="동기화를 허용한 내 PC 폴더")
    local_programs: Literal["block", "ask"] = "block"

    @field_validator("folder_roots")
    @classmethod
    def _folders(cls, v: list[str]) -> list[str]:
        out = []
        for f in v:
            path = Path(f.strip())
            if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
                raise ValueError(f"드라이브 전체가 아닌 폴더의 전체 경로를 적으세요: {f!r}")
            out.append(str(path))
        return sorted(set(out))

    @field_validator("url_allowlist")
    @classmethod
    def _hosts(cls, v: list[str]) -> list[str]:
        out = []
        for h in v:
            h = h.strip().lower()
            if not HOST_RE.match(h):
                raise ValueError(f"host 형식이 아니에요: {h!r} (스킴·경로 없이 example.com 형태)")
            if h in ("localhost",) or h.endswith(".local") or h.endswith(".internal"):
                raise ValueError(f"사설·로컬 주소는 허용 목록에 넣을 수 없어요: {h}")
            out.append(h)
        return sorted(set(out))


class ComputeSettings(_Section):
    embedding_batch: int = Field(32, ge=1, le=128)
    concurrent_jobs: Literal[1] = 1


SECTIONS: dict[str, type[BaseModel]] = {
    "compute": ComputeSettings,
    "general": GeneralSettings,
    "budget": BudgetSettings,
    "security": SecuritySettings,
    "providers": ProvidersSettings,
    "pricing": PricingSettings,
}
