"""Real HotpotQA documents through Studio API and exported extractive HTTP endpoint."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from studio_generalization import write
from studio_hotpot_audit import graph, inputs, read_rows

from rag_studio.app import create_app
from rag_studio.application import export_verify, exports, jobs
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade
from rag_studio.storage.models_data import ExportRow


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    rows, digest = read_rows(args.cache)
    corpus, cases = inputs(rows[64:80])
    with tempfile.TemporaryDirectory(prefix="rs-answer-export-") as tmp:
        root = Path(tmp)
        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        app = create_app(Settings(data_dir=root / "data", database_url=url, static_dir=root, run_worker=False))
        with TestClient(app, base_url="http://127.0.0.1") as client:

            def data(method: str, path: str, **kwargs: Any) -> Any:
                response = client.request(method, "/api/v1" + path, **kwargs)
                assert response.is_success, response.text
                return response.json()["data"]

            def drain() -> None:
                jobs.run_pending(app.state.db, app.state.files)

            pid = data("POST", "/projects", json={"name": "Public answer export", "language": "en"})["id"]
            base = f"/projects/{pid}"
            data(
                "POST",
                base + "/sources",
                files=[("files", (f"doc-{i}.txt", d.text.encode())) for i, d in enumerate(corpus)],
            )
            drain()
            data("POST", base + "/snapshots", json={"chunk_config": {"max_chars": 800, "method": "paragraph"}})
            drain()
            spec = graph("bm25").model_dump(mode="json")
            spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"deduplicate": True}})
            spec["edges"] += [["q", "ans"], ["bm", "ans"]]
            spec["lanes"]["online"].append("ans")
            data("PUT", base + "/pipelines/default/draft", json=spec)
            data("POST", base + "/indexes", json={})
            drain()
            version = data("POST", base + "/pipelines/default/versions", json={})["id"]
            data("POST", base + f"/pipelines/default/versions/{version}:activate")
            questions = [{"question": v["question"]} for v in cases.values()]
            expected = []
            for q in questions:
                run = data("POST", base + "/query", json=q | {"mode": "answer"})["run"]
                expected.append(
                    {
                        "answer": run["answer"],
                        "answer_status": run["answer_status"],
                        "citations": [c["chunk_id"] for c in run["citations"]],
                    }
                )
            x = data(
                "POST",
                base + "/exports",
                json={
                    "data_policy": "include_text",
                    "confirm_include_text": True,
                    "verify": True,
                },
            )
            drain()
            result = data("GET", base + f"/exports/{x['export_id']}")
            assert result["status"] == "verified", result["verification"]
            with app.state.db.session() as s:
                row = s.get(ExportRow, x["export_id"])
                assert row is not None
                assert exports.package_dir(app.state.files, row).is_dir()
            portable = Path(result["verification"]["verified_dir"])
            code = (
                "import json, sys, server\n"
                "from fastapi.testclient import TestClient\n"
                "c = TestClient(server.app, base_url='http://127.0.0.1')\n"
                "print(json.dumps([c.post('/answer', json=q).json() for q in json.load(sys.stdin)]))\n"
            )
            completed = subprocess.run(
                [str(export_verify.venv_python(portable / ".venv")), "-c", code],
                cwd=portable,
                input=json.dumps(questions),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=180,
                check=True,
            )
            actual = json.loads(completed.stdout.strip().splitlines()[-1])
            assert actual == expected
            report = {
                "data_sha256": digest,
                "offset": 64,
                "documents": len(corpus),
                "questions": len(questions),
                "exact_answer_status_citation_id_matches": len(actual),
                "answered": sum(a["answer_status"] == "answered" for a in actual),
                "abstained": sum(a["answer_status"] == "abstained" for a in actual),
                "scope": "standalone extractive parity, not correctness",
            }
            print(json.dumps(report), flush=True)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            write(args.out, report)
        app.state.db.engine.dispose()


if __name__ == "__main__":
    main()
