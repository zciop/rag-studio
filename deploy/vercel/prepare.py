"""소유자 배포용 별도 스테이징 폴더를 만든다. 원본·비밀·모델 파일을 복사하지 않는다."""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def prepare(target: Path, model_dir: Path | None = None) -> None:
    if target.exists():
        raise ValueError("아직 존재하지 않는 배포 폴더를 선택하세요")
    target.mkdir(parents=True)
    src = ROOT / "deploy" / "vercel"
    for name in ("vercel.json", "package.json"):
        shutil.copy2(src / name, target / name)
    shutil.copytree(src / "api", target / "api", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(
        ROOT / "backend" / "src" / "rag_studio",
        target / "rag_studio",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "bundled_models", ".env*", "*.db", "*.onnx"),
    )
    shutil.copytree(
        ROOT / "frontend",
        target / "frontend",
        ignore=shutil.ignore_patterns(
            "node_modules", "dist", "test-results", "playwright-report", "e2e-results", ".env*", "*.db", "*.rsproj"
        ),
    )
    (target / "design").mkdir()
    for name in ("tokens.css", "tokens.json"):
        shutil.copy2(ROOT / "design" / name, target / "design" / name)
    if model_dir is not None:
        from rag_studio.application.model_library import stage_bundled

        stage_bundled(model_dir, target / "rag_studio" / "bundled_models")
    shutil.copy2(ROOT / "docs" / "glossary.yaml", target / "rag_studio" / "glossary.yaml")
    locked = subprocess.check_output(
        # DuckDB(약 60MB)는 시트 SQL에만 쓰고 없으면 그 기능만 꺼지므로 함수 크기를 위해 뺀다.
        ["uv", "export", "--locked", "--no-dev", "--no-emit-project", "--no-hashes", "--format", "requirements-txt"]
        + ["--no-emit-package", "duckdb"],
        cwd=ROOT,
        text=True,
    )
    banned = {"torch", "torchvision", "torchaudio", "sentence-transformers", "docling", "transformers", "bge-m3"}
    names = {line.split("==", 1)[0].strip().lower().replace("_", "-") for line in locked.splitlines()}
    if banned.intersection(names):
        raise ValueError("Vercel에 금지된 무거운 라이브러리가 포함되어 있어요")
    extra = (src / "requirements-extra.txt").read_text(encoding="utf-8")
    (target / "requirements.txt").write_text(locked + "\n" + extra, encoding="utf-8")
    (target / ".python-version").write_text("3.12\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path)
    parser.add_argument("--model-dir", type=Path, help="선택: 로컬 설치 모델의 models 폴더")
    args = parser.parse_args()
    prepare(args.target.resolve(), args.model_dir)
