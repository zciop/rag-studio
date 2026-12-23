"""LLM 어댑터(rag_runtime, httpx). 비용·외부 전송 허용 여부는 호출하는 쪽(Studio Budget 검사)이 결정한다.

- ollama: 로컬(127.0.0.1) — 무료, 외부 전송 아님
- openai_compat: OpenAI 호환 /v1/chat/completions — 유료(paid=True)
- anthropic: /v1/messages — 유료(paid=True)
키 값은 저장하지 않고 환경 변수 이름만 받는다(ST02 규칙).
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import httpx


class LLMError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


def message_text(content: Any) -> str:
    """메시지 content의 텍스트 부분만 꺼낸다. 비전 메시지(content가 parts 목록)의 image_url은 세지 않는다."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    return str(content)


def _openai_chat_url(base: str) -> str:
    """OpenAI 호환 대화 엔드포인트. base가 /v1까지 포함(예: Nebius Token Factory)해도 /v1이 겹치지 않는다."""
    return f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"


def remaining_timeout(deadline: float | None, default: float = 60.0) -> float:
    """문항의 monotonic 절대 마감까지 남은 시간. 마감 후 새 요청을 보내지 않는다."""
    if deadline is None:
        return default
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise LLMError("LLM_TIMEOUT", "문항의 제한 시간이 끝났어요")
    return min(default, remaining)


def check_deadline(deadline: float | None) -> None:
    remaining_timeout(deadline)


@dataclass
class LLMReply:
    text: str
    tokens_in: int | None
    tokens_out: int | None


@dataclass
class ProviderConfig:
    kind: str  # ollama | openai_compat | anthropic
    base_url: str
    model: str
    api_key_env: str | None = None
    timeout: float = 60.0

    @property
    def paid(self) -> bool:
        return self.kind != "ollama"

    def api_key(self) -> str:
        if not self.api_key_env:
            raise LLMError("API_KEY_MISSING", "API 키 환경 변수 이름이 설정되지 않았어요", retryable=False)
        val = os.environ.get(self.api_key_env)
        if not val:
            raise LLMError(
                "API_KEY_MISSING",
                f"환경 변수 {self.api_key_env}에 키가 없어요 — 키 값은 저장하지 않아요",
                retryable=False,
            )
        return val


def installed_ollama_models(base_url: str, *, transport: httpx.BaseTransport | None = None) -> list[str]:
    """Read local model names only: no prompt, download, external transfer or proxy."""
    url = urlsplit(base_url)
    if url.scheme not in ("http", "https") or url.hostname not in ("127.0.0.1", "::1") or url.username or url.password:
        raise LLMError("LOCAL_PROVIDER_REQUIRED", "로컬 Ollama 주소만 확인할 수 있어요", retryable=False)
    if url.path not in ("", "/") or url.query or url.fragment:
        raise LLMError("LOCAL_PROVIDER_REQUIRED", "Ollama 서버 기본 주소를 입력하세요", retryable=False)
    try:
        with httpx.Client(timeout=5.0, transport=transport, follow_redirects=False, trust_env=False) as client:
            response = client.get(base_url.rstrip("/") + "/api/tags")
            if response.status_code != 200:
                raise LLMError("OLLAMA_CHECK_FAILED", "로컬 모델 목록을 읽지 못했어요")
            models = response.json().get("models")
            if not isinstance(models, list):
                raise LLMError("OLLAMA_CHECK_FAILED", "로컬 모델 목록 형식이 올바르지 않아요")
            names = [m.get("name") for m in models if isinstance(m, dict)]
            return sorted({name for name in names if isinstance(name, str) and name})
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise LLMError("OLLAMA_CHECK_FAILED", "Ollama 연결과 모델 설치를 확인하세요") from exc


def chat(
    cfg: ProviderConfig,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int = 512,
    temperature: float = 0.0,
    transport: httpx.BaseTransport | None = None,
    *,
    trust_env: bool = True,
    response_format: dict[str, Any] | None = None,
) -> LLMReply:
    """messages의 content는 문자열 또는 OpenAI 비전 parts 목록([{"type":"text",...},{"type":"image_url",...}]).

    response_format은 openai_compat에서만 본문에 실린다(구조화 출력). 기존 ollama·anthropic 경로는 그대로다.
    """
    base = cfg.base_url.rstrip("/")
    payload_messages = [dict(m) for m in messages]
    try:
        with httpx.Client(timeout=cfg.timeout, transport=transport, follow_redirects=False, trust_env=trust_env) as c:
            if cfg.kind == "ollama":
                r = c.post(
                    f"{base}/api/chat",
                    json={
                        "model": cfg.model,
                        "messages": payload_messages,
                        "stream": False,
                        "options": {"temperature": temperature, "num_predict": max_tokens},
                    },
                )
                d = _ok(r)
                return LLMReply(d["message"]["content"], d.get("prompt_eval_count"), d.get("eval_count"))
            if cfg.kind == "openai_compat":
                body: dict[str, Any] = {
                    "model": cfg.model,
                    "messages": payload_messages,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                }
                if response_format is not None:
                    body["response_format"] = response_format
                r = c.post(
                    _openai_chat_url(base),
                    headers={"Authorization": f"Bearer {cfg.api_key()}"},
                    json=body,
                )
                d = _ok(r)
                u = d.get("usage") or {}
                try:
                    content = d["choices"][0]["message"]["content"]
                except (KeyError, IndexError, TypeError) as e:
                    raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답에 답 본문이 없어요", retryable=False) from e
                if not isinstance(content, str):
                    raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답 본문 형식이 올바르지 않아요", retryable=False)
                return LLMReply(content, u.get("prompt_tokens"), u.get("completion_tokens"))
            if cfg.kind == "anthropic":
                system = "\n".join(message_text(m["content"]) for m in messages if m["role"] == "system")
                rest = [m for m in payload_messages if m["role"] != "system"]
                r = c.post(
                    f"{base}/v1/messages",
                    headers={"x-api-key": cfg.api_key(), "anthropic-version": "2023-06-01"},
                    json={
                        "model": cfg.model,
                        "system": system,
                        "messages": rest,
                        "max_tokens": max_tokens,
                        "temperature": temperature,
                    },
                )
                d = _ok(r)
                u = d.get("usage") or {}
                text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
                return LLMReply(text, u.get("input_tokens"), u.get("output_tokens"))
    except httpx.TimeoutException as e:
        raise LLMError(
            "LLM_TIMEOUT", f"{cfg.timeout:.0f}초 안에 답이 오지 않았어요 — 근거가 없다는 뜻은 아니에요"
        ) from e
    except httpx.ConnectError as e:
        raise LLMError("LLM_UNREACHABLE", f"{base}에 연결하지 못했어요 — 서버가 켜져 있는지 확인하세요") from e
    raise LLMError("PROVIDER_UNKNOWN", f"알 수 없는 제공자: {cfg.kind}", retryable=False)


def _ok(r: httpx.Response) -> dict[str, Any]:
    if r.status_code in (401, 403):
        raise LLMError("LLM_AUTH", f"인증이 거부됐어요({r.status_code}) — 키를 확인하세요", retryable=False)
    if r.status_code == 429:
        raise LLMError("LLM_RATE_LIMIT", "요청 한도에 걸렸어요(429) — 잠시 뒤 다시 시도하세요")
    if r.status_code >= 400:
        raise LLMError("LLM_HTTP", f"제공자가 오류를 돌려줬어요({r.status_code})")
    return r.json()
