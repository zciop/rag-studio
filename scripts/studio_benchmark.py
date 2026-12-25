"""통합 무료 벤치마크(P2-01). 공개 자료를 실제 Studio API로 실행하고, 정해 둔 목표와 비교한다. 외부 API 호출 없음.

묶음(track)마다 JSON 하나를 남기고 summary가 한데 모은다. 목표에 못 미치면 FAIL로 적고, 재지 못하면 BLOCKED로 적는다.
- qa: 한국어·영어 검색과 답변, 인용 위치, 자료에 답이 없는 질문
- reader: qa와 같은 문항에서 Reader Gate 설정 하나만 켜고 끈다
- cross: 질문과 자료의 언어가 다를 때의 검색(Belebele)
- conversation: 앞선 질문이 있어야 뜻이 통하는 대화 검색(MT-RAG)
- table: 재무 표 질문(TAT-QA, FinQA). 제품에 그대로 물은 답과, 정답 계산식을 준 계산을 따로 잰다
- image: 차트 질문(ChartQA)
- improve: 미리 정한 실패 10가지를 자동 최적화가 고치는지
질문·정답·원문은 결과 파일에 넣지 않고 해시와 번호만 남긴다.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import platform
import random
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any

import studio_auto_optimize as opt
import studio_research_agent as base
from sqlalchemy import select

from rag_studio.application import optimize_plan, pipelines
from rag_studio.runtime import generate, reasoning
from rag_studio.storage.models_data import Chunk

SEED = "p2-01"
TUNE_SEED = "p2-02-tune"  # Reader Gate 문턱을 고른 문항
NEW_SEED = "reader-gate-new-1"
NEW_QUESTIONS = Path(__file__).resolve().parents[1] / "benchmarks" / "reader-gate-new-questions-v1.json"
E5, BGE, RERANK = "onnx.e5_small_q8", "onnx.bge_m3_q8", "onnx.bge_reranker_v2_m3_q8"
GOALS = {"citation_valid": 1.0, "key_fact": 0.90, "unsupported": 0.02, "improve": 0.70}


# ---------------------------------------------------------------- 공통


def order(rows: list[Any], key: Callable[[Any], str], seed: str = SEED) -> list[Any]:
    return sorted(rows, key=lambda r: hashlib.sha256(f"{seed}:{key(r)}".encode()).hexdigest())


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[^\w.%-]+|(?<!\d)\.|\.(?!\d)", "", re.sub(r"\[\d+\]", "", text))


def words(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?|[^\W\d_]+", unicodedata.normalize("NFKC", text).casefold())


def has_words(text: str, part: str) -> bool:
    """낱말 단위로 들어 있는지. 'know' 안의 'no'나 'November' 안의 'no'는 세지 않는다."""
    a, b = words(text), words(part)
    return bool(b) and any(a[i : i + len(b)] == b for i in range(len(a) - len(b) + 1))


def lost(code: str | None) -> bool:
    """모델 오류나 시간 초과로 재지 못했는지. 제품이 막은 가짜 인용은 답을 내보내지 않은 것이라 다르다."""
    return code is not None and not code.startswith("CITATION_")


def ratio(hit: int, total: int) -> dict[str, Any]:
    return {"value": round(hit / total, 4) if total else None, "hit": hit, "total": total}


def percentile(values: list[float], q: float) -> float | None:
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * q))], 1) if s else None


def ranking_scores(ranks: list[list[int]], golds: list[int]) -> dict[str, float]:
    """ranks: 문항마다 정답 문서가 나온 순위(1부터, 문서 단위). golds: 문항마다 정답 문서 수."""
    n = len(ranks)
    ideal = [sum(1 / math.log2(i + 2) for i in range(min(g, 10))) for g in golds]
    return {
        "recall@5": round(sum(sum(r <= 5 for r in rs) / min(g, 5) for rs, g in zip(ranks, golds, strict=True)) / n, 4),
        "mrr@10": round(sum(1 / min(rs) if rs and min(rs) <= 10 else 0 for rs in ranks) / n, 4),
        "ndcg@10": round(
            sum(sum(1 / math.log2(r + 1) for r in rs if r <= 10) / best for rs, best in zip(ranks, ideal, strict=True))
            / n,
            4,
        ),
    }


def error_code(run: dict[str, Any]) -> str | None:
    error = run.get("error")
    return None if not error else str(error if isinstance(error, str) else error.get("code"))


class Lab(opt.Bench):
    """시험용 Studio 하나. 자료는 c0000.txt처럼 번호로 올린다."""

    def __init__(self, root: Path, texts: list[str], language: str, models: Path | None = None) -> None:
        super().__init__(root, texts, language, False)
        self.errors: Counter[str] = Counter()  # 지금 구성에서 난 오류
        if models:
            pipelines.configure_models(models)
        self.start = self.get(f"{self.base}/pipelines/default/versions")[0]["spec"]
        self.names = {d["id"]: d["name"] for d in self.get(f"{self.base}/sources")}
        with self.app.state.db.session() as s:
            self.chunks = {
                c.id: c for c in s.scalars(select(Chunk).where(Chunk.project_id == self.pid)) if not s.expunge(c)
            }

    def use(self, spec: dict[str, Any], note: str) -> float:
        t0 = time.perf_counter()
        self.errors = Counter()
        version = self.version(spec, note)
        self.post(f"{self.base}/pipelines/default/versions/{version}:activate", {})
        return round(time.perf_counter() - t0, 1)

    def ask(self, question: str, mode: str = "answer", history: list[str] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"question": question, "mode": mode}
        if history:
            body["history"] = history[-5:]
        r = self.client.post(f"{self.base}/query", json=body)
        run = (
            r.json()["data"]["run"]
            if r.is_success
            else {"error": r.json().get("error", {}).get("code", str(r.status_code)), "stages": [], "citations": []}
        )
        if code := error_code(run):
            self.errors[code] += 1
        return run

    def ranked(self, run: dict[str, Any]) -> list[str]:
        """마지막 검색 단계의 문서 이름. 같은 문서의 조각은 처음 나온 순위만 센다."""
        stages = [x for x in run["stages"] if x.get("candidates") and not x["name"].startswith("answer:")]
        ids = [c["chunk_id"] for c in stages[-1]["candidates"]] if stages else []
        return list(dict.fromkeys(self.names[self.chunks[i].document_id] for i in ids))


def hybrid(spec: dict[str, Any], models: bool, embedder: str = E5) -> dict[str, Any]:
    """v4에서 권하는 검색: 여러 언어 토크나이저, 모델이 있으면 의미 검색을 더하고 언어가 다르면 의미 검색만 쓴다."""
    out = copy.deepcopy(spec)
    for n in out["nodes"]:
        if n["type"] == "index.bm25":
            n["params"]["tokenizer"] = "multilingual"
    if models:
        added = optimize_plan.with_dense(out, 10, embedder)
        assert added is not None
        out = added
    return out


def with_answer(spec: dict[str, Any], **params: Any) -> dict[str, Any]:
    kind = "answer.llm" if "model" in params else "answer.extractive"
    return opt.research_plan.attach_answer(copy.deepcopy(spec), {"id": "answer", "type": kind, "params": params})


def file_info(path: Path) -> dict[str, Any]:
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write(a: argparse.Namespace, body: dict[str, Any], started: float) -> None:
    pages = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") if hasattr(os, "sysconf") else None
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    report = {
        "track": a.track,
        "kind": "실제 로컬 실행",
        "commit": os.environ.get("BENCH_COMMIT") or commit,
        "command": " ".join(["scripts/studio_benchmark.py", *sys.argv[1:]]),
        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seed": SEED,
        "environment": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpus": os.cpu_count(),
            "ram_gib": round(pages / 2**30, 1) if pages else None,
        },
        **body,
        "seconds": round(time.perf_counter() - started, 1),
        "peak_rss_mib": base.peak_mib(),
        "external_connections_tried": len(base.BLOCKED),
        "paid_api_calls": 0,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "questions"}, ensure_ascii=False, indent=1))


def installed(models: Path | None) -> dict[str, Any]:
    if models is None:
        return {}
    out = {}
    for path in sorted(models.glob("*/manifest.json")):
        m = json.loads(path.read_text(encoding="utf-8"))
        out[path.parent.name] = {k: m.get(k) for k in ("revision", "license", "size")}
    return out


def ollama_models(names: list[str]) -> dict[str, Any]:
    if not names:
        return {}
    import httpx

    tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=10, trust_env=False).json()["models"]
    return {m["name"]: {"digest": m["digest"], "size": m["size"]} for m in tags if m["name"] in names}


# ---------------------------------------------------------------- 한국어·영어 검색과 답변


def load_qa(
    path: Path, docs: int, cases: int, unanswerable: int, seed: str = SEED, skip: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """글(article)의 20%는 올리지 않고, 그 글의 질문을 '자료에 답이 없는 질문'으로 쓴다. skip은 이미 쓴 질문이다."""
    articles = order(json.loads(path.read_text(encoding="utf-8"))["data"], lambda x: x["title"], seed)
    cut = max(1, len(articles) // 5)
    held, used = articles[:cut], articles[cut:]
    rows, traps = [], []
    seen_at: dict[str, int] = {}  # 같은 문단이 두 번 나오면 Studio가 하나로 합치므로 번호도 하나로 쓴다
    for x in used:
        for p in x["paragraphs"]:
            at = seen_at.setdefault(p["context"], len(seen_at))
            for q in p["qas"]:
                item = {"id": q["id"], "question": q["question"], "context": at}
                if q.get("is_impossible", False):
                    traps.append(item)
                else:
                    rows.append({**item, "answers": sorted({y["text"] for y in q["answers"]})})
    absent = [
        {"id": q["id"], "question": q["question"]}
        for x in held
        for p in x["paragraphs"]
        for q in p["qas"]
        if not q.get("is_impossible", False)
    ]

    contexts = list(seen_at)

    def unique(items: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for r in order(items, lambda r: r["id"], seed):
            if norm(r["question"]) not in skip:
                seen.setdefault(norm(r["question"]), r)
        return list(seen.values())[:count]

    picked = unique(rows, cases)
    keep = dict.fromkeys(r["context"] for r in picked)
    for i in order(list(range(len(contexts))), str, seed):
        if len(keep) >= docs:
            break
        keep[i] = None
    index = {c: i for i, c in enumerate(keep)}
    for r in picked:
        r["context"] = index[r["context"]]
    near = [t for t in traps if t["context"] in index]  # 본문은 올려 두었지만 답은 없는 질문
    return {
        "texts": [contexts[c] for c in keep],
        "answerable": picked,
        "absent": unique(absent, unanswerable),
        "trap": unique(near, unanswerable),
    }


def measure_qa(b: Lab, data: dict[str, Any], cases: int, unanswerable: int, verbatim: bool) -> dict[str, Any]:
    ranks, ms = [], []
    count: Counter[str] = Counter()

    def ask(question: str) -> tuple[dict[str, Any], str | None]:
        run = b.ask(question)
        code = error_code(run)
        if code is None:
            ms.append(run.get("latency_ms") or 0.0)
        return run, code

    failed: dict[str, list[str]] = {"search": [], "no_answer": [], "wrong_fact": [], "answered_without_evidence": []}
    digest = hashlib.sha256()
    for r in data["answerable"][:cases]:
        run, code = ask(r["question"])
        count["lost"] += lost(code)
        gold = f"c{r['context']:04d}.txt"
        names = b.ranked(run)
        ranks.append([names.index(gold) + 1] if gold in names else [])
        digest.update(json.dumps([names, run.get("answer")], ensure_ascii=False).encode())
        count["cases"] += 1
        found = ranks[-1] and ranks[-1][0] <= 5
        if not found:
            failed["search"].append(r["id"])
        if run.get("answer_status") != "answered":
            failed["no_answer"].append(r["id"])
            continue
        count["answered"] += 1
        said = run["answer"]
        right = any(norm(x) in norm(said) for x in r["answers"])
        count["fact"] += right
        if not right:
            failed["wrong_fact"].append(r["id"])
        cited = check_citations(b, run, count)
        count["cited_gold"] += gold in {b.names[c.document_id] for c in cited}
        if verbatim:  # 추출형: 답의 모든 문장이 인용한 원문에 그대로 있어야 한다
            left = norm(said)
            for x in sorted((norm(y) for c in cited for y in generate.split_sentences(c.text)), key=len, reverse=True):
                left = left.replace(x, "", 1) if x else left
            count["verbatim"] += left == ""
    over: dict[str, dict[str, Any]] = {}
    for kind in ("absent", "trap"):
        rows = data[kind][:unanswerable]
        answered = missed = 0
        for r in rows:
            run, code = ask(r["question"])
            missed += lost(code)
            digest.update(json.dumps([b.ranked(run), run.get("answer")], ensure_ascii=False).encode())
            if run.get("answer_status") == "answered":
                answered += 1
                failed["answered_without_evidence"].append(r["id"])
                check_citations(b, run, count)
        if rows:
            over[kind] = ratio(answered, len(rows) - missed) | {"not_measured": missed}
    n = count["cases"]
    asked = sum(x["total"] for x in over.values())
    return {
        **ranking_scores(ranks, [1] * n),
        "key_fact": ratio(count["fact"], n) | {"errors_counted_wrong": count["lost"]},
        "answered": ratio(count["answered"], n),
        "cited_gold_document": ratio(count["cited_gold"], count["answered"]),
        "answer_is_verbatim_from_citation": ratio(count["verbatim"], count["answered"]) if verbatim else None,
        "citation_valid": ratio(count["citation_ok"], count["citations"])
        | {"not_measured": count["lost"] + sum(x["not_measured"] for x in over.values())},
        "unsupported": ratio(sum(x["hit"] for x in over.values()), asked)
        | {"not_measured": sum(x["not_measured"] for x in over.values())},
        "unsupported_by_kind": over,
        "errors": dict(b.errors),
        "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
        "failures": {k: {"count": len(v), "ids": v[:20]} for k, v in failed.items()},
        "output_sha256": digest.hexdigest(),
    }


def check_citations(b: Lab, run: dict[str, Any], count: Counter[str]) -> list[Chunk]:
    """인용 위치를 올린 원문에서 직접 잘라 조각의 글과 같은지 본다."""
    out = []
    for c in run["citations"]:
        count["citations"] += 1
        at, chunk = c.get("locator") or {}, b.chunks.get(c["chunk_id"])
        if chunk is None or at.get("char_start") is None:
            continue
        text = b.texts[int(b.names[at["document_id"]][1:5])]
        same = (at["document_id"], at["revision_id"]) == (chunk.document_id, chunk.revision_id)
        count["citation_ok"] += same and text[at["char_start"] : at["char_end"]] == chunk.text
        out.append(chunk)
    return out


def track_qa(a: argparse.Namespace) -> dict[str, Any]:
    data = load_qa(a.file, a.docs, a.cases, a.unanswerable)
    models = a.models is not None
    systems: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), data["texts"], a.language, a.models)
        plans = {
            "기준(기본 추천, 추출형)": with_answer(b.start),
            "후보(v4 권장, 추출형)": with_answer(hybrid(b.start, models), min_overlap=0.5),
        }
        for name, spec in plans.items():
            build = b.use(spec, name)
            systems[name] = {"index_seconds": build, **measure_qa(b, data, a.cases, a.unanswerable, True)}
        for model in a.llm:
            llm = {"provider_id": "ollama", "model": model, "prompt_profile": "grounded", "max_tokens": 160}
            build = b.use(with_answer(hybrid(b.start, models), **llm), model)
            systems[f"후보 검색 + {model}"] = {
                "index_seconds": build,
                **measure_qa(b, data, a.llm_cases, a.llm_cases // 2, False),
            }
    if a.repeat:  # 새 프로젝트에서 같은 값이 나오는지
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            b = Lab(Path(tmp), data["texts"], a.language, a.models)
            b.use(with_answer(hybrid(b.start, models), min_overlap=0.5), "다시")
            again = measure_qa(b, data, a.cases, a.unanswerable, True)
        reproduced = again["output_sha256"] == systems["후보(v4 권장, 추출형)"]["output_sha256"]
    else:
        reproduced = None
    return {
        "language": a.language,
        "data": {**file_info(a.file), "documents": len(data["texts"])},
        "denominators": {k: len(data[k]) for k in ("answerable", "absent", "trap")},
        "models": {**installed(a.models), **ollama_models(a.llm)},
        "systems": systems,
        "reproduced_in_new_project": reproduced,
        "questions": [
            hashlib.sha256(norm(r["question"]).encode()).hexdigest()[:16]
            for k in ("answerable", "absent", "trap")
            for r in data[k]
        ],
    }


READER_PLANS = ("후보(v4 권장, 추출형)", "후보 + Reader Gate(제품 설정)")
READER_COUNTS = ("key_fact", "answered", "answer_is_verbatim_from_citation", "citation_valid", "unsupported")


def load_new_questions(path: Path, docs: int, cases: int, unanswerable: int) -> dict[str, Any]:
    """문턱을 고를 때도, 벤치마크로 확인할 때도 쓰지 않은 질문. 번호는 재기 전에 커밋한 목록과 같아야 한다."""
    used = [load_qa(path, 400, 300, 100), load_qa(path, 400, 300, 150, TUNE_SEED)]
    skip = frozenset(norm(r["question"]) for d in used for k in ("answerable", "absent", "trap") for r in d[k])
    return load_qa(path, docs, cases, unanswerable, NEW_SEED, skip)


def question_ids(data: dict[str, Any]) -> dict[str, list[str]]:
    return {k: [r["id"] for r in data[k]] for k in ("answerable", "absent", "trap")}


def track_reader(a: argparse.Namespace) -> dict[str, Any]:
    """Reader Gate 설정 하나만 바꾼다. 검색과 추출형 설정은 두 구성이 같다."""
    if a.set == "new":
        data = load_new_questions(a.file, a.docs, a.cases, a.unanswerable)
        fixed = json.loads(NEW_QUESTIONS.read_text(encoding="utf-8"))["questions"][a.language]
        if question_ids(data) != fixed:
            raise SystemExit("미리 정해 둔 새 문항과 달라요")
    else:
        data = load_qa(a.file, a.docs, a.cases, a.unanswerable)
    at, of = (int(x) for x in a.shard.split("/"))
    for kind in ("answerable", "absent", "trap"):
        data[kind] = data[kind][at - 1 :: of]
    systems: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), data["texts"], a.language, a.models)
        for name, extra in zip(READER_PLANS, ({}, {"reader_gate": a.language}), strict=True):
            b.use(with_answer(hybrid(b.start, a.models is not None), min_overlap=0.5, **extra), name)
            systems[name] = measure_qa(b, data, a.cases, a.unanswerable, True)
    return {
        "language": a.language,
        "set": a.set,
        "shard": a.shard,
        "data": {**file_info(a.file), "documents": len(data["texts"])},
        "denominators": {k: len(data[k]) for k in ("answerable", "absent", "trap")},
        "models": installed(a.models),
        "systems": systems,
        "questions": [
            hashlib.sha256(norm(r["question"]).encode()).hexdigest()[:16]
            for k in ("answerable", "absent", "trap")
            for r in data[k]
        ],
    }


def reader_summary(a: argparse.Namespace) -> None:
    """나눠 잰 결과를 더한다. 조각이 빠지거나 커밋이 다르면 합치지 않는다."""
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(a.file.rglob("*.json"))]
    reports = [r for r in reports if r.get("track") == "reader"]
    if len({(r["commit"], r["set"]) for r in reports}) != 1:
        raise SystemExit("커밋과 문항 묶음이 하나인 결과가 필요해요")
    out: dict[str, Any] = {"commit": reports[0]["commit"], "set": reports[0]["set"], "languages": {}}
    for language in sorted({r["language"] for r in reports}):
        parts = [r for r in reports if r["language"] == language]
        want = int(parts[0]["shard"].split("/")[1])
        if {r["shard"] for r in parts} != {f"{i}/{want}" for i in range(1, want + 1)}:
            raise SystemExit(f"{language} 조각이 빠졌어요: {sorted(r['shard'] for r in parts)}")
        systems = {}
        for name in READER_PLANS:
            rows = [r["systems"][name] for r in parts]
            merged = {k: ratio(sum(x[k]["hit"] for x in rows), sum(x[k]["total"] for x in rows)) for k in READER_COUNTS}
            merged["unsupported_by_kind"] = {
                kind: ratio(
                    sum(x["unsupported_by_kind"][kind]["hit"] for x in rows),
                    sum(x["unsupported_by_kind"][kind]["total"] for x in rows),
                )
                for kind in rows[0]["unsupported_by_kind"]
            }
            merged["errors"] = dict(sum((Counter(x["errors"]) for x in rows), Counter()))
            merged["latency_ms_worst_shard"] = {
                k: max((x["latency_ms"][k] for x in rows if x["latency_ms"][k] is not None), default=None)
                for k in ("p50", "p95")
            }
            systems[name] = merged
        out["languages"][language] = systems
    out["external_connections_tried"] = sum(r["external_connections_tried"] for r in reports)
    out["paid_api_calls"] = sum(r["paid_api_calls"] for r in reports)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 언어가 다른 질문


def track_cross(a: argparse.Namespace) -> dict[str, Any]:
    import studio_language_retrieval as belebele

    code = {"ko": "kor_Hang", "en": "eng_Latn"}
    ask, read = a.pair.split("-")
    data = belebele.load_belebele(a.file, code[ask], code[read])
    ids = sorted(data["docs"])
    cases = order(data["cases"], lambda c: c["id"])[: a.cases]
    systems = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), [data["docs"][i] for i in ids], read, a.models)
        plans = {"기준(기본 추천)": b.start, "후보 E5": hybrid(b.start, True)}
        plans["후보 BGE-M3"] = hybrid(b.start, True, BGE)
        plans["후보 BGE-M3 + 재순위"] = optimize_plan.with_cross(plans["후보 BGE-M3"], 10, RERANK)
        for name, spec in plans.items():
            build = b.use(spec, name)
            ranks, ms, misses = [], [], []
            for c in cases:
                run = b.ask(c["question"], "retrieve")
                names = b.ranked(run)
                gold = f"c{ids.index(c['gold']):04d}.txt"
                ranks.append([names.index(gold) + 1] if gold in names else [])
                ms.append(run.get("latency_ms") or 0.0)
                if not ranks[-1] or ranks[-1][0] > 5:
                    misses.append(c["id"])
            systems[name] = {
                "index_seconds": build,
                **ranking_scores(ranks, [1] * len(ranks)),
                "errors": dict(b.errors),
                "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
                "failures": {"search": {"count": len(misses), "ids": misses[:20]}},
            }
    return {
        "pair": a.pair,
        "data": {"files": [file_info(a.file / f"{code[x]}.jsonl") for x in (ask, read)], "documents": len(ids)},
        "denominators": {"cases": len(cases)},
        "models": installed(a.models),
        "systems": systems,
        "questions": [hashlib.sha256(norm(c["question"]).encode()).hexdigest()[:16] for c in cases],
    }


# ---------------------------------------------------------------- 대화


def track_conversation(a: argparse.Namespace) -> dict[str, Any]:
    pool: dict[str, str] = {}
    same: dict[str, str] = {}  # 글이 같은 조각은 Studio가 하나로 합친다
    for x in json.loads((a.file / "conversations.json").read_text(encoding="utf-8")):
        for m in x["messages"]:
            for c in m.get("contexts") or []:
                pool[c["document_id"]] = c["text"]
                same.setdefault(c["text"], c["document_id"])
    cases = []
    for domain in ("clapnq", "cloud", "fiqa", "govt"):
        gold: dict[str, list[str]] = {}
        for line in (a.file / f"{domain}_qrels.tsv").read_text(encoding="utf-8").splitlines()[1:]:
            q, d, score = line.split("\t")
            if int(score) > 0:
                gold.setdefault(q, []).append(d)

        def texts(kind: str, domain: str = domain) -> dict[str, list[str]]:
            rows = map(json.loads, (a.file / f"{domain}_{kind}.jsonl").read_text(encoding="utf-8").splitlines())
            return {r["_id"]: [t.strip() for t in r["text"].split("|user|:") if t.strip()] for r in rows}

        turns, last, rewrite = texts("questions"), texts("lastturn"), texts("rewrite")
        for q, docs in gold.items():
            if len(turns.get(q, [])) > 1 and q in last and q in rewrite and all(d in pool for d in docs):
                cases.append(
                    {"id": q, "domain": domain, "turns": turns[q], "last": last[q][0], "rewrite": rewrite[q][0]}
                    | {"gold": list(dict.fromkeys(same[pool[d]] for d in docs))}
                )
    eligible = len(cases)
    cases = order(cases, lambda c: c["id"])[: a.cases]
    keep = dict.fromkeys(d for c in cases for d in c["gold"])
    for d in order(list(same.values()), str):
        if len(keep) >= a.docs:
            break
        keep[d] = None
    ids = {d: f"c{i:04d}.txt" for i, d in enumerate(keep)}
    systems = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), [pool[d] for d in keep], "en", a.models)
        search = hybrid(b.start, a.models is not None)
        context = copy.deepcopy(search)
        context["nodes"].append({"id": "ctx", "type": "query.context", "params": {"max_turns": 2}})
        context["edges"] = [["ctx" if x == "q" else x, y] for x, y in context["edges"]] + [["q", "ctx"]]
        context["lanes"]["online"].append("ctx")
        for name, spec, key in (
            ("기준(마지막 질문만)", search, "last"),
            ("후보(앞선 질문 2개 함께)", context, "last"),
            ("참고(사람이 고쳐 쓴 질문)", search, "rewrite"),
        ):
            b.use(spec, name)
            ranks, ms = [], []
            for c in cases:
                history = c["turns"][:-1] if spec is context else None
                run = b.ask(c[key], "retrieve", history)
                names = b.ranked(run)
                ranks.append([names.index(ids[d]) + 1 for d in c["gold"] if ids[d] in names])
                ms.append(run.get("latency_ms") or 0.0)
            systems[name] = {
                **ranking_scores(ranks, [len(c["gold"]) for c in cases]),
                "errors": dict(b.errors),
                "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
            }
        used = sum(bool(reasoning.rewrite(c["last"], c["turns"][:-1], 2)[1]["selected"]) for c in cases)
        systems["후보(앞선 질문 2개 함께)"]["questions_where_history_was_used"] = ratio(used, len(cases))
    return {
        "data": {"files": [file_info(p) for p in sorted(a.file.glob("*"))], "documents": len(keep)},
        "denominators": {"cases": len(cases), "eligible": eligible, "domains": Counter(c["domain"] for c in cases)},
        "note": "전체 말뭉치(36만 조각)가 아니라 대화에 나온 조각에서 뽑은 문서만 검색한다. 공식 점수와 견줄 수 없다.",
        "models": installed(a.models),
        "systems": systems,
        "questions": [hashlib.sha256(norm(" ".join(c["turns"])).encode()).hexdigest()[:16] for c in cases],
    }


# ---------------------------------------------------------------- 표


def number(text: str) -> Decimal | None:
    """$ 1,452.4 · (32) · -32 ( 32 ) · 12.5% 처럼 적힌 칸의 수. 글이 섞이면 None."""
    t = re.sub(r"[$€£,\s]", "", text)
    if m := re.fullmatch(r"-(\d+(?:\.\d+)?)%?\(\1%?\)", t):
        return -Decimal(m[1])
    if m := re.fullmatch(r"\((\d+(?:\.\d+)?)%?\)%?", t):
        return -Decimal(m[1])
    return Decimal(t.rstrip("%")) if re.fullmatch(r"-?\d+(?:\.\d+)?%?", t) else None


def finqa_formula(program: str, table: list[list[str]]) -> str | None:
    """subtract(5829, 5735), divide(#0, 5735) → 사칙연산 식. 표 전체 연산은 행 이름으로 식을 푼다."""
    done: list[str] = []
    for name, args in re.findall(r"(\w+)\(([^()]*(?:\([^()]*\)[^()]*)*)\)", program):
        if name.startswith("table_"):
            label = args.rsplit(",", 1)[0].strip()
            row = next((r for r in table[1:] if norm(r[0]) == norm(label)), None)
            values = [v for v in (number(x) for x in (row or [""])[1:]) if v is not None]
            if not values:
                return None
            joined = [f"({v})" for v in values]
            if name in ("table_sum", "table_average"):
                total = "+".join(joined)
                done.append(f"({total})" if name == "table_sum" else f"(({total})/{len(values)})")
            else:
                done.append(f"({max(values) if name == 'table_max' else min(values)})")
            continue
        sign = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/"}.get(name)
        parts = []
        for x in (y.strip() for y in args.split(",")):
            if x.startswith("#"):
                parts.append(done[int(x[1:])])
            elif x.startswith("const_"):
                parts.append(f"({x[6:].replace('m1', '-1')})")
            else:
                v = number(x)
                if v is None:
                    return None
                parts.append(f"({v / 100 if x.endswith('%') else v})")
        if sign is None or len(parts) != 2:
            return None
        done.append(f"({parts[0]}{sign}{parts[1]})")
    return done[-1] if done else None


def tatqa_formula(derivation: str) -> str | None:
    t = re.sub(r"[$€£,\s]", "", derivation).replace("×", "*").replace("÷", "/").replace("–", "-").replace("[", "(")
    t = t.replace("]", ")").replace("%", "")
    if not re.fullmatch(r"[\d.+\-*/()]+", t) or not re.search(r"\d", t):
        return None
    return re.sub(r"\d+(?:\.\d+)?", lambda m: f"({m[0]})", t)


def exact(formula: str) -> Fraction | None:
    """식의 참값. 분수로 계산해 반올림이 끼어들지 않는다."""
    try:
        return eval(re.sub(r"\d+(?:\.\d+)?", lambda m: f"F('{m[0]}')", formula), {"__builtins__": {}, "F": Fraction})  # noqa: S307 — 숫자와 사칙연산만 남긴 식
    except (SyntaxError, ZeroDivisionError, TypeError):
        return None


def to_sql(formula: str, table: list[list[str]]) -> tuple[str, int]:
    """식의 수를 표에 있는 칸으로 바꾼다. 표에 없는 수(본문·상수)는 그대로 둔다."""
    cells: dict[Decimal, tuple[int, int, int]] = {}
    for r, row in enumerate(table, 1):
        for c, text in enumerate(row, 1):
            v = number(text)
            if v is not None:
                cells.setdefault(v, (r, c, 1))
                cells.setdefault(-v, (r, c, -1))
    used = 0

    def swap(m: re.Match[str]) -> str:
        nonlocal used
        v = Decimal(m[1])
        if v not in cells:
            return f"CAST({v} AS DOUBLE)"
        r, c, sign = cells[v]
        used += 1
        return f'({"-" if sign < 0 else ""}SUM(CASE WHEN "행" = {r} AND "열" = {c} THEN "값" END))'

    sql = re.sub(r"\((-?\d+(?:\.\d+)?)\)", swap, formula)
    return f'SELECT {sql} AS "답" FROM t', used


def workbook(rows: list[list[Any]], sheet: str) -> bytes:
    import openpyxl

    book = openpyxl.Workbook()
    page = book.active
    assert page is not None
    page.title = sheet
    for row in rows:
        page.append(row)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def load_tables(folder: Path, tat: int, fin: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows = []
    skipped: Counter[str] = Counter()
    for d in json.loads((folder / "tatqa_dev.json").read_text(encoding="utf-8")):
        for q in d["questions"]:
            answers = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
            rows.append(
                {
                    "set": "TAT-QA",
                    "id": q["uid"],
                    "doc": d["table"]["uid"],
                    "table": d["table"]["table"],
                    "text": "\n\n".join(p["text"] for p in d["paragraphs"]),
                    "question": q["question"],
                    "type": q["answer_type"],
                    "answers": [str(x) for x in answers],
                    "percent": q["scale"] == "percent",
                    "formula": tatqa_formula(q["derivation"]) if q["answer_type"] == "arithmetic" else None,
                }
            )
    for d in json.loads((folder / "finqa_test.json").read_text(encoding="utf-8")):
        answer = d["qa"]["exe_ans"]
        rows.append(
            {
                "set": "FinQA",
                "id": d["id"],
                "doc": d["filename"],
                "table": d["table_ori"],
                "text": "\n\n".join([" ".join(d["pre_text"]), " ".join(d["post_text"])]),
                "question": d["qa"]["question"],
                "type": "arithmetic" if not isinstance(answer, str) else "yes_no",
                "answers": [str(answer)],
                "percent": False,
                "formula": finqa_formula(d["qa"]["program"], d["table_ori"]),
            }
        )
    picked = []
    for name, count in (("TAT-QA", tat), ("FinQA", fin)):
        seen: dict[str, dict[str, Any]] = {}
        for r in order([r for r in rows if r["set"] == name], lambda r: r["id"]):
            seen.setdefault(norm(r["question"]), r)
        picked += list(seen.values())[:count]
    for r in picked:
        if r["type"] == "arithmetic" and r["formula"] is None:
            skipped[r["set"]] += 1
    return picked, dict(skipped)


def says(answer: str, gold: list[str], percent: bool) -> bool:
    """답 안에 정답이 모두 있는지. 수는 표기(쉼표·$)와 부호를 떼고 소수 둘째 자리까지 같으면 맞다.

    1보다 작은 수는 차이가 5% 안이어야 한다(0.004의 답으로 0은 틀리다).
    """
    numbers = [number(x) for x in re.findall(r"-?\(?[$€£]?\s?\d[\d,]*(?:\.\d+)?%?\)?", answer)]
    for g in gold:
        v = number(g)
        if v is None:
            if not has_words(answer, g):
                return False
            continue
        wants = {abs(v), abs(v * 100)} if percent or abs(v) < 1 else {abs(v)}
        if not any(
            x is not None and any(abs(abs(x) - w) <= min(Decimal("0.0051"), w * Decimal("0.05")) for w in wants)
            for x in numbers
        ):
            return False
    return bool(gold)


def track_table(a: argparse.Namespace) -> dict[str, Any]:
    cases, unreadable = load_tables(a.file, a.cases * 3 // 5, a.cases - a.cases * 3 // 5)
    docs = {d: i for i, d in enumerate(dict.fromkeys(c["doc"] for c in cases))}
    source = {c["doc"]: c for c in cases}
    first: dict[str, int] = {}  # 본문이 같은 문서는 Studio가 하나로 합친다
    for d, i in docs.items():
        first.setdefault(source[d]["text"], i)
    systems: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), [source[d]["text"] for d in docs], "en", a.models)
        files = []
        for d, i in docs.items():
            body = [[v if (v := number(x)) is not None else x for x in row] for row in source[d]["table"]]
            files.append(("files", (f"t{i:04d}.xlsx", workbook(body, "표"))))
        for i in range(0, len(files), 20):
            b.client.post(f"{b.base}/sources", files=files[i : i + 20]).raise_for_status()
        b.drain()
        parsed = Counter(d["status"] for d in b.get(f"{b.base}/sources"))
        snapshot = b.post(f"{b.base}/snapshots", {})
        b.drain()
        b.start = copy.deepcopy(b.start)
        next(n for n in b.start["nodes"] if n["type"] == "source.snapshot")["params"]["snapshot_id"] = ""
        b.names = {d["id"]: d["name"] for d in b.get(f"{b.base}/sources")}
        for name, spec in (
            ("기준(기본 추천, 추출형)", with_answer(b.start)),
            ("후보(v4 권장, 추출형)", with_answer(hybrid(b.start, a.models is not None), min_overlap=0.5)),
        ):
            b.use(spec, name)
            with b.app.state.db.session() as s:
                b.chunks = {c.id: c for c in s.scalars(select(Chunk)) if not s.expunge(c)}
            found, ms = 0, []
            facts: dict[str, list[int]] = {}
            for c in cases:
                run = b.ask(c["question"])
                i = docs[c["doc"]]
                found += bool({f"c{first[c['text']]:04d}.txt", f"t{i:04d}.xlsx"} & set(b.ranked(run)[:5]))
                ms.append(run.get("latency_ms") or 0.0)
                right = run.get("answer_status") == "answered" and says(run["answer"], c["answers"], c["percent"])
                facts.setdefault(c["type"], []).append(int(right))
            every = [x for v in facts.values() for x in v]
            systems[name] = {
                "right_document_in_top5": ratio(found, len(cases)),
                "key_fact": ratio(sum(every), len(every)),
                "errors": dict(b.errors),
                "key_fact_by_type": {k: ratio(sum(v), len(v)) for k, v in sorted(facts.items())},
                "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
            }
        systems["계산 엔진(정답 계산식을 줌)"] = calculate(b, cases)
        del snapshot
    return {
        "data": {
            "files": [file_info(a.file / f) for f in ("tatqa_dev.json", "finqa_test.json")],
            "documents": len(docs),
            "parse_status": dict(parsed),
        },
        "denominators": {
            "cases": len(cases),
            "by_set": Counter(c["set"] for c in cases),
            "by_type": Counter(c["type"] for c in cases),
            "formula_not_readable": unreadable,
        },
        "models": installed(a.models),
        "systems": systems,
        "questions": [hashlib.sha256(norm(c["question"]).encode()).hexdigest()[:16] for c in cases],
    }


def calculate(b: Lab, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """정답 자료의 계산식을 SQL로 바꿔 Studio의 표 계산에 맡긴다. 질문을 식으로 바꾸는 능력은 재지 않는다."""
    pid = b.post("/api/v1/projects", {"name": "표 계산", "language": "en"})["id"]
    todo = [c for c in cases if c["formula"] and exact(c["formula"]) is not None]
    tables = {c["doc"]: c["table"] for c in todo}  # 같은 표를 쓰는 문항이 여럿일 수 있다
    names = {d: f"f{i:04d}.xlsx" for i, d in enumerate(tables)}
    files = []
    for d, table in tables.items():
        cells: list[list[Any]] = [["행", "열", "값", "원래 글"]]
        for r, row in enumerate(table, 1):
            cells += [[r, k, number(x), x] for k, x in enumerate(row, 1) if number(x) is not None]
        files.append(("files", (names[d], workbook(cells, "펼친 표"))))
    for i in range(0, len(files), 20):
        b.client.post(f"/api/v1/projects/{pid}/sources", files=files[i : i + 20]).raise_for_status()
    b.drain()
    found = {d["name"]: d for d in b.get(f"/api/v1/projects/{pid}/sources")}
    count: Counter[str] = Counter()
    ms, wrong, refused = [], [], []
    for c in todo:
        d = found[names[c["doc"]]]
        sql, used = to_sql(c["formula"], c["table"])
        if not used:
            count["no_cell"] += 1
            continue
        path = f"/api/v1/projects/{pid}/sources/{d['id']}/revisions/{d['current_revision']['id']}/xlsx-table:sql"
        t0 = time.perf_counter()
        r = b.client.post(path, json={"sheets": [{"sheet": "펼친 표", "alias": "t"}], "sql": sql})
        ms.append((time.perf_counter() - t0) * 1000)
        count["asked"] += 1
        if not r.is_success:
            refused.append([c["id"], r.json()["error"]["message"][:120]])
            continue
        got, want = float(r.json()["data"]["rows"][0][0]), float(exact(c["formula"]) or 0)
        same = math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-9)
        count["engine_exact"] += same
        gold = number(c["answers"][0])
        near = gold is not None and any(abs(got * k - float(gold)) <= 0.0051 for k in (1, 100))
        count["matches_gold"] += near
        if not (same and near):
            wrong.append(c["id"])
    return {
        "measures": "표 계산 엔진의 산술만. 정답 계산식을 넣으므로 질문 이해는 재지 않음",
        "same_as_exact_arithmetic": ratio(count["engine_exact"], count["asked"]),
        "matches_dataset_answer": ratio(count["matches_gold"], count["asked"]),
        "no_table_cell_in_formula": count["no_cell"],
        "refused": refused,
        "different": wrong,
        "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
    }


# ---------------------------------------------------------------- 차트


def chart_cases(folder: Path, count: int, shard: str) -> list[dict[str, Any]]:
    rows = json.loads((folder / "test_human.json").read_text(encoding="utf-8"))
    seen: dict[str, dict[str, Any]] = {}
    for r in order(rows, lambda r: f"{r['imgname']}:{r['query']}"):
        seen.setdefault(r["imgname"], r)  # 그림 하나에 질문 하나
    part, parts = (int(x) for x in shard.split("/"))
    return list(seen.values())[:count][part - 1 :: parts]


def track_image(a: argparse.Namespace) -> dict[str, Any]:
    cases = chart_cases(a.file, a.cases, a.shard)
    count: Counter[str] = Counter()
    ms, wrong = [], []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = Lab(Path(tmp), ["시험용 빈 자료입니다. 그림 질문만 확인합니다."], "en")
        for r in cases:
            files = [("files", (r["imgname"], (a.file / "png" / r["imgname"]).read_bytes()))]
            doc = b.client.post(f"{b.base}/sources", files=files)
            doc.raise_for_status()
        b.drain()
        found = {d["name"]: d for d in b.get(f"{b.base}/sources")}
        for r in cases:
            d = found[r["imgname"]]
            t0 = time.perf_counter()
            path = f"{b.base}/sources/{d['id']}/revisions/{d['current_revision']['id']}/image:question"
            out = b.client.post(path, json={"question": r["query"], "confirm_local": True})
            ms.append((time.perf_counter() - t0) * 1000)
            count["cases"] += 1
            if not out.is_success:
                count[f"error {out.json()['error']['code']}"] += 1
                wrong.append(f"{r['imgname']}:error")
                continue
            said = out.json()["data"]["answer"] or ""
            count["declined"] += not said or "근거 부족" in said
            strict, loose = chart_match(said, str(r["label"]))
            count["strict"] += strict
            count["loose"] += loose
            if not loose:
                wrong.append(r["imgname"])
    errors = {k: v for k, v in count.items() if k.startswith("error")}
    return {
        "data": {
            **file_info(a.file / "test_human.json"),
            "images": len(cases),
            "images_sha256": hashlib.sha256(
                b"".join(hashlib.sha256((a.file / "png" / r["imgname"]).read_bytes()).digest() for r in cases)
            ).hexdigest(),
            "shard": a.shard,
        },
        "denominators": {"cases": count["cases"]},
        "models": ollama_models(["qwen2.5vl:3b"]),
        "systems": {
            "qwen2.5vl:3b": {
                "whole_answer_within_5_percent": ratio(count["strict"], count["cases"]),
                "answer_contains_gold_within_5_percent": ratio(count["loose"], count["cases"]),
                "declined": count["declined"],
                "errors": errors,
                "latency_ms": {"p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)},
                "failures": wrong[:40],
            }
        },
        "questions": [hashlib.sha256(norm(r["imgname"] + r["query"]).encode()).hexdigest()[:16] for r in cases],
    }


def item_match(said: str, gold: str) -> bool:
    """목록 안의 한 항목. 연도는 5% 안이면 거의 다 맞으므로 똑같아야 한다."""
    if re.fullmatch(r"(1[89]|20)\d\d", gold):
        return gold in re.findall(r"\d+", said)
    v = number(gold)
    return chart_match(said, gold)[0] if v is not None else words(said) == words(gold)


def all_paired(items: list[str], parts: list[str]) -> bool:
    """정답 항목마다 서로 다른 답 조각이 하나씩 있는지."""
    if not items:
        return True
    return any(
        item_match(x, items[0]) and all_paired(items[1:], parts[:i] + parts[i + 1 :]) for i, x in enumerate(parts)
    )


def chart_match(said: str, gold: str) -> tuple[bool, bool]:
    """ChartQA의 느슨한 정답: 수는 5% 안, 글은 같아야 한다. 앞은 답 전체, 뒤는 답 안에 들어 있는지."""
    if re.fullmatch(r"\[.*\]", gold.strip()):  # 답이 여러 개인 문항: 빠짐없이 있어야 한다
        items = [x.strip() for x in gold.strip()[1:-1].split(",")]
        parts = [x for x in re.split(r",\s*|\s+and\s+", said.strip(" []."), flags=re.I) if x]
        rest = [x for x in parts if any(item_match(x, g) for g in items)]
        found = all_paired(items, rest)
        return found and len(parts) == len(items), found
    v = number(gold)
    if v is None:
        same = words(said) == words(gold)
        if gold.strip().casefold() in ("yes", "no"):
            return same, words(said)[:1] == words(gold)
        return same, has_words(said, gold)

    def close(x: Decimal | None) -> bool:
        return x is not None and abs(x - v) <= abs(v) * Decimal("0.05")

    parts = [number(x) for x in re.findall(r"-?\d[\d,]*(?:\.\d+)?%?", said)]
    return close(number(said.strip().rstrip("."))), any(close(x) for x in parts)


# ---------------------------------------------------------------- 자동 개선

# 재기 전에 정한 실패 10가지. 결과를 보고 바꾸지 않는다.
FAILURES: dict[str, dict[str, Any]] = {
    "ko-작은-조각": {"language": "ko", "chunk": {"max_chars": 120, "overlap_chars": 0}},
    "en-작은-조각": {"language": "en", "chunk": {"max_chars": 160, "overlap_chars": 0}},
    "en-글자-토크나이저": {"language": "en", "set": {"index.bm25": {"tokenizer": "char_bigram"}}},
    "ko-나쁜-BM25-값": {"language": "ko", "set": {"index.bm25": {"k1": 3.0, "b": 1.0}}},
    "en-나쁜-BM25-값": {"language": "en", "set": {"index.bm25": {"k1": 3.0, "b": 1.0}}},
    "en-근거-없이-답함": {"language": "en", "answer": {"min_overlap": 0.1}, "traps": True},
    "ko-답이-너무-김": {"language": "ko", "answer": {"max_sentences": 10}},
    "en-답이-너무-김": {"language": "en", "answer": {"max_sentences": 10}},
    "ko-질문-en-자료": {"pair": ("ko", "en")},
    "en-질문-ko-자료": {"pair": ("en", "ko")},
}


def track_improve(a: argparse.Namespace) -> dict[str, Any]:
    """성공 = 최종 시험을 통과해 추천됐고, 따로 남겨 둔 문항에서도 평균이 오르고 95% 구간의 아래쪽이 0보다 큰 것."""
    results = {}
    for name in a.only.split(",") if a.only else FAILURES:
        plan = FAILURES[name]
        t0 = time.perf_counter()
        sizes = {"dev": a.dev, "test": a.test, "holdout": a.test}
        if "pair" in plan:
            if a.models is None:
                results[name] = {"status": "BLOCKED", "reason": "의미 검색 모델이 없음"}
                continue
            texts, sets, language = cross_sets(a, plan["pair"], sizes)
        else:
            language = plan["language"]
            file = a.file / f"{language}.json"
            texts, sets = base.load(file, a.docs, sizes, f"{SEED}:{name}")
            first = {t: i for i, t in reversed(list(enumerate(texts)))}
            for r in (r for rows in sets.values() for r in rows):
                r["context"] = first[texts[r["context"]]]  # 같은 문단이 두 번 있으면 앞의 것이 남는다
        traps = opt.load_traps(a.file / "en.json", a.test, f"{SEED}:{name}") if plan.get("traps") else []
        mode = "answer" if "answer" in plan else "retrieve"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            b = opt.Bench(Path(tmp), texts, language, False)
            if a.models:
                pipelines.configure_models(a.models)
            spec = copy.deepcopy(b.get(f"{b.base}/pipelines/default/versions")[0]["spec"])
            if "chunk" in plan:
                b.post(f"{b.base}/snapshots", {"chunk_config": plan["chunk"]})
                b.drain()
                newest = b.get(f"{b.base}/snapshots")[0]["id"]
                next(n for n in spec["nodes"] if n["type"] == "source.snapshot")["params"]["snapshot_id"] = newest
            for n in spec["nodes"]:
                n["params"].update(plan.get("set", {}).get(n["type"], {}))
            if mode == "answer":
                spec = with_answer(spec, **plan["answer"])
            b.baseline = b.version(spec, "실패 구성")
            b.post(f"{b.base}/pipelines/default/versions/{b.baseline}:activate", {})
            share = {n: traps[i::3] for i, n in enumerate(sizes)}
            ids = {n: b.dataset(n, "test" if n == "test" else "dev", sets[n], share[n]) for n in sizes}
            r = opt.optimize(b, ids["dev"], ids["test"], argparse.Namespace(k=5), mode, True)
            before = b.measure(ids["holdout"], b.baseline, 5, mode)
            best = r["recommended_version_id"]
            passed, check = bool(best and (r["review"] or {}).get("passed")), None
            if best:
                after = b.measure(ids["holdout"], best, 5, mode)
                check = opt.paired(before, after)
            results[name] = {
                "status": "성공" if passed and check and check["ci95"][0] > 0 else "실패",
                "final_test_passed": passed,
                "mode": mode,
                "recommended": bool(best),
                "reason": r["reason"],
                "why_not": (r["review"] or {}).get("reasons"),
                "changed": [
                    f"{x['stage']}: {c['label']}"
                    for x in r["rounds"]
                    for c in x["candidates"]
                    if c["outcome"] == "improved"
                ],
                "final_test": (r["review"] or {}).get("paired"),
                "holdout": check,
                "holdout_before": {m: v["value"] for m, v in before["metrics"].items()},
                "evaluations": r["used_evaluations"],
                "seconds": round(time.perf_counter() - t0, 1),
            }
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)
    done = [x for x in results.values() if x["status"] != "BLOCKED"]
    return {
        "models": installed(a.models),
        "denominators": {"failures": len(results), "measured": len(done)},
        "systems": {"자동 최적화": {"success": ratio(sum(x["status"] == "성공" for x in done), len(done))}},
        "cases": results,
        "questions": [],
    }


def cross_sets(a: argparse.Namespace, pair: tuple[str, str], sizes: dict[str, int]) -> tuple[list[str], Any, str]:
    import studio_language_retrieval as belebele

    code = {"ko": "kor_Hang", "en": "eng_Latn"}
    data = belebele.load_belebele(a.file / "belebele", code[pair[0]], code[pair[1]])
    ids = {d: i for i, d in enumerate(sorted(data["docs"]))}
    cases = iter(order(data["cases"], lambda c: "improve:" + c["id"]))
    sets = {
        name: [
            {"id": c["id"], "question": c["question"], "context": ids[c["gold"]], "answer": ""}
            for c in (next(cases) for _ in range(n))
        ]
        for name, n in sizes.items()
    }
    return [data["docs"][d] for d in ids], sets, pair[1]


# ---------------------------------------------------------------- 자료 받기


def fetch(a: argparse.Namespace) -> None:
    """benchmarks/public-data-v1.json에 적은 공개 자료를 받고 해시를 확인한다. --only로 고른다(쉼표)."""
    import httpx

    sets = json.loads(a.file.read_text(encoding="utf-8"))["sets"]
    with httpx.Client(follow_redirects=True, timeout=120, transport=httpx.HTTPTransport(retries=3)) as web:

        def get(url: str) -> bytes:
            for wait in (0, 5, 20):
                time.sleep(wait)
                r = web.get(url)
                if r.is_success:
                    return r.content
            raise SystemExit(f"받지 못했어요({r.status_code}): {url}")

        for name in a.only.split(",") if a.only else sets:
            folder = a.out / name
            folder.mkdir(parents=True, exist_ok=True)
            for file, info in sets[name]["files"].items():
                raw = get(info["url"])
                if hashlib.sha256(raw).hexdigest() != info["sha256"]:
                    raise SystemExit(f"자료가 달라졌어요: {name}/{file}")
                (folder / file).write_bytes(raw)
            if "images" in sets[name]:
                (folder / "png").mkdir(exist_ok=True)
                for image in chart_cases(folder, a.cases, a.shard):
                    (folder / "png" / image["imgname"]).write_bytes(get(sets[name]["images"] + image["imgname"]))
            print(name, "받음")


# ---------------------------------------------------------------- 모으기


PARTS = {
    "qa": ("ko", "en"),
    "cross": ("ko-en", "en-ko"),
    "conversation": ("",),
    "table": ("",),
    "image": ("1/4", "2/4", "3/4", "4/4"),
}
QA_SYSTEMS = 4  # 기준, 후보, 로컬 LLM 2개


def judge(v: dict[str, Any], key: str) -> str:
    """재지 못한 문항이 어느 쪽이든 판정이 같을 때만 PASS나 FAIL. 갈리면 BLOCKED."""
    gap, wrong = v.get("not_measured", 0), v.get("errors_counted_wrong", 0)
    if not v["total"]:
        return "BLOCKED"
    low, high = v["hit"] / (v["total"] + gap), (v["hit"] + gap + wrong) / (v["total"] + gap)
    if key == "unsupported":
        return "PASS" if high <= GOALS[key] else "FAIL" if low > GOALS[key] else "BLOCKED"
    return "PASS" if low >= GOALS[key] else "FAIL" if high < GOALS[key] else "BLOCKED"


def summary(a: argparse.Namespace) -> None:
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(a.file.rglob("*.json"))]
    reports = [r for r in reports if "track" in r and "systems" in r]
    if len({r["commit"] for r in reports}) > 1:
        raise SystemExit("커밋이 다른 결과는 합치지 않아요: " + ", ".join(sorted({r["commit"][:7] for r in reports})))
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for r in reports:
        if r["track"] == "improve":
            continue
        key = (r["track"], r.get("language") or r.get("pair") or r.get("data", {}).get("shard", ""))
        if key in found:
            raise SystemExit(f"같은 묶음의 결과가 둘이에요: {key}")
        found[key] = r
    names = [k for r in reports if r["track"] == "improve" for k in r["cases"]]
    if len(names) > len(set(names)):
        raise SystemExit("같은 실패를 고친 결과가 둘이에요")
    goals: list[list[Any]] = []
    for track, parts in PARTS.items():
        for name in parts:
            where, r = " ".join(x for x in (track, name) if x), found.get((track, name))
            if r is None:
                goals.append([where, "", "측정", None, None, "BLOCKED"])
                continue
            asked = sum(v for v in r["denominators"].values() if isinstance(v, int))
            broken = {k: s["errors"] for k, s in r["systems"].items() if s.get("errors")}
            if track != "qa" and (not r["systems"] or not asked or broken):  # qa의 오류는 목표마다 따로 판정한다
                goals.append([where, "", "측정", broken or None, None, "BLOCKED"])
            if track == "qa":
                for system, s in r["systems"].items():
                    goals += [
                        [where, system, k, s[k], GOALS[k], judge(s[k], k)]
                        for k in ("citation_valid", "key_fact", "unsupported")
                    ]
                if len(r["systems"]) < QA_SYSTEMS:
                    goals.append([where, "로컬 LLM 답변", "측정", None, None, "BLOCKED"])
            if track == "table":
                system = "후보(v4 권장, 추출형)"
                fact = r["systems"][system]["key_fact"]
                goals.append([where, system, "key_fact", fact, GOALS["key_fact"], judge(fact, "key_fact")])
    cases = {
        k: v for r in reports if r["track"] == "improve" for k, v in r["cases"].items() if v["status"] != "BLOCKED"
    }
    hit = ratio(sum(v["status"] == "성공" for v in cases.values()), len(cases))
    state = "BLOCKED" if len(cases) < len(FAILURES) else judge(hit, "improve")
    goals.append(["improve", "자동 최적화", "improve", hit, GOALS["improve"], state])
    hashes = Counter(q for r in reports for q in r["questions"])
    out = {
        "commit": reports[0]["commit"] if reports else None,
        "goals": goals,
        "declared_success": all(g[-1] == "PASS" for g in goals),
        "not_covered": "인용 위치와 근거 없는 답은 qa에서만 쟀다. 언어 교차·대화는 검색만, 차트는 답만 쟀다",
        "questions": {"total": sum(hashes.values()), "unique": len(hashes)},
        "external_connections_tried": sum(r["external_connections_tried"] for r in reports),
        "paid_api_calls": sum(r["paid_api_calls"] for r in reports),
        "tracks": [
            {k: r[k] for k in ("track", "command", "environment", "denominators", "seconds", "peak_rss_mib", "systems")}
            for r in reports
        ],
    }
    for g in goals:
        print(" | ".join(str(x) for x in g))
    for r in reports:
        for name, s in r["systems"].items():
            print(r["command"].split(maxsplit=1)[1], "|", name, "|", json.dumps(s, ensure_ascii=False)[:1500])
    print(
        "성공 선언",
        out["declared_success"],
        "· 문항",
        out["questions"],
        "· 외부 연결",
        out["external_connections_tried"],
    )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


