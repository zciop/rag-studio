"""질문이 가리킨 문서의 근거만 쓴다. 가리킨 문서가 없으면 비슷한 문서의 값으로 답하지 않는다."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rag_studio.runtime import answer_policy, answering, document_scope, engine
from rag_studio.runtime import generate as gen
from rag_studio.runtime.bm25 import BM25Index
from rag_studio.runtime.tokenize import get_tokenizer

KO = {
    "a.md": "# 제12물류센터 운영 보고\n야간 근무 인원은 31명이다.\n지게차는 7대를 보유하고 있다.",
    "b.md": "# 제48물류센터 운영 보고\n야간 근무 인원은 95명이다.",
}
EN = {
    "a.md": "# Site 12 brief\nTechnicians closed 31 work orders.",
    "b.md": "# Site 48 brief\nTechnicians closed 95 work orders.",
}


def art(docs: dict[str, str]) -> engine.Artifacts:
    corpus = {
        f"c{i}": engine.ChunkRecord(f"c{i}", text, {"document_id": f"d{i}", "document": name, "seq": 0})
        for i, (name, text) in enumerate(docs.items())
    }
    index = BM25Index.build(list(corpus), [c.text for c in corpus.values()], get_tokenizer("multilingual"))
    return engine.Artifacts("h", bm25={"i": index}, corpus=corpus)


def ask(question: str, docs: dict[str, str], seen: list[int] | None = None, pull: bool = True) -> gen.GenResult:
    a = art(docs)
    ids = list(a.corpus) if seen is None else [f"c{i}" for i in seen]
    evidence = [gen.EvidenceItem(c, a.corpus[c].text) for c in ids]
    p: Any = SimpleNamespace(
        evidence_k=5,
        max_sentences=3,
        min_overlap=0.34,
        deduplicate=False,
        rare_terms=False,
        tables=False,
        reader_gate="off",
    )
    return answering.portable(question, evidence, p, lambda _: pytest.fail("판독기를 쓰지 않는다"), art=a, pull=pull)


@pytest.mark.parametrize(
    ("question", "docs", "right", "other"),
    [
        ("제48물류센터의 야간 근무 인원은 몇 명인가요?", KO, "95", "31"),
        ("48물류센터 야간 근무 인원은?", KO, "95", "31"),
        ("How many work orders were closed at Site 12?", EN, "31", "95"),
    ],
)
def test_only_the_named_document_is_used(question, docs, right, other):
    out = ask(question, docs)
    assert out.status == "answered" and right in (out.answer or "") and other not in (out.answer or "")


def test_named_document_is_found_even_if_the_search_missed_it():
    assert "95" in (ask("제48물류센터의 야간 근무 인원은 몇 명인가요?", KO, seen=[0]).answer or "")
    filtered = ask("제48물류센터의 야간 근무 인원은 몇 명인가요?", KO, seen=[0], pull=False)
    assert filtered.status == "abstained", "거른 자료를 다시 가져오지 않는다"


def test_value_that_only_another_document_has_is_not_given():
    out = ask("제48물류센터는 지게차를 몇 대 보유하고 있나요?", KO)
    assert out.status == "abstained" and out.answer is None


def test_document_that_does_not_exist():
    out = ask("How many work orders were closed at Site 77?", EN)
    assert out.status == "abstained" and out.notes["absent_document"] == "Site 77"
    mentioned = {**EN, "c.md": "# Summary\nSite 77 closed 12 work orders."}
    assert "12" in (ask("How many work orders were closed at Site 77?", mentioned).answer or "")


def test_unnumbered_titles_are_narrowed_only_when_one_matches():
    docs = {"알파 설명서.md": "보증 기간은 2년이다.", "베타 설명서.md": "보증 기간은 5년이다."}
    a = art(docs)
    assert document_scope.find("베타 설명서의 보증 기간은?", a).documents == {"d1"}
    assert not document_scope.find("알파 설명서와 베타 설명서의 보증 기간은?", a).documents
    assert not document_scope.find("보증 기간은?", a).documents
    assert not document_scope.find("베타 버전의 기간은?", a).documents


def test_similar_titles_with_different_content_are_not_narrowed():
    """백과 항목처럼 제목만 비슷한 문서. 질문에 나온 이름은 답이 있는 문서로 이어지는 단서라 찾은 근거를 버리지 않는다."""
    docs = {
        "p1.txt": "American Airlines Shuttle\nThe shuttle serves Logan International Airport in Boston since 1961.",
        "p2.txt": "American Airlines Center\nThe arena in Dallas seats 20,000 people for basketball games.",
        "p3.txt": "Logan International Airport\nLogan is the largest airport in New England and opened in 1923.",
    }
    question = "What airport serviced by American Airlines Shuttle is the largest airport in New England?"
    a = art(docs)
    scope, kept, held = answering.scoped(
        question, [gen.EvidenceItem(c, r.text) for c, r in a.corpus.items()], a, 5, pull=True
    )
    assert not scope.documents and held is None
    assert [e.chunk_id for e in kept] == list(a.corpus), "검색이 찾은 근거가 모두 답변 단계로 간다"


@pytest.mark.parametrize(
    "question", ["2025년 매출은?", "상위 12개 항목은?", "Name the top 12 sites", "3월 12일 일정은?"]
)
def test_years_counts_and_dates_are_not_document_names(question):
    scope = document_scope.find(question, art(KO | {f"en-{k}": v for k, v in EN.items()}))
    assert not scope.documents and scope.absent is None


def test_quantity_questions_need_a_quantity():
    e = [gen.EvidenceItem("c", "The night crew is led by the depot manager.")]
    on = frozenset({answer_policy.ASKED_QUANTITY})
    out = gen.extractive("How many people are in the night crew?", e, rules=on)
    assert out.status == "abstained" and out.notes["needs"] == "quantity"
    spelled = [gen.EvidenceItem("c", "The night crew has seven people.")]
    assert gen.extractive("How many people are in the night crew?", spelled, rules=on).status == "answered"


def test_formula_that_could_not_be_read_is_not_answered():
    ask_ = "What is the formula for the load index?"
    on = frozenset({answer_policy.ASKED_FORMULA})
    unread = [gen.EvidenceItem("c", "The load index formula S = å a ´ b")]
    title = [gen.EvidenceItem("c", "Load index formula report")]
    for e in (unread, title):
        out = gen.extractive(ask_, e, rules=on)
        assert out.status == "abstained" and out.notes["needs"] == "formula"
    ok = [gen.EvidenceItem("c", "The load index formula is R = 2 * P / T.")]
    assert "R = 2 * P / T" in (gen.extractive(ask_, ok, rules=on).answer or "")
