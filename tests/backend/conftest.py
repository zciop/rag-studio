"""공통 fixture. TEST_DATABASE_URL이 있으면 그 DB(CI의 Postgres)로, 없으면 임시 SQLite로 테스트한다."""

from __future__ import annotations

import os
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from fastapi.dependencies import models as dependency_models
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from rag_studio.runtime import llm
from rag_studio.storage import db
from rag_studio.storage.migrate import downgrade, upgrade


@pytest.fixture(autouse=True)
def close_test_engines(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # TestClient를 컨텍스트 밖에서 쓰는 기존 테스트도 연결 풀을 테스트별로 정리한다.
    engines: list[Engine] = []
    original = db.make_engine

    def tracked(url: str) -> Engine:
        engine = original(url)
        engines.append(engine)
        return engine

    monkeypatch.setattr(db, "make_engine", tracked)
    yield
    for engine in engines:
        engine.dispose()


@pytest.fixture(autouse=True)
def release_test_apps() -> Iterator[None]:
    """FastAPI는 경로 함수의 종류를 전역 캐시에 적어, 시험마다 만든 앱이 통째로 남는다.

    2천 개를 이어 돌리면 메모리 정리 한 번이 10초까지 늘어 시간을 재는 시험이 실패했다. 앱을 하나만 띄우는 제품에는 없는 일이다."""
    yield
    for value in vars(dependency_models).values():
        if clear := getattr(value, "cache_clear", None):
            clear()


@pytest.fixture(autouse=True)
def local_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """로컬 서버는 이 PC의 주소만 받는다. 주소를 따로 정하지 않은 TestClient는 실제 사용자처럼 127.0.0.1로 접속한다."""
    original = TestClient.__init__

    def init(self: TestClient, app: Any, base_url: str = "http://127.0.0.1", **kwargs: Any) -> None:
        original(self, app, base_url, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", init)


@pytest.fixture
def steady_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """평가의 시계를 부를 때마다 1ms씩 가게 한다. 메모리 정리 등으로 시험이 잠깐 멈춘 것을 후보가 느려진 것으로 재지 않는다.

    '느려짐' 판정 자체는 정해 둔 지연 값으로 따로 시험한다. 판정 기준과 제한 시간은 그대로다."""
    ticks = count(1)
    monkeypatch.setattr(llm, "monotonic", lambda: next(ticks) / 1000)


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'app.db').as_posix()}"


@pytest.fixture
def migrated_url(db_url: str) -> Iterator[str]:
    upgrade(db_url)
    yield db_url
    downgrade(db_url)
