"""Pinned Korean KorQuAD retrieval E2E audit through the real Studio engine.

Flow: pinned KorQuAD validation parquet (SHA-256 verified) -> deterministic 24 question + 8 distractor
contexts -> Studio chunking -> BM25 / E5 dense / RRF hybrid retrieval -> Hit@K, Recall@K, MRR, nDCG@K
-> extractive and optional local Ollama generation + citation metrics.

When no local Ollama server is reachable the generation section reports ``retrieval_only`` and leaves
LLM metrics unmeasured (null) instead of inventing values. No paid API is called and nothing is promoted
to product defaults.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from typing import Any

import httpx
from studio_hub import hub_retry

from rag_studio.application import model_library, pipelines
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import chunking, engine, generate, llm

DATASET = "KorQuAD/squad_kor_v1"
SPLIT = "validation"
REVISION = "01aad23853355e5f4f6317eeaaa8186811424834"
PARQUET_PATH = "squad_kor_v1/validation-00000-of-00001.parquet"
PARQUET_SHA256 = "03c3e9247a1035e7ee0ef7db4487292cc597e09a7a9d3fa4597718a6551e360d"
PARQUET_BYTES = 1_159_740
MAX_BYTES = 40 * 1024 * 1024
SELECTION_PREFIX = "rs-korean-v1:"
MAX_CONTEXT_CHARS = 3000
QUESTION_COUNT = 24
DISTRACTOR_COUNT = 8
CONTEXT_COUNT = QUESTION_COUNT + DISTRACTOR_COUNT
CHUNK_CONFIG = chunking.ChunkConfig(method="paragraph", max_chars=800, overlap_chars=50, respect_pages=True)
TOP_K = 10
EVIDENCE_K = 5
METRIC_KS = (1, 3, 5)
CANDIDATES = ("bm25_char_bigram", "bm25_kiwi", "dense_e5_small_q8", "dense_hybrid_rrf")
DENSE_CANDIDATES = ("dense_e5_small_q8", "dense_hybrid_rrf")
HYBRID_BM25_TOKENIZER = "kiwi"
DEFAULT_OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:3b"
RAW_LIMIT = 2000


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_parquet(
    path: Path, expected_sha256: str = PARQUET_SHA256, expected_bytes: int = PARQUET_BYTES
) -> dict[str, Any]:
    """Fail closed when the pinned KorQuAD file is missing, oversized, or differs."""

    if not path.is_file():
        raise ValueError(f"KorQuAD parquet not found: {path}")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise ValueError("KorQuAD parquet exceeds size limit")
    if expected_bytes and size != expected_bytes:
        raise ValueError(f"KorQuAD parquet size mismatch: {size} != {expected_bytes}")
    digest = sha256_file(path)
    if digest != expected_sha256:
        raise ValueError(f"KorQuAD parquet sha256 mismatch: {digest} != {expected_sha256}")
    return {"file": PARQUET_PATH, "file_sha256": digest, "file_bytes": size}


def read_rows(path: Path) -> list[dict[str, Any]]:
    parquet = importlib.import_module("pyarrow.parquet")
    rows: list[dict[str, Any]] = parquet.read_table(path).to_pylist()
    return rows


def download_pinned(folder: Path) -> Path:
    """Stream the pinned revision file into the cache directory (size bounded, HTTP status checked)."""

    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "korquad-validation-00000-of-00001.parquet"
    if dest.is_file():
        try:
            verify_parquet(dest)
            return dest
        except ValueError:
            dest.unlink()
    url = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}/{PARQUET_PATH}"
    partial = dest.with_suffix(".part")
    hub_retry(lambda: _stream(url, partial))
    partial.replace(dest)
    return dest


def _stream(url: str, partial: Path) -> None:
    with httpx.stream("GET", url, follow_redirects=True, timeout=90.0) as response, partial.open("wb") as stream:
        response.raise_for_status()
        total = 0
        for block in response.iter_bytes():
            total += len(block)
            if total > MAX_BYTES:
                raise ValueError("KorQuAD parquet exceeds size limit")
            stream.write(block)


def load_pinned_rows(parquet: Path | None, cache: Path | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if parquet is not None:
        path = parquet
        pin = verify_parquet(path)
        rows = read_rows(path)
    elif cache is not None:
        path = download_pinned(cache)
        pin = verify_parquet(path)
        rows = read_rows(path)
    else:
        with tempfile.TemporaryDirectory(prefix="korquad-") as temp:
            path = download_pinned(Path(temp))
            pin = verify_parquet(path)
            rows = read_rows(path)
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("unexpected KorQuAD validation release")
    provenance = {
        "dataset": DATASET,
        "split": SPLIT,
        "source": f"https://huggingface.co/datasets/{DATASET}",
        "revision": REVISION,
        **pin,
        "rows": len(rows),
    }
    return rows, provenance


def select_contexts(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Deterministic hash selection shared with the Korean generation audit (24 questions + 8 distractors)."""

    eligible = [
        row
        for row in rows
        if 0 < len(row["context"]) <= MAX_CONTEXT_CHARS
        and row["answers"]["text"]
        and all(answer in row["context"] for answer in row["answers"]["text"])
    ]
    ordered = sorted(eligible, key=lambda row: hashlib.sha256((SELECTION_PREFIX + row["id"]).encode()).hexdigest())
    chosen: list[dict[str, Any]] = []
    contexts: set[str] = set()
    for row in ordered:
        if row["context"] in contexts:
            continue
        contexts.add(row["context"])
        chosen.append(row)
        if len(chosen) == CONTEXT_COUNT:
            break
    if len(chosen) != CONTEXT_COUNT:
        raise ValueError("insufficient distinct KorQuAD contexts")
    return {"questions": chosen[:QUESTION_COUNT], "distractors": chosen[QUESTION_COUNT:CONTEXT_COUNT]}


