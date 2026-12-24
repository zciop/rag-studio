"""언어 처리와 모델 상태: 동시 실행, 숫자 표기, 이름 확인, 여러 모델을 함께 쓰는 경우."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rag_studio.application import learning, optional_models, pipelines
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime.cross_encoder import CrossEncoder
from rag_studio.runtime.generate import missing_anchors
from rag_studio.runtime.tokenize import MultilingualTokenizer, stem_english

BGE_RERANKER = "onnx.bge_reranker_v2_m3_q8"


def evidence(text: str) -> list[Any]:
    return [SimpleNamespace(text=text)]


def test_stemming_is_the_same_from_many_threads():
    words = [f"{a}{b}" for a in ("nation", "relat", "hop", "creat", "organiz") for b in ("al", "ing", "ed", "ation")]
    words = [f"{chr(97 + i % 26)}{w}" for i in range(300) for w in words]
    stem_english.cache_clear()
    expected = [stem_english(w) for w in words]
    for _ in range(3):
        stem_english.cache_clear()
        with ThreadPoolExecutor(8) as pool:
            assert list(pool.map(stem_english, words)) == expected


def test_only_thousands_commas_join_numbers():
    tokens = MultilingualTokenizer()
    assert {"2019", "2020"} <= set(tokens("between 2019,2020"))
    assert set(tokens("1,234,567 people")) & set(tokens("1234567 people")) >= {"1234567"}
    assert missing_anchors("What changed in 2019,2020?", evidence("It changed in 2019 and 2020.")) == []
    assert missing_anchors("Who counted 12,500 birds?", evidence("They counted 12500 birds.")) == []
    assert missing_anchors("Who counted 12,500 birds?", evidence("They counted 12,900 birds.")) == ["12,500"]


def test_missing_names_ignore_sentence_starts_abbreviations_and_counts():
    text = evidence("The United States team reported revenue of 5 million to the World Health Organization.")
    assert missing_anchors("I read the report. Summarize the revenue reported.", text) == []
    assert missing_anchors("What did the WHO hear about revenue?", text) == []
    assert missing_anchors("List the top 10 revenue items reported", text) == []
    assert missing_anchors("What revenue did Contoso report?", text) == ["Contoso"]
    assert missing_anchors("What revenue did IBM report?", text) == ["IBM"]
    assert missing_anchors("What did Mr. Smith report about revenue?", text) == ["Smith"]
    assert missing_anchors("What did J. Smith report about revenue?", text) == ["Smith"]
    for question in (
        "The team works in the U.S. Describe the revenue reported.",
        "Which revenue did the team NOT report?",
        "List the top 1,000 revenue items reported",
        "List the top 1000 revenue items reported",
    ):
        assert missing_anchors(question, evidence("The U.S. team reported revenue.")) == []
    product = evidence("France had a gross domestic product of 3 trillion.")
    assert missing_anchors("What was the GDP of France in total?", product) == []
    assert missing_anchors("List 2023 revenue items reported", text) == ["2023"]


def spec(*models: str) -> PipelineSpec:
    nodes = [SimpleNamespace(type="rerank.cross", params={"model": m}) for m in models]
    return PipelineSpec.model_construct(nodes=nodes)


def test_every_reranker_must_be_installed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pipelines, "cross_available", lambda model=CrossEncoder.MODEL: model == CrossEncoder.MODEL)
    assert pipelines.cross_ready(spec()) and pipelines.cross_ready(spec(CrossEncoder.MODEL))
    assert not pipelines.cross_ready(spec(CrossEncoder.MODEL, BGE_RERANKER))


def test_index_with_two_embedding_models_needs_both(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    e5, bge = optional_models.model_library.MODEL_ID, optional_models.OnnxBgeM3Embedder.MODEL_ID
    index = SimpleNamespace(
        status="ready", models=[{"model_id": e5, "revision": "r1"}, {"model_id": bge, "revision": "r2"}]
    )
    session = SimpleNamespace(scalars=lambda _: [index])
    have: dict[str, str | None] = {"e5": "r1", "bge": None}
    monkeypatch.setattr(optional_models.model_library, "installed", lambda root: {"revision": have["e5"]})
    monkeypatch.setattr(optional_models, "installed", lambda root, mid: {"revision": have["bge"]})
    optional_models.refresh_indexes(session, tmp_path)  # type: ignore[arg-type]
    assert index.status == "model_missing"
    have["bge"] = "r2"
    optional_models.refresh_indexes(session, tmp_path)  # type: ignore[arg-type]
    assert index.status == "ready"
    have["e5"] = "other"
    optional_models.refresh_indexes(session, tmp_path)  # type: ignore[arg-type]
    assert index.status == "model_missing"


def test_installed_bge_m3_counts_as_local(monkeypatch: pytest.MonkeyPatch):
    raw = {"nodes": [{"type": "index.dense", "params": {"embedder": "onnx.bge_m3_q8"}}]}
    monkeypatch.setattr(pipelines, "bge_m3_available", lambda: False)
    assert not learning._local_only(raw)
    monkeypatch.setattr(pipelines, "bge_m3_available", lambda: True)
    assert learning._local_only(raw)
