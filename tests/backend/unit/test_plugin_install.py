"""v6 F09 설치 관리자: 계약 검사를 통과한 내보낸 패키지만 설치·갱신·제거하고, 사용자 파일과 같은 이름 폴더는 보존한다."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import plugin_install as pi
from rag_studio.cli import plugin_cli
from rag_studio.settings import Settings

from .test_export_mcp import build_export


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "data", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def package(app, tmp_path: Path) -> Path:
    _pid, _xid, _x, root = build_export(TestClient(app), app)
    dst = tmp_path / "pkg"
    shutil.copytree(root, dst)
    return dst


def name_of(package: Path) -> str:
    return json.loads((package / "plugin.json").read_text(encoding="utf-8"))["name"]


def test_install_update_list_remove_lifecycle(package: Path, tmp_path: Path):
    target = tmp_path / "skills"
    first = pi.install(package, target)
    name = name_of(package)
    assert first["action"] == "installed" and (target / name / "plugin.json").is_file()
    assert [x["name"] for x in pi.installed(target)] == [name]
    assert pi.install(package, target)["action"] == "updated"  # 같은 이름·이 도구가 놓은 것 → 바꿔 넣기
    assert not [p for p in target.iterdir() if p.name.startswith(".")]  # 임시·백업 폴더가 남지 않는다
    assert pi.remove(name, target)["action"] == "removed" and not (target / name).exists()
    with pytest.raises(pi.InstallError) as err:
        pi.remove(name, target)
    assert err.value.code == "NOT_INSTALLED"


def test_tampered_package_writes_nothing(package: Path, tmp_path: Path):
    (package / "rag.py").write_text("print('changed')\n", encoding="utf-8")
    target = tmp_path / "skills"
    with pytest.raises(pi.InstallError) as err:
        pi.install(package, target)
    assert err.value.code == "PACKAGE_INVALID" and not target.exists()  # 검사 실패면 폴더도 만들지 않는다


def test_unmanaged_folder_with_same_name_is_preserved(package: Path, tmp_path: Path):
    target = tmp_path / "skills"
    mine = target / name_of(package)
    mine.mkdir(parents=True)
    (mine / "notes.md").write_text("내 메모", encoding="utf-8")
    with pytest.raises(pi.InstallError) as err:
        pi.install(package, target)
    assert err.value.code == "CONFLICT" and (mine / "notes.md").read_text(encoding="utf-8") == "내 메모"
    with pytest.raises(pi.InstallError) as err2:
        pi.remove(mine.name, target)
    assert err2.value.code == "NOT_OWNED" and mine.exists()


def test_user_added_or_changed_files_block_update_and_remove(package: Path, tmp_path: Path):
    target = tmp_path / "skills"
    pi.install(package, target)
    folder = target / name_of(package)
    (folder / "my-note.txt").write_text("keep", encoding="utf-8")
    for action in (lambda: pi.install(package, target), lambda: pi.remove(folder.name, target)):
        with pytest.raises(pi.InstallError) as err:
            action()
        assert err.value.code == "USER_FILES"
    assert (folder / "my-note.txt").read_text(encoding="utf-8") == "keep"
    (folder / "my-note.txt").unlink()
    (folder / "README.md").write_text("바꿈", encoding="utf-8")
    assert pi.installed(target)[0]["changed_files"] == ["README.md"]
    with pytest.raises(pi.InstallError):
        pi.remove(folder.name, target)


def test_failed_update_keeps_previous_install(package: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "skills"
    pi.install(package, target)
    folder = target / name_of(package)
    before = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):  # 옛 설치를 옆으로 옮긴 뒤 새 폴더를 넣는 순간 실패
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(pi.os, "replace", flaky)
    with pytest.raises(OSError):
        pi.install(package, target)
    monkeypatch.setattr(pi.os, "replace", real)
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")) == before
    assert not [p for p in target.iterdir() if p.name.startswith(".")]


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "CON", "com1", "nul", ".hidden", "A" * 3, "x" * 65, "a b"])
def test_invalid_names_are_refused(bad: str, tmp_path: Path):
    assert pi.valid_name(bad) is False
    with pytest.raises(pi.InstallError):
        pi.remove(bad, tmp_path / "skills")


def test_symlinked_target_is_refused(package: Path, tmp_path: Path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("이 OS에서 심볼릭 링크를 만들 권한이 없어요")
    with pytest.raises(pi.InstallError) as err:
        pi.install(package, link)
    assert err.value.code == "TARGET_UNSAFE" and not any(real.iterdir())


def test_cli_install_list_remove(package: Path, tmp_path: Path, capsys):
    target = str(tmp_path / "skills")
    assert plugin_cli(["install", str(package), "--target", target]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "installed"
    assert plugin_cli(["list", "--target", target]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert plugin_cli(["remove", listed[0]["name"], "--target", target]) == 0
    capsys.readouterr()
    assert plugin_cli(["remove", listed[0]["name"], "--target", target]) == 1
    assert json.loads(capsys.readouterr().err)["error"] == "NOT_INSTALLED"