def _answer_ranges(row: dict[str, Any]) -> list[tuple[str, int, int]]:
    context = row["context"]
    ranges = []
    for text, start in zip(row["answers"]["text"], row["answers"]["answer_start"], strict=True):
        start = int(start)
        if context[start : start + len(text)] != text:
            recovered = context.find(text)
            if recovered < 0:
                raise ValueError(f"gold answer not found in context: {row['id']}")
            start = recovered
        ranges.append((text, start, start + len(text)))
    return ranges


def build_corpus(
    selection: dict[str, list[dict[str, Any]]], cfg: chunking.ChunkConfig = CHUNK_CONFIG
) -> dict[str, Any]:
    """Chunk all 32 contexts with the real Studio chunker and map each gold answer span to overlapping chunks."""

    docs: list[tuple[str, str, dict[str, Any]]] = []
    for i, row in enumerate(selection["questions"]):
        docs.append((f"q{i:02d}", "question", row))
    for i, row in enumerate(selection["distractors"]):
        docs.append((f"d{i:02d}", "distractor", row))
    records: list[engine.ChunkRecord] = []
    spans_by_doc: dict[str, list[chunking.ChunkSpan]] = {}
    doc_hashes: dict[str, str] = {}
    for doc_id, _role, row in docs:
        context = row["context"]
        spans = chunking.chunk(context, [chunking.BlockSpan(0, len(context))], cfg)
        if not spans:
            raise ValueError(f"no chunks produced for {doc_id}")
        spans_by_doc[doc_id] = spans
        doc_hashes[doc_id] = hashlib.sha256(context.encode("utf-8")).hexdigest()
        for span in spans:
            records.append(
                engine.ChunkRecord(
                    id=f"{doc_id}:{span.seq:04d}",
                    text=span.text,
                    meta={
                        "document_id": doc_id,
                        "seq": span.seq,
                        "char_start": span.char_start,
                        "char_end": span.char_end,
                        "content_hash": span.content_hash,
                        "revision_id": doc_id,
                    },
                )
            )
    records.sort(key=lambda record: record.id)
    cases = []
    for i, row in enumerate(selection["questions"]):
        doc_id = f"q{i:02d}"
        spans = spans_by_doc[doc_id]
        gold: set[str] = set()
        for _text, start, end in _answer_ranges(row):
            overlapping = [
                f"{doc_id}:{span.seq:04d}" for span in spans if span.char_start < end and start < span.char_end
            ]
            if not overlapping:
                raise ValueError(f"gold span does not overlap any chunk: {row['id']}")
            gold.update(overlapping)
        cases.append(
            {
                "id": row["id"],
                "question": row["question"],
                "answers": list(row["answers"]["text"]),
                "gold_document_id": doc_id,
                "gold_chunk_ids": sorted(gold),
            }
        )
    return {
        "records": records,
        "cases": cases,
        "documents": len(docs),
        "document_hashes": doc_hashes,
        "chunking": {
            "config": asdict(cfg),
            "config_hash": cfg.hash(),
            "chunks": len(records),
            "chunks_per_document": {doc_id: len(spans) for doc_id, spans in spans_by_doc.items()},
        },
    }


