"""외부 자료 동기화와 내 PC의 외부 RAG 연결(P1-02)을 공개 질문응답 자료로 실제 실행한다. 외부 호출 없음.

1. 문단을 파일로 둔 폴더를 동기화하고, 그대로 다시, 일부만 바꾼 뒤 다시 동기화해 시간과 결과를 잰다.
2. Studio와 코드를 나누지 않는 별도 파이썬 RAG를 프로그램으로 연결해 같은 문항으로 평가하고, 같은 답을 파일로 가져온
   평가와 값이 같은지, 프로그램이 받은 것이 질문뿐인지 확인한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import studio_research_agent as base

# 표준 라이브러리만 쓰는 글자 2-gram TF-IDF. Studio 코드를 가져오지 않는다.
PROGRAM = """
import collections, json, math, pathlib, sys
grams = lambda t: collections.Counter(t[i:i+2] for i in range(len(t)-1) if not t[i:i+2].isspace())
files = sorted(pathlib.Path(sys.argv[1]).glob("*.txt"))
texts = {f.name: f.read_text(encoding="utf-8") for f in files}
bags = {n: grams(t) for n, t in texts.items()}
df = collections.Counter(g for b in bags.values() for g in b)
idf = {g: math.log(1 + len(bags) / n) for g, n in df.items()}
norm = {n: math.sqrt(sum((c * idf[g]) ** 2 for g, c in b.items())) or 1 for n, b in bags.items()}
log = open(sys.argv[2], "a", encoding="utf-8")
for line in sys.stdin:
    log.write(line)
    log.flush()
    q = grams(json.loads(line)["question"])
    score = {n: sum(c * b[g] * idf[g] ** 2 for g, c in q.items() if g in b) / norm[n] for n, b in bags.items()}
    top = sorted(score, key=lambda n: (-score[n], n))[:5]
    hits = [{"name": n, "quote": texts[n][:160]} for n in top]
    print(json.dumps({"answer": None, "documents": hits}, ensure_ascii=False), flush=True)
