"""영역 그림을 읽는 판독기. 모두 같은 RegionReader 계약을 따르므로 서로 바꿔 끼울 수 있다.

- 판독기는 PageOutput JSON 글만 돌려준다. 원문 대조와 보류 판단은 부르는 쪽이 똑같이 한다.
- 외부 호출은 여기서 하지 않는다. 예산과 외부 전송 확인을 거친 read 콜백을 받아서 쓴다.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..domain.run_mode import RunMode
from ..runtime import llm
from .nemotron_vl import MAX_TOKENS, SYSTEM_PROMPT, data_url, estimate_image_tokens
from .parsers import ParseError

PROMPT_VERSION = 1  # 지시문을 바꾸면 올린다. 저장한 응답을 다시 쓰지 않게 한다
HINTS = {
    "scan": "This is a full scanned page.",
    "table": "This is one table. Return it in 'tables'.",
    "image": "This is one picture. Return its table in 'tables' and other printed text in 'blocks'.",
    "chart": (
        "This is one chart. Return the printed series, categories and values as one table in 'tables'. "
        "Leave a cell empty when its value is not printed. Never estimate a value from bar height or line position."
    ),
    "formula": "This is one formula. Return it as LaTeX in one 'text' block. Keep every sub- and superscript.",
}


@dataclass(frozen=True)
class RegionImage:
    id: str
    page: int
    kind: str
    png: bytes


@dataclass(frozen=True)
class RegionReply:
    text: str
    tokens_in: int | None = None
    tokens_out: int | None = None


def messages(region: RegionImage) -> list[dict[str, Any]]:
    """OpenAI 호환 비전 메시지. 문서 이름이나 다른 쪽의 글은 넣지 않는다."""
    hint = HINTS.get(region.kind, "")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": f"{hint} Extract this region's blocks.".strip()},
                {"type": "image_url", "image_url": {"url": data_url(region.png)}},
            ],
        },
    ]


def ollama_messages(region: RegionImage) -> list[dict[str, Any]]:
    """같은 지시문을 Ollama 형식(글과 images 목록)으로 바꾼다."""
    system, user = messages(region)
    image = base64.b64encode(region.png).decode("ascii")
    return [system, {"role": "user", "content": user["content"][0]["text"], "images": [image]}]


@dataclass(frozen=True)
class CallReader:
    """모델을 부르는 판독기. read는 예산·외부 전송 확인을 거친 콜백이다."""

    name: str
    mode: RunMode
    model: str
    call: Callable[[RegionImage, int], llm.LLMReply]

    @property
    def config(self) -> str:
        return hashlib.sha256(json.dumps([self.name, self.model, PROMPT_VERSION]).encode()).hexdigest()[:12]

    def read(self, region: RegionImage) -> RegionReply:
        reply = self.call(region, estimate_image_tokens(region.png))
        if reply.finish == "length":
            raise ParseError(
                "VISION_OUTPUT_TRUNCATED",
                f"{region.page}쪽의 결과가 출력 한도({MAX_TOKENS:,}토큰)에서 잘려 쓰지 않았어요"
                " — 쪽을 나눠 다시 읽으세요",
                retryable=False,
            )
        return RegionReply(reply.text, reply.tokens_in, reply.tokens_out)


@dataclass(frozen=True)
class FixtureReader:
    """미리 적어 둔 응답을 돌려주는 MOCK 판독기. 흐름과 안전 규칙을 확인할 때만 쓴다."""

    replies: Mapping[str, Any]  # 영역 ID → PageOutput
    name: str = "fixture"
    mode: RunMode = "MOCK"
    model: str = "fixture"

    @property
    def config(self) -> str:
        return hashlib.sha256(json.dumps(self.replies, sort_keys=True).encode()).hexdigest()[:12]

    def read(self, region: RegionImage) -> RegionReply:
        if region.id not in self.replies:
            raise ParseError("VISION_FIXTURE_MISSING", f"{region.id} 영역의 시험 응답이 없어요", retryable=False)
        return RegionReply(json.dumps(self.replies[region.id], ensure_ascii=False))


def load_fixture(path: Path, digest: str) -> FixtureReader | None:
    """원본 해시별로 적어 둔 시험 응답. 이 문서의 응답이 없으면 None."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = saved.get(digest) if isinstance(saved, dict) else None
    return FixtureReader(found) if isinstance(found, dict) else None
