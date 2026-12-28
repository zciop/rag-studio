"""모델·자료 파일 내려받기. 호출 제한(429)과 잠깐의 오류를 견딘다.

표준 라이브러리와 huggingface_hub만 쓴다. 측정 스크립트는 예전 런타임을 잴 때도 이 파일만 불러 쓴다(`studio_hub.py`).
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from pathlib import Path

# 모델 저장소가 잠시 막을 때 기다릴 수 있는 전체 시간(초). 자동 검사에서는 막힌 시간(5분 단위)을 넘길 만큼 기다리고,
# 화면에서 누른 설치는 오래 멈춰 있지 않게 곧 실패를 알려 사용자가 다시 누르게 한다.
HUB_WAIT = 600.0 if os.getenv("CI") else 20.0


def retry_after(exc: BaseException) -> float | None:
    """잠시 뒤 다시 하면 될 실패면 서버가 알려 준 대기 시간(없으면 0), 다시 해도 같은 실패면 None."""
    chain, e = [], exc
    while e is not None and e not in chain:
        chain.append(e)
        e = e.__cause__
    for e in chain:
        response = getattr(e, "response", None)
        if response is None:
            continue
        if response.status_code not in (408, 429, 500, 502, 503, 504):
            return None
        headers = {k.lower(): v for k, v in response.headers.items()}
        # 예: ratelimit: "api";r=0;t=137
        reset = re.search(r"r=0;t=(\d+)", headers.get("ratelimit", ""))
        given = reset[1] if reset else headers.get("retry-after", "")
        return float(given) if given.isdigit() else 0.0
    broken = any(isinstance(e, ConnectionError | TimeoutError) or type(e).__module__.startswith("httpx") for e in chain)
    return 0.0 if broken else None


def hub_retry[T](call: Callable[[], T], budget: float | None = None) -> T:
    """호출 제한(429)이나 잠깐의 서버·연결 오류면 기다렸다 다시 한다. 기다릴 시간이 budget초를 넘으면 실패한다."""
    left = HUB_WAIT if budget is None else budget
    pause = 2.0
    while True:
        try:
            return call()
        except Exception as exc:
            asked = retry_after(exc)
            wait = max(pause, (asked or 0.0) + 1)
            if asked is None or wait > left:
                raise
        time.sleep(wait)
        left -= wait
        pause *= 2


def hub_file(
    repo: str,
    name: str,
    revision: str | None,
    cache_dir: str | Path | None = None,
    repo_type: str | None = None,
) -> str:
    """받아 둔 파일이 있으면 그것을 쓰고, 없을 때만 내려받는다.

    huggingface_hub는 받아 둔 파일을 찾을 때도 먼저 인터넷에 접속하므로, 리비전을 알면 디스크부터 본다.
    """
    from huggingface_hub import hf_hub_download, try_to_load_from_cache

    if revision is not None:
        found = try_to_load_from_cache(repo, name, cache_dir=cache_dir, revision=revision, repo_type=repo_type)
        if isinstance(found, str):
            return found
    return hub_retry(
        lambda: hf_hub_download(repo, name, revision=revision, cache_dir=cache_dir, repo_type=repo_type, token=False)
    )
