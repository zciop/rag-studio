"""외부 자료 연결의 입력 계약. 읽기 전용이고, 키는 값이 아니라 환경 변수 이름만 받는다."""

from __future__ import annotations

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 이름만으로 읽기 도구임을 확인할 수 있는 것만 받는다. 모르는 이름은 거절한다.
READ_VERBS = {"LIST", "FIND", "SEARCH", "GET", "FETCH", "READ", "DOWNLOAD", "EXPORT", "QUERY", "RETRIEVE"}
WRITE_VERBS = {
    *("CREATE", "UPDATE", "DELETE", "REMOVE", "SEND", "ADD", "INSERT", "EDIT", "UPLOAD", "MOVE", "SHARE", "WRITE"),
    *("POST", "PUT", "PATCH", "COPY", "RENAME", "TRASH", "ARCHIVE", "APPEND", "REPLACE", "SET", "MODIFY", "REPLY"),
    *("PUBLISH", "INVITE", "GRANT", "REVOKE", "EXECUTE", "RUN", "UPSERT", "EMPTY", "CLEAR", "DUPLICATE", "SYNC"),
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _page(url: str) -> str:
    p = urlsplit(url.strip())
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        raise ValueError("https:// 로 시작하고 로그인 정보가 없는 주소를 넣으세요")
    return url.strip().split("#")[0]


class WebFeed(_Strict):
    provider: Literal["web", "tavily"]
    name: str = Field(min_length=1, max_length=100)
    urls: list[Annotated[str, Field(max_length=2000)]] = Field(min_length=1, max_length=100)
    api_key_env: str | None = Field(default=None, pattern=r"^RS_TAVILY_[A-Z0-9_]{1,40}$")

    @field_validator("urls")
    @classmethod
    def _urls(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(_page(u) for u in v))


class FolderFeed(_Strict):
    provider: Literal["folder"]
    name: str = Field(min_length=1, max_length=100)
    folder: str = Field(min_length=1, max_length=1000)
    recursive: bool = True


class ToolSpec(_Strict):
    """커넥터 도구 하나와, 답에서 값을 꺼내는 경로."""

    slug: str = Field(pattern=r"^[A-Z0-9]+(?:_[A-Z0-9]+){1,12}$", max_length=120)
    arguments: dict[str, str | int | bool] = Field(default_factory=dict, max_length=10)

    @field_validator("slug")
    @classmethod
    def _read_only(cls, v: str) -> str:
        words = v.split("_")[1:]
        if any(w in WRITE_VERBS for w in words) or not any(w in READ_VERBS for w in words):
            raise ValueError(f"읽기 도구만 연결할 수 있어요: {v}")
        return v


class ComposioFeed(_Strict):
    provider: Literal["composio"]
    name: str = Field(min_length=1, max_length=100)
    connected_account_id: str = Field(pattern=r"^[A-Za-z0-9_-]{3,80}$")
    user_id: str = Field(min_length=1, max_length=120)
    api_key_env: str = Field(pattern=r"^RS_COMPOSIO_[A-Z0-9_]{1,40}$")
    list_tool: ToolSpec
    read_tool: ToolSpec
    read_id_argument: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    items_path: str = Field(default="files", max_length=120)
    id_path: str = Field(default="id", max_length=120)
    name_path: str = Field(default="name", max_length=120)
    version_path: str | None = Field(default="modifiedTime", max_length=120)
    page_argument: str | None = Field(default="pageToken", max_length=64)
    next_page_path: str | None = Field(default="nextPageToken", max_length=120)
    content_path: str = Field(default="content", max_length=120)


FeedInput = Annotated[WebFeed | FolderFeed | ComposioFeed, Field(discriminator="provider")]


class SyncInput(_Strict):
    confirm_external: bool = Field(default=False, strict=True)
    confirm_credits: bool = Field(default=False, strict=True)


def file_name(text: str, fallback: str) -> str:
    """문서 이름으로 쓸 수 있게 다듬는다. 원래 주소는 항목의 origin에 그대로 남는다."""
    clean = re.sub(r"[^\w.-]+", "-", text, flags=re.UNICODE).strip("-.")[:120]
    return clean or fallback
