"""P2-01b 독해 게이트: 점수 → 답변/보류 결정, span 문장 선택, 추출형 답과의 결합(모델 호출 없음)."""

from __future__ import annotations

import pytest

from rag_studio.runtime import generate as gen
from rag_studio.runtime import reader_gate as gate

TEXT = "직원은 매년 15일의 연차 유급휴가를 받는다. 신청은 하루 전까지 한다."
EV = [
    gen.EvidenceItem("c1", TEXT),
    gen.EvidenceItem("c2", "회식비는 팀별로 월 10만 원까지 지원한다."),
]
POLICY = gate.ReaderPolicy(language="ko", model="test-reader", score="margin", threshold=1.0)


def test_qa_score_kinds():
    assert gate.qa_score("margin", span_logit=4.0, null_logit=-1.5, p_null=0.2) == 5.5
    assert gate.qa_score("span", span_logit=4.0, null_logit=-1.5, p_null=0.2) == 4.0
    assert gate.qa_score("p_ans", span_logit=4.0, null_logit=-1.5, p_null=0.2) == pytest.approx(0.8)
    with pytest.raises(ValueError):
        gate.qa_score("logit", span_logit=1.0, null_logit=0.0, p_null=0.5)


def test_decide_uses_the_highest_score_and_is_inclusive():
    opened = gate.decide([0.2, 1.0, -3.0], 1.0)
    assert opened.open and opened.score == 1.0 and opened.best_index == 1
    closed = gate.decide([0.2, 0.99], 1.0)
    assert not closed.open and closed.best_index == 1
    empty = gate.decide([], 1.0)
    assert not empty.open and empty.best_index is None and empty.score == float("-inf")
    assert empty.note()["score"] is None  # JSON에 무한대를 남기지 않는다


def test_sentence_for_span():
    start = TEXT.index("15일")
    assert gate.sentence_for_span(TEXT, start, start + len("15일")) == "직원은 매년 15일의 연차 유급휴가를 받는다."
    assert gate.sentence_for_span(TEXT, -1, 3) == ""
    assert gate.sentence_for_span(TEXT, 5, 5) == ""
    assert gate.sentence_for_span(TEXT, 0, len(TEXT) + 1) == ""


def test_closed_gate_abstains_even_when_extractive_would_answer():
    question = "연차 휴가는 1년에 며칠인가요?"
    assert gen.extractive(question, EV, 3, 0.5).status == "answered"  # 게이트 없이는 답한다
    result, decision = gate.gated_extractive(question, EV, [0.4, 0.1], POLICY)
    assert not decision.open and decision.best_index == 0
    assert result.status == "abstained" and result.answer is None and result.citations == []
    assert result.notes["kind"] == "reader_gate" and result.notes["open"] is False


def test_open_gate_adds_reader_span_sentence_first_and_dedupes():
    question = "연차 휴가는 1년에 며칠인가요?"
    start = TEXT.index("15일")
    span = (start, start + len("15일"))
    result, decision = gate.gated_extractive(question, EV, [3.0, 0.2], POLICY, [span, None])
    assert decision.open and decision.best_index == 0
    assert result.status == "answered" and result.notes["reader_sentence"] is True
    assert (result.answer or "").startswith("직원은 매년 15일의 연차 유급휴가를 받는다.")
    assert (result.answer or "").count("15일") == 1  # 추출형 문장과 겹치면 한 번만
    assert result.citations == ["c1"] and result.support == {"c1": ["c1"]}


def test_open_gate_with_span_only_answer_when_extractive_abstains():
    question = "휴가 일수는?"  # 핵심어 겹침이 기준(0.5)에 못 미쳐 추출형은 보류한다
    assert gen.extractive(question, EV, 3, 0.5).status == "abstained"
    start = TEXT.index("15일")
    result, decision = gate.gated_extractive(question, EV, [2.0, 0.0], POLICY, [(start, start + len("15일")), None])
    assert decision.open and result.status == "answered"
    assert result.answer == "직원은 매년 15일의 연차 유급휴가를 받는다." and result.citations == ["c1"]


def test_cross_encoder_gate_without_spans_keeps_extractive_answer():
    question = "연차 휴가는 1년에 며칠인가요?"
    result, decision = gate.gated_extractive(question, EV, [2.5, 0.1], POLICY)
    plain = gen.extractive(question, EV, 3, 0.5)
    assert decision.open and result.status == "answered"
    assert result.answer == plain.answer and result.citations == plain.citations
    assert result.notes["kind"] == "reader_gate" and result.notes["reader_sentence"] is False


def test_answer_is_capped_at_max_sentences():
    text = "가격은 만 원이다. 배송은 이틀 걸린다. 교환은 일주일 안에 된다. 환불은 가능하다."
    ev = [gen.EvidenceItem("c1", text)]
    question = "가격은 얼마이고 배송은 며칠 걸리고 교환은 언제 되나요?"
    start = text.index("만 원")
    result, decision = gate.gated_extractive(question, ev, [5.0], POLICY, [(start, start + 3)], max_sentences=2)
    assert decision.open and result.status == "answered"
    assert len(gen.split_sentences(result.answer or "")) <= 2


def test_multi_chunk_evidence_does_not_use_span_sentence():
    item = gen.EvidenceItem("c1", TEXT, members=(("c1", TEXT), ("c9", "신청은 하루 전까지 한다.")))
    question = "연차 휴가는 1년에 며칠인가요?"
    start = TEXT.index("15일")
    result, decision = gate.gated_extractive(question, [item], [5.0], POLICY, [(start, start + 2)])
    assert decision.open and result.status == "answered" and result.notes["reader_sentence"] is False
    assert result.citations == ["c1"] and result.support == {"c1": ["c1"]}


def test_length_mismatch_is_rejected():
    with pytest.raises(ValueError):
        gate.gated_extractive("연차?", EV, [1.0], POLICY)
    with pytest.raises(ValueError):
        gate.gated_extractive("연차?", EV, [1.0, 2.0], POLICY, spans=[None])


def test_policies_cover_measured_languages_only():
    assert set(gate.POLICIES) == {"ko", "en"}
    ko, en = gate.policy_for("ko"), gate.policy_for("en")
    assert (ko.score, ko.threshold) == ("logit", 1.026) and ko.sentence_model is not None
    assert (en.score, en.threshold) == ("margin", 6.33) and en.sentence_model is None
    with pytest.raises(ValueError):
        gate.policy_for("fr")
    with pytest.raises(ValueError):
        gate.ReaderPolicy(language="ko", model="m", score="bogus", threshold=1.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        gate.ReaderPolicy(language="ko", model="m", score="margin", threshold=float("nan"))
