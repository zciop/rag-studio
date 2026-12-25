"""Exercise real public data through upload, locked DEV, evaluation and the product's cycle API."""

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
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade


def run(cache: Path, baseline_k: int = 1, offset: int = 0, adoption: bool = False) -> dict[str, Any]:
    rows, digest = read_rows(cache)
    if baseline_k not in (1, 5) or offset not in (0, 16) or len(rows) < offset + 16:
        raise ValueError("unsupported audit cohort or baseline")
    corpus, cases = inputs(rows[offset : offset + 16])
    review_cases: dict[str, Any] = {}
    if adoption:
        if len(rows) < 32:
            raise ValueError("independent cohort missing")
        other = 16 if offset == 0 else 0
        review_corpus, review_cases = inputs(rows[other : other + 16])
        corpus = sorted({d.id: d for d in [*corpus, *review_corpus]}.values(), key=lambda d: d.id)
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
            did = data("POST", base + "/datasets", json={"name": f"DEV k={baseline_k} offset={offset}"})["id"]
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
                data("PATCH", f"{base}/cases/{case['id']}", json={"review_status": "reviewed"})
            data("POST", f"{base}/datasets/{did}:freeze")
            raw = graph("bm25").model_dump(mode="json")
            # k=1 stress baseline; k=5 normal top-5 baseline. Neither is an official score.
            next(n for n in raw["nodes"] if n["type"] == "retrieve.bm25")["params"]["k"] = baseline_k
            data("PUT", base + "/pipelines/default/draft", json=raw)
            data("POST", base + "/indexes", json={})
            drain()
            vid = data("POST", base + "/pipelines/default/versions", json={})["id"]
            data("POST", f"{base}/pipelines/default/versions/{vid}:activate")
            pending = data("POST", base + "/evaluations", json={"dataset_id": did, "split": "dev", "k": 5})
            drain()
            eid = pending["evaluation_id"]
            summary = data("GET", f"{base}/evaluations/{eid}")
            if summary["executed"] != len(cases) or summary["partial"]:
                raise ValueError("incomplete baseline")
            path = f"{base}/evaluations/{eid}/improvement-cycle"
            config = {"confirmed": True, "max_rounds": 3, "max_evaluations": 12, "max_p95_ms": 1000}
            accepted = data("POST", path, json=config)
            if data("POST", path, json=config)["id"] != accepted["id"]:
                raise ValueError("duplicate cycle submitted")
            drain()
            result = data("GET", path)
            if result["status"] != "completed" or (baseline_k == 1 and not result["rounds"]):
                raise ValueError(f"cycle did not complete: {result}")
            if result["used_evaluations"] > config["max_evaluations"] or len(result["rounds"]) > config["max_rounds"]:
                raise ValueError("cycle limits exceeded")
            for round_result in result["rounds"]:
                for candidate in round_result["candidates"]:
                    if candidate["accepted"] and (
                        not candidate["gate"]["passed"]
                        or not candidate["origin_gate"]["passed"]
                        or candidate["gain"] <= 0
                    ):
                        raise ValueError("candidate bypassed regression guard")
            if baseline_k == 1 and not result["recommended_version_id"]:
                raise ValueError("stress baseline was not improved")
            # Verify no implicit activation, no test evaluation and a queued cancellation boundary.
            with app.state.db.session() as s:
                from sqlalchemy import select

                from rag_studio.application import pipelines
                from rag_studio.storage.models_data import EvaluationRow

                if pipelines.get_pipeline(s, pid).active_version_id != vid:
                    raise ValueError("automatic activation")
                if any(
                    ev.split != "dev" for ev in s.scalars(select(EvaluationRow).where(EvaluationRow.project_id == pid))
                ):
                    raise ValueError("unexpected split")
            adoption_report: dict[str, Any] = {"enabled": adoption}
            if adoption and result["recommended_version_id"]:
                candidate_id = result["recommended_version_id"]
                direct = client.post(f"/api/v1{base}/pipelines/default/versions/{candidate_id}:activate")
                if direct.status_code != 409 or direct.json()["error"]["code"] != "CYCLE_REVIEW_REQUIRED":
                    raise ValueError("direct activation bypass")
                restored = client.post(f"/api/v1{base}/pipelines/default/versions/{candidate_id}:restore")
                if restored.status_code != 409 or restored.json()["error"]["code"] != "CYCLE_REVIEW_REQUIRED":
                    raise ValueError("restore activation bypass")
                # Independent public questions, not an official score: use internal reviewed DEV split.
                review_id = data("POST", base + "/datasets", json={"name": "Independent internal review"})["id"]
                question_map = {case["question"].strip(): case for case in review_cases.values()}
                if len(question_map) != len(review_cases) or set(question_map) & {
                    case["question"].strip() for case in cases.values()
                }:
                    raise ValueError("question leakage")
                text = "\n".join(json.dumps({"question": question}) for question in question_map)
                data("POST", f"{base}/datasets/{review_id}:import-questions", json={"format": "jsonl", "text": text})
                for case in data("GET", f"{base}/datasets/{review_id}/cases"):
                    for cid in question_map[case["question"].strip()]["gold"]:
                        data("POST", f"{base}/cases/{case['id']}/gold-locators", json=locators[cid])
                    data("PATCH", f"{base}/cases/{case['id']}", json={"review_status": "reviewed"})
                data("POST", f"{base}/datasets/{review_id}:freeze")
                review_request = {"dataset_id": review_id, "split": "dev", "k": 5}
                left = data("POST", base + "/evaluations", json={**review_request, "version_id": vid})
                right = data("POST", base + "/evaluations", json={**review_request, "version_id": candidate_id})
                drain()
                root_path = f"{base}/improvement-cycles/{result['id']}"
                adopt_request = {
                    "baseline_evaluation_id": left["evaluation_id"],
                    "candidate_evaluation_id": right["evaluation_id"],
                    "confirmed": True,
                }
                refused = client.post("/api/v1" + root_path + ":adopt", json={**adopt_request, "confirmed": False})
                if refused.status_code != 409:
                    raise ValueError("missing confirmation bypass")
                applied = client.post("/api/v1" + root_path + ":adopt", json=adopt_request)
                adoption_report.update(
                    direct_activation_blocked=True,
                    restore_activation_blocked=True,
                    no_consent_blocked=True,
                    review_baseline=data("GET", f"{base}/evaluations/{left['evaluation_id']}")["metrics"],
                    review_candidate=data("GET", f"{base}/evaluations/{right['evaluation_id']}")["metrics"],
                    applied=applied.is_success,
                )
                if applied.is_success:
                    if applied.json()["data"]["adoption"]["status"] != "active":
                        raise ValueError("adoption state missing")
                    with app.state.db.session() as s:
                        if pipelines.get_pipeline(s, pid).active_version_id != candidate_id:
                            raise ValueError("candidate not activated")
                    rolled = data("POST", root_path + ":rollback", json={"confirmed": True})
                    if rolled["adoption"]["status"] != "rolled_back":
                        raise ValueError("rollback failed")
                    adoption_report["rollback"] = True
                elif applied.status_code == 409 and applied.json()["error"]["code"] == "CYCLE_REVIEW_FAILED":
                    adoption_report["rejected_by_independent_gate"] = True
                else:
                    raise ValueError(f"unexpected adoption result: {applied.text[:1000]}")
                with app.state.db.session() as s:
                    if pipelines.get_pipeline(s, pid).active_version_id != vid:
                        raise ValueError("baseline not restored or preserved")
            cancelled = data("POST", path, json=config)
            cancel_path = f"{base}/improvement-cycles/{cancelled['id']}:cancel"
            if data("POST", cancel_path, json={})["status"] != "cancelled":
                raise ValueError("cancellation failed")
            drain()
            if data("GET", path)["status"] != "cancelled":
                raise ValueError("cancelled cycle resumed")
            recommended = data("GET", f"{base}/evaluations/{result['current']}")
            return {
                "scope": "HotpotQA validation subset; all distractor passages pooled",
                "baseline_k": baseline_k,
                "offset": offset,
                "improved": bool(result["recommended_version_id"]),
                "file_sha256": digest,
                "case_ids": list(cases),
                "documents": len(corpus),
                "questions": len(cases),
                "baseline_metrics": summary["metrics"],
                "recommended_metrics": recommended["metrics"],
                "rounds": result["rounds"],
                "used_evaluations": result["used_evaluations"],
                "stop_reason": result["reason"],
                "cancelled": True,
                "auto_activation": False,
                "adoption": adoption_report,
            }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline-k", type=int, choices=(1, 5), default=1)
    parser.add_argument("--offset", type=int, choices=(0, 16), default=0)
    parser.add_argument("--adoption", action="store_true")
    args = parser.parse_args()
    report = run(args.cache, args.baseline_k, args.offset, args.adoption)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write(args.out, report)
    print(json.dumps({k: v for k, v in report.items() if k != "rounds"}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
