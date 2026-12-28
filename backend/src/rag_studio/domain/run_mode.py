"""실행 모드: 결과가 무엇으로 만들어졌는지와, 어떤 호출을 허용하는지를 한 곳에서 정한다.

- LOCAL: 이 컴퓨터에서 실제로 계산했다. 외부 호출이 없다.
- MOCK: 미리 적어 둔 응답을 썼다. 흐름 확인용이며 실제 모델 성능이 아니다.
- REHEARSAL: 운영에 쓸 제공자가 아닌 곳을 불렀다. 연습이며 운영 결과로 쓰지 않는다.
- LIVE: 운영에 쓸 제공자를 직접 불렀다.

RAG_STUDIO_RUN_MODE를 정하면 그 범위를 넘는 호출을 막는다. 정하지 않으면 앱 설정(외부 전송·한도·확인)만 따른다.
모드를 LIVE로 두어도 앱 설정의 차단을 풀지 않는다.
"""

from __future__ import annotations

import os
from typing import Literal, get_args
from urllib.parse import urlsplit

from .providers import NEBIUS_BASE_URL, Provider

RunMode = Literal["LOCAL", "MOCK", "REHEARSAL", "LIVE"]
ENV = "RAG_STUDIO_RUN_MODE"


def configured() -> RunMode | None:
    """환경 변수로 정한 모드. 모르는 값이면 가장 좁은 LOCAL로 본다."""
    raw = os.environ.get(ENV, "").strip().upper()
    if not raw:
        return None
    return next((m for m in get_args(RunMode) if m == raw), "LOCAL")


def of(provider: Provider) -> RunMode:
    """이 제공자를 부른 결과에 붙일 모드."""
    if not provider.paid:
        return "LOCAL"
    host = urlsplit(provider.base_url).hostname
    return "LIVE" if host == urlsplit(NEBIUS_BASE_URL).hostname else "REHEARSAL"


def allows(provider: Provider) -> bool:
    """정해 둔 모드가 이 제공자 호출을 허용하는지. LIVE는 직결 제공자만, REHEARSAL은 직결이 아닌 제공자만 부른다."""
    mode = configured()
    return mode is None or not provider.paid or mode == of(provider)
