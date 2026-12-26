"""선택 설치하는 대형 로컬 모델(BGE-M3 임베딩·다국어 재순위·근거 판독). revision을 고정하고 SHA-256을 기록한다.

기본 구성에는 쓰지 않는다. 사용자가 모델 라이브러리에서 직접 설치했을 때만 실행한다(외부 추론 호출 없음).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi, hf_hub_download
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError
from ..runtime.cross_encoder import MultilingualCrossEncoder, installed_files
from ..runtime.dense import OnnxBgeM3Embedder
from ..runtime.reader_onnx import READER_MODELS
from ..storage.db import Project
from ..storage.models_data import IndexRow, Pipeline, PipelineVersion
from . import model_library


@dataclass(frozen=True)
class OptionalModel:
    id: str
    name: str
    repo: str
    revision: str
    file: str
    note: str
    used_by: Callable[[str, dict[str, Any]], bool]  # (노드 종류, 설정) → 이 모델을 쓰는가

    @property
    def files(self) -> tuple[str, ...]:
        return (self.file, "tokenizer.json")


BGE_M3 = OptionalModel(
    OnnxBgeM3Embedder.NAME,
    "BGE-M3 (ONNX Q8 · 다국어 임베딩)",
    OnnxBgeM3Embedder.REPO,
    OnnxBgeM3Embedder.REVISION,
    OnnxBgeM3Embedder.FILE,
    "다운로드 약 590 MB. E5보다 느리고 메모리를 많이 써요. 자동 적용하지 않아요.",
    lambda kind, p: kind == "index.dense" and p.get("embedder") == OnnxBgeM3Embedder.NAME,
)
BGE_RERANKER = OptionalModel(
    MultilingualCrossEncoder.MODEL,
    "BGE Reranker v2 M3 (ONNX Q8 · 다국어 재순위)",
    MultilingualCrossEncoder.REPO,
    MultilingualCrossEncoder.REVISION,
    MultilingualCrossEncoder.FILE,
    "다운로드 약 590 MB. 후보마다 모델을 실행해 CPU에서는 질문당 몇 초가 걸릴 수 있어요. 자동 적용하지 않아요.",
    lambda kind, p: kind == "rerank.cross" and p.get("model") == MultilingualCrossEncoder.MODEL,
)


def _reader(key: str, name: str, note: str, *languages: str) -> OptionalModel:
    spec = READER_MODELS[key]

    def used_by(kind: str, p: dict[str, Any]) -> bool:
        return kind.startswith("answer.") and p.get("reader_gate") in languages

    return OptionalModel(spec.id, name, spec.repo, spec.revision, spec.file, note, used_by)


READERS = (
    _reader(
        "ko_gate",
        "Reader Gate 한국어 1/2 · 영어 2/2 (BGE Reranker v2 M3 · 판정)",
        "다운로드 약 571 MB. 한국어와 영어 모두 이 모델이 필요해요. 변환본에 라이선스 표기가 없어요.",
        "ko",
        "en",
    ),
    _reader(
        "ko_span",
        "Reader Gate 한국어 2/2 (mDeBERTa v3 SQuAD2 · 문장 선택)",
        "다운로드 약 1.15 GB. 한국어는 두 모델이 모두 필요해요. 변환본에 라이선스 표기가 없어요.",
        "ko",
    ),
    _reader(
        "en",
        "Reader Gate 영어 1/2 (DeBERTa v3 Large SQuAD2)",
        "다운로드 약 1.74 GB. 영어는 두 모델이 모두 필요해요. "
        "CPU에서는 질문당 몇 초가 걸릴 수 있어요. 변환본에 라이선스 표기가 없어요.",
        "en",
    ),
)
MODELS = {m.id: m for m in (BGE_M3, BGE_RERANKER, *READERS)}


def installed(root: Path, mid: str, verify: bool = False) -> dict[str, Any] | None:
    """manifest·크기(verify면 SHA-256까지)가 고정 revision과 맞을 때만 manifest를 돌려준다."""
    if mid == model_library.MODEL:
        return model_library.installed(root, verify=verify)
    model = MODELS[mid]
    return installed_files(root / mid, model.revision, model.files, verify=verify)


def download(root: Path, mid: str) -> dict[str, Any]:
    model = MODELS[mid]
    old = installed(root, mid, verify=True)
    if old is not None:
        return old
    root.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as temp:
            info = HfApi().model_info(model.repo, revision=model.revision, token=False)
            if info.sha != model.revision:
                raise ValueError("model revision mismatch")
            stage = Path(temp) / "artifact"
            entries = {}
            for name in model.files:
                cached = hf_hub_download(
                    model.repo, name, revision=model.revision, cache_dir=Path(temp) / "hub", token=False
                )
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                # 캐시와 설치 폴더에 같은 대형 파일을 두 벌 두지 않도록 옮긴다.
                shutil.move(str(Path(cached).resolve()), target)
                entries[name] = {"size": target.stat().st_size, "sha256": model_library.digest(target)}
            data = {
                "revision": model.revision,
                "license": getattr(info.card_data, "license", None),
                "files": entries,
                "size": sum(e["size"] for e in entries.values()),
            }
            (stage / "manifest.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            dest = root / mid
            if dest.exists():
                shutil.rmtree(dest)
            stage.rename(dest)
            return data
    except Exception as exc:
        raise DomainError(
            "MODEL_DOWNLOAD_FAILED",
            "모델을 설치하지 못했어요. 네트워크·디스크를 확인하세요",
            retryable=True,
            status_code=503,
        ) from exc


def _uses(model: OptionalModel, spec: dict[str, Any]) -> bool:
    return any(
        isinstance(n, dict) and model.used_by(str(n.get("type")), n.get("params") or {}) for n in spec.get("nodes", [])
    )


def info(s: Session, root: Path, mid: str) -> dict[str, Any]:
    model = MODELS[mid]
    usage: dict[str, dict[str, Any]] = {}

    def entry(pid: str) -> dict[str, Any]:
        return usage.setdefault(pid, {"drafts": [], "versions": [], "indexes": []})

    for p in s.scalars(select(Pipeline)):
        if _uses(model, p.draft_spec):
            entry(p.project_id)["drafts"].append(p.id)
    for v in s.scalars(select(PipelineVersion)):
        if _uses(model, v.spec):
            entry(v.project_id)["versions"].append(v.id)
    if model is BGE_M3:
        for idx in s.scalars(select(IndexRow)):
            revisions = [m.get("revision") for m in idx.models if m.get("model_id") == OnnxBgeM3Embedder.MODEL_ID]
            if revisions:
                entry(idx.project_id)["indexes"].append({"id": idx.id, "status": idx.status, "revisions": revisions})
    names = {p.id: p.name for p in s.scalars(select(Project))}
    meta = installed(root, mid)
    return {
        "id": mid,
        "name": model.name,
        "repository": model.repo,
        "status": "installed" if meta else "missing",
        "artifact": meta,
        "usage": [{"project_id": pid, "name": names.get(pid, pid), **data} for pid, data in sorted(usage.items())],
        "test_model": model.note,
    }


def refresh_indexes(s: Session, root: Path) -> None:
    """모델을 설치·삭제한 뒤, 색인이 쓰는 임베딩 모델이 모두 있을 때만 사용 가능으로 표시한다."""
    revisions = {
        model_library.MODEL_ID: (model_library.installed(root) or {}).get("revision"),
        OnnxBgeM3Embedder.MODEL_ID: (installed(root, BGE_M3.id) or {}).get("revision"),
    }
    known = {*revisions, model_library.LEGACY_MODEL_ID}
    for idx in s.scalars(select(IndexRow).where(IndexRow.status.in_(("ready", "model_missing")))):
        used = [m for m in idx.models if m.get("model_id") in known]
        if used:
            usable = all((r := revisions.get(m["model_id"])) is not None and m.get("revision") == r for m in used)
            idx.status = "ready" if usable else "model_missing"


def remove(s: Session, root: Path, mid: str) -> None:
    model_library.ensure_idle(s)
    dest = root / MODELS[mid].id
    if dest.exists():
        shutil.rmtree(dest)
    refresh_indexes(s, root)


def embedding_status(root: Path, models: list[dict[str, Any]]) -> bool | None:
    """색인에 BGE-M3가 쓰였으면 지금 그대로 실행할 수 있는지, 쓰이지 않았으면 None."""
    revisions = [m.get("revision") for m in models if m.get("model_id") == OnnxBgeM3Embedder.MODEL_ID]
    if not revisions:
        return None
    meta = installed(root, BGE_M3.id, verify=True)
    return meta is not None and all(r == meta["revision"] for r in revisions)