def spec_for(candidate: str) -> PipelineSpec:
    if candidate not in CANDIDATES:
        raise ValueError(f"unknown candidate: {candidate}")
    nodes: list[dict[str, Any]] = [
        {"id": "src", "type": "source.snapshot"},
        {"id": "q", "type": "query.input"},
    ]
    offline, online = ["src"], ["q"]
    edges: list[list[str]] = []
    uses_bm25 = candidate in ("bm25_char_bigram", "bm25_kiwi", "dense_hybrid_rrf")
    tokenizer = {
        "bm25_char_bigram": "char_bigram",
        "bm25_kiwi": "kiwi",
        "dense_hybrid_rrf": HYBRID_BM25_TOKENIZER,
    }.get(candidate)
    if uses_bm25 and tokenizer:
        nodes.extend(
            [
                {"id": "bi", "type": "index.bm25", "params": {"tokenizer": tokenizer}},
                {"id": "bm", "type": "retrieve.bm25", "params": {"k": TOP_K}},
            ]
        )
        offline.append("bi")
        online.append("bm")
        edges.extend([["src", "bi"], ["bi", "bm"], ["q", "bm"]])
    if candidate in DENSE_CANDIDATES:
        nodes.extend(
            [
                {"id": "di", "type": "index.dense", "params": {"embedder": model_library.MODEL}},
                {"id": "de", "type": "retrieve.dense", "params": {"k": TOP_K}},
            ]
        )
        offline.append("di")
        online.append("de")
        edges.extend([["src", "di"], ["di", "de"], ["q", "de"]])
    if candidate == "dense_hybrid_rrf":
        nodes.append({"id": "fuse", "type": "fuse.rrf", "params": {"k": 60, "top": TOP_K}})
        online.append("fuse")
        edges.extend([["bm", "fuse"], ["de", "fuse"]])
    return PipelineSpec.model_validate(
        {"nodes": nodes, "edges": edges, "lanes": {"offline": offline, "online": online}}
    )


def retrieval_metrics(ranked: list[str], gold: list[str], ks: tuple[int, ...] = METRIC_KS) -> dict[str, float]:
    gold_set = set(gold)
    if not gold_set:
        raise ValueError("empty gold chunk set")
    top = ranked[: max(ks)]
    metrics: dict[str, float] = {}
    for k in ks:
        metrics[f"hit_at_{k}"] = 1.0 if gold_set & set(ranked[:k]) else 0.0
        metrics[f"recall_at_{k}"] = len(gold_set & set(ranked[:k])) / len(gold_set)
    first = next((rank for rank, cid in enumerate(ranked, 1) if cid in gold_set), None)
    metrics["mrr"] = 1.0 / first if first else 0.0
    k_ndcg = 5
    rel = [1 if cid in gold_set else 0 for cid in top[:k_ndcg]]
    dcg = sum(value / math.log2(i + 2) for i, value in enumerate(rel))
    idcg = sum(1 / math.log2(i + 2) for i in range(min(len(gold_set), k_ndcg)))
    metrics["ndcg_at_5"] = dcg / idcg if idcg else 0.0
    return metrics


