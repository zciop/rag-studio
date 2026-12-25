"""연구 에이전트(P0-03)를 공개 질문응답 자료로 실제 실행해 이전의 규칙 반복 개선과 비교한다.

자료마다 문단을 문서로 올리고, 겹치지 않는 문항 묶음 세 개를 만든다.
- dev: 연구에 쓴다. review: 추천안의 별도 검토에 쓴다. holdout: 연구가 끝난 뒤 이 도구만 쓴다.
모델은 로컬 Ollama만 부른다. 127.0.0.1이 아닌 주소로 연결하려 하면 막고 횟수를 센다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import socket
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs, learning
from rag_studio.settings import Settings
from rag_studio.storage.migrate import upgrade

PURPOSE = {
    "ko": "백과사전 문단에서 질문의 답이 있는 문단을 찾아 근거와 함께 보여 준다",
    "en": "Find the encyclopedia paragraph that answers a question and show it as evidence",
}
METRICS = ("recall", "mrr", "ndcg")
BLOCKED: list[str] = []


def peak_mib() -> float | None:
    """이 프로그램이 쓴 최대 메모리. Windows에는 같은 방법이 없어 재지 않는다."""
    try:
        import resource
    except ImportError:
        return None
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 2**10), 1)


def guard_network() -> None:
    """루프백이 아닌 연결을 막는다. 외부 호출 0회를 말이 아니라 실행으로 확인한다."""
    original = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1"):
            BLOCKED.append(f"{address[0]}:{address[1]}")
            raise OSError("측정 중 외부 연결을 막았어요")
        return original(self, address)

    socket.socket.connect = connect  # type: ignore[method-assign]


def load(path: Path, docs: int, sizes: dict[str, int], seed: str) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    """문항을 해시 순서로 뽑는다. 문단 수를 맞추려고 문항에 쓰지 않은 문단을 방해 자료로 더한다."""
    contexts: list[str] = []
    questions = []
    for article in json.loads(path.read_text(encoding="utf-8"))["data"]:
        for p in article["paragraphs"]:
            contexts.append(p["context"])
            for q in p["qas"]:
                if not q.get("is_impossible", False):
                    questions.append((q["id"], q["question"], len(contexts) - 1, q["answers"][0]["text"]))
    order = sorted(questions, key=lambda q: hashlib.sha256(f"{seed}:{q[0]}".encode()).hexdigest())
    seen: set[str] = set()
    picked: dict[str, list[dict[str, Any]]] = {k: [] for k in sizes}
    used: dict[int, None] = {}
    for qid, question, cid, answer in order:
        name = next((k for k, n in sizes.items() if len(picked[k]) < n), None)
        if name is None:
            break
        if question in seen:
            continue
        seen.add(question)
        used[cid] = None
        picked[name].append({"id": qid, "question": question, "context": cid, "answer": answer})
    rest = sorted(range(len(contexts)), key=lambda i: hashlib.sha256(f"{seed}:c{i}".encode()).hexdigest())
    for cid in rest:
        if len(used) >= docs:
            break
        used[cid] = None
    index = {cid: i for i, cid in enumerate(used)}
    for rows in picked.values():
        for r in rows:
            r["context"] = index[r["context"]]
    return [contexts[c] for c in used], picked


class Bench:
    def __init__(self, root: Path, texts: list[str], sets: dict[str, list[dict[str, Any]]], language: str) -> None:
        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        self.app = create_app(Settings(data_dir=root / "d", database_url=url, static_dir=root, run_worker=False))
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.pid = self.post("/api/v1/projects", {"name": "연구 측정", "language": language})["id"]
        self.base = f"/api/v1/projects/{self.pid}"
        for i in range(0, len(texts), 20):
            files = [("files", (f"c{n:04d}.txt", texts[n].encode())) for n in range(i, min(i + 20, len(texts)))]
            self.client.post(f"{self.base}/sources", files=files).raise_for_status()
        self.drain()
        self.post(f"{self.base}/snapshots", {})
        self.drain()
        self.sets = {}
        for name, rows in sets.items():
            did = self.post(f"{self.base}/datasets", {"name": name})["id"]
            body = [
                {
                    "id": r["id"],
                    "external_id": r["id"],
                    "question": r["question"],
                    "reference_answer": r["answer"],
                    "gold_quotes": [{"doc": f"c{r['context']:04d}.txt", "quote": texts[r["context"]]}],
                }
                for r in rows
            ]
            out = self.post(f"{self.base}/datasets/{did}:commit-questions", {"rows": body, "official_split": "dev"})
            if out["unresolved_quotes"]:
                raise SystemExit(f"정답 문단을 찾지 못했어요: {out['unresolved_quotes'][:2]}")
            for c in self.get(f"{self.base}/datasets/{did}/cases"):
                r = self.client.patch(f"{self.base}/cases/{c['id']}", json={"review_status": "reviewed"})
                r.raise_for_status()
            self.sets[name] = self.post(f"{self.base}/datasets/{did}:freeze", {})["frozen"]["id"]
        with self.app.state.db.session() as s:
            snapshot = self.get(f"{self.base}/snapshots")[0]["id"]
            fast = learning.recommend(s, self.pid, snapshot, "unknown")["candidates"][0]["spec"]
        self.client.put(f"{self.base}/pipelines/default/draft", json=fast).raise_for_status()
        self.post(f"{self.base}/indexes", {})
        self.drain()
        self.baseline = self.post(f"{self.base}/pipelines/default/versions", {"note": "기준"})["id"]
        self.post(f"{self.base}/pipelines/default/versions/{self.baseline}:activate", {})

    def drain(self) -> None:
        jobs.run_pending(self.app.state.db, self.app.state.files)

    def get(self, path: str) -> Any:
        r = self.client.get(path)
        r.raise_for_status()
        return r.json()["data"]

    def post(self, path: str, body: dict[str, Any]) -> Any:
        r = self.client.post(path, json=body)
        if not r.is_success:
            raise SystemExit(f"{path}: {r.status_code} {r.text[:500]}")
        return r.json()["data"]

    def evaluate(self, dataset: str, version: str, k: int) -> dict[str, Any]:
        body = {"dataset_id": self.sets[dataset], "version_id": version, "split": "dev", "mode": "retrieve", "k": k}
        eid = self.post(f"{self.base}/evaluations", body)["evaluation_id"]
        self.drain()
        r = self.get(f"{self.base}/evaluations/{eid}")
        rows = self.get(f"{self.base}/evaluations/{eid}/cases")
        return {
            "evaluation_id": eid,
            "executed": r["executed"],
            "total": r["total"],
            **{m: r["metrics"][m]["value"] for m in METRICS},
            "p50_ms": r["latency_ms"]["p50"],
            "p95_ms": r["latency_ms"]["p95"],
            "ndcg_by_case": {x["case_id"]: x["values"]["ndcg"]["value"] for x in rows},
        }


def compare(a: dict[str, Any], b: dict[str, Any]) -> dict[str, int]:
    left, right = a["ndcg_by_case"], b["ndcg_by_case"]
    return {
        "better": sum(right[c] > left[c] + 1e-12 for c in left),
        "worse": sum(right[c] < left[c] - 1e-12 for c in left),
        "same": sum(abs(right[c] - left[c]) <= 1e-12 for c in left),
    }


def previous(b: Bench, k: int, limits: dict[str, Any]) -> dict[str, Any]:
    """P0-02까지 있던 규칙 반복 개선."""
    start = b.evaluate("dev", b.baseline, k)
    t0 = time.perf_counter()
    state = b.post(
        f"{b.base}/evaluations/{start['evaluation_id']}/improvement-cycle",
        {
            "confirmed": True,
            "max_rounds": limits["max_rounds"],
            "max_evaluations": limits["max_evaluations"],
            "max_p95_ms": 5000,
        },
    )
    b.drain()
    state = b.get(f"{b.base}/evaluations/{start['evaluation_id']}/improvement-cycle")
    return {
        "status": state["status"],
        "reason": state.get("reason"),
        "recommended": state["recommended_version_id"],
        "seconds": round(time.perf_counter() - t0, 1),
        "evaluations": state["used_evaluations"],
    }


def agent(b: Bench, k: int, limits: dict[str, Any], planner: dict[str, Any], language: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    run = b.post(
        f"{b.base}/research",
        {
            "purpose": PURPOSE[language],
            "dataset_id": b.sets["dev"],
            "review_dataset_id": b.sets["review"],
            "k": k,
            "planner": planner,
            "limits": limits,
            "confirmed": True,
        },
    )
    b.drain()
    r = b.get(f"{b.base}/research/{run['id']}")
    calls = [c for s in r["steps"] if s["model"] for c in s["model"]["calls"]]
    active = next(v["id"] for v in b.get(f"{b.base}/pipelines/default/versions") if v["active"])
    if active != b.baseline:
        raise SystemExit("승인 전에 활성 버전이 바뀌었어요")
    return {
        "status": r["status"],
        "reason": r["reason"],
        "recommended": r["recommended_version_id"],
        "recommended_diff": r["recommended_diff"],
        "seconds": round(time.perf_counter() - t0, 1),
        "evaluations": r["used_evaluations"],
        "usage": r["usage"],
        "model_latency_ms": [c["latency_ms"] for c in calls if c.get("latency_ms")],
        "model_status": [c["status"] for c in calls],
        "review": r["review"],
        "hypotheses": r["hypotheses"],
        "steps": r["steps"],
    }


def print_steps(r: dict[str, Any]) -> None:
    for step in r["steps"]:
        d = step["detail"]
        error = (step["model"] or {}).get("error")
        print(f"  [{step['kind']}] {step['source']}", json.dumps(error, ensure_ascii=False) if error else "")
        for h in d.get("hypotheses", []):
            print(f"    {h['id']} {h['stage']} {h['statement'][:160]!r} {h['changes']} {h['problem'] or ''}")
        if step["kind"] in ("baseline", "remeasure"):
            for c in d["candidates"]:
                ndcg = (c.get("metrics") or {}).get("ndcg", {}).get("value")
                print(f"    {c['label']}: {c['outcome']} nDCG {ndcg} p95 {c.get('p95_ms')} {c['reasons'][:2]}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, action="append", required=True, help="SQuAD 형식 JSON")
    p.add_argument("--language", action="append", required=True, choices=("ko", "en"))
    p.add_argument("--docs", type=int, default=400)
    p.add_argument("--dev", type=int, default=40)
    p.add_argument("--review", type=int, default=40)
    p.add_argument("--holdout", type=int, default=200)
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--evaluations", type=int, default=12)
    p.add_argument("--seed", default="p0-03")
    p.add_argument("--model", action="append", default=[], help="로컬 Ollama 모델. 주지 않으면 BLOCKED로 적는다")
    p.add_argument("--call-timeout", type=float, default=600)
    p.add_argument("--show", action="store_true", help="모델이 만든 가설과 실측 라운드도 출력한다")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    guard_network()
    limits = {
        "max_rounds": a.rounds,
        "max_evaluations": a.evaluations,
        "max_minutes": 200,
        "call_timeout_s": a.call_timeout,
    }
    arms: dict[str, Any] = {"previous": None, "agent/rules": {"kind": "rules"}, "agent/mock": {"kind": "mock"}}
    arms |= {f"agent/{m}": {"kind": "provider", "provider_id": "ollama", "model": m} for m in a.model}
    report: dict[str, Any] = {
        "environment": {"platform": platform.platform(), "python": sys.version.split()[0], "cpu": platform.machine()},
        "arguments": {k: str(v) for k, v in vars(a).items()},
        "local_model": "run" if a.model else "BLOCKED: 로컬 모델을 지정하지 않음",
        "sets": {},
    }
    for path, language in zip(a.file, a.language, strict=True):
        sizes = {"dev": a.dev, "review": a.review, "holdout": a.holdout}
        texts, sets = load(path, a.docs, sizes, a.seed)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            b = Bench(Path(tmp), texts, sets, language)
            base = {name: b.evaluate(name, b.baseline, a.k) for name in sizes}
            result: dict[str, Any] = {
                "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "documents": len(texts),
                "cases": {k: len(v) for k, v in sets.items()},
                "baseline": base,
                "arms": {},
            }
            for name, planner in arms.items():
                r = previous(b, a.k, limits) if planner is None else agent(b, a.k, limits, planner, language)
                if r["recommended"]:
                    after = {s: b.evaluate(s, r["recommended"], a.k) for s in sizes}
                    r["after"] = after
                    r["change"] = {s: compare(base[s], after[s]) for s in sizes}
                result["arms"][name] = r
                line = {s: [round(base[s]["ndcg"], 4), round(r["after"][s]["ndcg"], 4)] for s in sizes if "after" in r}
                print(path.name, name, r["status"], r["reason"], line, r.get("change"), f"{r['seconds']}s", flush=True)
                if r.get("usage"):
                    ms = r["model_latency_ms"]
                    print("  usage", r["usage"], "p50_ms", statistics.median(ms) if ms else None, r["model_status"])
                if a.show and "steps" in r:
                    print_steps(r)
        report["sets"][path.name] = result
    report["external_connections_blocked"] = BLOCKED
    report["peak_rss_mib"] = peak_mib()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print("외부 연결 시도", len(BLOCKED), "· 최대 메모리", report["peak_rss_mib"], "MiB")


if __name__ == "__main__":
    main()
