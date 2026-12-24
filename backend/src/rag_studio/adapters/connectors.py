"""외부 자료를 읽는 방법. 셋 다 목록을 주고(list) 하나를 읽는(read) 것만 한다. 쓰기 기능은 없다.

- web: 사용자가 적은 공개 페이지를 직접 읽는다.
- tavily: Tavily Extract API 계약. 크레딧을 쓰므로 따로 확인받는다.
- folder: 허용한 내 PC 폴더.
- composio: Composio 도구 실행 API 계약(연결된 계정, 읽기 도구만).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser

from ..domain.feeds import ComposioFeed, FolderFeed, WebFeed, file_name
from ..errors import DomainError
from ..runtime import external
from .html_text import to_markdown
from .parsers import KINDS

MAX_ITEMS = 500
PARTIAL = ("incompleteSearch", "incomplete_results")  # 드라이브·GitHub가 부분 결과를 알리는 표시
FILE_BYTES = 20 * 1024 * 1024
TAVILY = "https://api.tavily.com/extract"
COMPOSIO = "https://backend.composio.dev/api/v3.1"


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=422)


@dataclass(frozen=True)
class Entry:
    """원본 하나. version은 원본이 알려 준 수정 표시이며, 같으면 다시 읽지 않는다."""

    origin: str
    name: str
    version: str | None = None


@dataclass(frozen=True)
class Content:
    name: str
    data: bytes
    title: str | None = None


class Connector(Protocol):
    def entries(self) -> list[Entry]:
        """전체 목록. 끝까지 읽지 못하면 오류를 낸다(일부만 보고 '사라졌다'고 판단하지 않게)."""
        ...

    def read(self, entry: Entry) -> Content: ...


def api_key(name: str | None) -> str:
    key = (os.environ.get(name or "") or "").strip()
    if not key:
        raise _error("EXTERNAL_KEY", f"환경 변수 {name or '이름'}에 키가 없어요")
    return key


def web_name(url: str) -> str:
    p = urlsplit(url)
    tail = unquote(p.path).strip("/").replace("/", "-") or "index"
    query = f"-{p.query}" if p.query else ""
    for ending in (".html", ".htm", ".md", ".txt"):
        tail = tail.removesuffix(ending)
    return file_name(f"{p.hostname}-{tail}{query}", "page") + ".md"


class Web:
    def __init__(self, cfg: WebFeed, hosts: list[str]) -> None:
        self.cfg, self.hosts = cfg, hosts
        self._robots: dict[str, RobotFileParser | bool] = {}

    def entries(self) -> list[Entry]:
        for url in self.cfg.urls:
            external.page_address(url, self.hosts)
        return [Entry(u, web_name(u)) for u in self.cfg.urls]

    def _allowed(self, url: str) -> bool:
        host, _ = external.page_address(url, self.hosts)
        if host not in self._robots:
            self._robots[host] = external.robots(host, self.hosts)
        rules = self._robots[host]
        return rules if isinstance(rules, bool) else rules.can_fetch(external.AGENT, url)

    def read(self, entry: Entry) -> Content:
        page = external.read_page(entry.origin, self.hosts, allow=self._allowed)
        title, text = to_markdown(page["content_type"], page["data"])
        if not text.strip():
            raise _error("PAGE_EMPTY", "본문을 찾지 못했어요. 스크립트로만 그려지는 페이지일 수 있어요")
        return Content(entry.name, text.encode(), title or None)


class Tavily:
    """https://docs.tavily.com/documentation/api-reference/endpoint/extract (2026-12-24 확인). 실제 호출은 미검증."""

    BATCH = 20

    def __init__(self, cfg: WebFeed, hosts: list[str]) -> None:
        self.cfg, self.hosts, self.key = cfg, hosts, api_key(cfg.api_key_env)
        self._pages: dict[str, dict[str, Any]] = {}

    def entries(self) -> list[Entry]:
        external.endpoint(TAVILY, self.hosts)
        return [Entry(u, web_name(u)) for u in self.cfg.urls]

    def _load(self, urls: list[str]) -> None:
        body = json.dumps({"urls": urls, "format": "markdown", "extract_depth": "basic"}).encode()
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"}
        status, found, data = external.send(
            TAVILY, self.hosts, body=body, headers=headers, timeout=60, max_bytes=FILE_BYTES
        )
        if status == 401:
            raise _error("EXTERNAL_AUTH", "Tavily가 키를 거절했어요")
        if status == 429:
            wait = found.get("retry-after")
            raise _error("EXTERNAL_RATE_LIMIT", f"Tavily 요청 한도예요{f'. {wait}초 뒤 다시 하세요' if wait else ''}")
        if status in (432, 433):
            raise _error("EXTERNAL_CREDITS", "Tavily 크레딧 한도에 닿았어요")
        if status != 200:
            raise _error("EXTERNAL_HTTP", f"Tavily 응답 오류({status})")
        raw = external.json_object(data)
        for row in raw.get("results") or []:
            if isinstance(row, dict) and isinstance(row.get("raw_content"), str) and row.get("url") in urls:
                self._pages[row["url"]] = {"text": row["raw_content"]}
        for row in raw.get("failed_results") or []:
            if isinstance(row, dict) and row.get("url") in urls:
                self._pages.setdefault(row["url"], {"error": True})

    def read(self, entry: Entry) -> Content:
        if entry.origin not in self._pages:
            rest = [u for u in self.cfg.urls if u not in self._pages]
            at = rest.index(entry.origin)
            batch = rest[at : at + self.BATCH]
            try:
                self._load(batch)
            finally:  # 실패한 묶음의 주소를 겹쳐서 다시 보내지 않는다. 크레딧이 거듭 들 수 있다
                for u in batch:
                    self._pages.setdefault(u, {"error": True})
        text = self._pages[entry.origin].get("text", "")
        if not text.strip():
            raise _error("PAGE_UNREADABLE", "Tavily가 이 페이지를 읽지 못했어요")
        return Content(entry.name, (text.replace("\r\n", "\n").strip() + "\n").encode())


