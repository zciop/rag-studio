"""이미 쓴 자료와 문항·문서·비슷한 문서가 겹치지 않는 새 시험 자료를 만든다. 답은 실행하지 않는다.

    ko     KLUE-MRC 검증 구간 (CC BY-SA 4.0). 답이 없도록 만든 질문 포함
    en     TyDi QA 영어 GoldP 학습 구간 (Apache-2.0)
    multi  MuSiQue-Ans 검증 구간 (CC BY 4.0). 문단 2~4개를 이어야 하는 질문

지금까지 쓴 SQuAD·KorQuAD 파일의 모든 문단과 HotpotQA에서 연 행의 모든 문단을 '쓴 자료'로 본다. 제목이 같거나,
단어 8개가 이어진 조각의 10% 이상이 쓴 자료에 있는 문단은 버린다. 원문은 --out(저장소 밖)에만 쓰고 해시만 화면에 낸다.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SOURCES = {
    "ko": "f576c924f471702a6fa3369d314bea2e47545c56736f371a2adb90ed15913738",
    "en": "8139944554bcd89f6c4b167b93c9a63ec44a6d97b8caebe049061f78fcc0e786",
    "multi": "15fa63794d18a94ce12411aca6e2327e65b6e83b0b1490efab3f1962e48abf3b",
}
SEED = "rs-p4-independent-2"
RUN = 8
SHARED = 0.1
HOTPOT_OPENED = 3800
GROUP = 40


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text).casefold().strip()


def pieces(text: str) -> set[int]:
    w = norm(text).split()
    rows = [" ".join(w[i : i + RUN]) for i in range(max(1, len(w) - RUN + 1))]
    return {int.from_bytes(hashlib.blake2b(r.encode(), digest_size=8).digest()) for r in rows}


class Used:
    """이미 쓴 자료. 제목·질문·이어진 단어 조각."""

    def __init__(self) -> None:
        self.titles: set[str] = set()
        self.questions: set[str] = set()
        self.runs: set[int] = set()

    def add(self, title: str, text: str) -> None:
        self.titles.add(norm(title))
        self.runs |= pieces(text)

    def has(self, title: str, text: str) -> bool:
        mine = pieces(text)
        return norm(title) in self.titles or len(mine & self.runs) / len(mine) >= SHARED


def used(squad: Iterable[Path], hotpot: Path) -> Used:
    import studio_hotpot_audit as hp

    out = Used()
    for file in squad:
        for x in json.loads(file.read_text(encoding="utf-8"))["data"]:
            for p in x["paragraphs"]:
                out.add(x["title"], p["context"])
                out.questions |= {norm(q["question"]) for q in p["qas"]}
    for r in hp.read_rows(hotpot, HOTPOT_OPENED)[0]:
        out.questions.add(norm(r["question"]))
        for title, lines in zip(r["context"]["title"], r["context"]["sentences"], strict=True):
            out.add(title, " ".join(lines))
    return out


def order(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: hashlib.sha256(f"{SEED}:{r['id']}".encode()).hexdigest())


def one_document(rows: list[dict[str, Any]], old: Used, answers: int, absent: int, trap: int) -> dict[str, Any]:
    """문단 하나가 문서 하나. 제목마다 문단 하나만 쓴다."""
    docs: dict[str, str] = {}
    asks: list[dict[str, Any]] = []
    titles: set[str] = set()
    dropped = 0
    want = {"fact": answers, "trap": trap, "absent": absent}
    for r in order(rows):
        kinds = ("trap",) if r["impossible"] else ("fact", "absent")
        kind = next((k for k in kinds if want[k]), None)
        if kind is None or norm(r["title"]) in titles:
            continue
        if old.has(r["title"], r["context"]) or norm(r["question"]) in old.questions:
            dropped += 1
            continue
        titles.add(norm(r["title"]))
        want[kind] -= 1
        name = f"c{len(docs):04}.txt"
        if kind != "absent":  # absent는 근거 문서를 올리지 않은 질문이다
            docs[name] = r["context"]
        fact = kind == "fact"
        expected = sorted(set(r["answers"])) if fact else []
        asks.append(
            {
                "id": r["id"],
                "question": r["question"],
                "expected": expected,
                "gold": [name] if fact else [],
                "kind": kind,
                "group": norm(r["title"]),
            }
        )
    if any(want.values()):
        raise ValueError(f"겹치지 않는 문항이 모자라요: {want}")
    return {"docs": docs, "asks": asks, "dropped": dropped}


def many_documents(
    rows: list[dict[str, Any]], old: Used, answers: int, absent: int
) -> tuple[list[dict[str, Any]], int]:
    seen: dict[tuple[str, str], bool] = {}

    def stale(p: dict[str, Any]) -> bool:
        key = (p["title"], p["paragraph_text"])
        if key not in seen:
            seen[key] = old.has(*key)
        return seen[key]

    kept, dropped = [], 0
    for r in order(rows):
        if len(kept) == answers + absent:
            break
        gold = [p for p in r["paragraphs"] if p["is_supporting"]]
        if norm(r["question"]) in old.questions or any(stale(p) for p in gold):
            dropped += 1
            continue
        kept.append({**r, "paragraphs": [p for p in r["paragraphs"] if not stale(p)]})
    if len(kept) < answers + absent:
        raise ValueError(f"겹치지 않는 문항이 모자라요: {len(kept)}")
    # 정답 문서를 나눠 쓰는 문항은 한 묶음으로 센다
    parent: dict[str, str] = {}

    def root(x: str) -> str:
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x

    for r in kept:
        names = [norm(p["title"]) for p in r["paragraphs"] if p["is_supporting"]]
        for n in names[1:]:
            parent[root(n)] = root(names[0])
    ident = lambda p: hashlib.sha256((p["title"] + "\n" + p["paragraph_text"]).encode()).hexdigest()  # noqa: E731
    group = lambda r: root(norm(next(p for p in r["paragraphs"] if p["is_supporting"])["title"]))  # noqa: E731
    out = []
    size = absent * GROUP // answers
    for n in range(answers // GROUP):
        part = kept[n * GROUP : (n + 1) * GROUP]
        docs = {ident(p): p["title"] + "\n" + p["paragraph_text"] for r in part for p in r["paragraphs"]}
        asks = [
            {
                "id": r["id"],
                "question": r["question"],
                "expected": sorted({r["answer"], *r["answer_aliases"]}),
                "gold": sorted(ident(p) for p in r["paragraphs"] if p["is_supporting"]),
                "kind": r["id"].split("__")[0],
                "group": group(r),
            }
            for r in part
        ]
        here = {norm(t.split("\n", 1)[0]) for t in docs.values()}
        for r in kept[answers + n * size : answers + (n + 1) * size]:
            if not here & {norm(p["title"]) for p in r["paragraphs"] if p["is_supporting"]}:
                q = {"id": r["id"], "question": r["question"], "expected": [], "gold": [], "kind": "absent"}
                asks.append({**q, "group": group(r)})
        out.append({"docs": docs, "asks": asks})
    return out, dropped


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--ko", type=Path, required=True)
    p.add_argument("--en", type=Path, required=True)
    p.add_argument("--multi", type=Path, required=True)
    p.add_argument("--squad", type=Path, nargs="+", required=True, help="이미 쓴 SQuAD 형식 파일")
    p.add_argument("--hotpot", type=Path, required=True, help="이미 쓴 HotpotQA 캐시 폴더")
    p.add_argument("--out", type=Path, required=True, help="저장소 밖의 새 폴더")
    a = p.parse_args()
    for name, want in SOURCES.items():
        if hashlib.sha256(getattr(a, name).read_bytes()).hexdigest() != want:
            raise ValueError(f"{name} 파일이 적어 둔 해시와 달라요")
    parquet = importlib.import_module("pyarrow.parquet")
    old = used(a.squad, a.hotpot)
    ko = [
        {**r, "id": r["guid"], "impossible": r["is_impossible"], "answers": r["answers"]["text"]}
        for r in parquet.read_table(a.ko).to_pylist()
    ]
    en = [
        {**r, "impossible": False, "answers": r["answers"]["text"]}
        for r in parquet.read_table(a.en).to_pylist()
        if r["id"].startswith("english")
    ]
    multi = [json.loads(x) for x in a.multi.read_text(encoding="utf-8").splitlines()]
    one = {"ko": one_document(ko, old, 400, 150, 150), "en": one_document(en, old, 400, 300, 0)}
    many, dropped = many_documents(multi, old, 800, 360)
    a.out.mkdir(parents=True, exist_ok=True)
    for name, books, out in (
        *((k, [{x: v[x] for x in ("docs", "asks")}], v["dropped"]) for k, v in one.items()),
        ("multi", many, dropped),
    ):
        body = json.dumps(books, ensure_ascii=False, sort_keys=True).encode()
        (a.out / f"{name}.json").write_bytes(body)
        asks = [q for b in books for q in b["asks"]]
        shape = {
            "set": name,
            "sha256": hashlib.sha256(body).hexdigest(),
            "documents": sum(len(b["docs"]) for b in books),
            "answerable": sum(bool(q["expected"]) for q in asks),
            "unanswerable": sum(not q["expected"] for q in asks),
            "groups": len({q["group"] for q in asks}),
            "dropped_as_used": out,
        }
        print(json.dumps(shape))


if __name__ == "__main__":
    main()
