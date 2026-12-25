"""Explicit public model download. No model weights are redistributed with the export."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from huggingface_hub import hf_hub_download

from rag_studio.runtime.cross_encoder import CROSS_ENCODERS, CrossEncoder, installed_files
from rag_studio.runtime.reader_onnx import READER_MODELS

ROOT = Path(__file__).resolve().parent


def wanted() -> Iterator[tuple[str, str, str, Sequence[str], dict[str, Any]]]:
    """(folder, repository, revision, files, expected manifest) for every model this package uses."""
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("cross_model") is not None:
        spec = json.loads((ROOT / "spec.json").read_text(encoding="utf-8"))
        node = next(n for n in spec["nodes"] if n["type"] == "rerank.cross")
        encoder = CROSS_ENCODERS[node.get("params", {}).get("model", CrossEncoder.MODEL)]
        yield encoder.MODEL, encoder.REPO, encoder.REVISION, encoder.FILES, manifest["cross_model"]
    readers = {m.id: m for m in READER_MODELS.values()}
    for mid, expected in (manifest.get("reader_models") or {}).items():
        reader = readers[mid]
        yield mid, reader.repo, reader.revision, reader.files, expected


def install(root: Path, folder: str, repo: str, revision: str, files: Sequence[str], expected: dict[str, Any]) -> None:
    if expected["revision"] != revision or set(expected["files"]) != set(files):
        raise ValueError("model manifest mismatch")
    destination = root / folder
    if installed_files(destination, revision, files) == expected:
        return
    if destination.exists():
        raise ValueError("existing model differs; move it aside and retry")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp) / "artifact"
        stage.mkdir()
        for name in files:
            source = Path(hf_hub_download(repo, name, revision=revision, token=False))
            item = expected["files"][name]
            with source.open("rb") as stream:
                if (
                    source.stat().st_size != item["size"]
                    or hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]
                ):
                    raise ValueError("downloaded model digest mismatch")
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        (stage / "manifest.json").write_text(json.dumps(expected), encoding="utf-8")
        stage.rename(destination)
    if installed_files(destination, revision, files) != expected:
        raise ValueError("model verification failed")


def main() -> None:
    root = ROOT / "models"
    for folder, repo, revision, files, expected in wanted():
        root.mkdir(exist_ok=True)
        install(root, folder, repo, revision, files, expected)


if __name__ == "__main__":
    main()
