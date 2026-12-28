"""새 시험 자료에는 이미 쓴 문서·질문·비슷한 문서가 들어가지 않는다."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import studio_independent as ind  # noqa: E402  # pyright: ignore[reportMissingImports]

LONG = (
    "The old lighthouse on the northern cape was repaired twice before the harbour board closed it for good in spring."
)


def row(i: int, **more: Any) -> dict[str, Any]:
    text = f"Record {i} describes orchard number {i} where workers picked apples on day {i} of the season."
    base = {"id": f"r{i}", "title": f"Orchard {i}", "context": text, "question": f"What is record {i}?"}
    return {**base, "answers": ["apples"], "impossible": False, **more}


def old() -> ind.Used:
    out = ind.Used()
    out.add("Northern Cape", LONG)
    out.questions.add(ind.norm("Who closed it?"))
    return out


@pytest.mark.parametrize(
    "stale",
    [
        {"title": "northern  cape!"},  # 제목이 같다
        {"context": "Intro added. " + LONG + " And an ending."},  # 문장을 덧붙인 비슷한 문서
        {"question": "who closed it"},  # 질문이 같다
    ],
)
def test_used_material_is_left_out(stale: dict[str, Any]):
    rows = [row(i) for i in range(6)] + [row(99, **stale)]
    out = ind.one_document(rows, old(), 3, 3, 0)
    assert "r99" not in {q["id"] for q in out["asks"]}
    absent = [q for q in out["asks"] if q["kind"] == "absent"]
    assert len(absent) == 3 and len(out["docs"]) == 3 and all(not q["expected"] and not q["gold"] for q in absent)


def test_too_few_unused_questions_is_an_error():
    with pytest.raises(ValueError):
        ind.one_document([row(0), row(1, title="Northern Cape")], old(), 2, 0, 0)


def test_multi_step_gold_must_be_new_and_used_distractors_are_removed():
    def para(title: str, text: str, gold: bool) -> dict[str, Any]:
        return {"title": title, "paragraph_text": text, "is_supporting": gold}

    def ask(i: int, first: str) -> dict[str, Any]:
        own = [para(first, f"{first} text {i}", True), para(f"B{i}", f"second step {i}", True)]
        rest = [para("Northern Cape", LONG, False)]
        q = {"id": f"2hop__{i}", "question": f"q {i}", "answer": "a", "answer_aliases": ["b"]}
        return {**q, "paragraphs": own + rest}

    rows = [ask(i, f"A{i}") for i in range(ind.GROUP)] + [ask(99, "Northern Cape")]
    books, _ = ind.many_documents(rows, old(), ind.GROUP, 0)
    asks = books[0]["asks"]
    assert len(asks) == ind.GROUP and "2hop__99" not in {q["id"] for q in asks}
    assert all(LONG not in d for d in books[0]["docs"].values())
    assert all(len(q["gold"]) == 2 and q["expected"] == ["a", "b"] for q in asks)
