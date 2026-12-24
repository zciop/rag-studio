"""기술·모델 목록: 지원 여부·출처·라이선스·필요 자원. 적힌 사실(capabilities.json)과 지금 설치 상태를 나눠 보여 준다."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..domain.providers import ProvidersSettings
from ..runtime.cross_encoder import CrossEncoder, installed_cross
from ..runtime.nodes import REGISTRY
from . import model_library, optional_models
from .settings_service import get_section


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    raw = resources.files("rag_studio").joinpath("capabilities.json").read_text(encoding="utf-8")
    return json.loads(raw)


def _installed(root: Path | None) -> dict[str, dict[str, Any] | None]:
    if root is None:
        return {}
    return {
        model_library.MODEL: model_library.installed(root),
        CrossEncoder.MODEL: installed_cross(root, verify=False),
        **{mid: optional_models.installed(root, mid) for mid in optional_models.MODELS},
    }


def listing(s: Session, root: Path | None) -> dict[str, Any]:
    data = catalog()
    files = _installed(root)
    providers = {p.id: p for p in ProvidersSettings.model_validate(get_section(s, "providers")).items}
    models = []
    for m in data["models"]:
        # installed: true·false는 이 앱이 직접 확인한 값, null은 앱이 확인하지 않는 값(예: Ollama 모델)
        state: dict[str, Any] = {"installed": True if m["id"] == "hash" else None}
        if m["id"] in files:
            meta = files[m["id"]]
            state = {
                "installed": meta is not None,
                "size_bytes": meta.get("size") if meta else None,
                "revision": meta.get("revision") if meta else None,
            }
        if m["role"] == "provider":
            configured = providers.get(m["id"])
            state = {
                "installed": None,
                "configured": configured is not None,
                "enabled": bool(configured and configured.enabled),
            }
        models.append({**m, "state": state})
    techniques = [
        {
            "id": node.type,
            "label": node.label,
            "description": node.description,
            "lane": node.lane,
            **data["techniques"][node.type],
        }
        for node in REGISTRY.values()
    ]
    return {
        "schema_version": data["schema_version"],
        "checked_on": data["checked_on"],
        "techniques": techniques,
        "not_supported": [{"id": k, **v} for k, v in data["not_supported"].items()],
        "models": models,
    }
