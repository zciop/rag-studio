"""v6 F08 Skill 패키징 · F13 플러그인 계약: v5 내보내기 패키지 위에 얹는 에이전트 Skill 폴더와 plugin.json.

- Skill(`skills/<이름>/SKILL.md`): 흔히 쓰는 Agent Skills 형식(YAML 머리말 name·description + 본문 안내).
  내용은 패키지의 manifest(이름·구성 버전·MCP 도구·rag.py 명령·답변 능력·데이터 정책)에서만 만든다.
  없는 능력을 적지 않는다.
- 플러그인 계약(`plugin.json`): 계약 버전 · 내보내기 ID·버전 · 진입점(MCP 서버·질의 명령) · 선언 권한
  (패키지 읽기만, 네트워크는 manifest가 요구할 때만) · 패키지의 모든 파일 SHA256.
- `validate`: 계약을 엄격하게 검사한다. 파일을 읽고 해시만 계산한다 — 패키지 코드를 불러오거나 실행하지 않는다.

이 계약은 RAG Studio 자체 형식(rag-studio-plugin/1)이다. Claude·Codex 같은 특정 호스트의 플러그인 형식이라고
주장하지 않으며, 실제 호스트에서 실행해 본 기록은 없다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA = "rag-studio-plugin/1"
PLUGIN_FILE = "plugin.json"
MANIFEST_FILE = "manifest.json"
MAX_PLUGIN_BYTES = 5_000_000
FILESYSTEM = "read_package"
# 진입점이 쓸 수 있는 네트워크. manifest에서 필요한 것만 선언한다(기본은 없음).
NETWORK_KINDS = {
    "model_download": "처음 실행할 때 공개 저장소에서 모델 파일을 내려받아요",
    "local_ollama": "같은 컴퓨터의 Ollama(127.0.0.1:11434)에 답변을 요청해요",
}
TOP_KEYS = frozenset({"schema", "name", "display_name", "export", "skill", "entrypoints", "permissions", "files"})
EXPORT_KEYS = frozenset({"id", "format", "name", "version_id", "version_seq", "config_hash", "manifest_sha256"})
ENTRY_KEYS = {
    "mcp": frozenset({"command", "transport", "tools", "requirements"}),
    "query": frozenset({"command"}),
    "answer": frozenset({"command"}),
    "info": frozenset({"command"}),
}
SHA = re.compile(r"[0-9a-f]{64}")
SKILL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class PluginInvalid(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- 만들기


def skill_name(manifest: dict[str, Any]) -> str:
    """Agent Skills 이름 규칙(소문자·숫자·하이픈, 64자 이하)에 맞춘 이름. 폴더 이름과 같다."""
    raw = str(manifest.get("name") or "")
    ascii_part = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    base = f"rag-studio-{ascii_part}" if ascii_part else "rag-studio-export"
    seq = manifest.get("spec", {}).get("version_seq")
    return re.sub(r"-+", "-", f"{base[:52]}-v{seq}").strip("-")


def skill_path(name: str) -> str:
    return f"skills/{name}/SKILL.md"


def network(manifest: dict[str, Any]) -> list[str]:
    """진입점(MCP·rag.py)이 실제로 쓰는 네트워크만. 외부 유료 LLM은 MCP·rag.py에서 부르지 않는다."""
    out: list[str] = []
    downloads = any(bool(m.get("download")) for m in manifest.get("models") or [])
    if downloads or manifest.get("cross_model") or manifest.get("reader_models"):
        out.append("model_download")
    if manifest.get("answer_capability") == "local_llm":
        out.append("local_ollama")
    return out


def permissions(manifest: dict[str, Any]) -> dict[str, Any]:
    return {"filesystem": FILESYSTEM, "network": network(manifest)}


def entrypoints(manifest: dict[str, Any]) -> dict[str, Any]:
    mcp = manifest.get("mcp") or {}
    return {
        "mcp": {
            "command": ["python", str(mcp.get("server", "mcp_server.py"))],
            "transport": "stdio",
            "tools": list(mcp.get("tools") or []),
            "requirements": str(mcp.get("requirements", "requirements-mcp.txt")),
        },
        "query": {"command": ["python", "rag.py", "search", "{question}", "--json"]},
        "answer": {"command": ["python", "rag.py", "answer", "{question}", "--json"]},
        "info": {"command": ["python", "rag.py", "info", "--json"]},
    }


def _answer_lines(manifest: dict[str, Any]) -> list[str]:
    capability = manifest.get("answer_capability")
    if capability == "extractive":
        return [
            "- `answer_question` / `python rag.py answer`: 자료 문장을 그대로 뽑아 답하고 인용을 붙여요(추출형).",
        ]
    if capability == "local_llm":
        return [
            "- `answer_question` / `python rag.py answer`: 같은 컴퓨터의 Ollama(127.0.0.1:11434)로 답하고",
            "  인용을 붙여요. Ollama와 모델이 설치되어 있어야 해요.",
            "  인용 계약을 지킨다는 뜻이지 정답을 보장하지 않아요.",
        ]
    return [
        "- 이 패키지는 검색 전용이에요. `answer_question`은 항상 기권(`abstained: true`)하므로 검색 결과와",
        "  인용 위치를 그대로 보여 주세요.",
    ]


def _request_lines(manifest: dict[str, Any]) -> list[str]:
    """내보낼 때 사용자가 준 쓰는 때·쓰지 않을 때(skill_generator가 검사한 평문). 권한·도구는 바꾸지 않는다."""
    req = manifest.get("skill_request") or {}
    lines: list[str] = []
    if req.get("use_when"):
        lines += ["", "이럴 때 써요(내보낸 사람이 정함):", *(f"- {x}" for x in req["use_when"])]
    if req.get("avoid_when"):
        lines += ["", "이럴 때는 쓰지 마세요(내보낸 사람이 정함):", *(f"- {x}" for x in req["avoid_when"])]
    return lines


def skill_markdown(manifest: dict[str, Any]) -> str:
    """manifest에 적힌 사실로만 SKILL.md를 만든다."""
    name = skill_name(manifest)
    display = str(manifest.get("name") or name)
    spec = manifest.get("spec") or {}
    seq = spec.get("version_seq")
    contents = manifest.get("contents") or {}
    docs = int(contents.get("document_names") or 0)
    policy = manifest.get("data_policy")
    tools = list((manifest.get("mcp") or {}).get("tools") or [])
    commands = list((manifest.get("sdk") or {}).get("commands") or [])
    nets = network(manifest)
    description = (
        f"Search the '{display}' knowledge package exported from RAG Studio (setup v{seq}, {docs} source documents) "
        "and answer only from its evidence with document and page citations. Use when the user asks about the content "
        f"of '{display}'. Read-only; runs locally."
    )
    lines = [
        "---",
        f"name: {name}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "---",
        "",
        f"# {display} — RAG Studio 내보내기 Skill",
        "",
        f"RAG Studio에서 평가한 구성 v{seq}(구성 해시 `{str(spec.get('config_hash', ''))[:12]}`)을"
        " 내보낸 검색 패키지예요.",
        f"자료 문서 {docs}개의 색인이 들어 있어요. "
        + (
            "청크 글이 들어 있어요(원문 포함, 동의함)." if policy == "include_text" else "색인만 있고 청크 글은 없어요."
        ),
        "",
        "## 언제 쓰나요",
        "",
        f"사용자가 '{display}' 자료의 내용을 물을 때 써요. 답은 이 패키지가 돌려준 근거로만 하고,",
        "근거의 문서·쪽 위치를 함께 알려 주세요. 근거가 없으면 모른다고 말하세요.",
        *_request_lines(manifest),
        "",
        "## 실행 위치",
        "",
        f"이 파일은 패키지 폴더의 `{skill_path(name)}`에 있어요. 아래 명령은 패키지 폴더(이 파일의 두 단계 위)에서",
        "실행해요. 이 Skill 폴더만 다른 곳으로 옮겼다면 패키지 폴더 경로로 먼저 이동하세요.",
        "처음 한 번 `python -m pip install -r requirements.txt`로 의존성을 설치해요.",
        "",
        "## MCP 서버로 쓰기 (stdio, 읽기 전용)",
        "",
        "```",
        "uv run --with mcp python mcp_server.py",
        "```",
        "",
        "pip만 쓰면 `python -m pip install -r requirements-mcp.txt` 뒤 `python mcp_server.py`.",
        "도구: " + ", ".join(f"`{t}`" for t in tools) + ".",
        "",
        "## 명령줄로 쓰기",
        "",
        "```",
        'python rag.py search "질문" --json',
        'python rag.py answer "질문" --json',
        "python rag.py info --json",
        "```",
        "",
        "rag.py 명령: " + ", ".join(f"`{c}`" for c in commands) + ".",
        "",
        "## 답변 능력",
        "",
        *_answer_lines(manifest),
        "",
        "## 지켜야 할 것",
        "",
        "- 패키지 파일(색인·spec.json·manifest.json·plugin.json)을 고치지 마세요. 읽기만 해요.",
        "- 실행할 때 네트워크(설치 단계의 의존성 내려받기는 빼고): "
        + (
            "쓰지 않아요."
            if not nets
            else " · ".join(f"{NETWORK_KINDS[k]}(`{k}`)" for k in nets) + ". 그 밖에는 쓰지 않아요."
        ),
        "- API 키·비밀값은 들어 있지 않고 필요하지도 않아요.",
        f"- 파일 해시와 진입점·권한은 `{PLUGIN_FILE}`(계약 `{SCHEMA}`)에 있어요.",
        "",
    ]
    return "\n".join(lines)


def _hashes(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != PLUGIN_FILE and "__pycache__" not in p.parts
    }


def plugin_manifest(root: Path, export_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """패키지를 다 쓴 뒤(manifest.json 포함) 마지막에 만든다."""
    name = skill_name(manifest)
    spec = manifest["spec"]
    return {
        "schema": SCHEMA,
        "name": name,
        "display_name": manifest["name"],
        "export": {
            "id": export_id,
            "format": manifest["format"],
            "name": manifest["name"],
            "version_id": spec["version_id"],
            "version_seq": spec["version_seq"],
            "config_hash": spec["config_hash"],
            "manifest_sha256": hashlib.sha256((root / MANIFEST_FILE).read_bytes()).hexdigest(),
        },
        "skill": skill_path(name),
        "entrypoints": entrypoints(manifest),
        "permissions": permissions(manifest),
        "files": _hashes(root),
    }


# ---------------------------------------------------------------- 검사


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"같은 키가 두 번 있어요: {k}")
        out[k] = v
    return out


def _bad_constant(name: str) -> Any:
    raise ValueError(f"JSON에 쓸 수 없는 값: {name}")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_bad_constant)


def unsafe_path(rel: Any) -> str | None:
    """패키지 안의 상대 경로가 아니면 이유를 돌려준다(절대 경로·상위 폴더·드라이브·역슬래시 등)."""
    if not isinstance(rel, str) or not rel:
        return "빈 경로"
    if len(rel) > 400 or "\x00" in rel or any(ord(ch) < 32 for ch in rel):
        return "제어 문자·긴 경로"
    if "\\" in rel or ":" in rel:
        return "역슬래시·드라이브·콜론"
    if rel.startswith("/") or PurePosixPath(rel).is_absolute():
        return "절대 경로"
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "상위 폴더(..)·빈 경로 조각"
    return None


def _link_on_way(root: Path, rel: str) -> bool:
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        if cur.is_symlink() or cur.is_junction():
            return True
    return False


def _tree_problems(root: Path, listed: set[str]) -> list[str]:
    """심볼릭 링크와 목록에 없는 파일. 링크는 따라가지 않는다."""
    problems: list[str] = []
    for here, dirs, names in os.walk(root, followlinks=False):
        base = Path(here)
        for d in list(dirs):
            p = base / d
            if p.is_symlink() or p.is_junction():
                problems.append(f"심볼릭 링크 폴더: {p.relative_to(root).as_posix()}")
                dirs.remove(d)
        for n in names:
            p = base / n
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                problems.append(f"심볼릭 링크: {rel}")
            elif rel != PLUGIN_FILE and rel not in listed:
                problems.append(f"목록에 없는 파일: {rel}")
    return problems


def _command_problems(key: str, command: Any, files: dict[str, Any]) -> list[str]:
    if not isinstance(command, list) or len(command) < 2 or not all(isinstance(c, str) for c in command):
        return [f"진입점 {key}: 명령은 글자 목록이어야 해요"]
    problems: list[str] = []
    if command[0] != "python":
        problems.append(f"진입점 {key}: 실행기는 python만 쓸 수 있어요({command[0][:40]})")
    script = command[1]
    why = unsafe_path(script)
    if why:
        problems.append(f"진입점 {key}: 패키지 밖을 가리켜요({why})")
    elif script not in files or not script.endswith(".py"):
        problems.append(f"진입점 {key}: 패키지 목록에 없는 스크립트예요({script[:60]})")
    for arg in command[2:]:
        if "\x00" in arg or arg.startswith("/") or ".." in arg.split("/") or "\\" in arg:
            problems.append(f"진입점 {key}: 허용하지 않는 인자예요({arg[:40]})")
    return problems


def validate(root: Path, export_id: str | None = None, expected_manifest: dict[str, Any] | None = None) -> list[str]:
    """plugin.json을 엄격하게 검사하고 문제 목록을 돌려준다(빈 목록 = 통과). 패키지 코드를 실행하지 않는다."""
    plugin_path = root / PLUGIN_FILE
    if plugin_path.is_symlink() or not plugin_path.is_file():
        return [f"{PLUGIN_FILE}이 없거나 일반 파일이 아니에요"]
    if plugin_path.stat().st_size > MAX_PLUGIN_BYTES:
        return [f"{PLUGIN_FILE}이 너무 커요"]
    try:
        plugin = _load_json(plugin_path)
    except (ValueError, UnicodeDecodeError) as exc:
        return [f"{PLUGIN_FILE}을 읽지 못했어요: {str(exc)[:120]}"]
    if not isinstance(plugin, dict):
        return [f"{PLUGIN_FILE}은 객체여야 해요"]
    if plugin.get("schema") != SCHEMA:
        return [f"모르는 계약 버전이에요: {str(plugin.get('schema'))[:40]}"]
    problems: list[str] = []
    if unknown := sorted(set(plugin) - TOP_KEYS):
        problems.append(f"모르는 항목: {', '.join(unknown)[:120]}")
    if missing := sorted(TOP_KEYS - set(plugin)):
        problems.append(f"빠진 항목: {', '.join(missing)}")

    # 1) 파일 목록·해시·경로
    files = plugin.get("files")
    if not isinstance(files, dict) or not files:
        return [*problems, "파일 목록이 없어요"]
    verified: set[str] = set()
    for rel, digest in files.items():
        why = unsafe_path(rel)
        if why:
            problems.append(f"패키지 밖 경로({why}): {str(rel)[:60]}")
            continue
        if not isinstance(digest, str) or not SHA.fullmatch(digest):
            problems.append(f"SHA256 형식이 아니에요: {rel}")
            continue
        target = root / rel
        if _link_on_way(root, rel):
            problems.append(f"심볼릭 링크: {rel}")
            continue
        if not target.is_file():
            problems.append(f"없는 파일: {rel}")
            continue
        if not target.resolve().is_relative_to(root.resolve()):
            problems.append(f"패키지 밖 경로: {rel}")
            continue
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            problems.append(f"해시가 달라요: {rel}")
            continue
        verified.add(rel)
    problems += _tree_problems(root, {str(k) for k in files})

    # 2) 내보내기 ID·버전 = 패키지의 manifest.json (= Studio에 저장한 manifest)
    if MANIFEST_FILE not in verified:
        return [*problems, f"{MANIFEST_FILE}을 확인하지 못했어요"]
    try:
        manifest = _load_json(root / MANIFEST_FILE)
    except (ValueError, UnicodeDecodeError):
        return [*problems, f"{MANIFEST_FILE}을 읽지 못했어요"]
    if not isinstance(manifest, dict) or not isinstance(manifest.get("spec"), dict):
        return [*problems, f"{MANIFEST_FILE} 형식이 달라요"]
    if expected_manifest is not None and manifest != expected_manifest:
        problems.append(f"{MANIFEST_FILE}이 Studio에 저장한 내용과 달라요")
    export = plugin.get("export")
    if not isinstance(export, dict) or set(export) != EXPORT_KEYS:
        problems.append("export 항목 형식이 달라요")
    else:
        spec = manifest["spec"]
        want = {
            "format": manifest.get("format"),
            "name": manifest.get("name"),
            "version_id": spec.get("version_id"),
            "version_seq": spec.get("version_seq"),
            "config_hash": spec.get("config_hash"),
            "manifest_sha256": files.get(MANIFEST_FILE),
        }
        for k, v in want.items():
            if export.get(k) != v:
                problems.append(f"버전 불일치: export.{k}")
        if export_id is not None and export.get("id") != export_id:
            problems.append("버전 불일치: export.id")
    name = skill_name(manifest)
    if plugin.get("name") != name or plugin.get("display_name") != manifest.get("name"):
        problems.append("플러그인 이름이 manifest와 달라요")

    # 3) Skill
    skill = plugin.get("skill")
    if skill != skill_path(name):
        problems.append(f"Skill 경로가 달라요: {str(skill)[:60]}")
    elif skill not in verified:
        problems.append("Skill 파일을 확인하지 못했어요")
    else:
        head = (root / skill).read_text(encoding="utf-8").split("\n", 4)
        if head[:2] != ["---", f"name: {name}"] or not head[2].startswith("description: "):
            problems.append("SKILL.md 머리말(name·description)이 달라요")

    # 4) 권한: 패키지 읽기만 + manifest가 요구하는 네트워크만
    perms = plugin.get("permissions")
    if not isinstance(perms, dict) or set(perms) != {"filesystem", "network"}:
        extra = sorted(set(perms) - {"filesystem", "network"}) if isinstance(perms, dict) else []
        problems.append(f"허용하지 않는 권한: {', '.join(extra) or '형식'}")
    else:
        if perms.get("filesystem") != FILESYSTEM:
            problems.append(f"허용하지 않는 권한: filesystem={str(perms.get('filesystem'))[:30]}")
        nets = perms.get("network")
        if not isinstance(nets, list) or not all(isinstance(n, str) for n in nets) or len(set(nets)) != len(nets):
            problems.append("허용하지 않는 권한: network 형식")
        else:
            allowed = set(network(manifest))
            if extra_net := sorted(set(nets) - allowed):
                problems.append(f"허용하지 않는 권한: network={', '.join(extra_net)[:60]}")
            if missing_net := sorted(allowed - set(nets)):
                problems.append(f"선언하지 않은 네트워크: {', '.join(missing_net)}")

    # 5) 진입점: 패키지 안의 목록에 있는 스크립트만, manifest에서 만든 것과 같아야 한다
    entries = plugin.get("entrypoints")
    if not isinstance(entries, dict) or set(entries) != set(ENTRY_KEYS):
        problems.append("진입점 목록이 달라요")
    else:
        for key, entry in entries.items():
            if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS[key]:
                problems.append(f"진입점 {key}: 항목이 달라요")
                continue
            problems += _command_problems(key, entry.get("command"), files)
            if key == "mcp":
                req = entry.get("requirements")
                if unsafe_path(req) or req not in files:
                    problems.append("진입점 mcp: requirements가 패키지 밖을 가리켜요")
        if not any(p.startswith("진입점") for p in problems) and entries != entrypoints(manifest):
            problems.append("진입점이 manifest에서 만든 것과 달라요")
    return problems


def check(root: Path, export_id: str | None = None, expected_manifest: dict[str, Any] | None = None) -> str:
    """통과하면 요약을, 아니면 PluginInvalid를 낸다."""
    problems = validate(root, export_id, expected_manifest)
    if problems:
        raise PluginInvalid(problems)
    plugin = json.loads((root / PLUGIN_FILE).read_text(encoding="utf-8"))
    nets = plugin["permissions"]["network"]
    head = f"플러그인 계약 확인 · 파일 {len(plugin['files'])}개 SHA256 일치 · 읽기 전용"
    return f"{head} · 네트워크 없음" if not nets else f"{head} · 선언한 네트워크 {', '.join(nets)}"
