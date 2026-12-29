"""v6 F02 서버 없는 `rag-studio core`: 이미 있는 이 PC 데이터만 열고, 결과는 켜 둔 앱의 API와 같은 JSON이다.

- 데이터 폴더가 없거나 마이그레이션이 덜 된 DB는 열지 않고, 만들거나 고치지도 않는다.
- 작업 실행기를 띄우지 않고, 비용 확인·외부 전송 승인을 보내지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.cli import core_cli
from rag_studio.settings import Mode, Settings
from rag_studio.storage.migrate import upgrade


def local(data: Path, static: Path, **kw: object) -> Settings:
    return Settings(mode=Mode.LOCAL, data_dir=data, database_url="", static_dir=static, run_worker=False, **kw)  # type: ignore[arg-type]


@pytest.fixture
def prepared(tmp_path: Path):
    settings = local(tmp_path / "d", tmp_path)
    settings.data_dir.mkdir(parents=True)
    upgrade(settings.database_url)
    app = create_app(settings)
    h = TestClient(app, base_url="http://127.0.0.1/api/v1")
    drain = lambda: jobs.run_pending(app.state.db, app.state.files)  # noqa: E731
    pid = h.post("/projects:sample").json()["data"]["id"]
    drain()
    h.post(f"/projects/{pid}/snapshots", json={})
    drain()
    h.put(f"/projects/{pid}/pipelines/default/draft", json=plsvc.guided_template(embedder="hash"))
    h.post(f"/projects/{pid}/indexes", json={})
    drain()
    vid = h.post(f"/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    h.post(f"/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = h.post(f"/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    h.post(f"/projects/{pid}/datasets/{did}:import-sample")
    for c in h.get(f"/projects/{pid}/datasets/{did}/cases").json()["data"]:
        h.patch(f"/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    eid = h.post(f"/projects/{pid}/evaluations", json={"dataset_id": did, "k": 5}).json()["data"]["evaluation_id"]
    drain()
    expected = h.get(f"/projects/{pid}/evaluations/{eid}/breakdown?by=language").json()["data"]
    h.close()
    app.state.db.engine.dispose()
    return settings, pid, eid, expected


def test_core_gives_the_same_json_as_the_api_without_a_server(prepared, capsys):
    settings, pid, eid, expected = prepared
    assert core_cli(["breakdown", pid, eid, "--by", "language"], settings) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert core_cli(["projects"], settings) == 0
    assert any(p["id"] == pid for p in json.loads(capsys.readouterr().out))
    assert core_cli(["ask", pid, "국내 출장 숙박비 한도는 얼마인가요?", "--mode", "retrieve"], settings) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["mode"] == "retrieve" and found["run"]["project_id"] == pid


def test_core_reads_data_dir_from_flag(prepared, capsys, monkeypatch):
    settings, pid, _, _ = prepared
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RAG_STUDIO_DATA_DIR", str(settings.data_dir.parent / "elsewhere"))
    assert core_cli(["--data-dir", str(settings.data_dir), "evaluations", pid]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_core_keeps_project_isolation(prepared, capsys):
    settings, _, eid, _ = prepared
    assert core_cli(["breakdown", "prj_missing", eid], settings) == 1
    assert "error" in json.loads(capsys.readouterr().err)


def test_core_refuses_missing_data_without_creating_it(tmp_path: Path, capsys):
    settings = local(tmp_path / "none", tmp_path)
    assert core_cli(["projects"], settings) == 2
    assert "Studio 데이터가 없어요" in json.loads(capsys.readouterr().err)["error"]
    assert not settings.data_dir.exists()


def test_core_refuses_unmigrated_data_without_changing_it(tmp_path: Path, capsys):
    settings = local(tmp_path / "d", tmp_path)
    settings.data_dir.mkdir()
    (settings.data_dir / "app.db").write_bytes(b"")
    assert core_cli(["projects"], settings) == 2
    assert "migrate-only" in json.loads(capsys.readouterr().err)["error"]
    assert (settings.data_dir / "app.db").read_bytes() == b""


def test_core_never_starts_the_worker(tmp_path: Path, capsys):
    settings = local(tmp_path / "d", tmp_path)
    worker = Settings(
        mode=Mode.LOCAL, data_dir=settings.data_dir, database_url="", static_dir=tmp_path, run_worker=True
    )
    assert core_cli(["projects"], worker) == 2
    assert "작업 실행기" in json.loads(capsys.readouterr().err)["error"]
