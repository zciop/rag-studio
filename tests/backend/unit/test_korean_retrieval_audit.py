"""Pinned Korean retrieval E2E audit and bilingual manifest gate tests (offline, no network)."""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib
import importlib.util
import json
import math
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from rag_studio.runtime import chunking, engine
from rag_studio.runtime.nodes import validate_spec

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))  # 스크립트끼리 가져오는 studio_hub


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


audit = load("studio_korean_retrieval_audit")
report_mod = load("studio_bilingual_retrieval_report")
MANIFEST_PATH = ROOT / "benchmarks" / "bilingual-retrieval-v1.json"


def _row(row_id: str, context: str, answer: str) -> dict[str, Any]:
    return {
        "id": row_id,
        "title": "테스트",
        "question": f"{answer}은 무엇인가요?",
        "context": context,
        "answers": {"text": [answer], "answer_start": [context.index(answer)]},
    }


def _selection(count: int = 24, distractors: int = 8) -> dict[str, list[dict[str, Any]]]:
    rows = []
    for i in range(count + distractors):
        answer = f"정답{i:03d}"
        context = f"문서 번호 {i}. 이 문서에는 {answer} 이라는 항목이 들어 있습니다. " + (
            "추가 설명 문장입니다. " * (i % 4)
        )
        rows.append(_row(f"row-{i:03d}", context, answer))
    return {"questions": rows[:count], "distractors": rows[count:]}


def _fake_manifest(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "bilingual-retrieval-v1",
        "frozen_at": "2026-12-24",
        "automatic_promotion": False,
        "scope": "test",
        "metric_definitions": {"hit_at_3": "test"},
        "korean": {
            "dataset": report["dataset"]["dataset"],
            "split": report["dataset"]["split"],
            "revision": report["dataset"]["revision"],
            "file": report["dataset"]["file"],
            "file_sha256": report["dataset"]["file_sha256"],
            "file_bytes": report["dataset"]["file_bytes"],
            "selection": {"questions": 24, "distractors": 8},
            "question_ids": report["selection"]["question_ids"],
            "distractor_ids": report["selection"]["distractor_ids"],
            "context_sha256": report["selection"]["context_sha256"],
            "chunking": {
                "config": report["chunking"]["config"],
                "config_hash": report["chunking"]["config_hash"],
            },
            "candidates": {
                name: {"config_hash": report["candidates"][name]["config_hash"], "thresholds": {"hit_at_3": 0.95}}
                for name in ("bm25_char_bigram", "bm25_kiwi")
            },
            "required_candidates": ["bm25_char_bigram", "bm25_kiwi"],
        },
        "english": json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["english"],
    }


# ---------------------------------------------------------------- pin verification


def test_verify_parquet_checks_size_and_sha256(tmp_path: Path):
    payload = b"pinned-korquad-bytes"
    path = tmp_path / "validation.parquet"
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    result = audit.verify_parquet(path, expected_sha256=digest, expected_bytes=len(payload))
    assert result["file_sha256"] == digest
    assert result["file_bytes"] == len(payload)

    with pytest.raises(ValueError, match="sha256 mismatch"):
        audit.verify_parquet(path, expected_sha256="0" * 64, expected_bytes=len(payload))
    with pytest.raises(ValueError, match="size mismatch"):
        audit.verify_parquet(path, expected_sha256=digest, expected_bytes=len(payload) + 1)
    tampered = tmp_path / "tampered.parquet"
    tampered.write_bytes(payload + b"x")
    with pytest.raises(ValueError, match="size mismatch|sha256 mismatch"):
        audit.verify_parquet(tampered, expected_sha256=digest, expected_bytes=len(payload))