class Folder:
    def __init__(self, cfg: FolderFeed, roots: list[str]) -> None:
        try:
            self.root = Path(cfg.folder).resolve(strict=True)
        except OSError as exc:
            raise _error("FOLDER_MISSING", "폴더를 찾을 수 없어요") from exc
        allowed = [Path(r).resolve() for r in roots]
        if not self.root.is_dir() or not any(self.root == r or r in self.root.parents for r in allowed):
            raise _error("FOLDER_BLOCKED", "보안 설정에서 허용한 폴더가 아니에요")
        self.recursive = cfg.recursive

    def _files(self) -> Iterator[Path]:
        stack = [self.root]
        while stack:
            folder = stack.pop()
            for path in sorted(folder.iterdir()):
                # 바로 가기를 따라가면 허용한 폴더 밖을 읽을 수 있다.
                if path.name.startswith((".", "~$")) or path.is_symlink() or path.is_junction():
                    continue
                if path.is_dir():
                    if self.recursive:
                        stack.append(path)
                elif path.is_file() and path.suffix.lower().lstrip(".") in KINDS:
                    yield path

    def entries(self) -> list[Entry]:
        out: list[Entry] = []
        try:
            for path in self._files():
                stat = path.stat()
                relative = path.relative_to(self.root).as_posix()
                out.append(Entry(relative, relative.replace("/", "-"), f"{stat.st_mtime_ns}:{stat.st_size}"))
                if len(out) > MAX_ITEMS:
                    raise _error("FEED_SIZE", f"파일이 {MAX_ITEMS}개를 넘어요. 더 작은 폴더를 고르세요")
        except OSError as exc:
            raise _error("FOLDER_PERMISSION", "폴더를 읽을 권한이 없어요") from exc
        return sorted(out, key=lambda e: e.origin)

    def read(self, entry: Entry) -> Content:
        path = (self.root / entry.origin).resolve()
        if self.root not in path.parents:
            raise _error("FOLDER_BLOCKED", "허용한 폴더 밖의 파일이에요")
        try:
            if path.stat().st_size > FILE_BYTES:
                raise _error("FILE_TOO_LARGE", "20MB를 넘는 파일은 동기화하지 않아요")
            return Content(entry.name, path.read_bytes())
        except OSError as exc:
            raise _error("FILE_UNREADABLE", "파일을 읽지 못했어요(다른 프로그램이 열고 있거나 권한 없음)") from exc


