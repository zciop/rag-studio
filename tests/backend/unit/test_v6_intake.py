"""v6 I-01 수집 시험(`test_i01`의 7개 경우)을 v5 제품 수집 경로에서 다시 확인한다.

- 시험용 PDF는 reportlab(개발 의존성)으로 만든다. 제품의 PDF 읽기는 pypdf·pdfplumber이며 reportlab을 쓰지 않는다.
  fpdf2로 만든 PDF만 보던 기존 시험(`test_sources_jobs.py`)과 다른 생성기의 PDF도 읽는지 본다.
- v6 시제품은 글자 없는 PDF를 올릴 때 거절(ValueError)했지만, v5 계약은 파일을 받고 `needs_ocr`로 표시한다.
  v5 계약을 따른다(원문 보존, 사용자가 OCR을 고를 수 있게).
- 외부 호출 0.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from reportlab.pdfgen import canvas

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.application import sources as _sources  # noqa: F401 — ingest 핸들러 등록
from rag_studio.settings import Settings


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def project(client: TestClient, name: str = "project") -> str:
    return client.post("/api/v1/projects", json={"name": name}).json()["data"]["id"]


def upload(client: TestClient, app, pid: str, name: str, data: bytes) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", (name, data))])
    assert r.status_code == 201, r.text
    drain(app)
    return r.json()["data"]["results"][0]


def text_of(client: TestClient, pid: str, doc: dict) -> str:
    rev = doc["current_revision"]["id"]
    r = client.get(f"/api/v1/projects/{pid}/sources/{doc['id']}/revisions/{rev}/text")
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    return body["text"] if isinstance(body, dict) else body


def reportlab_pdf(*pages: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for line in pages:
        c.drawString(30, 700, line)
        c.showPage()
    c.save()
    return buf.getvalue()


def docs(client: TestClient, pid: str) -> dict[str, dict]:
    return {d["name"]: d for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}


def answer(client: TestClient, app, pid: str, question: str) -> dict:
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    r = client.post(f"/api/v1/projects/{pid}/query", json={"question": question, "mode": "answer"})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_i01_projects(client: TestClient):
    pid = project(client)
    assert any(p["id"] == pid and p["name"] == "project" for p in client.get("/api/v1/projects").json()["data"])


def test_i01_text_upload_is_parsed_and_answerable(client: TestClient, app):
    pid = project(client)
    assert upload(client, app, pid, "a.txt", "회사 연차는 1년에 15일이다.".encode())["status"] == "accepted"
    d = docs(client, pid)["a.txt"]
    assert d["status"] == "parsed" and "15일" in text_of(client, pid, d)
    out = answer(client, app, pid, "회사 연차는 1년에 며칠인가요?")
    assert "15" in (out["run"].get("answer") or ""), out["run"]


def test_i01_missing_fact_is_held(client: TestClient, app):
    pid = project(client)
    upload(client, app, pid, "a.txt", b"Seoul is a city in Korea.")
    run = answer(client, app, pid, "What is the population of Seoul?")["run"]
    assert run.get("abstained") is True or run.get("answer_status") == "abstained", run


def test_i01_reportlab_pdf_text_and_page_are_kept(client: TestClient, app):
    pid = project(client)
    upload(client, app, pid, "a.pdf", reportlab_pdf("Sample evidence", "Second page evidence"))
    d = docs(client, pid)["a.pdf"]
    assert d["status"] == "parsed"
    assert d["current_revision"]["page_count"] == 2
    text = text_of(client, pid, d)
    assert "Sample evidence" in text and "Second page evidence" in text
    rev = d["current_revision"]["id"]
    blocks = client.get(f"/api/v1/projects/{pid}/sources/{d['id']}/revisions/{rev}/blocks").json()["data"]
    rows = blocks["blocks"] if isinstance(blocks, dict) else blocks
    pages = {b.get("page") for b in rows if "evidence" in (b.get("text") or "")}
    assert pages == {1, 2}  # 근거 위치는 원문 쪽 번호로 남는다


def test_i01_blank_pdf_needs_ocr_not_silently_empty(client: TestClient, app):
    pid = project(client)
    buf = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.write(buf)
    upload(client, app, pid, "a.pdf", buf.getvalue())
    d = docs(client, pid)["a.pdf"]
    assert d["status"] == "needs_ocr"
    assert d["current_revision"]["parse_error"]["code"] == "OCR_NEEDED"


def test_i01_unsupported_file_is_rejected(client: TestClient):
    pid = project(client)
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("a.exe", b"MZ"))])
    assert r.status_code == 201
    res = r.json()["data"]["results"][0]
    assert res["status"] == "rejected" and res["error"]["code"] == "FILE_UNSUPPORTED"


def test_i01_missing_project_is_404(client: TestClient):
    assert client.get("/api/v1/projects/prj_missing/sources").status_code == 404
