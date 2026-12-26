"""스캔 표 20쪽 자료와 채점기: 고정한 해시, 정답 그대로면 만점, 부호·자리가 틀리면 감점."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import studio_scan_tables as scan  # noqa: E402  # pyright: ignore[reportMissingImports]


def perfect(page: dict[str, Any]) -> dict[str, Any]:
    width = len({tuple(c["column"]) for c in page["cells"]})
    heads = [["구분"] * page["label_columns"] + ["제목"] * width for _ in range(page["header_rows"])]
    rows = []
    for i in range(0, len(page["cells"]), width):
        line = page["cells"][i : i + width]
        rows.append([*([""] * (page["label_columns"] - 1)), line[0]["row"][-1], *(c["value"] for c in line)])
    return {"page": page["page"], "rows": heads + rows}


def test_fixed_files_have_twenty_pages_and_about_two_hundred_cells():
    gold = scan.check()
    assert len(gold["pages"]) == 20 and gold["cells"] == sum(len(p["cells"]) for p in gold["pages"]) == 240
    assert all(len(p["questions"]) == 2 for p in gold["pages"])


def test_score_counts_cells_and_shape():
    gold = scan.check()
    read = {"pages": [perfect(p) for p in gold["pages"]]}
    full = scan.score(gold, read)
    assert full["cell_accuracy"] == 1.0 and full["shape_match"] == 20
    minus = next(p for p in gold["pages"] if any(c["value"].startswith("△") for c in p["cells"]))
    rows = read["pages"][minus["page"] - 1]["rows"]
    at = next((r, c) for r, row in enumerate(rows) for c, x in enumerate(row) if x.startswith("△"))
    rows[at[0]][at[1]] = rows[at[0]][at[1]].removeprefix("△")  # 음수 표시를 놓치면 틀린 값이다
    del read["pages"][-1]  # 읽지 못한 쪽은 모두 틀림
    assert scan.score(gold, read)["right"] == 240 - 1 - len(gold["pages"][-1]["cells"])


def test_same_labels_in_two_groups_are_matched_in_order():
    gold = scan.check()
    page = next(p for p in gold["pages"] if p["label_columns"] == 2 and p["cells"][0]["row"][1] == "조립")
    got = scan.score({"pages": [page]}, {"pages": [perfect(page)]})
    assert got["right"] == got["cells"]
