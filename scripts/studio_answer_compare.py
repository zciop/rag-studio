"""세 코드의 답을 같은 문항으로 맞대어 비교한다. 정답·오답·보류·근거 없는 답·인용·근거 누락·지연을 따로 낸다. LOCAL만.

    digest   자료의 해시를 낸다. 재기 전에 적어 둔다
    collect  한 코드(--code)로 답변 단계를 실행한다. 단일 문서(SQuAD·KorQuAD)와 다중 문서(HotpotQA) 문항
    report   모은 답을 비교한다. 신뢰구간은 문서 묶음(글 제목) 단위로 다시 뽑은 95% 구간이다

HotpotQA의 근거 누락과 최종 정답은 다른 지표다. 근거를 넘겨도 답이 맞는다는 뜻은 아니다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
K = 5
GROUP = 40  # 다중 문서는 한 자료에 40문항씩
# 답 있는 문항, 답 없는 질문으로 쓸 구간(sha256 순서). dev는 규칙을 고치며 본 구간, final은 그때까지 보지 않은 구간
HOTPOT = {"dev": ((0, 800), (800, 1000)), "final": ((2600, 3400), (3400, 3800))}


def single(file: Path, used: list[Path], name: str) -> list[dict[str, Any]]:
    import studio_benchmark as sb
    import studio_design_check as check

    old = [r for f in used for r in json.loads(f.read_text(encoding="utf-8"))]
    book = check.public(file, f"p4-{name}", 400, 400, frozenset(sb.norm(r["question"]) for r in old))
    article = {
        q["id"]: x["title"]
        for x in json.loads(file.read_text(encoding="utf-8"))["data"]
        for p in x["paragraphs"]
        for q in p["qas"]
    }
    asks = [
        {
            "id": q["id"],
            "question": q["question"],
            "expected": q.get("answers") or [],
            "gold": [d["name"]] if q["answer"] else [],
            "kind": q["kind"],
            "group": article[q["id"]],
        }
        for d in book
        for q in d["questions"]
    ]
    return [{"docs": {d["name"]: d["data"].decode() for d in book}, "asks": asks}]


def multi(cache: Path, name: str) -> list[dict[str, Any]]:
    import studio_hotpot_audit as hp

    answers, absent = HOTPOT[name]
    rows, _ = hp.read_rows(cache, absent[1])
    out = []
    size = (absent[1] - absent[0]) * GROUP // (answers[1] - answers[0])
    for n, start in enumerate(range(*answers, GROUP)):
        corpus, cases = hp.inputs(rows[start : start + GROUP], document_gold_only=True)
        asks = [
            {"id": i, "question": c["question"], "expected": [c["answer"]], "gold": c["gold"], "kind": c["type"]}
            for i, c in cases.items()
        ]
        # 근거 문서를 올리지 않은 질문. 같은 제목의 문서가 우연히 들어 있으면 뺀다
        titles = {d.text.split("\n", 1)[0] for d in corpus}
        for r in rows[absent[0] + n * size : absent[0] + (n + 1) * size]:
            if not titles & set(r["supporting_facts"]["title"]):
                asks.append({"id": r["id"], "question": r["question"], "expected": [], "gold": [], "kind": "absent"})
        out.append({"docs": {d.id: d.text for d in corpus}, "asks": [{**a, "group": a["id"]} for a in asks]})
    return out


def run(books: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import inspect

    from rag_studio.runtime import answering, engine
    from rag_studio.runtime import generate as gen
    from rag_studio.runtime.bm25 import BM25Index
    from rag_studio.runtime.tokenize import get_tokenizer

    p: Any = SimpleNamespace(
        evidence_k=K,
        max_sentences=3,
        min_overlap=0.34,
        deduplicate=False,
        rare_terms=False,
        tables=False,
        reader_gate="off",
    )
    extra = {"pull": True} if "pull" in inspect.signature(answering.portable).parameters else {}
    rows = []
    for book in books:
        corpus = {
            c: engine.ChunkRecord(c, t, {"document_id": c, "document": f"passage-{i:04}.txt", "seq": 0})
            for i, (c, t) in enumerate(book["docs"].items())
        }
        index = BM25Index.build(list(corpus), [c.text for c in corpus.values()], get_tokenizer("multilingual"))
        art = engine.Artifacts("h", bm25={"i": index}, corpus=corpus)
        for warm, ask in [(True, a) for a in book["asks"][:10]] + [(False, a) for a in book["asks"]]:
            started = time.perf_counter()
            found = [gen.EvidenceItem(c, corpus[c].text) for c, _ in index.search(ask["question"], K)]
            retrieved = [e.chunk_id for e in found]
            middle = time.perf_counter()
            res = answering.portable(ask["question"], found, p, None, art=art, **extra)  # type: ignore[arg-type]
            done = time.perf_counter()
            if not warm:
                supplied = [e.chunk_id for e in found]
                rows.append(
                    {
                        **ask,
                        "status": res.status,
                        "answer": res.answer,
                        "cited": res.citations,
                        "missed": sorted(set(ask["gold"]) - set(retrieved)),
                        "dropped": sorted(set(ask["gold"]) & set(retrieved) - set(supplied)),
                        "answer_ms": (done - middle) * 1000,
                        "total_ms": (done - started) * 1000,
                    }
                )
    return rows


def outcome(r: dict[str, Any], match: Any) -> str:
    if r["status"] != "answered":
        return "held" if r["expected"] else "right_hold"
    if not r["expected"]:
        return "unsupported"
    return "right" if any(match.contains(r["answer"] or "", x) for x in r["expected"]) else "wrong"


def rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summary(rows: list[dict[str, Any]], got: dict[str, str]) -> dict[str, Any]:
    asked = [r for r in rows if r["expected"]]
    none = [r for r in rows if not r["expected"]]
    state = Counter(got[r["id"]] for r in asked)
    bad = sum(got[r["id"]] == "unsupported" for r in none)
    cited = Counter(
        "gold_only" if set(r["cited"]) <= set(r["gold"]) else "mixed" if set(r["cited"]) & set(r["gold"]) else "other"
        for r in asked
        if r["status"] == "answered"
    )
    ms = sorted(r["answer_ms"] for r in rows)
    return {
        "questions": len(rows),
        "answerable": len(asked),
        "unanswerable": len(none),
        "counts": {**{k: state[k] for k in ("right", "wrong", "held")}, "unsupported": bad},
        "accuracy": rate(state["right"], len(asked)),
        "wrong_rate": rate(state["wrong"], len(asked)),
        "over_abstention_rate": rate(state["held"], len(asked)),
        "unsupported_rate": rate(bad, len(none)),
        "evidence": {
            "not_retrieved_rate": rate(sum(bool(r["missed"]) for r in asked), len(asked)),
            "dropped_before_answer_rate": rate(sum(bool(r["dropped"]) for r in asked), len(asked)),
            "dropped_before_answer": sum(bool(r["dropped"]) for r in asked),
        },
        "citations": {k: cited[k] for k in ("gold_only", "mixed", "other")},
        "all_gold_cited": sum(r["status"] == "answered" and set(r["gold"]) <= set(r["cited"]) for r in asked),
        "answer_ms": {"mean": round(sum(ms) / len(ms), 2), "p95": round(ms[math.ceil(0.95 * len(ms)) - 1], 2)},
    }


def interval(pairs: list[tuple[str, float, float]], resamples: int = 5000) -> dict[str, Any]:
    """묶음을 다시 뽑는 쌍 부트스트랩. 한 묶음의 문항은 함께 뽑힌다."""
    import numpy as np

    names = sorted({g for g, _, _ in pairs})
    at = {g: i for i, g in enumerate(names)}
    diff, size = np.zeros(len(names)), np.zeros(len(names))
    for g, a, b in pairs:
        diff[at[g]] += b - a
        size[at[g]] += 1
    pick = np.random.default_rng(42).integers(0, len(names), size=(resamples, len(names)))
    low, high = np.quantile(diff[pick].sum(1) / size[pick].sum(1), [0.025, 0.975])
    return {
        "diff": round(float(diff.sum() / size.sum()), 4),
        "ci95": [round(float(low), 4), round(float(high), 4)],
        "groups": len(names),
        "questions": len(pairs),
    }


def compare(old: list[dict[str, Any]], new: list[dict[str, Any]], match: Any) -> dict[str, Any]:
    if [r["id"] for r in old] != [r["id"] for r in new]:
        raise ValueError("두 코드의 문항이 달라요")
    both = [(a, b, outcome(a, match), outcome(b, match)) for a, b in zip(old, new, strict=True)]
    asked = [x for x in both if x[0]["expected"]]
    none = [x for x in both if not x[0]["expected"]]
    pairs = lambda part, name: [(a["group"], x == name, y == name) for a, _, x, y in part]  # noqa: E731
    return {
        "accuracy": interval(pairs(asked, "right")),
        "wrong_rate": interval(pairs(asked, "wrong")),
        "over_abstention_rate": interval(pairs(asked, "held")),
        "unsupported_rate": interval(pairs(none, "unsupported")),
        "changed": dict(Counter(f"{x}->{y}" for _, _, x, y in both if x != y).most_common()),
        "right_lost_ids": {k: [a["id"] for a, _, x, y in asked if x == "right" and y == k] for k in ("wrong", "held")},
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=("digest", "collect", "report"))
    p.add_argument("--code", type=Path, default=ROOT / "backend/src")
    p.add_argument("--set", choices=tuple(HOTPOT), default="dev")
    p.add_argument("--public", type=Path, nargs="*", default=[], help="SQuAD 형식 파일")
    p.add_argument("--used", type=Path, nargs="*", default=[], help="이미 결과를 본 문항 기록. 그 질문은 뺀다")
    p.add_argument("--hotpot", type=Path, help="HotpotQA 캐시 폴더")
    p.add_argument("--books", type=Path, nargs="*", default=[], help="studio_independent가 만든 파일")
    p.add_argument("--rules", help="쉼표로 나눈 답변 규칙만 켠다. none이면 모두 끈다")
    p.add_argument("--rows", nargs="*", default=[], help="report: 이름=파일. 마지막이 비교 대상이다")
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if a.step != "report":
        books = [b for f in a.public for b in single(f, a.used, a.set)]
        books += multi(a.hotpot, a.set) if a.hotpot else []
        books += [b for f in a.books for b in json.loads(f.read_text(encoding="utf-8"))]
        if a.step == "digest":
            shape = [[[q["id"], sorted(q["gold"])] for q in b["asks"]] + sorted(b["docs"]) for b in books]
            print(hashlib.sha256(json.dumps(shape).encode()).hexdigest(), sum(len(b["asks"]) for b in books))
            return
        # 자료를 읽는 도구는 지금 코드의 내려받기를 쓴다. 재는 코드는 여기서 바꿔 넣는다
        for name in [m for m in sys.modules if m.split(".")[0] == "rag_studio"]:
            del sys.modules[name]
        sys.path.insert(0, str(a.code.resolve()))
        import studio_design_check as check

        import rag_studio

        assert Path(rag_studio.__file__).resolve().is_relative_to(a.code.resolve()), rag_studio.__file__
        check.only(a.rules)
        body: Any = run(books)
    else:
        import studio_design_check as check

        match = check._match()
        sets = {k: json.loads(Path(f).read_text(encoding="utf-8")) for k, f in (x.split("=", 1) for x in a.rows)}
        last = list(sets)[-1]
        body = {
            "summary": {k: summary(v, {r["id"]: outcome(r, match) for r in v}) for k, v in sets.items()},
            "against": {k: compare(v, sets[last], match) for k, v in sets.items() if k != last},
        }
    a.out.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
