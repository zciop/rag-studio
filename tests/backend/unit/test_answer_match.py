"""정답 숫자가 들어 있기만 한 답을 맞음으로 세지 않는다."""

from __future__ import annotations

import pytest

from rag_studio.runtime import answer_metrics
from rag_studio.runtime import failure_case as fc
from rag_studio.runtime.answer_match import contains, grade


@pytest.mark.parametrize(
    ("answer", "reference", "question", "want"),
    [
        ("서울 매출은 30억원이다.", "30억원", "서울 매출은?", "right"),
        ("서울 30, 부산 45, 대구 12", "30", "서울 매출은?", "mixed"),
        ("부산 45", "30", "서울 매출은?", "wrong"),
        ("1,230건", "30", "몇 건?", "wrong"),
        ("2025년 3월 2일 기준 매출은 30억원이다.", "30억원", "매출은?", "right"),  # 날짜는 다른 값이 아니다
        ("B5 칸의 값 30", "30", "매출은?", "right"),  # 칸 주소도 값이 아니다
        ("3분기 매출은 30이다 [2]", "30", "매출은?", "right"),
        ("2019년에 세웠고 2021년에 옮겼다", "2019년", "언제 세웠나?", "right"),
        ("Revenue was 30, costs were 12.", "30", "What was revenue?", "mixed"),
        ("30 of the 80 sites passed", "30", "How many of the 80 sites passed?", "right"),  # 질문에 있는 수
        ("The cathedral opened", "cat", "Which animal?", "wrong"),  # 단어의 일부
        ("클라우드 부문입니다", "클라우드", "", "right"),
        ("", "30", "", "wrong"),
        ("30", None, "", None),
    ],
)
def test_grade(answer, reference, question, want):
    assert grade(answer, reference, question) == want


def test_key_fact_is_not_found_inside_a_longer_number():
    assert not contains("모두 1,230건", "30건") and not contains("130건", "30건") and contains("모두 30 건", "30건")
    got = answer_metrics.extra_values("", "모두 1,230건", "1,230건", True, "answered", None, ["30건"])
    assert got["key_fact_recall"].value == 0


def test_value_match_ignores_the_numbers_a_table_answer_was_computed_from():
    args = ("합계는?", "75\n계산: 30 + 45", "75", True, "answered", None, ())
    assert answer_metrics.extra_values(*args)["answer_value_match"].value == 0
    assert answer_metrics.extra_values(*args, "75")["answer_value_match"].value == 1


def test_mixed_answer_is_not_counted_as_right():
    f = fc.Facts("서울 매출은?", True, "30", "서울 30, 부산 45", "answered")
    assert fc.outcome(f) == "mixed" and fc.right(f) is False
    assert {"answer_matches", "other_values_said"} <= {o.code for o in fc.observe(f) if o.ok is False}
    assert fc.outcome(fc.Facts("서울 매출은?", True, "30", "서울 30, 부산 45", "answered", human=1.0)) == "right"
    held = fc.Facts("서울 매출은?", True, "30", None, "abstained")
    assert fc.outcome(held) == "held", "보류를 맞음으로 세지 않는다"
