"""흔한 낱말만 겹친 근거로 답하지 않고, 관련 없는 문서의 문장을 답에 덧붙이지 않는다."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rag_studio.runtime import answering, engine
from rag_studio.runtime import generate as gen
from rag_studio.runtime.bm25 import BM25Index
from rag_studio.runtime.tokenize import get_tokenizer

EN = "Harvest record {i}: the research group in the country counted wheat field number {i} during the survey."
KO = "수확 기록 {i}: 국가 연구 기관이 조사에서 밀밭 {i}곳의 면적을 확인했다."


def art(texts: list[str], tokenizer: str = "multilingual") -> engine.Artifacts:
    corpus = {
        f"c{i}": engine.ChunkRecord(f"c{i}", t, {"document_id": f"d{i}", "document": f"f{i}.txt", "seq": 0})
        for i, t in enumerate(texts)
    }
    index = BM25Index.build(list(corpus), [c.text for c in corpus.values()], get_tokenizer(tokenizer))
    return engine.Artifacts("h", bm25={"i": index}, corpus=corpus)


def ask(question: str, a: engine.Artifacts, **rules: bool) -> gen.GenResult:
    index = a.bm25["i"]
    evidence = [gen.EvidenceItem(c, a.corpus[c].text) for c, _ in index.search(question, 5)]
    p: Any = SimpleNamespace(
        evidence_k=5,
        max_sentences=3,
        min_overlap=0.34,
        deduplicate=False,
        rare_terms=False,
        tables=False,
        reader_gate="off",
        **rules,
    )
    return answering.portable(question, evidence, p, lambda _: pytest.fail("판독기를 쓰지 않는다"), art=a)


@pytest.mark.parametrize(
    ("line", "question", "missing"),
    [
        (EN, "Which research group in the country discovered penicillin mould?", "penicillin"),
        (KO, "국가 연구 기관이 조사에서 발견한 공룡 화석은?", "공룡"),
    ],
)
def test_shared_common_words_are_not_evidence(line, question, missing):
    a = art([line.format(i=i) for i in range(100, 180)])
    out = ask(question, a, other_topic=True)
    assert out.status == "abstained" and out.answer is None
    assert missing in out.notes["missing_terms"] and missing in out.notes["reason"]


def test_answer_is_kept_when_the_distinctive_word_is_there():
    lines = [EN.format(i=i) for i in range(100, 180)]
    lines.append("The research group in the country discovered penicillin mould in 1928.")
    out = ask("Which research group in the country discovered penicillin mould?", art(lines), other_topic=True)
    assert out.status == "answered" and "1928" in (out.answer or "")


def test_small_collections_do_not_decide_which_words_are_rare():
    few = art([EN.format(i=1), EN.format(i=2)])
    out = ask("Which research group in the country discovered penicillin mould?", few, other_topic=True)
    assert out.status == "answered"


def test_much_weaker_sentence_from_another_document_is_not_added():
    a = art(
        [
            "The Kestrel bridge near Dunmore harbour opened in 1931 after a long delay.",
            "A bridge in the valley opened to walkers last spring.",
            "Tickets are sold at the gate.",
        ]
    )
    out = ask("When was the Kestrel bridge near Dunmore harbour opened?", a)
    assert out.answer == a.corpus["c0"].text and out.citations == ["c0"]


def test_second_document_of_a_two_step_question_is_kept():
    """답이 둘째 문서에 있고 조금 약하게 맞는 질문. 조금 약하다고 버리면 정답 근거를 잃는다."""
    a = art(
        [
            "Squadron logo: the emblem is a Banshee, an Irish mythology figure foretelling death.",
            "A banshee is a figure in Irish mythology who heralds the death of a family member.",
            "Tickets are sold at the gate.",
        ]
    )
    out = ask("The logo figure of Irish mythology foretells the death of what?", a)
    assert set(out.citations) == {"c0", "c1"} and "family member" in (out.answer or "")


def test_same_statement_about_another_subject_is_not_added():
    line = "The {} Branch sold {} bicycles in the spring season."
    a = art([line.format("Cedar", 4), line.format("Maple", 3), "Tickets are sold at the gate."])
    out = ask("How many bicycles did the Cedar Branch sell in the spring season?", a)
    assert out.answer == a.corpus["c0"].text and out.citations == ["c0"]


def test_each_document_is_kept_when_the_question_asks_about_both():
    a = art(
        ["The Kestrel bridge opened in 1931.", "The Plover tunnel opened in 1954.", "Tickets are sold at the gate."]
    )
    out = ask("When did the Kestrel bridge and the Plover tunnel open?", a)
    assert set(out.citations) == {"c0", "c1"}
