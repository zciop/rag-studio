"""읽기 방법 비교(application/reader_compare)의 추천이 문서에 그린 값으로 물었을 때도 맞는지 잰다.

- 추천은 제품과 같이 자료에서 만든 문항으로 고른다. 그 문항에는 표를 되살린 읽기가 만든 것이 섞여 있어 치우칠 수 있다.
- 그래서 따로, 문서를 그릴 때 정한 값과 문항(studio_recovery_docs)으로 읽기마다 다시 잰다. 이 정답은 추천에 쓰지 않는다.
- 문서는 난수로 지은 합성 PDF다. 실제 문서의 성능이 아니다. 외부 호출은 없다.

실행: python scripts/studio_reader_check.py --seed 이름 --out result.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import studio_recovery_docs as docs  # noqa: E402

from rag_studio.application import auto_design, pipelines, reader_compare  # noqa: E402
from rag_studio.runtime import engine, local_runner, question_design  # noqa: E402
from rag_studio.runtime.chunking import ChunkConfig  # noqa: E402

SETS = {
    "ruled": ("ruled",) * 8,
    "borderless": ("borderless",) * 8,
    "continued": ("continued",) * 8,
    "columns": ("columns",) * 8,
    "text": ("text",) * 8,
    "mixed": ("ruled", "borderless", "continued", "columns", "text") * 2,
}
COUNTS = ("right", "mixed", "wrong", "held", "unsupported", "refused")


def check(kinds: Sequence[str], seed: str) -> dict[str, Any]:
    items, truth = [], []
    for i, kind in enumerate(kinds):
        d = docs.document(kind, f"{seed}{i}")
        items.append(reader_compare.Target(f"r{i}", f"d{i}", d["name"], d["title"], f"g{i}", "pdf.pypdf", d["data"]))
        truth += [
            question_design.Draft(q["question"], q["answer"], "table" if q["answer"] else "unanswerable", (), f"g{i}")
            for q in d["questions"]
        ]
    raw = local_runner.bm25_spec("multilingual")
    next(n for n in raw["nodes"] if n["type"] == "answer.extractive")["params"]["tables"] = True
    spec = pipelines.parse_spec(raw)
    drawn: list[dict[str, Any]] = []

    def run(corpus: Sequence[engine.ChunkRecord], drafts: Any, spans: Any) -> dict[str, Any]:
        runner = local_runner.Runner(spec, local_runner.build(spec, list(corpus)))
        drawn.append(auto_design.measure(runner, truth, spans))
        return auto_design.measure(runner, drafts, spans)

    got = reader_compare.compare(items, ChunkConfig(), [], {}, run)
    rows = [r for r in got["rows"] if "measured" in r]
    picked, why = auto_design.pick(rows, got["current"])
    by = {r["id"]: {k: m[k] for k in COUNTS} for r, m in zip(rows, drawn, strict=True)}
    base, new = by[got["current"]], by[picked]
    return {
        "documents": len(items),
        "made_questions": {"answerable": got["answerable"], "all": got["questions"], "origin": got["origin"]},
        "by_made_questions": {r["id"]: {k: r["measured"][k] for k in COUNTS} for r in rows},
        "picked": picked,
        "decision": why,
        "drawn_questions": len(truth),
        "by_drawn_values": by,
        # 추천을 따랐을 때 그린 값 기준으로 더 맞히고 오답은 늘지 않았는지. 지금 읽기를 유지했으면 판단하지 않는다.
        "held_up": None
        if picked == got["current"]
        else new["right"] > base["right"] and all(new[k] <= base[k] for k in ("wrong", "unsupported")),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--seed", required=True)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    out = {
        "kind": "LOCAL",
        "documents": "합성 PDF(실제 문서가 아님)",
        "seed": a.seed,
        "external_calls": 0,
        "sets": {name: check(kinds, f"{a.seed}-{name}-") for name, kinds in SETS.items()},
    }
    text = json.dumps(out, ensure_ascii=False, indent=1) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8", newline="\n")
    print(text)


if __name__ == "__main__":
    main()
