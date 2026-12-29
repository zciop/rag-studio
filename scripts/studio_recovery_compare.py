"""기준, 로컬 복구, 쪽 전체 VL, 고른 영역만 VL, 확인을 포함한 복구를 같은 문서·같은 질문으로 비교한다.

판독기는 MOCK이다. 그린 값에 정해진 비율의 오류를 섞어 돌려주므로, 결과는 '판독기가 이 비율로 틀릴 때 흐름이 어떻게
되는가'를 보여 줄 뿐 실제 모델의 성능이 아니다. 문서 읽기·검색·답변은 앱의 코드로 이 컴퓨터에서 실제로 돌린다.
외부 호출은 없다. 문서는 난수로 지어냈고 dev·val·sealed는 문서가 서로 겹치지 않는다.

  uv run python scripts/studio_recovery_compare.py --split dev --out dev.json
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "scripts")]

import studio_recovery_docs as docs  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from rag_studio.adapters import nemotron_vl, page_regions, parsers  # noqa: E402
from rag_studio.adapters.region_readers import FixtureReader  # noqa: E402
from rag_studio.app import create_app  # noqa: E402
from rag_studio.application import jobs, region_recovery  # noqa: E402
from rag_studio.runtime import route  # noqa: E402
from rag_studio.settings import Settings  # noqa: E402
from rag_studio.storage.migrate import upgrade  # noqa: E402
from rag_studio.storage.models_data import Chunk  # noqa: E402

# docs/P2_02_REAL_CALL_PREP.md에 적어 둔 공개 단가(100만 토큰당 달러). 청구 금액이 아니라 추정에만 쓴다.
PRICE = {"input": 0.30, "output": 0.90}
SPEC = {
    "schema_version": 1,
    "nodes": [
        {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
        {"id": "idx", "type": "index.bm25", "params": {}},
        {"id": "q", "type": "query.input", "params": {}},
        {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 20}},
        {"id": "ans", "type": "answer.extractive", "params": {"tables": True}},
    ],
    "edges": [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    "lanes": {"offline": ["src", "idx"], "online": ["q", "bm25", "ans"]},
}
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def misread(output: dict[str, Any], seed: str, rate: float) -> dict[str, Any]:
    """값마다 정해진 비율로 숫자 하나를 바꾼다. 같은 문서의 같은 값은 어느 조건에서나 똑같이 틀린다."""

    def spoil(value: str) -> str:
        rng = random.Random(f"{seed}:{value}")
        if re.fullmatch(r"(?:19|20)\d\d", value) or rng.random() >= rate:
            return value
        at = rng.choice([i for i, ch in enumerate(value) if ch.isdigit()])
        return value[:at] + str((int(value[at]) + rng.randint(1, 8)) % 9 + 1) + value[at + 1 :]

    out = copy.deepcopy(output)
    for table in out["tables"]:
        table["rows"] = [[row[0], *(spoil(v) for v in row[1:])] for row in table["rows"]]
    for block in out["blocks"]:
        head = docs_title(block["text"])
        block["text"] = _NUMBER.sub(
            lambda m, head=head: m.group() if m.group() in head else spoil(m.group()), block["text"]
        )
    return out


def docs_title(text: str) -> set[str]:
    """제목의 번호는 문서를 가리키는 이름이라 틀리게 하지 않는다."""
    return {m for name in docs.SUBJECTS for m in re.findall(rf"{name} (\d+)", text)}


def tokens(width: float, height: float) -> int:
    scale = min(3.0, math.sqrt(region_recovery.PIXEL_BUDGET / max(1.0, width * height)))
    return math.ceil(width * height * scale**2 / 750)


class Lab:
    """문서 한 묶음을 조건마다 읽은 결과. 읽기는 조건마다 한 번만 하고 시간도 그때 잰다."""

    def __init__(self, book: list[dict[str, Any]], rate: float) -> None:
        self.book, self.rate = book, rate
        self.found = [page_regions.analyze(d["data"]) for d in book]

    def baseline(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        return parsers.parse("pdf", self.book[i]["data"], {}), {}

    def local(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        return region_recovery.restore(self.book[i]["data"], self.found[i], [], None)

    def full(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        d, blocks, usage = self.book[i], [], Counter()
        for n, output in d["pages"].items():
            text = json.dumps(misread(output, d["name"], self.rate), ensure_ascii=False)
            blocks += nemotron_vl.parse_page_output(text, page=n)
            usage += Counter(calls=1, tokens_in=tokens(docs.WIDTH, docs.HEIGHT), tokens_out=len(text) // 3)
        return trusted(parsers.assemble(blocks, "mock.full", page_count=len(d["pages"]), needs_ocr_pages=[])), usage

    def selected(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        d, found = self.book[i], self.found[i]
        need = [r for p in found["pages"] for r in p["regions"] if r["need"] == "image"]
        gold = {r["page"]: r["output"] for r in d["regions"]}
        replies = {r["id"]: misread(gold[r["page"]], d["name"], self.rate) for r in need}
        result, _ = region_recovery.restore(d["data"], found, list(replies), FixtureReader(replies))
        usage: Counter[str] = Counter()
        for r in need:
            x0, y0, x1, y1 = r["bbox"]
            size = len(json.dumps(replies[r["id"]], ensure_ascii=False)) // 3
            usage += Counter(calls=1, tokens_in=tokens(x1 - x0, y1 - y0), tokens_out=size)
        return result, usage

    def selected_trusted(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        result, usage = self.selected(i)
        return trusted(result), usage

    def reviewed(self, i: int) -> tuple[parsers.ParseResult, dict[str, Any]]:
        """사람이 원본을 보고 맞는 칸만 승인했다고 본다. 원본은 그린 값이다."""
        result, usage = self.selected(i)
        right = {v for r in self.book[i]["regions"] for t in r["output"]["tables"] for row in t["rows"] for v in row}
        said = " ".join(b["text"] for r in self.book[i]["regions"] for b in r["output"]["blocks"])
        asked = 0
        for c in held(result):
            asked += 1
            if c.get("value") in right or (c.get("sentence") and c["value"] in said):
                c.update(needs_human_review=False, verified=True, evidence_state="VERIFIED", check="human_approved")
            else:
                c.update(evidence_state="REJECTED", check="human_rejected")
        return result, Counter(usage) + Counter(human=asked)


def held(result: parsers.ParseResult) -> list[dict[str, Any]]:
    return [c for b in result.blocks for c in b.meta.get("cells", []) if c.get("needs_human_review")]


def trusted(result: parsers.ParseResult) -> parsers.ParseResult:
    """확인을 끈 비교 조건. 제품에는 없는 동작이다."""
    for c in held(result):
        c.update(needs_human_review=False, verified=True, evidence_state="VERIFIED", check="comparison_only")
    return result


CONDITIONS: dict[str, tuple[str, Callable[[Lab, int], Any]]] = {
    "baseline": ("LOCAL", Lab.baseline),
    "local": ("LOCAL", Lab.local),
    "full_vl": ("MOCK", Lab.full),
    "selective_vl": ("MOCK", Lab.selected_trusted),
    "selective_verified": ("MOCK", Lab.selected),
    "selective_approved": ("MOCK", Lab.reviewed),
}


def peak_mb() -> float | None:
    """지금까지의 최대 메모리. 알 수 없는 환경이면 None."""
    if sys.platform != "win32":
        import resource

        used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(used / (1024**2 if sys.platform == "darwin" else 1024), 1)
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [(f"m{i}", ctypes.c_size_t) for i in range(8)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    got = Counters(cb=ctypes.sizeof(Counters))
    if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(got), got.cb):
        return None
    return round(got.m0 / 1024**2, 1)


def judge(q: dict[str, Any], answer: str | None, status: str) -> str:
    if status != "answered":
        return "right_hold" if q["answer"] is None else "abstained"
    if q["answer"] is None:
        return "unsupported"
    if q["answer"].startswith("\\"):
        return "correct" if q["answer"] in (answer or "") else "wrong"
    said = {n.replace(",", "") for n in _NUMBER.findall(answer or "")}
    return "correct" if q["answer"].replace(",", "") in said else "wrong"


def only_answer(q: dict[str, Any], answer: str) -> bool:
    """정답 말고 다른 값을 함께 말하지 않았는지. 근거 문장을 여러 개 옮긴 답은 정답 숫자가 섞여 있을 뿐일 수 있다."""
    if q["answer"].startswith("\\"):
        return q["answer"] in answer
    asked = {n.replace(",", "") for n in _NUMBER.findall(q["question"])}
    plain = re.sub(r"\b[A-Z]{1,2}\d+\b", " ", answer)  # 표 답에 붙는 칸 주소(B5)는 값이 아니다
    said = {n.replace(",", "") for n in _NUMBER.findall(plain)}
    return said - asked == {q["answer"].replace(",", "")}


def quantile(values: list[float], q: float) -> float | None:
    return round(sorted(values)[min(len(values) - 1, math.ceil(q * len(values)) - 1)], 1) if values else None


def ratio(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None  # 분모가 0이면 미측정이다


def ask(
    name: str, book: list[dict[str, Any]], ready: dict[str, parsers.ParseResult], folder: Path, repeat: int
) -> tuple[list[dict[str, Any]], list[float]]:
    """미리 읽은 문서(원본 해시 → 결과)를 앱에 넣고 같은 질문을 던져 채점한다. 모든 비교가 이 채점 하나를 쓴다."""
    original = parsers.parse
    url = f"sqlite:///{(folder / 'a.db').as_posix()}"
    upgrade(url)
    app = create_app(Settings(data_dir=folder, database_url=url, static_dir=folder / "x", run_worker=False))
    rows, times = [], []
    try:
        parsers.parse = lambda kind, data, options=None: ready[hashlib.sha256(data).hexdigest()]  # type: ignore[assignment]
        with TestClient(app, base_url="http://127.0.0.1") as c:
            made = c.post("/api/v1/projects", json={"name": name})
            if made.is_error:
                raise RuntimeError(made.text)
            pid = made.json()["data"]["id"]
            base = f"/api/v1/projects/{pid}"
            work = lambda: jobs.run_pending(app.state.db, app.state.files)  # noqa: E731
            for d in book:
                c.post(f"{base}/sources", files={"files": (d["name"], d["data"], "application/pdf")}).raise_for_status()
            work()
            ids = {x["id"]: x["name"] for x in c.get(f"{base}/sources").json()["data"]}
            c.post(f"{base}/snapshots", json={"chunk_config": {"max_chars": 800}}).raise_for_status()
            work()
            c.put(f"{base}/pipelines/default/draft", json=SPEC).raise_for_status()
            c.post(f"{base}/indexes", json={}).raise_for_status()
            work()
            with app.state.db.session() as s:
                place = {x.id: {"document_id": x.document_id, "page": x.page} for x in s.scalars(select(Chunk))}
            for turn in range(repeat):
                for d in book:
                    for number, q in enumerate(d["questions"]):
                        started = time.perf_counter()
                        r = c.post(f"{base}/query", json={"question": q["question"]})
                        times.append((time.perf_counter() - started) * 1000)
                        r.raise_for_status()
                        if turn:
                            continue
                        got = r.json()["data"]
                        run_ = got["run"]
                        table = (got.get("generation") or {}).get("table") or {}
                        said = f"{run_['answer'] or ''} {table.get('result') or ''}"

                        def at(loc: dict[str, Any], d: dict[str, Any] = d, q: dict[str, Any] = q) -> bool:
                            return ids.get(loc["document_id"]) == d["name"] and loc["page"] == q["page"]

                        ranked = run_["stages"][0]["candidates"]
                        rows.append(
                            {
                                "kind": d["kind"],
                                "doc": d["name"],
                                "q": number,
                                "answerable": q["answer"] is not None,
                                "state": (state := judge(q, said, run_["answer_status"])),
                                "alone": state == "correct" and only_answer(q, said),
                                "cited": any(at(x["locator"]) for x in run_["citations"]),
                                "found": any(at(place[x["chunk_id"]]) for x in ranked[:5]),
                                "said": said,
                            }
                        )
    finally:
        parsers.parse = original
        app.state.db.engine.dispose()
    return rows, times


def run(name: str, book: list[dict[str, Any]], rate: float, folder: Path, repeat: int) -> dict[str, Any]:
    mode, read = CONDITIONS[name]
    lab = Lab(book, rate)
    ready: dict[str, parsers.ParseResult] = {}
    usage, parse_ms, by_kind_calls = Counter(), [], Counter()
    for i, d in enumerate(book):
        started = time.perf_counter()
        result, used = read(lab, i)
        parse_ms.append((time.perf_counter() - started) * 1000)
        ready[hashlib.sha256(d["data"]).hexdigest()] = result
        usage += Counter({k: v for k, v in used.items() if isinstance(v, int)})
        by_kind_calls[d["kind"]] += int(used.get("calls", 0))
    rows, times = ask(name, book, ready, folder, repeat)
    for r in rows:
        del r["said"], r["q"]  # 예전 결과 파일과 같은 모양으로 둔다
    return {
        "mode": mode,
        **summary(rows),
        "query_ms": {"p50": quantile(times, 0.5), "p95": quantile(times, 0.95), "samples": len(times)},
        "parse_ms_per_doc": {"p50": quantile(parse_ms, 0.5), "p95": quantile(parse_ms, 0.95)},
        "peak_memory_mb": peak_mb(),
        "vl_calls": usage["calls"],
        "vl_calls_by_kind": {k: v for k, v in by_kind_calls.items() if v},
        "vl_calls_on_normal_docs": sum(by_kind_calls[k] for k in docs.NORMAL),
        "tokens_in_est": usage["tokens_in"],
        "tokens_out_est": usage["tokens_out"],
        "cost_usd_est": round((usage["tokens_in"] * PRICE["input"] + usage["tokens_out"] * PRICE["output"]) / 1e6, 5),
        "cells_reviewed_by_person": usage["human"],
        "rows": rows,
    }


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    can = [r for r in rows if r["answerable"]]
    count = Counter(r["state"] for r in rows)
    answered = [r for r in can if r["state"] in ("correct", "wrong")]
    kinds: dict[str, dict[str, int]] = {}
    for r in can:
        kinds.setdefault(r["kind"], {"correct": 0, "wrong": 0, "abstained": 0})[r["state"]] += 1
    per_doc = [
        statistics.mean(r["state"] == "correct" for r in can if r["doc"] == d) for d in sorted({r["doc"] for r in can})
    ]
    rng = random.Random(7)
    means = sorted(statistics.mean(rng.choices(per_doc, k=len(per_doc))) for _ in range(2000)) if per_doc else []
    return {
        "counts": {
            "total": len(rows),
            "answerable": len(can),
            "correct": count["correct"],
            "wrong": count["wrong"],
            "abstained": count["abstained"],
            "unsupported": count["unsupported"],
            "right_hold": count["right_hold"],
            "correct_without_other_values": sum(r["alone"] for r in rows),
        },
        "accuracy": ratio(count["correct"], len(can)),
        "accuracy_ci95_by_document": [round(means[49], 4), round(means[1949], 4)] if means else None,
        "wrong_rate": ratio(count["wrong"], len(can)),
        "abstain_rate": ratio(count["abstained"], len(can)),
        "wrong_among_answered": ratio(count["wrong"], len(answered)),
        "unsupported_rate": ratio(count["unsupported"], len(rows) - len(can)),
        "evidence_accuracy": ratio(sum(r["cited"] for r in answered), len(answered)),
        "retrieval_hit_at_5": ratio(sum(r["found"] for r in can), len(can)),
        "by_kind": kinds,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "val", "sealed"], required=True)
    parser.add_argument("--per-kind", type=int, default=4)
    parser.add_argument("--error-rate", type=float, default=0.1, help="MOCK 판독기가 값을 틀리게 읽는 비율")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--only", default=",".join(CONDITIONS))
    parser.add_argument("--one", choices=list(CONDITIONS), help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    book = docs.split(a.split, a.per_kind)
    digest = hashlib.sha256(b"".join(d["data"] for d in book)).hexdigest()
    if a.one:  # 조건 하나만 재는 자식 과정. 최대 메모리가 다른 조건과 섞이지 않는다
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            one = run(a.one, book, a.error_rate, Path(tmp), a.repeat)
        a.out.write_text(json.dumps(one), encoding="utf-8")
        return
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name in a.only.split(","):
            part = Path(tmp) / f"{name}.json"
            subprocess.run([sys.executable, __file__, *sys.argv[1:], "--one", name, "--out", str(part)], check=True)
            results[name] = json.loads(part.read_text(encoding="utf-8"))
    base = results.get("baseline")
    for name, r in results.items():
        r["against_baseline"] = route.adoptable(base["counts"], r["counts"]) if base and name != "baseline" else None
    rows = {name: r.pop("rows") for name, r in results.items()}
    out = {
        "split": a.split,
        "documents": len(book),
        "documents_sha256": digest,
        "reader": "MOCK",
        "reader_error_rate": a.error_rate,
        "external_calls": 0,
        "price_usd_per_million": PRICE,
        "note": "MOCK 조건은 정답에 오류를 섞은 응답을 썼다. 실제 모델 성능이 아니다. 토큰과 비용은 추정이다.",
        "conditions": results,
        "rows": rows,
    }
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name, r in results.items():
        n, ms = r["counts"], r["query_ms"]
        print(
            f"{name:20}{r['mode']:6} 맞음 {n['correct']:3} 틀림 {n['wrong']:3} 보류 {n['abstained']:3}"
            f" 근거없음 {n['unsupported']:2} 근거 {r['evidence_accuracy']} 검색 {r['retrieval_hit_at_5']}"
            f" ms {ms['p50']}/{ms['p95']} MB {r['peak_memory_mb']} 호출 {r['vl_calls']}"
            f" 토큰 {r['tokens_in_est']}+{r['tokens_out_est']} ${r['cost_usd_est']}"
        )


if __name__ == "__main__":
    main()
