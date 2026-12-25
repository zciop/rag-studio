"""인용·근거·보류 무결성 측정(P0-01). 같은 입력으로 수정 전후 코드를 비교한다.

- 입력: 앱 번들 합성 사내 규정 6개 문서와 20문항(정답 근거 18, 답변 불가 2). 외부 전송·유료 호출 없음.
- 추출형: 실제 질의 API 경로(색인 → 검색 → 답변 → 저장된 Run)를 실행한다.
- LLM: --model을 주면 로컬 Ollama를 실제로 호출하고 원문을 raw 파일로 남긴다.
  --replay raw 파일을 주면 같은 원문을 다시 해석한다(모델을 부르지 않으므로 '재생'으로 표시).
- 점수는 실행한 코드가 만든 값만 쓴다. 못 잰 값은 null이다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import resource
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs, pipelines, sources
from rag_studio.runtime import generate, llm
from rag_studio.settings import Mode, Settings
from rag_studio.storage.migrate import upgrade

# 실제 소형 모델이 자주 쓰는 인용·보류 표기. (응답, 기대 상태, 기대 근거 번호)
MARKERS: list[tuple[str, str, list[int]]] = [
    ("연차는 15일이다 [1].", "answered", [1]),
    ("연차는 15일이고 이월할 수 없다 [1][3].", "answered", [1, 3]),
    ("연차는 15일이다 [1, 3].", "answered", [1, 3]),
    ("연차는 15일이다 ［1］.", "answered", [1]),
    ("연차는 15일이다 【1】.", "answered", [1]),
    ("연차는 15일이다 [문서 1].", "answered", [1]),
    ("Leave is 15 days [document 2].", "answered", [2]),
    ("연차는 15일이다 [1-2].", "answered", [1, 2]),
    ("연차는 15일이다 [9].", "error:CITATION_FORGED", []),
    ("연차는 15일이다 [1, 9].", "error:CITATION_FORGED", []),
    ("연차는 15일이다.", "error:CITATION_MISSING", []),
    ("근거 부족", "abstained", []),
    ("근거 부족.", "abstained", []),
    ("'근거 부족'", "abstained", []),
    ("**근거 부족**", "abstained", []),
    ("근거가 부족합니다.", "abstained", []),
    ("Insufficient evidence.", "abstained", []),
    ("근거가 부족하다는 지적이 있다.", "error:CITATION_MISSING", []),
]


def git_sha() -> str | None:
    r = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return r.stdout.strip() or None


def markers() -> list[dict[str, Any]]:
    evidence = [generate.EvidenceItem(c, f"근거 {c}") for c in "abc"]
    out = []
    for text, status, nums in MARKERS:
        r = generate.parse_llm_answer(text, evidence)
        got = r.status + (f":{(r.error or {}).get('code')}" if r.error else "")
        cited = ["abc".index(c) + 1 for c in r.citations]
        out.append(
            {"text": text, "expected": [status, nums], "got": [got, cited], "ok": [got, cited] == [status, nums]}
        )
    return out


def spec_for(profile: str, model: str | None, prompt: str) -> dict[str, Any]:
    spec = pipelines.guided_template(embedder="hash")
    last = "fuse"
    if profile == "parent":
        spec["nodes"].append({"id": "parent", "type": "expand.parent", "params": {"window": 1}})
        spec["edges"].append(["fuse", "parent"])
        spec["lanes"]["online"].append("parent")
        last = "parent"
    node: dict[str, Any] = {"id": "ans", "type": "answer.extractive", "params": {}}
    if model:
        node = {
            "id": "ans",
            "type": "answer.llm",
            "params": {"model": model, "max_tokens": 160, "evidence_k": 3, "prompt_profile": prompt},
        }
    spec["nodes"].append(node)
    spec["edges"] += [["q", "ans"], [last, "ans"]]
    spec["lanes"]["online"].append("ans")
    return spec


def squash(text: str) -> str:
    return " ".join(text.split())


def covered_words(answer: str, texts: list[str]) -> int:
    """인용 범위 안에 3단어 이상(또는 답 전체) 연속으로 있는 답 단어 수. 코드 쪽 문장 분리 방식과 무관하다."""
    words = answer.split()
    pools = [f" {squash(t)} " for t in texts]
    done = i = 0
    while i < len(words):
        j = i
        while j < len(words) and any(" " + " ".join(words[i : j + 1]) + " " in p for p in pools):
            j += 1
        if j - i >= min(3, len(words)):
            done += j - i
        i = max(j, i + 1)
    return done


def score(client: TestClient, app: Any, pid: str, case: dict[str, Any], prefix: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    r = client.post(f"/api/v1/projects/{pid}/query", json={"question": case["question"]})
    ms = (time.perf_counter() - t0) * 1000
    if r.status_code != 200:
        return {"id": case["id"], "status": f"http:{r.json()['error']['code']}", "ms": round(ms, 1)}
    data = r.json()["data"]
    run = data["run"]
    status = run["answer_status"] + (f":{run['error']['code']}" if run["error"] else "")
    pool = [c["chunk_id"] for c in run["stages"][-1]["candidates"]]
    answer = run["answer"] or ""

    def text_at(loc: dict[str, Any]) -> str | None:
        full = sources.read_text(app.state.files, pid, loc["revision_id"])
        return (
            full[loc["char_start"] : loc["char_end"]] if 0 <= loc["char_start"] < loc["char_end"] <= len(full) else None
        )

    spans, resolved, labels_ok, shown = [], [], [], []
    for i, c in enumerate(run["citations"], 1):
        support = c.get("support") or [c["locator"]]
        texts = [text_at(x) for x in [c["locator"], *support]]
        resolved.append(
            all(t is not None for t in texts) and squash(texts[0] or "") == squash(data["texts"].get(c["chunk_id"], ""))
        )
        spans += [(x, t) for x, t in zip(support, texts[1:], strict=True) if t]
        label = c.get("evidence_no") or i  # 화면이 표시하는 번호
        shown.append(label)
        labels_ok.append(c["chunk_id"] in pool and pool.index(c["chunk_id"]) + 1 == label)
    if prefix == "extractive":
        words, supported = len(answer.split()), covered_words(answer, [t for _, t in spans])
    else:
        words = supported = 0
    marker_nums = sorted({int(n) for n in re.findall(r"\[(\d+)\]", answer)})
    gold = case["gold_locators"]
    hit = [
        any(
            x["revision_id"] == g["revision_id"] and x["char_start"] < g["char_end"] and g["char_start"] < x["char_end"]
            for x, _ in spans
        )
        for g in gold
    ]
    return {
        "id": case["id"],
        "question": case["question"],
        "answerable": case["answerable"],
        "status": status,
        "answer": answer or None,
        "citations": len(run["citations"]),
        "locators_valid": sum(resolved),
        "labels_match_evidence": sum(labels_ok),
        "displayed_labels": shown,
        "answer_markers": marker_nums,
        "answer_markers_linked": sum(n in shown for n in marker_nums),
        "answer_words": words,
        "answer_words_in_cited_span": supported,
        "gold": len(gold),
        "quotes": len(case["quotes"]),
        "gold_cited": sum(hit),
        "gold_quote_in_answer": sum(squash(q) in squash(answer) for q in case["quotes"]),
        "gold_in_evidence_text": sum(
            any(squash(q) in squash(t) for t in data["texts"].values()) for q in case["quotes"]
        ),
        "ms": round(ms, 1),
        "raw": data["generation"].get("raw"),
    }


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if "answerable" in r]
    ans = [r for r in ok if r["status"] == "answered"]
    pos, neg = [r for r in ok if r["answerable"]], [r for r in ok if not r["answerable"]]
    ms = sorted(r["ms"] for r in ok)

    def pair(num: int, den: int) -> dict[str, Any]:
        return {"n": num, "d": den, "value": round(num / den, 4) if den else None}

    def total(key: str, xs: list[dict[str, Any]]) -> int:
        return sum(r[key] for r in xs)

    return {
        "cases": len(rows),
        "answerable_answered": pair(sum(r["status"] == "answered" for r in pos), len(pos)),
        "answerable_abstained": pair(sum(r["status"] == "abstained" for r in pos), len(pos)),
        "answerable_error": pair(sum(r["status"].startswith("error") for r in pos), len(pos)),
        "unanswerable_abstained": pair(sum(r["status"] == "abstained" for r in neg), len(neg)),
        "answered_with_gold_cited": pair(
            sum(r["gold_cited"] == r["gold"] and r["status"] == "answered" for r in pos if r["gold"]),
            sum(r["gold"] > 0 for r in pos),
        ),
        "gold_quote_in_answer": pair(total("gold_quote_in_answer", pos), total("quotes", pos)),
        "answered_without_citation": pair(sum(r["citations"] == 0 for r in ans), len(ans)),
        "citation_locator_valid": pair(total("locators_valid", ans), total("citations", ans)),
        "citation_label_correct": pair(total("labels_match_evidence", ans), total("citations", ans)),
        "answer_marker_linked": pair(total("answer_markers_linked", ans), sum(len(r["answer_markers"]) for r in ans)),
        "answer_words_in_cited_span": pair(total("answer_words_in_cited_span", ans), total("answer_words", ans)),
        "latency_ms": {"p50": ms[len(ms) // 2], "p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))]} if ms else None,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--model", help="로컬 Ollama 모델 이름. 없으면 추출형만 측정")
    p.add_argument("--prompt", default="legacy", choices=("legacy", "grounded"))
    p.add_argument("--profile", default="flat,parent")
    p.add_argument("--replay", type=Path, help="이전 실행이 남긴 LLM 원문 JSON")
    p.add_argument("--heldout", type=Path, help="홀드아웃 문항 JSON(tests/fixtures/answer_integrity)")
    p.add_argument("--record", type=Path, help="LLM 원문을 저장할 JSON")
    a = p.parse_args()
    tape: dict[str, Any] = json.loads(a.replay.read_text(encoding="utf-8")) if a.replay else {}
    calls = {"live": 0, "replayed": 0}
    original = llm.chat

    def chat(cfg: llm.ProviderConfig, messages: Any, *args: Any, **kwargs: Any) -> llm.LLMReply:
        if cfg.paid:
            raise RuntimeError("유료 제공자는 측정에서 금지")
        key = hashlib.sha256(json.dumps([cfg.model, list(messages)], ensure_ascii=False).encode()).hexdigest()
        if key in tape:
            calls["replayed"] += 1
            return llm.LLMReply(*tape[key])
        if a.replay:
            raise RuntimeError("재생 원문에 없는 입력이에요 — 프롬프트나 근거가 바뀌었는지 확인하세요")
        cfg.timeout = 300  # CPU 전용 환경에서 제품 기본 60초를 넘겨도 품질을 재기 위해 늘린다(지연은 그대로 기록)
        reply = original(cfg, messages, *args, **{**kwargs, "trust_env": False})
        calls["live"] += 1
        tape[key] = [reply.text, reply.tokens_in, reply.tokens_out]
        if a.record:
            a.record.write_text(json.dumps(tape, ensure_ascii=False, indent=1), encoding="utf-8")
        return reply

    llm.chat = chat  # type: ignore[assignment]
    questions = json.loads(resources.files("rag_studio.samples").joinpath("questions.json").read_text(encoding="utf-8"))
    quotes = {q["question"]: [g["quote"] for g in q.get("gold_quotes", [])] for q in questions["questions"]}
    docs = sorted(resources.files("rag_studio.samples").joinpath("docs").iterdir(), key=lambda x: x.name)
    report: dict[str, Any] = {
        "commit": git_sha(),
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": {"os": platform.platform(), "machine": platform.machine(), "python": platform.python_version()},
        "data": {
            "questions_sha256": hashlib.sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest(),
            "heldout_sha256": hashlib.sha256(a.heldout.read_bytes()).hexdigest() if a.heldout else None,
            "docs_sha256": hashlib.sha256(b"".join(d.read_bytes() for d in docs)).hexdigest(),
        },
        "generator": {
            "kind": "ollama" if a.model else "extractive",
            "model": a.model,
            "prompt": a.prompt if a.model else None,
        },
        "markers": markers(),
        "profiles": {},
    }
    report["markers_ok"] = [sum(m["ok"] for m in report["markers"]), len(report["markers"])]
    with tempfile.TemporaryDirectory() as tmp:
        url = f"sqlite:///{Path(tmp, 'app.db').as_posix()}"
        upgrade(url)
        app = create_app(Settings(mode=Mode.LOCAL, database_url=url, data_dir=Path(tmp), run_worker=False))
        client = TestClient(app, base_url="http://127.0.0.1")

        def drain() -> None:
            jobs.run_pending(app.state.db, app.state.files)

        for profile in a.profile.split(","):
            pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
            drain()
            chunking = {"method": "paragraph", "max_chars": 120, "overlap_chars": 0, "respect_pages": True}
            client.post(
                f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": chunking} if profile == "parent" else {}
            )
            drain()
            r = client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec_for(profile, a.model, a.prompt))
            r.raise_for_status()
            client.post(f"/api/v1/projects/{pid}/indexes", json={})
            drain()
            did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
            client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample").raise_for_status()
            cases = client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]
            sets = {
                "sample": [{**c, "id": f"q{i:02d}", "quotes": quotes[c["question"]]} for i, c in enumerate(cases, 1)]
            }
            if a.heldout:
                held = json.loads(a.heldout.read_text(encoding="utf-8"))["questions"]
                sets["heldout"] = [
                    {**q, "gold_locators": [], "quotes": [q["quote"]] if q["quote"] else []} for q in held
                ]
            report["profiles"][profile] = {}
            for name, items in sets.items():
                rows = []
                for c in items:
                    rows.append(score(client, app, pid, c, report["generator"]["kind"]))
                    if a.model:
                        print(profile, rows[-1]["id"], rows[-1]["status"], rows[-1]["ms"], flush=True)
                report["profiles"][profile][name] = {"summary": summary(rows), "cases": rows}
    report["llm_calls"] = {**calls, "paid": 0}
    report["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "markers_ok": report["markers_ok"],
                **{
                    f"{p}/{n}": {
                        k: (f"{x['n']}/{x['d']}" if isinstance(x, dict) and "n" in x else x)
                        for k, x in v["summary"].items()
                    }
                    for p, sets in report["profiles"].items()
                    for n, v in sets.items()
                },
            },
            ensure_ascii=False,
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
