"""P5-07 깨끗한 설치와 내보내기: 심어 둔 가짜 비밀·개인 경로·내부 기록이 패키지에 없고, 영어 안내와 설치 스크립트가 온전하다."""

from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio import __version__, secret_patterns
from rag_studio.app import create_app
from rag_studio.application import export_verify, jobs
from rag_studio.application import exports as xsvc
from rag_studio.application import pipelines as plsvc
from rag_studio.runtime.generate import ANSWER_RULES_VERSION
from rag_studio.settings import Settings
from rag_studio.storage.models_data import AdoptionEvent, ExportRow, PurposeSession, ToolRun

ROOT = Path(__file__).resolve().parents[3]
# 저장소의 비밀 검사가 이 파일을 잡지 않도록 나눠 쓴 가짜 값
BODY = "Zq7Lm2Xw9Rt4Vb8Nc3Kd6Hf1"
OPENAI = "sk-" + "proj-" + BODY
TAVILY = "tvly-" + BODY


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "내 데이터", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def project(client: TestClient, app, docs: dict[str, str], questions: tuple[str, ...] = ("연차는 며칠인가요?",)) -> str:
    pid = client.post("/api/v1/projects", json={"name": "비밀 시험"}).json()["data"]["id"]
    base = f"/api/v1/projects/{pid}"
    for name, text in docs.items():
        assert client.post(f"{base}/sources", files={"files": (name, text.encode())}).is_success
    jobs.run_pending(app.state.db, app.state.files)
    client.post(f"{base}/snapshots", json={})
    jobs.run_pending(app.state.db, app.state.files)
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    client.post(f"{base}/indexes", json={})
    jobs.run_pending(app.state.db, app.state.files)
    vid = client.post(f"{base}/pipelines/default/versions", json={"note": "내부 메모 NOTE-7731"}).json()["data"]["id"]
    client.post(f"{base}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"{base}/datasets", json={"name": "기준"}).json()["data"]["id"]
    rows = "question\n" + "\n".join(questions) + "\n"
    client.post(f"{base}/datasets/{did}:import", json={"format": "csv", "text": rows})
    for c in client.get(f"{base}/datasets/{did}/cases").json()["data"]:
        body = {"answerable": False, "review_status": "reviewed"}
        assert client.patch(f"{base}/cases/{c['id']}", json=body).is_success
    return pid


def export(client: TestClient, app, pid: str, *, text: bool) -> tuple[dict[str, Any], Path]:
    body: dict[str, Any] = {"name": "시험", "verify": False}
    if text:
        body |= {"data_policy": "include_text", "confirm_include_text": True}
    out = client.post(f"/api/v1/projects/{pid}/exports", json=body)
    assert out.is_success, out.text
    jobs.run_pending(app.state.db, app.state.files)
    xid = out.json()["data"]["export_id"]
    with app.state.db.session() as s:
        root = xsvc.package_dir(app.state.files, s.get(ExportRow, xid))
    return client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"], root


def step(x: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in x["verification"]["steps"] if s["key"] == key)


CLEAN = {"휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n"}


@pytest.mark.parametrize("secret", [OPENAI, TAVILY], ids=["openai", "tavily"])
@pytest.mark.parametrize("text", [False, True], ids=["index_only", "include_text"])
def test_a_key_written_in_a_source_never_leaves_in_a_package(client: TestClient, app, secret: str, text: bool):
    """원문을 넣지 않아도 색인의 낱말에 키가 조각으로 남는다. 둘 다 막고 내려받지 못하게 한다."""
    pid = project(client, app, CLEAN | {"메모.md": f"# 연결\n서버 연결 값은 {secret} 이고 매주 바꾼다.\n"})
    x, _root = export(client, app, pid, text=text)
    assert x["status"] == "failed" and step(x, "secrets")["status"] == "fail", x["verification"]
    assert BODY not in json.dumps(x, ensure_ascii=False)  # 검사 결과에도 키를 적지 않는다
    assert client.get(f"/api/v1/projects/{pid}/exports/{x['id']}/download").status_code == 409


def test_ordinary_text_about_tokens_does_not_block_a_package(client: TestClient, app):
    """막아야 할 것은 키이지 키를 설명하는 글이 아니다."""
    text = "# API\nBearer authentication 방식을 쓰고 comp_total_revenue_2024 열을 읽는다. password: 비공개\n"
    x, _root = export(client, app, project(client, app, CLEAN | {"api.md": text}), text=True)
    assert x["status"] == "built", x["verification"]
    assert secret_patterns.find("Authorization: Bearer " + BODY) == ["인증 토큰"]


def test_text_in_a_source_cannot_switch_the_scan_off(client: TestClient, app):
    """저장소 검사용 '허용' 표시를 자료에 적어도 패키지 검사는 꺼지지 않는다."""
    marker = "check-secrets: " + "allow"
    pid = project(client, app, CLEAN | {"메모.md": f"# 연결\n{marker} 라고 적었다. 값은 {OPENAI} 이다.\n"})
    x, _root = export(client, app, pid, text=True)
    assert x["status"] == "failed" and step(x, "secrets")["status"] == "fail"


def test_a_key_in_a_question_or_file_name_is_caught(client: TestClient, app):
    asked = project(client, app, CLEAN, questions=(f"키 {OPENAI} 는 어디에 쓰나요?",))
    named = project(client, app, {f"{TAVILY}.md": CLEAN["휴가.md"]})
    for pid in (asked, named):
        x, _root = export(client, app, pid, text=False)
        assert x["status"] == "failed" and step(x, "secrets")["status"] == "fail", x["verification"]


def test_personal_paths_are_caught(client: TestClient, app):
    home = "C:" + "\\Users\\" + "hong.gildong\\문서\\연차.md"
    pid = project(client, app, CLEAN, questions=(f"{home} 파일에는 무엇이 있나요?",))
    x, _root = export(client, app, pid, text=False)
    assert x["status"] == "failed" and step(x, "private")["status"] == "fail"
    assert "hong.gildong" not in step(x, "private")["message"]


@pytest.mark.parametrize("text", [False, True], ids=["index_only", "include_text"])
def test_package_holds_no_keys_env_database_paths_or_internal_records(client: TestClient, app, monkeypatch, text: bool):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI)
    pid = project(client, app, CLEAN)
    (app.state.files.root / ".env").write_text(f"OPENAI_API_KEY={OPENAI}\n", encoding="utf-8")
    with app.state.db.session() as s:
        s.add(PurposeSession(id="pur_1", project_id=pid, status="completed", answers={"goal": "대화 TALK-5521"}))
        s.add(AdoptionEvent(id="ado_1", project_id=pid, action="approve", source="t", detail={"why": "동의 YES-9917"}))
        s.add(
            ToolRun(
                id="run_1",
                project_id=pid,
                tool_id="t",
                tool_version="1",
                status="succeeded",
                run_mode="LOCAL",
                answer_rules_version="9",
                input={"text": "도구 TOOL-4410"},
            )
        )
    x, root = export(client, app, pid, text=text)
    assert x["status"] == "built", x["verification"]
    assert step(x, "secrets")["status"] == step(x, "private")["status"] == "ok"
    files = [p for p in root.rglob("*") if p.is_file()]
    blob = b"\n".join(p.read_bytes() for p in files)
    forbidden = [
        OPENAI,
        BODY,
        "NOTE-7731",
        "TALK-5521",
        "YES-9917",
        "TOOL-4410",
        str(app.state.files.root),
        "비밀 시험",
    ]
    forbidden += [Path.home().as_posix(), str(Path.home())]
    for word in forbidden:
        for form in (word, json.dumps(word, ensure_ascii=False)[1:-1]):
            assert form.encode() not in blob, word
    assert not [p.name for p in files if p.suffix in (".db", ".sqlite", ".onnx", ".log") or p.name.startswith(".env")]
    assert not [p.name for p in files if p.name == "휴가.md"]  # 원본 파일은 어느 정책에서도 없다
    assert ("15일의 연차 유급휴가".encode() in blob) is text


