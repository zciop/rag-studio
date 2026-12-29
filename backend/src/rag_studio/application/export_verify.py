"""내보내기 독립 실행 검증(P19 '검증 단계'): 새 폴더 · 새 venv · README 명령 · /health·/query · Studio 순위 비교.

단계마다 결과를 저장한다(진행 표시·중단 대비). 단계별 시간 한도는 STEP_TIMEOUT(300초 조각 규칙, CLAUDE.md 9).
실패해도 패키지는 남기고 '검증 실패'로 표시한다(실패 원인 문서화).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..runtime.answer_evidence import LOCATOR_KEYS
from ..storage.files import LocalFileStore
from ..storage.models_data import ExportRow
from . import export_plugin, exports, jobs

STEP_TIMEOUT = 280
SERVER_WAIT = 90


class StepFailed(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


KEY_ENV = re.compile(
    r"(API_KEY|SECRET|SECRET_KEY|ACCESS_KEY|ACCESS_TOKEN|AUTH_TOKEN|PASSWORD)$|^(HF|GH|GITHUB)_TOKEN$", re.I
)


def _clean_env() -> dict[str, str]:
    """Studio 환경이 새어 들어가지 않게: PYTHONPATH·VIRTUAL_ENV·RAG_STUDIO_*·API 키 제거.
    자식 Python의 입출력은 UTF-8로 고정한다(Windows 기본 cp949면 한글 경로가 깨진다)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME")
        and not k.startswith(("RAG_STUDIO_", "RS_EXPORT_"))
        and not KEY_ENV.search(k)
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run(cmd: list[str], cwd: Path, timeout: int = STEP_TIMEOUT) -> str:
    try:
        out = subprocess.run(
            cmd,
            cwd=cwd,
            env=_clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise StepFailed(f"{timeout}초 안에 끝나지 않았어요: {' '.join(cmd[:3])}") from e
    if out.returncode != 0:
        tail = (out.stderr or out.stdout).strip().splitlines()[-6:]
        raise StepFailed(f"명령 실패({out.returncode}): {' '.join(cmd[:3])} — {' / '.join(tail)}")
    return out.stdout


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http(method: str, url: str, body: dict[str, Any] | None = None, timeout: float = 120) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — 127.0.0.1 로컬 검증 서버
        return json.loads(r.read().decode("utf-8"))


def integrity(root: Path, manifest: dict[str, Any]) -> str:
    bad = [
        rel
        for rel, h in manifest["files"].items()
        if not (root / rel).is_file() or hashlib.sha256((root / rel).read_bytes()).hexdigest() != h
    ]
    if bad:
        raise StepFailed(f"manifest와 다른 파일 {len(bad)}개: {', '.join(bad[:3])}")
    return f"파일 {len(manifest['files'])}개 해시 일치"


def plugin_contract(root: Path, export_id: str, manifest: dict[str, Any]) -> str:
    """plugin.json 엄격 검사(F13). plugin을 선언한 패키지에서 plugin.json이 없거나 바뀌면 실패다."""
    if "plugin" not in manifest:  # 이 계약 전에 만든 패키지: 확인하지 않은 것을 통과로 적지 않는다
        return "플러그인 계약 없음(이전 버전에서 만듦)"
    try:
        return export_plugin.check(root, export_id, manifest)
    except export_plugin.PluginInvalid as exc:
        raise StepFailed(f"플러그인 계약 위반 {len(exc.problems)}건: {'; '.join(exc.problems[:3])}") from exc


def install(root: Path) -> str:
    venv = root / ".venv"
    uv = shutil.which("uv")
    if uv:
        _run([uv, "venv", str(venv), "--python", sys.executable, "--quiet"], root)
        _run([uv, "pip", "install", "--python", str(venv_python(venv)), "-r", "requirements.txt", "--quiet"], root)
        how = "uv venv + uv pip install -r requirements.txt"
    else:
        _run([sys.executable, "-m", "venv", str(venv)], root)
        _run([str(venv_python(venv)), "-m", "pip", "install", "-q", "-r", "requirements.txt"], root)
        how = "python -m venv + pip install -r requirements.txt"
    if (root / "prepare_models.py").is_file():
        _run([str(venv_python(venv)), "prepare_models.py"], root)
    where = _run([str(venv_python(venv)), "-c", "import rag_studio, sys; print(rag_studio.__file__)"], root).strip()
    if not Path(where).resolve().is_relative_to(root.resolve()):
        raise StepFailed(f"새 venv가 패키지 밖의 rag_studio를 불러왔어요: {where}")
    return f"{how} · rag_studio = 패키지 안 코드"


def package_contract(root: Path, fixtures: list[dict[str, Any]]) -> str:
    """새 venv에서 rag.py를 실행해 순위·근거 위치·답변·인용이 Studio와 같은지, Studio 없이 도는지 확인한다."""
    python = str(venv_python(root / ".venv"))
    try:
        ran = subprocess.run(
            [python, "rag.py", "verify", "--json"],
            cwd=root,
            env=_clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=STEP_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise StepFailed(f"{STEP_TIMEOUT}초 안에 끝나지 않았어요: rag.py verify") from e
    try:
        out = json.loads(ran.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise StepFailed(f"rag.py verify 실행 실패({ran.returncode}): {ran.stderr.strip()[-300:]}") from e
    if not out["ok"] or ran.returncode != 0 or out["questions"] != len(fixtures):
        kinds = sorted({d["kind"] for d in out["differences"]})
        raise StepFailed(f"Studio와 다른 결과 {len(out['differences'])}개: {', '.join(kinds)}")
    c = out["checked"]
    return (
        f"Studio 없이 실행 · {out['questions']}문항의 순위 {c['ranking']}·근거 위치 {c['evidence']}·"
        f"답변 {c['answer']}·인용 {c['citation']}건 일치"
    )


def sample_run(root: Path, fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    """새 venv의 명령줄로 샘플 질문 하나를 실제로 묻고, 사용자가 따라 할 명령과 결과를 남긴다."""
    python = str(venv_python(root / ".venv"))
    answers = [fx for fx in fixtures if (fx.get("answer_result") or {}).get("answer")]
    kind, question = ("answer", answers[0]["question"]) if answers else ("search", fixtures[0]["question"])
    out = json.loads(_run([python, "rag.py", kind, question, "--json"], root).strip().splitlines()[-1])
    cited = out["citations"] if kind == "answer" else [r["citation"] for r in out["results"]]
    documents = list(dict.fromkeys(str(c["document"]) for c in cited if c.get("document")))
    return {
        "command": f"python rag.py {kind} {json.dumps(question, ensure_ascii=False)} --json",
        "question": question,
        "kind": kind,
        "result": out["answer"] if kind == "answer" else None,
        "count": len(cited),
        "documents": documents[:3],
        "python": python,
    }


def serve_and_compare(root: Path, fixtures: list[dict[str, Any]]) -> tuple[str, str, list[dict[str, Any]]]:
    port = _free_port()
    log = (root / "verify-server.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(venv_python(root / ".venv")), "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=root,
        env=_clean_env(),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + SERVER_WAIT
        health: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise StepFailed("서버가 시작하자마자 종료됐어요 — verify-server.log를 확인하세요")
            try:
                health = _http("GET", f"{base}/health", timeout=5)
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                time.sleep(0.5)
        if not health or not health.get("ok"):
            raise StepFailed(f"{SERVER_WAIT}초 안에 /health가 응답하지 않았어요")
        serve_msg = f"/health ok · 청크 {health['chunks']}개 · 구성 해시 {str(health['config_hash'])[:12]}"
        diffs = []
        for fx in fixtures:
            found = _http("POST", f"{base}/query", {"question": fx["question"]})["candidates"]
            got = [c["chunk_id"] for c in found]
            places = [{"chunk_id": c["chunk_id"], **{k: c["meta"].get(k) for k in LOCATOR_KEYS}} for c in found]
            if got != fx["ranking"]:
                first = next(
                    (i for i, (a, b) in enumerate(zip(got, fx["ranking"], strict=False)) if a != b),
                    min(len(got), len(fx["ranking"])),
                )
                diffs.append(
                    {
                        "question": fx["question"],
                        "first_diff_rank": first + 1,
                        "studio": fx["ranking"][:5],
                        "export": got[:5],
                    }
                )
            elif "evidence" in fx and places != fx["evidence"]:
                diffs.append({"question": fx["question"], "kind": "evidence_location"})
        answer_fixtures = [fx for fx in fixtures if "answer_result" in fx]
        for fx in answer_fixtures:
            try:
                got_answer = _http(
                    "POST", f"{base}/answer", {"question": fx["question"], "include_citation_details": True}
                )
            except (urllib.error.URLError, TimeoutError, ValueError):
                diffs.append({"question": fx["question"], "kind": "answer_endpoint_error"})
                continue
            details = got_answer.pop("citation_details", None)
            if got_answer != fx["answer_result"] or details != fx.get("answer_citations", details):
                diffs.append({"question": fx["question"], "kind": "answer_or_citation"})
        # Limit nondeterministic local LLM verification to two fixed non-test fixtures.
        local_fixtures = [fx for fx in fixtures if "local_answer_evidence" in fx][:2]
        for fx in local_fixtures:
            try:
                got = _http("POST", f"{base}/answer", {"question": fx["question"]}, timeout=85)
                cites = got.get("citations")
                status = got.get("answer_status")
                valid = isinstance(cites, list) and set(cites) <= set(fx["local_answer_evidence"])
                valid = valid and (
                    (status == "answered" and bool(got.get("answer")) and bool(cites))
                    or (status == "abstained" and not got.get("answer") and not cites)
                )
                if not valid:
                    diffs.append({"question": fx["question"], "kind": "local_answer_contract"})
            except (urllib.error.URLError, TimeoutError, ValueError, TypeError):
                diffs.append({"question": fx["question"], "kind": "local_answer_endpoint_error"})
        if health.get("answer_capability") == "external_llm":
            try:
                _http("POST", f"{base}/answer", {"question": "verification", "confirm_paid": True}, timeout=5)
            except urllib.error.HTTPError as exc:
                if exc.code != 403:
                    diffs.append({"question": "verification", "kind": "external_guard_failed"})
            else:
                diffs.append({"question": "verification", "kind": "external_guard_failed"})
        rank_diffs = [d for d in diffs if "first_diff_rank" in d]
        answer_diffs = len(diffs) - len(rank_diffs)
        compare_msg = (
            f"{len(fixtures)}문항 모두 Studio와 검색 순위 일치"
            if not rank_diffs
            else f"{len(fixtures)}문항 중 {len(rank_diffs)}개 검색 순위 불일치"
        )
        if answer_fixtures:
            compare_msg += f" · 추출형 답변·인용 {len(answer_fixtures)}문항 비교, 불일치·오류 {answer_diffs}개"
        if local_fixtures:
            failures = sum(str(d.get("kind", "")).startswith("local_answer") for d in diffs)
            compare_msg += f" · 로컬 생성 인용 계약 {len(local_fixtures)}문항 중 오류 {failures}개 (정답률 아님)"
        if health.get("answer_capability") == "external_llm":
            compare_msg += " · 외부 유료 호출 차단 계약 확인 (실제 API 답변 미검증)"
        return serve_msg, compare_msg, diffs
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def run_verification(files: LocalFileStore, x: ExportRow, save: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """검증 실행. save(verification)는 단계가 끝날 때마다 불러 진행을 기록한다."""
    src = exports.package_dir(files, x)
    work_parent = files.local_dir(x.project_id, f"exports/{x.id}/verify")
    shutil.rmtree(work_parent, ignore_errors=True)
    work_parent.mkdir(parents=True)
    root = work_parent / x.name
    manifest = x.manifest or {}
    steps: list[dict[str, Any]] = [
        s
        for s in (x.verification or {}).get("steps", [])
        if s["key"] in ("generate", "secrets", "private", "raw_text", "plugin")
    ]
    plan = [
        ("copy", "새 폴더로 복사"),
        ("integrity", "파일 해시 확인"),
        ("venv", "새 venv 설치(README 명령)"),
        ("contract", "명령줄·파이썬으로 같은 결과 확인"),
        ("serve", "/health · /query"),
        ("compare", "Studio 순위와 비교"),
    ]
    result: dict[str, Any] = {
        "status": "running",
        "steps": steps + [{"key": k, "label": lbl, "status": "pending"} for k, lbl in plan],
    }
    save(result)

    def done(key: str, status: str, message: str, seconds: float, extra: dict[str, Any] | None = None) -> None:
        for st in result["steps"]:
            if st["key"] == key:
                st.update({"status": status, "message": message, "seconds": round(seconds, 1), **(extra or {})})
        save(result)

    fixtures = json.loads((src / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]
    for key, _ in plan:
        t0 = time.monotonic()
        try:
            if key == "copy":
                shutil.copytree(src, root, ignore=shutil.ignore_patterns("__pycache__", ".venv"))
                done(key, "ok", f"{root}", time.monotonic() - t0)
            elif key == "integrity":
                checked = integrity(root, manifest)
                done(key, "ok", f"{checked} · {plugin_contract(root, x.id, manifest)}", time.monotonic() - t0)
            elif key == "venv":
                done(key, "ok", install(root), time.monotonic() - t0)
            elif key == "contract":
                if (root / "rag.py").is_file():
                    same = package_contract(root, fixtures)
                    done(key, "ok", same, time.monotonic() - t0, {"sample": sample_run(root, fixtures)})
                else:  # 비교하지 않은 것을 통과로 적지 않는다
                    done(key, "skipped", "이 패키지에는 rag.py가 없어요(이전 버전에서 만듦)", 0.0)
            elif key == "serve":
                serve_msg, compare_msg, diffs = serve_and_compare(root, fixtures)
                done("serve", "ok", serve_msg, time.monotonic() - t0)
                done("compare", "fail" if diffs else "ok", compare_msg, 0.0, {"diffs": diffs} if diffs else None)
                if diffs:
                    raise StepFailed(compare_msg)
                break
        except StepFailed as e:
            if not any(st["key"] == key and st["status"] == "fail" for st in result["steps"]):
                done(key, "fail", e.message, time.monotonic() - t0)
            for st in result["steps"]:
                if st["status"] == "pending":
                    st.update({"status": "skipped", "message": "앞 단계 실패로 건너뜀"})
            result["status"] = "failed"
            result["failed_step"] = key
            save(result)
            return result
    result["status"] = "passed"
    result["verified_dir"] = str(root)
    save(result)
    return result


@jobs.handler("export.verify")
def _verify(ctx: jobs.JobContext) -> None:
    files = ctx.files
    assert isinstance(files, LocalFileStore)
    xid = ctx.params["export_id"]
    with ctx.db.session() as s:
        x = s.get(ExportRow, xid)
        assert x is not None
        s.expunge(x)

    def save(v: dict[str, Any]) -> None:
        with ctx.db.session() as s2:
            row = s2.get(ExportRow, xid)
            assert row is not None
            row.verification = json.loads(json.dumps(v))
            if v["status"] in ("passed", "failed"):
                row.status = "verified" if v["status"] == "passed" else "verify_failed"

    res = run_verification(files, x, save)
    ctx.event(
        "log", f"독립 실행 검증 {'통과' if res['status'] == 'passed' else '실패: ' + str(res.get('failed_step'))}"
    )
