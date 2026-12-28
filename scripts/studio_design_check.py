"""답변 규칙의 전후를 같은 문항으로 잰다. 정답·값 섞임·오답·과보류·근거 없는 답·다른 문서 근거·지연·비용을 따로 낸다.

    collect  한 코드(--code)로 문항을 실행해 답을 그대로 적는다
    grade    적어 둔 답을 지금 채점 규칙(answer_match)으로 채점한다

LOCAL 실행만 한다. 외부 호출은 없다. 자료: studio_design_docs의 지어낸 문서, 공개 문항(SQuAD 2.0·KorQuAD 1.0).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _spec(tables: bool) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {}},
            {"id": "idx", "type": "index.bm25", "params": {"tokenizer": "multilingual"}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 10}},
            {"id": "answer", "type": "answer.extractive", "params": {"tables": tables}},
        ],
        "edges": [["src", "idx"], ["idx", "bm25"], ["q", "bm25"], ["bm25", "answer"], ["q", "answer"]],
        "lanes": {"offline": ["src", "idx"], "online": ["q", "bm25", "answer"]},
    }


def public(file: Path, seed: str, docs: int, cases: int, used: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """공개 문항을 문단 하나가 문서 하나인 자료로 바꾼다. 원문은 결과에 적지 않는다."""
    import studio_benchmark as sb

    data = sb.load_qa(file, docs, cases, cases // 2, seed, used)
    out = [
        {"name": f"c{i:04d}.txt", "title": "", "data": x.encode(), "questions": []} for i, x in enumerate(data["texts"])
    ]
    for r in data["answerable"]:
        q = {"question": r["question"], "answers": r["answers"], "answer": r["answers"][0], "kind": "public_fact"}
        out[r["context"]]["questions"].append({**q, "id": r["id"]})
    for kind in ("absent", "trap"):
        for r in data[kind]:
            out[0]["questions"].append(
                {"question": r["question"], "answer": None, "kind": f"public_{kind}", "id": r["id"]}
            )
    return out


def run(book: list[dict[str, Any]], folder: Path) -> list[dict[str, Any]]:
    from fastapi.testclient import TestClient

    from rag_studio.app import create_app
    from rag_studio.application import jobs
    from rag_studio.settings import Settings
    from rag_studio.storage.migrate import upgrade

    url = f"sqlite:///{(folder / 'a.db').as_posix()}"
    upgrade(url)
    app = create_app(Settings(data_dir=folder, database_url=url, static_dir=folder / "x", run_worker=False))
    rows = []
    try:
        with TestClient(app, base_url="http://127.0.0.1") as c:
            pid = c.post("/api/v1/projects", json={"name": "check"}).raise_for_status().json()["data"]["id"]
            base = f"/api/v1/projects/{pid}"
            work = lambda: jobs.run_pending(app.state.db, app.state.files)  # noqa: E731
            for i in range(0, len(book), 20):
                files = [("files", (d["name"], d["data"])) for d in book[i : i + 20]]
                c.post(f"{base}/sources", files=files).raise_for_status()
            work()
            names = {x["id"]: x["name"] for x in c.get(f"{base}/sources").json()["data"]}
            c.post(f"{base}/snapshots", json={"chunk_config": {"max_chars": 800}}).raise_for_status()
            work()
            for tables in (False, True):
                c.put(f"{base}/pipelines/default/draft", json=_spec(tables)).raise_for_status()
                c.post(f"{base}/indexes", json={}).raise_for_status()
                work()
                for d in book:
                    for n, q in enumerate(d["questions"]):
                        started = time.perf_counter()
                        r = c.post(f"{base}/query", json={"question": q["question"]})
                        ms = (time.perf_counter() - started) * 1000
                        r.raise_for_status()
                        got = r.json()["data"]
                        made = got["run"]
                        gen = got.get("generation") or {}
                        rows.append(
                            {
                                "id": q.get("id") or f"{d['name']}#{n}",
                                "doc": d["name"],
                                "tables": tables,
                                "kind": q["kind"],
                                "question": q["question"],
                                "expected": q.get("answers") or ([q["answer"]] if q["answer"] else []),
                                "status": made["answer_status"],
                                "answer": made["answer"],
                                "table": (gen.get("table") or {}).get("result"),
                                "reason": gen.get("reason"),
                                "cited": sorted(
                                    {names.get(x["locator"]["document_id"], "") for x in made["citations"]}
                                ),
                                "ms": round(ms, 2),
                                "cost": made.get("cost") or 0,
                            }
                        )
    finally:
        app.state.db.engine.dispose()
    return rows


def only(names: str | None) -> None:
    """이 실행에서만 켤 답변 규칙. 규칙 하나의 영향을 떼어 잴 때 쓴다. 제품 설정은 바꾸지 않는다."""
    if names is None:
        return
    from rag_studio.runtime import answer_policy

    wanted = frozenset(x for x in names.split(",") if x and x != "none")
    if unknown := wanted - set(answer_policy.RULES):
        raise ValueError(f"없는 규칙: {sorted(unknown)}")
    answer_policy.STANDARD, answer_policy.EXPERIMENTAL = wanted, frozenset()


def _match() -> Any:
    path = ROOT / "backend/src/rag_studio/runtime/answer_match.py"
    spec = importlib.util.spec_from_file_location("answer_match", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def judge(r: dict[str, Any], match: Any) -> str:
    if r["status"] != "answered":
        return "held" if r["expected"] else "right_hold"
    if not r["expected"]:
        return "unsupported"
    if r["kind"].startswith("public"):  # 답이 문장이라 정답 구절이 들어 있는지만 본다. 값 섞임은 따로 재지 않는다
        return "right" if any(match.contains(r["answer"] or "", x) for x in r["expected"]) else "wrong"
    if r["kind"] == "formula_written":
        return "right" if r["expected"][0] in (r["answer"] or "") else "wrong"
    return match.grade(r["table"] or r["answer"], r["expected"][0], r["question"]) or "wrong"


def quantile(values: list[float], q: float) -> float | None:
    return round(sorted(values)[math.ceil(q * len(values)) - 1], 1) if values else None


def summary(rows: list[dict[str, Any]], match: Any) -> dict[str, Any]:
    states = [(r, judge(r, match)) for r in rows]
    asked = [(r, x) for r, x in states if r["expected"]]
    none = [(r, x) for r, x in states if not r["expected"]]
    count = Counter(x for _, x in asked)
    kinds: dict[str, Counter[str]] = defaultdict(Counter)
    for r, x in states:
        kinds[r["kind"]][x] += 1
    ms = [r["ms"] for r in rows]
    return {
        "answerable": {"total": len(asked), **{k: count[k] for k in ("right", "mixed", "wrong", "held")}},
        "unanswerable": {"total": len(none), "answered_without_evidence": sum(x == "unsupported" for _, x in none)},
        "cited_other_document": sum(r["status"] == "answered" and r["cited"] != [r["doc"]] for r, _ in asked),
        "by_kind": {k: dict(sorted(v.items())) for k, v in sorted(kinds.items())},
        "query_ms": {"p50": quantile(ms, 0.5), "p95": quantile(ms, 0.95), "samples": len(ms)},
        "cost_usd": sum(r["cost"] for r in rows),
        "external_calls": 0,
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=("digest", "collect", "grade"))
    p.add_argument("--set", choices=("dev", "sealed", "fresh", "next"), default="dev")
    p.add_argument("--code", type=Path, default=ROOT / "backend/src", help="rag_studio가 든 src 폴더")
    p.add_argument("--public", type=Path, help="SQuAD 형식 파일. 주면 지어낸 문서 대신 이 문항을 쓴다")
    p.add_argument("--docs", type=int, default=150)
    p.add_argument("--cases", type=int, default=100)
    p.add_argument("--used", type=Path, help="이미 결과를 본 묶음의 기록. 그 질문은 새 묶음에서 뺀다")
    p.add_argument("--part", type=int, help="프로젝트 번호 하나만 실행한다")
    p.add_argument("--rules", help="쉼표로 나눈 답변 규칙만 켠다. none이면 모두 끈다")
    p.add_argument("--rows", type=Path, nargs="*", default=[])
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    sys.path.insert(0, str(a.code.resolve()))
    if a.step == "grade":
        rows = [r for f in a.rows for r in json.loads(f.read_text(encoding="utf-8"))]
        match = _match()
        body: Any = {
            ("기준 + 표 계산" if t else "기준"): summary([r for r in rows if r["tables"] is t], match)
            for t in (False, True)
        }
    else:
        import studio_design_docs as docs

        used: frozenset[str] = frozenset()
        if a.used:
            import studio_benchmark as sb

            used = frozenset(sb.norm(r["question"]) for r in json.loads(a.used.read_text(encoding="utf-8")))
        projects = [public(a.public, f"p4-{a.set}", a.docs, a.cases, used)] if a.public else docs.book(a.set)
        if a.step == "digest":
            print(docs.digest(projects), sum(len(d["questions"]) for x in projects for d in x))
            return
        import rag_studio

        assert Path(rag_studio.__file__).resolve().is_relative_to(a.code.resolve()), rag_studio.__file__
        only(a.rules)
        body = []
        for i, project in enumerate(projects):
            if a.part in (None, i):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    body += run(project, Path(tmp))
    text = json.dumps(body, ensure_ascii=False, indent=1)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
