"""내보낸 패키지의 파이썬 SDK와 명령줄(rag.py): Studio·HTTP·MCP와 같은 결과를 내고 Studio 없이 돈다."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import export_verify, jobs
from rag_studio.application import exports as xsvc
from rag_studio.application import pipelines as plsvc
from rag_studio.runtime import answer_policy, artifacts
from rag_studio.runtime.dense import OnnxE5Embedder, VectorIndex, hub_file
from rag_studio.runtime.engine import Artifacts
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ExportRow

from .test_export_mcp import BLOCK_MCP, ready, run_in_package


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "내 데이터 폴더", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def package(client: TestClient, app, *, text: bool, spec: dict[str, Any] | None = None) -> Path:
    pid, _vid, _spec = ready(client, app, spec)
    body: dict[str, Any] = {"name": "독립 실행", "verify": False}
    if text:
        body |= {"data_policy": "include_text", "confirm_include_text": True}
    out = client.post(f"/api/v1/projects/{pid}/exports", json=body)
    assert out.is_success, out.text
    jobs.run_pending(app.state.db, app.state.files)
    with app.state.db.session() as s:
        x = s.get(ExportRow, out.json()["data"]["export_id"])
        assert x is not None and x.status == "built", x and x.verification
        return xsvc.package_dir(app.state.files, x)


def cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = export_verify._clean_env()
    env.pop("PYTHONUTF8")  # Windows 기본 문자표에서도 한글이 깨지지 않아야 한다
    env.pop("PYTHONIOENCODING")
    return subprocess.run(
        [sys.executable, "rag.py", *args], cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=300
    )


def answer_spec() -> dict[str, Any]:
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"deduplicate": True}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    return spec


def test_every_entrance_gives_the_same_ranks_places_and_answers(client: TestClient, app):
    root = package(client, app, text=True, spec=answer_spec())
    rows = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]
    assert rows and all(len(r["evidence"]) == len(r["ranking"]) for r in rows)
    assert all(e["char_start"] is not None and e["document"] for r in rows for e in r["evidence"])
    code = (
        BLOCK_MCP
        + r"""
import json
from fastapi.testclient import TestClient
import mcp_server, server
from rag import Rag
http, rag, out = TestClient(server.app, base_url='http://127.0.0.1'), Rag(), []
for row in json.load(open("fixtures/expected.json", encoding="utf-8"))["questions"]:
    q, k = row["question"], len(row["ranking"])
    web = http.post("/query", json={"question": q}).json()["candidates"]
    said = http.post("/answer", json={"question": q, "include_citation_details": True}).json()
    sdk, tool = rag.search(q, top_k=k)["results"], mcp_server.search_knowledge(q, k)["results"]
    a, b = rag.answer(q), mcp_server.answer_question(q)
    keys = ("document_id", "document", "revision_id", "page", "char_start", "char_end")
    out.append([
        [c["chunk_id"] for c in web] == [c["chunk_id"] for c in sdk] == [c["chunk_id"] for c in tool] == row["ranking"],
        [{"chunk_id": c["chunk_id"], **{n: c["meta"].get(n) for n in keys}} for c in web] == row["evidence"],
        [c["citation"] for c in sdk] == [c["citation"] for c in tool] == row["evidence"],
        said["answer"] == a["answer"] == b["answer"] == row["answer_result"]["answer"],
        a["citations"] == b["citations"] == row["answer_citations"],
        a["abstained"] or said["citation_details"] == a["citations"],
    ])
