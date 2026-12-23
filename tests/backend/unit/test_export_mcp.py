"""원클릭 MCP 서버 내보내기: mcp_server.py · mcp.config.example.json · 도구 핸들러 · 비밀값 없음.

mcp SDK는 선택 의존성이라 기본 CI에는 설치되지 않는다. 핸들러 직접 호출과 누락 안내는 SDK 없이 검증하고,
실제 stdio 핸드셰이크는 `uv run --extra mcp`처럼 SDK가 있을 때만 실행한다(없으면 skip).
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import exports as xsvc
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.secret_patterns import forbidden_path, scan_line
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ExportRow

HAS_MCP = importlib.util.find_spec("mcp") is not None
BLOCK_MCP = r"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "mcp" or name.startswith("mcp."):
            raise ModuleNotFoundError("blocked: " + name)
        return None
sys.meta_path.insert(0, Block())
"""


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "내 데이터 폴더", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def ready(client: TestClient, app, spec: dict | None = None) -> tuple[str, str, dict]:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    spec = spec or plsvc.guided_template(embedder="hash")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"][:5]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    return pid, vid, spec


def _row(app, xid: str) -> ExportRow:
    with app.state.db.session() as s:
        x = s.get(ExportRow, xid)
        assert x is not None
        s.expunge(x)
        return x


def build_export(client: TestClient, app) -> tuple[str, str, ExportRow, Path]:
    pid, _vid, _spec = ready(client, app)
    response = client.post(f"/api/v1/projects/{pid}/exports", json={"name": "사내 규정 RAG", "verify": False})
    assert response.is_success, response.text
    drain(app)
    xid = response.json()["data"]["export_id"]
    x = _row(app, xid)
    assert x.status == "built", x.verification
    return pid, xid, x, xsvc.package_dir(app.state.files, x)