def evaluate_retrieval(
    spec: PipelineSpec,
    art: engine.Artifacts,
    cases: list[dict[str, Any]],
    embedders: Any = pipelines.embedder_factory,
) -> dict[str, Any]:
    rows = []
    times: list[float] = []
    for case in cases:
        start = time.perf_counter()
        hits, _stages, _notes = engine.run_online(spec, art, case["question"], embedders)
        elapsed = (time.perf_counter() - start) * 1000
        times.append(elapsed)
        ranked = [hit.chunk_id for hit in hits[:TOP_K]]
        if len(ranked) != len(set(ranked)) or not set(ranked) <= art.corpus.keys():
            raise ValueError("invalid retrieval ranking")
        metrics = retrieval_metrics(ranked, case["gold_chunk_ids"])
        first_rank = next((i for i, cid in enumerate(ranked, 1) if cid in set(case["gold_chunk_ids"])), None)
        rows.append(
            {
                "id": case["id"],
                "question": case["question"],
                "gold_chunk_ids": case["gold_chunk_ids"],
                "ranked": ranked,
                "first_gold_rank": first_rank,
                **metrics,
                "ms": elapsed,
            }
        )
    keys = ("hit_at_1", "hit_at_3", "hit_at_5", "recall_at_3", "recall_at_5", "mrr", "ndcg_at_5")
    aggregate: dict[str, Any] = {"n": len(rows)}
    aggregate.update({key: mean(row[key] for row in rows) for key in keys})
    ordered_times = sorted(times)
    aggregate["p95_ms"] = ordered_times[max(0, math.ceil(len(ordered_times) * 0.95) - 1)]
    return {"aggregate": aggregate, "rows": rows}


