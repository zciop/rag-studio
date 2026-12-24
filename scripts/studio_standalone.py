"""내보낸 패키지를 새 폴더·새 가상환경에서, Studio 폴더를 지운 뒤 실행해 Studio와 비교한다(P1-03).

같은 질문을 파이썬 SDK, 명령줄, HTTP 서버, MCP(stdio) 네 입구로 보내 순위·근거 위치·답변·인용이 모두 같은지 센다.
공개 질문응답 자료와 이 컴퓨터만 쓰고, 패키지 안에서 외부로 연결을 시도하면 기록하고 막는다. 정답률 시험이 아니다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from typing import Any

if platform.system() == "Windows":  # Windows에는 resource가 없다. 가져다 쓰는 파일은 메모리를 적을 때만 필요하다
    sys.modules.setdefault("resource", types.ModuleType("resource"))
import studio_research_agent as base
from sqlalchemy import select

from rag_studio.application import export_verify
from rag_studio.application import pipelines as plsvc
from rag_studio.storage.models_data import Chunk

# 네 입구가 띄우는 모든 파이썬에 sitecustomize로 들어가, 이 컴퓨터 밖으로 나가려는 이름 찾기와 연결을 막고 적는다.
GUARD = """
import os, socket
LOCAL = (None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0")
connect, connect_ex, resolve = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
def note(host):
    with open(os.environ["STANDALONE_TRIED"], "a", encoding="utf-8") as log:
        log.write(str(host) + "\\n")
    raise OSError("blocked: " + str(host))
def guarded_connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOCAL:
        note(address[0])
    return connect(self, address)
def guarded_connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOCAL:
        note(address[0])
    return connect_ex(self, address)
def guarded_resolve(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name not in LOCAL:
        note(name)
    return resolve(host, *args, **kwargs)
socket.socket.connect, socket.socket.connect_ex = guarded_connect, guarded_connect_ex
socket.getaddrinfo = guarded_resolve
with open(os.environ["STANDALONE_TRIED"] + ".started", "a") as log:
    log.write("1\\n")
"""
SDK = """
import json, sys, time
start = time.perf_counter()
from rag import Rag
rag, rows = Rag(), []
for q, k in json.load(sys.stdin):
    t = time.perf_counter()
    found, said = rag.search(q, top_k=k)["results"], rag.answer(q)
    rows.append({"results": found, "answer": said, "ms": (time.perf_counter() - t) * 1000,
                 "since_start": time.perf_counter() - start})
try:
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)
except ImportError:
    peak = None
print(json.dumps({"rows": rows, "peak_mib": peak,
                  "studio": [m for m in sys.modules if m.startswith("rag_studio.application") or m == "sqlalchemy"]}))
"""
MCP = """
import asyncio, json, os, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
def payload(res):
    return json.loads(next(c.text for c in res.content if getattr(c, "type", "") == "text"))
async def run():
    rows, params = [], StdioServerParameters(command=sys.executable, args=["mcp_server.py"], env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        for q, k in json.load(sys.stdin):
            found = payload(await s.call_tool("search_knowledge", {"query": q, "top_k": k}))
            said = payload(await s.call_tool("answer_question", {"query": q}))
            rows.append({"results": found["results"], "answer": said})
    print(json.dumps(rows))
asyncio.run(run())
"""


def guarded(tmp: Path) -> dict[str, str]:
    folder = tmp / "guard"
    folder.mkdir(exist_ok=True)
    (folder / "sitecustomize.py").write_text(GUARD, encoding="utf-8")
    env = {k: v for k, v in export_verify._clean_env().items() if not k.startswith("HF_") or k == "HF_HOME"}
    # 로컬 프록시가 있으면 외부로 나가는 연결도 127.0.0.1로 보인다. 프록시를 빼야 막고 셀 수 있다.
    env = {k: v for k, v in env.items() if "proxy" not in k.lower()}
    return env | {"PYTHONPATH": str(folder), "STANDALONE_TRIED": str(tmp / "tried.txt")}


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def child(python: str, args: list[str], cwd: Path, env: dict[str, str], data: Any = None) -> str:
    ran = subprocess.run(
        [python, *args],
        cwd=cwd,
        env=env,
        input=json.dumps(data) if data is not None else None,
        capture_output=True,
        encoding="utf-8",
        timeout=900,
    )
    if ran.returncode != 0:
        raise SystemExit(f"{args[0]} 실패({ran.returncode}): {ran.stderr[-1500:]}")
    return ran.stdout.strip().splitlines()[-1]


def http(
    root: Path, python: str, env: dict[str, str], asked: list[tuple[str, int]]
) -> tuple[list[dict[str, Any]], float]:
    port = export_verify._free_port()
    url = f"http://127.0.0.1:{port}"
    with (root / "server.log").open("w", encoding="utf-8") as log:
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [python, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=root,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            while True:
                try:
                    export_verify._http("GET", f"{url}/health", timeout=60)
                    break
                except OSError:
                    if proc.poll() is not None or time.perf_counter() - t0 > 120:
                        raise SystemExit((root / "server.log").read_text(encoding="utf-8")[-1500:]) from None
                    time.sleep(0.2)
            ready = time.perf_counter() - t0
            rows = []
            for q, _k in asked:
                found = export_verify._http("POST", f"{url}/query", {"question": q})["candidates"]
                said = export_verify._http("POST", f"{url}/answer", {"question": q, "include_citation_details": True})
                rows.append({"results": found, "answer": said})
            return rows, ready
        finally:
            proc.terminate()
            proc.wait(timeout=20)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, required=True, help="KorQuAD 또는 SQuAD v2 dev JSON")
    p.add_argument("--language", required=True, choices=("ko", "en"))
    p.add_argument("--docs", type=int, default=200)
    p.add_argument("--cases", type=int, default=100)
    p.add_argument("--embedder", default="hash", choices=("hash", "e5"))
    p.add_argument("--seed", default="p1-03")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    texts, sets = base.load(a.file, a.docs, {"dev": a.cases}, a.seed)
    tmp = Path(tempfile.mkdtemp(prefix="rag 독립 실행 "))
    try:
        report = measure(a, tmp, texts, sets)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["passed"]:
        raise SystemExit(1)


def measure(a: argparse.Namespace, tmp: Path, texts: list[str], sets: dict[str, Any]) -> dict[str, Any]:
    studio_dir, moved = tmp / "studio", tmp / "옮긴 폴더"
    studio_dir.mkdir()
    b = base.Bench(studio_dir, texts, sets, a.language)
    embedder = {"hash": "hash", "e5": "onnx.e5_small_q8"}[a.embedder]
    if a.embedder == "e5":  # Studio 쪽 모델. 패키지는 자기 가상환경에서 같은 리비전을 따로 받는다
        b.post(f"/api/v1/models/{embedder}:download", {"confirm": True})
    spec = plsvc.guided_template(embedder=embedder)
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    b.client.put(f"{b.base}/pipelines/default/draft", json=spec).raise_for_status()
    b.post(f"{b.base}/indexes", {})
    b.drain()
    version = b.post(f"{b.base}/pipelines/default/versions", {"note": "내보내기"})["id"]
    b.post(f"{b.base}/pipelines/default/versions/{version}:activate", {})
    expected = []
    for case in sets["dev"]:
        run = b.post(f"{b.base}/query", {"question": case["question"], "mode": "answer"})["run"]
        # 답변 단계의 후보는 답에 쓴 근거만이다. 검색 순위는 그 앞의 마지막 검색 단계에서 읽는다.
        stages = [s for s in run["stages"] if s.get("candidates") and not s["name"].startswith("ans:")]
        expected.append(
            {
                "question": case["question"],
                "ranking": [c["chunk_id"] for c in stages[-1]["candidates"]],
                "answer": run["answer"],
                "status": run["answer_status"],
                "citations": [[c["chunk_id"], c["locator"]] for c in run["citations"]],
            }
        )
    with b.app.state.db.session() as s:  # 근거 위치의 기준은 패키지가 아니라 Studio의 DB다
        where = {
            c.id: [c.id, c.document_id, c.revision_id, c.char_start, c.char_end]
            for c in s.scalars(select(Chunk).where(Chunk.project_id == b.pid))
        }
    t0 = time.perf_counter()
    body = {"name": "독립 RAG", "version_id": version, "data_policy": "include_text", "confirm_include_text": True}
    xid = b.post(f"{b.base}/exports", body)["export_id"]
    b.drain()
    built = b.get(f"{b.base}/exports/{xid}")
    seconds = round(time.perf_counter() - t0, 1)
    if built["status"] != "verified":
        raise SystemExit(json.dumps(built["verification"], ensure_ascii=False))

    # 검증을 마친 폴더를 밖으로 옮기고 Studio 폴더(DB·자료·색인)를 지운다.
    shutil.move(built["verification"]["verified_dir"], moved)
    b.client.close()
    b.app.state.db.engine.dispose()
    shutil.rmtree(studio_dir, ignore_errors=True)
    if studio_dir.exists() and list(studio_dir.rglob("*.db")):
        raise SystemExit("Studio 폴더를 지우지 못해 독립 실행을 확인할 수 없어요")
    size = sum(f.stat().st_size for f in moved.rglob("*") if f.is_file() and ".venv" not in f.parts)
    python = str(export_verify.venv_python(moved / ".venv"))
    asked = [(e["question"], len(e["ranking"])) for e in expected]

    env = guarded(tmp)
    sdk = json.loads(child(python, ["-c", SDK], moved, env, asked))
    web, http_ready = http(moved, python, env, asked)
    t0 = time.perf_counter()
    shell = [json.loads(child(python, ["rag.py", "answer", q, "--json"], moved, env)) for q, _k in asked[:5]]
    shell_found = [
        json.loads(child(python, ["rag.py", "search", q, "--top-k", str(k), "--json"], moved, env))
        for q, k in asked[:5]
    ]
    cli_seconds = (time.perf_counter() - t0) / 10
    installer = shutil.which("uv")
    install = [installer, "pip", "install", "--python", python, "-q"] if installer else [python, "-m", "pip", "install"]
    subprocess.run([*install, "-r", "requirements-mcp.txt"], cwd=moved, check=True, timeout=280)
    tool = json.loads(child(python, ["-c", MCP], moved, env, asked))

    def place(row: dict[str, Any]) -> list[Any]:
        c = row.get("citation") or row.get("meta") or {}
        return [row["chunk_id"], c.get("document_id"), c.get("revision_id"), c.get("char_start"), c.get("char_end")]

    same: dict[str, dict[str, int]] = {}
    doors = {
        "sdk": sdk["rows"],
        "http": web,
        "mcp": tool,
        "cli": [{"results": f["results"], "answer": x} for f, x in zip(shell_found, shell, strict=True)],
    }
    for name, rows in doors.items():
        count = dict.fromkeys(("asked", "ranking", "evidence_place", "answer", "citation"), 0)
        for want, got in zip(expected, rows, strict=False):
            said = got["answer"]
            details = said.get("citation_details", said["citations"])
            count["asked"] += 1
            count["ranking"] += [r["chunk_id"] for r in got["results"]] == want["ranking"]
            count["evidence_place"] += [place(r) for r in got["results"]] == [where[i] for i in want["ranking"]]
            count["answer"] += (said["answer"], said["answer_status"]) == (want["answer"], want["status"])
            count["citation"] += [
                [c["chunk_id"], {k: c[k] for k in ("document_id", "revision_id", "char_start", "char_end")}]
                for c in details
            ] == [
                [i, {k: at[k] for k in ("document_id", "revision_id", "char_start", "char_end")}]
                for i, at in want["citations"]
            ]
        same[name] = count
    # 파이썬 1, HTTP 1, 명령줄 10, MCP 클라이언트와 서버 2: 막는 코드가 모든 프로그램에서 실제로 돌았는지 센다
    started, tried = len(lines(tmp / "tried.txt.started")), lines(tmp / "tried.txt")
    times = sorted(r["ms"] for r in sdk["rows"][1:])
    fixed = all(len(set(c.values())) == 1 and c["asked"] > 0 for c in same.values())
    return {
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
            "cpus": os.cpu_count(),
        },
        "arguments": {k: str(v) for k, v in vars(a).items()},
        "commit": os.environ.get("GITHUB_SHA"),
        "file_sha256": hashlib.sha256(a.file.read_bytes()).hexdigest(),
        "documents": len(texts),
        "same_as_studio": same,
        "answered": sum(e["status"] == "answered" for e in expected),
        "verification": [
            {k: s.get(k) for k in ("key", "status", "seconds", "message")} for s in built["verification"]["steps"]
        ],
        "build_and_verify_seconds": seconds,
        "package_mib": round(size / 1048576, 2),
        "sdk_first_question_seconds": round(sdk["rows"][0]["since_start"], 2),
        "sdk_ms": {"p50": round(times[len(times) // 2], 1), "p95": round(times[int(len(times) * 0.95)], 1)},
        "http_ready_seconds": round(http_ready, 2),
        "cli_seconds_each": round(cli_seconds, 2),
        "peak_mib": sdk["peak_mib"] and round(sdk["peak_mib"], 1),
        "external_connections_tried": tried,
        "guarded_programs": started,
        "studio_modules_loaded": sdk["studio"],
        "studio_folder_deleted": not studio_dir.exists(),
        "passed": fixed and not tried and started >= 14 and not sdk["studio"],
    }


if __name__ == "__main__":
    main()