def run_in_package(root: Path, code: str, *args: str) -> dict[str, Any]:
    out = subprocess.run(
        [sys.executable, "-c", code, str(root), *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def walk_keys(obj: Any) -> list[str]:
    if isinstance(obj, dict):
        keys = [str(k) for k in obj]
        for v in obj.values():
            keys += walk_keys(v)
        return keys
    if isinstance(obj, list):
        return [k for v in obj for k in walk_keys(v)]
    return []


def test_export_bundle_contains_mcp_server_config_and_readme_snippets(client: TestClient, app):
    pid, xid, x, root = build_export(client, app)

    preview = client.post(f"/api/v1/projects/{pid}/exports:preview", json={}).json()["data"]
    assert {"mcp_server.py", "mcp.config.example.json", "requirements-mcp.txt"} <= set(preview["files"])
    assert any(c["key"] == "mcp" and c["status"] == "ok" for c in preview["checks"])

    m = x.manifest
    assert m is not None
    assert m["mcp"] == {
        "server": "mcp_server.py",
        "config_example": "mcp.config.example.json",
        "requirements": "requirements-mcp.txt",
        "transport": "stdio",
        "tools": ["search_knowledge", "answer_question", "package_info"],
        "optional_dependency": "mcp>=1.30,<3",
        "network_egress": "none_by_default",
    }
    for rel in ("mcp_server.py", "mcp.config.example.json", "requirements-mcp.txt"):
        assert rel in m["files"]
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == m["files"][rel]
    assert ast.parse((root / "mcp_server.py").read_text(encoding="utf-8"))  # 유효한 Python 문법
    assert (root / "requirements-mcp.txt").read_text(encoding="utf-8") == "mcp>=1.30,<3\n"
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.optional-dependencies]" in pyproject and 'mcp = ["mcp>=1.30,<3"]' in pyproject

    config = json.loads((root / "mcp.config.example.json").read_text(encoding="utf-8"))
    servers = config["mcpServers"]
    entry = servers["rag-studio-사내-규정-RAG"]
    assert entry["command"] == "uv"
    assert entry["args"] == [
        "run",
        "--with",
        "mcp",
        "--directory",
        "/ABSOLUTE/PATH/TO/사내-규정-RAG",
        "python",
        "mcp_server.py",
    ]
    assert not [k for k in walk_keys(config) if any(w in k.lower() for w in ("key", "token", "secret", "password"))]

    readme = (root / "README.md").read_text(encoding="utf-8")
    for needle in (
        "## MCP 서버로 쓰기",
        "uv run --with mcp python mcp_server.py",
        "python -m pip install -r requirements-mcp.txt",
        "mcp.config.example.json",
        "Claude Code",
        "Cursor",
        "### EN — MCP server",
    ):
        assert needle in readme, needle

    # 비밀값·금지 파일 0, 원문(색인만 정책) 0, 인용용 문자 좌표 메타 존재
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        assert not forbidden_path(rel), rel
        data = p.read_bytes()
        if b"\0" in data[:4096]:
            continue
        for i, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            assert scan_line(line) == [], f"{rel}:{i}"
    corpus = json.loads((root / "index" / "corpus.json").read_text(encoding="utf-8"))
    assert corpus and all(c["text"] == "" for c in corpus)
    assert all(
        isinstance(c["meta"]["char_start"], int) and c["meta"]["char_end"] > c["meta"]["char_start"] for c in corpus
    )

    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/projects/{pid}/exports/{xid}/download").content))
    names = z.namelist()
    assert "사내-규정-RAG/mcp_server.py" in names and "사내-규정-RAG/mcp.config.example.json" in names


def test_mcp_tool_handlers_direct_without_mcp_sdk(client: TestClient, app):
    _pid, _xid, x, root = build_export(client, app)
    manifest = x.manifest
    assert manifest is not None
    corpus = json.loads((root / "index" / "corpus.json").read_text(encoding="utf-8"))
    fixture = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"][0]

    code = (
        BLOCK_MCP
        + r"""
import json
import rag_studio, mcp_server
assert rag_studio.__file__.startswith(sys.argv[1]), rag_studio.__file__
assert "mcp" not in sys.modules, "mcp must stay an optional import"
q = sys.argv[2]
out = {
    "info": mcp_server.package_info(),
    "search": mcp_server.search_knowledge(q, top_k=3),
    "empty": mcp_server.search_knowledge("   "),
    "answer": mcp_server.answer_question(q),
    "clamped": mcp_server.search_knowledge(q, top_k=0)["top_k"],
}
print(json.dumps(out, ensure_ascii=False))
"""
    )
    got = run_in_package(root, code, fixture["question"])
    info = got["info"]
    assert info["name"] == "사내-규정-RAG" and info["format"] == "rag-studio-export/1"
    assert info["config_hash"] == manifest["spec"]["config_hash"]
    assert info["manifest_sha256"] == hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()
    assert info["version_seq"] == manifest["spec"]["version_seq"]
    assert info["retrieval_mode"] == "hybrid" and any(str(e["model_id"]).startswith("hash") for e in info["embedders"])
    assert info["document_count"] == len({c["meta"]["document_id"] for c in corpus})
    assert info["chunk_count"] == len(corpus)
    assert info["answer_capability"] == "none" and info["data_policy"] == "index_only"
    assert info["mcp_tools"] == ["search_knowledge", "answer_question", "package_info"]
    assert info["transport"] == "stdio" and info["read_only"] is True and info["network_egress"] == "none_by_default"
    dumped = json.dumps(info, ensure_ascii=False)
    assert str(root) not in dumped and not any(w in dumped.lower() for w in ("api_key", "secret", "password"))

    search = got["search"]
    assert search["query"] == fixture["question"] and search["top_k"] == 3 and search["count"] <= 3
    assert [r["rank"] for r in search["results"]] == list(range(1, search["count"] + 1))
    assert search["results"][0]["chunk_id"] == fixture["ranking"][0]
    for item in search["results"]:
        assert "text" not in item  # 색인만: 청크 글 없음
        c = item["citation"]
        assert c["chunk_id"] == item["chunk_id"] and c["document_id"] and c["revision_id"]
        assert isinstance(c["char_start"], int) and isinstance(c["char_end"], int) and c["char_end"] > c["char_start"]
        assert c["page"] is None or isinstance(c["page"], int)
    assert got["empty"]["count"] == 0 and got["empty"]["error"]["code"] == "EMPTY_QUERY"
    assert got["clamped"] == 1

    answer = got["answer"]
    assert set(answer) >= {"answer", "citations", "abstained"}
    assert answer["abstained"] is True and answer["answer"] is None and answer["citations"] == []
    assert answer["abstain_code"] == "NO_GROUNDED_TEXT" and answer["answer_capability"] == "none"


def test_mcp_answer_question_extractive_citations_and_abstain(client: TestClient, app):
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"deduplicate": True}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    pid, _vid, _ = ready(client, app, spec)
    body = {"name": "답변 포함 RAG", "data_policy": "include_text", "confirm_include_text": True, "verify": False}
    response = client.post(f"/api/v1/projects/{pid}/exports", json=body)
    assert response.is_success, response.text
    drain(app)
    xid = response.json()["data"]["export_id"]
    x = _row(app, xid)
    xm = x.manifest
    assert x.status == "built" and xm is not None and xm["answer_capability"] == "extractive"
    root = xsvc.package_dir(app.state.files, x)
    fixtures = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]
    fx = next(f for f in fixtures if "answer_result" in f and f["answer_result"]["answer_status"] == "answered")

    code = (
        BLOCK_MCP
        + r"""
import json
import rag_studio, mcp_server
assert rag_studio.__file__.startswith(sys.argv[1]), rag_studio.__file__
q = sys.argv[2]
out = {
    "answer": mcp_server.answer_question(q),
    "search": mcp_server.search_knowledge(q, top_k=2),
    "irrelevant": mcp_server.answer_question("블루베리우주선"),
    "empty": mcp_server.answer_question(""),
    "info": mcp_server.package_info(),
}
print(json.dumps(out, ensure_ascii=False))
"""
    )
    got = run_in_package(root, code, fx["question"])
    answer = got["answer"]
    expected = fx["answer_result"]
    assert answer["abstained"] is False and answer["answer"] == expected["answer"]
    assert [c["chunk_id"] for c in answer["citations"]] == expected["citations"]
    for c in answer["citations"]:
        assert c["document_id"] and c["revision_id"]
        assert isinstance(c["char_start"], int) and isinstance(c["char_end"], int) and c["char_end"] > c["char_start"]
    assert answer["answer_status"] == "answered" and answer["reason"] is None

    search = got["search"]
    assert 1 <= search["count"] <= 2 and search["results"][0]["chunk_id"] == fx["ranking"][0]
    assert search["results"][0]["citation"]["char_end"] > search["results"][0]["citation"]["char_start"]
    assert all(item.get("text") for item in search["results"])

    for key in ("irrelevant", "empty"):
        abstained = got[key]
        assert abstained["abstained"] is True and abstained["answer"] is None and abstained["citations"] == []
        assert abstained["abstain_code"]
    info = got["info"]
    assert info["data_policy"] == "include_text" and info["answer_capability"] == "extractive"
    assert info["document_count"] >= 1 and info["chunk_count"] >= 1


