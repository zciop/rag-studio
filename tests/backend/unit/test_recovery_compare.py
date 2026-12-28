"""무료 비교 실행기: 자료가 갈리고, 채점이 보류·근거 없는 답·다른 값을 섞은 답을 구분하는지 본다."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import studio_recovery_compare as compare  # pyright: ignore[reportMissingImports]
import studio_recovery_docs as docs  # pyright: ignore[reportMissingImports]


def test_splits_do_not_share_documents():
    seen = {n: {hashlib.sha256(d["data"]).hexdigest() for d in docs.split(n, 1)} for n in ("dev", "val", "sealed")}
    assert all(len(x) == 9 for x in seen.values())
    assert not (seen["dev"] & seen["val"] | seen["dev"] & seen["sealed"] | seen["val"] & seen["sealed"])


def test_judge_separates_wrong_held_and_unsupported():
    q = {"question": "2023 value?", "answer": "1,200"}
    none = {"question": "2023 value?", "answer": None}
    assert compare.judge(q, "It was 1200.", "answered") == "correct"
    assert compare.judge(q, "It was 12,000.", "answered") == "wrong"
    assert compare.judge(q, None, "abstained") == "abstained"
    assert compare.judge(none, "It was 5.", "answered") == "unsupported"
    assert compare.judge(none, None, "abstained") == "right_hold"


def test_an_answer_that_also_states_other_values_is_counted_apart():
    q = {"question": "2023 value?", "answer": "1,200"}
    assert compare.only_answer(q, "1,200\n표의 칸: B5 1,200")
    assert not compare.only_answer(q, "A moved 1,200 and B moved 900 in 2023.")
