"""백엔드 핵심 스모크: FastAPI·Pydantic·SQLAlchemy(SQLite WAL)·Alembic import·psycopg 드라이버·argon2."""

import json
import sys
import tempfile
from pathlib import Path

import alembic
import fastapi
import psycopg
import pydantic
import sqlalchemy as sa
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

app = fastapi.FastAPI()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


client_ok = TestClient(app, base_url="http://127.0.0.1").get("/health").json() == {"ok": True}

db = Path(tempfile.mkdtemp()) / "app.db"
eng = sa.create_engine(f"sqlite:///{db}")
with eng.begin() as c:
    wal = c.exec_driver_sql("PRAGMA journal_mode=WAL").scalar()
    c.exec_driver_sql("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
    c.exec_driver_sql("INSERT INTO t (name) VALUES ('한글 경로 테스트')")
    name = c.exec_driver_sql("SELECT name FROM t").scalar()

ph = PasswordHasher()
h = ph.hash("spike-only-not-a-secret")
argon_ok = ph.verify(h, "spike-only-not-a-secret")

ok = client_ok and wal == "wal" and name == "한글 경로 테스트" and argon_ok
print(json.dumps({"ok": ok, "versions": {"fastapi": fastapi.__version__, "pydantic": pydantic.VERSION,
                                         "sqlalchemy": sa.__version__, "alembic": alembic.__version__,
                                         "psycopg": psycopg.__version__}, "wal": wal}, ensure_ascii=False))
sys.exit(0 if ok else 1)