def test_mcp_server_without_sdk_exits_with_install_hint(client: TestClient, app):
    _pid, _xid, _x, root = build_export(client, app)
    code = (
        BLOCK_MCP
        + r"""
import sys
import mcp_server
rc = mcp_server.main()
print("RC=" + str(rc))
"""
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(root)],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "RC=1"
    assert "uv run --with mcp python mcp_server.py" in out.stderr
    assert "requirements-mcp.txt" in out.stderr


@pytest.mark.skipif(
    not HAS_MCP, reason="optional dependency `mcp` is not installed (run: uv run --extra mcp pytest ...)"
)
def test_mcp_stdio_handshake_with_official_sdk(client: TestClient, app):
    _pid, _xid, _x, root = build_export(client, app)
    fixture = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"][0]
    code = r"""
import asyncio, json, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

async def run():
    params = StdioServerParameters(command=sys.executable, args=["mcp_server.py"], cwd=sys.argv[1])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            info = await session.call_tool("package_info", {})
            search = await session.call_tool("search_knowledge", {"query": sys.argv[2], "top_k": 2})
            answer = await session.call_tool("answer_question", {"query": sys.argv[2]})
            def payload(res):
                return json.loads([c.text for c in res.content if getattr(c, "type", "") == "text"][0])
            print(json.dumps({
                "names": names,
                "info": payload(info),
                "search": payload(search),
                "answer": payload(answer),
            }, ensure_ascii=False))

asyncio.run(run())
"""
    out = subprocess.run(
        [sys.executable, "-c", code, str(root), fixture["question"]],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["names"] == ["answer_question", "package_info", "search_knowledge"]
    assert got["info"]["read_only"] is True and got["info"]["chunk_count"] >= 1
    assert got["search"]["results"][0]["chunk_id"] == fixture["ranking"][0]
    assert got["answer"]["abstained"] is True and got["answer"]["citations"] == []