def _at(raw: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(raw, dict) or part not in raw:
            return None
        raw = raw[part]
    return raw


def _partial(data: Any, depth: int = 4) -> bool:
    """목록을 감싼 어느 층에서든 원본이 부분 결과라고 알렸는지."""
    if not isinstance(data, dict) or not depth:
        return False
    return any(data.get(k) is True for k in PARTIAL) or any(_partial(v, depth - 1) for v in data.values())


class Composio:
    """https://docs.composio.dev/reference 의 v3.1 도구 실행·연결 계정 API(2026-12-24 확인). 실제 호출은 미검증."""

    def __init__(self, cfg: ComposioFeed, hosts: list[str]) -> None:
        self.cfg, self.hosts, self.key = cfg, hosts, api_key(cfg.api_key_env)

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"x-api-key": self.key, "Content-Type": "application/json", "Accept": "application/json"}
        status, _, data = external.send(
            COMPOSIO + path,
            self.hosts,
            method=method,
            body=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            timeout=60,
            max_bytes=FILE_BYTES,
        )
        if status in (401, 403):
            raise _error("CONNECTOR_PERMISSION", "Composio가 권한을 거절했어요. 키와 연결 계정을 확인하세요")
        if status in (404, 410):
            raise _error("CONNECTOR_DISCONNECTED", "연결된 계정이나 도구가 없어졌어요")
        if status == 402:
            raise _error("EXTERNAL_CREDITS", "Composio 사용 한도에 닿았어요")
        if status == 429:
            raise _error("EXTERNAL_RATE_LIMIT", "Composio 요청 한도예요. 잠시 뒤 다시 하세요")
        if status != 200:
            raise _error("EXTERNAL_HTTP", f"Composio 응답 오류({status})")
        return external.json_object(data)

    def _run(self, slug: str, arguments: dict[str, Any]) -> Any:
        body = {
            "connected_account_id": self.cfg.connected_account_id,
            "user_id": self.cfg.user_id,
            "arguments": arguments,
        }
        raw = self._call("POST", f"/tools/execute/{slug}", body)
        if raw.get("successful") is not True:
            raise _error("CONNECTOR_TOOL", "커넥터 도구가 실패했다고 답했어요")
        return raw.get("data")

    def entries(self) -> list[Entry]:
        account = self._call("GET", f"/connected_accounts/{self.cfg.connected_account_id}")
        if account.get("status") != "ACTIVE":
            raise _error("CONNECTOR_DISCONNECTED", "계정 연결이 끊겼거나 만료됐어요. 다시 연결해야 해요")
        out: dict[str, Entry] = {}
        token: Any = None
        seen: set[str] = set()
        while True:
            extra = {self.cfg.page_argument: token} if token and self.cfg.page_argument else {}
            data = self._run(self.cfg.list_tool.slug, {**self.cfg.list_tool.arguments, **extra})
            rows = _at(data, self.cfg.items_path)
            if not isinstance(rows, list):
                raise _error("CONNECTOR_MAPPING", f"목록을 찾을 수 없어요: {self.cfg.items_path}")
            for row in rows:
                key, name = _at(row, self.cfg.id_path), _at(row, self.cfg.name_path)
                if not isinstance(key, str | int) or not isinstance(name, str):
                    raise _error("CONNECTOR_MAPPING", "항목의 ID나 이름을 찾을 수 없어요")
                version = _at(row, self.cfg.version_path) if self.cfg.version_path else None
                mark = str(version) if version is not None else None
                if mark and len(mark) > 200:
                    mark = hashlib.sha256(mark.encode()).hexdigest()
                out[str(key)] = Entry(str(key), name, mark)
            if len(out) > MAX_ITEMS:
                raise _error("FEED_SIZE", f"항목이 {MAX_ITEMS}개를 넘어요. 목록 조건을 좁히세요")
            if _partial(data):
                raise _error("CONNECTOR_PARTIAL", "원본이 목록의 일부만 보냈어요. 잠시 뒤 다시 하세요")
            token = _at(data, self.cfg.next_page_path) if self.cfg.next_page_path else None
            if token and not self.cfg.page_argument:
                raise _error("CONNECTOR_PARTIAL", "다음 쪽이 있지만 넘기는 인자가 없어 목록을 끝까지 읽지 못했어요")
            if not token:
                return [out[k] for k in sorted(out)]
            if str(token) in seen:
                raise _error("CONNECTOR_MAPPING", "다음 쪽 표시가 되풀이돼 목록을 끝까지 읽지 못했어요")
            seen.add(str(token))

    def read(self, entry: Entry) -> Content:
        arguments = {**self.cfg.read_tool.arguments, self.cfg.read_id_argument: entry.origin}
        content = _at(self._run(self.cfg.read_tool.slug, arguments), self.cfg.content_path)
        if not isinstance(content, str) or not content.strip():
            raise _error("CONNECTOR_MAPPING", "본문을 찾을 수 없어요. 글자로 읽을 수 있는 자료만 지원해요")
        name = entry.name if entry.name.lower().endswith((".md", ".txt", ".csv", ".json")) else f"{entry.name}.md"
        return Content(name, (content.replace("\r\n", "\n").strip() + "\n").encode())
