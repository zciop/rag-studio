"""외부 RAG HTTPS 전송. 정확한 allowlist와 DNS 결과 검사 후 공개 IP에 연결하고 원래 호스트로 TLS 검증."""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from ..errors import DomainError

MAX_BYTES = 64 * 1024


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=422)


def endpoint(url: str, hosts: list[str]) -> tuple[str, str]:
    try:
        p = urlsplit(url)
        host = p.hostname
        port = p.port
    except ValueError as exc:
        raise _error("EXTERNAL_URL", "올바른 HTTPS 주소를 입력하세요") from exc
    if (
        p.scheme != "https"
        or not host
        or host not in hosts
        or port not in (None, 443)
        or p.username is not None
        or p.password is not None
        or p.fragment
        or p.query
        or p.path.startswith("//")
        or any(ord(c) < 32 for c in url)
    ):
        raise _error("EXTERNAL_URL", "허용된 HTTPS 호스트의 경로만 사용할 수 있어요(443, 쿼리·인증정보 제외)")
    return host, p.path or "/"


def resolve_public(host: str) -> str:
    try:
        addresses = sorted({str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
    except OSError as exc:
        raise _error("EXTERNAL_DNS", "외부 호스트 DNS를 확인할 수 없어요") from exc
    if not addresses:
        raise _error("EXTERNAL_DNS", "호스트에 연결할 주소가 없어요")
    for addr in addresses:
        ip = ipaddress.ip_address(addr)
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or isinstance(ip, ipaddress.IPv6Address)
            and (ip.ipv4_mapped is not None or ip.scope_id is not None)
        ):
            raise _error("SSRF_BLOCKED", "사설·로컬·예약 주소가 포함되어 연결을 차단했어요")
    return addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    """검사한 IP로만 TCP 연결. TLS SNI 및 인증서는 원래 allowlist hostname으로 확인."""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip
        self.connect_timeout = timeout

    def connect(self) -> None:
        raw = socket.create_connection((self.ip, 443), timeout=self.connect_timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _exchange(
    method: str,
    host: str,
    target: str,
    *,
    body: bytes | None,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
) -> tuple[int, dict[str, str], bytes]:
    """검사한 공개 IP로 요청 한 번. 리디렉션은 따라가지 않고 상태를 그대로 돌려준다."""
    if any(not v.isascii() or any(ord(c) < 32 for c in v) for v in headers.values()):
        # http.client의 오류에는 값이 그대로 담긴다. 키가 기록에 남지 않게 먼저 거른다.
        raise _error("EXTERNAL_KEY", "키에 줄바꿈이나 한글이 섞여 있어요. 환경 변수 값을 확인하세요")
    deadline = time.monotonic() + timeout
    ip = resolve_public(host)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _error("EXTERNAL_TIMEOUT", "DNS 확인 중 시간 제한을 넘었어요")
    conn = PinnedHTTPS(host, ip, remaining)
    try:
        conn.request(method, target, body=body, headers={"Accept-Encoding": "identity", **headers})
        response = conn.getresponse()
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise _error("EXTERNAL_ENCODING", "압축 응답은 지원하지 않아요")
        data = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _error("EXTERNAL_TIMEOUT", "응답 시간 제한을 넘었어요")
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            part = response.read1(min(8192, max_bytes + 1 - len(data)))
            if not part:
                break
            data.extend(part)
            if len(data) > max_bytes:
                raise _error("EXTERNAL_SIZE", f"응답이 {max_bytes // 1024}KB를 넘었어요")
        if time.monotonic() > deadline:
            raise _error("EXTERNAL_TIMEOUT", "응답 시간 제한을 넘었어요")
        # 알려 준 길이보다 덜 왔거나 길이를 서로 다르게 알려 준 응답은 정상 내용으로 다루지 않는다.
        # 표준 라이브러리는 버전마다 이를 다르게 다루므로 직접 센다.
        told = {v.strip() for v in str(response.getheader("Content-Length", "") or "").split(",")} - {""}
        partial = len(told) > 1 or any(v.isdecimal() and len(data) < int(v) for v in told)
        if partial and method != "HEAD" and response.status not in (204, 304):
            raise _error("EXTERNAL_CONNECT", "응답이 중간에 끊겼어요")
        names = ("Content-Type", "Location", "Retry-After")
        found = {n.lower(): response.getheader(n) for n in names}
        return response.status, {k: v for k, v in found.items() if v is not None}, bytes(data)
    except TimeoutError as exc:
        raise _error("EXTERNAL_TIMEOUT", "외부 응답 시간 제한을 넘었어요") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise _error("EXTERNAL_CONNECT", "외부 서버 연결 또는 TLS 검증에 실패했어요") from exc
    finally:
        conn.close()


def send(
    url: str,
    hosts: list[str],
    *,
    method: str = "POST",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20,
    max_bytes: int = MAX_BYTES,
) -> tuple[int, dict[str, str], bytes]:
    """허용한 호스트의 API 하나를 부른다. 상태 코드의 뜻은 부르는 쪽이 정한다."""
    host, path = endpoint(url, hosts)
    status, found, data = _exchange(
        method, host, path, body=body, headers=headers or {}, timeout=timeout, max_bytes=max_bytes
    )
    if 300 <= status < 400:
        raise _error("SSRF_REDIRECT", "리디렉션은 따라가지 않아요")
    return status, found, data


def json_object(data: bytes) -> dict[str, Any]:
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise _error("EXTERNAL_JSON", "JSON 객체 응답이 필요해요") from exc
    if not isinstance(result, dict):
        raise _error("EXTERNAL_JSON", "JSON 객체 응답이 필요해요")
    return result


def request_json(
    url: str, hosts: list[str], question_field: str, question: str, key: str | None, timeout: float
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps({question_field: question}, ensure_ascii=False).encode()
    status, _, data = send(url, hosts, body=body, headers=headers, timeout=timeout)
    if status in (401, 403):
        raise _error("EXTERNAL_AUTH", "인증이 거부됐어요 — 환경 변수의 키를 확인하세요")
    if not 200 <= status < 300:
        raise _error("EXTERNAL_HTTP", f"외부 서버 응답 오류({status})")
    return json_object(data)


# ---------------------------------------------------------------- 공개 웹 페이지 읽기

PAGE_BYTES = 2 * 1024 * 1024
PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown")
AGENT = "RAG-Studio"


def page_address(url: str, hosts: list[str]) -> tuple[str, str]:
    """웹 페이지는 쿼리를 쓸 수 있다. 나머지 규칙(HTTPS·443·허용 호스트·인증정보 금지)은 API와 같다."""
    try:
        p = urlsplit(url)
    except ValueError as exc:
        raise _error("EXTERNAL_URL", "올바른 HTTPS 주소가 아니에요") from exc
    host, path = endpoint(urlunsplit((p.scheme, p.netloc, p.path, "", p.fragment)), hosts)
    if not url.isascii() or " " in url:
        raise _error("EXTERNAL_URL", "주소의 한글과 공백은 %로 바꾼 형태로 넣으세요")
    return host, path + (f"?{p.query}" if p.query else "")


def moved(current: str, location: str) -> str:
    try:
        return urljoin(current, location)
    except ValueError as exc:
        raise _error("EXTERNAL_URL", "옮겨 간 주소가 올바르지 않아요") from exc


def read_page(
    url: str, hosts: list[str], timeout: float = 20, allow: Callable[[str], bool] | None = None
) -> dict[str, Any]:
    """GET 한 번. 리디렉션은 3번까지, 옮겨 간 주소도 매번 같은 검사와 robots.txt 확인(allow)을 통과해야 한다."""
    deadline = time.monotonic() + timeout
    current = url
    for _ in range(4):
        host, target = page_address(current, hosts)
        if allow is not None and not allow(current):
            raise _error("PAGE_ROBOTS", "이 사이트가 자동 읽기를 허용하지 않는 페이지예요(robots.txt)")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _error("EXTERNAL_TIMEOUT", "응답 시간 제한을 넘었어요")
        headers = {"User-Agent": AGENT, "Accept": ", ".join(PAGE_TYPES)}
        status, found, data = _exchange(
            "GET", host, target, body=None, headers=headers, timeout=remaining, max_bytes=PAGE_BYTES
        )
        if status in (301, 302, 303, 307, 308) and found.get("location"):
            current = moved(current, found["location"])
            continue
        if status in (404, 410):
            raise _error("PAGE_MISSING", "페이지가 없어졌어요")
        if status in (401, 403):
            raise _error("PAGE_FORBIDDEN", "로그인이 필요하거나 읽기가 거부된 페이지예요")
        if status == 429:
            raise _error("PAGE_RATE_LIMIT", "요청이 많아 거절됐어요. 잠시 뒤 다시 하세요")
        if not 200 <= status < 300:
            raise _error("EXTERNAL_HTTP", f"외부 서버 응답 오류({status})")
        kind = (found.get("content-type") or "").split(";")[0].strip().lower()
        if kind not in PAGE_TYPES:
            raise _error("PAGE_TYPE", f"읽을 수 없는 형식이에요({kind or '알 수 없음'})")
        return {"url": current, "content_type": found.get("content-type", ""), "data": data}
    raise _error("SSRF_REDIRECT", "리디렉션이 너무 많아요")


def robots(host: str, hosts: list[str], timeout: float = 10) -> RobotFileParser | bool:
    """robots.txt 규칙. 파일이 없으면(4xx) 모두 허용, 서버 오류거나 옮겨 간 곳을 확인하지 못하면 읽지 않는다."""
    current = f"https://{host}/robots.txt"
    for _ in range(4):
        at, target = page_address(current, hosts)
        status, found, data = _exchange(
            "GET", at, target, body=None, headers={"User-Agent": AGENT}, timeout=timeout, max_bytes=PAGE_BYTES
        )
        if status in (301, 302, 303, 307, 308) and found.get("location"):
            current = moved(current, found["location"])
            continue
        if 400 <= status < 500:
            return True
        if not 200 <= status < 300:
            return False
        rules = RobotFileParser()
        rules.parse(data.decode("utf-8-sig", errors="replace").splitlines())
        return rules
    return False
