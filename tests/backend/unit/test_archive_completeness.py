"""백업·복구 완전성: 지원하는 모든 원문 형식과 색인·관계 산출물이 왕복한다(P0-01)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
from sqlalchemy import select

from rag_studio.adapters.parsers import KINDS
from rag_studio.app import create_app
from rag_studio.application import jobs, pipelines, project_archive, semantic_graphs
from rag_studio.runtime import semantic_graph
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Chunk, DocumentRevision, Snapshot


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def data(response):
    assert response.is_success, response.text
    return response.json()["data"]


def drain(app):
    jobs.run_pending(app.state.db, app.state.files)


def workbook() -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "단가"
    sheet.append(["품목", "금액"])
    sheet.append(["숙박", 120000])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(out, format="PNG")
    return out.getvalue()


def upload(client: TestClient, pid: str, *files: tuple[str, bytes]) -> None:
    data(client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files]))


def roundtrip(client: TestClient, pid: str) -> str:
    raw = client.post(f"/api/v1/projects/{pid}:export-project")
    assert raw.is_success, raw.text
    return data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw.content)}))["project_id"]


def test_every_supported_source_kind_is_archivable():
    for kind in KINDS:
        assert project_archive.SAFE_FILE.fullmatch(f"sources/doc_1/rev_1.{kind}"), kind


def test_excel_and_image_sources_survive_roundtrip(client: TestClient, app):
    pid = data(client.post("/api/v1/projects", json={"name": "엑셀"}))["id"]
    upload(client, pid, ("단가표.xlsx", workbook()), ("도면.png", picture()))
    drain(app)
    new = roundtrip(client, pid)
    with app.state.db.session() as s:

        def sources(p: str):
            rows = s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == p))
            return sorted((r.kind, r.sha256, app.state.files.get(p, r.storage_key.split("/", 2)[2])) for r in rows)

        assert [k for k, _, _ in sources(pid)] == ["png", "xlsx"]
        assert sources(new) == sources(pid)


def graph_spec(snapshot_id: str) -> dict:
    spec = pipelines.guided_template("hash")
    spec["nodes"][0]["params"]["snapshot_id"] = snapshot_id
    spec["nodes"] += [
        {"id": "g", "type": "index.graph", "params": {"metadata_titles": True}},
        {"id": "gr", "type": "retrieve.graph_indexed", "params": {}},
    ]
    spec["edges"] += [["src", "g"], ["q", "gr"], ["bm25_idx", "gr"], ["g", "gr"], ["gr", "fuse"]]
    spec["lanes"]["offline"].append("g")
    spec["lanes"]["online"].insert(3, "gr")
    return spec


def test_graph_index_and_reviewed_relations_survive_roundtrip(client: TestClient, app):
    pid = data(client.post("/api/v1/projects", json={"name": "관계"}))["id"]
    upload(
        client,
        pid,
        ("Orchid.md", b"# Orchid expedition\n\nSee also: Ada Lovelace"),
        ("Ada.md", b"# Ada Lovelace\n\nAda Lovelace worked with Charles Babbage."),
    )
    drain(app)
    base = f"/api/v1/projects/{pid}"
    data(client.post(base + "/snapshots", json={}))
    drain(app)
    sid = data(client.get(base + "/snapshots"))[0]["id"]
    data(client.put(base + "/pipelines/default/draft", json=graph_spec(sid)))
    data(client.post(base + "/indexes", json={}))
    drain(app)
    question = {"question": "Orchid expedition"}
    before = data(client.post(base + "/pipelines/default:dry-run", json=question))
    assert before["status"] == "ok", before

    # 사람이 검토한 의미 관계(모델 실행 없이 원문에서 만든 관계 한 건)
    with app.state.db.session() as s:
        snap = s.get(Snapshot, sid)
        chunk = next(c for c in s.scalars(select(Chunk).where(Chunk.project_id == pid)) if "Babbage" in c.text)
        row = {
            "subject": "Ada Lovelace",
            "relation": next(iter(semantic_graph.RELATIONS)),
            "object": "Charles Babbage",
            "quote": "Ada Lovelace worked with Charles Babbage.",
        }
        fields = ("id", "document_id", "revision_id", "page", "char_start", "text")
        (edge,) = semantic_graph.validate_edges([row], {k: getattr(chunk, k) for k in fields})
        edge |= {"status": "reviewed", "id": semantic_graph.edge_id(edge)}
        graph = {
            "status": "ready",
            "model_digest": "fixture",
            "snapshot_id": sid,
            "snapshot_hash": snap.content_hash,
            "chunk_ids": [chunk.id],
            "edges": [edge],
        }
        app.state.files.put(pid, f"semantic-graphs/{sid}.json", json.dumps(graph).encode())

    new = roundtrip(client, pid)
    after = data(client.post(f"/api/v1/projects/{new}/pipelines/default:dry-run", json=question))
    ranks = [[[(c["rank"], c["text"]) for c in st["candidates"]] for st in r["stages"]] for r in (before, after)]
    assert ranks[0] == ranks[1]
    with app.state.db.session() as s:
        snap = s.scalars(select(Snapshot).where(Snapshot.project_id == new)).one()
        restored = semantic_graphs.read(s, app.state.files, new, snap.id)  # 원문·식별자 검증을 함께 통과해야 한다
        assert [(e["quote"], e["status"]) for e in restored["edges"]] == [(row["quote"], "reviewed")]
        assert restored["chunk_ids"] != graph["chunk_ids"]


def test_archive_manifest_names_files_left_out(client: TestClient, app):
    pid = data(client.post("/api/v1/projects", json={"name": "캐시"}))["id"]
    app.state.files.put(pid, "cache/search-v1.json", b"{}")
    raw = client.post(f"/api/v1/projects/{pid}:export-project").content
    manifest, _, files = project_archive.read(raw)
    assert manifest["skipped"] == ["cache/search-v1.json"]
    assert "cache/search-v1.json" not in files
