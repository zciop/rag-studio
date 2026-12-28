"""Dense 검색(rag_runtime): 임베더와 정확 코사인 검색. 색인에는 모델 ID·revision·차원을 기록하고
질의 시 불일치하면 실행을 막는다(PLAN PART 12 '모델 변경 후 색인 불일치').
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .tokenize import BigramTokenizer

# 모델 저장소가 잠시 막을 때 기다릴 수 있는 전체 시간(초). 자동 검사에서는 막힌 시간(5분 단위)을 넘길 만큼 기다리고,
# 화면에서 누른 설치는 오래 멈춰 있지 않게 곧 실패를 알려 사용자가 다시 누르게 한다.
HUB_WAIT = 600.0 if os.getenv("CI") else 20.0


class IndexMismatchError(Exception):
    code = "INDEX_MODEL_MISMATCH"


class Embedder(Protocol):
    model_id: str
    revision: str
    dim: int

    def embed(self, texts: Sequence[str], kind: str = "passage") -> np.ndarray: ...


def _l2(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return (m / n).astype(np.float32)


class HashEmbedder:
    """해시 임베더: 문자 bigram을 해시 버킷에 더한 벡터. **의미를 이해하지 않는다.**
    모델 다운로드 없이 결정적이라 테스트·CI·연결 확인용으로만 쓴다(화면에 '테스트용'으로 표시)."""

    def __init__(self, dim: int = 256) -> None:
        self.model_id, self.revision, self.dim = "hash-bigram", f"v1-{dim}", dim
        self._tok = BigramTokenizer()

    def embed(self, texts: Sequence[str], kind: str = "passage") -> np.ndarray:
        m = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok in self._tok(t):
                h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
                m[i, h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        return _l2(m)


def retry_after(exc: BaseException) -> float | None:
    """잠시 뒤 다시 하면 될 실패면 서버가 알려 준 대기 시간(없으면 0), 다시 해도 같은 실패면 None."""
    chain, e = [], exc
    while e is not None and e not in chain:
        chain.append(e)
        e = e.__cause__
    for e in chain:
        response = getattr(e, "response", None)
        if response is None:
            continue
        if response.status_code not in (408, 429, 500, 502, 503, 504):
            return None
        headers = {k.lower(): v for k, v in response.headers.items()}
        # 예: ratelimit: "api";r=0;t=137
        reset = re.search(r"r=0;t=(\d+)", headers.get("ratelimit", ""))
        given = reset[1] if reset else headers.get("retry-after", "")
        return float(given) if given.isdigit() else 0.0
    broken = any(isinstance(e, ConnectionError | TimeoutError) or type(e).__module__.startswith("httpx") for e in chain)
    return 0.0 if broken else None


def hub_retry[T](call: Callable[[], T], budget: float | None = None) -> T:
    """호출 제한(429)이나 잠깐의 서버·연결 오류면 기다렸다 다시 한다. 기다릴 시간이 budget초를 넘으면 실패한다."""
    left = HUB_WAIT if budget is None else budget
    pause = 2.0
    while True:
        try:
            return call()
        except Exception as exc:
            asked = retry_after(exc)
            wait = max(pause, (asked or 0.0) + 1)
            if asked is None or wait > left:
                raise
        time.sleep(wait)
        left -= wait
        pause *= 2


def hub_file(
    repo: str,
    name: str,
    revision: str | None,
    cache_dir: str | Path | None = None,
    repo_type: str | None = None,
) -> str:
    """받아 둔 파일이 있으면 그것을 쓰고, 없을 때만 내려받는다.

    huggingface_hub는 받아 둔 파일을 찾을 때도 먼저 인터넷에 접속하므로, 리비전을 알면 디스크부터 본다.
    """
    from huggingface_hub import hf_hub_download, try_to_load_from_cache

    if revision is not None:
        found = try_to_load_from_cache(repo, name, cache_dir=cache_dir, revision=revision, repo_type=repo_type)
        if isinstance(found, str):
            return found
    return hub_retry(
        lambda: hf_hub_download(repo, name, revision=revision, cache_dir=cache_dir, repo_type=repo_type, token=False)
    )


class OnnxE5Embedder:
    """multilingual-e5-small 양자화 ONNX(ADR 0009). PyTorch 없이 Vercel·로컬 공통."""

    REPO = "Xenova/multilingual-e5-small"
    REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
    FILE = "onnx/model_quantized.onnx"
    LEGACY_MODEL_ID = "intfloat/multilingual-e5-small@onnx-q8"
    MODEL_ID = "intfloat/multilingual-e5-small@onnx-q8-single-v2"

    def __init__(
        self,
        revision: str | None = None,
        cache_dir: str | None = None,
        local_dir: Path | None = None,
        batch_size: int = 32,
    ) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if local_dir is not None:
            model, tok = str(local_dir / self.FILE), str(local_dir / "tokenizer.json")
            if revision is None:
                raise ValueError("로컬 모델 revision이 필요해요")
        else:
            revision = revision or self.REVISION
            model = hub_file(self.REPO, self.FILE, revision, cache_dir)
            tok = hub_file(self.REPO, "tokenizer.json", revision, cache_dir)
        # 기존 batch_size 입력은 호환용. 동적 양자화의 배치 의존성을 제거하기 위해 단일 문장으로 추론한다.
        if batch_size < 1:
            raise ValueError("batch_size는 1 이상이어야 해요")
        self.model_id, self.dim = self.MODEL_ID, 384
        self.revision = revision or Path(model).parent.parent.name  # snapshot 해시
        self._tok = Tokenizer.from_file(tok)
        self._tok.enable_truncation(512)
        self._tok.enable_padding()
        self._sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._sess.get_inputs()}

    def embed(self, texts: Sequence[str], kind: str = "passage") -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        prefix = "query: " if kind == "query" else "passage: "
        out = []
        for text in texts:
            enc = self._tok.encode_batch([prefix + text])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feeds["token_type_ids"] = np.zeros_like(ids)
            hidden = np.asarray(self._sess.run(None, feeds)[0])
            mk = mask[..., None].astype(np.float32)
            out.append((hidden * mk).sum(1) / mk.sum(1))
        return _l2(np.vstack(out))


class OnnxBgeM3Embedder:
    """BGE-M3 양자화 ONNX(선택 설치, 로컬 전용). 문장 벡터는 첫 토큰(CLS)이며 질의 접두어가 없다."""

    NAME = "onnx.bge_m3_q8"
    REPO = "Xenova/bge-m3"
    REVISION = "46ce10a0ac77ca4bab460d6676ba8260b33e68dc"
    FILE = "onnx/model_quantized.onnx"
    MODEL_ID = "BAAI/bge-m3@onnx-q8-cls-v1"
    MAX_TOKENS = 1024

    def __init__(self, revision: str | None = None, local_dir: Path | None = None, batch_size: int = 1) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if revision not in (None, self.REVISION):
            raise ValueError("지원하지 않는 BGE-M3 revision이에요")
        if local_dir is not None:
            model, tok = str(local_dir / self.FILE), str(local_dir / "tokenizer.json")
        else:
            model = hub_file(self.REPO, self.FILE, self.REVISION)
            tok = hub_file(self.REPO, "tokenizer.json", self.REVISION)
        self.model_id, self.revision, self.dim = self.MODEL_ID, self.REVISION, 1024
        self._tok = Tokenizer.from_file(tok)
        self._tok.enable_truncation(self.MAX_TOKENS)
        self._tok.no_padding()
        self._sess = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._sess.get_inputs()}

    def embed(self, texts: Sequence[str], kind: str = "passage") -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        out = []
        for text in texts:  # 동적 양자화는 배치 구성에 따라 값이 달라져 한 문장씩 추론한다.
            ids = np.array([self._tok.encode(text).ids], dtype=np.int64)
            feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": np.ones_like(ids)}
            if "token_type_ids" in self._inputs:
                feeds["token_type_ids"] = np.zeros_like(ids)
            hidden = np.asarray(self._sess.run(None, feeds)[0])
            if hidden.ndim != 3 or hidden.shape[2] != self.dim or not np.isfinite(hidden[:, 0]).all():
                raise ValueError("BGE-M3 출력 형식이 예상과 달라요")
            out.append(hidden[:, 0])
        return _l2(np.vstack(out))


def get_embedder(name: str, **kw: Any) -> Embedder:
    match name:
        case OnnxBgeM3Embedder.NAME:
            return OnnxBgeM3Embedder(**kw)
        case "hash":
            return HashEmbedder(**kw)
        case "onnx.e5_small_q8":
            return OnnxE5Embedder(**kw)
    raise ValueError(f"알 수 없는 임베더: {name}")


def exact_top_k(
    ids: Sequence[str], sims: np.ndarray, k: int, allowed: set[str] | None = None
) -> list[tuple[str, float]]:
    """Exact cosine ranking; preserve original row order for equal scores."""
    if sims.ndim != 1 or len(sims) != len(ids) or not np.isfinite(sims).all():
        raise ValueError("invalid similarity scores")
    indices = np.arange(len(ids))
    if allowed is not None:
        indices = indices[np.fromiter((cid in allowed for cid in ids), dtype=bool, count=len(ids))]
    # NumPy stable sorting preserves the original Python (score descending, row ascending) semantics.
    order = indices[np.argsort(-sims[indices], kind="stable")][:k]
    return [(ids[int(i)], float(sims[i])) for i in order]


@dataclass
class VectorIndex:
    model_id: str
    revision: str
    dim: int
    ids: list[str]
    matrix: np.ndarray  # (n, dim) L2 정규화

    @classmethod
    def build(cls, ids: Sequence[str], texts: Sequence[str], embedder: Embedder) -> VectorIndex:
        m = embedder.embed(list(texts), kind="passage") if texts else np.zeros((0, embedder.dim), np.float32)
        if m.shape[1] != embedder.dim:
            raise IndexMismatchError(f"임베더 차원({m.shape[1]})이 선언({embedder.dim})과 달라요")
        return cls(embedder.model_id, embedder.revision, embedder.dim, list(ids), _l2(m))

    def check(self, embedder: Embedder) -> None:
        if (embedder.model_id, embedder.revision, embedder.dim) != (self.model_id, self.revision, self.dim):
            raise IndexMismatchError(
                f"색인을 만든 임베딩 모델({self.model_id}@{self.revision}, {self.dim}차원)과 지금 모델"
                f"({embedder.model_id}@{embedder.revision}, {embedder.dim}차원)이 달라 실행할 수 없어요"
                " — 재색인하거나 BM25만 쓰세요"
            )

    def search(
        self, query: str, embedder: Embedder, k: int = 10, allowed: set[str] | None = None
    ) -> list[tuple[str, float]]:
        self.check(embedder)
        if not self.ids:
            return []
        q = embedder.embed([query], kind="query")[0]
        sims = self.matrix @ q
        return exact_top_k(self.ids, sims, k, allowed)

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        np.save(directory / "vectors.npy", self.matrix)
        (directory / "vectors.json").write_text(
            json.dumps(
                {"v": 1, "model_id": self.model_id, "revision": self.revision, "dim": self.dim, "ids": self.ids},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, directory: Path) -> VectorIndex:
        meta = json.loads((directory / "vectors.json").read_text(encoding="utf-8"))
        m = np.load(directory / "vectors.npy")
        return cls(meta["model_id"], meta["revision"], meta["dim"], meta["ids"], m)


def index_to_bytes(vi: VectorIndex) -> bytes:
    """VectorIndex → bytes(npz: 행렬 + 메타 JSON). 파일 저장소(로컬·Blob) 공통 형식."""
    import io

    buf = io.BytesIO()
    meta = json.dumps(
        {"v": 1, "model_id": vi.model_id, "revision": vi.revision, "dim": vi.dim, "ids": vi.ids}, ensure_ascii=False
    )
    np.savez(buf, matrix=vi.matrix, meta=np.frombuffer(meta.encode("utf-8"), dtype=np.uint8))
    return buf.getvalue()


def index_from_bytes(data: bytes) -> VectorIndex:
    import io

    z = np.load(io.BytesIO(data), allow_pickle=False)
    meta = json.loads(bytes(z["meta"]).decode("utf-8"))
    return VectorIndex(meta["model_id"], meta["revision"], meta["dim"], meta["ids"], z["matrix"])
