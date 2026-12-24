"""ST03: Studio 전용 모델 파일, revision·SHA256 및 실제 사용처."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi, hf_hub_download
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..runtime.cross_encoder import CrossEncoder, installed_cross
from ..runtime.dense import OnnxE5Embedder
from ..storage.db import Project
from ..storage.models_data import IndexRow, Job, Pipeline, PipelineVersion

MODEL = "onnx.e5_small_q8"
MODEL_ID = OnnxE5Embedder.MODEL_ID
LEGACY_MODEL_ID = OnnxE5Embedder.LEGACY_MODEL_ID
FILES = (OnnxE5Embedder.FILE, "tokenizer.json")
MAX_BUNDLED_MODEL = 150 * 1024 * 1024


def bundled_root() -> Path:
    return Path(__file__).resolve().parents[1] / "bundled_models"


def stage_bundled(root: Path, destination: Path) -> dict[str, Any]:
    """명시적으로 선택한 설치 모델만 복사한다. 네트워크·모델 다운로드 없음."""
    meta = installed(root, verify=True)
    if meta is None:
        raise ValueError("설치 모델의 manifest 또는 SHA-256 불일치")
    if sum(meta["files"][name]["size"] for name in FILES) > MAX_BUNDLED_MODEL:
        raise ValueError("경량 모델 번들 상한 초과")
    source, target = root / MODEL, destination / MODEL
    if target.exists():
        raise ValueError("이미 모델 폴더가 존재해요")
    for name in ("manifest.json", *FILES):
        file = target / name
        file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, file)
    if installed(destination, verify=True) != meta:
        raise ValueError("모델 복사 후 SHA-256 불일치")
    return meta


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def installed(root: Path, verify: bool = False) -> dict[str, Any] | None:
    folder = root / MODEL
    try:
        data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        if not re.fullmatch(r"[0-9a-f]{40}", data["revision"]) or set(data["files"]) != set(FILES):
            return None
        for name in FILES:
            p = folder / name
            entry = data["files"][name]
            if not p.is_file() or p.stat().st_size != entry["size"] or (verify and digest(p) != entry["sha256"]):
                return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def uses(s: Session) -> list[dict[str, Any]]:
    by: dict[str, dict[str, Any]] = {}
    names = {p.id: p.name for p in s.scalars(select(Project))}
    for p in s.scalars(select(Pipeline)):
        if _contains(p.draft_spec):
            by.setdefault(p.project_id, {"drafts": [], "versions": [], "indexes": []})["drafts"].append(p.id)
    for v in s.scalars(select(PipelineVersion)):
        if _contains(v.spec):
            by.setdefault(v.project_id, {"drafts": [], "versions": [], "indexes": []})["versions"].append(v.id)
    for idx in s.scalars(select(IndexRow)):
        if _contains(idx.offline_spec) or any(m.get("model_id") in (MODEL_ID, LEGACY_MODEL_ID) for m in idx.models):
            by.setdefault(idx.project_id, {"drafts": [], "versions": [], "indexes": []})["indexes"].append(
                {
                    "id": idx.id,
                    "status": idx.status,
                    "revisions": [
                        m.get("revision") for m in idx.models if m.get("model_id") in (MODEL_ID, LEGACY_MODEL_ID)
                    ],
                }
            )
    return [{"project_id": pid, "name": names.get(pid, pid), **value} for pid, value in sorted(by.items())]


def _contains(spec: dict[str, Any]) -> bool:
    return any(
        n.get("type") == "index.dense" and n.get("params", {}).get("embedder") == MODEL for n in spec.get("nodes", [])
    )


def info(s: Session, root: Path) -> dict[str, Any]:
    meta = installed(root)
    return {
        "id": MODEL,
        "name": "Multilingual E5 Small (ONNX Q8)",
        "repository": OnnxE5Embedder.REPO,
        "status": "installed" if meta else "missing",
        "artifact": meta,
        "usage": uses(s),
        "test_model": "hash-bigram — 다운로드 없음, 의미 이해 없음",
    }


def download(root: Path) -> dict[str, Any]:
    old = installed(root, verify=True)
    if old:
        return old
    root.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as temp:
            tmp = Path(temp)
            model_info = HfApi().model_info(OnnxE5Embedder.REPO, token=False)
            revision = model_info.sha
            if not revision or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError("revision")
            stage = tmp / "artifact"
            stage.mkdir()
            entries = {}
            for name in FILES:
                cached = hf_hub_download(
                    OnnxE5Embedder.REPO, name, revision=revision, cache_dir=tmp / "hub", token=False
                )
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(cached, target)
                entries[name] = {"size": target.stat().st_size, "sha256": digest(target)}
            card = model_info.card_data
            data = {
                "revision": revision,
                "license": getattr(card, "license", None),
                "files": entries,
                "size": sum(x["size"] for x in entries.values()),
            }
            (stage / "manifest.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            dest = root / MODEL
            if dest.exists():
                shutil.rmtree(dest)
            stage.rename(dest)
            return data
    except Exception as e:
        raise DomainError(
            "MODEL_DOWNLOAD_FAILED",
            "모델을 설치하지 못했어요. 네트워크·디스크를 확인하세요",
            retryable=True,
            status_code=503,
        ) from e


def ensure_idle(s: Session) -> None:
    if s.scalar(select(Job.id).where(Job.status.in_(("queued", "running"))).limit(1)):
        raise DomainError(
            "OPERATIONS_BUSY", "진행 중인 작업이 있어요. 완료 또는 취소 후 다시 시도하세요", status_code=423
        )


def remove(s: Session, root: Path) -> None:
    ensure_idle(s)
    from . import pipelines

    pipelines._embedder.cache_clear()
    dest = root / MODEL
    if dest.exists():
        shutil.rmtree(dest)
    # 색인 파일과 기록은 보존. 실행 시 모델 revision 검사로 안전하게 막는다.
    for idx in s.scalars(select(IndexRow).where(IndexRow.status == "ready")):
        if any(m.get("model_id") == MODEL_ID for m in idx.models):
            idx.status = "model_missing"


def cross_info(s: Session, root: Path) -> dict[str, Any]:
    usage: dict[str, dict[str, Any]] = {}

    def contains(raw: dict[str, Any]) -> bool:
        return any(n.get("type") == "rerank.cross" for n in raw.get("nodes", []))

    for p in s.scalars(select(Pipeline)):
        if contains(p.draft_spec):
            usage.setdefault(p.project_id, {"drafts": [], "versions": [], "indexes": []})["drafts"].append(p.id)
    for v in s.scalars(select(PipelineVersion)):
        if contains(v.spec):
            usage.setdefault(v.project_id, {"drafts": [], "versions": [], "indexes": []})["versions"].append(v.id)
    names = {p.id: p.name for p in s.scalars(select(Project))}
    meta = installed_cross(root, verify=False)
    return {
        "id": CrossEncoder.MODEL,
        "name": "MS MARCO MiniLM L6 v2 (ONNX Q8 · 영어)",
        "repository": CrossEncoder.REPO,
        "status": "installed" if meta else "missing",
        "artifact": meta,
        "usage": [{"project_id": pid, "name": names.get(pid, pid), **data} for pid, data in sorted(usage.items())],
        "test_model": "영어 검색 실험용 · 한국어 성능 미검증 · 자동 적용하지 않아요.",
    }


def download_cross(root: Path) -> dict[str, Any]:
    old = installed_cross(root)
    if old is not None:
        return old
    root.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as temp:
            stage = Path(temp) / "artifact"
            stage.mkdir()
            info = HfApi().model_info(CrossEncoder.REPO, revision=CrossEncoder.REVISION, token=False)
            if info.sha != CrossEncoder.REVISION:
                raise ValueError("model revision mismatch")
            entries = {}
            for name in CrossEncoder.FILES:
                source = hf_hub_download(
                    CrossEncoder.REPO, name, revision=CrossEncoder.REVISION, cache_dir=Path(temp) / "hub", token=False
                )
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                entries[name] = {"size": target.stat().st_size, "sha256": digest(target)}
            size = sum(v["size"] for v in entries.values())
            if size > MAX_BUNDLED_MODEL:
                raise ValueError("model size limit")
            data = {
                "revision": CrossEncoder.REVISION,
                "license": getattr(info.card_data, "license", None),
                "files": entries,
                "size": size,
            }
            (stage / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
            dest = root / CrossEncoder.MODEL
            if dest.exists():
                shutil.rmtree(dest)
            stage.rename(dest)
            return data
    except Exception as exc:
        raise DomainError(
            "MODEL_DOWNLOAD_FAILED", "Cross-Encoder 설치 실패 — 네트워크·디스크 확인", status_code=503, retryable=True
        ) from exc
