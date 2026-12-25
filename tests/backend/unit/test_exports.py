"""STEP 08a 내보내기 패키지: 사전 점검 · 같은 spec·runtime·색인 · manifest 해시 · 비밀값·원문 0 · Studio 순위 일치(패키지 코드로 실행)."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import exports as xsvc
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ExportRow


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    # 경로에 한글·공백이 있어도 동작해야 한다(P19 QA)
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


def codes(p: dict) -> set[str]:
    return {b["code"] for b in p["blockers"]}


def test_preview_blockers(client: TestClient, app):
    bare = client.post("/api/v1/projects", json={"name": "빈"}).json()["data"]["id"]
    r = client.post(f"/api/v1/projects/{bare}/exports:preview", json={})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VERSION_REQUIRED"
    pid, vid, spec = ready(client, app)
    p = client.post(f"/api/v1/projects/{pid}/exports:preview", json={}).json()["data"]
    assert (
        p["blockers"] == [] and p["conditions"]["version_id"] == vid and p["conditions"]["data_policy"] == "index_only"
    )
    assert (
        "server.py" in p["files"] and "rag_studio/runtime/engine.py" in p["files"] and "index/corpus.json" in p["files"]
    )
    deps = {d["name"]: d for d in p["dependencies"]}
    assert {"fastapi", "numpy", "kiwipiepy"} <= deps.keys() and all(d["version"] for d in deps.values())
    assert all("AGPL" not in d["license"].upper() for d in deps.values())
    # 청크 글이 필요한 노드 + 색인만 → 차단 / 원문 포함은 동의가 있어야
    rr = copy.deepcopy(spec)
    rr["nodes"].append({"id": "rr", "type": "rerank.lexical", "params": {}})
    rr["edges"] += [["q", "rr"], ["fuse", "rr"]]
    rr["lanes"]["online"].append("rr")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=rr)
    v2 = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    assert "TEXT_REQUIRED" in codes(
        client.post(f"/api/v1/projects/{pid}/exports:preview", json={"version_id": v2}).json()["data"]
    )
    inc = {"version_id": v2, "data_policy": "include_text"}
    assert "CONSENT_REQUIRED" in codes(client.post(f"/api/v1/projects/{pid}/exports:preview", json=inc).json()["data"])
    ok = client.post(f"/api/v1/projects/{pid}/exports:preview", json=inc | {"confirm_include_text": True}).json()[
        "data"
    ]
    assert ok["blockers"] == []
    blocked = client.post(f"/api/v1/projects/{pid}/exports", json={"version_id": v2})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "EXPORT_BLOCKED"


def test_package_matches_studio_and_has_no_raw_text_or_secrets(client: TestClient, app):
    pid, vid, _ = ready(client, app)
    r = client.post(f"/api/v1/projects/{pid}/exports", json={"name": "사내 규정 RAG", "verify": False})
    assert r.status_code == 202
    drain(app)
    xid = r.json()["data"]["export_id"]
    x = client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"]
    assert x["status"] == "built", x["verification"]
    steps = {s["key"]: s for s in x["verification"]["steps"]}
    assert steps["secrets"]["status"] == "ok" and steps["raw_text"]["status"] == "ok"
    assert steps["venv"]["status"] == "not_run"  # 새 venv 검증은 아직 실행 안 함(가짜 완료 금지)
    m = x["manifest"]
    assert m["spec"]["version_id"] == vid and m["data_policy"] == "index_only"

    with app.state.db.session() as s:
        root = xsvc.package_dir(app.state.files, s.get(ExportRow, xid))
    assert " " in str(root.parents[3]) and "데이터" in str(root)  # 한글·공백 경로
    for rel, h in m["files"].items():  # manifest 해시 = 실제 파일
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == h, rel
    assert not list(root.rglob("sources/*")) and not (root / ".env").exists()
    corpus = json.loads((root / "index" / "corpus.json").read_text(encoding="utf-8"))
    assert corpus and all(c["text"] == "" for c in corpus)  # 색인만: 청크 글 없음
    runtime_src = Path(plsvc.__file__).resolve().parents[1] / "runtime" / "engine.py"
    assert (root / "rag_studio" / "runtime" / "engine.py").read_bytes() == runtime_src.read_bytes()  # 같은 코드

    # fixture 순위 = Studio /query 순위
    fx = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]
    assert len(fx) == 5
    for item in fx[:3]:
        run = client.post(f"/api/v1/projects/{pid}/query", json={"question": item["question"], "mode": "retrieve"})
        studio = [c["chunk_id"] for c in run.json()["data"]["run"]["stages"][-1]["candidates"]]
        assert studio == item["ranking"], item["question"]

    # 패키지 안의 코드(복사한 rag_runtime)로 직접 검색 → 같은 순위
    code = (
        "import json, sys, rag_studio, server\n"
        "assert rag_studio.__file__.startswith(sys.argv[1]), rag_studio.__file__\n"
        "fx = json.load(open('fixtures/expected.json', encoding='utf-8'))['questions']\n"
        "print(json.dumps([[c['chunk_id'] for c in server.search(q['question'])] == q['ranking'] for q in fx]))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(root)], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=300
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [True] * len(fx)

    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/projects/{pid}/exports/{xid}/download").content))
    names = z.namelist()
    assert f"{x['name']}/server.py" in names and f"{x['name']}/manifest.json" in names
    other = client.post("/api/v1/projects", json={"name": "B"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/exports/{xid}").status_code == 404


def test_scan_catches_secret_and_raw_text(client: TestClient, app):
    pid, _vid, _ = ready(client, app)
    xid = client.post(f"/api/v1/projects/{pid}/exports", json={"verify": False}).json()["data"]["export_id"]
    drain(app)
    with app.state.db.session() as s:
        x = s.get(ExportRow, xid)
        root = xsvc.package_dir(app.state.files, x)
        (root / "notes.txt").write_text("OPENAI_API_KEY=sk-" + "a" * 30 + "\n", encoding="utf-8")
        sample = json.loads(app.state.files.get(pid, f"indexes/{x.index_id}/corpus.json"))[0]["text"]
        sentence = max(sample.split("."), key=len).strip()
        (root / "leak.md").write_text(sentence, encoding="utf-8")
        res = {r["key"]: r for r in xsvc.scan_package(s, app.state.files, root, x)}
    assert res["secrets"]["status"] == "fail" and "notes.txt" in res["secrets"]["message"]
    assert res["raw_text"]["status"] == "fail"


def test_independent_run_in_new_folder_and_new_venv(client: TestClient, app):
    """완료 조건: 새 폴더·새 venv에서 README 명령(requirements 설치 → uvicorn)으로 /query가 동작하고 Studio 순위와 같다."""
    pid, _vid, _ = ready(client, app)
    xid = client.post(f"/api/v1/projects/{pid}/exports", json={"name": "독립 실행 검증"}).json()["data"]["export_id"]
    drain(app)  # 생성 → 검증 Job이 이어서 실행
    x = client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"]
    v = x["verification"]
    steps = {s["key"]: s for s in v["steps"]}
    assert v["status"] == "passed" and x["status"] == "verified", v
    assert [steps[k]["status"] for k in ("copy", "integrity", "venv", "serve", "compare")] == ["ok"] * 5
    assert "패키지 안 코드" in steps["venv"]["message"]
    assert "모두 Studio와 검색 순위 일치" in steps["compare"]["message"]
    stage = {s["key"]: s for s in client.get(f"/api/v1/projects/{pid}/overview").json()["data"]["stages"]}["export"]
    assert stage["status"] == "done" and stage["detail"] == "검증된 패키지 있음"  # P01 진행 단계
    verified = Path(v["verified_dir"])
    assert (
        verified != xsvc.package_dir(app.state.files, _row(app, xid)) and (verified / ".venv").is_dir()
    )  # 새 폴더·새 venv

    # 패키지 파일이 바뀌면 무결성 단계에서 실패, 뒤 단계는 건너뜀(패키지는 남는다)
    root = xsvc.package_dir(app.state.files, _row(app, xid))
    (root / "spec.json").write_text("{}", encoding="utf-8")
    assert client.post(f"/api/v1/projects/{pid}/exports/{xid}:verify").status_code == 202
    drain(app)
    x2 = client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"]
    s2 = {s["key"]: s for s in x2["verification"]["steps"]}
    assert x2["status"] == "verify_failed" and x2["verification"]["failed_step"] == "integrity"
    assert s2["integrity"]["status"] == "fail" and "spec.json" in s2["integrity"]["message"]
    assert s2["venv"]["status"] == "skipped" and root.exists()


def _row(app, xid: str) -> ExportRow:
    with app.state.db.session() as s:
        x = s.get(ExportRow, xid)
        assert x is not None
        s.expunge(x)
        return x


def test_export_context_history_matches_studio(client: TestClient, app):
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ctx", "type": "query.context", "params": {"max_turns": 2}})
    spec["edges"] = [["ctx" if a == "q" else a, b] for a, b in spec["edges"]] + [["q", "ctx"]]
    spec["lanes"]["online"].append("ctx")
    pid, vid, _ = ready(client, app, spec)
    base = f"/api/v1/projects/{pid}"
    body = {"question": "그럼 며칠?", "history": ["연차 휴가"], "mode": "retrieve"}
    response = client.post(f"{base}/query", json=body)
    assert response.is_success, response.text
    data = response.json()["data"]
    ranking = [c["chunk_id"] for c in data["run"]["stages"][-1]["candidates"]]
    assert ranking and any(n.get("selected") == ["연차 휴가"] for n in data["notes"])
    result = client.post(f"{base}/exports", json={"version_id": vid, "verify": False})
    assert result.is_success, result.text
    drain(app)
    xid = result.json()["data"]["export_id"]
    assert client.get(f"{base}/exports/{xid}").json()["data"]["status"] == "built"
    root = xsvc.package_dir(app.state.files, _row(app, xid))
    code = (
        "import json, sys, server\n"
        "from fastapi.testclient import TestClient\n"
        "r = TestClient(server.app, base_url='http://127.0.0.1').post('/query', json=json.loads(sys.argv[1]))\n"
        "assert r.is_success, r.text\n"
        "print(json.dumps([c['chunk_id'] for c in r.json()['candidates']]))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, json.dumps(body)],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == ranking


def test_export_excludes_holdout_and_normalized_copies(client: TestClient, app):
    from sqlalchemy import select

    from rag_studio.storage.models_data import EvalCaseRow

    pid, _, _ = ready(client, app)
    with app.state.db.session() as s:
        rows = list(s.scalars(select(EvalCaseRow).where(EvalCaseRow.project_id == pid).order_by(EvalCaseRow.seq)))
        rows[0].question = "Final  secret QUESTION"
        rows[0].split = "test"
        rows[1].question = " final secret question "
        rows[1].split = "dev"
        rows[2].source_split = "test"
        s.flush()
        fixtures = xsvc._fixture_questions(s, pid)
        assert (
            rows[0].question not in fixtures and rows[1].question not in fixtures and rows[2].question not in fixtures
        )
        assert fixtures


@pytest.mark.skipif(os.getenv("RS_REAL_CROSS_EXPORT") != "1", reason="real model download is opt-in")
def test_actual_cross_export_independent(client: TestClient, app, tmp_path: Path):
    from rag_studio.application import model_library

    root = tmp_path / "cross-models"
    model_library.download_cross(root)
    plsvc.configure_models(root)
    try:
        spec = plsvc.guided_template(embedder="hash")
        spec["nodes"].append({"id": "rr", "type": "rerank.cross", "params": {"prefix": 5, "weight": 0.25}})
        spec["edges"] += [["q", "rr"], ["fuse", "rr"]]
        spec["lanes"]["online"].append("rr")
        pid, _, _ = ready(client, app, spec)
        path = f"/api/v1/projects/{pid}/exports"
        pv = client.post(path + ":preview", json={}).json()["data"]
        assert "TEXT_REQUIRED" in codes(pv)
        response = client.post(path, json={"data_policy": "include_text", "confirm_include_text": True})
        assert response.status_code == 202, response.text
        drain(app)
        xid = response.json()["data"]["export_id"]
        result = client.get(f"{path}/{xid}").json()["data"]
        assert result["status"] == "verified", result["verification"]
        assert result["manifest"]["cross_model"]["revision"]
        assert not any(name.startswith("models/") for name in result["manifest"]["files"])
    finally:
        plsvc.configure_models(tmp_path / "unused-models")


def test_extractive_export_matches_studio_answer_and_search_only_is_blocked(client: TestClient, app):
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"deduplicate": True}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    pid, vid, _ = ready(client, app, spec)
    base = f"/api/v1/projects/{pid}"
    body = {"question": "연차 휴가는 며칠인가요?", "mode": "answer"}
    studio = client.post(f"{base}/query", json=body).json()["data"]["run"]
    expected = {
        "answer": studio["answer"],
        "answer_status": studio["answer_status"],
        "citations": [c["chunk_id"] for c in studio["citations"]],
    }
    for policy in ("index_only", "include_text"):
        response = client.post(
            f"{base}/exports",
            json={
                "version_id": vid,
                "data_policy": policy,
                "confirm_include_text": policy == "include_text",
                "verify": False,
            },
        )
        assert response.is_success, response.text
        drain(app)
        xid = response.json()["data"]["export_id"]
        result = client.get(f"{base}/exports/{xid}").json()["data"]
        assert result["status"] == "built", result["verification"]
        root = xsvc.package_dir(app.state.files, _row(app, xid))
        code = (
            "import json, sys, server\n"
            "from fastapi.testclient import TestClient\n"
            "r = TestClient(server.app, base_url='http://127.0.0.1').post('/answer', json=json.loads(sys.argv[1]))\n"
            "print(json.dumps({'status': r.status_code, 'data': r.json()}))\n"
        )
        out = subprocess.run(
            [sys.executable, "-c", code, json.dumps(body)],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
        )
        assert out.returncode == 0, out.stderr[-2000:]
        got = json.loads(out.stdout.strip().splitlines()[-1])
        if policy == "include_text":
            assert result["manifest"]["answer_capability"] == "extractive"
            assert got == {"status": 200, "data": expected}
            detailed = subprocess.run(
                [sys.executable, "-c", code, json.dumps({**body, "include_citation_details": True})],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=300,
            )
            details = json.loads(detailed.stdout.strip().splitlines()[-1])["data"].pop("citation_details")
            assert [(d["evidence_no"], d["chunk_id"]) for d in details] == [
                (c["evidence_no"], c["chunk_id"]) for c in studio["citations"]
            ]
        else:
            assert result["manifest"]["answer_capability"] == "none"
            assert got["status"] == 409


def test_local_llm_export_opt_in_and_actual_endpoint(client: TestClient, app):
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append(
        {
            "id": "ans",
            "type": "answer.llm",
            "params": {"model": "qwen2.5:1.5b", "prompt_profile": "grounded", "recover_missing_citation": True},
        }
    )
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    pid, vid, _ = ready(client, app, spec)
    base = f"/api/v1/projects/{pid}"
    request = {"version_id": vid, "enable_local_answer": True}
    assert "LOCAL_ANSWER_REQUIRED" in codes(client.post(base + "/exports:preview", json=request).json()["data"])
    request.update(data_policy="include_text", confirm_include_text=True, verify=False)
    assert not codes(client.post(base + "/exports:preview", json=request).json()["data"])
    created = client.post(base + "/exports", json=request)
    assert created.is_success, created.text
    drain(app)
    xid = created.json()["data"]["export_id"]
    result = client.get(f"{base}/exports/{xid}").json()["data"]
    assert result["status"] == "built" and result["manifest"]["answer_capability"] == "local_llm"
    with app.state.db.session() as s:
        root = xsvc.package_dir(app.state.files, s.get(ExportRow, xid))
    fixtures = json.loads((root / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]
    assert fixtures and all("local_answer_evidence" in row for row in fixtures)
    # Real local generation is only enabled in the existing isolated Ollama CI job.
    if os.environ.get("RS_REAL_OLLAMA") != "1":
        return
    code = (
        "import json, server\n"
        "from fastapi.testclient import TestClient\n"
        "c = TestClient(server.app, base_url='http://127.0.0.1')\n"
        "r = c.post('/answer', json={'question': '연차 휴가는 며칠인가요?'})\n"
        "print(json.dumps({'status': r.status_code, 'data': r.json()}))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=100
    )
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["status"] == 200, got
    assert got["data"]["answer_status"] in ("answered", "abstained")
