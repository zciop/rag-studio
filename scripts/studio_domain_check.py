"""분야 추정(runtime/domain_profile)을 규칙을 만들 때 보지 않은 자료로 한 번 잰다. 외부 호출과 내려받기는 없다.

이름표는 자료 묶음 단위다: FinQA·TAT-QA의 보고서 글은 재무, 이 저장소의 docs/*.md는 기술 문서다.
문서 하나하나를 사람이 확인한 이름표가 아니므로 '맞음'은 묶음 이름표와 같다는 뜻이다.

실행: python scripts/studio_domain_check.py --finqa finqa_test.json --tatqa tatqa_dev.json --out result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from rag_studio.runtime import domain_profile

ROOT = Path(__file__).parents[1]


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(mid - half, 3), round(mid + half, 3)]


def finqa(path: Path) -> dict[str, str]:
    """쪽마다 문서 하나. 같은 쪽을 묻는 문항이 여럿이면 한 번만 센다."""
    out = {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        out[row["filename"]] = "\n".join([*row["pre_text"], *row["post_text"]])
    return out


def tatqa(path: Path) -> dict[str, str]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {r["table"]["uid"]: "\n".join(p["text"] for p in r["paragraphs"]) for r in rows}


def measure(documents: dict[str, str], expected: str) -> dict[str, Any]:
    got = Counter(domain_profile.estimate(t)["domain"] for t in documents.values())
    n, right, unknown = len(documents), got[expected], got[domain_profile.UNKNOWN]
    decided = n - unknown
    return {
        "expected": expected,
        "documents": n,
        "right": right,
        "unknown": unknown,
        "other": decided - right,
        "by_domain": dict(got.most_common()),
        "right_when_decided": round(right / decided, 3) if decided else None,
        "recall": round(right / n, 3) if n else None,
        "recall_95": wilson(right, n),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--finqa", type=Path)
    p.add_argument("--tatqa", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    out: dict[str, Any] = {"mode": "LOCAL", "rule_version": domain_profile.VERSION, "sets": {}, "files": {}}
    for name, path, load in (("finqa", a.finqa, finqa), ("tatqa", a.tatqa, tatqa)):
        if path:
            out["sets"][name] = measure(load(path), "finance")
            out["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    pages = sorted([*(ROOT / "docs").glob("*.md"), *(ROOT / "docs/en").glob("*.md")])
    out["sets"]["repository_docs"] = measure({x.name + x.parent.name: x.read_text("utf-8") for x in pages}, "technical")
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
