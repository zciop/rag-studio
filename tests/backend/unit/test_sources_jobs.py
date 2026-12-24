"""STEP 03 업로드·ingest Job·Job 러너: 중복·개정본·위장 거부·격리·역추적(API)·취소·재시도·interrupted·부분 성공."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import sources as _sources  # noqa: F401 — ingest 핸들러 등록
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Job
from tests.backend import fixtures_gen as fx


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "data", database_url=migrated_url, static_dir=tmp_path / "x", run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def project(client: TestClient, name: str = "P") -> str:
    return client.post("/api/v1/projects", json={"name": name}).json()["data"]["id"]


def up(client: TestClient, pid: str, *files: tuple[str, bytes]) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", (n, d)) for n, d in files])
    assert r.status_code == 201, r.text
    return r.json()["data"]


def drain(app) -> list[str]:
    return jobs.run_pending(app.state.db, app.state.files)


def job(client: TestClient, jid: str) -> dict:
    return client.get(f"/api/v1/jobs/{jid}").json()["data"]


# ---------------------------------------------------------------- 업로드·파싱


def test_upload_parse_and_roundtrip_via_api(client: TestClient, app):
    pid = project(client)
    res = up(
        client,
        pid,
        ("규정.md", "# 휴가\n연차는 15일.\n\n## 이월\n이월하지 않는다.".encode()),
        ("p.pdf", fx.pdf_two_pages()),
    )
    assert [r["status"] for r in res["results"]] == ["accepted", "accepted"]
    assert job(client, res["job_id"])["status"] == "queued"
    drain(app)
    j = job(client, res["job_id"])
    assert j["status"] == "succeeded" and (j["progress_done"], j["progress_total"]) == (2, 2)
    docs = client.get(f"/api/v1/projects/{pid}/sources").json()["data"]
    assert {d["status"] for d in docs} == {"parsed"}
    for d in docs:
        rev = d["current_revision"]
        blocks = client.get(f"/api/v1/projects/{pid}/sources/{d['id']}/revisions/{rev['id']}/blocks").json()["data"][
            "blocks"
        ]
        assert blocks and rev["block_count"] == len(blocks)
        for b in blocks:  # 역추적: locator 범위로 API에서 원문을 꺼내면 블록 텍스트와 같다
            loc = b["locator"]
            assert loc["document_id"] == d["id"] and loc["revision_id"] == rev["id"]
            t = client.get(
                f"/api/v1/projects/{pid}/sources/{d['id']}/revisions/{rev['id']}/text",
                params={"start": loc["char_start"], "end": loc["char_end"]},
            ).json()["data"]["text"]
            assert t == b["text"]
    pdf = next(d for d in docs if d["name"] == "p.pdf")
    p2 = client.get(
        f"/api/v1/projects/{pid}/sources/{pdf['id']}/revisions/{pdf['current_revision']['id']}/blocks",
        params={"page": 2},
    ).json()["data"]["blocks"]
    assert p2 and all(b["page"] == 2 for b in p2)


def test_duplicate_content_detected_and_new_revision(client: TestClient, app):
    pid = project(client)
    up(client, pid, ("a.txt", b"same content"))
    r = up(client, pid, ("b.txt", b"same content"))["results"][0]
    assert r["status"] == "duplicate" and "a.txt" in r["message"]
    r2 = up(client, pid, ("a.txt", b"edited content"))["results"][0]
    assert r2["status"] == "accepted" and r2["revision_seq"] == 2 and r2["new_document"] is False
    docs = client.get(f"/api/v1/projects/{pid}/sources").json()["data"]
    assert len(docs) == 1 and docs[0]["revision_count"] == 2
    detail = client.get(f"/api/v1/projects/{pid}/sources/{docs[0]['id']}").json()["data"]
    assert [r["seq"] for r in detail["revisions"]] == [1, 2]


def test_rejections_and_path_names(client: TestClient, app):
    pid = project(client)
    res = up(
        client, pid, ("empty.txt", b""), ("fake.pdf", b"not a pdf"), ("../../evil.txt", b"ok text"), ("x.exe", b"MZ")
    )
    st = [(r["name"], r["status"], r.get("error", {}).get("code")) for r in res["results"]]
    assert st[0] == ("empty.txt", "rejected", "FILE_EMPTY")
    assert st[1] == ("fake.pdf", "rejected", "FILE_DISGUISED")
    assert st[2] == ("evil.txt", "accepted", None)  # 경로 성분 제거
    assert st[3][1:] == ("rejected", "FILE_UNSUPPORTED")


def test_scan_and_corrupt_give_status_and_partial_job(client: TestClient, app):
    pid = project(client)
    res = up(client, pid, ("scan.pdf", fx.pdf_scanned()), ("broken.pdf", fx.pdf_corrupt()), ("ok.txt", b"hello world"))
    drain(app)
    by = {d["name"]: d for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}
    assert by["scan.pdf"]["status"] == "needs_ocr"
    assert by["scan.pdf"]["current_revision"]["parse_error"]["code"] == "OCR_NEEDED"
    assert by["broken.pdf"]["status"] == "error"
    assert by["broken.pdf"]["current_revision"]["parse_error"]["code"] == "PDF_CORRUPT"
    assert by["ok.txt"]["status"] == "parsed"
    j = job(client, res["job_id"])
    assert j["status"] == "partial" and j["failed_items"] == 1 and j["error"]["code"] == "ITEMS_FAILED"
    assert (
        client.get(f"/api/v1/projects/{pid}/sources", params={"status": "needs_ocr"}).json()["data"][0]["name"]
        == "scan.pdf"
    )


def test_all_items_failed_is_failed(client: TestClient, app):
    pid = project(client)
    res = up(client, pid, ("broken.pdf", fx.pdf_corrupt()))
    drain(app)
    assert job(client, res["job_id"])["status"] == "failed"


def test_reparse_csv_without_header(client: TestClient, app):
    pid = project(client)
    up(client, pid, ("t.csv", "구분,한도\n숙박,120000\n".encode()))
    drain(app)
    d = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    assert d["current_revision"]["block_count"] == 1
    old = d["current_revision"]
    path = f"/api/v1/projects/{pid}/sources/{d['id']}/revisions/{old['id']}"
    before = client.get(f"{path}/text").json()["data"]
    blocks = client.get(f"{path}/blocks").json()["data"]["blocks"]
    snap_job = client.post(f"/api/v1/projects/{pid}/snapshots", json={}).json()["data"]["job_id"]
    drain(app)
    assert job(client, snap_job)["status"] == "succeeded"
    snap = client.get(f"/api/v1/projects/{pid}/snapshots").json()["data"][0]
    jid = client.post(f"/api/v1/projects/{pid}/sources/{d['id']}:reparse", json={"csv_header": False}).json()["data"][
        "job_id"
    ]
    drain(app)
    assert job(client, jid)["status"] == "succeeded"
    d2 = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    assert d2["current_revision"]["block_count"] == 2 and d2["current_revision"]["parse_options"] == {
        "csv_header": False
    }
    assert d2["current_revision"]["id"] != old["id"]
    assert d2["current_revision"]["sha256"] == old["sha256"]
    assert d2["revision_count"] == 2
    assert client.get(f"{path}/text").json()["data"] == before
    assert client.get(f"{path}/blocks").json()["data"]["blocks"] == blocks
    assert client.get(f"/api/v1/projects/{pid}/snapshots").json()["data"][0] == snap
    retry = client.post(f"/api/v1/jobs/{jid}:retry").json()["data"]["id"]
    drain(app)
    assert job(client, retry)["status"] == "succeeded"
    assert client.get(f"{path}/text").json()["data"] == before


def test_isolation_between_projects(client: TestClient, app):
    a, b = project(client, "A"), project(client, "B")
    up(client, a, ("same.txt", b"A text"))
    rb = up(client, b, ("same.txt", b"A text"))["results"][0]
    assert rb["status"] == "accepted"  # 다른 프로젝트의 같은 내용은 중복이 아님
    drain(app)
    da = client.get(f"/api/v1/projects/{a}/sources").json()["data"][0]
    rev = da["current_revision"]["id"]
    for path in (
        f"/api/v1/projects/{b}/sources/{da['id']}",
        f"/api/v1/projects/{b}/sources/{da['id']}/revisions/{rev}/text",
    ):
        assert client.get(path).status_code == 404


def test_sample_project_ingests_six_docs(client: TestClient, app):
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    docs = client.get(f"/api/v1/projects/{pid}/sources").json()["data"]
    assert len(docs) == 6 and {d["status"] for d in docs} == {"parsed"}
    jl = client.get(f"/api/v1/projects/{pid}/jobs").json()["data"]
    assert jl[0]["kind"] == "ingest" and jl[0]["status"] == "succeeded"


def test_sample_project_english_adds_english_docs(client: TestClient, app):
    created = client.post("/api/v1/projects:sample?lang=en").json()["data"]
    pid = created["id"]
    assert created["language"] == "en" and created["name"].startswith("Sample")
    drain(app)
    docs = client.get(f"/api/v1/projects/{pid}/sources").json()["data"]
    names = {d["name"] for d in docs}
    assert len(docs) == 9 and {d["status"] for d in docs} == {"parsed"}
    assert {"07_Annual_Leave_Policy_EN.md", "08_Travel_Expense_Policy_EN.md", "09_Remote_Work_Policy_EN.md"} <= names
    assert "06_Cafeteria_Guide_EN.md" in names


# ---------------------------------------------------------------- Job 러너


@jobs.handler("test.count")
def _count(ctx: jobs.JobContext) -> None:
    for key in ctx.items([f"k{i}" for i in range(ctx.params["n"])]):
        if key == f"k{ctx.params.get('cancel_after', -1)}":
            with ctx.db.session() as s:
                s.get(Job, ctx.job_id).cancel_requested = True  # type: ignore[union-attr]


def submit(app, pid: str, **params) -> str:
    with app.state.db.session() as s:
        return jobs.submit(s, pid, "test.count", params).id


def test_cancel_running_keeps_partial_progress(client: TestClient, app):
    pid = project(client)
    jid = submit(app, pid, n=10, cancel_after=2)
    drain(app)
    j = job(client, jid)
    assert j["status"] == "cancelled" and j["progress_done"] == 3 and j["progress_total"] == 10
    ev = client.get(f"/api/v1/jobs/{jid}/events").json()["data"]
    assert [e["message"] for e in ev if e["type"] == "status"] == ["queued", "running", "cancelled"]


def test_cancel_queued_and_finished(client: TestClient, app):
    pid = project(client)
    jid = submit(app, pid, n=1)
    assert client.post(f"/api/v1/jobs/{jid}:cancel").json()["data"]["status"] == "cancelled"
    assert client.post(f"/api/v1/jobs/{jid}:cancel").status_code == 409


def test_checkpoints_written(client: TestClient, app):
    from rag_studio.storage.models_data import JobCheckpointRow

    pid = project(client)
    jid = submit(app, pid, n=12)
    drain(app)
    with app.state.db.session() as s:
        cps = s.query(JobCheckpointRow).filter_by(job_id=jid).order_by(JobCheckpointRow.seq).all()
        assert [c.seq for c in cps] == [5, 10, 12]
        assert cps[-1].cursor is None and len(cps[-1].done_keys) == 12 and cps[0].cursor == "k5"


def test_retry_creates_new_job(client: TestClient, app):
    pid = project(client)
    jid = submit(app, pid, n=2)
    assert client.post(f"/api/v1/jobs/{jid}:retry").status_code == 409  # 아직 queued
    drain(app)
    new = client.post(f"/api/v1/jobs/{jid}:retry").json()["data"]
    assert new["id"] != jid and new["retry_of"] == jid and new["status"] == "queued"
    with app.state.db.session() as s:
        s.get(Job, jid).error = {"code": "X", "message": "고칠 수 없음", "retryable": False}  # type: ignore[union-attr]
    r = client.post(f"/api/v1/jobs/{jid}:retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "JOB_NOT_RETRYABLE"


def test_force_kill_marks_interrupted_on_restart(tmp_path: Path, migrated_url: str):
    """앱 강제 종료를 흉내: running 상태로 남은 작업 → 다음 시작(lifespan) 때 interrupted."""
    app1 = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False, static_dir=tmp_path)
    )
    c1 = TestClient(app1)
    pid = project(c1)
    with app1.state.db.session() as s:
        j = jobs.submit(s, pid, "test.count", {"n": 5})
        j.status, j.progress_done, j.progress_total = "running", 2, 5
        jid = j.id
    app2 = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False, static_dir=tmp_path)
    )
    with TestClient(app2) as c2:
        got = c2.get(f"/api/v1/jobs/{jid}").json()["data"]
    assert got["status"] == "interrupted" and got["error"]["code"] == "APP_STOPPED" and "2/5" in got["error"]["message"]


def test_worker_thread_processes_queue(tmp_path: Path, migrated_url: str):
    import time

    app = create_app(Settings(data_dir=tmp_path / "w", database_url=migrated_url, static_dir=tmp_path))
    with TestClient(app) as c:
        pid = project(c)
        res = up(c, pid, ("a.txt", b"hello"))
        for _ in range(60):
            if job(c, res["job_id"])["status"] == "succeeded":
                break
            time.sleep(0.1)
        assert job(c, res["job_id"])["status"] == "succeeded"


def test_sse_stream_ends_with_terminal_status(client: TestClient, app):
    pid = project(client)
    jid = submit(app, pid, n=2)
    drain(app)
    with client.stream("GET", f"/api/v1/jobs/{jid}/events", params={"stream": True}) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert "event: progress" in body
    assert body.rstrip().splitlines()[-1].startswith("data:") and '"message": "succeeded"' in body


def test_archive_blocked_while_job_running(client: TestClient, app):
    pid = project(client)
    submit(app, pid, n=1)
    r = client.post(f"/api/v1/projects/{pid}:archive")
    assert r.status_code == 423 and r.json()["error"]["code"] == "PROJECT_BUSY"


def test_raw_file_download_and_isolation(client: TestClient, app):
    a, b = project(client, "A"), project(client, "B")
    pdf = fx.pdf_two_pages()
    res = up(client, a, ("p.pdf", pdf))["results"][0]
    url = f"/api/v1/projects/{a}/sources/{res['document_id']}/revisions/{res['revision_id']}/raw"
    r = client.get(url)
    assert r.status_code == 200 and r.content == pdf and r.headers["content-type"] == "application/pdf"
    assert client.get(url.replace(a, b)).status_code == 404