def normalized(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKC", generate.CITE.sub("", text)).casefold()
    return "".join(c for c in text if not c.isspace() and not unicodedata.category(c).startswith("P"))


def answer_scores(answer: str, gold: str) -> tuple[float, float]:
    a, b = normalized(answer), normalized(gold)
    overlap = sum((Counter(a) & Counter(b)).values())
    return float(a == b), 2 * overlap / (len(a) + len(b)) if a and b else 0.0


def summarize_generation(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    answered = [row for row in rows if row["status"] == "answered"]
    correct_all = sum(1 for row in rows if row["correct_source"])
    correct_answered = sum(1 for row in answered if row["correct_source"])
    errors = Counter(row.get("error") for row in rows if row["status"] == "error" and row.get("error"))
    return {
        "n": total,
        "answered": len(answered),
        "status": dict(sorted(Counter(row["status"] for row in rows).items())),
        "coverage": len(answered) / total if total else 0.0,
        "em": mean(row["em"] for row in rows) if rows else 0.0,
        "char_f1": mean(row["char_f1"] for row in rows) if rows else 0.0,
        "citation_precision_answered": correct_answered / len(answered) if answered else None,
        "citation_accuracy_all": correct_all / total if total else 0.0,
        "answered_with_wrong_source": len(answered) - correct_answered,
        "error_counts": dict(sorted(errors.items())),
    }


def _generation_row(
    case: dict[str, Any], result: generate.GenResult, raw: str, usage: list[int] | None = None
) -> dict[str, Any]:
    pairs = [answer_scores(result.answer or "", gold) for gold in case["answers"]]
    gold = set(case["gold_chunk_ids"])
    return {
        "id": case["id"],
        "status": result.status,
        "error": (result.error or {}).get("code"),
        "em": max(pair[0] for pair in pairs),
        "char_f1": max(pair[1] for pair in pairs),
        "correct_source": bool(set(result.citations) & gold),
        "citations": result.citations,
        "answer": result.answer,
        "raw_response": (raw or "")[:RAW_LIMIT],
        "tokens": usage,
    }


def evaluate_extractive(
    art: engine.Artifacts, cases: list[dict[str, Any]], retrieval_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    by_id = {case["id"]: case for case in cases}
    rows = []
    for retrieval_row in retrieval_rows:
        case = by_id[retrieval_row["id"]]
        evidence = [generate.EvidenceItem(cid, art.corpus[cid].text) for cid in retrieval_row["ranked"][:EVIDENCE_K]]
        result = generate.extractive(case["question"], evidence, tokenizer="kiwi")
        if generate.verify_citations(result.citations, [e.chunk_id for e in evidence]):
            raise ValueError("forged extractive citation")
        rows.append(_generation_row(case, result, result.answer or ""))
    return {"summary": summarize_generation(rows), "rows": rows}


def probe_ollama(base_url: str, model: str) -> dict[str, Any]:
    try:
        response = httpx.get(base_url.rstrip("/") + "/api/tags", timeout=3.0, trust_env=False, follow_redirects=False)
        response.raise_for_status()
        tags = response.json()
    except Exception as exc:  # noqa: BLE001 — no local Ollama is the normal CI retrieval_only path
        return {"available": False, "reason": f"unreachable: {type(exc).__name__}", "base_url": base_url, "model": None}
    entry = next((row for row in tags.get("models", []) if row.get("name") == model), None)
    if entry is None:
        return {"available": False, "reason": f"model_not_found: {model}", "base_url": base_url, "model": None}
    if entry.get("remote_model") or entry.get("remote_host"):
        return {"available": False, "reason": "remote_model_not_allowed", "base_url": base_url, "model": None}
    return {"available": True, "reason": None, "base_url": base_url, "model": entry}


def evaluate_ollama(
    base_url: str,
    model: str,
    model_info: dict[str, Any],
    art: engine.Artifacts,
    cases: list[dict[str, Any]],
    retrieval_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    cfg = llm.ProviderConfig("ollama", base_url, model, timeout=90)
    by_id = {case["id"]: case for case in cases}
    rows = []
    for retrieval_row in retrieval_rows:
        case = by_id[retrieval_row["id"]]
        evidence = [generate.EvidenceItem(cid, art.corpus[cid].text) for cid in retrieval_row["ranked"][:EVIDENCE_K]]
        reply = llm.chat(
            cfg,
            generate.build_messages(case["question"], evidence, "grounded"),
            max_tokens=128,
            temperature=0,
            trust_env=False,
        )
        result = generate.parse_llm_answer(reply.text, evidence)
        if generate.verify_citations(result.citations, [e.chunk_id for e in evidence]):
            raise ValueError("forged LLM citation")
        rows.append(_generation_row(case, result, reply.text, [reply.tokens_in, reply.tokens_out]))
    return {"model": model_info, "summary": summarize_generation(rows), "rows": rows}


def build_report(
    provenance: dict[str, Any],
    selection: dict[str, list[dict[str, Any]]],
    corpus: dict[str, Any],
    models_dir: Path | None,
    *,
    dense: bool,
    require_dense: bool,
    ollama_base: str,
    ollama_model: str,
    use_llm: bool,
) -> dict[str, Any]:
    embedder_meta = None
    dense_reason = None
    dense_available = False
    if dense:
        if models_dir is None:
            dense_reason = "models_dir_not_supplied"
        else:
            try:
                embedder_meta = model_library.download(models_dir)
                pipelines.configure_models(models_dir)
                dense_available = True
            except Exception as exc:  # noqa: BLE001 — report why dense was skipped; --require-dense still fails
                dense_reason = f"{type(exc).__name__}: {exc}"
    else:
        dense_reason = "disabled_by_flag"
    if require_dense and not dense_available:
        raise ValueError(f"dense embedding model required but unavailable: {dense_reason}")

    ollama = (
        probe_ollama(ollama_base, ollama_model)
        if use_llm
        else {
            "available": False,
            "reason": "disabled_by_flag",
            "base_url": ollama_base,
            "model": None,
        }
    )
    generation_mode = "ollama" if ollama["available"] else "retrieval_only"
    records = corpus["records"]
    cases = corpus["cases"]
    candidates: dict[str, Any] = {}
    manifest_candidates: dict[str, Any] = {}
    for name in CANDIDATES:
        spec = spec_for(name)
        manifest_candidates[name] = {
            "config_hash": spec.config_hash(),
            "offline_hash": spec.config_hash("offline"),
        }
        if name in DENSE_CANDIDATES and not dense_available:
            candidates[name] = {"status": "skipped", "reason": dense_reason, "config_hash": spec.config_hash()}
            continue
        started = time.perf_counter()
        art = engine.build_offline(spec, records, pipelines.embedder_factory)
        build_ms = (time.perf_counter() - started) * 1000
        retrieval = evaluate_retrieval(spec, art, cases)
        extractive = evaluate_extractive(art, cases, retrieval["rows"])
        llm_block: dict[str, Any] | None = None
        if ollama["available"]:
            llm_block = evaluate_ollama(ollama_base, ollama_model, ollama["model"] or {}, art, cases, retrieval["rows"])
        summary = llm_block["summary"] if llm_block else None
        candidates[name] = {
            "status": "measured",
            "spec": spec.model_dump(mode="json"),
            "config_hash": spec.config_hash(),
            "offline_hash": spec.config_hash("offline"),
            "index_build_ms": build_ms,
            "retrieval": retrieval,
            "generation": {
                "mode": generation_mode,
                "ollama": {
                    "available": ollama["available"],
                    "reason": ollama["reason"],
                    "model": ollama["model"],
                },
                "coverage": summary["coverage"] if summary else None,
                "citation_precision_answered": summary["citation_precision_answered"] if summary else None,
                "citation_accuracy_all": summary["citation_accuracy_all"] if summary else None,
                "em": summary["em"] if summary else None,
                "char_f1": summary["char_f1"] if summary else None,
                "llm": llm_block,
                "extractive": extractive,
            },
        }
        print(
            json.dumps(
                {
                    "candidate": name,
                    **retrieval["aggregate"],
                    "generation_mode": generation_mode,
                    "extractive_coverage": extractive["summary"]["coverage"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    selection_summary = {
        "prefix": SELECTION_PREFIX,
        "question_ids": [row["id"] for row in selection["questions"]],
        "distractor_ids": [row["id"] for row in selection["distractors"]],
        "context_sha256": corpus["document_hashes"],
    }
    config_manifest = {
        "dataset": {
            key: provenance[key] for key in ("dataset", "split", "revision", "file", "file_sha256", "file_bytes")
        },
        "chunking": {
            "config": corpus["chunking"]["config"],
            "config_hash": corpus["chunking"]["config_hash"],
        },
        "candidates": manifest_candidates,
        "embedding_model_revision": (embedder_meta or {}).get("revision"),
        "metric_ks": list(METRIC_KS),
        "top_k": TOP_K,
        "evidence_k": EVIDENCE_K,
    }
    config_hash = hashlib.sha256(
        json.dumps(config_manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "schema_version": "bilingual-retrieval-v1",
        "language": "ko",
        "benchmark": "korean-korquad-retrieval-e2e",
        "scope": (
            "24 fixed KorQuAD validation questions over a 32-document pooled corpus of distinct contexts "
            "(24 gold + 8 distractor contexts); public validation slice, not fullwiki or official KorQuAD score"
        ),
        "dataset": provenance,
        "selection": selection_summary,
        "chunking": corpus["chunking"],
        "candidates": candidates,
        "embedding_model": embedder_meta,
        "ollama": ollama,
        "config_hash_manifest": config_manifest,
        "config_manifest_sha256": config_hash,
        "automatic_promotion": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--parquet", type=Path, default=None, help="pinned local parquet (still SHA-256 verified)")
    parser.add_argument("--cache", type=Path, default=None)
    parser.add_argument("--models", type=Path, default=None)
    parser.add_argument("--no-dense", action="store_true")
    parser.add_argument("--require-dense", action="store_true")
    parser.add_argument("--ollama-base", default=DEFAULT_OLLAMA)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--no-llm", action="store_true")
    args = parser.parse_args(argv)
    rows, provenance = load_pinned_rows(args.parquet, args.cache)
    selection = select_contexts(rows)
    corpus = build_corpus(selection)
    report = build_report(
        provenance,
        selection,
        corpus,
        args.models,
        dense=not args.no_dense,
        require_dense=args.require_dense,
        ollama_base=args.ollama_base,
        ollama_model=args.model,
        use_llm=not args.no_llm,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(args.out)
    print(
        json.dumps(
            {
                "out": str(args.out),
                "chunks": corpus["chunking"]["chunks"],
                "documents": corpus["documents"],
                "generation_mode": report["candidates"]["bm25_char_bigram"]["generation"]["mode"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
