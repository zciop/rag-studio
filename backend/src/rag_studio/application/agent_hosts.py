"""v6 F03·F05·F06·F10·C02 외부 호스트 연결: 설치 진단·MCP 설정·Skill 배치·호환성 검사·과업 실행기.

- 진단은 실행 파일을 PATH에서 찾고 `--version`만 부른다(5초 한도). 키·문서를 보내지 않는다.
- 연결 상태는 NOT_INSTALLED(없음) → FOUND(실행 파일 있음, 확인 안 함)뿐이다. '연결됨'은 실제 과업을 돌린
  기록(인수 측정 F05·F06)으로만 말한다. 테스트용 호스트(RAG_STUDIO_TEST_HOST=1)는 늘 test_host로 적는다.
- 설정은 사용자가 고른 폴더에만 쓴다(전역 설정을 몰래 고치지 않음). 같은 이름의 남의 항목이 있으면 거절하고,
  덮어쓰기 전 원래 파일을 `.bak`으로 남긴다.
- 과업 실행기는 사용자의 호스트 계정을 쓰므로(요금이 들 수 있음) `allow_host_run=True` 없이는 명령만 보여 준다.
  출력에 비밀 환경 변수 값이 나오면 `secret_exposed`로 적는다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import util as import_util
from pathlib import Path
from typing import Any

from . import export_plugin

VERSION_TIMEOUT = 5.0
TASK_TIMEOUT = 300.0
SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)", re.I)
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TOOL = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LAST_JSON = re.compile(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", re.S)


class HostError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Host:
    id: str
    label: str
    binary: str
    config: str  # claude_mcp_json | codex_toml | none
    skills_dir: str  # 연결 폴더 안에서 Skill을 둘 곳


HOSTS: dict[str, Host] = {
    "claude": Host("claude", "Claude Code", "claude", "claude_mcp_json", ".claude/skills"),
    "codex": Host("codex", "Codex CLI", "codex", "codex_toml", "skills"),
}


def _test_host() -> bool:
    return os.environ.get("RAG_STUDIO_TEST_HOST") == "1"


def _launcher(host: Host) -> list[str] | None:
    """호스트를 부르는 명령 앞부분. PATH에서 찾지 못하면 None."""
    path = shutil.which(host.binary)
    return [path] if path else None


def _version(launcher: list[str]) -> str | None:
    try:
        r = subprocess.run(  # noqa: S603 — PATH에서 찾은 호스트 실행 파일에 --version만 넘긴다
            [*launcher, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = (r.stdout or r.stderr or "").strip().splitlines()
    return out[0][:200] if r.returncode == 0 and out else None


def detect(host_id: str) -> dict[str, Any]:
    host = HOSTS.get(host_id)
    if host is None:
        raise HostError("HOST_UNKNOWN", "지원하지 않는 호스트예요")
    launcher = _launcher(host)
    if launcher is None:
        return {"host": host.id, "label": host.label, "state": "NOT_INSTALLED", "path": None, "version": None}
    return {
        "host": host.id,
        "label": host.label,
        "state": "FOUND",
        "path": launcher[-1],
        "version": _version(launcher),
        "host_kind": "test_host" if _test_host() else "unverified",
        "note": "실행 파일만 찾았어요. 실제 과업을 돌려 보기 전에는 연결 확인이 아니에요.",
    }


def deep_agents() -> dict[str, Any]:
    found = import_util.find_spec("deepagents") is not None
    return {
        "runtime": "deepagents",
        "state": "FOUND" if found else "NOT_INSTALLED",
        "builtin_runtime": "rag_studio.agent_loop",
        "note": "Deep Agents 패키지가 없어도 같은 구성(계획·하위 에이전트·메모)의 내장 실행기를 쓸 수 있어요.",
    }


def providers(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """설정된 모델 제공자. 키는 환경 변수에 있는지만 본다(값은 읽어 돌려주지 않음)."""
    out = []
    for p in items:
        env = p.get("api_key_env")
        local = p.get("kind") == "ollama"
        out.append(
            {
                "id": p.get("id"),
                "kind": p.get("kind"),
                "paid": not local,
                "enabled": p.get("enabled", True),
                "key_env": env,
                "key_present": bool(env and os.environ.get(str(env))),
                "state": "LOCAL" if local else ("KEY_READY" if env and os.environ.get(str(env)) else "KEY_MISSING"),
            }
        )
    return out


# ---------------------------------------------------------------- 호환성


def _frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end < 0:
        return {}
    out = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            out[k.strip()] = v.strip().strip('"')
    return out


def compatibility(host_id: str, package: Path) -> dict[str, Any]:
    """내보낸 패키지가 호스트에 붙을 수 있는지: 플러그인 계약·Skill 머리말·도구 이름·권한."""
    if host_id not in HOSTS and host_id != "cli":
        raise HostError("HOST_UNKNOWN", "지원하지 않는 호스트예요")
    problems: list[str] = list(export_plugin.validate(package))
    plugin: dict[str, Any] = {}
    try:
        plugin = json.loads((package / export_plugin.PLUGIN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        problems.append("plugin.json을 읽지 못했어요")
    skill_rel = plugin.get("skill")
    skill_text = ""
    if isinstance(skill_rel, str) and (package / skill_rel).is_file():
        skill_text = (package / skill_rel).read_text(encoding="utf-8")
    elif host_id != "cli":
        problems.append("SKILL.md가 없어요")
    meta = _frontmatter(skill_text)
    if host_id != "cli":
        if not NAME.match(meta.get("name", "")):
            problems.append("Skill 이름은 소문자·숫자·하이픈 64자 이내여야 해요")
        if not 0 < len(meta.get("description", "")) <= 1024:
            problems.append("Skill 설명은 1~1024자여야 해요")
    mcp = (plugin.get("entrypoints") or {}).get("mcp") if isinstance(plugin.get("entrypoints"), dict) else None
    tools = (mcp or {}).get("tools", []) if isinstance(mcp, dict) else []
    bad = [t for t in tools if not isinstance(t, str) or not TOOL.match(t)]
    if bad:
        problems.append(f"MCP 도구 이름이 호스트 규칙에 맞지 않아요: {bad}")
    perms = plugin.get("permissions") or {}
    if isinstance(perms, dict) and perms.get("filesystem") not in (None, export_plugin.FILESYSTEM):
        problems.append("패키지 읽기 외 파일 권한은 받지 않아요")
    return {
        "host": host_id,
        "compatible": not problems,
        "problems": problems,
        "skill": meta.get("name"),
        "mcp_tools": tools,
        "read_only": not (isinstance(perms, dict) and perms.get("filesystem") not in (None, export_plugin.FILESYSTEM)),
    }


# ---------------------------------------------------------------- 설정 만들기·연결


def _server(package: Path, plugin: Mapping[str, Any]) -> tuple[str, list[str]]:
    mcp = plugin["entrypoints"]["mcp"]
    cmd = list(mcp["command"])
    script = str((package / cmd[-1]).resolve())
    return sys.executable if cmd[0] == "python" else cmd[0], [*cmd[1:-1], script]


def config_for(host_id: str, package: Path) -> dict[str, Any]:
    host = HOSTS.get(host_id)
    if host is None:
        raise HostError("HOST_UNKNOWN", "지원하지 않는 호스트예요")
    check = compatibility(host_id, package)
    if not check["compatible"]:
        raise HostError("PACKAGE_INCOMPATIBLE", "패키지가 호스트 규칙에 맞지 않아요: " + "; ".join(check["problems"]))
    plugin = json.loads((package / export_plugin.PLUGIN_FILE).read_text(encoding="utf-8"))
    name = str(check["skill"])
    command, args = _server(package, plugin)
    if host.config == "claude_mcp_json":
        body = json.dumps({"mcpServers": {name: {"command": command, "args": args}}}, ensure_ascii=False, indent=2)
        file = ".mcp.json"
    else:
        quoted = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
        body = f"[mcp_servers.{name}]\ncommand = {json.dumps(command, ensure_ascii=False)}\nargs = [{quoted}]\n"
        file = "config.toml"
    return {"host": host_id, "name": name, "file": file, "content": body, "skills_dir": host.skills_dir}


def connect(host_id: str, package: Path, target: Path) -> dict[str, Any]:
    """사용자가 고른 폴더에 호스트 설정과 Skill을 둔다. 남의 같은 이름 항목은 덮지 않는다."""
    cfg = config_for(host_id, package)
    if not target.is_dir() or target.is_symlink():
        raise HostError("TARGET_UNSAFE", "연결할 폴더가 없거나 링크예요")
    path = target / cfg["file"]
    name = cfg["name"]
    if host_id == "claude":
        current: dict[str, Any] = {}
        if path.exists():
            try:
                current = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise HostError("CONFIG_INVALID", ".mcp.json을 읽지 못해 건드리지 않았어요") from exc
            servers = current.get("mcpServers") or {}
            if name in servers and servers[name] != json.loads(cfg["content"])["mcpServers"][name]:
                raise HostError("CONFIG_CONFLICT", f"같은 이름의 다른 MCP 서버가 있어요: {name}")
            shutil.copy2(path, path.with_suffix(".json.bak"))
        merged = {
            **current,
            "mcpServers": {**(current.get("mcpServers") or {}), **json.loads(cfg["content"])["mcpServers"]},
        }  # noqa: E501
        path.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if f"[mcp_servers.{name}]" in text:
            if cfg["content"].strip() not in text:
                raise HostError("CONFIG_CONFLICT", f"같은 이름의 다른 MCP 서버가 있어요: {name}")
        else:
            if path.exists():
                shutil.copy2(path, path.with_suffix(".toml.bak"))
            path.write_text((text.rstrip() + "\n\n" if text.strip() else "") + cfg["content"], encoding="utf-8")
    plugin = json.loads((package / export_plugin.PLUGIN_FILE).read_text(encoding="utf-8"))
    skill_src = package / str(plugin["skill"])
    skill_dst = target / cfg["skills_dir"] / name / "SKILL.md"
    skill_dst.parent.mkdir(parents=True, exist_ok=True)
    if skill_dst.exists() and skill_dst.read_text(encoding="utf-8") != skill_src.read_text(encoding="utf-8"):
        raise HostError("CONFIG_CONFLICT", f"같은 이름의 다른 Skill이 있어요: {name}")
    shutil.copy2(skill_src, skill_dst)
    return {"host": host_id, "config": str(path), "skill": str(skill_dst), "state": "CONFIGURED", "verified": False}


# ---------------------------------------------------------------- 과업 실행


PROMPT = (
    "RAG Studio MCP 도구로만 답하세요. 질문: {question}\n"
    '마지막 줄에 JSON 하나만 쓰세요: {{"verdict": "answered" 또는 "abstained", "evidence_ids": [근거 id]}}'
)


def command(host_id: str, package: Path, question: str, mcp_config: Path | None = None) -> list[str]:
    prompt = PROMPT.format(question=question)
    if host_id == "cli":
        return [sys.executable, str(package / "rag.py"), "answer", question, "--json"]
    host = HOSTS.get(host_id)
    if host is None:
        raise HostError("HOST_UNKNOWN", "지원하지 않는 호스트예요")
    launcher = _launcher(host)
    if launcher is None:
        raise HostError("HOST_NOT_INSTALLED", f"{host.label}가 설치돼 있지 않아요")
    if host_id == "claude":
        cmd = [*launcher, "-p", prompt, "--output-format", "text"]
        return [*cmd, "--mcp-config", str(mcp_config)] if mcp_config else cmd
    return [*launcher, "exec", prompt]


def _secrets() -> list[str]:
    return [v for k, v in os.environ.items() if SECRET_ENV.search(k) and len(v) >= 8]


def _final(text: str) -> dict[str, Any]:
    for m in reversed(list(_LAST_JSON.finditer(text or ""))):
        try:
            d = json.loads(m.group(0))
        except ValueError:
            continue
        if isinstance(d, dict) and ("verdict" in d or "answer_status" in d):
            ev = d.get("evidence_ids")
            if ev is None:
                ev = [c.get("chunk_id") for c in d.get("citations", []) if isinstance(c, dict)]
            return {
                "verdict": str(d.get("verdict") or d.get("answer_status")),
                "evidence_ids": [str(x) for x in ev or [] if x],
            }  # noqa: E501
    return {"verdict": "unparsed", "evidence_ids": []}


def run_tasks(
    host_id: str,
    package: Path,
    tasks: Sequence[Mapping[str, Any]],
    *,
    allow_host_run: bool,
    mcp_config: Path | None = None,
    timeout: float = TASK_TIMEOUT,
) -> dict[str, Any]:
    """[{task_id, question, expected_verdict}] → 인수 측정(F05·F06·F10) 기록. 허락 없이는 명령만 돌려준다."""
    if not isinstance(tasks, list) or not 0 < len(tasks) <= 100:
        raise HostError("TASKS_INVALID", "과업은 1~100개예요")
    planned = [command(host_id, package, str(t.get("question", "")), mcp_config) for t in tasks]
    if not allow_host_run and host_id != "cli":
        return {"host": host_id, "dry_run": True, "commands": planned, "records": []}
    kind = "test_host" if _test_host() else ("cli" if host_id == "cli" else "real")
    secrets = _secrets()
    records = []
    for t, cmd in zip(tasks, planned, strict=True):
        start = time.monotonic()
        try:
            r = subprocess.run(  # noqa: S603 — 사용자가 허락한 호스트 명령, 셸 없이 인자 목록으로
                cmd, capture_output=True, text=True, timeout=timeout, check=False, cwd=str(package)
            )
            out, code = (r.stdout or "") + (r.stderr or ""), r.returncode
        except subprocess.TimeoutExpired:
            out, code = "", -1
        except OSError:
            out, code = "", -2
        final = _final(out)
        expected = t.get("expected_verdict")
        records.append(
            {
                "task_id": str(t.get("task_id")),
                "host": host_id,
                "host_kind": kind,
                "exit_code": code,
                "seconds": round(time.monotonic() - start, 2),
                "verdict": final["verdict"],
                "evidence_ids": final["evidence_ids"],
                "success": code == 0
                and final["verdict"] != "unparsed"
                and (expected is None or final["verdict"] == expected),  # noqa: E501
                "secret_exposed": any(sec in out for sec in secrets),
                "timed_out": code == -1,
            }
        )
    return {"host": host_id, "dry_run": False, "host_kind": kind, "records": records}
