"""STEP 04 검색 코어: BM25·RRF 수기값 일치(완료 조건), 토크나이저, Dense·모델 불일치 차단, 필터, 결정성."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from rag_studio.runtime import filters, hub
from rag_studio.runtime.bm25 import BM25Index
from rag_studio.runtime.dense import HashEmbedder, IndexMismatchError, VectorIndex
from rag_studio.runtime.fusion import rrf, weighted
from rag_studio.runtime.tokenize import BigramTokenizer, KiwiTokenizer, WhitespaceTokenizer

# ---------------------------------------------------------------- BM25 수기 계산 fixture
# d0 "a b c" / d1 "a a d" / d2 "b d e e", 질의 "a d", k1=1.2, b=0.75, N=3, avgdl=10/3
# idf(a)=idf(d)=ln((3-2+0.5)/(2+0.5)+1)=ln(1.6)=0.470004
# d0: a tf1 dl3 → 0.470004·2.2/(1+1.2·(0.25+0.75·0.9))=0.470004·2.2/2.11 = 0.4901
# d1: a tf2 → 0.470004·4.4/3.11 = 0.6650, d tf1 → 0.4901, 합 1.1550
# d2: d tf1 dl4 → 0.470004·2.2/(1+1.2·1.15) = 0.4345
HAND_BM25 = {"d1": 1.1550, "d0": 0.4901, "d2": 0.4345}


def test_bm25_matches_hand_calculation():
    idx = BM25Index.build(["d0", "d1", "d2"], ["a b c", "a a d", "b d e e"], WhitespaceTokenizer())
    res = idx.search("a d", k=10)
    assert [d for d, _ in res] == ["d1", "d0", "d2"]
    for doc, score in res:
        assert round(score, 4) == HAND_BM25[doc]
    assert round(idx.idf("a"), 6) == 0.470004


def test_bm25_roundtrip_ties_and_allowed():
    idx = BM25Index.build(["x", "y"], ["same text", "same text"], WhitespaceTokenizer())
    assert [d for d, _ in idx.search("same")] == ["x", "y"]  # 동점은 색인 순서
    again = BM25Index.from_json(idx.to_json())
    assert again.search("same") == idx.search("same")
    assert [d for d, _ in idx.search("same", allowed={"y"})] == ["y"]
    with pytest.raises(ValueError, match="토크나이저"):
        idx.search("same", tokenizer=BigramTokenizer())
    with pytest.raises(ValueError, match="중복"):
        BM25Index.build(["a", "a"], ["x", "y"], WhitespaceTokenizer())


# ---------------------------------------------------------------- RRF 수기 계산 fixture
# L1=[x,y,z], L2=[y,w,x], k=60 → x=1/61+1/63=0.032266, y=1/62+1/61=0.032522, w=1/62=0.016129, z=1/63=0.015873
def test_rrf_matches_hand_calculation():
    res = rrf([["x", "y", "z"], ["y", "w", "x"]], k=60)
    assert [d for d, _ in res] == ["y", "x", "w", "z"]
    assert {d: round(s, 6) for d, s in res} == {"x": 0.032266, "y": 0.032522, "w": 0.016129, "z": 0.015873}


def test_rrf_dedup_and_ties():
    assert rrf([["a", "a", "b"]]) == rrf([["a", "b"]])[:1] + [("b", 1 / 62)]  # 같은 목록 안 중복 무시
    tie = rrf([["p"], ["q"]])
    assert [d for d, _ in tie] == ["p", "q"]  # 같은 점수·같은 최고 순위 → ID 순
    with pytest.raises(ValueError):
        rrf([["a"]], k=0)


def test_weighted_minmax():
    res = dict(weighted([[("a", 10.0), ("b", 5.0)], [("b", 0.9), ("c", 0.1)]], [0.5, 0.5]))
    assert res == {"a": 0.5, "b": 0.5, "c": 0.0}


# ---------------------------------------------------------------- 토크나이저


def test_bigram_tokenizer_korean_particles():
    t = BigramTokenizer()
    assert t("연차휴가는") == ["연차", "차휴", "휴가", "가는"]
    assert set(t("연차휴가")) <= set(t("연차휴가는"))  # 조사가 붙어도 겹친다
    assert t("RAG 2025") == ["rag", "2025"]


def test_kiwi_tokenizer_drops_particles():
    toks = KiwiTokenizer()("작년 연차 휴가는 며칠이었나요?")
    assert "작년" in toks and "휴가" in toks and "는" not in toks
    q = BM25Index.build(["a", "b"], ["연차 휴가 규정", "출장비 정산"], KiwiTokenizer())
    assert q.search("휴가는 며칠?")[0][0] == "a"


# ---------------------------------------------------------------- Dense


def test_dense_hash_embedder_deterministic_and_mismatch_blocked(tmp_path: Path):
    emb = HashEmbedder(dim=128)
    texts = ["연차 휴가는 15일", "출장비 정산 지침", "보안 규정 USB"]
    idx = VectorIndex.build(["a", "b", "c"], texts, emb)
    assert idx.search("휴가 15일", emb)[0][0] == "a"
    assert idx.search("휴가 15일", emb) == idx.search("휴가 15일", emb)
    assert np.allclose(np.linalg.norm(idx.matrix, axis=1), 1.0)
    idx.save(tmp_path / "v")
    loaded = VectorIndex.load(tmp_path / "v")
    assert loaded.search("USB", emb) == idx.search("USB", emb)
    with pytest.raises(IndexMismatchError, match="재색인"):
        idx.search("휴가", HashEmbedder(dim=64))
    other = HashEmbedder(dim=128)
    other.revision = "v2-128"
    with pytest.raises(IndexMismatchError):
        loaded.search("휴가", other)


@pytest.mark.skipif(
    os.environ.get("RAG_STUDIO_TEST_MODELS") != "1", reason="모델 다운로드(113 MB) — RAG_STUDIO_TEST_MODELS=1"
)
def test_onnx_e5_semantic_ranking():
    from rag_studio.runtime.dense import OnnxE5Embedder

    emb = OnnxE5Embedder()
    idx = VectorIndex.build(
        ["vac", "trip", "sec"],
        [
            "직원은 매년 15일의 연차 유급휴가를 받는다.",
            "출장비는 숙박비와 교통비를 실비로 정산한다.",
            "외부 저장 장치는 승인 없이 쓸 수 없다.",
        ],
        emb,
    )
    assert idx.search("휴가는 1년에 며칠 쓸 수 있나요?", emb)[0][0] == "vac"
    assert idx.search("USB를 써도 되나요?", emb)[0][0] == "sec"


# ---------------------------------------------------------------- 필터


def test_filters_keep_and_record_dropped():
    meta = {"a": {"year": 2025, "doc": "휴가"}, "b": {"year": 2024, "doc": "휴가"}, "c": {"doc": "출장"}}
    kept, dropped = filters.apply(["a", "b", "c"], meta, {"year": {"gte": 2025}})
    assert kept == ["a"]
    assert [d["id"] for d in dropped] == ["b", "c"] and "값 없음" in dropped[1]["reason"]
    assert filters.apply(["a", "b"], meta, {"doc": {"in": ["휴가"]}})[0] == ["a", "b"]
    assert filters.apply(["a"], meta, None) == (["a"], [])
    with pytest.raises(ValueError):
        filters.validate({"year": {"like": "x"}})


def _refused(status: int, **headers: str) -> Exception:
    """huggingface_hub처럼 응답 오류를 다른 오류로 감싼 실패."""
    cause = RuntimeError("http")
    cause.response = SimpleNamespace(status_code=status, headers=headers)  # type: ignore[attr-defined]
    outer = OSError("cannot find the requested files")
    outer.__cause__ = cause
    return outer


def test_download_waits_as_long_as_the_server_asks(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(hub.time, "sleep", slept.append)
    replies = [_refused(429, RateLimit='"api";r=0;t=137'), _refused(503), ConnectionError("reset"), "file"]

    def call() -> str:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    assert hub.hub_retry(call, budget=600) == "file"
    assert slept == [138.0, 4.0, 8.0]


@pytest.mark.parametrize(
    "failure", [_refused(404), _refused(401), ValueError("disk"), _refused(429, RateLimit='"api";r=0;t=300')]
)
def test_download_does_not_wait_when_it_cannot_help(monkeypatch, failure):
    monkeypatch.setattr(hub.time, "sleep", lambda _: pytest.fail("기다리지 않는다"))

    def call() -> str:
        raise failure

    with pytest.raises(type(failure)):
        hub.hub_retry(call, budget=20)


def test_measuring_scripts_do_not_need_the_new_helper_in_an_old_runtime():
    """보호 회귀는 같은 스크립트를 예전 런타임에 붙여 기준값을 잰다. 도우미를 런타임에서 가져오면 시작도 못 한다."""
    root = Path(__file__).resolve().parents[3] / "scripts"
    code = (
        "import sys; sys.modules['rag_studio'] = None\n"  # 어떤 런타임도 가져올 수 없는 상태
        f"sys.path.insert(0, {str(root)!r})\nimport studio_hub; print(callable(studio_hub.hub_file))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "True", out.stderr
    borrowed = re.compile(r"from rag_studio\S* import [^\n]*\bhub_(?:file|retry)\b")
    assert [p.name for p in root.glob("*.py") if borrowed.search(p.read_text(encoding="utf-8"))] == []
