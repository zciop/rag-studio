"""Public HotpotQA real API answer evidence coverage and diagnostic routing audit."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from studio_generalization import write
from studio_hotpot_audit import graph, inputs, read_rows

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.runtime import improvement_guard
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade


def run(cache: Path, offset: int = 16) -> dict[str, Any]:
    rows, digest = read_rows(cache)
    if offset not in (16, 32, 80):
        raise ValueError("invalid fixed cohort")
    corpus, cases = inputs(rows[offset : offset + 16])
    with tempfile.TemporaryDirectory(prefix="rs-public-cycle-") as temp:
        root = Path(temp)
        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        app = create_app(Settings(data_dir=root / "data", database_url=url, static_dir=root, run_worker=False))
        with TestClient(app, base_url="http://127.0.0.1") as client:

            def data(method: str, path: str, **kwargs: Any) -> Any:
                response = client.request(method, "/api/v1" + path, **kwargs)
                if not response.is_success:
                    raise ValueError(f"API failure {method} {path}: {response.text[:1500]}")
                return response.json()["data"]

            def drain() -> None:
                jobs.run_pending(app.state.db, app.state.files)

            pid = data("POST", "/projects", json={"name": "HotpotQA public cycle audit", "language": "en"})["id"]
            base = f"/projects/{pid}"
            names = {doc.id: f"passage-{i:03}.txt" for i, doc in enumerate(corpus)}
            data("POST", base + "/sources", files=[("files", (names[d.id], d.text.encode())) for d in corpus])
            drain()
            sources = data("GET", base + "/sources")
            if len(sources) != len(corpus) or any(d["status"] != "parsed" for d in sources):
                raise ValueError("public document upload/parse incomplete")
            by_name = {d["name"]: d for d in sources}
            locators = {}
            for cid, name in names.items():
                doc = by_name[name]
                rid = doc["current_revision"]["id"]
                text = data("GET", f"{base}/sources/{doc['id']}/revisions/{rid}/text")["text"]
                locators[cid] = {
                    "document_id": doc["id"],
                    "revision_id": rid,
                    "page": None,
                    "char_start": 0,
                    "char_end": len(text),
                }
            # Document-level supporting facts: one chunk per supplied passage, no gold injected into search.
            maximum = max(800, max(loc["char_end"] for loc in locators.values()))
            data("POST", base + "/snapshots", json={"chunk_config": {"max_chars": maximum, "overlap_chars": 0}})
            drain()
            did = data("POST", base + "/datasets", json={"name": "DEV evidence input audit"})["id"]
            original = "\n".join(
                json.dumps({"external_id": qid, "question": case["question"], "source_split": "dev"})
                for qid, case in cases.items()
            )
            data(
                "POST",
                f"{base}/datasets/{did}:import-questions",
                json={"format": "jsonl", "text": original, "official_split": "dev"},
            )
            imported = data("GET", f"{base}/datasets/{did}/cases")
            if len(imported) != len(cases):
                raise ValueError("question count mismatch")
            for case in imported:
                for cid in cases[case["external_id"]]["gold"]:
                    data("POST", f"{base}/cases/{case['id']}/gold-locators", json=locators[cid])
                data(
                    "PATCH",
                    f"{base}/cases/{case['id']}",
                    json={"review_status": "reviewed", "reference_answer": cases[case["external_id"]]["answer"]},
                )
            data("POST", f"{base}/datasets/{did}:freeze")
            raw = graph("bm25").model_dump(mode="json")
            raw["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"evidence_k": 1}})
            raw["edges"] += [["q", "ans"], ["bm", "ans"]]
            raw["lanes"]["online"].append("ans")
            data("PUT", base + "/pipelines/default/draft", json=raw)
            data("POST", base + "/indexes", json={})
            drain()
            vid = data("POST", base + "/pipelines/default/versions", json={})["id"]
            data("POST", f"{base}/pipelines/default/versions/{vid}:activate")

            def evaluate(version: str) -> tuple[dict, list[dict], str]:
                pending = data(
                    "POST",
                    base + "/evaluations",
                    json={
                        "dataset_id": did,
                        "version_id": version,
                        "split": "dev",
                        "k": 5,
                        "mode": "answer",
                        "metrics": ["recall", "ndcg", "answer_exact_match", "answer_char_f1", "abstention_accuracy"],
                    },
                )
                drain()
                eid = pending["evaluation_id"]
                summary = data("GET", f"{base}/evaluations/{eid}")
                assert summary["executed"] == len(cases) and not summary["partial"]
                results = data("GET", f"{base}/evaluations/{eid}/cases")
                return summary, results, eid

            before, old_rows, eid = evaluate(vid)
            next(n for n in raw["nodes"] if n["id"] == "ans")["params"]["evidence_k"] = 5
            data("PUT", base + "/pipelines/default/draft", json=raw)
            vid2 = data("POST", base + "/pipelines/default/versions", json={})["id"]
            after, new_rows, _ = evaluate(vid2)
            old = {x["case_id"]: x for x in old_rows}
            new = {x["case_id"]: x for x in new_rows}
            assert old.keys() == new.keys()
            for key in old:
                a, b = old[key], new[key]
                x, y = a["diagnosis"]["generation_evidence"], b["diagnosis"]["generation_evidence"]
                assert x is not None and y is not None
                assert x["gold"] == y["gold"] and x["retrieved"] == y["retrieved"]
                assert y["supplied"] >= x["supplied"]
                assert a["values"]["recall"] == b["values"]["recall"]
            assert before["generation_evidence"]["measured"] == len(cases)
            assert after["generation_evidence"]["measured"] == len(cases)
            if offset == 16:
                assert before["generation_evidence"]["generation_input_incomplete"] > 0
            assert after["generation_evidence"]["generation_input_incomplete"] == 0
            metric_ids = list(before["metrics"])
            gate = improvement_guard.compare(
                {k: v["values"] for k, v in old.items()},
                {k: v["values"] for k, v in new.items()},
                list(old),
                metric_ids,
            )
            # Compare a separate concise candidate with the SAME five input chunks.
            next(n for n in raw["nodes"] if n["id"] == "ans")["params"]["max_sentences"] = 1
            data("PUT", base + "/pipelines/default/draft", json=raw)
            vid3 = data("POST", base + "/pipelines/default/versions", json={})["id"]
            concise, concise_rows, _ = evaluate(vid3)
            concise_values = {x["case_id"]: x["values"] for x in concise_rows}
            assert concise["generation_evidence"] == after["generation_evidence"]
            assert all(concise_values[k]["recall"] == new[k]["values"]["recall"] for k in new)
            concise_gate = improvement_guard.compare(
                {k: v["values"] for k, v in old.items()}, concise_values, list(old), metric_ids
            )
            next(n for n in raw["nodes"] if n["id"] == "ans")["params"]["rare_terms"] = True
            data("PUT", base + "/pipelines/default/draft", json=raw)
            vid4 = data("POST", base + "/pipelines/default/versions", json={})["id"]
            weighted, weighted_rows, _ = evaluate(vid4)
            weighted_values = {x["case_id"]: x["values"] for x in weighted_rows}
            assert weighted["generation_evidence"] == concise["generation_evidence"]
            assert all(weighted_values[k]["recall"] == concise_values[k]["recall"] for k in concise_values)
            weighted_gate = improvement_guard.compare(concise_values, weighted_values, list(old), metric_ids)
            preview = client.get(f"/api/v1{base}/evaluations/{eid}/improvement", params={"strategy": "auto"})
            result = {
                "dataset_sha256": digest,
                "offset": offset,
                "sample_ids": list(cases),
                "documents": len(corpus),
                "questions": len(cases),
                "before": before["generation_evidence"],
                "after": after["generation_evidence"],
                "before_metrics": before["metrics"],
                "after_metrics": after["metrics"],
                "input_count_gate": gate,
                "concise_metrics": concise["metrics"],
                "concise_vs_original_gate": concise_gate,
                "weighted_metrics": weighted["metrics"],
                "weighted_vs_concise_gate": weighted_gate,
                "auto_plan_status": preview.status_code,
                "auto_plan": preview.json(),
                "automatic_promotion": False,
            }
        app.state.db.engine.dispose()
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--offset", type=int, default=16, choices=(16, 32, 80))
    args = parser.parse_args()
    result = run(args.cache, args.offset)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write(args.out, result)
    print(json.dumps({k: v for k, v in result.items() if k != "auto_plan"}), flush=True)


if __name__ == "__main__":
    main()
