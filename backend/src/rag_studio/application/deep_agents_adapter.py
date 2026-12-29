"""v6 C02 Deep Agents 패키지 연결부: `deepagents`가 설치돼 있으면 Studio 읽기 전용 도구로 에이전트를 만든다.

- 패키지·LangChain 모델 패키지가 없으면 `DEEP_AGENTS_NOT_INSTALLED`로 알려 주고 아무것도 설치하지 않는다.
  설치 안내: `uv pip install deepagents langchain-ollama`(로컬 Ollama) — 실행은 사용자가 고른다.
- 도구는 `agent_loop.Tool`을 평범한 파이썬 함수로 바꿔 넘긴다(읽기 전용만). 모델은 로컬 Ollama(ChatOllama)를 기본으로
  만들고, 다른 모델은 호출하는 쪽이 LangChain 모델 객체로 넘긴다(유료 모델은 Studio 예산 경계를 거치지 않으므로
  여기서 만들지 않는다).
- 이 연결부의 시험은 가짜 `deepagents` 모듈로 계약만 확인한다. 실제 패키지로 돌린 기록이 아니다.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Sequence
from typing import Any

from ..errors import DomainError
from ..runtime import agent_loop as A

INSTALL_HINT = "uv pip install deepagents langchain-ollama"


def _module(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise DomainError(
            "DEEP_AGENTS_NOT_INSTALLED",
            f"Deep Agents 패키지가 없어요. 쓰려면 {INSTALL_HINT}로 설치하세요",
            status_code=409,
        ) from exc


def as_function(tool: A.Tool) -> Callable[..., dict[str, Any]]:
    if not tool.read_only:
        raise DomainError("TOOL_NOT_READ_ONLY", f"쓰기 도구는 넘길 수 없어요: {tool.name}", status_code=422)

    def fn(query: str) -> dict[str, Any]:
        return dict(tool.run({"query": query}))

    fn.__name__ = tool.name
    fn.__doc__ = tool.description
    return fn


def ollama_model(base_url: str, model: str) -> Any:
    """로컬 Ollama 채팅 모델. 루프백 주소만 받는다."""
    if not base_url.startswith(("http://127.0.0.1", "http://[::1]", "http://localhost")):
        raise DomainError("LOCAL_PROVIDER_REQUIRED", "Ollama는 이 PC 주소만 쓸 수 있어요", status_code=403)
    return _module("langchain_ollama").ChatOllama(base_url=base_url, model=model, temperature=0)


def build(tools: Sequence[A.Tool], model: Any, instructions: str) -> Any:
    deepagents = _module("deepagents")
    return deepagents.create_deep_agent(tools=[as_function(t) for t in tools], instructions=instructions, model=model)


def run(agent: Any, question: str) -> dict[str, Any]:
    out = agent.invoke({"messages": [{"role": "user", "content": question}]})
    messages = out.get("messages", []) if isinstance(out, dict) else []
    last = messages[-1] if messages else None
    text = (
        getattr(last, "content", None)
        if last is not None and not isinstance(last, dict)
        else (last or {}).get("content")
    )
    return {"answer": text if isinstance(text, str) else "", "messages": len(messages), "runtime": "deepagents"}
