from rag_studio.runtime import focused_answer, generate


def test_focus_and_span_validation():
    ev = [
        generate.EvidenceItem("a", "연차 휴가 일수는 15일이다. 퇴직 안내는 별도 문서에 있다."),
        generate.EvidenceItem("b", "주차장은 지하에 있다."),
    ]
    selected = focused_answer.focus("연차 휴가 일수는?", ev)
    assert selected and selected[0].chunk_id == "a"
    assert focused_answer.parse("15일 [1]", selected).answer == "15일"
    assert focused_answer.parse("30일 [1]", selected).status == "error"
    assert focused_answer.parse("15일 [9]", selected).status == "error"
    assert focused_answer.parse("근거 부족", selected).status == "abstained"


def test_unique_span_recovery_does_not_override_explicit_invalid_citation():
    ev = [
        generate.EvidenceItem("a", "연차 휴가는 15일입니다."),
        generate.EvidenceItem("b", "신청은 하루 전입니다."),
    ]
    result = focused_answer.resolve_unique_span("15일", ev)
    assert result.status == "answered" and result.citations == ["a"]
    assert result.notes["citation_origin"] == "unique_literal_match"
    assert focused_answer.resolve_unique_span("15일 [2]", ev).status == "error"
    assert focused_answer.resolve_unique_span("15일 [99]", ev).status == "error"
    assert focused_answer.resolve_unique_span("30일", ev).status == "error"
    ambiguous = [*ev, generate.EvidenceItem("c", "15일 이후입니다.")]
    assert focused_answer.resolve_unique_span("15일", ambiguous).status == "error"
    assert focused_answer.resolve_unique_span("근거 부족", ev).status == "abstained"


def test_recovery_rejects_malformed_numeric_citation():
    ev = [generate.EvidenceItem("a", "정답은 15일 [99 입니다.")]
    assert focused_answer.resolve_unique_span("15일 [99", ev).status == "error"
