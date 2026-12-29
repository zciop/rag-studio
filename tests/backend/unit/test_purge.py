"""P4-08 완전 삭제: 파일·행·백업·DB 빈 자리에 원문이 남지 않고, 다른 프로젝트와 비용 원장은 그대로다."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from rag_studio.api import transfers as transfers_api
from rag_studio.app import create_app
from rag_studio.application import budget, jobs, purge
from rag_studio.domain.providers import Provider
from rag_studio.domain.transfer import PurgeInput
from rag_studio.errors import DomainError
from rag_studio.settings import Settings
from rag_studio.storage.db import AppSetting, Project, UsageRecord
from rag_studio.storage.files import LocalFileStore
from rag_studio.storage.models_transfer import PurgeRecord, TransferApproval, TransferEvent

MARK = "극비문장ZXQ"
DOC = f"# 규정\n\n{MARK} 환불은 7일 안에 신청합니다. 담당 부서는 고객지원팀입니다.\n".encode()


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    a = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path / "none", run_worker=False)
    )
    if not any("/transfers" in str(getattr(r, "path", "")) for r in a.router.routes):
        a.include_router(transfers_api.router)
    return a


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def seed(client: TestClient, app, name: str) -> str:
    """실제 업로드 → 읽기 → 스냅샷 → 질문까지 한 프로젝트."""
    r = client.post(
        "/api/v1/projects", json={"name": name}, headers={"Idempotency-Key": f"k-{len(name)}{name.encode().hex()}"}
    )
    pid = r.json()["data"]["id"]
    up = client.post(f"/api/v1/projects/{pid}/sources", files={"files": (f"{name}.md", DOC, "text/markdown")})
    assert up.status_code in (200, 201, 202), up.text
    jobs.run_pending(app.state.db, app.state.files)
    assert client.post(f"/api/v1/projects/{pid}/snapshots", json={}).status_code == 202
    jobs.run_pending(app.state.db, app.state.files)
    with app.state.db.session() as s:
        s.add(UsageRecord(project_id=pid, provider="openai_compat", model="m", cost_est=3.0))
        s.add(
            TransferEvent(project_id=pid, transfer_id="t", kind="previewed", detail={}),
        )
    return pid


def trash(client: TestClient, pid: str) -> None:
    assert client.delete(f"/api/v1/projects/{pid}", params={"confirm": pid}).status_code == 200


def rows_with(app, pid: str) -> dict[str, int]:
    with app.state.db.session() as s:
        counts = {
            t.name: s.execute(text(f"SELECT count(*) FROM {t.name} WHERE project_id = :p"), {"p": pid}).scalar()
            for t in purge._tables(s)
        }
    return {k: v for k, v in counts.items() if v}


def test_purge_removes_everything_but_the_ledger(client: TestClient, app, tmp_path: Path):
    gone, stays = seed(client, app, "지울것"), seed(client, app, "남길것")
    before = rows_with(app, stays)
    assert client.post(f"/api/v1/projects/{gone}:backup").status_code in (200, 201)
    assert client.post(f"/api/v1/projects/{stays}:backup").status_code in (200, 201)
    trash(client, gone)
    shown = client.get(f"/api/v1/projects/{gone}/purge").json()["data"]
    assert shown["rows"]["documents"] == 1 and shown["files"] > 1 and shown["backups"] == 1

    r = client.post(f"/api/v1/projects/{gone}:purge", json={"confirm": gone, "delete_backups": True})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["backups_deleted"] == 1
    assert rows_with(app, gone) == {} and rows_with(app, stays) == before
    root = tmp_path / "d"
    assert not (root / "projects" / gone).exists() and (root / "projects" / stays).is_dir()
    assert len(list((root / "backups").glob("*.rsproj"))) == 1
    with app.state.db.session() as s:
        assert budget.month_spend(s, gone) == 3.0 and budget.month_spend(s) == 6.0
        p = s.get(Project, gone)
        assert p is not None and "지울것" not in f"{p.name}{p.settings}"
        assert "지울것" not in str(s.execute(text("SELECT response FROM idempotency_keys")).all())
    assert client.get(f"/api/v1/projects/{gone}").status_code == 404
    assert client.post(f"/api/v1/projects/{gone}:restore").json()["error"]["code"] == "TRASH_EXPIRED"
    # 두 번 눌러도 같은 결과다
    again = client.post(f"/api/v1/projects/{gone}:purge", json={"confirm": gone, "delete_backups": True})
    assert again.status_code == 200 and again.json()["data"]["status"] == "done"


def test_deleted_text_is_not_left_in_the_database_file(client: TestClient, app, tmp_path: Path):
    if app.state.db.dialect != "sqlite":
        pytest.skip("SQLite 파일 검사")
    pid = seed(client, app, "지울것")
    db_files = lambda: b"".join(p.read_bytes() for p in tmp_path.glob("app.db*"))  # noqa: E731
    assert MARK.encode() in db_files()
    trash(client, pid)
    out = client.post(f"/api/v1/projects/{pid}:purge", json={"confirm": pid, "delete_backups": True}).json()["data"]
    assert out["log_cleared"] is True
    assert MARK.encode() not in db_files() and "지울것".encode() not in db_files()


def test_purge_refusals(client: TestClient, app):
    pid = seed(client, app, "지울것")
    url, body = f"/api/v1/projects/{pid}:purge", {"confirm": pid, "delete_backups": False}
    code = lambda r: r.json()["error"]["code"]  # noqa: E731
    assert code(client.post(url, json=body)) == "PURGE_NOT_IN_TRASH"
    assert code(client.get(f"/api/v1/projects/{pid}/purge")) == "PURGE_NOT_IN_TRASH"
    trash(client, pid)
    assert code(client.post(url, json={**body, "confirm": "다른"})) == "PURGE_CONFIRM"
    assert client.post(url, json={"confirm": pid}).status_code == 422  # 백업을 어떻게 할지 골라야 한다
    assert client.post("/api/v1/projects/prj_none:purge", json={**body, "confirm": "prj_none"}).status_code == 404
    with app.state.db.session() as s:
        job = jobs.submit(s, pid, "source.parse", {}) if "source.parse" in jobs.HANDLERS else None
        if job is None:
            job = jobs.submit(s, pid, next(iter(jobs.HANDLERS)), {})
        jid = job.id
    assert code(client.post(url, json=body)) == "PURGE_BUSY"
    with app.state.db.session() as s:
        jobs.cancel(s, jid)
    assert client.post(url, json=body).status_code == 200


def test_running_transfer_blocks_purge(client: TestClient, app):
    pid = seed(client, app, "지울것")
    trash(client, pid)
    with app.state.db.session() as s:
        s.add(
            TransferApproval(
                id="trf_1", project_id=pid, status="running", purpose="answer", provider={}, model="m",
                payload_sha256="0" * 64, manifest={}, price={}, estimate=1.0, expires_at=purge.datetime.now(purge.UTC),
            )
        )  # fmt: skip
    r = client.post(f"/api/v1/projects/{pid}:purge", json={"confirm": pid, "delete_backups": False})
    assert r.json()["error"]["code"] == "PURGE_BUSY"


def test_interrupted_purge_resumes(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    pid = seed(client, app, "지울것")
    trash(client, pid)
    db, files = app.state.db, app.state.files

    def locked(*_: object) -> int:
        raise PermissionError("열린 파일")

    monkeypatch.setattr(purge, "_delete_files", locked)
    with pytest.raises(DomainError) as err:
        purge.purge(db, files, pid, PurgeInput(confirm=pid, delete_backups=False))
    assert err.value.code == "PURGE_FILES"
    assert client.post(f"/api/v1/projects/{pid}:restore").json()["error"]["code"] == "TRASH_EXPIRED"
    assert purge.resume(db, files) == []  # 파일이 아직 잠겨 있어도 앱은 켜지고, 다음에 다시 한다
    monkeypatch.undo()
    assert purge.resume(db, files) == [pid] and purge.resume(db, files) == []
    assert rows_with(app, pid) == {}


def test_two_windows_purge_at_once(client: TestClient, app):
    pid = seed(client, app, "지울것")
    trash(client, pid)
    start = Barrier(2)

    def one(_: int) -> str:
        start.wait(10)
        try:
            body = PurgeInput(confirm=pid, delete_backups=False)
            return str(purge.purge(app.state.db, app.state.files, pid, body)["status"])
        except DomainError as e:
            return e.code

    with ThreadPoolExecutor(2) as pool:
        got = set(pool.map(one, range(2)))
    assert "done" in got and got <= {"done", "PURGE_FILES"}
    with app.state.db.session() as s:
        record = s.scalar(select(PurgeRecord).where(PurgeRecord.project_id == pid))
        assert record is not None and record.status == "done"
    assert rows_with(app, pid) == {}


def test_folder_that_points_elsewhere_is_not_followed(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("남아야 함", encoding="utf-8")
    store = LocalFileStore(tmp_path / "d")
    (store.root / "projects").mkdir(parents=True)
    link = store.root / "projects" / "a"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))  # 관리자 권한이 없어도 만들 수 있다
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(Exception, match="다른 위치"):
        purge._delete_files(store, "a")
    assert (outside / "keep.txt").is_file()


def test_ledger_still_blocks_after_purge(client: TestClient, app):
    """지운 프로젝트로 한도를 되살릴 수 없다."""
    pid = seed(client, app, "지울것")
    trash(client, pid)
    client.post(f"/api/v1/projects/{pid}:purge", json={"confirm": pid, "delete_backups": False})
    p = Provider(id="ext", kind="openai_compat", base_url="https://api.example.com", api_key_env="K")
    price = {"provider_kind": p.kind, "model": "m", "input_per_1k": 1, "output_per_1k": 10, "updated_at": "2026-12-02"}
    with app.state.db.session() as s:
        s.add(Project(id="n", name="N", budget_limit=4))
        for section, value in {
            "budget": {"app_limit": 4},
            "security": {"external_transfer": "ask"},
            "providers": {"items": [p.model_dump()]},
            "pricing": {"items": [price]},
        }.items():
            s.merge(AppSetting(section=section, value=value))
    with app.state.db.session() as s, pytest.raises(DomainError) as err:
        budget.gate(s, "n", p, "m", "q", 200, True)
    assert err.value.code == "BUDGET_EXCEEDED"
