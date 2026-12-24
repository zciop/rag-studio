"""공개 평가셋(KorQuAD 1.0 dev, SQuAD 2.0 dev)으로 추출형 답변의 부당 보류와 과잉 답변을 함께 잰다.

문서 풀에서 BM25(Kiwi)로 근거 5개를 찾고 generate.extractive를 그대로 실행한다. 외부 호출 없음.
- positive: 정답 문단이 풀에 있는 답변 가능 문항. 답변율과 정답 문자열 포함률을 잰다.
- removed: 같은 문항에서 정답 문단만 풀에서 뺀 짝 음성. 보류율을 잰다.
- adversarial: SQuAD 2.0의 답변 불가 문항(본문과 단어가 많이 겹치게 만든 문항).
원본 파일은 라이선스(KorQuAD CC BY-ND 2.0 KR, SQuAD CC BY-SA 4.0) 때문에 저장소에 넣지 않고 해시만 기록한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import time
from pathlib import Path
from typing import Any

from rag_studio.runtime import bm25, generate
from rag_studio.runtime.tokenize import get_tokenizer


def load(path: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    contexts, questions = {}, []
    for article in json.loads(path.read_text(encoding="utf-8"))["data"]:
        for p in article["paragraphs"]:
            cid = hashlib.sha256(p["context"].encode()).hexdigest()[:16]
            contexts[cid] = p["context"]
            for q in p["qas"]:
                questions.append(
                    {
                        "id": q["id"],
                        "question": q["question"],
                        "context": cid,
                        "answers": sorted({a["text"] for a in q["answers"]}),
                        "impossible": q.get("is_impossible", False),
                    }
                )
    questions.sort(key=lambda q: hashlib.sha256(("p0-01:" + q["id"]).encode()).hexdigest())
    return contexts, questions


def run(path: Path, count: int, offset: int) -> dict[str, Any]:
    contexts, questions = load(path)
    pos = [q for q in questions if not q["impossible"]][offset : offset + count]
    adv = [q for q in questions if q["impossible"]][offset : offset + count]
    pool = sorted({q["context"] for q in pos + adv})
    index = bm25.BM25Index.build(pool, [contexts[c] for c in pool], get_tokenizer("kiwi"))
    out: dict[str, Any] = {"file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "pool": len(pool), "sets": {}}
    failures: dict[str, list[str]] = {}
    for name, cases, removed in (("positive", pos, False), ("removed", pos, True), ("adversarial", adv, False)):
        answered = hit = retrieved = cited = 0
        ms = []
        failures[name] = []
        for q in cases:
            ranked = [cid for cid, _ in index.search(q["question"], 6) if not (removed and cid == q["context"])][:5]
            evidence = [generate.EvidenceItem(c, contexts[c]) for c in ranked]
            t0 = time.perf_counter()
            r = generate.extractive(q["question"], evidence)
            ms.append((time.perf_counter() - t0) * 1000)
            answered += r.status == "answered"
            retrieved += q["context"] in ranked
            cited += q["context"] in r.citations
            good = r.status == "answered" and any(a in (r.answer or "") for a in q["answers"])
            hit += good
            if (name == "positive" and not good) or (name != "positive" and r.status == "answered"):
                failures[name].append(q["id"])
        ms.sort()
        n = len(cases)
        out["sets"][name] = {
            "cases": n,
            "answered": answered,
            "abstained": n - answered,
            "gold_context_retrieved": retrieved,
            "gold_context_cited": cited,
            "answer_text_included": hit,
            "ms_p50": round(ms[n // 2], 2) if n else None,
            "ms_p95": round(ms[int(n * 0.95)], 2) if n else None,
        }
    out["failure_ids"] = failures
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--file", type=Path, action="append", required=True)
    p.add_argument("--count", type=int, default=300)
    p.add_argument("--offset", type=int, default=0, help="해시 순서에서 건너뛸 문항 수(조정용·확인용 구간 분리)")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    report = {f.name: run(f, a.count, a.offset) for f in a.file}
    report["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)  # type: ignore[assignment]
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, r in report.items():
        print(name, json.dumps(r["sets"] if isinstance(r, dict) else r, ensure_ascii=False))


if __name__ == "__main__":
    main()
