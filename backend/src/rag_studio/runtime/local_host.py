"""이 PC의 주소로 온 요청인지 Host 머리글로 확인한다. Studio 로컬 서버와 내보낸 서버가 함께 쓴다.

127.0.0.1에만 열어도 악성 사이트가 자기 도메인을 127.0.0.1로 바꾸면(DNS 리바인딩) 같은 출처처럼 자료를 읽을 수 있다.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from urllib.parse import urlsplit

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def host_name(value: str) -> str | None:
    """Host 머리글에서 이름만 꺼낸다. 형식이 이상하면 None."""
    if not value or any(c in value for c in "/\\@?# \t,"):
        return None
    try:
        url = urlsplit(f"//{value}")
        _ = url.port  # 숫자가 아닌 포트는 여기서 ValueError
        return (url.hostname or "").rstrip(".").lower() or None
    except ValueError:
        return None


def local_host(request: Any, extra: Collection[str] = ()) -> bool:
    """Host만 본다. 연결 주소(request.client)는 X-Forwarded-For로 바뀔 수 있어 판단에 쓰지 않는다."""
    hosts = request.headers.getlist("host")
    name = host_name(hosts[0]) if len(hosts) == 1 else None
    return name is not None and (name in LOOPBACK or name in extra)