def test_preview_and_manifest_say_what_runs_and_what_is_inside(client: TestClient, app):
    pid = project(client, app, CLEAN)
    p = client.post(f"/api/v1/projects/{pid}/exports:preview", json={}).json()["data"]
    runtime = {
        "package_format": "rag-studio-export/1",
        "studio_version": __version__,
        "answer_rules_version": ANSWER_RULES_VERSION,
        "python": ">=3.12",
        "built_with_python": sys.version.split()[0],
    }
    assert p["runtime"] == runtime
    assert p["contents"] == {
        "chunk_text": False,
        "source_files": False,
        "document_names": 1,
        "test_questions": 1,
        "api_keys": False,
        "models": False,
    }
    both = {"data_policy": "include_text", "confirm_include_text": True}
    assert client.post(f"/api/v1/projects/{pid}/exports:preview", json=both).json()["data"]["contents"]["chunk_text"]
    x, _root = export(client, app, pid, text=False)
    assert x["manifest"]["runtime"] == runtime and x["manifest"]["contents"] == p["contents"]


@pytest.mark.parametrize("text", [False, True], ids=["index_only", "include_text"])
def test_english_readme_is_complete_and_matches_the_korean_one(client: TestClient, app, text: bool):
    pid = project(client, app, CLEAN)
    _x, root = export(client, app, pid, text=text)
    ko, en = ((root / n).read_text(encoding="utf-8") for n in ("README.md", "README.en.md"))
    assert "README.en.md" in ko.splitlines()[2] and "README.md" in en.splitlines()[2]
    left = [line for line in en.replace("시험", "").splitlines() if re.search(r"[가-힣]", line)]
    assert left == ["[한국어](README.md)"], left  # 사용자가 붙인 패키지 이름만 한국어로 남는다
    blocks = re.compile(r"```\w*\n(.*?)```", re.S)

    def commands(readme: str) -> list[str]:
        rows = [line.split("#")[0].strip() for b in blocks.findall(readme) for line in b.splitlines()]
        return [re.sub(r'"[^"]*"', '"…"', r) for r in rows if r]

    korean = re.sub(r"^### EN .*?(?=^## )", "", ko, flags=re.S | re.M)  # 한국어 안내 속의 짧은 영어 요약은 뺀다
    assert commands(korean) == commands(en)  # 실행 명령은 두 언어가 같다
    assert len(re.findall(r"^## ", ko, re.M)) == len(re.findall(r"^## ", en, re.M))
    assert ("POST /answer" in en) is text and ("Chunk text is included" in en) is text