print(json.dumps(out))
"""
    )
    assert run_in_package(root, code) == [[True] * 6] * len(rows)

    # 명령줄: 사람이 읽는 글과 JSON
    question = next(r["question"] for r in rows if r["answer_result"]["answer_status"] == "answered")
    found = cli(root, "search", question, "--top-k", "2", "--json")
    assert found.returncode == 0, found.stderr
    data = json.loads(found.stdout)
    assert data["contract"] == "rag-studio-package/1" and data["count"] == len(data["results"]) == 2
    said = cli(root, "answer", question)
    assert said.returncode == 0 and "[1]" in said.stdout and data["results"][0]["citation"]["document"]
    refused = cli(root, "answer", "블루베리우주선")
    assert refused.returncode == 0 and refused.stdout.startswith("답하지 않았어요")
    assert cli(root, "search", " ").returncode == cli(root, "answer", " ").returncode == 1

    # verify는 결과가 조금이라도 다르면 실패로 끝난다
    fine = cli(root, "verify", "--json")
    report = json.loads(fine.stdout)
    assert fine.returncode == 0 and report["ok"] and report["studio_free"] and report["differences"] == []
    n = len(rows)
    assert report["checked"] == {"ranking": n, "evidence": n, "answer": n, "citation": n}
    original = (root / "fixtures" / "expected.json").read_text(encoding="utf-8")
    for kind, change in (
        ("ranking", lambda r: r["ranking"].reverse()),
        ("evidence", lambda r: r["evidence"][0].update(char_start=-1)),
        ("answer", lambda r: r["answer_result"].update(answer="다른 답")),
        ("citation", lambda r: r["answer_citations"].append({"chunk_id": "x"})),
    ):
        broken = json.loads(original)
        change(broken["questions"][0])
        (root / "fixtures" / "expected.json").write_text(json.dumps(broken), encoding="utf-8")
        bad = cli(root, "verify", "--json")
        assert bad.returncode == 1 and {d["kind"] for d in json.loads(bad.stdout)["differences"]} == {kind}
    (root / "fixtures" / "expected.json").write_text('{"questions": []}', encoding="utf-8")
    assert cli(root, "verify").returncode == 1  # 비교한 것이 없으면 통과가 아니다
    (root / "fixtures" / "expected.json").write_text(original, encoding="utf-8")
    (root / "studio.db").write_bytes(b"")
    assert not json.loads(cli(root, "verify", "--json").stdout)["studio_free"]
    # 색인을 읽지 못하면 "답하지 않았어요"가 아니라 오류로 끝난다
    (root / "index" / "corpus.json").write_text("{", encoding="utf-8")
    broken_package = cli(root, "answer", question)
    assert broken_package.returncode == 1 and "PACKAGE_LOAD_FAILED" in broken_package.stderr
    assert cli(root, "verify").returncode == 1


def test_package_without_rag_py_is_not_reported_as_checked(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    root = package(client, app, text=False)
    (root / "rag.py").unlink()
    monkeypatch.setattr(export_verify, "integrity", lambda *_: "")
    monkeypatch.setattr(export_verify, "install", lambda *_: "")
    monkeypatch.setattr(export_verify, "serve_and_compare", lambda *_: ("", "", []))
    with app.state.db.session() as s:
        x = s.scalars(select(ExportRow)).one()
        out = export_verify.run_verification(app.state.files, x, lambda _v: None)
    assert {st["key"]: st["status"] for st in out["steps"]}["contract"] == "skipped"


def test_http_question_is_trimmed_like_studio(client: TestClient, app):
    root = package(client, app, text=False)
    code = r"""
import json, server
from fastapi.testclient import TestClient
asked = []
server.search = lambda question, history=None: asked.append([question, history]) or []
web = TestClient(server.app, base_url='http://127.0.0.1')
codes = [web.post("/query", json=body).status_code for body in (
    {"question": " 연차는? ", "history": ["앞 질문 "]}, {"question": "   "}, {"question": "x", "history": [" "]})]
print(json.dumps([asked, codes]))
"""
    assert run_in_package(root, code) == [[["연차는?", ["앞 질문"]]], [200, 422, 422]]


def test_cached_model_file_is_read_without_the_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    revision, name = "a" * 40, "onnx/model_quantized.onnx"
    folder = tmp_path / "models--Xenova--multilingual-e5-small" / "snapshots" / revision / "onnx"
    folder.mkdir(parents=True)
    (folder / "model_quantized.onnx").write_bytes(b"x")
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: pytest.fail("외부로 나가면 안 된다"))
    found = hub_file(OnnxE5Embedder.REPO, name, revision, str(tmp_path))
    assert Path(found).read_bytes() == b"x"


def test_package_uses_the_model_revision_that_built_the_index(monkeypatch: pytest.MonkeyPatch):
    asked: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(artifacts, "get_embedder", lambda name, **kw: asked.append((name, kw)))

    def index(model: str, revision: str) -> VectorIndex:
        return VectorIndex(model, revision, 1, [], np.zeros((0, 1), np.float32))

    art = Artifacts(offline_hash="")
    art.dense = {"a": index(OnnxE5Embedder.MODEL_ID, "a" * 40), "b": index("hash-bigram", "v1-256")}
    artifacts.package_embedder(art, "onnx.e5_small_q8")
    artifacts.package_embedder(art, "hash")
    assert asked == [("onnx.e5_small_q8", {"revision": "a" * 40}), ("hash", {})]


def test_index_only_package_searches_and_declines(client: TestClient, app):
    root = package(client, app, text=False)
    question = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"][0]["question"]
    data = json.loads(cli(root, "search", question, "--json").stdout)
    assert data["results"] and all("text" not in r and r["citation"]["char_end"] is not None for r in data["results"])
    said = json.loads(cli(root, "answer", question, "--json").stdout)
    assert said["abstained"] and said["abstain_code"] == "NO_GROUNDED_TEXT" and said["citations"] == []
    report = json.loads(cli(root, "verify", "--json").stdout)
    assert report["ok"] and report["checked"]["answer"] == 0 and report["checked"]["evidence"] > 0
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "python rag.py verify" in readme and "use without RAG Studio" in readme
    info = json.loads(cli(root, "info", "--json").stdout)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert info["config_hash"] == manifest["spec"]["config_hash"] and manifest["sdk"]["module"] == "rag.py"
    assert "rag.py" in manifest["files"]


def test_history_reaches_every_entrance(client: TestClient, app):
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ctx", "type": "query.context", "params": {"max_turns": 2}})
    spec["edges"] = [["ctx" if a == "q" else a, b] for a, b in spec["edges"]] + [["q", "ctx"]]
    spec["lanes"]["online"].append("ctx")
    root = package(client, app, text=False, spec=spec)
    code = r"""
