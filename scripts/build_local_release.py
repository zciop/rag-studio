"""프론트 빌드 결과를 포함하는 독립 로컬 wheel과 잠금 의존성 파일을 만든다."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(out: Path) -> None:
    out = out.resolve()
    if out.exists():
        raise ValueError("새 출력 폴더를 선택하세요")
    frontend = ROOT / "frontend" / "dist"
    if not (frontend / "index.html").is_file() or not (frontend / "assets").is_dir():
        raise ValueError("먼저 frontend의 pnpm build를 실행하세요")
    out.mkdir(parents=True)
    try:
        with tempfile.TemporaryDirectory(prefix="rs-wheel-") as tmp:
            stage = Path(tmp) / "source"
            wheelhouse = Path(tmp) / "wheelhouse"
            package = stage / "backend" / "src" / "rag_studio"
            shutil.copytree(
                ROOT / "backend" / "src" / "rag_studio",
                package,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "*.onnx", ".env*", "bundled_models"),
            )
            shutil.copytree(frontend, package / "web_dist")
            (stage / "docs").mkdir()
            shutil.copy2(ROOT / "docs" / "glossary.yaml", stage / "docs" / "glossary.yaml")
            for name in ("pyproject.toml", "README.md", "LICENSE"):  # pyproject가 가리키는 파일
                shutil.copy2(ROOT / name, stage / name)
            subprocess.run(
                ["uv", "build", "--wheel", "--out-dir", str(wheelhouse), str(stage)],
                check=True,
                cwd=ROOT,
            )
            (built_wheel,) = wheelhouse.glob("*.whl")
            shutil.copy2(built_wheel, out / built_wheel.name)
        (wheel,) = out.glob("*.whl")
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            assert "rag_studio/web_dist/index.html" in names
            assert any(n.startswith("rag_studio/web_dist/assets/") for n in names)
            assert "rag_studio/glossary.yaml" in names
            assert any("questions.json" in n for n in names)
            assert not any(n.endswith((".db", ".onnx", ".env", ".rsproj")) for n in names)
        locked = subprocess.check_output(
            ["uv", "export", "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt"],
            cwd=ROOT,
            text=True,
        )
        (out / "requirements.txt").write_text(locked, encoding="utf-8")
        for name in ("install.ps1", "run.ps1"):
            shutil.copy2(ROOT / "deploy" / "local" / name, out / name)
        shutil.copy2(ROOT / "docs" / "LOCAL_RELEASE.md", out / "README.md")
        shutil.copy2(ROOT / "docs" / "DATA_MODEL_CARDS.md", out / "DATA_MODEL_CARDS.md")
        expected = {wheel.name, "requirements.txt", "install.ps1", "run.ps1", "README.md", "DATA_MODEL_CARDS.md"}
        if {p.name for p in out.iterdir()} != expected:
            raise ValueError("릴리스 출력 파일 집합 불일치")
        manifest = {p.name: {"sha256": digest(p), "bytes": p.stat().st_size} for p in sorted(out.iterdir())}
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(f"LOCAL_RELEASE_BUILD: {wheel.name} / {wheel.stat().st_size} bytes")
    except Exception:
        shutil.rmtree(out, ignore_errors=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    build(parser.parse_args().out)