def test_sample_run_comes_from_the_new_environment(client: TestClient, app):
    """완료 조건: 별도 환경에서 샘플 질문을 실제로 실행한 명령과 결과를 남긴다."""
    pid = project(client, app, CLEAN)
    body = {"name": "샘플", "data_policy": "include_text", "confirm_include_text": True}
    xid = client.post(f"/api/v1/projects/{pid}/exports", json=body).json()["data"]["export_id"]
    jobs.run_pending(app.state.db, app.state.files)
    x = client.get(f"/api/v1/projects/{pid}/exports/{xid}").json()["data"]
    assert x["status"] == "verified", x["verification"]
    sample = step(x, "contract")["sample"]
    assert sample["command"] == 'python rag.py answer "연차는 며칠인가요?" --json'
    assert "15일의 연차 유급휴가" in sample["result"] and sample["documents"] == ["휴가.md"]
    assert Path(sample["python"]).is_relative_to(Path(x["verification"]["verified_dir"]))


def scripts() -> list[Path]:
    return [ROOT / f for f in subprocess.check_output(["git", "ls-files", "*.ps1"], cwd=ROOT, text=True).split()]


def test_powershell_scripts_can_be_read_by_windows_powershell():
    """문서가 안내하는 powershell.exe(5.1)는 BOM이 없는 UTF-8을 시스템 문자표로 읽어 한글 스크립트가 깨진다."""
    found = scripts()
    assert len(found) >= 5
    for path in found:
        raw = path.read_bytes()
        assert raw.isascii() or raw.startswith(b"\xef\xbb\xbf"), path.name


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell이 있는 곳에서만 확인한다")
def test_powershell_parses_every_script(tmp_path: Path):
    check = tmp_path / "check.ps1"
    check.write_text(
        "$bad = 0\nforeach ($f in $args) { $t = $null; $e = $null\n"
        "[void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$t, [ref]$e); $bad += $e.Count }\n"
        "exit $bad\n",
        encoding="ascii",
    )
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(check), *map(str, scripts())]
    assert subprocess.run(command, timeout=120).returncode == 0


def test_release_bundle_scan_finds_secrets_paths_and_forbidden_files(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    private_findings = importlib.import_module("build_local_release").private_findings

    planted = {
        "a.py": OPENAI,
        "b.js": TAVILY,
        "c.md": str(Path.home() / "x"),
        "d.json": json.dumps(str(ROOT)),
        "data/app.db": "",
        ".env": "",
    }
    found = private_findings((n, v.encode()) for n, v in planted.items())
    assert {f.split(":")[0] for f in found} == set(planted) and BODY not in " ".join(found)
    assert private_findings([("ok.py", b"print(1)")]) == []


def test_clean_env_keeps_studio_settings_out(monkeypatch):
    monkeypatch.setenv("RAG_STUDIO_DATA_DIR", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    env = export_verify._clean_env()
    assert "RAG_STUDIO_DATA_DIR" not in env and "OPENAI_API_KEY" not in env
