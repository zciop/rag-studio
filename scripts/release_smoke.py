"""별도 venv의 실제 wheel 서버로 두 도메인 평가 및 독립 내보내기. 보고서는 실측만."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from build_local_release import digest

PLANETS = (
    ("수성", 4879, "88.0"),
    ("금성", 12104, "224.7"),
    ("지구", 12756, "365.2"),
    ("화성", 6792, "687.0"),
    ("목성", 142984, "4331"),
    ("토성", 120536, "10747"),
    ("천왕성", 51118, "30589"),
    ("해왕성", 49528, "59800"),
)
SOURCE = "https://nssdc.gsfc.nasa.gov/planetary/factsheet/index.html?authuser=0"


def wait(check: Any, seconds: float = 120) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(0.25)
    raise RuntimeError("로컬 릴리스 검증 시간 초과")


def stop(proc: subprocess.Popen, port: int) -> None:
    if proc.poll() is None:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)
            else:
                proc.kill()
            proc.wait(timeout=10)

    def closed() -> bool:
        with socket.socket() as sock:
            sock.settimeout(0.5)
            return sock.connect_ex(("127.0.0.1", port)) != 0

    wait(closed, 15)


def install(bundle: Path, env: Path) -> Path:
    (wheel,) = bundle.glob("*.whl")
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    expected = {wheel.name, "requirements.txt", "install.ps1", "run.ps1", "README.md", "DATA_MODEL_CARDS.md"}
    if set(manifest) != expected:
        raise ValueError("설치 manifest 필수 파일 불일치")
    for name, item in manifest.items():
        if not (bundle / name).is_file() or digest(bundle / name) != item["sha256"]:
            raise ValueError(f"설치 파일 해시 불일치: {name}")
    if os.name == "nt":
        # 안내서와 같은 Windows PowerShell(5.1)로 깨끗한 복사본에서 실행한다.
        # pwsh 안에서 부르면 모듈 경로가 섞여 Get-FileHash를 못 찾으므로 그 값만 뺀다.
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(bundle / "install.ps1"),
                "-NoLaunch",
            ],
            cwd=bundle,
            check=True,
            timeout=300,
            env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        )
        return bundle / ".venv" / "Scripts" / "python.exe"
    subprocess.run(["uv", "venv", "--python", "3.12", str(env)], check=True, timeout=180)
    python = env / "bin" / "python"
    subprocess.run(
        ["uv", "pip", "sync", "--require-hashes", "--python", str(python), str(bundle / "requirements.txt")],
        check=True,
        timeout=300,
    )
    subprocess.run(["uv", "pip", "install", "--python", str(python), "--no-deps", str(wheel)], check=True, timeout=120)
    return python


def run_domain(client: httpx.Client, sample: bool) -> dict[str, Any]:
    started = time.monotonic()

    def call(method: str, path: str, **kw: Any) -> Any:
        r = client.request(method, "/api/v1" + path, **kw)
        if not r.is_success:
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:500]}")
        return r.json()["data"]

    rows: list[dict[str, str]] = []
    if sample:
        pid = call("POST", "/projects:sample")["id"]
        doc_count, expected_cases = 6, 20
    else:
        pid = call("POST", "/projects", json={"name": "NASA 공개 사실 검증", "template_id": "builtin-bm25"})["id"]
        doc_count, expected_cases = len(PLANETS), len(PLANETS) * 2
        for name, diameter, orbit in PLANETS:
            filename = f"{name}.md"
            quotes = (f"{name}의 지름은 {diameter} km이다.", f"{name}의 공전 주기는 {orbit}일이다.")
            doc = f"# {name}\n\n" + "\n\n".join(quotes)
            call("POST", f"/projects/{pid}/sources", files={"files": (filename, doc.encode())})
            for prop, quote in zip(("지름은 얼마인가요", "공전 주기는 며칠인가요"), quotes, strict=True):
                rows.append(
                    {
                        "question": f"{name}의 {prop}?",
                        "answerable": "true",
                        "type": "fact",
                        "gold_doc": filename,
                        "gold_quote": quote,
                    }
                )
    base = f"/projects/{pid}"

    def done(jid: str, timeout: float = 120) -> dict[str, Any]:
        def check() -> Any:
            job = call("GET", f"/jobs/{jid}")
            if job["status"] in ("queued", "running"):
                return None
            if job["status"] != "succeeded":
                raise RuntimeError(f"작업 실패: {job['kind']} {job['status']} {job.get('error')}")
            return job

        return wait(check, timeout)

    def parsed() -> bool:
        docs = call("GET", base + "/sources")
        return len(docs) == doc_count and all(doc["status"] == "parsed" for doc in docs)

    wait(parsed)
    done(call("POST", base + "/snapshots", json={})["job_id"])
    dataset = call("POST", base + "/datasets", json={"name": "탐색용 검증 문항"})["id"]
    if sample:
        imported = call("POST", base + f"/datasets/{dataset}:import-sample")
    else:
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        imported = call("POST", base + f"/datasets/{dataset}:import", json={"format": "csv", "text": stream.getvalue()})
    assert imported["added"] == expected_cases and not imported["unresolved_quotes"]
    for case in call("GET", base + f"/datasets/{dataset}/cases"):
        call("PATCH", base + f"/cases/{case['id']}", json={"review_status": "reviewed"})

    versions = []
    results = []
    for top in (1, 5):
        raw = call("GET", "/templates/builtin-bm25")["spec"]
        for node in raw["nodes"]:
            if node["type"] == "retrieve.bm25":
                node["params"]["k"] = top
        draft = call("GET", base + "/pipelines/default/draft")
        call("PUT", base + "/pipelines/default/draft", json=raw, headers={"If-Match": str(draft["etag"])})
        if top == 1:
            done(call("POST", base + "/indexes", json={})["job_id"])
        version = call("POST", base + "/pipelines/default/versions", json={"note": f"BM25 top {top}"})
        versions.append(version["id"])
        body = {"dataset_id": dataset, "version_id": version["id"], "mode": "retrieve", "k": 5}
        preflight = call("POST", base + "/evaluations:preflight", json=body)
        assert not preflight["blockers"]
        evaluation = call("POST", base + "/evaluations", json=body)
        done(evaluation["job_id"])
        report = call("GET", base + "/evaluations/" + evaluation["evaluation_id"])
        assert report["executed"] == report["total"] == expected_cases and not report["partial"]
        assert report["cost"]["tracked_calls"] == 0
        assert report["metrics"]["recall"]["eligible"] > 0
        results.append(
            {
                "retrieval_top": top,
                "config_hash": version["config_hash"],
                "executed": report["executed"],
                "metrics": report["metrics"],
                "latency_ms": report["latency_ms"],
                "cost": report["cost"],
                "failures": report["failures"],
            }
        )
    assert results[0]["metrics"]["recall"]["eligible"] == results[1]["metrics"]["recall"]["eligible"]
    winner = int(results[1]["metrics"]["recall"]["value"] > results[0]["metrics"]["recall"]["value"])
    # 동일 탐색 문항으로 비교: 일반화 성능 또는 held-out 성능으로 표기하지 않는다.
    call("POST", base + f"/pipelines/default/versions/{versions[winner]}:activate")
    export = call("POST", base + "/exports", json={"version_id": versions[winner], "data_policy": "index_only"})
    done(export["job_id"], 300)

    def export_complete() -> Any:
        current = call("GET", base + "/exports/" + export["export_id"])
        if current["status"] in ("verified", "verify_failed", "failed"):
            return current
        return None

    exported = wait(export_complete, 300)
    assert exported["verification"]["status"] == "passed", exported["verification"]
    archive = client.get("/api/v1" + base + "/exports/" + export["export_id"] + "/download")
    assert archive.is_success and archive.content.startswith(b"PK")
    return {
        "domain": "합성 사내 규정" if sample else "NASA 행성 사실(파생 문서)",
        "source": "앱 번들 합성" if sample else SOURCE,
        "documents": doc_count,
        "cases": expected_cases,
        "comparison_scope": "같은 탐색 문항, held-out 아님",
        "runs": results,
        "selected_top": results[winner]["retrieval_top"],
        "export_verification": exported["verification"],
        "seconds": round(time.monotonic() - started, 3),
        "zip_bytes": len(archive.content),
    }


def main(bundle: Path, report: Path) -> None:
    report = report.resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"status": "running", "os": platform.platform(), "domains": [], "user_completion": None}
    try:
        with tempfile.TemporaryDirectory(prefix="rs-installed-") as tmp:
            root = Path(tmp)
            package = root / "installer"
            shutil.copytree(bundle, package)
            t0 = time.monotonic()
            python = install(package, root / "venv")
            record["install_seconds"] = round(time.monotonic() - t0, 3)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = {**os.environ, "RAG_STUDIO_DATA_DIR": str(root / "사용자 데이터"), "RAG_STUDIO_MODE": "local"}
            for key in ("PYTHONPATH", "DATABASE_URL", "VERCEL"):
                env.pop(key, None)
            proc = subprocess.Popen(
                [str(python), "-m", "rag_studio.cli", "--local", "--no-browser", "--port", str(port)],
                cwd=root,
                env=env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
                    health = wait(lambda: client.get("/api/v1/health").json()["data"])
                    assert health["mode"] == "local" and health["db"] == "sqlite"
                    assert "RAG Studio" in client.get("/").text
                    repo_root = Path(__file__).resolve().parents[1]
                    browser_script = repo_root / "frontend" / "scripts" / "release_browser.mjs"
                    browser = subprocess.run(
                        ["node", str(browser_script), str(client.base_url)],
                        check=True,
                        stdout=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        timeout=120,
                    )
                    record["browser"] = json.loads(browser.stdout)
                    record["domains"].append(run_domain(client, sample=True))
                    record["domains"].append(run_domain(client, sample=False))
            finally:
                stop(proc, port)
        record["status"] = "passed"
        print("LOCAL_RELEASE_SMOKE PASS: fresh venv / packaged UI / two domains / independent exports")
    except Exception as exc:
        record["status"] = "failed"
        record["failure"] = type(exc).__name__ + ": " + str(exc)[:600]
        raise
    finally:
        report.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    main(args.bundle.resolve(), args.report)
