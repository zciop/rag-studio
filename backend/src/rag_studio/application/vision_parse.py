"""Nebius Token Factory 직결 NVIDIA Nemotron 3.5 Super VL 파싱 슬롯(Phase 2) — 기본 꺼짐·예산 게이트 경유.

parsers.parse는 순수 함수라 예산·외부 전송 게이트를 통과할 수 없다. 외부 유료 비전 호출은 이 모듈에서만
budget.provider(존재·켜짐) → 직결 주소 확인 → 키 환경 변수 확인 → budget.call(예약 → 호출 → 정산) 순서로 한다.
어느 단계든 막히면 네트워크 호출 0회로 실패한다.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..adapters import nemotron_vl
from ..adapters.parsers import ParseError, ParseResult
from ..domain.providers import NEBIUS_BASE_URL, Provider
from ..errors import DomainError
from ..runtime import llm
from ..storage.files import FileStore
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


class PageStore:
    """읽은 쪽의 모델 응답을 프로젝트 파일로 저장한다. 원문 지문·모델·지시문 버전·추론 설정이 같을 때만 다시 쓴다."""

    def __init__(self, files: FileStore, pid: str, data: bytes, thinking: bool, *, refresh: bool = False) -> None:
        self.files, self.pid, self.refresh = files, pid, refresh
        self.fresh: set[int] = set()  # 이번 실행에서 새로 읽은 쪽
        self.digest = hashlib.sha256(data).hexdigest()
        setting = json.dumps([nemotron_vl.MODEL, nemotron_vl.PROMPT_VERSION, thinking])
        self.config = hashlib.sha256(setting.encode()).hexdigest()[:12]

    def key(self, page: int) -> str:
        return f"vision/{self.digest[:32]}/{self.config}/{page}.json"

    def load(self, page: int) -> str | None:
        if (self.refresh and page not in self.fresh) or not self.files.exists(self.pid, self.key(page)):
            return None
        try:
            saved = json.loads(self.files.get(self.pid, self.key(page)))
            text = saved["text"]
            nemotron_vl.parse_page_output(text, page=page)
        except (ValueError, KeyError, TypeError, ParseError):
            return None
        return text

    def store(self, page: int, text: str) -> None:
        body = {"model": nemotron_vl.MODEL, "page": page, "source_sha256": self.digest, "text": text}
        self.files.put(self.pid, self.key(page), json.dumps(body, ensure_ascii=False).encode("utf-8"))
        self.fresh.add(page)


def _thinking(options: dict[str, Any]) -> bool:
    value = options.get("vision_thinking", False)
    if not isinstance(value, bool):
        raise ParseError("VISION_OPTION_INVALID", "추론 설정은 켜기 또는 끄기예요")
    return value


def _provider(s: Session, options: dict[str, Any]) -> Provider:
    provider_id = options.get("provider_id") or DEFAULT_PROVIDER_ID
    if not isinstance(provider_id, str) or not PROVIDER_ID.match(provider_id):
        raise ParseError("VISION_OPTION_INVALID", "파싱 제공자 ID 형식이 올바르지 않아요")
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
    return p


def direct_provider(s: Session) -> Provider:
    """직결 주소와 키 이름을 확인한 Nebius 제공자. 영역 복구가 같은 확인을 쓴다."""
    return _provider(s, {})


def preview(s: Session, files: FileStore, pid: str, kind: str, data: bytes, options: dict[str, Any]) -> dict[str, Any]:
    """보내기 전에 보여 줄 것: 보낼 쪽·이미 읽은 쪽·최대 비용·막는 이유. 네트워크 호출은 하지 않는다."""
    if kind not in ("pdf", "png", "jpg", "jpeg"):
        raise ParseError("OCR_PROFILE_INVALID", "Nebius Nemotron VL 파싱은 PDF·PNG·JPG에만 지원해요")
    saved = PageStore(files, pid, data, _thinking(options), refresh=options.get("vision_refresh") is True)
    selected = nemotron_vl.select_pages(data, _pages_option(options.get("pages")))[1] if kind == "pdf" else [1]
    kept, now, remaining = nemotron_vl.pages_to_read(selected, saved)
    # 쪽 이미지는 PAGE_PIXEL_BUDGET 이하로만 만들므로 그 크기를 상한으로 잡는다.
    image_tokens = nemotron_vl.PAGE_PIXEL_BUDGET // 750 + 1
    out: dict[str, Any] = {
        "model": nemotron_vl.MODEL,
        "endpoint": nemotron_vl.ENDPOINT_HOST,
        "pages": now,
        "saved_pages": kept,
        "remaining": len(remaining),
        "tokens_out_max": nemotron_vl.MAX_TOKENS,
        "cost_max": None,
        "price_updated_at": None,
        "blocker": None,
    }
    if not now:
        return out
    try:
        p = _provider(s, options)
        info = budget.gate(
            s,
            pid,
            p,
            nemotron_vl.MODEL,
            nemotron_vl.SYSTEM_PROMPT,
            nemotron_vl.MAX_TOKENS,
            True,
            extra_input_tokens=image_tokens,
        )
        out |= {"cost_max": round(info["estimate"] * len(now), 2), "price_updated_at": info["price_updated_at"]}
        if out["cost_max"] > info["remaining"]:
            raise DomainError("BUDGET_EXCEEDED", "이 쪽들을 모두 읽기에는 남은 한도가 모자라요", status_code=402)
    except (ParseError, DomainError) as exc:
        out["blocker"] = {"code": exc.code, "message": exc.message}
    return out


def parse_document(
    s: Session,
    project_id: str,
    kind: str,
    data: bytes,
    options: dict[str, Any],
    files: FileStore | None = None,
) -> ParseResult:
    """게이트를 통과한 경우에만 Nemotron VL로 호출한다. 실패는 ParseError 또는 DomainError(게이트)로 알린다.

    files를 주면 읽은 쪽을 저장해 두고, 다음 실행에서 같은 쪽을 다시 보내지 않는다.
    """
    if kind not in ("pdf", "png", "jpg", "jpeg"):
        raise ParseError("OCR_PROFILE_INVALID", "Nebius Nemotron VL 파싱은 PDF·PNG·JPG에만 지원해요")
    pages = _pages_option(options.get("pages"))
    thinking = _thinking(options)
    p = _provider(s, options)
    refresh = options.get("vision_refresh") is True
    saved = PageStore(files, project_id, data, thinking, refresh=refresh) if files is not None else None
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
                extra_body=None if thinking else nemotron_vl.NO_THINKING,
                retries=2,
                stage="vision",
            )
        except llm.LLMError as exc:
            raise ParseError(exc.code, exc.message, retryable=exc.retryable) from exc
        return reply

    if kind == "pdf":
        return nemotron_vl.parse_pdf_nemotron_vl(data, pages=pages, read=read, saved=saved)
    return nemotron_vl.parse_image_nemotron_vl(kind, data, read=read, saved=saved)
