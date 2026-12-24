"""원격 논리 백업 + 동일 Blob 파일에서 새 로컬 SQLite로 복구. 원본 DB는 변경하지 않는다."""

from __future__ import annotations

import gzip
import io
import json
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime

from ..runtime.dense import OnnxBgeM3Embedder
from ..secret_patterns import PATTERNS
from ..storage.db import Base, Database
from ..storage.files import FileStore, LocalFileStore, project_key
from ..storage.migrate import upgrade
from . import deployment, jobs, model_library, project_archive

EMBEDDING_IDS = (model_library.MODEL_ID, OnnxBgeM3Embedder.MODEL_ID)

MAX_METADATA = 128 * 1024 * 1024
MAX_FILES = 2 * 1024 * 1024 * 1024
SEED = {"budget_lock", "evaluation_gate"}


def recover_local(store: FileStore, target: Path) -> dict[str, Any]:
    """최신 검증 세대만 복구하며 기존 폴더는 덮어쓰지 않는다."""
    target = target.resolve()
    if target.exists():
        raise ValueError("새 복구 폴더를 선택하세요")
    meta = json.loads(store.get(deployment.OPS, "backups/latest.json"))
    path = meta["path"]
    if not re.fullmatch(r"backups/[0-9TZ-]+\.json\.gz", path):
        raise ValueError("백업 경로 불일치")
    raw = store.get(deployment.OPS, path)
    if len(raw) > deployment.MAX_BACKUP or len(raw) != meta["size"] or project_archive.sha(raw) != meta["sha256"]:
        raise ValueError("백업 해시 불일치")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
        payload = compressed.read(MAX_METADATA + 1)
    if len(payload) > MAX_METADATA or any(p.search(payload.decode()) for p in PATTERNS.values()):
        raise ValueError("백업 크기 또는 비밀 패턴 검사 실패")
    record = json.loads(payload)
    rows = record["tables"]
    for name in project_archive.ADDED_TABLES:
        rows.setdefault(name, [])
    tables = [t for t in Base.metadata.sorted_tables if t.name not in deployment.OMIT]
    if record["format"] != 1 or set(rows) != {t.name for t in tables}:
        raise ValueError("백업 스키마 불일치")
    for row in rows["snapshots"]:
        row.setdefault("provenance_hash", None)
    for t in tables:
        if any(set(row) != set(t.c.keys()) for row in rows[t.name]):
            raise ValueError("백업 열 불일치")

    # 독립 실행 내보내기 패키지는 논리 백업의 파일 범위 밖이다.
    omitted_exports = len(rows["exports"])
    rows["exports"] = []
    now = datetime.now(UTC).isoformat()
    for row in rows["jobs"]:
        if row["status"] not in jobs.TERMINAL:
            row["status"], row["ended_at"] = "interrupted", now
        row["params"]["imported_history"] = True
    for row in rows["evaluations"]:
        if row["ended_at"] is None:
            row["ended_at"] = now
    for row in rows["indexes"]:
        if row["status"] == "building":
            row["status"] = "failed"
        if row["status"] == "ready" and any(m.get("model_id") in EMBEDDING_IDS for m in row["models"]):
            row["status"] = "model_missing"

    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".rs-recovery-", dir=target.parent))
    db: Database | None = None
    try:
        output = LocalFileStore(stage)
        total = 0
        for p in rows["projects"]:
            pid = p["id"]
            project_key(pid, "project.json")
            scoped = {
                t.name: [r for r in rows[t.name] if (r["id"] if t.name == "projects" else r["project_id"]) == pid]
                for t in project_archive.tables()
            }
            contents = {}
            for rel in store.list(pid):
                if not project_archive.SAFE_FILE.fullmatch(rel):
                    continue
                data = store.get(pid, rel)
                total += len(data)
                if total > MAX_FILES:
                    raise ValueError("복구 파일 상한 초과")
                contents[rel] = data
                output.put(pid, rel, data)
            for rev in scoped["document_revisions"]:
                key = rev["storage_key"]
                if not key.startswith(f"projects/{pid}/"):
                    raise ValueError("원문 범위 불일치")
                data = contents.get(key.split("/", 2)[2])
                if data is None or project_archive.sha(data) != rev["sha256"]:
                    raise ValueError("원문 해시 불일치")
            project_archive.validate_contents(scoped, contents)
        url = f"sqlite:///{(stage / 'app.db').as_posix()}"
        upgrade(url)
        db = Database(url)
        with db.session() as s:
            for t in tables:
                if t.name in SEED:
                    s.execute(t.delete())
                for row in rows[t.name]:
                    values = {
                        col.name: datetime.fromisoformat(row[col.name])
                        if isinstance(col.type, DateTime) and row[col.name] is not None
                        else row[col.name]
                        for col in t.c
                    }
                    s.execute(t.insert().values(**values))
        with db.engine.connect() as c:
            if c.exec_driver_sql("PRAGMA integrity_check").scalar_one() != "ok":
                raise ValueError("복구 DB 무결성 검사 실패")
            if c.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise ValueError("복구 DB 참조 검사 실패")
        db.engine.dispose()
        db = None
        if target.exists():
            raise ValueError("복구 폴더가 이미 존재해요")
        stage.rename(target)
        return {
            "projects": len(rows["projects"]),
            "backup_sha256": meta["sha256"],
            "omitted_export_packages": omitted_exports,
            "target": str(target),
        }
    finally:
        if db is not None:
            db.engine.dispose()
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