TRACKS: dict[str, Callable[[argparse.Namespace], dict[str, Any]]] = {
    "qa": track_qa,
    "reader": track_reader,
    "cross": track_cross,
    "conversation": track_conversation,
    "table": track_table,
    "image": track_image,
    "improve": track_improve,
}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("track", choices=("fetch", *TRACKS, "summary", "reader-summary"))
    p.add_argument("--file", type=Path, required=True, help="자료 파일이나 폴더. summary는 결과 폴더")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--language", choices=("ko", "en"), default="ko")
    p.add_argument("--pair", choices=("ko-en", "en-ko", "ko-ko", "en-en"), default="ko-en", help="질문-자료 언어")
    p.add_argument("--docs", type=int, default=400)
    p.add_argument("--cases", type=int, default=300)
    p.add_argument("--unanswerable", type=int, default=100)
    p.add_argument("--dev", type=int, default=80)
    p.add_argument("--test", type=int, default=150)
    p.add_argument("--only", default="", help="improve에서 고를 실패 이름, fetch에서 고를 자료 이름(쉼표)")
    p.add_argument("--models", type=Path, help="설치한 로컬 임베딩·재순위 모델 폴더")
    p.add_argument("--llm", action="append", default=[], help="답하게 할 로컬 Ollama 모델")
    p.add_argument("--llm-cases", type=int, default=40)
    p.add_argument("--shard", default="1/1")
    p.add_argument("--set", choices=("bench", "new"), default="bench", help="reader에서 쓸 문항. new는 처음 쓰는 문항")
    p.add_argument("--repeat", action="store_true", help="새 프로젝트에서 다시 실행해 결과가 같은지 비교")
    a = p.parse_args()
    if a.track == "summary":
        summary(a)
        return
    if a.track == "reader-summary":
        reader_summary(a)
        return
    if a.track == "fetch":
        fetch(a)
        return
    random.seed(0)
    started = time.perf_counter()
    base.guard_network()
    write(a, TRACKS[a.track](a), started)


if __name__ == "__main__":
    main()