"""
MAPPING = {
    "answer_path": None,
    "candidates_path": "documents",
    "candidate_document_path": "name",
    "candidate_quote_path": "quote",
}


def sync(b: base.Bench, fid: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    b.post(f"{b.base}/feeds/{fid}:sync", {})
    b.drain()
    last = b.get(f"{b.base}/feeds/{fid}")["last_sync"]
    return {"seconds": round(time.perf_counter() - t0, 2), "counts": last["counts"], "error": last["error"]}


def measured(b: base.Bench, eid: str) -> dict[str, Any]:
    r = b.get(f"{b.base}/evaluations/{eid}")
    return {
        "executed": r["executed"],
        "failures": {k: v["count"] for k, v in r["failures"].items()},
        **{m: {x: r["metrics"][m][x] for x in ("value", "eligible", "failed")} for m in base.METRICS},
        "latency_ms": r["latency_ms"],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, required=True)
    p.add_argument("--language", required=True, choices=("ko", "en"))
    p.add_argument("--docs", type=int, default=400)
    p.add_argument("--cases", type=int, default=200)
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--seed", default="p1-02")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    base.guard_network()
    texts, sets = base.load(a.file, a.docs, {"dev": a.cases}, a.seed)
    report: dict[str, Any] = {
        "environment": {"platform": platform.platform(), "python": sys.version.split()[0], "cpus": os.cpu_count()},
        "arguments": {k: str(v) for k, v in vars(a).items()},
        "file_sha256": hashlib.sha256(a.file.read_bytes()).hexdigest(),
        "documents": len(texts),
    }
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp).resolve()
        docs, work, folder = root / "studio", root / "program", root / "feed"
        for x in (docs, work, folder):
            x.mkdir()
        for i, text in enumerate(texts):
            (folder / f"c{i:04d}.txt").write_text(text, encoding="utf-8", newline="")

        # 1. 폴더 동기화. 문서가 하나도 없는 새 프로젝트에서 시작한다.
        b = base.Bench(docs, texts, sets, a.language)
        security = {"folder_roots": [str(folder)], "local_programs": "ask"}
        b.client.patch("/api/v1/settings/security", json=security).raise_for_status()
        main_base, empty = b.base, b.post("/api/v1/projects", {"name": "동기화 측정", "language": a.language})["id"]
        b.base = f"/api/v1/projects/{empty}"
        fid = b.post(f"{b.base}/feeds", {"provider": "folder", "name": "폴더", "folder": str(folder)})["id"]
        runs = {"first": sync(b, fid), "same": sync(b, fid)}
        for i in range(4):
            (folder / f"c{i:04d}.txt").write_text(texts[i] + "\n\n바뀐 문장이다.", encoding="utf-8")
        for i in range(4, 6):
            (folder / f"c{i:04d}.txt").unlink()
        runs["changed_4_deleted_2"] = sync(b, fid)
        kept = b.get(f"{b.base}/sources")
        runs["documents_after"] = len(kept)
        runs["parsed"] = sum(d["status"] == "parsed" for d in kept)
        runs["with_two_versions"] = sum(d["revision_count"] == 2 for d in kept)
        report["folder_sync"] = runs
        print("폴더 동기화", json.dumps(runs, ensure_ascii=False))

        # 2. 별도 프로그램. 원래 자료를 다른 폴더에 두고 읽게 한다.
        b.base = main_base
        corpus = work / "corpus"
        corpus.mkdir()
        for i, text in enumerate(texts):
            (corpus / f"c{i:04d}.txt").write_text(text, encoding="utf-8", newline="")
        (work / "rag.py").write_text(PROGRAM, encoding="utf-8")
        seen = work / "seen.jsonl"
        command = [sys.executable, str(work / "rag.py"), str(corpus), str(seen)]
        body = {"kind": "program", "name": "별도 RAG", "command": command, "timeout_s": 60, "mapping": MAPPING}
        cid = b.post(f"{b.base}/connections", body)["id"]
        ok = {"confirm_external": True, "confirm_no_cost": True}
        b.post(f"{b.base}/connections/{cid}:test", {"question": sets["dev"][0]["question"], **ok})
        seen.unlink()
        t0 = time.perf_counter()
        run = {"dataset_id": b.sets["dev"], "split": "dev", "k": a.k, **ok}
        eid = b.post(f"{b.base}/connections/{cid}:evaluate", run)["evaluation_id"]
        b.drain()
        seconds = round(time.perf_counter() - t0, 1)
        program = {**measured(b, eid), "seconds": seconds}
        lines = [json.loads(x) for x in seen.read_text(encoding="utf-8").splitlines()]
        cases = b.get(f"{b.base}/datasets/{b.sets['dev']}/cases")
        only = sorted(x["question"] for x in lines) == sorted(c["question"] for c in cases)
        report["only_questions_sent"] = only and all(set(x) == {"question"} for x in lines)

        # 같은 답을 파일로 가져오면 같은 점수여야 한다.
        text = "".join(json.dumps({"question": c["question"]}, ensure_ascii=False) + "\n" for c in cases)
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run(command, input=text.encode(), capture_output=True, check=True, env=env).stdout  # noqa: S603
        pairs = zip(cases, out.decode().splitlines(), strict=True)
        rows = "\n".join(
            json.dumps({"case_id": c["id"], "response": json.loads(x)}, ensure_ascii=False) for c, x in pairs
        )
        body = {"dataset_id": b.sets["dev"], "k": a.k, "text": rows, "mapping": MAPPING}
        imported = measured(b, b.post(f"{b.base}/imports", body)["evaluation_id"])
        report["same_as_import"] = all(imported[m] == program[m] for m in base.METRICS)
        studio = b.evaluate("dev", b.baseline, a.k)
        studio.pop("ndcg_by_case")
        report["external_rag"], report["studio_baseline"] = program, studio
        print("별도 RAG", json.dumps(program, ensure_ascii=False))
        print("Studio 기준", json.dumps(studio, ensure_ascii=False))
    report["external_connections_blocked"] = base.BLOCKED
    report["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    checks = {
        k: report[k] for k in ("only_questions_sent", "same_as_import", "external_connections_blocked", "peak_rss_mib")
    }
    print(json.dumps(checks))
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not report["only_questions_sent"] or not report["same_as_import"] or base.BLOCKED:
        raise SystemExit("확인한 조건이 맞지 않아요")


if __name__ == "__main__":
    main()
