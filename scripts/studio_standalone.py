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

from rag_studio.application import export_verify
from rag_studio.application import pipelines as plsvc

GUARD = """
import socket, sys, json, time
tried, real = [], socket.socket.connect
def connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1"):
        tried.append(str(address[0]))
        raise OSError("blocked")
    return real(self, address)
socket.socket.connect = connect
"""
SDK = (
    GUARD
    + """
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
print(json.dumps({"rows": rows, "tried": tried, "peak_mib": peak,
                  "studio": [m for m in sys.modules if m.startswith("rag_studio.application") or m == "sqlalchemy"]}))
"""
)
MCP = """
import asyncio, json, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
def payload(res):
    return json.loads(next(c.text for c in res.content if getattr(c, "type", "") == "text"))
async def run():
    rows, params = [], StdioServerParameters(command=sys.executable, args=["mcp_server.py"])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        for q, k in json.load(sys.stdin):
            found = payload(await s.call_tool("search_knowledge", {"query": q, "top_k": k}))
            said = payload(await s.call_tool("answer_question", {"query": q}))
            rows.append({"results": found["results"], "answer": said})
    print(json.dumps(rows))
asyncio.run(run())
"""


def child(python: str, args: list[str], cwd: Path, data: Any = None) -> str:
    env = {k: v for k, v in export_verify._clean_env().items() if not k.startswith("HF_") or k == "HF_HOME"}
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


def http(root: Path, python: str, asked: list[tuple[str, int]]) -> tuple[list[dict[str, Any]], float]:
    port = export_verify._free_port()
    url = f"http://127.0.0.1:{port}"
    with (root / "server.log").open("w", encoding="utf-8") as log:
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [python, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=root,
            env=export_verify._clean_env(),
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
    spec = plsvc.guided_template(embedder=a.embedder)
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
                "citations": [c["chunk_id"] for c in run["citations"]],
            }
        )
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

    sdk = json.loads(child(python, ["-c", SDK], moved, asked))
    web, http_ready = http(moved, python, asked)
    t0 = time.perf_counter()
    shell = [json.loads(child(python, ["rag.py", "answer", q, "--json"], moved)) for q, _k in asked[:5]]
    shell_found = [
        json.loads(child(python, ["rag.py", "search", q, "--top-k", str(k), "--json"], moved)) for q, k in asked[:5]
    ]
    cli_seconds = (time.perf_counter() - t0) / 10
    installer = shutil.which("uv")
    install = [installer, "pip", "install", "--python", python, "-q"] if installer else [python, "-m", "pip", "install"]
    subprocess.run([*install, "-r", "requirements-mcp.txt"], cwd=moved, check=True, timeout=280)
    tool = json.loads(child(python, ["-c", MCP], moved, asked))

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
        for want, got, ref in zip(expected, rows, sdk["rows"], strict=False):
            said = got["answer"]
            details = said.get("citation_details", said["citations"])
            count["asked"] += 1
            count["ranking"] += [r["chunk_id"] for r in got["results"]] == want["ranking"]
            places = [place(r) for r in got["results"]]
            count["evidence_place"] += places == [place(r) for r in ref["results"]] and all(
                None not in x for x in places
            )
            count["answer"] += (said["answer"], said["answer_status"]) == (want["answer"], want["status"])
            count["citation"] += [c["chunk_id"] for c in details] == want["citations"] and details == ref["answer"][
                "citations"
            ]
        same[name] = count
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
        "external_connections_tried": sdk["tried"],
        "studio_modules_loaded": sdk["studio"],
        "studio_folder_deleted": not studio_dir.exists(),
        "passed": fixed and not sdk["tried"] and not sdk["studio"],
    }


if __name__ == "__main__":
    main()
