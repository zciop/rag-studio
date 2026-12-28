"""결정적 정답 문자열 비교. 사실 정확성이나 의미 동등성을 보장하지 않는다."""

from __future__ import annotations

import re
import string
import unicodedata
from collections import Counter
from collections.abc import Sequence

from ..domain.schemas import MetricStatus, MetricValue
from .answer_match import contains, grade
from .language import detect

ANSWER_TEXT_METRICS = ("answer_exact_match", "answer_char_f1")
# 고를 때만 계산한다. 기본 묶음에 넣으면 이전 평가와 비교할 수 없게 된다.
# answer_lang_f1: 영어는 SQuAD 방식의 단어 F1, 한국어·일본어·중국어는 문자 F1.
# answer_overall_f1: 답 없는 문항까지 넣은 값(SQuAD 2.0 방식). 답할 수 있으면 언어별 F1, 답이 없으면 보류해야 1.
# key_fact_recall: 사용자가 적은 핵심 사실 가운데 답에 글자 그대로 들어 있는 비율. 의미 판정이 아니다.
# answer_value_match: 정답의 값을 말하고 다른 값은 섞지 않았으면 1. 정답 숫자가 들어 있기만 하면 0이다.
EXTRA_TEXT_METRICS = ("answer_lang_f1", "answer_overall_f1", "key_fact_recall", "answer_value_match")


def normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def text_values(
    answer: str | None,
    reference: str | None,
    answerable: bool,
    status: str | None,
    error: str | None,
) -> dict[str, MetricValue]:
    ref = normalize(reference or "")
    if not answerable or not ref:
        value = MetricValue(status=MetricStatus.EXCLUDED, reason="답변 가능·검수 정답 문자열 필요")
    elif error:
        value = MetricValue.failed(error)
    elif status == "abstained":
        value = MetricValue(status=MetricStatus.SCORED, value=0.0)
    elif answer is None:
        value = MetricValue(status=MetricStatus.UNSUPPORTED, reason="답변 문자열 없음")
    else:
        actual = normalize(answer)
        overlap = sum((Counter(actual) & Counter(ref)).values())
        return {
            "answer_exact_match": MetricValue(status=MetricStatus.SCORED, value=float(actual == ref)),
            "answer_char_f1": MetricValue(status=MetricStatus.SCORED, value=2 * overlap / (len(actual) + len(ref))),
        }
    return dict.fromkeys(ANSWER_TEXT_METRICS, value)


def _units(text: str, language: str) -> list[str]:
    if language in ("en", "latin"):
        plain = "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c not in string.punctuation)
        return [w for w in plain.split() if w not in ("a", "an", "the")]
    return re.findall(r"\w", normalize(text))


def language_f1(answer: str, reference: str) -> float:
    """정답의 언어에 맞는 단위로 잰 F1. 두 글이 모두 비면 1, 하나만 비면 0."""
    language = detect(reference).language
    a, b = _units(answer, language), _units(reference, language)
    if not a or not b:
        return float(a == b)
    return 2 * sum((Counter(a) & Counter(b)).values()) / (len(a) + len(b))


def extra_values(
    question: str,
    answer: str | None,
    reference: str | None,
    answerable: bool,
    status: str | None,
    error: str | None,
    facts: Sequence[str] = (),
    table_result: str | None = None,
) -> dict[str, MetricValue]:
    """table_result는 표에서 계산한 답의 결과 값. 계산에 쓴 재료를 '섞인 다른 값'으로 세지 않으려고 따로 받는다."""

    def scored(value: float) -> MetricValue:
        return MetricValue(status=MetricStatus.SCORED, value=value)

    known = [f for f in dict.fromkeys(normalize(x) for x in facts) if f]
    no_reference = MetricValue(status=MetricStatus.EXCLUDED, reason="답변 가능·검수 정답 문자열 필요")
    no_facts = MetricValue(status=MetricStatus.EXCLUDED, reason="핵심 사실이 없는 문항")
    if error:
        failed = MetricValue.failed(error)
        return {
            "answer_lang_f1": failed if answerable and normalize(reference or "") else no_reference,
            "answer_overall_f1": failed if not answerable or normalize(reference or "") else no_reference,
            "key_fact_recall": failed if known else no_facts,
            "answer_value_match": failed if answerable and normalize(reference or "") else no_reference,
        }
    if not answerable:
        overall = scored(float(status == "abstained"))
        return {
            "answer_lang_f1": no_reference,
            "answer_overall_f1": overall,
            "key_fact_recall": no_facts,
            "answer_value_match": no_reference,
        }
    text = "" if status == "abstained" else answer
    if text is None:
        unknown = MetricValue(status=MetricStatus.UNSUPPORTED, reason="답변 문자열 없음")
        return dict.fromkeys(EXTRA_TEXT_METRICS, unknown)
    f1 = scored(language_f1(text, reference or "")) if normalize(reference or "") else no_reference
    recall = scored(sum(contains(text, f) for f in known) / len(known)) if known else no_facts
    found = grade(text and (table_result or text), reference, question)
    value = no_reference if found is None else scored(float(found == "right"))
    return {"answer_lang_f1": f1, "answer_overall_f1": f1, "key_fact_recall": recall, "answer_value_match": value}
