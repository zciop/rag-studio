"""LLM 어댑터(rag_runtime, httpx). 비용·외부 전송 허용 여부는 호출하는 쪽(Studio Budget 검사)이 결정한다.

- ollama: 로컬(127.0.0.1) — 무료, 외부 전송 아님
- openai_compat: OpenAI 호환 /v1/chat/completions — 유료(paid=True)
- anthropic: /v1/messages — 유료(paid=True)
키 값은 저장하지 않고 환경 변수 이름만 받는다(ST02 규칙).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import socket
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from threading import Event, Thread
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import httpx

MAX_STREAM_CHARS = 1_000_000
POLL_S = 0.5  # 답을 기다리는 동안 취소를 확인하는 간격
DONE = object()

# 이 앱의 어댑터가 실제로 구현한 기능. 표에 없는 기능은 조용히 무시하지 않고 호출 전에 막는다.
# structured_output의 'model_dependent'는 규격은 보내지만 모델별 지원 여부를 앱이 확인하지 않았다는 뜻이다.
FEATURES: dict[str, dict[str, Any]] = {
    "ollama": {"structured_output": "supported", "streaming": True, "cancellation": True, "usage": True},
    "openai_compat": {"structured_output": "model_dependent", "streaming": True, "cancellation": True, "usage": True},
    "anthropic": {"structured_output": "unsupported", "streaming": False, "cancellation": False, "usage": True},
}


class LLMError(Exception):
    """rejected=True는 요청이 도달하지 못했거나 제공자가 생성 전에 거절(4xx·529)했다는 뜻이다.

    tokens는 답은 쓸 수 없지만 제공자가 사용량을 알려 준 경우다. 금액을 정산할 수 있다.
    """

    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = True,
        *,
        rejected: bool = False,
        retry_after: float | None = None,
        tokens: tuple[int, int] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable
        self.rejected, self.retry_after = rejected, retry_after
        self.tokens, self.meta = tokens, meta or {}


def require_feature(kind: str, feature: str) -> None:
    if FEATURES.get(kind, {}).get(feature) in (None, False, "unsupported"):
        raise LLMError(
            "CAPABILITY_UNSUPPORTED",
            f"{kind} 어댑터는 {feature} 기능을 지원하지 않아 호출하지 않았어요",
            retryable=False,
            rejected=True,
        )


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
    finish: str | None = None  # stop | length | … (제공자가 준 값)
    # 비용 원장에 남길 기록: request_id · status · cached_tokens · reasoning_tokens · response_sha256
    meta: dict[str, Any] = field(default_factory=dict)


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


def list_models(cfg: ProviderConfig, *, transport: httpx.BaseTransport | None = None) -> list[str]:
    """OpenAI 호환 GET /v1/models의 모델 ID 목록. 토큰을 쓰지 않으며 질문이나 문서를 보내지 않는다."""
    if cfg.kind != "openai_compat":
        raise LLMError("CAPABILITY_UNSUPPORTED", "이 제공자는 모델 목록 확인을 지원하지 않아요", False, rejected=True)
    base = cfg.base_url.rstrip("/")
    url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
    try:
        with httpx.Client(timeout=15.0, transport=transport, follow_redirects=False) as client:
            data = _ok(client.get(url, headers={"Authorization": f"Bearer {cfg.api_key()}"})).get("data")
            return sorted({m["id"] for m in data if isinstance(m.get("id"), str)})  # type: ignore[union-attr]
    except httpx.TimeoutException as e:
        raise LLMError("LLM_TIMEOUT", "15초 안에 답이 오지 않았어요", rejected=True) from e
    except httpx.TransportError as e:
        raise LLMError("LLM_UNREACHABLE", f"{base}에 연결하지 못했어요", rejected=True) from e
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답 형식이 올바르지 않아요", retryable=False) from e


def chat(
    cfg: ProviderConfig,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int = 512,
    temperature: float = 0.0,
    transport: httpx.BaseTransport | None = None,
    *,
    trust_env: bool = True,
    response_format: dict[str, Any] | None = None,
    extra_body: Mapping[str, Any] | None = None,
) -> LLMReply:
    """messages의 content는 문자열 또는 OpenAI 비전 parts 목록([{"type":"text",...},{"type":"image_url",...}]).

    extra_body는 openai_compat 요청에만 더한다(예: 추론 끄기 chat_template_kwargs). 정해 둔 필드는 덮어쓰지 않는다.

    response_format(구조화 출력)은 openai_compat은 그대로, ollama는 format으로 옮겨 보낸다. anthropic은 막는다.
    """
    if response_format is not None:
        require_feature(cfg.kind, "structured_output")
    base = cfg.base_url.rstrip("/")
    payload_messages = [dict(m) for m in messages]
    try:
        with httpx.Client(timeout=cfg.timeout, transport=transport, follow_redirects=False, trust_env=trust_env) as c:
            if cfg.kind == "ollama":
                local: dict[str, Any] = {
                    "model": cfg.model,
                    "messages": payload_messages,
                    "stream": False,
                    "options": {"temperature": temperature, "num_predict": max_tokens},
                }
                if response_format is not None:
                    local["format"] = _ollama_format(response_format)
                r = c.post(f"{base}/api/chat", json=local)
                d = _ok(r)
                content = (d.get("message") or {}).get("content")
                if not isinstance(content, str):
                    raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답에 답 본문이 없어요", retryable=False)
                return LLMReply(content, d.get("prompt_eval_count"), d.get("eval_count"), d.get("done_reason"))
            if cfg.kind == "openai_compat":
                body: dict[str, Any] = {
                    **(extra_body or {}),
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
                return _openai_reply(d, r)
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
                finish = "length" if d.get("stop_reason") == "max_tokens" else d.get("stop_reason")
                return LLMReply(text, u.get("input_tokens"), u.get("output_tokens"), finish, _reply_meta(r, d, text))
    except httpx.TimeoutException as e:
        raise LLMError(
            "LLM_TIMEOUT",
            f"{cfg.timeout:.0f}초 안에 답이 오지 않았어요 — 근거가 없다는 뜻은 아니에요",
            rejected=isinstance(e, httpx.ConnectTimeout),
        ) from e
    except (httpx.ConnectError, httpx.ProxyError) as e:
        raise LLMError(
            "LLM_UNREACHABLE", f"{base}에 연결하지 못했어요 — 서버가 켜져 있는지 확인하세요", rejected=True
        ) from e
    except httpx.TransportError as e:
        # 요청을 보낸 뒤 끊겼다. 생성됐을 수 있으므로 과금 여부를 모르는 것으로 둔다.
        raise LLMError("LLM_STREAM_INTERRUPTED", "응답을 받는 도중 연결이 끊겼어요") from e
    except (ValueError, AttributeError, IndexError, TypeError, KeyError) as e:
        raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답 형식이 올바르지 않아요", retryable=False) from e
    raise LLMError("PROVIDER_UNKNOWN", f"알 수 없는 제공자: {cfg.kind}", retryable=False)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _reply_meta(r: httpx.Response, d: Mapping[str, Any], text: str) -> dict[str, Any]:
    """원장에 남길 응답 기록. 답 원문은 넣지 않고 지문만 남긴다."""
    usage = d.get("usage") or {}
    details_in = usage.get("prompt_tokens_details") or {}
    details_out = usage.get("completion_tokens_details") or {}
    return {
        "status": r.status_code,
        "request_id": str(r.headers.get("x-request-id") or d.get("id") or "")[:120] or None,
        "cached_tokens": _count(details_in.get("cached_tokens")),
        "reasoning_tokens": _count(details_out.get("reasoning_tokens")),
        "response_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def _openai_reply(d: Mapping[str, Any], r: httpx.Response) -> LLMReply:
    """OpenAI 호환 응답을 읽는다. 답이 비어 있어도 사용량이 있으면 함께 알려 금액을 정산하게 한다."""
    usage = d.get("usage") or {}
    tin, tout = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
    tokens = (tin, tout) if tin is not None and tout is not None else None
    choice = (d.get("choices") or [{}])[0] or {}
    finish = choice.get("finish_reason")
    content = (choice.get("message") or {}).get("content")
    if not isinstance(content, str):
        meta = _reply_meta(r, d, "") | {"finish": finish}
        if finish == "length":
            raise LLMError(
                "LLM_OUTPUT_TRUNCATED",
                "출력 한도 안에서 답을 만들지 못했어요 — 추론이 한도를 모두 썼을 수 있어요",
                retryable=False,
                tokens=tokens,
                meta=meta,
            )
        raise LLMError(
            "LLM_RESPONSE_INVALID", "제공자 응답에 답 본문이 없어요", retryable=False, tokens=tokens, meta=meta
        )
    return LLMReply(
        content, usage.get("prompt_tokens"), usage.get("completion_tokens"), finish, _reply_meta(r, d, content)
    )


def _ollama_format(response_format: Mapping[str, Any]) -> Any:
    if response_format.get("type") == "json_schema":
        return response_format["json_schema"]["schema"]
    return "json"


def stream(
    cfg: ProviderConfig,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int = 512,
    temperature: float = 0.0,
    transport: httpx.BaseTransport | None = None,
    *,
    trust_env: bool = True,
    response_format: dict[str, Any] | None = None,
    cancel: Callable[[], bool] | None = None,
    context_tokens: int | None = None,
) -> LLMReply:
    """조각으로 받으며 취소와 전체 시간 제한을 확인한다. 중간에 끊긴 응답을 완성된 답으로 돌려주지 않는다.

    취소와 마감은 첫 조각을 기다리는 동안에도 POLL_S 간격으로 확인한다.
    """
    require_feature(cfg.kind, "streaming")
    if response_format is not None:
        require_feature(cfg.kind, "structured_output")
    base = cfg.base_url.rstrip("/")
    headers: dict[str, str] = {}
    body: dict[str, Any] = {"model": cfg.model, "messages": [dict(m) for m in messages], "stream": True}
    if cfg.kind == "ollama":
        url = f"{base}/api/chat"
        body["options"] = {"temperature": temperature, "num_predict": max_tokens}
        if context_tokens is not None:
            body["options"]["num_ctx"] = context_tokens
        if response_format is not None:
            body["format"] = _ollama_format(response_format)
    else:
        url = _openai_chat_url(base)
        headers["Authorization"] = f"Bearer {cfg.api_key()}"
        body |= {"max_tokens": max_tokens, "temperature": temperature, "stream_options": {"include_usage": True}}
        if response_format is not None:
            body["response_format"] = response_format
    deadline = monotonic() + cfg.timeout
    parts: list[str] = []
    size = 0
    tin = tout = None
    finish: str | None = None
    done = False
    # 읽기를 기다리는 동안에도 취소와 전체 마감을 지키도록 받는 일은 다른 스레드가 하고 여기서는 조각을 꺼내기만 한다.
    # httpx의 읽기 제한은 조각마다 새로 시작하고, 다른 스레드에서 연결을 끊어도 Windows에서는 읽기가 바로 깨지 않는다.
    pump = _Pump(cfg, url, headers, body, transport, trust_env)
    try:
        while True:
            if cancel is not None and cancel():
                raise LLMError("LLM_CANCELLED", "사용자가 호출을 취소했어요", retryable=False)
            check_deadline(deadline)
            try:
                event = pump.items.get(timeout=min(POLL_S, max(deadline - monotonic(), 0.001)))
            except queue.Empty:
                continue
            if isinstance(event, BaseException):
                raise event
            if event is None:
                break
            if event is DONE:
                done = True
                break
            if event.get("error"):
                raise LLMError("LLM_HTTP", "제공자가 생성 도중 오류를 보냈어요")
            if cfg.kind == "ollama":
                piece = (event.get("message") or {}).get("content") or ""
                if event.get("done"):
                    done, finish = True, event.get("done_reason")
                    tin, tout = event.get("prompt_eval_count"), event.get("eval_count")
            else:
                usage = event.get("usage") or {}
                tin, tout = usage.get("prompt_tokens", tin), usage.get("completion_tokens", tout)
                choice = (event.get("choices") or [{}])[0]
                piece = (choice.get("delta") or {}).get("content") or ""
                finish = choice.get("finish_reason") or finish
            parts.append(piece)
            size += len(piece)
            if size > MAX_STREAM_CHARS:
                raise LLMError("LLM_RESPONSE_INVALID", "응답이 너무 길어 중단했어요", retryable=False)
    except httpx.TimeoutException as e:
        raise LLMError(
            "LLM_TIMEOUT",
            f"{cfg.timeout:.0f}초 안에 답이 오지 않았어요",
            rejected=isinstance(e, httpx.ConnectTimeout),
        ) from e
    except httpx.ConnectError as e:
        raise LLMError("LLM_UNREACHABLE", f"{base}에 연결하지 못했어요", rejected=True) from e
    except httpx.TransportError as e:
        raise LLMError("LLM_STREAM_INTERRUPTED", "응답을 받는 도중 연결이 끊겼어요") from e
    except (ValueError, AttributeError, IndexError, TypeError, KeyError) as e:
        raise LLMError("LLM_RESPONSE_INVALID", "제공자 응답 형식이 올바르지 않아요", retryable=False) from e
    finally:
        pump.stop()
    if not done:
        raise LLMError("LLM_STREAM_INTERRUPTED", "응답이 끝나기 전에 연결이 닫혔어요")
    return LLMReply("".join(parts), tin, tout, finish)


class _Pump:
    """응답 조각을 다른 스레드에서 받아 큐에 넣는다. 정상 종료는 None, 실패는 예외 자체를 넣는다."""

    def __init__(
        self,
        cfg: ProviderConfig,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        transport: httpx.BaseTransport | None,
        trust_env: bool,
    ):
        self.items: queue.Queue[Any] = queue.Queue(maxsize=2)  # 받는 쪽보다 앞서 쌓지 않는다
        self.stopped = Event()
        self.response: httpx.Response | None = None
        self.args = (cfg, url, headers, body, transport, trust_env)
        Thread(target=self._run, name="llm-stream", daemon=True).start()

    def _run(self) -> None:
        cfg, url, headers, body, transport, trust_env = self.args
        try:
            with (
                httpx.Client(
                    timeout=cfg.timeout, transport=transport, follow_redirects=False, trust_env=trust_env
                ) as c,
                c.stream("POST", url, headers=headers, json=body) as r,
            ):
                self.response = r
                if r.status_code != 200:
                    r.read()
                    _ok(r)
                    raise LLMError(
                        "LLM_HTTP", f"제공자가 예상하지 못한 응답을 보냈어요({r.status_code})", retryable=False
                    )
                for event in _events(r, cfg.kind):
                    if self.stopped.is_set():
                        return
                    self._put(event)
            self._put(None)
        except BaseException as e:  # noqa: BLE001 — 받는 쪽에서 그대로 다시 던진다
            self._put(e)

    def _put(self, item: Any) -> None:
        while not self.stopped.is_set():
            with contextlib.suppress(queue.Full):
                self.items.put(item, timeout=POLL_S)
                return

    def stop(self) -> None:
        """더 받지 않는다. 연결을 끊어 서버도 생성을 멈추게 한다."""
        self.stopped.set()
        network = self.response.extensions.get("network_stream") if self.response is not None else None
        sock = network.get_extra_info("socket") if network is not None else None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


def _events(r: httpx.Response, kind: str) -> Iterator[Any]:
    """ollama는 줄마다 JSON, OpenAI 호환은 SSE. SSE의 [DONE]은 DONE으로 돌려준다."""
    for line in r.iter_lines():
        text = line.strip()
        if kind != "ollama":
            if not text.startswith("data:"):
                yield {}  # 연결 유지용 주석도 돌려줘 취소와 시간 제한을 확인하게 한다
                continue
            text = text[5:].strip()
            if text == "[DONE]":
                yield DONE
                return
        if text:
            yield json.loads(text)


def _retry_after(r: httpx.Response) -> float | None:
    try:
        return max(0.0, float(r.headers["Retry-After"]))
    except (KeyError, ValueError):
        return None


def _ok(r: httpx.Response) -> dict[str, Any]:
    if r.status_code in (401, 403):
        raise LLMError(
            "LLM_AUTH", f"인증이 거부됐어요({r.status_code}) — 키를 확인하세요", retryable=False, rejected=True
        )
    if r.status_code == 429:
        raise LLMError(
            "LLM_RATE_LIMIT",
            "요청 한도에 걸렸어요(429) — 잠시 뒤 다시 시도하세요",
            rejected=True,
            retry_after=_retry_after(r),
        )
    if r.status_code == 529:
        # Nebius Token Factory: 서버가 붐벼 생성을 시작하지 않았다는 응답. 잠시 뒤 다시 보내라고 안내한다.
        raise LLMError(
            "LLM_OVERLOADED",
            "제공자가 지금 붐벼 요청을 받지 않았어요(529) — 잠시 뒤 다시 시도하세요",
            rejected=True,
            retry_after=_retry_after(r),
        )
    if r.status_code >= 400:
        client_error = r.status_code < 500 and r.status_code != 408  # 408은 처리 여부를 알 수 없다
        raise LLMError(
            "LLM_HTTP",
            f"제공자가 오류를 돌려줬어요({r.status_code})",
            retryable=not client_error,
            rejected=client_error,
            retry_after=_retry_after(r),
        )
    return r.json()