import json, mcp_server, server
from rag import Rag
q, h = "그럼 며칠?", ["연차 휴가"]
ids = lambda rows: [r["chunk_id"] for r in rows]
web = ids(server.search(q, h))
print(json.dumps([
    web == ids(Rag().search(q, 50, h)["results"]) == ids(mcp_server.search_knowledge(q, 50, h)["results"]),
    web != ids(Rag().search(q, 50)["results"]),
]))
"""
    assert run_in_package(root, code) == [True, True]
    lines = json.loads(cli(root, "search", "그럼 며칠?", "--history", "연차 휴가", "--top-k", "50", "--json").stdout)
    assert lines["count"] > 0


@pytest.mark.parametrize("experimental", [False, True])
def test_new_answer_rules_give_the_same_answer_in_studio_and_package(client: TestClient, app, experimental):
    """문서 범위 좁히기, 자료에 없는 질문 보류, 관련 없는 인용 제거를 앱과 Export가 똑같이 한다."""
    pid = client.post("/api/v1/projects", json={"name": "일치"}).json()["data"]["id"]
    base = f"/api/v1/projects/{pid}"
    files = [
        (f"note-{i:02}.txt", f"Harvest record {i}: the research group counted wheat field number {i}.".encode())
        for i in range(60)
    ]
    files += [
        (
            f"branch-{i}.txt",
            f"{name} Branch report. The {name} Branch sold {i + 3} bicycles in the spring season.".encode(),
        )
        for i, name in enumerate(("Maple", "Cedar", "Willow"))
    ]
    files.append(("tower.txt", b"The Orlando lighthouse was painted by the engineer Priscilla Vance."))
    assert client.post(f"{base}/sources", files=[("files", f) for f in files]).is_success
    jobs.run_pending(app.state.db, app.state.files)
    client.post(f"{base}/snapshots", json={})
    jobs.run_pending(app.state.db, app.state.files)
    spec = answer_spec()
    for node in spec["nodes"]:
        if node["type"] == "index.bm25":
            node["params"]["tokenizer"] = "multilingual"
        if node["type"] == "answer.extractive" and experimental:
            node["params"] |= dict.fromkeys(sorted(answer_policy.EXPERIMENTAL), True)
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    client.post(f"{base}/indexes", json={})
    jobs.run_pending(app.state.db, app.state.files)
    vid = client.post(f"{base}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"{base}/pipelines/default/versions/{vid}:activate")
    asks = [
        "Who painted the Orlando lighthouse?",
        "How many bicycles did the Cedar Branch sell in the spring season?",
        "Which research group number discovered penicillin mould cultures?",
        "What did the research group count?",
    ]
    studio = []
    for q in asks:
        run = client.post(f"{base}/query", json={"question": q, "mode": "answer"}).json()["data"]["run"]
        studio.append([run["answer_status"], run["answer"], [c["chunk_id"] for c in run["citations"]]])
    # 규칙이 실제로 작동한 질문이어야 비교에 뜻이 있다
    third = "abstained" if experimental else "answered"  # 실험 규칙은 켠 구성에서만 작동한다
    assert [s for s, _, _ in studio] == ["answered", "answered", third, "answered"], studio
    assert "Priscilla" in studio[0][1] and len(studio[0][2]) == 1
    assert "4 bicycles" in studio[1][1] and "3 bicycles" not in studio[1][1] and len(studio[1][2]) == 1
    body = {"name": "일치", "verify": False, "data_policy": "include_text", "confirm_include_text": True}
    out = client.post(f"{base}/exports", json=body)
    assert out.is_success, out.text
    jobs.run_pending(app.state.db, app.state.files)
    with app.state.db.session() as s:
        x = s.get(ExportRow, out.json()["data"]["export_id"])
        assert x is not None and x.status == "built", x and x.verification
        root = xsvc.package_dir(app.state.files, x)
    code = (
        "import json, sys, server\n"
        "from fastapi.testclient import TestClient\n"
        "c = TestClient(server.app, base_url='http://127.0.0.1')\n"
        "got = [c.post('/answer', json={'question': q}).json() for q in json.loads(sys.argv[2])]\n"
        "print(json.dumps([[g['answer_status'], g['answer'], g['citations']] for g in got]))\n"
    )
    assert run_in_package(root, code, json.dumps(asks)) == studio
