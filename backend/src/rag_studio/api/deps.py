"""API 공통 의존성."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import Body, Request
from pydantic import AfterValidator, BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..storage.files import FileStore


class _Limits(BaseModel):
    model_config = ConfigDict(extra="allow")
    timeout_s: float = 30
    max_cost: float | None = None


class _Known(BaseModel):
    """여러 API가 함께 쓰는 입력의 형식. 여기 없는 이름은 각 서비스가 검사한다."""

    model_config = ConfigDict(extra="ignore")
    name: str = ""
    question: str = ""
    note: str | None = None
    version_id: str | None = None
    snapshot_id: str | None = None
    dataset_id: str | None = None
    split: str | None = None
    k: int = 5
    seed: int = 42
    count: int = 10
    answerable: bool = True
    metrics: list[str] | None = None
    version_ids: list[str] | None = None
    revision_ids: list[str] | None = None
    rows: list[dict[str, Any]] | None = None
    limits: _Limits | None = None


def _checked(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, **_Known.model_validate(body).model_dump(exclude_unset=True)}


# 본문을 dict로 받는 API가 쓴다. 형식이 틀리면 서비스 코드에서 500이 나기 전에 422로 알려 준다.
JsonBody = Annotated[dict[str, Any], Body(), AfterValidator(_checked)]


def db_session(request: Request) -> Iterator[Session]:
    """요청 세션. 반드시 Depends(db_session, scope="function")로 쓴다 — 커밋이 응답을 보내기 *전에* 끝나야
    클라이언트가 201을 받은 직후의 다음 요청이 그 데이터를 본다(기본 scope="request"는 응답 뒤에 커밋)."""
    with request.app.state.db.session() as s:
        yield s


def file_store(request: Request) -> FileStore | None:
    return request.app.state.files
