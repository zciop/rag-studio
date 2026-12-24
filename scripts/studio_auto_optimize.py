"""단계별 자동 최적화(P1-01)를 공개 질문응답 자료로 실제 실행한다. 외부 호출 없음.

문항 묶음 셋은 겹치지 않는다. dev는 탐색, test는 한 번뿐인 최종 판정, holdout은 그 판정이 맞았는지 확인하는 데 쓴다.
- retrieve: 검색 구성 탐색. 캐시를 켜고 끈 시간과, 프로젝트를 새로 만들어 다시 실행한 값이 같은지도 잰다.
- answer: 답 없는 문항(SQuAD 2.0)을 섞어 답변과 보류를 함께 본다. --llm을 주면 로컬 모델로도 답하게 한다.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import platform
import resource
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import studio_research_agent as base

from rag_studio.application import pipelines, research_plan
from rag_studio.runtime import stats

RETRIEVE = ["chunking", "embedding", "search", "rerank"]


def load_traps(path: Path, count: int, seed: str) -> list[dict[str, Any]]:
    """본문과 낱말이 많이 겹치지만 답은 없는 문항(SQuAD 2.0). 한국어 자료에는 없어 빈 목록이다."""
    rows = []
    for article in json.loads(path.read_text(encoding="utf-8"))["data"]:
        for p in article["paragraphs"]:
            rows += [(q["id"], q["question"]) for q in p["qas"] if q.get("is_impossible", False)]
    rows.sort(key=lambda q: hashlib.sha256(f"{seed}:trap:{q[0]}".encode()).hexdigest())
    found = {q: i for i, q in reversed(rows)}
    return [{"id": i, "question": q} for q, i in list(found.items())[:count]]


class Bench(base.Bench):
    def __init__(self, root: Path, texts: list[str], language: str, answer: bool) -> None:
        super().__init__(root, texts, {}, language)
        self.texts = texts
        if answer:
            spec = self.get(f"{self.base}/pipelines/default/versions")[0]["spec"]
            self.baseline = self.version(research_plan.attach_answer(copy.deepcopy(spec), EXTRACTIVE), "기준")
            self.post(f"{self.base}/pipelines/default/versions/{self.baseline}:activate", {})

    def version(self, spec: dict[str, Any], note: str) -> str:
        self.client.put(f"{self.base}/pipelines/default/draft", json=spec).raise_for_status()
        self.post(f"{self.base}/indexes", {})
        self.drain()
        return self.post(f"{self.base}/pipelines/default/versions", {"note": note})["id"]

    def dataset(self, name: str, split: str, rows: list[dict[str, Any]], traps: list[dict[str, Any]]) -> str:
        did = self.post(f"{self.base}/datasets", {"name": name})["id"]
        body = [
            {
                "external_id": r["id"],
                "question": r["question"],
                "reference_answer": r["answer"],
                "gold_quotes": [{"doc": f"c{r['context']:04d}.txt", "quote": self.texts[r["context"]]}],
            }
            for r in rows
        ] + [{"external_id": r["id"], "question": r["question"], "answerable": False} for r in traps]
        out = self.post(f"{self.base}/datasets/{did}:commit-questions", {"rows": body, "official_split": split})
        if out["unresolved_quotes"]:
            raise SystemExit(f"정답 문단을 찾지 못했어요: {out['unresolved_quotes'][:2]}")
        for c in self.get(f"{self.base}/datasets/{did}/cases"):
            self.client.patch(f"{self.base}/cases/{c['id']}", json={"review_status": "reviewed"}).raise_for_status()
        return self.post(f"{self.base}/datasets/{did}:freeze", {})["frozen"]["id"]

    def measure(self, dataset: str, version: str, k: int, mode: str) -> dict[str, Any]:
        metrics = ["ndcg", "recall"]
        if mode == "answer":
            metrics += ["answer_overall_f1", "answer_lang_f1", "abstention_accuracy", "citation_validity"]
        body = {"dataset_id": dataset, "version_id": version, "split": "dev", "mode": mode, "k": k, "metrics": metrics}
        body["limits"] = {"timeout_s": 300}
        t0 = time.perf_counter()
        eid = self.post(f"{self.base}/evaluations", body)["evaluation_id"]
        self.drain()
        r = self.get(f"{self.base}/evaluations/{eid}")
        rows = self.get(f"{self.base}/evaluations/{eid}/cases")
        trap = [x for x in rows if not x["diagnosis"]["evaluated_input"]["answerable"]]
        real = [x for x in rows if x["diagnosis"]["evaluated_input"]["answerable"]]
        key = "answer_overall_f1" if mode == "answer" else "ndcg"
        return {
            "metrics": {m: {x: r["metrics"][m][x] for x in ("value", "eligible", "failed")} for m in metrics},
            "answered_real": [sum(x["answer_status"] == "answered" for x in real), len(real)],
            "answered_trap": [sum(x["answer_status"] == "answered" for x in trap), len(trap)],
            "failed": sum(x["failed"] for x in rows),
            "latency_ms": r["latency_ms"],
            "resources": r["resources"],
            "seconds": round(time.perf_counter() - t0, 1),
            "scores": {x["case_id"]: x["values"][key].get("value") for x in rows},
        }


EXTRACTIVE = {"id": "answer", "type": "answer.extractive", "params": {}}


def paired(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ids = [c for c in a["scores"] if a["scores"][c] is not None and b["scores"][c] is not None]
    d = stats.paired_bootstrap([a["scores"][c] for c in ids], [b["scores"][c] for c in ids])
    return {"n": d.n, "before": d.mean_a, "after": d.mean_b, "diff": d.diff, "ci95": [d.ci_low, d.ci_high]}


def optimize(b: Bench, dev: str, test: str, a: argparse.Namespace, mode: str, cache: bool) -> dict[str, Any]:
    body = {
        "dataset_id": dev,
        "final_dataset_id": test,
        "mode": mode,
        "k": a.k,
        "stages": [*RETRIEVE, "generation"] if mode == "answer" else RETRIEVE,
        "cache": cache,
        "limits": {"max_candidates": 3, "max_evaluations": 24, "max_minutes": 300},
        "confirmed": True,
    }
    t0 = time.perf_counter()
    run = b.post(f"{b.base}/research:optimize", body)
    b.drain()
    r = b.get(f"{b.base}/research/{run['id']}")
    active = next(v["id"] for v in b.get(f"{b.base}/pipelines/default/versions") if v["active"])
    if active != b.baseline:
        raise SystemExit("승인 전에 활성 버전이 바뀌었어요")
    return {**r, "seconds": round(time.perf_counter() - t0, 1)}


def numbers(r: dict[str, Any]) -> list[Any]:
    """재현성 비교에 쓸 값. 시간과 ID를 뺀 단계별 점수와 최종 차이."""
    out: list[Any] = []
    for x in r["rounds"]:
        out += [
            [x["stage"], c["label"], (c.get("metrics") or {}).get(x["primary_metric"], {}).get("value"), c["outcome"]]
            for c in x["candidates"]
        ]
    return [*out, (r["review"] or {}).get("paired", {}).get("diff")]


def show(name: str, r: dict[str, Any]) -> None:
    print(f"{name}: {r['status']} {r['seconds']}s 평가 {r['used_evaluations']}회 | {r['reason']}")
    for x in r["rounds"]:
        for c in x["candidates"]:
            value = (c.get("metrics") or {}).get(x["primary_metric"], {}).get("value")
            p = c.get("paired")
            ci = (
                f" 차이 {p['diff']:+.4f} [{p['ci95'][0]:+.4f}, {p['ci95'][1]:+.4f}] {p['better']}/{p['worse']}"
                if p
                else ""
            )
            print(f"  {x['stage']:9} {c['label']}: {value} {c['outcome']}{ci} p95 {c.get('p95_ms')} {c['reasons']}")
    if r["review"]:
        p = r["review"]["paired"]
        low, high = p["ci95"]
        print(f"  최종 n={p['n']} {p['before']:.4f} → {p['after']:.4f} 차이 {p['diff']:+.4f} [{low:+.4f}, {high:+.4f}]")
        print(f"  최종 판정 {'통과' if r['review']['passed'] else '유지'} {r['review']['reasons']}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, required=True)
    p.add_argument("--language", required=True, choices=("ko", "en"))
    p.add_argument("--mode", default="retrieve", choices=("retrieve", "answer"))
    p.add_argument("--docs", type=int, default=400)
    p.add_argument("--dev", type=int, default=100)
    p.add_argument("--test", type=int, default=200)
    p.add_argument("--holdout", type=int, default=200)
    p.add_argument("--traps", type=int, default=0, help="묶음마다 섞을 답 없는 문항 수")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--seed", default="p1-01")
    p.add_argument("--repeat", action="store_true", help="캐시를 끄고 새 프로젝트에서 다시 실행해 값과 시간을 비교")
    p.add_argument("--llm", action="append", default=[], help="holdout 문항을 답하게 할 로컬 Ollama 모델")
    p.add_argument(
        "--models", type=Path, help="설치한 로컬 임베딩·재순위 모델 폴더. 없으면 모델이 필요한 후보는 빠진다"
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    base.guard_network()
    sizes = {"dev": a.dev, "test": a.test, "holdout": a.holdout}
    texts, sets = base.load(a.file, a.docs, sizes, a.seed)
    traps = load_traps(a.file, a.traps * 3, a.seed) if a.traps else []
    groups = {n: traps[i * a.traps : (i + 1) * a.traps] for i, n in enumerate(sizes)}
    report: dict[str, Any] = {
        "environment": {"platform": platform.platform(), "python": sys.version.split()[0], "cpu": platform.machine()},
        "arguments": {k: str(v) for k, v in vars(a).items()},
        "file_sha256": hashlib.sha256(a.file.read_bytes()).hexdigest(),
        "documents": len(texts),
        "cases": {n: [len(sets[n]), len(groups[n])] for n in sizes},
        "runs": {},
    }
    for name, cache in (("cache", True), ("no_cache_new_project", False))[: 2 if a.repeat else 1]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            b = Bench(Path(tmp), texts, a.language, a.mode == "answer")
            if a.models:
                pipelines.configure_models(a.models)
            ids = {
                n: b.dataset(n, "test" if n == "test" else "dev", sets[n], groups[n])
                for n in (sizes if name == "cache" else ("dev", "test"))
            }
            r = optimize(b, ids["dev"], ids["test"], a, a.mode, cache)
            report["runs"][name] = r
            show(f"{a.file.name} {a.mode} {name}", r)
            if name != "cache":
                same = numbers(r) == numbers(report["runs"]["cache"])
                report["reproduced"] = same
                print("새 프로젝트에서 같은 값:", same)
                continue
            before = b.measure(ids["holdout"], b.baseline, a.k, a.mode)
            report["holdout"] = {"baseline": before}
            best = r["recommended_version_id"]
            if best:
                after = b.measure(ids["holdout"], best, a.k, a.mode)
                check = paired(before, after)
                report["holdout"] |= {"candidate": after, "paired": check}
                print(
                    "  확인용(holdout)",
                    json.dumps(check),
                    "답함(실제/함정)",
                    before["answered_real"],
                    before["answered_trap"],
                )
                print("   →", after["answered_real"], after["answered_trap"])
            for model in a.llm:
                spec = next(v for v in b.get(f"{b.base}/pipelines/default/versions") if v["id"] == b.baseline)["spec"]
                node = {
                    "id": "answer",
                    "type": "answer.llm",
                    "params": {
                        "provider_id": "ollama",
                        "model": model,
                        "prompt_profile": "grounded",
                        "max_tokens": 160,
                    },
                }
                raw = copy.deepcopy(spec)
                raw["nodes"] = [node if n["id"] == "answer" else n for n in raw["nodes"]]
                answered = b.measure(ids["holdout"], b.version(raw, model), a.k, a.mode)
                report["holdout"][model] = {**answered, "paired": paired(before, answered)}
                print(
                    f"  {model}",
                    json.dumps(answered["metrics"]),
                    "답함(실제/함정)",
                    answered["answered_real"],
                    answered["answered_trap"],
                )
                print(
                    "   지연",
                    answered["latency_ms"],
                    "토큰",
                    answered["resources"],
                    "실패",
                    answered["failed"],
                    flush=True,
                )
            if a.mode == "answer":
                print(
                    "  기준(추출형)",
                    json.dumps(before["metrics"]),
                    "답함(실제/함정)",
                    before["answered_real"],
                    before["answered_trap"],
                )
    report["external_connections_blocked"] = base.BLOCKED
    report["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print("외부 연결 시도", len(base.BLOCKED), "· 최대 메모리", report["peak_rss_mib"], "MiB")


if __name__ == "__main__":
    main()
