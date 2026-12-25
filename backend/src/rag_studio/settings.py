"""실행 설정. 환경 변수에서 읽는다(비밀값은 이름만 기록, 값은 로그 금지).

RAG_STUDIO_MODE      local(기본) | vercel
RAG_STUDIO_DATA_DIR  데이터 폴더. 기본: 개발은 ./runtime, 설치본은 %LOCALAPPDATA%\\RAGStudio
DATABASE_URL         기본: sqlite:///<DATA_DIR>/app.db  (Vercel: Neon Postgres URL)
RAG_STUDIO_HOST/PORT 기본 127.0.0.1:8765 (로컬 모드는 127.0.0.1만 허용)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .runtime.local_host import LOOPBACK


class Mode(StrEnum):
    LOCAL = "local"
    VERCEL = "vercel"


def default_data_dir() -> Path:
    if os.environ.get("RAG_STUDIO_DEV") == "1" or Path("pyproject.toml").exists():
        return Path("runtime").resolve()
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "RAGStudio"


@dataclass(frozen=True)
class Settings:
    mode: Mode = Mode.LOCAL
    data_dir: Path = field(default_factory=default_data_dir)
    database_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    static_dir: Path | None = None
    run_worker: bool = True  # 테스트는 False로 두고 run_pending으로 동기 실행

    def __post_init__(self) -> None:
        if self.mode == Mode.LOCAL and self.host not in LOOPBACK:
            raise ValueError("로컬 모드는 127.0.0.1에만 bind할 수 있어요(PLAN PART 11)")
        if not self.database_url:
            object.__setattr__(self, "database_url", f"sqlite:///{(self.data_dir / 'app.db').as_posix()}")
        if self.mode == Mode.VERCEL and not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError("Vercel 모드는 함수 파일시스템이 영구 저장되지 않아 Postgres DATABASE_URL이 필요해요")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @classmethod
    def from_env(cls, **overrides: object) -> Settings:
        env = os.environ
        kw: dict[str, object] = {
            "mode": Mode(env.get("RAG_STUDIO_MODE", "local")),
            "data_dir": Path(env["RAG_STUDIO_DATA_DIR"]) if env.get("RAG_STUDIO_DATA_DIR") else default_data_dir(),
            "database_url": env.get("DATABASE_URL", ""),
            "host": env.get("RAG_STUDIO_HOST", "127.0.0.1"),
            "port": int(env.get("RAG_STUDIO_PORT", "8765")),
        }
        kw.update(overrides)
        if env.get("VERCEL") == "1" and kw["mode"] != Mode.VERCEL:
            raise ValueError("Vercel에서는 반드시 소유자 인증 모드로 실행해야 해요")
        return cls(**kw)  # type: ignore[arg-type]