class _Hub:
    """자료 저장소 흉내. 정한 응답을 차례로 돌려주고 받은 주소를 남긴다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *replies: tuple[int, bytes]) -> None:
        self.replies, self.urls, self.slept = list(replies), [], []
        client = httpx.Client(transport=httpx.MockTransport(self.reply))
        monkeypatch.setattr(audit.httpx, "stream", client.stream)
        monkeypatch.setattr(sys.modules["studio_hub"]._hub.time, "sleep", self.slept.append)

    def reply(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        status, body = self.replies.pop(0)
        return httpx.Response(status, content=body)


def _pin(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    """고정값 검사는 그대로 두고, 시험용 내용의 크기와 해시로만 바꾼다."""
    monkeypatch.setattr(audit.verify_parquet, "__defaults__", (hashlib.sha256(body).hexdigest(), len(body)))


def test_download_without_a_cache_retries_then_keeps_the_pinned_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """캐시가 있으면 이 경로를 지나지 않아, 없는 함수를 불러도 CI가 통과했다."""
    body = b"pinned parquet"
    _pin(monkeypatch, body)
    hub = _Hub(monkeypatch, (503, b"busy"), (200, body))
    path = audit.download_pinned(tmp_path / "empty")
    assert path.read_bytes() == body and hub.slept == [2.0]
    assert (
        hub.urls
        == [f"https://huggingface.co/datasets/{audit.DATASET}/resolve/{audit.REVISION}/{audit.PARQUET_PATH}"] * 2
    )
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert audit.download_pinned(tmp_path / "empty") == path and len(hub.urls) == 2  # 다시 받지 않는다
    # 받아 둔 파일이 고정한 해시와 다르면 버리고 다시 받는다
    path.write_bytes(b"broken")
    hub.replies.append((200, body))
    assert audit.download_pinned(tmp_path / "empty").read_bytes() == body and len(hub.urls) == 3


def test_download_does_not_retry_a_missing_file_or_accept_other_content(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    _pin(monkeypatch, b"pinned parquet")
    hub = _Hub(monkeypatch, (404, b""), (200, b"other content!"))
    with pytest.raises(httpx.HTTPStatusError):
        audit.download_pinned(tmp_path)
    assert hub.slept == [] and len(hub.urls) == 1
    with pytest.raises(ValueError, match="sha256 mismatch"):
        audit.load_pinned_rows(None, tmp_path)


def test_scripts_only_use_names_that_exist_in_the_runtime():
    """함수를 옮길 때 호출부가 빠지면, 그 줄이 실행되기 전에 여기서 실패한다."""
    missing: list[str] = []
    checked = 0
    for path in sorted((ROOT / "scripts").glob("*.py")):
        nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
        modules: dict[str, ModuleType] = {}
        for node in nodes:
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("rag_studio"):
                continue
            package = importlib.import_module(str(node.module))
            for name in node.names:
                if not hasattr(package, name.name):
                    try:
                        importlib.import_module(f"{node.module}.{name.name}")
                    except ModuleNotFoundError:
                        missing.append(f"{path.name}:{node.lineno} {node.module}.{name.name}")
                        continue
                found = getattr(package, name.name)
                if isinstance(found, ModuleType):
                    modules[name.asname or name.name] = found
        for node in nodes:
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules:
                checked += 1
                if not hasattr(modules[node.value.id], node.attr):
                    missing.append(f"{path.name}:{node.lineno} {node.value.id}.{node.attr}")
    assert checked > 300 and missing == []


def test_repo_manifest_declares_pinned_dataset_hashes_and_gates():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert report_mod.validate_manifest(manifest) == []
    assert manifest["automatic_promotion"] is False
    ko = manifest["korean"]
    assert ko["revision"] == "01aad23853355e5f4f6317eeaaa8186811424834"
    assert ko["file_sha256"] == "03c3e9247a1035e7ee0ef7db4487292cc597e09a7a9d3fa4597718a6551e360d"
    assert len(ko["question_ids"]) == 24 and len(ko["distractor_ids"]) == 8
    assert len(ko["context_sha256"]) == 32
    assert (
        ko["chunking"]["config_hash"]
        == chunking.ChunkConfig(method="paragraph", max_chars=800, overlap_chars=50, respect_pages=True).hash()
    )
    for name in ko["required_candidates"]:
        assert ko["candidates"][name]["config_hash"] == audit.spec_for(name).config_hash()
    assert set(manifest["english"]["datasets"]) == {"hotpot", "nfcorpus", "scifact"}


# ---------------------------------------------------------------- selection and chunk mapping


def test_select_contexts_is_deterministic_and_filters_ineligible():
    rows = []
    for i in range(40):
        answer = f"정답{i:03d}"
        context = f"문서 {i}의 본문이며 {answer} 값을 가집니다."
        rows.append(_row(f"q-{i:03d}", context, answer))
    rows.append(_row("too-long", "가" * 3001 + "정답", "정답"))
    rows.append(
        {
            "id": "missing-answer",
            "title": "테스트",
            "question": "질문?",
            "context": "본문에 없는 답",
            "answers": {"text": ["없는답"], "answer_start": [0]},
        }
    )
    # Duplicate context should only be counted once.
    rows.append(_row("dup-context", rows[0]["context"], rows[0]["answers"]["text"][0]))
    first = audit.select_contexts(rows)
    second = audit.select_contexts(list(reversed(rows)))
    assert [r["id"] for r in first["questions"]] == [r["id"] for r in second["questions"]]
    assert [r["id"] for r in first["distractors"]] == [r["id"] for r in second["distractors"]]
    assert len(first["questions"]) == 24 and len(first["distractors"]) == 8
    chosen = first["questions"] + first["distractors"]
    assert len({r["context"] for r in chosen}) == 32
    assert all(r["id"] not in ("too-long", "missing-answer", "dup-context") for r in chosen)
    expected_first = min(
        (r for r in rows if r["id"] not in ("too-long", "missing-answer", "dup-context")),
        key=lambda r: hashlib.sha256(("rs-korean-v1:" + r["id"]).encode()).hexdigest(),
    )
    assert first["questions"][0]["id"] == expected_first["id"]


def test_build_corpus_maps_answer_span_to_overlapping_gold_chunks():
    # No sentence punctuation: fixed chunker cuts [0,50) then [40,...), so an answer at [47,53) overlaps both chunks.
    text = "".join(chr(0xAC00 + (i % 28)) for i in range(120))
    answer = text[47:53]
    row = {
        "id": "span-row",
        "title": "t",
        "question": "질문?",
        "context": text,
        "answers": {"text": [answer], "answer_start": [47]},
    }
    cfg = chunking.ChunkConfig(method="fixed", max_chars=50, overlap_chars=10, respect_pages=False)
    corpus = audit.build_corpus({"questions": [row], "distractors": []}, cfg)
    assert corpus["chunking"]["config_hash"] == cfg.hash()
    assert corpus["chunking"]["chunks"] == len(corpus["records"]) == corpus["chunking"]["chunks_per_document"]["q00"]
    case = corpus["cases"][0]
    assert case["gold_chunk_ids"] == ["q00:0000", "q00:0001"]
    for record in corpus["records"]:
        assert record.text == text[record.meta["char_start"] : record.meta["char_end"]]
        assert record.id.startswith("q00:")
    assert all(gid in {r.id for r in corpus["records"]} for gid in case["gold_chunk_ids"])


def test_build_corpus_recovers_answer_start_when_offset_is_off():
    context = "첫 문장입니다. 정답은 임호테프 입니다."
    row = {
        "id": "offset-row",
        "title": "t",
        "question": "질문?",
        "context": context,
        "answers": {"text": ["임호테프"], "answer_start": [context.index("임호테프") + 1]},
    }
    corpus = audit.build_corpus({"questions": [row], "distractors": []})
    assert corpus["cases"][0]["gold_chunk_ids"] == ["q00:0000"]


# ---------------------------------------------------------------- retrieval scoring


def test_retrieval_metrics_hand_calculated():
    m = audit.retrieval_metrics(["a", "b", "c"], ["b"])
    assert m["hit_at_1"] == 0.0 and m["hit_at_3"] == 1.0 and m["hit_at_5"] == 1.0
    assert m["recall_at_3"] == 1.0
    assert m["mrr"] == 0.5
    assert math.isclose(m["ndcg_at_5"], 1 / math.log2(3), rel_tol=1e-12)

    m2 = audit.retrieval_metrics(["a", "c", "d", "b", "e"], ["a", "b"])
    assert m2["hit_at_1"] == 1.0
    assert m2["recall_at_3"] == 0.5
    assert m2["recall_at_5"] == 1.0
    assert m2["mrr"] == 1.0
    expected = (1 + 1 / math.log2(5)) / (1 + 1 / math.log2(3))
    assert math.isclose(m2["ndcg_at_5"], expected, rel_tol=1e-12)

    m3 = audit.retrieval_metrics(["x", "y"], ["z"])
    assert m3["hit_at_5"] == 0.0 and m3["mrr"] == 0.0 and m3["ndcg_at_5"] == 0.0


def test_spec_for_all_candidates_is_valid_and_deterministic():
    for name in audit.CANDIDATES:
        spec = audit.spec_for(name)
        assert validate_spec(spec) == []
        assert spec.config_hash() == audit.spec_for(name).config_hash()
    assert audit.spec_for("bm25_char_bigram").config_hash() != audit.spec_for("bm25_kiwi").config_hash()
    with pytest.raises(ValueError, match="unknown candidate"):
        audit.spec_for("nope")


def test_real_engine_bm25_retrieval_and_extractive_are_deterministic():
    selection = _selection(count=3, distractors=2)
    corpus = audit.build_corpus(selection)
    spec = audit.spec_for("bm25_char_bigram")
    art = engine.build_offline(spec, corpus["records"])
    first = audit.evaluate_retrieval(spec, art, corpus["cases"])
    second = audit.evaluate_retrieval(spec, art, corpus["cases"])
    assert first["aggregate"]["n"] == 3
    for key in ("hit_at_1", "hit_at_3", "hit_at_5", "recall_at_3", "recall_at_5", "mrr", "ndcg_at_5"):
        assert math.isclose(first["aggregate"][key], second["aggregate"][key], rel_tol=1e-12)
    assert [row["id"] for row in first["rows"]] == [case["id"] for case in corpus["cases"]]
    assert all(row["ranked"] and set(row["ranked"]) <= art.corpus.keys() for row in first["rows"])

    extractive = audit.evaluate_extractive(art, corpus["cases"], first["rows"])
    again = audit.evaluate_extractive(art, corpus["cases"], second["rows"])
    assert extractive["summary"] == again["summary"]
    assert extractive["summary"]["n"] == 3
    assert 0.0 <= extractive["summary"]["coverage"] <= 1.0
    assert extractive["summary"]["citation_accuracy_all"] is not None


# ---------------------------------------------------------------- retrieval_only fallback and schema


def test_probe_ollama_reports_unreachable_without_server(monkeypatch: pytest.MonkeyPatch):
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(audit.httpx, "get", fail)
    probe = audit.probe_ollama("http://127.0.0.1:11434", "qwen2.5:3b")
    assert probe["available"] is False
    assert probe["reason"].startswith("unreachable:")
    assert probe["model"] is None


def test_probe_ollama_rejects_remote_or_missing_model(monkeypatch: pytest.MonkeyPatch):
    class FakeResponse:
        def __init__(self, payload: dict[str, Any]):
            self.payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self.payload

    monkeypatch.setattr(
        audit.httpx,
        "get",
        lambda *a, **k: FakeResponse({"models": [{"name": "qwen2.5:3b", "remote_host": "example.com"}]}),
    )
    assert audit.probe_ollama("http://127.0.0.1:11434", "qwen2.5:3b")["reason"] == "remote_model_not_allowed"
    monkeypatch.setattr(audit.httpx, "get", lambda *a, **k: FakeResponse({"models": [{"name": "other"}]}))
    assert audit.probe_ollama("http://127.0.0.1:11434", "qwen2.5:3b")["reason"].startswith("model_not_found")
    monkeypatch.setattr(audit.httpx, "get", lambda *a, **k: FakeResponse({"models": [{"name": "qwen2.5:3b"}]}))
    probe = audit.probe_ollama("http://127.0.0.1:11434", "qwen2.5:3b")
    assert probe["available"] is True and probe["model"] == {"name": "qwen2.5:3b"}


def test_build_report_retrieval_only_fallback_and_deterministic_schema(monkeypatch: pytest.MonkeyPatch):
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(audit.httpx, "get", fail)
    selection = audit.select_contexts(
        [_row(f"r{i}", f"문서 {i}에서 정답{i:03d}을 찾습니다.", f"정답{i:03d}") for i in range(32)]
    )
    corpus = audit.build_corpus(selection)
    provenance = {
        "dataset": audit.DATASET,
        "split": audit.SPLIT,
        "source": f"https://huggingface.co/datasets/{audit.DATASET}",
        "revision": audit.REVISION,
        "file": audit.PARQUET_PATH,
        "file_sha256": audit.PARQUET_SHA256,
        "file_bytes": audit.PARQUET_BYTES,
        "rows": 5774,
    }
    report = audit.build_report(
        provenance,
        selection,
        corpus,
        None,
        dense=False,
        require_dense=False,
        ollama_base=audit.DEFAULT_OLLAMA,
        ollama_model=audit.DEFAULT_MODEL,
        use_llm=True,
    )
    assert report["automatic_promotion"] is False
    assert report["schema_version"] == "bilingual-retrieval-v1"
    assert report["dataset"]["revision"] == audit.REVISION
    assert report["dataset"]["file_sha256"] == audit.PARQUET_SHA256
    assert report["config_hash_manifest"]["chunking"]["config_hash"] == audit.CHUNK_CONFIG.hash()
    assert set(report["config_hash_manifest"]["candidates"]) == set(audit.CANDIDATES)
    assert report["candidates"]["dense_e5_small_q8"]["status"] == "skipped"
    for name in ("bm25_char_bigram", "bm25_kiwi"):
        cand = report["candidates"][name]
        assert cand["status"] == "measured"
        gen = cand["generation"]
        assert gen["mode"] == "retrieval_only"
        assert gen["ollama"]["available"] is False
        assert gen["coverage"] is None
        assert gen["citation_precision_answered"] is None
        assert gen["citation_accuracy_all"] is None
        assert gen["llm"] is None
        assert gen["extractive"]["summary"]["n"] == 24
        assert "coverage" in gen["extractive"]["summary"]
        assert cand["retrieval"]["aggregate"]["n"] == 24
    assert report_mod.nonfinite_paths(report, "report") == []

    again = audit.build_report(
        provenance,
        selection,
        corpus,
        None,
        dense=False,
        require_dense=False,
        ollama_base=audit.DEFAULT_OLLAMA,
        ollama_model=audit.DEFAULT_MODEL,
        use_llm=True,
    )
    assert report["config_manifest_sha256"] == again["config_manifest_sha256"]
    assert set(report) == set(again)
    assert set(report["candidates"]["bm25_char_bigram"]) == set(again["candidates"]["bm25_char_bigram"])


def test_require_dense_fails_closed_when_model_dir_missing(monkeypatch: pytest.MonkeyPatch):
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(audit.httpx, "get", fail)
    selection = audit.select_contexts(
        [_row(f"r{i}", f"문서 {i}에서 정답{i:03d}을 찾습니다.", f"정답{i:03d}") for i in range(32)]
    )
    corpus = audit.build_corpus(selection)
    with pytest.raises(ValueError, match="dense embedding model required"):
        audit.build_report(
            {
                "dataset": audit.DATASET,
                "split": audit.SPLIT,
                "revision": audit.REVISION,
                "file": audit.PARQUET_PATH,
                "file_sha256": audit.PARQUET_SHA256,
                "file_bytes": audit.PARQUET_BYTES,
            },
            selection,
            corpus,
            None,
            dense=True,
            require_dense=True,
            ollama_base=audit.DEFAULT_OLLAMA,
            ollama_model=audit.DEFAULT_MODEL,
            use_llm=False,
        )


# ---------------------------------------------------------------- manifest gates


def _report_for_gates(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(audit.httpx, "get", fail)
    selection = _selection()
    corpus = audit.build_corpus(selection)
    provenance = {
        "dataset": audit.DATASET,
        "split": audit.SPLIT,
        "source": f"https://huggingface.co/datasets/{audit.DATASET}",
        "revision": audit.REVISION,
        "file": audit.PARQUET_PATH,
        "file_sha256": audit.PARQUET_SHA256,
        "file_bytes": audit.PARQUET_BYTES,
        "rows": 5774,
    }
    return audit.build_report(
        provenance,
        selection,
        corpus,
        None,
        dense=False,
        require_dense=False,
        ollama_base=audit.DEFAULT_OLLAMA,
        ollama_model=audit.DEFAULT_MODEL,
        use_llm=False,
    )


def test_check_korean_passes_then_fails_on_threshold_hash_and_nan(monkeypatch: pytest.MonkeyPatch):
    report = _report_for_gates(monkeypatch)
    manifest = _fake_manifest(report)
    result = report_mod.check_korean(manifest, report)
    assert result["passed"] is True
    assert result["failed_checks"] == []
    assert set(result["candidates"]) == {"bm25_char_bigram", "bm25_kiwi"}
    assert result["candidates"]["bm25_char_bigram"]["generation"]["mode"] == "retrieval_only"
    assert result["candidates"]["bm25_char_bigram"]["generation"]["coverage"] is None

    strict = copy.deepcopy(manifest)
    strict["korean"]["candidates"]["bm25_char_bigram"]["thresholds"]["hit_at_3"] = 1.01
    failed = report_mod.check_korean(strict, report)
    assert failed["passed"] is False
    assert any("bm25_char_bigram:hit_at_3" in name for name in failed["failed_checks"])

    tampered = copy.deepcopy(report)
    tampered["dataset"]["file_sha256"] = "0" * 64
    tampered["selection"]["question_ids"] = tampered["selection"]["question_ids"][1:]
    tampered["chunking"]["config_hash"] = "f" * 64
    bad = report_mod.check_korean(manifest, tampered)
    assert bad["passed"] is False
    assert {"dataset_sha256", "question_ids", "chunking_config_hash"} <= set(bad["failed_checks"])

    nan_report = copy.deepcopy(report)
    nan_report["candidates"]["bm25_char_bigram"]["retrieval"]["aggregate"]["mrr"] = float("nan")
    nan_result = report_mod.check_korean(manifest, nan_report)
    assert nan_result["passed"] is False
    assert "finite_metrics" in nan_result["failed_checks"]


def test_check_english_is_delegated_without_artifacts_and_gated_with_them(tmp_path: Path):
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    delegated = report_mod.check_english(manifest, None)
    assert delegated["evaluated"] is False
    assert delegated["passed"] is None
    assert delegated["status"] == "delegated_to_protected_regression"
    assert set(delegated["thresholds"]) == {"hotpot", "nfcorpus", "scifact"}
    assert delegated["reference_measurement"]["commit"] == "4986354476b9af3ef735621415ec98b7026150ae"

    tiny = copy.deepcopy(manifest["english"])
    tiny["reference_measurement"] = None
    tiny["datasets"] = {}
    for name, queries in (("hotpot", 2), ("nfcorpus", 2), ("scifact", 2)):
        original = manifest["english"]["datasets"][name]
        spec: dict[str, Any] = {
            "queries": queries,
            "provenance": {},
            "thresholds": {next(iter(original["thresholds"])): {}},
            "required_candidates": [next(iter(original["thresholds"]))],
        }
        candidate = spec["required_candidates"][0]
        folder = tmp_path / f"protected-{name}"
        folder.mkdir()
        metric_names = ["ndcg5", "recall5", "all5"] if name == "hotpot" else ["ndcg", "recall"]
        for metric in metric_names:
            spec["thresholds"][candidate][metric] = 0.5
        after_provenance: dict[str, Any] = {"file_sha256": f"{name}-sha"}
        if name == "hotpot":
            ids = ["id-1", "id-2"]
            after_provenance["ids"] = ids
            spec["provenance"] = {"file_sha256": "hotpot-sha"}
            spec["query_ids_sha256"] = hashlib.sha256(",".join(ids).encode()).hexdigest()
        else:
            after_provenance.update(
                {
                    "source": f"https://example/{name}",
                    "corpus_revision": f"{name}-corpus",
                    "qrels_revision": f"{name}-qrels",
                    "file_sha256": {"corpus": "c"},
                }
            )
            spec["provenance"] = dict(after_provenance)
        summary = {
            "dataset": name,
            "passed": True,
            "protected": {
                candidate: {
                    "passed": True,
                    "scores": {metric: {"after": 0.9} for metric in metric_names},
                }
            },
        }
        after = {
            "dataset": name,
            "provenance": after_provenance,
            "protected": {candidate: {"rows": {"q1": {}, "q2": {}}}},
        }
        (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (folder / "after.json").write_text(json.dumps(after), encoding="utf-8")
        tiny["datasets"][name] = spec
    tested = report_mod.check_english({"english": tiny}, tmp_path)
    assert tested["evaluated"] is True and tested["passed"] is True
    assert tested["failed_checks"] == []

    # Below-threshold or non-fail-closed protected results must fail.
    hotpot_summary = json.loads((tmp_path / "protected-hotpot" / "summary.json").read_text(encoding="utf-8"))
    candidate = next(iter(tiny["datasets"]["hotpot"]["thresholds"]))
    first_metric = next(iter(tiny["datasets"]["hotpot"]["thresholds"][candidate]))
    hotpot_summary["protected"][candidate]["scores"][first_metric]["after"] = 0.1
    (tmp_path / "protected-hotpot" / "summary.json").write_text(json.dumps(hotpot_summary), encoding="utf-8")
    failed = report_mod.check_english({"english": tiny}, tmp_path)
    assert failed["passed"] is False
    assert any("hotpot" in name and first_metric in name for name in failed["failed_checks"])
    hotpot_summary["protected"][candidate]["scores"][first_metric]["after"] = 0.9
    hotpot_summary["passed"] = False
    (tmp_path / "protected-hotpot" / "summary.json").write_text(json.dumps(hotpot_summary), encoding="utf-8")
    parity_failed = report_mod.check_english({"english": tiny}, tmp_path)
    assert parity_failed["passed"] is False
    assert "english:hotpot:fail_closed_passed" in parity_failed["failed_checks"]


def test_build_report_combined_marks_delegated_english_and_enforces_korean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    report = _report_for_gates(monkeypatch)
    manifest = _fake_manifest(report)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    combined = report_mod.build_report(manifest, manifest_path, report, None)
    assert combined["automatic_promotion"] is False
    assert combined["korean"]["gates"]["passed"] is True
    assert combined["english"]["status"] == "delegated_to_protected_regression"
    assert combined["english"]["gates"] == {"evaluated": False, "passed": None, "failed_checks": []}
    assert combined["gates"]["passed"] is True
    assert combined["gates"]["evaluated"] == ["korean"]
    assert report_mod.nonfinite_paths(combined, "combined") == []
