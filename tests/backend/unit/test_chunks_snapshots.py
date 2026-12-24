"""STEP 03b: 청킹(역추적·크기·쪽 경계·재현), 유사도, 품질 이슈, 스냅샷(해시 재현·불변·제외), OCR 미설치."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.adapters import docling_parser
from rag_studio.adapters.parsers import parse
from rag_studio.app import create_app
from rag_studio.application import jobs, similarity
from rag_studio.runtime.chunking import BlockSpan, ChunkConfig, chunk
from rag_studio.settings import Settings
from rag_studio.storage.models_data import DocumentRevision
from tests.backend import fixtures_gen as fx

LONG = ("직원은 매년 15일의 연차 유급휴가를 받는다. " * 40).strip()


def spans_of(res) -> list[BlockSpan]:
    return [BlockSpan(b.char_start, b.char_end, b.page, b.kind) for b in res.blocks]


# ---------------------------------------------------------------- 청킹


@pytest.mark.parametrize("method", ["paragraph", "fixed", "structure"])
def test_chunks_roundtrip_and_size(method: str):
    md = ("# 휴가\n" + "\n\n".join(f"제{i}조 {LONG[: 50 + i * 37]}" for i in range(12))).encode()
    res = parse("md", md)
    cfg = ChunkConfig(method=method, max_chars=300, overlap_chars=40)  # type: ignore[arg-type]
    cs = chunk(res.text, spans_of(res), cfg)
    assert cs
    for c in cs:
        assert res.text[c.char_start : c.char_end] == c.text  # 역추적
        assert 0 < len(c.text) <= 300
        assert c.text.strip() == c.text
    covered = set()
    for c in cs:
        covered.update(range(c.char_start, c.char_end))
    for b in res.blocks:  # 모든 블록 글자가 어느 청크엔가 들어간다(빈틈 없음)
        assert set(range(b.char_start, b.char_end)) <= covered or not b.text.strip()


def test_long_block_split_with_overlap_and_sentence_boundary():
    res = parse("txt", LONG.encode())
    cs = chunk(res.text, spans_of(res), ChunkConfig(max_chars=200, overlap_chars=50))
    assert len(cs) > 3
    assert all(c.text.endswith(".") for c in cs[:-1])  # 문장 경계에서 끊김
    for a, b in zip(cs, cs[1:], strict=False):
        assert b.char_start < a.char_end  # overlap


def test_chunks_respect_pages():
    res = parse("pdf", fx.pdf_two_pages())
    cs = chunk(res.text, spans_of(res), ChunkConfig(max_chars=2000))
    assert [c.page for c in cs] == [1, 2]


def test_chunking_deterministic_and_config_hash():
    res = parse("txt", LONG.encode())
    a = chunk(res.text, spans_of(res), ChunkConfig(max_chars=200))
    b = chunk(res.text, spans_of(res), ChunkConfig(max_chars=200))
    assert [c.content_hash for c in a] == [c.content_hash for c in b]
    assert ChunkConfig(max_chars=200).hash() == ChunkConfig(max_chars=200).hash() != ChunkConfig(max_chars=300).hash()
    with pytest.raises(ValueError):
        ChunkConfig(max_chars=100, overlap_chars=60)


# ---------------------------------------------------------------- 유사도


def test_similarity_scores():
    a = (
        "직원은 매년 15일의 연차 유급휴가를 받는다. 3년 이상 근속하면 2년마다 1일을 더한다. 신청은 하루 전까지 한다. "
        "반차는 당일 오전 10시까지 신청할 수 있다. 사용하지 못한 연차는 다음 해 1월 급여에 수당으로 지급한다. "
        "10년 근속 시 1회 10일의 안식 휴가를 받는다."
    )
    near = a.replace("하루 전까지", "1일 전까지")
    other = "출장비는 숙박비와 교통비를 실비로 정산하며 영수증을 제출해야 한다. 일비는 2만 원이다."
    assert similarity.text_hash(a + "  \n") == similarity.text_hash(a)
    assert similarity.estimate_jaccard(similarity.minhash(a), similarity.minhash(a)) == 1.0
    assert similarity.estimate_jaccard(similarity.minhash(a), similarity.minhash(near)) >= 0.8
    assert similarity.estimate_jaccard(similarity.minhash(a), similarity.minhash(other)) < 0.3


# ---------------------------------------------------------------- API (품질 이슈·스냅샷)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def setup_project(client: TestClient, app, *files: tuple[str, bytes]) -> str:
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files])
    jobs.run_pending(app.state.db, app.state.files)
    return pid


def snapshot(client: TestClient, app, pid: str, **body) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/snapshots", json=body)
    assert r.status_code == 202, r.text
    jid = r.json()["data"]["job_id"]
    jobs.run_pending(app.state.db, app.state.files)
    j = client.get(f"/api/v1/jobs/{jid}").json()["data"]
    assert j["status"] == "succeeded", j
    return client.get(f"/api/v1/projects/{pid}/snapshots").json()["data"][0]


def test_quality_issues_and_resolution(client: TestClient, app):
    base = ("휴가 규정. 직원은 매년 15일의 연차 유급휴가를 받는다. 신청은 하루 전까지 한다. " * 5).encode()
    pid = setup_project(
        client,
        app,
        ("a.txt", base),
        ("a_copy.txt", base + b"\n\n"),
        ("scan.pdf", fx.pdf_scanned()),
        ("broken.pdf", fx.pdf_corrupt()),
    )
    issues = client.get(f"/api/v1/projects/{pid}/quality-issues").json()["data"]
    kinds = {(i["document_name"], i["kind"]) for i in issues}
    assert ("a_copy.txt", "duplicate_text") in kinds
    assert ("scan.pdf", "ocr_needed") in kinds and ("broken.pdf", "parse_error") in kinds
    dup = next(i for i in issues if i["kind"] == "duplicate_text")
    assert (
        client.post(
            f"/api/v1/projects/{pid}/quality-issues/{dup['id']}:resolve", json={"resolution": "nope"}
        ).status_code
        == 422
    )
    ocr = next(i for i in issues if i["kind"] == "ocr_needed")
    assert (
        client.post(
            f"/api/v1/projects/{pid}/quality-issues/{ocr['id']}:resolve", json={"resolution": "link"}
        ).status_code
        == 422
    )
    r = client.post(f"/api/v1/projects/{pid}/quality-issues/{dup['id']}:resolve", json={"resolution": "keep_separate"})
    assert r.json()["data"]["resolution"] == "keep_separate"
    left = client.get(f"/api/v1/projects/{pid}/quality-issues").json()["data"]
    assert dup["id"] not in {i["id"] for i in left}
    assert len(client.get(f"/api/v1/projects/{pid}/quality-issues", params={"status": "resolved"}).json()["data"]) == 1


def test_versions_of_same_document_not_flagged(client: TestClient, app):
    base = ("휴가 규정. 직원은 매년 15일의 연차 유급휴가를 받는다. " * 6).encode()
    pid = setup_project(client, app, ("휴가.txt", base))
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("휴가.txt", base + "개정 조항 추가.".encode()))])
    jobs.run_pending(app.state.db, app.state.files)
    assert client.get(f"/api/v1/projects/{pid}/quality-issues").json()["data"] == []


def test_snapshot_reproducible_immutable_and_excluded(client: TestClient, app):
    pid = setup_project(
        client,
        app,
        ("규정.md", "# 휴가\n연차는 15일.\n\n## 이월\n이월하지 않는다.".encode()),
        ("p.pdf", fx.pdf_two_pages()),
        ("broken.pdf", fx.pdf_corrupt()),
    )
    s1 = snapshot(client, app, pid, chunk_config={"max_chars": 400})
    assert s1["seq"] == 1 and s1["chunk_count"] >= 3
    assert [e["reason"] for e in s1["excluded"]] == ["PARSE_ERROR"]
    s2 = snapshot(client, app, pid, chunk_config={"max_chars": 400})
    assert s2["seq"] == 2 and s2["id"] != s1["id"] and s2["content_hash"] == s1["content_hash"]  # 재현성
    s3 = snapshot(client, app, pid, chunk_config={"max_chars": 120})
    assert s3["content_hash"] != s1["content_hash"]
    assert s1["provenance_hash"] == s2["provenance_hash"]
    assert s1["provenance_hash"] != s3["provenance_hash"]

    before = client.get(f"/api/v1/projects/{pid}/chunks", params={"snapshot_id": s1["id"]}).json()["data"]
    assert before["total"] == s1["chunk_count"]
    # 원문 수정(같은 이름 새 리비전) 후에도 스냅샷 1의 청크는 그대로
    client.post(
        f"/api/v1/projects/{pid}/sources", files=[("files", ("규정.md", "# 휴가\n연차는 20일로 바뀜.".encode()))]
    )
    jobs.run_pending(app.state.db, app.state.files)
    after = client.get(f"/api/v1/projects/{pid}/chunks", params={"snapshot_id": s1["id"]}).json()["data"]
    assert after == before
    assert (
        client.get(f"/api/v1/projects/{pid}/snapshots/{s1['id']}").json()["data"]["content_hash"] == s1["content_hash"]
    )
    for c in before["items"]:  # 청크 locator로 원문을 다시 꺼낼 수 있다
        loc = c["locator"]
        t = client.get(
            f"/api/v1/projects/{pid}/sources/{loc['document_id']}/revisions/{loc['revision_id']}/text",
            params={"start": loc["char_start"], "end": loc["char_end"]},
        ).json()["data"]["text"]
        assert t == c["text"]
    pdf_rev = next(c["revision_id"] for c in before["items"] if c["page"] == 2)
    only = client.get(f"/api/v1/projects/{pid}/chunks", params={"snapshot_id": s1["id"], "revision_id": pdf_rev}).json()
    assert only["data"]["total"] == len(only["data"]["items"]) >= 2  # 스냅샷 + 리비전 필터가 함께 적용된다
    assert {c["revision_id"] for c in only["data"]["items"]} == {pdf_rev}
    page2 = client.get(f"/api/v1/projects/{pid}/chunks", params={"revision_id": pdf_rev, "page": 2}).json()["data"]
    assert page2["total"] >= 1 and all(c["page"] == 2 for c in page2["items"])


def test_snapshot_errors(client: TestClient, app):
    pid = client.post("/api/v1/projects", json={"name": "E"}).json()["data"]["id"]
    assert client.post(f"/api/v1/projects/{pid}/snapshots", json={}).json()["error"]["code"] == "SNAPSHOT_EMPTY"
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("a.txt", b"hello world text"))])
    r = client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SNAPSHOT_NOT_READY"
    assert client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 10}}).status_code == 422
    other = client.post("/api/v1/projects", json={"name": "O"}).json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    s = snapshot(client, app, pid)
    assert client.get(f"/api/v1/projects/{other}/snapshots/{s['id']}").status_code == 404
    assert client.get(f"/api/v1/projects/{other}/chunks", params={"snapshot_id": s["id"]}).status_code == 404


@pytest.mark.skipif(docling_parser.available(), reason="Docling이 설치된 환경에서는 실제 OCR을 탄다")
def test_ocr_reparse_without_docling_reports_not_installed(client: TestClient, app):
    pid = setup_project(client, app, ("scan.pdf", fx.pdf_scanned()))
    doc = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    assert doc["status"] == "needs_ocr"
    jid = client.post(f"/api/v1/projects/{pid}/sources/{doc['id']}:reparse", json={"ocr": True}).json()["data"][
        "job_id"
    ]
    jobs.run_pending(app.state.db, app.state.files)
    d = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    assert d["status"] == "error" and d["current_revision"]["parse_error"]["code"] == "OCR_NOT_INSTALLED"
    assert "uv sync --extra ocr" in d["current_revision"]["parse_error"]["message"]
    assert client.get(f"/api/v1/jobs/{jid}").json()["data"]["status"] == "failed"


def test_reading_pdf_by_layout_and_by_ocr_replace_each_other(client: TestClient, app):
    pid = setup_project(client, app, ("p.pdf", fx.pdf_two_pages()))
    doc = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]

    def options(body: dict) -> dict:
        assert client.post(f"/api/v1/projects/{pid}/sources/{doc['id']}:reparse", json=body).is_success
        jobs.run_pending(app.state.db, app.state.files)
        with app.state.db.session() as s:
            rows = s.scalars(select(DocumentRevision).where(DocumentRevision.document_id == doc["id"]))
            return dict(max(rows, key=lambda r: r.seq).parse_options or {})

    assert options({"ocr": True}).get("ocr") is True
    layout = options({"pdf_layout": True})
    assert layout.get("pdf_layout") is True and not layout.get("ocr") and not layout.get("ocr_profile")
    current = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]
    assert current["status"] == "parsed"
    ocr = options({"ocr": True})
    assert ocr.get("ocr") is True and not ocr.get("pdf_layout")
    with app.state.db.session() as s:
        for row in s.scalars(select(DocumentRevision).where(DocumentRevision.document_id == doc["id"])):
            row.parse_options = {"ocr_profile": "nemotron-3-nano-omni", "provider_id": "nebius", "pages": [1]}
        s.commit()
    assert options({"pdf_layout": False, "ocr": False}) == {"pdf_layout": False, "ocr": False}


def test_snapshot_provenance_detects_changed_page_without_text_change(client: TestClient, app):
    pid = setup_project(client, app, ("p.pdf", fx.pdf_two_pages()))
    before = snapshot(client, app, pid)
    assert len(before["provenance_hash"]) == 64
    rid = before["revision_ids"][0]
    key = f"parsed/{rid}/blocks.json"
    files = app.state.files
    blocks = json.loads(files.get(pid, key))
    blocks[0]["page"] = 99
    blocks[0]["locator"]["page"] = 99
    files.put(pid, key, json.dumps(blocks, ensure_ascii=False).encode())
    response = client.post(f"/api/v1/projects/{pid}:backup")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ARCHIVE_CONTENT"


def test_structure_separates_sections_and_records():
    result = parse("md", "# 현행 규정\n신고 조건 A.\n\n# 폐기 규정\n신고 조건 B.".encode())
    old = chunk(result.text, spans_of(result), ChunkConfig(max_chars=800))
    new = chunk(result.text, spans_of(result), ChunkConfig(method="structure", max_chars=800))
    assert len(old) == 1
    assert [c.text for c in new] == ["현행 규정\n\n신고 조건 A.", "폐기 규정\n\n신고 조건 B."]
    table = parse("csv", b"code,limit\nA,10\nB,20\n")
    rows = chunk(table.text, spans_of(table), ChunkConfig(method="structure"))
    assert [c.text for c in rows] == ["code: A | limit: 10", "code: B | limit: 20"]
    assert all(table.text[c.char_start : c.char_end] == c.text for c in rows)


def test_structure_snapshot_does_not_change_baseline(client: TestClient, app):
    pid = setup_project(client, app, ("rules.md", b"# A\nRule one.\n\n# B\nRule two."))
    old = snapshot(client, app, pid)
    new = snapshot(client, app, pid, chunk_config={"method": "structure"})
    assert old["chunk_count"] == 1 and new["chunk_count"] == 2
    assert old["chunk_config_hash"] != new["chunk_config_hash"]
    assert old["revision_ids"] == new["revision_ids"]
    assert (
        client.get(f"/api/v1/projects/{pid}/snapshots/{old['id']}").json()["data"]["content_hash"]
        == old["content_hash"]
    )
