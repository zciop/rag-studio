"""평가를 다시 할 수 있게 실행 환경·코드·모델·프롬프트·평가기·시드·예산의 버전과 해시를 남긴다."""

from __future__ import annotations

import hashlib
import json
import platform
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from .. import __version__
from ..domain.schemas import PipelineSpec

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("numpy", "onnxruntime", "tokenizers", "kiwipiepy", "kiwipiepy_model", "snowballstemmer")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


@lru_cache(maxsize=1)
def code_sha256() -> str:
    """검색·답변·채점 코드의 해시. 줄바꿈 방식이 다른 체크아웃도 같은 값이 나온다."""
    h = hashlib.sha256()
    for path in sorted((ROOT / "runtime").glob("*.py")):
        h.update(path.name.encode())
        h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


@lru_cache(maxsize=1)
def environment() -> dict[str, Any]:
    def found(name: str) -> str | None:
        try:
            return version(name)
        except PackageNotFoundError:
            return None

    return {
        "app": __version__,
        "python": platform.python_version(),
        "system": platform.system(),
        "packages": {name: found(name) for name in PACKAGES},
    }


def record(
    spec: PipelineSpec, conditions: dict[str, Any], dataset_sha256: str, models: list[dict[str, Any]], seed: int
) -> dict[str, Any]:
    answer = [{"type": n.type, "params": n.params} for n in spec.nodes if n.type.startswith("answer.")]
    prompt = (ROOT / "runtime" / "generate.py").read_bytes().replace(b"\r\n", b"\n")
    env = environment()
    return {
        "code_sha256": code_sha256(),
        "environment": env,
        "environment_sha256": digest(env),
        "config_hash": conditions["config_hash"],
        "dataset_sha256": dataset_sha256,
        "models": [
            *({k: m.get(k) for k in ("kind", "model_id", "revision") if m.get(k)} for m in models),
            *({"kind": "answer", "model_id": x["params"]["model"]} for x in answer if x["params"].get("model")),
        ],
        "prompt_sha256": hashlib.sha256(prompt + digest(answer).encode()).hexdigest(),
        "evaluator": {
            "metric_def_version": conditions["metric_def_version"],
            "answer_rules_version": conditions["answer_rules_version"],
            "judge": conditions["judge"],
        },
        "seed": seed,
        "budget": conditions["limits"],
    }
