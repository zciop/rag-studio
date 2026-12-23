"""Nebius Token Factory 직결 NVIDIA Nemotron 3.5 Super VL 파싱 슬롯(Phase 2) — 기본 꺼짐·예산 게이트 경유.

parsers.parse는 순수 함수라 예산·외부 전송 게이트를 통과할 수 없다. 외부 유료 비전 호출은 이 모듈에서만
budget.provider(존재·켜짐) → 직결 주소 확인 → 키 환경 변수 확인 → budget.call(예약 → 호출 → 정산) 순서로 한다.
어느 단계든 막히면 네트워크 호출 0회로 실패한다.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..adapters import nemotron_vl
from ..adapters.parsers import ParseError, ParseResult
from ..domain.providers import NEBIUS_BASE_URL
from ..runtime import llm
from . import budget

PROFILE = nemotron_vl.PROFILE
DEFAULT_PROVIDER_ID = "nebius"
TRANSPORT: httpx.BaseTransport | None = None  # 테스트에서 제공자 HTTP 응답을 재현할 때만 바꾼다
PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")


def requested(options: dict[str, Any] | None) -> bool:
    """parse_options가 Nemotron VL 프로필을 요청하는지(ocr_profile 또는 image_engine)."""
    options = options or {}
    return options.get("ocr_profile") == PROFILE or options.get("image_engine") == PROFILE


def _pages_option(value: Any) -> list[int] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) > nemotron_vl.MAX_PAGES
        or any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in value)
    ):
        raise ParseError(
            "VISION_OPTION_INVALID", f"pages는 1 이상의 쪽 번호 정수 목록(최대 {nemotron_vl.MAX_PAGES}개)이어야 해요"
        )
    return value


def parse_document(s: Session, project_id: str, kind: str, data: bytes, options: dict[str, Any]) -> ParseResult:
    """게이트를 통과한 경우에만 Nemotron VL로 호출한다. 실패는 ParseError 또는 DomainError(게이트)로 알린다."""
    if kind not in ("pdf", "png", "jpg", "jpeg"):
        raise ParseError("OCR_PROFILE_INVALID", "Nebius Nemotron VL 파싱은 PDF·PNG·JPG에만 지원해요")
    provider_id = options.get("provider_id") or DEFAULT_PROVIDER_ID
    if not isinstance(provider_id, str) or not PROVIDER_ID.match(provider_id):
        raise ParseError("VISION_OPTION_INVALID", "파싱 제공자 ID 형식이 올바르지 않아요")
    pages = _pages_option(options.get("pages"))
    p = budget.provider(s, provider_id)  # 없거나 꺼져 있으면 DomainError(PROVIDER_UNKNOWN / PROVIDER_DISABLED)
    if p.kind != "openai_compat":
        raise ParseError("VISION_PROVIDER_KIND", "Nebius Nemotron VL 파싱은 OpenAI 호환 종류의 제공자만 쓸 수 있어요")
    if not nemotron_vl.direct_endpoint(p.base_url):
        raise ParseError(
            "VISION_ENDPOINT_INVALID",
            f"Nebius Nemotron VL 파싱은 Token Factory 직결 주소({NEBIUS_BASE_URL})만 사용할 수 있어요"
            " — 제3자 라우터 주소는 허용하지 않아요",
        )
    nemotron_vl.require_available(p.api_key_env)
    confirmed = options.get("confirm_cost") is True

    def read(messages: list[dict[str, Any]], extra_input_tokens: int) -> llm.LLMReply:
        try:
            reply, _cost, _info = budget.call(
                s,
                project_id,
                p,
                nemotron_vl.MODEL,
                messages,
                nemotron_vl.MAX_TOKENS,
                confirmed,
                transport=TRANSPORT,
                response_format=nemotron_vl.response_format(),
                extra_input_tokens=extra_input_tokens,
                trust_env=False,
            )
        except llm.LLMError as exc:
            raise ParseError(exc.code, exc.message, retryable=exc.retryable) from exc
        return reply

    if kind == "pdf":
        return nemotron_vl.parse_pdf_nemotron_vl(data, pages=pages, read=read)
    return nemotron_vl.parse_image_nemotron_vl(kind, data, read=read)
