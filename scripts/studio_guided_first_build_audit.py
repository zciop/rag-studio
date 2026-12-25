"""Public HotpotQA data through the same first-build API as the guided UI."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path
from statistics import mean
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from studio_generalization import write
from studio_generation_diagnostics import BASE, run_model, score
from studio_hotpot_audit import inputs, read_rows

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.runtime import generate, llm
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade
from rag_studio.storage.models_data import Chunk


def run(
    cache: Path,
    ollama_model: str | None = None,
    *,
    offset: int = 32,
    candidate: str | None = None,
    recovery: bool = False,
    runtime_recovery: bool = False,
) -> dict[str, Any]:
    rows, digest = read_rows(cache)
    if offset < 0 or offset + 16 > len(rows):
        raise ValueError("invalid audit slice")
    if (recovery or runtime_recovery) and not ollama_model:
        raise ValueError("recovery requires actual local model")
    corpus, cases = inputs(rows[offset : offset + 16])
    with tempfile.TemporaryDirectory(prefix="rs-guided-audit-") as temp:
        root = Path(temp)
        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        app = create_app(Settings(data_dir=root / "data", database_url=url, static_dir=root, run_worker=False))
        with TestClient(app, base_url="http://127.0.0.1") as client:

            def data(method: str, path: str, **kwargs: Any) -> Any:
                response = client.request(method, "/api/v1" + path, **kwargs)
                if not response.is_success:
                    raise ValueError(f"{method} {path}: {response.text[:1000]}")
                return response.json()["data"]

            def drain() -> None:
                jobs.run_pending(app.state.db, app.state.files)

            pid = data("POST", "/projects", json={"name": "Guided public audit", "language": "en"})["id"]
            base = f"/projects/{pid}"
            names = {d.id: f"passage-{i:03}.txt" for i, d in enumerate(corpus)}
            data("POST", base + "/sources", files=[("files", (names[d.id], d.text.encode())) for d in corpus])
            drain()
            docs = data("GET", base + "/sources")
            if len(docs) != len(corpus) or any(d["status"] != "parsed" for d in docs):
                raise ValueError("source upload incomplete")
            ids = {d["name"]: d["id"] for d in docs}
            by_doc = {ids[name]: cid for cid, name in names.items()}
            data("POST", base + "/snapshots", json={"chunk_config": {"max_chars": 800, "method": "paragraph"}})
            drain()
            snapshot = data("GET", base + "/snapshots")[0]
            snap = snapshot["id"]
            ideas = data("GET", base + "/source-ideas", params={"snapshot_id": snap})
            assert ideas["snapshot_id"] == snap
            if ideas["external_calls"] or not ideas["ideas"]:
                raise ValueError("unexpected recommendation result")
            evidence_count = 0
            for idea in ideas["ideas"]:
                for e in idea["evidence"]:
                    assert e["revision_id"] in snapshot["revision_ids"]
                    path = f"{base}/sources/{e['document_id']}/revisions/{e['revision_id']}/text"
                    original = data("GET", path)["text"]
                    if original[e["char_start"] : e["char_end"]] != e["excerpt"]:
                        raise ValueError("source suggestion evidence mismatch")
                    evidence_count += 1
            # Select the general-purpose option without using question labels or gold answers to choose.
            idea = next(i for i in ideas["ideas"] if i["task"] == "general")
            brief = {"purpose": idea["purpose"], "task": "general", "snapshot_id": snap}
            rec = data("POST", base + "/recommendations", json=brief)
            selected = candidate or rec["recommended"]
            request = {
                **brief,
                "candidate_id": selected,
                "ollama_model": ollama_model,
                "recover_missing_citation": runtime_recovery,
            }
            data("POST", base + "/first-build", json=request)
            drain()
            version = data("POST", base + "/first-build", json=request | {"phase": "finish"})
            if version["status"] != "active":
                raise ValueError("first build incomplete")
            with app.state.db.session() as s:
                doc_of_chunk = {
                    c.id: by_doc[c.document_id] for c in s.scalars(select(Chunk).where(Chunk.project_id == pid))
                }
            details = []
            for qid, case in cases.items():
                out = data("POST", base + "/query", json={"question": case["question"], "mode": "answer"})
                result = out["run"]
                if result["status"] not in ("succeeded", "partial") or result["cost"] not in (None, 0):
                    raise ValueError("local first answer failed")
                stages = [s for s in result["stages"] if s["candidates"] and "answer." not in s["name"]]
                ranked = [doc_of_chunk[c["chunk_id"]] for c in stages[-1]["candidates"][:5]] if stages else []
                gold = set(case["gold"])
                em, f1 = score(result["answer"] or "", case["answer"])
                error = (result.get("error") or {}).get("code")
                if not ollama_model and result["status"] != "succeeded":
                    raise ValueError("extractive baseline failed")
                final_answer, final_status = result["answer"], result["answer_status"]
                final_citations = [c["chunk_id"] for c in result["citations"]]
                retry_ms = 0.0
                attempted = recovery and error == "CITATION_MISSING"
                accepted = False
                retry_error = None
                if attempted:
                    stage = next(st for st in result["stages"] if "answer.llm" in st["name"])
                    evidence = [
                        generate.EvidenceItem(c["chunk_id"], out["texts"][c["chunk_id"]]) for c in stage["candidates"]
                    ]
                    started = time.perf_counter()
                    cfg = llm.ProviderConfig("ollama", BASE, ollama_model, timeout=60)
                    try:
                        retry, _, _, _ = run_model(cfg, case["question"], evidence, "concise")
                        retry_error = (retry.error or {}).get("code")
                        allowed = [e.chunk_id for e in evidence]
                        accepted = (
                            retry.status == "answered"
                            and bool(retry.answer)
                            and bool(retry.citations)
                            and not generate.verify_citations(retry.citations, allowed)
                        )
                        if accepted:
                            final_answer, final_status, final_citations = retry.answer, retry.status, retry.citations
                    except llm.LLMError as exc:
                        retry_error = exc.code
                    retry_ms = (time.perf_counter() - started) * 1000
                final_em, final_f1 = score(final_answer or "", case["answer"])
                gold_citations = {doc_of_chunk[cid] for cid in final_citations} & gold
                details.append(
                    {
                        "id": qid,
                        "recall5": len(gold & set(ranked)) / len(gold),
                        "hit5": bool(gold & set(ranked)),
                        "em": em,
                        "f1": f1,
                        "latency_ms": result["latency_ms"],
                        "answer_status": result["answer_status"],
                        "answer_error": error,
                        "runtime_recovery": out.get("generation", {}).get("citation_recovery"),
                        "ranked": ranked,
                        "retry_attempted": attempted,
                        "retry_accepted": accepted,
                        "retry_error": retry_error,
                        "recovery_em": final_em,
                        "recovery_f1": final_f1,
                        "recovery_status": final_status,
                        "recovery_latency_ms": result["latency_ms"] + retry_ms,
                        "recovery_citation_recall": len(gold_citations) / len(gold),
                    }
                )
            metric_keys = ("recall5", "hit5", "em", "f1", "latency_ms")
            return {
                "scope": "HotpotQA guided paragraph 800, no gold in selection",
                "offset": offset,
                "recovery_experimental": recovery,
                "runtime_recovery": runtime_recovery,
                "runtime_attempts": sum(bool((d["runtime_recovery"] or {}).get("attempted")) for d in details),
                "runtime_accepted": sum(bool((d["runtime_recovery"] or {}).get("accepted")) for d in details),
                "recovery_attempts": sum(d["retry_attempted"] for d in details),
                "recovery_accepted": sum(d["retry_accepted"] for d in details),
                "recovery_errors": sum(d["recovery_status"] == "error" for d in details),
                "recovery_metrics": {key: mean(d[key] for d in details) for key in ("recovery_em", "recovery_f1")},
                "recovery_latency_ms": mean(d["recovery_latency_ms"] for d in details),
                "answer_mode": "ollama" if ollama_model else "extractive",
                "ollama_model": ollama_model,
                "answer_errors": sum(d["answer_status"] == "error" for d in details),
                "sha256": digest,
                "documents": len(docs),
                "questions": len(cases),
                "topic_evidence_checks": evidence_count,
                "selected_candidate": selected,
                "recommended_candidate": rec["recommended"],
                "external_model_calls": 0,
                "metrics": {key: mean(d[key] for d in details) for key in metric_keys},
                "details": details,
            }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--ollama-model", default=None)
    p.add_argument("--offset", type=int, default=32)
    p.add_argument("--candidate", choices=("fast", "balanced", "quality"))
    p.add_argument("--recovery", action="store_true")
    p.add_argument("--runtime-recovery", action="store_true")
    args = p.parse_args()
    report = run(
        args.cache,
        args.ollama_model,
        offset=args.offset,
        candidate=args.candidate,
        recovery=args.recovery,
        runtime_recovery=args.runtime_recovery,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write(args.out, report)
    print(json.dumps({k: v for k, v in report.items() if k != "details"}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
