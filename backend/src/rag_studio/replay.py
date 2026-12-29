"""`python -m rag_studio.replay --project <ID> --run <ID>`: 저장된 연구를 복사본에서 다시 실행해 결과를 견준다.

원래 데이터 폴더는 읽기만 한다. DB와 그 프로젝트의 파일을 임시 폴더에 복사하고, 복사본에서 같은 조건으로 평가한 뒤
결과 해시를 비교한다. 외부 모델이 필요한 기록은 실행하지 않는다.

종료 코드: 0 같은 결과, 1 다른 결과, 2 재현할 수 없음(이유를 출력).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from sqlalchemy import update

from .errors import DomainError
from .settings import Settings


def _copy(settings: Settings, pid: str, dest: Path) -> None:
    source = settings.data_dir / "app.db"
    if not source.is_file():
        raise DomainError("REPLAY_NO_DATA", "데이터 폴더에 app.db가 없어요")
    # 앱이 켜져 있어도 안전한 SQLite 백업. 원본은 읽기 전용으로 연다.
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as a,
        closing(sqlite3.connect(dest / "app.db")) as b,
    ):
        a.backup(b)
    files = settings.data_dir / "projects" / pid
    if files.is_dir():
        shutil.copytree(files, dest / "projects" / pid, ignore=shutil.ignore_patterns("cache", "exports"))


def run(settings: Settings, pid: str, rid: str) -> dict[str, Any]:
    """{"status": same|different|blocked, "blockers", "notes", "pairs"}."""
    from .application import jobs, pipelines, replay
    from .storage.db import Database
    from .storage.files import LocalFileStore
    from .storage.migrate import upgrade
    from .storage.models_data import Job

    if not settings.is_sqlite:
        raise DomainError("REPLAY_LOCAL_ONLY", "로컬 SQLite 데이터만 다시 실행할 수 있어요")
    with tempfile.TemporaryDirectory(prefix="rag-replay-", ignore_cleanup_errors=True) as folder:
        dest = Path(folder)
        _copy(settings, pid, dest)
        url = f"sqlite:///{(dest / 'app.db').as_posix()}"
        upgrade(url)
        # 모델은 읽기만 하므로 복사하지 않고 원래 폴더의 것을 쓴다.
        pipelines.configure_models(settings.data_dir / "models")
        db = Database(url)
        try:
            with db.session() as s:
                # 복사본에 따라온 대기 작업은 실행하지 않는다. 유료 호출이 섞여 있을 수 있다.
                waiting = Job.status.notin_(jobs.TERMINAL)
                s.execute(update(Job).where(waiting).values(status="cancelled", ended_at=jobs.now()))
                before = replay.replay(s, pid, rid)["reproduce"]
                if not before["possible"]:
                    return {"status": "blocked", "blockers": before["blockers"], "notes": before["notes"], "pairs": []}
                replay.rerun(s, pid, rid)
            jobs.run_pending(db, LocalFileStore(dest))
            with db.session() as s:
                pairs = replay.replay(s, pid, rid)["reruns"][0]["pairs"]
        finally:
            db.engine.dispose()
    if any(p["status"] != "done" for p in pairs):
        status = "blocked"
    else:
        status = "same" if all(p["same"] for p in pairs) else "different"
    return {"status": status, "blockers": [], "notes": before["notes"], "pairs": pairs}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rag_studio.replay", description="저장된 연구를 복사본에서 다시 실행")
    ap.add_argument("--project", required=True)
    ap.add_argument("--run", required=True)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        out = run(Settings.from_env(), args.project, args.run)
    except DomainError as exc:
        out = {"status": "blocked", "blockers": [{"code": exc.code, "message": exc.message}], "notes": [], "pairs": []}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return {"same": 0, "different": 1}.get(out["status"], 2)


if __name__ == "__main__":
    sys.exit(main())
