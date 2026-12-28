"""STEP12 실제 데이터 왕복, 사용처 및 운영 안전장치."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import jobs, model_library, pipelines, project_archive
from rag_studio.runtime.dense import OnnxE5Embedder
from rag_studio.settings import Settings
from rag_studio.storage.models_data import CaseResultRow, DocumentRevision, IndexRow, JobCheckpointRow, Snapshot


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "한글", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app):
    jobs.run_pending(app.state.db, app.state.files)


def data(response):
    assert response.is_success, response.text
    return response.json()["data"]


def sample(client: TestClient, app) -> str:
    pid = data(client.post("/api/v1/projects:sample"))["id"]
    drain(app)
    data(client.post(f"/api/v1/projects/{pid}/snapshots", json={}))
    drain(app)
    return pid


def prepare(client: TestClient, app, pid: str) -> dict:
    base = f"/api/v1/projects/{pid}"
    spec = pipelines.guided_template("hash")
    snap = data(client.get(base + "/snapshots"))[0]
    spec["nodes"][0]["params"]["snapshot_id"] = snap["id"]
    data(client.put(base + "/pipelines/default/draft", json=spec))
    data(client.post(base + "/pipelines/default/versions", json={}))
    data(client.post(base + "/indexes", json={}))
    drain(app)
    return data(client.post(base + "/pipelines/default:dry-run", json={"question": "연차 휴가"}))


def test_project_archive_roundtrip_with_real_dense_and_bm25(client: TestClient, app):
    pid = sample(client, app)
    original = prepare(client, app, pid)
    assert original["status"] == "ok"
    base = f"/api/v1/projects/{pid}"
    res = client.post(base + ":export-project")
    assert res.is_success, res.text
    raw = res.content
    manifest, _, files = project_archive.read(raw)
    assert manifest["project_id"] == pid
    assert any(n.endswith(".dense.npz") for n in files)
    imported = data(client.post("/api/v1/projects:import", files={"file": ("project.rsproj", raw)}))
    new = imported["project_id"]
    assert new != pid
    assert imported["archive_sha256"] == project_archive.sha(raw)
    with app.state.db.session() as s:

        def hashes(p):
            return sorted(r.sha256 for r in s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == p)))

        assert hashes(pid) == hashes(new)
        a = s.scalars(select(Snapshot).where(Snapshot.project_id == pid)).one()
        b = s.scalars(select(Snapshot).where(Snapshot.project_id == new)).one()
        assert a.content_hash == b.content_hash and a.id != b.id
        assert a.provenance_hash and a.provenance_hash == b.provenance_hash
        original_seq = sorted(s.scalars(select(JobCheckpointRow.seq).where(JobCheckpointRow.project_id == pid)))
        restored_seq = sorted(s.scalars(select(JobCheckpointRow.seq).where(JobCheckpointRow.project_id == new)))
        assert original_seq and original_seq == restored_seq
    out = data(client.post(f"/api/v1/projects/{new}/pipelines/default:dry-run", json={"question": "연차 휴가"}))
    assert out["status"] == "ok"

    def ranks(result):
        return [[(c["rank"], c["text"], c["score"]) for c in st["candidates"]] for st in result["stages"]]

    assert ranks(out) == ranks(original)
    assert (
        client.get(f"/api/v1/projects/{new}/sources/{data(client.get(base + '/sources'))[0]['id']}").status_code == 404
    )
    assert data(client.get(f"/api/v1/projects/{new}"))["budget_limit"] == 0


def test_backup_rejects_missing_ready_index_file(client: TestClient, app):
    pid = sample(client, app)
    built = prepare(client, app, pid)
    assert built["status"] == "ok"
    root = app.state.settings.data_dir / "projects" / pid / "indexes" / built["index_id"]
    (root / "corpus.json").unlink()
    response = client.post(f"/api/v1/projects/{pid}:backup")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ARCHIVE_CONTENT"


def test_backup_restore_and_current_state_safety(client: TestClient, app):
    pid = sample(client, app)
    old = data(client.post(f"/api/v1/projects/{pid}:backup"))
    downloaded = client.get(f"/api/v1/backups/{old['id']}/download")
    assert project_archive.sha(downloaded.content) == old["sha256"]
    data(client.patch(f"/api/v1/projects/{pid}", json={"name": "변경 후"}))
    restored = data(client.post(f"/api/v1/backups/{old['id']}:restore", json={"confirm": True}))
    assert restored["safety_backup"]["project_name"] == "변경 후"
    assert restored["archive_sha256"] == old["sha256"]
    assert data(client.get(f"/api/v1/projects/{pid}"))["name"] == "변경 후"
    assert data(client.get(f"/api/v1/projects/{restored['project_id']}"))["name"] == old["project_name"]
    assert len(data(client.get("/api/v1/backups"))) == 2


def test_archive_tamper_traversal_and_busy(client: TestClient, app):
    pid = sample(client, app)
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    for path in ("rows.json", "../escape.txt"):
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(output, "w") as dst:
            for name in src.namelist():
                dst.writestr(name, b"corrupt" if path == name else src.read(name))
            if path != "rows.json":
                dst.writestr(path, b"escape")
        r = client.post("/api/v1/projects:import", files={"file": ("bad.rsproj", output.getvalue())})
        assert r.status_code == 422
    assert len(data(client.get("/api/v1/projects"))) == 1
    data(client.post(f"/api/v1/projects/{pid}/snapshots", json={}))
    assert client.post(f"/api/v1/projects/{pid}:backup").status_code == 423


def test_models_usage_hash_delete_and_reinstall(client: TestClient, app, monkeypatch, tmp_path: Path):
    pid = sample(client, app)
    base = f"/api/v1/projects/{pid}"
    data(client.get(base + "/pipelines/default/draft"))
    data(client.post(base + "/pipelines/default/versions", json={}))
    # 실제 외부 모델 대신 명시적인 작은 파일 fixture: 다운로드·해시·사용처 계약을 검사한다.
    fixture = tmp_path / "fixture.bin"
    fixture.write_bytes(b"STEP12 hash fixture")
    revision = OnnxE5Embedder.REVISION
    asked: list[str | None] = []

    def fetch(repo: str, name: str, commit: str | None, cache_dir: Path) -> str:
        asked.append(commit)
        return str(fixture)

    monkeypatch.setattr(model_library, "hub_file", fetch)
    assert client.post("/api/v1/models/onnx.e5_small_q8:download", json={"confirm": False}).status_code == 422
    d = data(client.post("/api/v1/models/onnx.e5_small_q8:download", json={"confirm": True}))
    assert d["artifact"]["revision"] == revision and set(asked) == {revision}, "고정한 리비전만 받는다"
    assert d["usage"][0]["drafts"] and d["usage"][0]["versions"]
    assert data(client.post("/api/v1/models/onnx.e5_small_q8:verify"))["valid"]
    with app.state.db.session() as s:
        sn = s.scalars(select(Snapshot).where(Snapshot.project_id == pid)).one()
        s.add(
            IndexRow(
                id="idx_fixture",
                project_id=pid,
                snapshot_id=sn.id,
                offline_hash="a" * 64,
                offline_spec=pipelines.guided_template(),
                status="ready",
                models=[{"model_id": model_library.MODEL_ID, "revision": revision}],
                chunk_count=1,
            )
        )
    assert data(client.get("/api/v1/models"))["usage"][0]["indexes"][0]["id"] == "idx_fixture"
    root = app.state.settings.data_dir / "models"
    (root / model_library.MODEL / "tokenizer.json").write_bytes(b"bad")
    assert not data(client.post("/api/v1/models/onnx.e5_small_q8:verify"))["valid"]
    assert client.delete("/api/v1/models/onnx.e5_small_q8?confirm=false").status_code == 422
    removed = data(client.delete("/api/v1/models/onnx.e5_small_q8?confirm=true"))
    assert removed["artifact"] is None and removed["usage"][0]["indexes"][0]["status"] == "model_missing"
    reinstalled = data(client.post("/api/v1/models/onnx.e5_small_q8:download", json={"confirm": True}))
    assert reinstalled["usage"][0]["indexes"][0]["status"] == "ready"


def test_environment_and_compute(client: TestClient, app):
    db = data(client.post("/api/v1/storage/db:check"))
    assert db["connected"]
    if db["dialect"] == "sqlite":
        assert db["journal_mode"] == "wal" and db["integrity_ok"] is True
    else:
        assert db["integrity_ok"] is None
    assert data(client.get("/api/v1/system/resources"))["cpu_threads"] > 0
    assert data(client.patch("/api/v1/settings/compute", json={"embedding_batch": 16}))["embedding_batch"] == 16
    assert data(client.get("/api/v1/system/resources"))["embedding_batch"] == 16
    assert pipelines._embedding_batch == 16
    assert client.patch("/api/v1/settings/compute", json={"embedding_batch": 0}).status_code == 422
    d = data(client.post("/api/v1/system:diagnose"))
    assert d["checks"][0]["ok"] is True
    assert app.state.settings.database_url not in json.dumps(d)


def test_regression_from_real_evaluations(client: TestClient, app):
    pid = sample(client, app)
    base = f"/api/v1/projects/{pid}"
    did = data(client.post(base + "/datasets", json={"name": "기준"}))["id"]
    data(client.post(base + f"/datasets/{did}:import-sample"))
    for c in data(client.get(base + f"/datasets/{did}/cases")):
        data(client.patch(base + f"/cases/{c['id']}", json={"review_status": "reviewed"}))
    frozen = data(client.post(base + f"/datasets/{did}:freeze"))["frozen"]["id"]
    out = data(client.post(base + "/recommendations:experiment", json={"dataset_id": frozen, "split": "dev"}))
    drain(app)
    exp = data(client.get(base + f"/experiments/{out['experiment_id']}"))
    ids = [c["evaluation_id"] for c in exp["candidates"]]
    # 실제 실행 결과에서 의도적 악화 fixture를 명시적으로 만들고 검출한다.
    with app.state.db.session() as s:
        a = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == ids[0])))
        b = {r.case_id: r for r in s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == ids[1]))}
        old = next(r for r in a if r.values["recall"]["status"] == "scored")
        old.values = {**old.values, "recall": {"status": "scored", "value": 1.0}}
        changed = b[old.case_id]
        changed.values = {**changed.values, "recall": {"status": "scored", "value": 0.0}}
        case_id = old.case_id
    r = data(client.post(base + "/regression", json={"baseline_id": ids[0], "candidate_id": ids[1]}))
    assert {"case_id": case_id, "metric": "recall", "before": 1.0, "after": 0.0} in r["worse"]
    other = data(client.post("/api/v1/projects", json={"name": "다른 프로젝트"}))["id"]
    assert (
        client.post(
            f"/api/v1/projects/{other}/regression", json={"baseline_id": ids[0], "candidate_id": ids[1]}
        ).status_code
        == 404
    )


def test_postgres_remote_vector_matches_local(client: TestClient, app):
    from rag_studio.storage import pg_vectors

    if app.state.db.dialect != "postgresql":
        pytest.skip("실제 pgvector 확장이 필요한 테스트")
    pid = sample(client, app)
    built = prepare(client, app, pid)
    with app.state.db.session() as s:
        row = s.get(IndexRow, built["index_id"])
        assert row is not None
        art = pipelines.load_artifacts(app.state.files, row)
        pg_vectors.populate(s, app.state.files, pid, row.id, row.models)
    for nid, local in art.dense.items():
        remote = pg_vectors.RemoteIndex.from_index(local, app.state.db, pid, row.id, nid)
        from rag_studio.runtime.dense import HashEmbedder

        embedder = HashEmbedder()
        left = local.search("연차 휴가", embedder, k=5)
        right = remote.search("연차 휴가", embedder, k=5)
        assert [v[0] for v in left] == [v[0] for v in right]
        assert [v[1] for v in left] == pytest.approx([v[1] for v in right], abs=1e-5)


def test_remote_import_auth_hash_idempotency_and_pgvector_query(client: TestClient, app, monkeypatch, tmp_path: Path):
    """실제 DB/파일/검색, Blob 네트워크만 로컬 파일 SDK fixture로 대체한다."""
    from contextlib import contextmanager

    from rag_studio.api import owner_auth
    from rag_studio.settings import Mode
    from rag_studio.storage.files import BlobFileStore, LocalFileStore

    if app.state.db.dialect != "postgresql":
        pytest.skip("실제 pgvector 통합 검사")
    pid = sample(client, app)
    original = prepare(client, app, pid)
    assert original["status"] == "ok"
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    fs = LocalFileStore(tmp_path / "blob-fixture")

    class Missing(Exception):
        pass

    def unpack(key):
        _, project, rel = key.split("/", 2)
        return project, rel

    def put(key, value, **kwargs):
        assert kwargs["access"] == "private"
        fs.put(*unpack(key), value)
        return SimpleNamespace(pathname=key)

    @contextmanager
    def stream(key, **kwargs):
        assert kwargs["access"] == "private"
        try:
            yield [fs.get(*unpack(key))]
        except FileNotFoundError as exc:
            raise Missing() from exc

    def head(key):
        if not fs.exists(*unpack(key)):
            raise Missing()

    def delete(key):
        fs.delete(*unpack(key))

    def init_blob(self, token=None, db=None):
        self.db = db
        self.sdk = SimpleNamespace(
            put_blob=put,
            stream_blob=stream,
            head_blob=head,
            delete_blob=delete,
            BlobError=RuntimeError,
            BlobNotFoundError=Missing,
        )

    monkeypatch.setattr(BlobFileStore, "__init__", init_blob)
    import importlib

    argon = importlib.import_module("argon2")
    password = "fixture" + "-transfer"
    monkeypatch.setenv("OWNER_PASSWORD_HASH", argon.PasswordHasher().hash(password))
    monkeypatch.setenv("UPLOAD_SIGNING_SECRET", "fixture" * 6)
    remote = create_app(
        Settings(
            mode=Mode.VERCEL,
            data_dir=tmp_path / "remote",
            database_url=app.state.settings.database_url,
            run_worker=False,
        )
    )
    with TestClient(remote, base_url="https://studio.test") as rc:
        assert rc.get("/api/v1/projects").status_code == 401
        headers = {"Origin": "https://studio.test"}
        assert rc.post("/api/v1/auth/session", json={"password": password}, headers=headers).is_success
        headers["X-CSRF-Token"] = rc.cookies[owner_auth.CSRF]
        slot = data(
            rc.post(
                "/api/v1/remote/import/slot",
                headers=headers,
                json={"size": len(raw), "sha256": project_archive.sha(raw)},
            )
        )
        ticket = slot["ticket"]
        endpoint = f"/api/v1/remote/import/{ticket}:finish"
        assert rc.post(endpoint, headers=headers).status_code == 409
        fs.put("system", f"imports/{ticket}.rsproj", b"tampered")
        assert rc.post(endpoint, headers=headers).status_code == 422
        fs.put("system", f"imports/{ticket}.rsproj", raw)
        copied = data(rc.post(endpoint, headers=headers))
        assert data(rc.post(endpoint, headers=headers)) == copied
        new = copied["project_id"]
        assert new != pid and copied["archive_sha256"] == project_archive.sha(raw)
        assert len(data(rc.get("/api/v1/projects"))) == 2
        out = data(
            rc.post(
                f"/api/v1/projects/{new}/pipelines/default:dry-run", headers=headers, json={"question": "연차 휴가"}
            )
        )
        assert out["status"] == "ok"
        for a, b in zip(original["stages"], out["stages"], strict=True):
            assert [(c["rank"], c["text"]) for c in a["candidates"]] == [
                (c["rank"], c["text"]) for c in b["candidates"]
            ]
            assert [c["score"] for c in a["candidates"]] == pytest.approx(
                [c["score"] for c in b["candidates"]], abs=1e-5
            )
        assert rc.post(endpoint, headers={"Origin": "https://studio.test"}).status_code == 403


def test_stage_lightweight_model_validates_hash_and_copies_only_required(tmp_path: Path):
    root = tmp_path / "models"
    source = root / model_library.MODEL
    entries = {}
    for name in model_library.FILES:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"explicit staging fixture")
        entries[name] = {"size": path.stat().st_size, "sha256": model_library.digest(path)}
    manifest = {"revision": "b" * 40, "files": entries}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "unrelated.txt").write_text("not a model artifact")
    dest = tmp_path / "bundled"
    assert model_library.stage_bundled(root, dest) == manifest
    assert model_library.installed(dest, verify=True) == manifest
    assert not (dest / model_library.MODEL / "unrelated.txt").exists()
    (source / model_library.FILES[0]).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="SHA-256"):
        model_library.stage_bundled(root, tmp_path / "bad")


def test_remote_metadata_backup_recovers_new_local_database_and_query(client: TestClient, app, tmp_path: Path):
    from rag_studio.application import deployment, recovery

    if app.state.db.dialect != "postgresql":
        pytest.skip("실제 PostgreSQL 논리 백업")
    pid = sample(client, app)
    original = prepare(client, app, pid)
    assert original["status"] == "ok"
    backup = deployment.dump(app.state.db, app.state.files)
    target = tmp_path / "recovered"
    result = recovery.recover_local(app.state.files, target)
    assert result["projects"] == 1 and result["backup_sha256"] == backup["sha256"]
    local = create_app(Settings(data_dir=target, static_dir=tmp_path, run_worker=False))
    with TestClient(local) as recovered:
        out = data(recovered.post(f"/api/v1/projects/{pid}/pipelines/default:dry-run", json={"question": "연차 휴가"}))
        assert out["status"] == "ok"
        assert [[(c["rank"], c["text"], c["score"]) for c in stage["candidates"]] for stage in out["stages"]] == [
            [(c["rank"], c["text"], c["score"]) for c in stage["candidates"]] for stage in original["stages"]
        ]
        with pytest.raises(ValueError, match="새 복구 폴더"):
            recovery.recover_local(app.state.files, target)
    assert data(client.get(f"/api/v1/projects/{pid}"))["id"] == pid


@pytest.mark.parametrize("damage", ["text", "offset", "revision", "missing"])
def test_archive_rejects_corrupted_parsing_without_chunks(client: TestClient, app, damage: str):
    pid = data(client.post("/api/v1/projects:sample"))["id"]
    drain(app)
    rev = data(client.get(f"/api/v1/projects/{pid}/sources"))[0]["current_revision"]["id"]
    key = f"parsed/{rev}/blocks.json"
    files = app.state.files
    blocks = json.loads(files.get(pid, key))
    assert blocks
    if damage == "text":
        blocks[0]["text"] += "corrupted"
    elif damage == "offset":
        blocks[0]["locator"]["char_start"] = -1
    elif damage == "revision":
        blocks[0]["locator"]["revision_id"] = "wrong"
    else:
        blocks.pop()
    files.put(pid, key, json.dumps(blocks, ensure_ascii=False).encode("utf-8"))
    response = client.post(f"/api/v1/projects/{pid}:backup")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ARCHIVE_CONTENT"


def test_restored_archive_can_be_exported_again(client: TestClient, app):
    pid = sample(client, app)
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("project.rsproj", raw)}))["project_id"]
    response = client.post(f"/api/v1/projects/{new}:export-project")
    assert response.is_success, response.text
    _, rows, files = project_archive.read(response.content)
    for rev in rows["document_revisions"]:
        blocks = json.loads(files[f"parsed/{rev['id']}/blocks.json"])
        assert all(b["locator"]["revision_id"] == rev["id"] for b in blocks)
        assert all(b["locator"]["document_id"] == rev["document_id"] for b in blocks)


def test_cross_model_missing_and_explicit_install_gate(client: TestClient):
    root = "/api/v1/models"
    info = data(client.get(root + "/cross"))
    assert info["id"] == "onnx.minilm_cross_q8" and info["status"] == "missing"
    assert not data(client.post(root + "/onnx.minilm_cross_q8:verify"))["valid"]
    assert client.post(root + "/onnx.minilm_cross_q8:download", json={"confirm": False}).status_code == 422
    assert client.delete(root + "/onnx.minilm_cross_q8?confirm=false").status_code == 422
