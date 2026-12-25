"""Independent BEIR document/TSV ingestion and actual Studio graph evaluation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import io
import json
import math
import tempfile
import time
import zipfile
from pathlib import Path
from statistics import mean
from typing import Any

import httpx
from fastapi.testclient import TestClient
from huggingface_hub import hf_hub_download

from rag_studio.app import create_app
from rag_studio.application import jobs, model_library, pipelines
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import engine
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade

# Published BEIR archive checksums; MD5 is a release identity check, not a security signature.
RELEASES = {
    "nfcorpus": ("dev", "a89dba18a62ef92f7d323ec890a0d38d"),
    "scifact": ("train", "5f7d1de60b170fc8027bb7898e2efca1"),
}
HF_REVISIONS = {
    "nfcorpus": ("b5026a0e96e8a7ac4f95f482a596389289d46269", "a451b3b26d3ae1358f259c1a3a4dd61fcea35a65"),
    "scifact": ("b3b5335604bf5ee3c4447671af975ea25143d4f5", "2938d17dc3b09882fdb8c12bbbe2e2dc0e75a029"),
}
CANDIDATES = ("bm25", "coverage", "rank_blend", "sparse_hybrid", "dense", "dense_hybrid")
MAX_BYTES = 40 * 1024 * 1024
TOP_K = 100


def download(name: str, dest: Path) -> str:
    _, checksum = RELEASES[name]
    url = f"https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/{name}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        partial = dest.with_suffix(".part")
        with httpx.stream("GET", url, follow_redirects=True, timeout=90.0) as response, partial.open("wb") as stream:
            response.raise_for_status()
            total = 0
            for block in response.iter_bytes():
                total += len(block)
                if total > MAX_BYTES:
                    raise ValueError("archive exceeds size limit")
                stream.write(block)
        partial.replace(dest)
    if dest.stat().st_size > MAX_BYTES:
        raise ValueError("archive exceeds size limit")
    raw = dest.read_bytes()
    if hashlib.md5(raw, usedforsecurity=False).hexdigest() != checksum:
        raise ValueError("published BEIR archive checksum mismatch")
    return hashlib.sha256(raw).hexdigest()


def load_archive(path: Path, name: str, split: str) -> tuple[list[engine.ChunkRecord], dict, dict]:
    with zipfile.ZipFile(path) as archive:

        def member(filename: str) -> str:
            info = archive.getinfo(f"{name}/{filename}")
            if info.file_size > 128 * 1024 * 1024:
                raise ValueError("archive member exceeds size limit")
            return archive.read(info).decode("utf-8")

        corpus_rows = [json.loads(line) for line in member("corpus.jsonl").splitlines() if line.strip()]
        query_rows = [json.loads(line) for line in member("queries.jsonl").splitlines() if line.strip()]
        judgments = list(csv.DictReader(io.StringIO(member(f"qrels/{split}.tsv")), delimiter="\t"))
    return load_rows(corpus_rows, query_rows, judgments)


def load_rows(corpus_rows: list[dict], query_rows: list[dict], judgments: list[dict]) -> tuple[list, dict, dict]:
    corpus = []
    ids = set()
    for row in corpus_rows:
        cid = str(row["_id"])
        if cid in ids or not cid or any(ch.isspace() for ch in cid):
            raise ValueError("invalid or duplicate corpus ID")
        ids.add(cid)
        corpus.append(engine.ChunkRecord(cid, f"{row.get('title') or ''}\n{row['text']}".strip()))
    queries = {}
    for row in query_rows:
        qid = str(row["_id"])
        if qid in queries or not qid or not isinstance(row["text"], str) or not row["text"].strip():
            raise ValueError("invalid or duplicate query")
        queries[qid] = row["text"]
    qrels: dict[str, dict[str, int]] = {}
    for row in judgments:
        qid, cid, score = str(row["query-id"]), str(row["corpus-id"]), int(row["score"])
        if qid not in queries or cid not in ids or score < 0 or cid in qrels.get(qid, {}):
            raise ValueError("invalid relevance judgment")
        qrels.setdefault(qid, {})[cid] = score
    if not corpus or not qrels:
        raise ValueError("empty benchmark")
    return corpus, {qid: queries[qid] for qid in sorted(qrels)}, qrels


def load_hf(name: str, split: str, cache: Path) -> tuple[list, dict, dict, dict]:
    corpus_revision, qrels_revision = HF_REVISIONS[name]
    paths = {}
    hashes = {}
    for key, repo, revision, filename in (
        ("corpus", name, corpus_revision, "corpus/corpus-00000-of-00001.parquet"),
        ("queries", name, corpus_revision, "queries/queries-00000-of-00001.parquet"),
        ("qrels", f"{name}-qrels", qrels_revision, f"{split}.tsv"),
    ):
        path = Path(
            hf_hub_download(
                repo_id=f"BeIR/{repo}",
                repo_type="dataset",
                filename=filename,
                revision=revision,
                cache_dir=cache,
                token=False,
            )
        )
        if path.stat().st_size > MAX_BYTES:
            raise ValueError("dataset input exceeds size limit")
        paths[key] = path
        with path.open("rb") as stream:
            hashes[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    parquet = importlib.import_module("pyarrow.parquet")
    corpus_rows = parquet.read_table(paths["corpus"]).to_pylist()
    query_rows = parquet.read_table(paths["queries"]).to_pylist()
    with paths["qrels"].open(encoding="utf-8", newline="") as stream:
        judgments = list(csv.DictReader(stream, delimiter="\t"))
    corpus, queries, qrels = load_rows(corpus_rows, query_rows, judgments)
    provenance = {
        "source": f"https://huggingface.co/datasets/BeIR/{name}",
        "corpus_revision": corpus_revision,
        "qrels_revision": qrels_revision,
        "file_sha256": hashes,
    }
    return corpus, queries, qrels, provenance


def spec_for(candidate: str) -> PipelineSpec:
    nodes: list[dict[str, Any]] = [
        {"id": "src", "type": "source.snapshot"},
        {"id": "bi", "type": "index.bm25", "params": {"tokenizer": "char_bigram"}},
        {"id": "q", "type": "query.input"},
    ]
    offline, online = ["src", "bi"], ["q"]
    edges = [["src", "bi"]]
    if candidate != "dense":
        nodes.append({"id": "bm", "type": "retrieve.bm25", "params": {"k": TOP_K}})
        online.append("bm")
        edges.extend([["bi", "bm"], ["q", "bm"]])
    if candidate in ("coverage", "rank_blend"):
        nodes.append(
            {
                "id": "rr",
                "type": "rerank.lexical",
                "params": {"top": TOP_K, "tokenizer": "char_bigram", "strategy": candidate, "lexical_weight": 0.25},
            }
        )
        online.append("rr")
        edges.extend([["bm", "rr"], ["q", "rr"]])
    if candidate == "sparse_hybrid":
        nodes.extend(
            [
                {"id": "si", "type": "index.sparse", "params": {"tokenizer": "char_bigram"}},
                {"id": "sp", "type": "retrieve.sparse", "params": {"k": TOP_K}},
            ]
        )
        offline.append("si")
        online.append("sp")
        edges.extend([["src", "si"], ["si", "sp"], ["q", "sp"]])
    if candidate in ("dense", "dense_hybrid"):
        nodes.extend(
            [
                {"id": "di", "type": "index.dense", "params": {"embedder": model_library.MODEL}},
                {"id": "de", "type": "retrieve.dense", "params": {"k": TOP_K}},
            ]
        )
        offline.append("di")
        online.append("de")
        edges.extend([["src", "di"], ["di", "de"], ["q", "de"]])
    if candidate in ("sparse_hybrid", "dense_hybrid"):
        nodes.append({"id": "fuse", "type": "fuse.rrf", "params": {"top": TOP_K}})
        online.append("fuse")
        edges.extend([["bm", "fuse"], ["sp" if candidate == "sparse_hybrid" else "de", "fuse"]])
    if candidate not in CANDIDATES:
        raise ValueError("unknown candidate")
    return PipelineSpec.model_validate(
        {"nodes": nodes, "edges": edges, "lanes": {"offline": offline, "online": online}}
    )


def evaluate(spec: PipelineSpec, art: engine.Artifacts, queries: dict, qrels: dict) -> tuple[dict, dict]:
    run: dict[str, dict[str, float]] = {}
    traces = {}
    times = []
    for qid, question in queries.items():
        started = time.perf_counter()
        candidates, stages, _ = engine.run_online(spec, art, question, pipelines.embedder_factory)
        times.append((time.perf_counter() - started) * 1000)
        ids = [c.chunk_id for c in candidates]
        if len(ids) != len(set(ids)) or any(cid not in art.corpus for cid in ids):
            raise ValueError("invalid candidate ID")
        run[qid] = {cid: 1 / rank for rank, cid in enumerate(ids, 1)}
        traces[qid] = {
            "final_top10": ids[:10],
            "stages": {stage.name: [c.chunk_id for c in stage.candidates] for stage in stages},
        }
    # All retrieval is finished before relevance is used.
    scorer = importlib.import_module("pytrec_eval")
    scored = scorer.RelevanceEvaluator(qrels, {"ndcg_cut.10", "recall.10", "map_cut.10"}).evaluate(run)
    results = {}
    for qid, judgments in qrels.items():
        values = scored.get(qid, {})
        ranked = traces[qid]["final_top10"]
        ideal = sorted(judgments.values(), reverse=True)[:10]
        dcg = sum(judgments.get(cid, 0) / math.log2(i + 2) for i, cid in enumerate(ranked))
        idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
        ndcg = dcg / idcg if idcg else 0.0
        if not math.isclose(ndcg, values.get("ndcg_cut_10", 0.0), abs_tol=1e-12):
            raise ValueError("independent nDCG check failed")
        gold = [cid for cid, rel in judgments.items() if rel > 0]
        results[qid] = {
            "ndcg_at_10": ndcg,
            "recall_at_10": float(values.get("recall_10", 0.0)),
            "map_at_10": float(values.get("map_cut_10", 0.0)),
            "gold_missing": [cid for cid in gold if cid not in ranked],
            "gold_ranks_by_stage": {
                stage: {cid: ranked.index(cid) + 1 if cid in ranked else None for cid in gold}
                for stage, ranked in traces[qid]["stages"].items()
            },
        }
    times.sort()
    metrics = {key: mean(row[key] for row in results.values()) for key in ("ndcg_at_10", "recall_at_10", "map_at_10")}
    metrics["p95_search_ms"] = times[max(0, math.ceil(len(times) * 0.95) - 1)]
    return metrics, results


def write(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def api_smoke(corpus: list[engine.ChunkRecord], queries: dict, qrels: dict, split: str) -> dict:
    """Exercise user-facing APIs on a fixed document subset, not an official score."""
    # For plumbing verification only, deliberately include a known judged document per query.
    # This subset is NOT used to calculate full-corpus benchmark scores.
    by_id = {doc.id: doc for doc in corpus}
    docs: list[engine.ChunkRecord] = []
    texts: set[str] = set()
    eligible = []
    for qid in sorted(queries):
        positives = sorted(cid for cid, grade in qrels[qid].items() if grade > 0 and by_id[cid].text.strip())
        if not positives:
            continue
        if not any(doc.id in positives for doc in docs):
            available = [by_id[cid] for cid in positives if by_id[cid].text not in texts]
            if not available:
                continue
            docs.append(available[0])
            texts.add(available[0].text)
        eligible.append(qid)
        if len(eligible) == 8:
            break
    for doc in sorted(corpus, key=lambda row: row.id):
        if len(docs) == 32:
            break
        if doc.text.strip() and doc.text not in texts:
            docs.append(doc)
            texts.add(doc.text)
    selected = {doc.id for doc in docs}
    if not eligible:
        raise ValueError("API smoke subset has no judged queries")
    with tempfile.TemporaryDirectory(prefix="rs-real-input-") as temp:
        root = Path(temp)
        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        app = create_app(Settings(data_dir=root / "data", database_url=url, static_dir=root, run_worker=False))
        with TestClient(app, base_url="http://127.0.0.1") as client:

            def data(method: str, path: str, **kwargs: Any) -> Any:
                response = client.request(method, "/api/v1" + path, **kwargs)
                if not response.is_success:
                    raise ValueError(f"API smoke failed {method} {path}: {response.text[:1000]}")
                return response.json()["data"]

            def drain() -> None:
                jobs.run_pending(app.state.db, app.state.files)

            pid = data("POST", "/projects", json={"name": "Independent public documents"})["id"]
            base = f"/projects/{pid}"
            filenames = {doc.id: f"source-{i}.txt" for i, doc in enumerate(docs)}
            data("POST", base + "/sources", files=[("files", (filenames[d.id], d.text.encode())) for d in docs])
            drain()
            sources = data("GET", base + "/sources")
            if len(sources) != len(docs) or any(d["status"] != "parsed" for d in sources):
                raise ValueError("public document upload/parse incomplete")
            by_name = {doc["name"]: doc for doc in sources}
            locators = {}
            for cid, filename in filenames.items():
                source = by_name[filename]
                rid = source["current_revision"]["id"]
                text = data("GET", f"{base}/sources/{source['id']}/revisions/{rid}/text")["text"]
                locators[cid] = {
                    "document_id": source["id"],
                    "revision_id": rid,
                    "page": None,
                    "char_start": 0,
                    "char_end": len(text),
                }
            data("POST", base + "/snapshots", json={})
            drain()
            did = data("POST", base + "/datasets", json={"name": "Public question import"})["id"]
            # Use the original split; never claim that a filtered smoke subset is official full evaluation.
            rows = [{"external_id": qid, "question": queries[qid], "source_split": split} for qid in eligible]
            original = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
            data(
                "POST",
                f"{base}/datasets/{did}:import-questions",
                json={"format": "jsonl", "text": original, "official_split": split},
            )
            for case in data("GET", f"{base}/datasets/{did}/cases"):
                for cid, grade in qrels[case["external_id"]].items():
                    if cid in selected and grade > 0:
                        data("POST", f"{base}/cases/{case['id']}/gold-locators", json=locators[cid])
                data("PATCH", f"{base}/cases/{case['id']}", json={"review_status": "reviewed"})
            data("POST", f"{base}/datasets/{did}:freeze")
            versions = []
            for candidate in ("bm25", "rank_blend"):
                data("PUT", base + "/pipelines/default/draft", json=spec_for(candidate).model_dump(mode="json"))
                if not versions:
                    data("POST", base + "/indexes", json={})
                    drain()
                versions.append(data("POST", base + "/pipelines/default/versions", json={})["id"])
            evals = []
            for version in versions:
                config = {
                    "dataset_id": did,
                    "split": split,
                    "version_id": version,
                    "k": 5,
                    "metrics": ["recall", "ndcg"],
                }
                pending = data("POST", base + "/evaluations", json=config)
                drain()
                result = data("GET", f"{base}/evaluations/{pending['evaluation_id']}")
                if result["executed"] != len(eligible) or result["partial"]:
                    raise ValueError("API smoke evaluation incomplete")
                if data("GET", f"/jobs/{result['job_id']}")["status"] != "succeeded":
                    raise ValueError("API smoke evaluation job failed")
                evals.append(result)
            if evals[0]["id"] not in evals[1]["comparable_with"]:
                raise ValueError("API smoke lost comparable conditions")
            regression = data(
                "POST",
                base + "/regression",
                json={"baseline_id": evals[0]["id"], "candidate_id": evals[1]["id"]},
            )
            return {
                "status": "passed",
                "scope": "judgment-seeded upload smoke up to 32 docs; not comparable to full corpus",
                "documents": len(docs),
                "queries": len(eligible),
                "source_split": split,
                "metrics": [row["metrics"] for row in evals],
                "regression": regression,
            }


def benchmark(name: str, archive: Path, out: Path, models: Path, include_dense: bool, source: str) -> None:
    split, _ = RELEASES[name]
    out.mkdir(parents=True, exist_ok=False)
    if source == "hf":
        corpus, queries, qrels, provenance = load_hf(name, split, archive.parent / "hf")
    else:
        archive_hash = download(name, archive)
        corpus, queries, qrels = load_archive(archive, name, split)
        provenance = {
            "source": f"https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/{name}.zip",
            "archive_sha256": archive_hash,
        }
    report: dict[str, Any] = {
        "status": "running",
        "dataset": name,
        "split": split,
        "scope": "public development only; not blind test or leaderboard",
        "input_format": "parquet/tsv" if source == "hf" else "zip/jsonl/tsv",
        **provenance,
        "documents": len(corpus),
        "queries": len(queries),
        "model": None,
        "results": [],
    }
    write(out / "summary.json", report)
    baseline = {}
    art = None
    try:
        try:
            report["api_smoke"] = api_smoke(corpus, queries, qrels, split)
        except Exception as exc:
            report["api_smoke"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        write(out / "summary.json", report)
        print(json.dumps({"api_smoke": report["api_smoke"]}), flush=True)
        if include_dense:
            manifest = model_library.download(models)
            if model_library.installed(models, verify=True) != manifest:
                raise ValueError("model manifest mismatch")
            pipelines.configure_models(models)
            model = pipelines.embedder_factory(model_library.MODEL)
            report["model"] = {"id": model.model_id, "revision": model.revision, "dim": model.dim}
        for candidate in CANDIDATES if include_dense else CANDIDATES[:4]:
            spec = spec_for(candidate)
            reuse = art is not None and art.offline_hash == spec.config_hash("offline")
            started = time.perf_counter()
            if not reuse:
                art = None
                art = engine.build_offline(spec, corpus, pipelines.embedder_factory)
            build_s = time.perf_counter() - started
            assert art is not None
            print(f"{name}/{split}: {candidate}; {len(corpus)} docs, {len(queries)} queries", flush=True)
            metrics, details = evaluate(spec, art, queries, qrels)
            if not baseline:
                baseline = details
            deltas = [details[q]["ndcg_at_10"] - baseline[q]["ndcg_at_10"] for q in sorted(baseline)]
            row = {
                "candidate": candidate,
                "spec": spec.model_dump(mode="json"),
                "config_hash": spec.config_hash(),
                "index_reused": reuse,
                "index_seconds": build_s,
                **metrics,
                "improved": sum(d > 1e-12 for d in deltas),
                "worsened": sum(d < -1e-12 for d in deltas),
                "unchanged": sum(abs(d) <= 1e-12 for d in deltas),
                "independent_ndcg_parity": True,
            }
            write(out / f"{candidate}-diagnosis.json", details)
            report["results"].append(row)
            write(out / "summary.json", report)
            print(json.dumps({k: v for k, v in row.items() if k != "spec"}), flush=True)
        if report["api_smoke"]["status"] != "passed":
            raise ValueError("user-facing API smoke failed; full corpus results are retained")
        report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        write(out / "summary.json", report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=sorted(RELEASES), required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--dense", action="store_true")
    parser.add_argument("--source", choices=("hf", "archive"), default="hf")
    args = parser.parse_args()
    benchmark(args.dataset, args.archive, args.out, args.models, args.dense, args.source)


if __name__ == "__main__":
    main()
