"""토크나이저·검색 구성을 같은 문항으로 비교한다. 외부 유료 호출 없음.

자료 두 종류를 읽는다.
- squad: KorQuAD·SQuAD 형식 JSON. 답변 가능 문항을 해시 순서로 골라 질문과 정답 문단을 짝짓는다(같은 언어 안).
- belebele: 같은 문단·질문의 한국어·영어·일본어·중국어 번역. ko→ko, en→en, ko→en, en→ko를 같은 분모로 잰다.
모델 구성은 --models 아래에 설치된 것만 실행하고, 없으면 BLOCKED로 남긴다(0점이나 추정값을 넣지 않는다).
원본 파일은 저장소에 넣지 않고 해시만 기록한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from rag_studio.runtime import engine
from rag_studio.runtime.bm25 import BM25Index
from rag_studio.runtime.dense import exact_top_k
from rag_studio.runtime.fusion import rrf
from rag_studio.runtime.tokenize import get_tokenizer

K = 10
Search = Callable[[str], list[str]]


def _rank(key: str) -> str:
    return hashlib.sha256(("p0-02:" + key).encode()).hexdigest()


def load_squad(path: Path, count: int, offset: int) -> dict[str, Any]:
    docs: dict[str, str] = {}
    cases = []
    for article in json.loads(path.read_text(encoding="utf-8"))["data"]:
        for p in article["paragraphs"]:
            cid = hashlib.sha256(p["context"].encode()).hexdigest()[:16]
            docs[cid] = p["context"]
            cases += [
                {"id": q["id"], "question": q["question"], "gold": cid}
                for q in p["qas"]
                if not q.get("is_impossible", False)
            ]
    cases.sort(key=lambda c: _rank(c["id"]))
    return {"docs": docs, "cases": cases[offset : offset + count]}


def load_belebele(folder: Path, q_lang: str, d_lang: str) -> dict[str, Any]:
    def rows(lang: str) -> dict[tuple[str, int], dict[str, Any]]:
        lines = (folder / f"{lang}.jsonl").read_text(encoding="utf-8").splitlines()
        return {(r["link"], r["question_number"]): r for r in map(json.loads, lines) if r}

    questions, documents = rows(q_lang), rows(d_lang)
    if questions.keys() != documents.keys():
        raise ValueError("두 언어의 문항이 일치하지 않아요")
    # 같은 문서의 여러 문단이 link 하나를 나눠 쓸 수 있어, 번역이 같은 자리에 있는 영어 문단으로 문단을 식별한다.
    english = rows("eng_Latn")
    ids = {k: hashlib.sha256(english[k]["flores_passage"].encode()).hexdigest()[:16] for k in english}
    docs = {ids[k]: documents[k]["flores_passage"] for k in sorted(documents)}
    cases = [{"id": f"{k[0]}#{k[1]}", "question": questions[k]["question"], "gold": ids[k]} for k in questions]
    cases.sort(key=lambda c: _rank(c["id"]))
    return {"docs": docs, "cases": cases}


def score(ranked: list[str], gold: str) -> dict[str, float]:
    rank = ranked.index(gold) + 1 if gold in ranked else None
    return {
        "recall@1": float(rank == 1),
        "recall@5": float(rank is not None and rank <= 5),
        "recall@10": float(rank is not None),
        "mrr@10": 1 / rank if rank else 0.0,
        "ndcg@10": 1 / math.log2(rank + 1) if rank else 0.0,
    }


def percentile(values: list[float], q: float) -> float:
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * q))], 2)


def evaluate(cases: list[dict[str, Any]], search: Search) -> dict[str, Any]:
    rows, ms, misses = [], [], []
    for c in cases:
        t0 = time.perf_counter()
        ranked = search(c["question"])
        ms.append((time.perf_counter() - t0) * 1000)
        rows.append(score(ranked[:K], c["gold"]))
        if not rows[-1]["recall@5"]:
            misses.append(c["id"])
    return {
        "status": "measured",
        "cases": len(rows),
        **{k: round(sum(r[k] for r in rows) / len(rows), 4) for k in rows[0]},
        "p50_ms": percentile(ms, 0.5),
        "p95_ms": percentile(ms, 0.95),
        "miss_at_5": misses,
    }


def run_set(
    data: dict[str, Any], tokenizers: list[str], models: dict[str, Any], reranker: Any, rerank_count: int
) -> dict[str, Any]:
    docs, cases = data["docs"], data["cases"]
    ids = sorted(docs)
    texts = [docs[i] for i in ids]
    corpus = SimpleNamespace(corpus={i: SimpleNamespace(text=t) for i, t in docs.items()})
    searches: dict[str, Search] = {}
    build: dict[str, float] = {}
    for name in tokenizers:
        tok = get_tokenizer(name)
        t0 = time.perf_counter()
        index = BM25Index.build(ids, texts, tok)
        build[f"bm25:{name}"] = round(time.perf_counter() - t0, 2)

        def lexical(q: str, index: BM25Index = index, tok: Any = tok, k: int = K) -> list[str]:
            return [d for d, _ in index.search(q, k, tok)]

        searches[f"bm25:{name}"] = lexical
    out: dict[str, Any] = {"documents": len(ids), "cases": len(cases), "systems": {}}
    best = "bm25:multilingual" if "multilingual" in tokenizers else f"bm25:{tokenizers[0]}"
    for name, model in models.items():
        if isinstance(model, str):
            for label in (f"dense:{name}", f"hybrid:{name}", f"hybrid_language:{name}"):
                out["systems"][label] = {"status": "BLOCKED", "reason": model}
            continue
        t0 = time.perf_counter()
        matrix = model.embed(texts, kind="passage")
        build[f"dense:{name}"] = round(time.perf_counter() - t0, 2)

        def dense(q: str, model: Any = model, matrix: np.ndarray = matrix, k: int = K) -> list[str]:
            return [d for d, _ in exact_top_k(ids, matrix @ model.embed([q], kind="query")[0], k)]

        searches[f"dense:{name}"] = dense

        def hybrid(q: str, dense: Search = dense, lexical: Search = searches[best]) -> list[str]:
            return [d for d, _ in rrf([lexical(q), dense(q)])]

        searches[f"hybrid:{name}"] = hybrid

        def by_language(q: str, dense: Search = dense, lexical: Search = searches[best]) -> list[str]:
            # 제품의 fuse.rrf cross_language="dense"와 같은 판정 함수를 쓴다.
            found = dense(q)
            other = engine._other_language(q, [(d, 0.0) for d in found], corpus)  # type: ignore[arg-type]
            return found if other else [d for d, _ in rrf([lexical(q), found])]

        searches[f"hybrid_language:{name}"] = by_language
        if not isinstance(reranker, str):

            def reranked(q: str, base: Search = hybrid) -> list[str]:
                pool = base(q)[:K]
                scores = reranker.scores(q, [docs[d] for d in pool])
                return [d for _, _, d in sorted(zip([-s for s in scores], range(len(pool)), pool, strict=True))]

            searches[f"rerank:{name}"] = reranked
        else:
            out["systems"][f"rerank:{name}"] = {"status": "BLOCKED", "reason": reranker}
    for name, search in searches.items():
        # 재순위는 후보마다 모델을 실행해 느리다. 앞쪽 일부 문항만 재고, 같은 문항의 재순위 전 값을 함께 남긴다.
        part = cases[:rerank_count] if name.startswith("rerank:") else cases
        out["systems"][name] = evaluate(part, search)
        if len(part) < len(cases):
            before = evaluate(part, searches[name.replace("rerank:", "hybrid:")])
            out["systems"][name]["before_rerank_same_cases"] = before
        shown = {k: v for k, v in out["systems"][name].items() if isinstance(v, (int, float))}
        print(name, shown, flush=True)
    out["build_seconds"] = build
    return out


def load_models(root: Path | None, names: list[str], with_reranker: bool) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    models: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    if not names and not with_reranker:
        return models, "선택하지 않음", meta
    from rag_studio.application import optional_models, pipelines

    if root:
        pipelines.configure_models(root)
    for name in names:
        found = optional_models.installed(root, name, verify=True) if root else None
        if found is None:
            models[name] = "모델이 설치되지 않았어요"
        else:
            models[name] = pipelines.embedder_factory(name)
            meta[name] = found
    reranker: Any = "모델이 설치되지 않았어요"
    if with_reranker and root:
        name = "onnx.bge_reranker_v2_m3_q8"
        found = optional_models.installed(root, name, verify=True)
        if found:
            reranker = pipelines.cross_factory(name)
            meta[name] = found
    return models, reranker, meta


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--squad", type=Path, action="append", default=[])
    p.add_argument("--belebele", type=Path)
    p.add_argument("--pairs", default="kor_Hang:kor_Hang,eng_Latn:eng_Latn,kor_Hang:eng_Latn,eng_Latn:kor_Hang")
    p.add_argument("--count", type=int, default=300)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--tokenizers", default="char_bigram,kiwi,multilingual")
    p.add_argument("--models", type=Path)
    p.add_argument("--embedders", default="")
    p.add_argument("--reranker", action="store_true")
    p.add_argument("--rerank-count", type=int, default=200)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    tokenizers = a.tokenizers.split(",")
    models, reranker, model_meta = load_models(a.models, [x for x in a.embedders.split(",") if x], a.reranker)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    report: dict[str, Any] = {
        "kind": "local_execution",
        "commit": commit,
        "platform": platform.platform(),
        "tokenizer_versions": {n: get_tokenizer(n).version for n in tokenizers},
        "models": model_meta,
        "paid_api_calls": 0,
        "sets": {},
        "files": {},
    }
    for f in a.squad:
        report["files"][f.name] = hashlib.sha256(f.read_bytes()).hexdigest()
        print("==", f.name)
        report["sets"][f.name] = {
            "offset": a.offset,
            **run_set(load_squad(f, a.count, a.offset), tokenizers, models, reranker, a.rerank_count),
        }
    if a.belebele:
        for f in sorted(a.belebele.glob("*.jsonl")):
            report["files"][f.name] = hashlib.sha256(f.read_bytes()).hexdigest()
        for spec in a.pairs.split(","):
            q, d = spec.split(":")
            print("==", spec)
            data = load_belebele(a.belebele, q, d)
            report["sets"][f"belebele {q}→{d}"] = run_set(data, tokenizers, models, reranker, a.rerank_count)
    import resource

    report["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
