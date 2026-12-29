"""프로젝트 완전 삭제(P4-08). 휴지통에 있는 프로젝트만, 사용자가 확인한 뒤에 지운다. 되돌릴 수 없다.

지우는 것: 프로젝트 폴더 전체와 project_id가 있는 모든 표의 행(나중에 더한 표도 DB에서 찾아 지운다).
남기는 것: 비용 원장(금액·토큰 수·모델 이름)과 이름을 지운 프로젝트 행. 원장까지 지우면 이번 달 한도가 되살아난다.
"""

from __future__ import annotations

import json
import shutil
import warnings
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, Table, delete, func, select, update
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import Session

from ..domain.transfer import PurgeInput, fail
from ..errors import DomainError
from ..storage.db import Database, IdempotencyRecord, Project
from ..storage.files import FileStore, LocalFileStore, StorageError, project_key
from ..storage.models_transfer import PurgeRecord, TransferApproval
from .projects import get_project, has_running_jobs

KEEP = frozenset({"usage_records", "budget_reservations", "purge_records"})
# 휴지통 보관 기간이 지난 것으로 만들어, 지우는 도중이나 지운 뒤에 되돌리기가 되지 않게 한다.
LONG_AGO = datetime(1970, 1, 1, tzinfo=UTC)


def _tables(s: Session) -> list[Table]:
    """project_id가 있는 표를 실제 DB에서 찾는다. 자식 표가 먼저 온다."""
    meta = MetaData()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SAWarning)  # pgvector 열 형식은 몰라도 된다
        meta.reflect(bind=s.connection())
        return [t for t in reversed(meta.sorted_tables) if "project_id" in t.c and t.name not in KEEP]


def _backups(files: FileStore | None, pid: str) -> list[Path]:
    """이 PC에 만들어 둔 이 프로젝트의 백업. 읽을 수 없는 백업은 어느 프로젝트 것인지 몰라 건드리지 않는다."""
    if not isinstance(files, LocalFileStore):
        return []
    out = []
    for path in sorted((files.root / "backups").glob("bak_*.rsproj")):
        try:
            with zipfile.ZipFile(path) as z:
                if json.loads(z.read("manifest.json")).get("project_id") == pid:
                    out.append(path)
        except (OSError, KeyError, ValueError, AttributeError, zipfile.BadZipFile):
            continue
    return out


def preview(s: Session, files: FileStore | None, pid: str) -> dict[str, Any]:
    p = get_project(s, pid, include_deleted=True)
    if p.deleted_at is None:
        raise fail("PURGE_NOT_IN_TRASH")
    rows = {t.name: s.scalar(select(func.count()).select_from(t).where(t.c.project_id == pid)) for t in _tables(s)}
    return {
        "project_id": pid,
        "name": p.name,
        "rows": {k: v for k, v in rows.items() if v},
        "files": len(files.list(pid)) if files is not None else None,
        "backups": len(_backups(files, pid)),
        "kept": ["usage_records", "budget_reservations"],
    }


def purge(db: Database, files: FileStore | None, pid: str, body: PurgeInput) -> dict[str, Any]:
    if body.confirm != pid:
        raise fail("PURGE_CONFIRM")
    with db.session() as s:
        # 첫 SQL이 UPDATE라 두 요청이 겹쳐도 한 번에 하나씩 확인한다.
        s.execute(update(Project).where(Project.id == pid).values(status=Project.status))
        p = get_project(s, pid, include_deleted=True)
        done = s.get(PurgeRecord, pid)
        if done is not None and done.status == "done":
            return _out(done)
        if p.deleted_at is None:
            raise fail("PURGE_NOT_IN_TRASH")
        sending = s.scalar(
            select(TransferApproval.id).where(TransferApproval.project_id == pid, TransferApproval.status == "running")
        )
        if has_running_jobs(s, pid) or sending is not None:
            raise fail("PURGE_BUSY")
        p.status, p.deleted_at = "purging", LONG_AGO
        if done is None:
            s.add(PurgeRecord(project_id=pid, status="running", counts={"delete_backups": body.delete_backups}))
        else:
            done.counts = {"delete_backups": body.delete_backups}
    return _run(db, files, pid)


def resume(db: Database, files: FileStore | None) -> list[str]:
    """시작할 때 부른다. 사용자가 이미 확인했으나 끝나지 않은 삭제만 이어서 하고, 끝낸 것을 돌려준다."""
    with db.session() as s:
        pids = list(s.scalars(select(PurgeRecord.project_id).where(PurgeRecord.status == "running")))
    finished = []
    for pid in pids:
        try:
            _run(db, files, pid)
        except DomainError:
            continue  # 잠긴 파일이 있어도 앱은 켜져야 한다. 기록이 running으로 남아 다음에 이어서 한다
        finished.append(pid)
    return finished


def _out(r: PurgeRecord) -> dict[str, Any]:
    return {"project_id": r.project_id, "status": r.status, **r.counts, "ended_at": r.ended_at}


def _delete_files(files: FileStore, pid: str) -> int:
    names = files.list(pid)
    if not isinstance(files, LocalFileStore):
        for rel in names:
            files.delete(pid, rel)
        return len(names)
    project_key(pid, "project.json")  # ID 형식 검사
    base = files.root / "projects" / pid
    if base.is_symlink() or base.is_junction():
        raise StorageError("프로젝트 폴더가 다른 위치를 가리켜요")
    if base.exists():
        shutil.rmtree(base)
    return len(names)


def _run(db: Database, files: FileStore | None, pid: str) -> dict[str, Any]:
    """파일 → 행 순서. 어디서 멈춰도 기록이 running으로 남아 다시 하면 이어진다."""
    with db.session() as s:
        record = s.get(PurgeRecord, pid)
        assert record is not None
        with_backups = bool(record.counts.get("delete_backups"))
    backups = _backups(files, pid)
    try:
        removed = _delete_files(files, pid) if files is not None else 0
        for path in backups if with_backups else []:
            path.unlink(missing_ok=True)
    except (OSError, StorageError) as e:
        raise fail("PURGE_FILES") from e
    with db.session() as s:
        if db.dialect == "sqlite":
            # 지운 글이 DB 파일의 빈 자리에 남지 않게 덮어쓴다
            s.connection().exec_driver_sql("PRAGMA secure_delete=ON")
            s.connection().exec_driver_sql("PRAGMA defer_foreign_keys=ON")
        s.execute(update(Project).where(Project.id == pid).values(status="purging"))
        rows = 0
        for t in _tables(s):
            rows += s.execute(delete(t).where(t.c.project_id == pid)).rowcount or 0  # type: ignore[attr-defined]
        for rec in s.scalars(select(IdempotencyRecord)):
            if (rec.response.get("data") or {}).get("id") == pid:
                s.delete(rec)
        p = s.get(Project, pid)
        assert p is not None
        p.name, p.status, p.deleted_at = "(deleted)", "purged", LONG_AGO
        p.modes, p.settings, p.budget_limit = [], {}, 0.0
        record = s.get(PurgeRecord, pid)
        assert record is not None
        record.status, record.ended_at = "done", datetime.now(UTC)
        record.counts = {
            "delete_backups": with_backups,
            "rows": rows,
            "files": removed,
            "backups_deleted": len(backups) if with_backups else 0,
            "backups_left": 0 if with_backups else len(backups),
        }
        out = _out(record)
    if db.dialect == "sqlite":
        with db.engine.connect() as c:
            busy = c.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").scalar()
        out["log_cleared"] = not busy  # 다른 연결이 읽는 중이면 다음 정리 때 지워진다
    return out
