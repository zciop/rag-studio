"""품질 보완(표 계산, 영어 Reader Gate, 자동 개선)의 전후를 같은 문항으로 잰다. 외부 추론 호출은 하지 않는다.

- set=bench: P2-01에서 쓴 문항. 보완하며 결과를 본 문항이라 참고로만 쓴다
- set=new: 개발에도 앞선 측정에도 쓰지 않은 문항. 번호의 해시를 재기 전에 커밋했다(benchmarks/quality-questions-v1.json)

목표는 studio_benchmark.GOALS 그대로다. 채점도 studio_benchmark와 같고, 계산한 표 답은 결과 값만 채점한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import studio_benchmark as sb

from rag_studio.application import pipelines

QUESTIONS = Path(__file__).resolve().parents[1] / "benchmarks" / "quality-questions-v1.json"
SEED = "quality-new-1"
# 자동 개선은 첫 새 문항의 결과를 보고 답변 단계를 한 번 더 돌게 고쳤다. 그 문항도 빼고 다시 뽑는다.
# 언어 교차 두 가지는 남은 문항이 모자라 첫 새 문항을 그대로 쓴다.
IMPROVE_SEED = "quality-new-2"
BENCH_TABLES = (60, 40)
NEW_TABLES = (120, 80)
IMPROVE_SIZES = {"dev": 80, "test": 150, "holdout": 150}


def digest(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(ids).encode()).hexdigest()


# ---------------------------------------------------------------- 새 문항


def new_reader_questions(path: Path) -> dict[str, Any]:
    """문턱을 고른 문항, P2-01 문항, 앞선 '새 문항'을 모두 뺀 영어 질문."""
    used = [sb.load_qa(path, 400, 300, 100), sb.load_qa(path, 400, 300, 150, sb.TUNE_SEED)]
    used.append(sb.load_new_questions(path, 400, 300, 100))
    skip = frozenset(sb.norm(r["question"]) for d in used for k in ("answerable", "absent", "trap") for r in d[k])
    return sb.load_qa(path, 400, 300, 100, SEED, skip)


def tables(folder: Path, name: str) -> list[dict[str, Any]]:
    bench, _ = sb.load_tables(folder, *BENCH_TABLES)
    if name == "bench":
        return bench
    every, _ = sb.load_tables(folder, 10**6, 10**6)
    seen_docs, seen = {r["doc"] for r in bench}, {sb.norm(r["question"]) for r in bench}
    fresh = [r for r in every if r["doc"] not in seen_docs and sb.norm(r["question"]) not in seen]
    return [
        *[r for r in fresh if r["set"] == "TAT-QA"][: NEW_TABLES[0]],
        *[r for r in fresh if r["set"] == "FinQA"][: NEW_TABLES[1]],
    ]


def fresh_file(path: Path, name: str, out: Path) -> Path:
    """P2-01과 첫 새 문항에서 이 실패에 쓴 질문을 뺀 자료 파일."""
    target = out / f"{name}-{path.name}"
    target.write_bytes(path.read_bytes())
    for seed in ("p2-01", SEED):
        _, sets = sb.base.load(target, 400, IMPROVE_SIZES, f"{seed}:{name}")
        seen = {r["question"] for rows in sets.values() for r in rows}
        body = json.loads(target.read_text(encoding="utf-8"))
        for article in body["data"]:
            for p in article["paragraphs"]:
                p["qas"] = [q for q in p["qas"] if q["question"] not in seen]
        target.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return target


def improve_sets(folder: Path, name: str, out: Path) -> tuple[list[str], dict[str, list[dict[str, Any]]], str]:
    plan = sb.FAILURES[name]
    if "pair" in plan:
        import studio_language_retrieval as belebele

        code = {"ko": "kor_Hang", "en": "eng_Latn"}
        got = belebele.load_belebele(folder / "belebele", code[plan["pair"][0]], code[plan["pair"][1]])
        ids = {d: i for i, d in enumerate(sorted(got["docs"]))}
        cases = sb.order(got["cases"], lambda c: "improve:" + c["id"])[sum(IMPROVE_SIZES.values()) :]
        sets, at = {}, 0
        for part, n in IMPROVE_SIZES.items():
            sets[part] = [
                {"id": c["id"], "question": c["question"], "context": ids[c["gold"]], "answer": ""}
                for c in cases[at : at + n]
            ]
            at += n
        return [got["docs"][d] for d in ids], sets, plan["pair"][1]
    file = fresh_file(folder / f"{plan['language']}.json", name, out)
    texts, sets = sb.base.load(file, 400, IMPROVE_SIZES, f"{IMPROVE_SEED}:{name}")
    return texts, sets, plan["language"]


def fixed_lists(a: argparse.Namespace) -> dict[str, Any]:
    """재기 전에 커밋할 문항 번호의 해시와 수."""
    reader = new_reader_questions(a.data / "qa" / "en.json")
    ids = [r["id"] for k in ("answerable", "absent", "trap") for r in reader[k]]
    rows = tables(a.data / "tables", "new")
    out: dict[str, Any] = {
        "seed": SEED,
        "improve_seed": IMPROVE_SEED,
        "goals": sb.GOALS,
        "reader_en": {"count": len(ids), "sha256": digest(ids)},
        "tables": {"count": len(rows), "sha256": digest([r["id"] for r in rows])},
        "improve": {},
    }
    with tempfile.TemporaryDirectory() as tmp:
        for name, plan in sb.FAILURES.items():
            if "pair" in plan and not (a.data / "qa" / "belebele").exists():
                continue
            _, sets, _ = improve_sets(a.data / "qa", name, Path(tmp))
            ids = [r["id"] for part in IMPROVE_SIZES for r in sets[part]]
            out["improve"][name] = {"count": len(ids), "sha256": digest(ids)}
    return out


def expect(kind: str, ids: list[str], name: str | None = None) -> None:
    fixed = json.loads(QUESTIONS.read_text(encoding="utf-8"))[kind]
    fixed = fixed.get(name) if name else fixed
    # 이 컴퓨터에서 받지 못한 자료(Belebele)의 문항은 고르는 규칙만 고정돼 있다.
    if fixed is not None and fixed != {"count": len(ids), "sha256": digest(ids)}:
        raise SystemExit(f"미리 정해 둔 문항과 달라요: {kind} {name or ''}")


# ---------------------------------------------------------------- 측정


def measure_reader(a: argparse.Namespace) -> dict[str, Any]:
    """게이트 끔, 예전 게이트(확인 모델 없음), 지금 게이트를 같은 문항으로 잰다."""
    path = a.data / "qa" / "en.json"
    data = new_reader_questions(path) if a.set == "new" else sb.load_qa(path, 400, 300, 100)
    if a.set == "new":
        expect("reader_en", [r["id"] for k in ("answerable", "absent", "trap") for r in data[k]])
    at, of = (int(x) for x in a.shard.split("/"))
    for kind in ("answerable", "absent", "trap"):
        data[kind] = data[kind][at - 1 :: of]
    current = pipelines.reader_factory

    def before(language: str) -> Any:
        reader = current(language)
        policy = replace(reader.policy, support_model=None, support_weight=0.0, support_offset=0.0)
        return replace(reader, policy=policy, support_runner=None)

    systems = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = sb.Lab(Path(tmp), data["texts"], "en", a.models)
        for name, extra, factory in (
            ("게이트 끔", {}, current),
            ("예전 게이트", {"reader_gate": "en"}, before),
            ("지금 게이트", {"reader_gate": "en"}, current),
        ):
            pipelines.reader_factory = factory
            b.use(sb.with_answer(sb.hybrid(b.start, True), min_overlap=0.5, **extra), name)
            systems[name] = sb.measure_qa(b, data, 300, 100, True)
        pipelines.reader_factory = current
    return {"systems": systems, "denominators": {k: len(data[k]) for k in ("answerable", "absent", "trap")}}


def measure_table(a: argparse.Namespace) -> dict[str, Any]:
    cases = tables(a.data / "tables", a.set)
    if a.set == "new":
        expect("tables", [r["id"] for r in cases])
    docs = {d: i for i, d in enumerate(dict.fromkeys(c["doc"] for c in cases))}
    source = {c["doc"]: c for c in cases}
    systems: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = sb.Lab(Path(tmp), [source[d]["text"] for d in docs], "en", a.models)
        files = []
        for d, i in docs.items():
            body = [[v if (v := sb.number(x)) is not None else x for x in row] for row in source[d]["table"]]
            files.append(("files", (f"t{i:04d}.xlsx", sb.workbook(body, "표"))))
        for i in range(0, len(files), 20):
            b.client.post(f"{b.base}/sources", files=files[i : i + 20]).raise_for_status()
        b.drain()
        b.post(f"{b.base}/snapshots", {})
        b.drain()
        start = json.loads(json.dumps(b.start))
        next(n for n in start["nodes"] if n["type"] == "source.snapshot")["params"]["snapshot_id"] = ""
        plans = {"기준": sb.with_answer(start), "기준 + 표 계산": sb.with_answer(start, tables=True)}
        if a.models:
            hybrid = sb.hybrid(start, True)
            plans["후보"] = sb.with_answer(hybrid, min_overlap=0.5)
            plans["후보 + 표 계산"] = sb.with_answer(hybrid, min_overlap=0.5, tables=True)
        for name, spec in plans.items():
            b.use(spec, name)
            count: Counter[str] = Counter()
            by_type: dict[str, list[int]] = {}
            ms = []
            for c in cases:
                r = b.client.post(f"{b.base}/query", json={"question": c["question"], "mode": "answer"})
                if not r.is_success:
                    count["errors"] += 1
                    by_type.setdefault(f"{c['set']} {c['type']}", []).append(0)
                    continue
                got = r.json()["data"]
                run, table = got["run"], got["generation"].get("table")
                ms.append(run.get("latency_ms") or 0.0)
                said = table["result"] if table else run.get("answer") or ""
                right = run.get("answer_status") == "answered" and sb.says(said, c["answers"], c["percent"])
                count["answered"] += run.get("answer_status") == "answered"
                if table:
                    count["calculated"] += 1
                    count["calculated_right"] += right
                    count["cells_unverified"] += got["quote_verification"]["quote_state"] != "calculated"
                by_type.setdefault(f"{c['set']} {c['type']}", []).append(int(right))
            every = [x for v in by_type.values() for x in v]
            systems[name] = {
                "key_fact": sb.ratio(sum(every), len(every)),
                "counts": dict(count),
                "by_type": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_type.items())},
                "latency_ms": {"p50": sb.percentile(ms, 0.5), "p95": sb.percentile(ms, 0.95)},
            }
            print(name, json.dumps(systems[name], ensure_ascii=False), flush=True)
    return {"systems": systems, "denominators": {"cases": len(cases), "documents": len(docs)}}


def measure_improve(a: argparse.Namespace) -> dict[str, Any]:
    """P2-01과 같은 실패, 같은 판정. new는 문항만 바꾼다."""
    b = argparse.Namespace(only=a.only, dev=80, test=150, docs=400, models=a.models, file=a.data / "qa")
    if a.set == "bench":
        return sb.track_improve(b)
    results: dict[str, Any] = {}
    load, cross, seed = sb.base.load, sb.cross_sets, sb.SEED
    with tempfile.TemporaryDirectory() as tmp:
        for name in a.only.split(",") if a.only else sb.FAILURES:
            ready = improve_sets(b.file, name, Path(tmp))
            expect("improve", [r["id"] for part in IMPROVE_SIZES for r in ready[1][part]], name)
            sb.base.load = lambda *_, ready=ready: ready[:2]
            sb.cross_sets = lambda *_, ready=ready: ready
            sb.SEED = IMPROVE_SEED  # 답 없는 질문(traps)의 표본 순서
            try:
                got = sb.track_improve(argparse.Namespace(**{**vars(b), "only": name}))
            finally:
                sb.base.load, sb.cross_sets, sb.SEED = load, cross, seed
            results |= got["cases"]
    return {"cases": results}


TRACKS: dict[str, Callable[[argparse.Namespace], dict[str, Any]]] = {
    "reader": measure_reader,
    "table": measure_table,
    "improve": measure_improve,
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("track", choices=("fix", *TRACKS))
    ap.add_argument("--data", type=Path, default=Path("data"))
    ap.add_argument("--set", choices=("bench", "new"), default="new")
    ap.add_argument("--models", type=Path)
    ap.add_argument("--shard", default="1/1")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    if a.track == "fix":
        QUESTIONS.write_text(json.dumps(fixed_lists(a), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(QUESTIONS.read_text(encoding="utf-8"))
        return
    if a.models:
        pipelines.configure_models(a.models)
    sb.random.seed(0)
    started = time.perf_counter()
    sb.base.guard_network()
    body = {"track": a.track, "set": a.set, "shard": a.shard, "goals": sb.GOALS, **TRACKS[a.track](a)}
    body["seconds"] = round(time.perf_counter() - started, 1)
    text = json.dumps(body, ensure_ascii=False, indent=1)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    print("RESULT " + json.dumps(body, ensure_ascii=False))


if __name__ == "__main__":
    main()
