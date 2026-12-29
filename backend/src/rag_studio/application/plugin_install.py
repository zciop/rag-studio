"""내보낸 플러그인 패키지를 이 PC의 폴더에 설치·갱신·제거한다(v6 F09 설치 관리자를 v5 플러그인 계약 위에 연결).

- 설치 전에 `export_plugin.validate`로 패키지를 검사한다. 통과하지 못하면 아무것도 쓰지 않는다.
- 대상 폴더의 `<이름>/`에 놓는다. 이름은 plugin.json의 name이며, 경로·Windows 예약 이름·숨김 이름은 거절한다.
- 이 도구가 놓은 폴더에는 `.rag-studio-owned.json`(이름·버전·구성 해시·파일 목록)을 둔다. 표시가 없는 같은 이름 폴더는
  사용자 것이므로 건드리지 않고 충돌로 멈춘다.
- 갱신은 새 폴더를 옆에 다 만든 뒤 바꿔 넣는다. 도중에 실패하면 원래 설치를 그대로 둔다.
- 제거는 표시가 있고, 설치한 파일 밖에 사용자가 더한 파일이 없을 때만 한다. 더한 파일이 있으면 멈춘다.
- 패키지 코드는 실행하지 않는다. 네트워크를 쓰지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from . import export_plugin

OWNED = ".rag-studio-owned.json"
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class InstallError(ValueError):
    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.details = code, message, details


def valid_name(name: Any) -> bool:
    return isinstance(name, str) and bool(NAME.fullmatch(name)) and name.split(".")[0].upper() not in RESERVED


def _target(target: Path) -> Path:
    if target.is_symlink():
        raise InstallError("TARGET_UNSAFE", "설치 폴더가 링크예요")
    if target.exists() and not target.is_dir():
        raise InstallError("TARGET_UNSAFE", "설치 폴더 자리에 파일이 있어요")
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def _owned(folder: Path) -> dict[str, Any] | None:
    marker = folder / OWNED
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("files"), dict) else None


def _package(package: Path) -> dict[str, Any]:
    problems = export_plugin.validate(package)
    if problems:
        raise InstallError("PACKAGE_INVALID", "플러그인 계약 검사를 통과하지 못했어요", problems)
    plugin = json.loads((package / export_plugin.PLUGIN_FILE).read_text(encoding="utf-8"))
    if not valid_name(plugin.get("name")):
        raise InstallError("NAME_INVALID", "설치할 수 없는 이름이에요", plugin.get("name"))
    return plugin


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stage(package: Path, plugin: dict[str, Any], target: Path) -> Path:
    """target 안의 임시 폴더에 복사하고 해시를 다시 확인한다. 실패하면 임시 폴더를 지운다."""
    stage = target / f".staging-{plugin['name']}-{uuid.uuid4().hex[:8]}"
    stage.mkdir()
    try:
        files = [export_plugin.PLUGIN_FILE, *sorted(plugin["files"])]
        for rel in files:
            src, dst = package / rel, stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        problems = export_plugin.validate(stage)
        if problems:
            raise InstallError("COPY_MISMATCH", "복사한 파일이 패키지와 달라요", problems)
        record = {
            "name": plugin["name"],
            "export_id": plugin["export"]["id"],
            "version_seq": plugin["export"]["version_seq"],
            "config_hash": plugin["export"]["config_hash"],
            "files": {rel: _sha(stage / rel) for rel in files},
        }
        (stage / OWNED).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return stage
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def install(package: Path, target: Path) -> dict[str, Any]:
    """새로 설치하거나, 이 도구가 놓은 같은 이름이 있으면 갱신한다."""
    plugin = _package(package)
    root = _target(target)
    dest = root / plugin["name"]
    previous = None
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise InstallError("CONFLICT", "같은 이름의 파일이나 링크가 있어 건드리지 않았어요", plugin["name"])
    if dest.exists():
        previous = _owned(dest)
        if previous is None:
            raise InstallError(
                "CONFLICT", "같은 이름의 폴더가 이미 있고 이 도구가 놓은 것이 아니라 건드리지 않았어요", plugin["name"]
            )
        extra = _extra_files(dest, previous)
        if extra:
            raise InstallError("USER_FILES", "설치한 뒤 더한 파일이 있어 갱신하지 않았어요", extra[:20])
    stage = _stage(package, plugin, root)
    backup = root / f".backup-{plugin['name']}-{uuid.uuid4().hex[:8]}"
    try:
        if previous is not None:
            os.replace(dest, backup)
        os.replace(stage, dest)
    except BaseException:
        if backup.exists() and not dest.exists():
            os.replace(backup, dest)
        shutil.rmtree(stage, ignore_errors=True)
        raise
    shutil.rmtree(backup, ignore_errors=True)
    return {
        "name": plugin["name"],
        "path": str(dest),
        "action": "updated" if previous else "installed",
        "version_seq": plugin["export"]["version_seq"],
        "previous_version_seq": previous.get("version_seq") if previous else None,
        "files": len(plugin["files"]) + 1,
    }


def _extra_files(folder: Path, owned: dict[str, Any]) -> list[str]:
    known = {*owned["files"], OWNED}
    out = []
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if path.is_symlink() or (
            path.is_file() and (rel not in known or (rel != OWNED and _sha(path) != owned["files"][rel]))
        ):
            out.append(rel)
    return out


def remove(name: str, target: Path) -> dict[str, Any]:
    if not valid_name(name):
        raise InstallError("NAME_INVALID", "올바르지 않은 이름이에요", name)
    root = _target(target)
    dest = root / name
    if not dest.exists() and not dest.is_symlink():
        raise InstallError("NOT_INSTALLED", "설치되어 있지 않아요", name)
    owned = _owned(dest) if dest.is_dir() and not dest.is_symlink() else None
    if owned is None or owned.get("name") != name:
        raise InstallError("NOT_OWNED", "이 도구가 설치한 폴더가 아니라 지우지 않았어요", name)
    extra = _extra_files(dest, owned)
    if extra:
        raise InstallError("USER_FILES", "설치한 뒤 더하거나 바꾼 파일이 있어 지우지 않았어요", extra[:20])
    shutil.rmtree(dest)
    return {"name": name, "action": "removed"}


def installed(target: Path) -> list[dict[str, Any]]:
    root = Path(target)
    if not root.is_dir() or root.is_symlink():
        return []
    out = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")):
        owned = _owned(folder)
        if owned:
            out.append(
                {
                    "name": owned.get("name"),
                    "version_seq": owned.get("version_seq"),
                    "config_hash": owned.get("config_hash"),
                    "changed_files": _extra_files(folder, owned),
                }
            )
    return out
