"""P2-01b Reader gate — 답을 쓰기 전에 '질문-근거' 독해 점수를 문턱과 비교하는 결정적 규칙.

실측 근거는 docs/P2_01B_READER_GATE.md (2026-12-25 exp/reader-probe CI run 51736124008 로그 디코드).
이 모듈은 모델을 부르지 않는다. 호출자가 근거마다 계산한 점수(또는 span 위치)를 넘기면
'답할지 보류할지'와 '어느 문장을 답으로 쓸지'만 정한다 — 같은 입력이면 같은 출력이다.

점수 종류
- margin: QA(span 추출) 모델의 (가장 높은 정답 span 로짓 − [CLS]·[CLS] 로짓). en 기본.
- span:   정답 span 로짓만.
- p_ans:  1 − p_null ([CLS]·[CLS]가 정답일 확률을 뺀 값).
- logit:  cross-encoder 관련도 로짓. ko 기본.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from . import generate as gen

ScoreKind = Literal["margin", "span", "p_ans", "logit"]
SCORE_KINDS: tuple[ScoreKind, ...] = ("margin", "span", "p_ans", "logit")


@dataclass(frozen=True)
class ReaderPolicy:
    """한 언어의 게이트 정책. 임계값은 tune 150문항에서만 고르고 bench 300/100로 검증했다."""

    language: str
    model: str
    score: ScoreKind
    threshold: float
    sentence_model: str | None = None  # span 문장을 고르는 모델. 게이트 모델이 QA면 비워 둔다
    # 1등 근거 하나를 다른 모델로 한 번 더 본다: 점수 = 게이트 점수 + support_weight × 관련도 로짓 + support_offset
    support_model: str | None = None
    support_weight: float = 0.0
    support_offset: float = 0.0

    def __post_init__(self) -> None:
        if self.score not in SCORE_KINDS:
            raise ValueError(f"알 수 없는 독해 점수 종류: {self.score}")
        if not math.isfinite(self.threshold):
            raise ValueError("문턱값은 유한한 수여야 해요")


# docs/P2_01B_READER_GATE.md §3에서 고른 값 (tune 선택 → bench 검증).
POLICIES: dict[str, ReaderPolicy] = {
    "ko": ReaderPolicy(
        language="ko",
        model="onnx-community/bge-reranker-v2-m3-ONNX",
        score="logit",
        threshold=1.026,
        sentence_model="onnx-community/mdeberta-v3-base-squad2-ONNX",
    ),
    "en": ReaderPolicy(
        language="en",
        model="holisticon/deberta-v3-large-squad2-onnx",
        score="margin",
        threshold=6.33,
        # 가중치는 tune 문항의 로지스틱 회귀(0.2578 ÷ 0.1854), offset은 고른 문턱 4.70을 예전 척도 6.33에 맞춘 값이다.
        support_model="onnx-community/bge-reranker-v2-m3-ONNX",
        support_weight=1.39,
        support_offset=1.63,
    ),
}


def policy_for(language: str) -> ReaderPolicy:
    """측정해 둔 언어의 정책. 없는 언어는 조용히 기본값을 쓰지 않고 실패한다."""
    try:
        return POLICIES[language]
    except KeyError:
        raise ValueError(f"독해 게이트를 재지 않은 언어예요: {language}") from None


def qa_score(kind: ScoreKind, *, span_logit: float, null_logit: float, p_null: float) -> float:
    """QA 모델 한 근거의 점수. p_null은 [CLS]·[CLS]가 정답일 확률이다."""
    if kind == "span":
        return span_logit
    if kind == "margin":
        return span_logit - null_logit
    if kind == "p_ans":
        return 1.0 - p_null
    raise ValueError(f"QA 모델에서 쓸 수 없는 점수 종류: {kind}")


@dataclass(frozen=True)
class GateDecision:
    """게이트 판정 한 건. open=False면 답하지 않고 보류한다."""

    open: bool
    score: float
    threshold: float
    best_index: int | None

    def note(self) -> dict[str, Any]:
        return {
            "kind": "reader_gate",
            "open": self.open,
            "score": None if math.isinf(self.score) else round(self.score, 4),
            "threshold": self.threshold,
            "best_index": self.best_index,
        }


def question_score(scores: Sequence[float]) -> float:
    """질문 하나의 점수는 근거들 중 가장 높은 점수다. 근거가 없으면 -무한대."""
    return max(scores) if scores else float("-inf")


def decide(scores: Sequence[float], threshold: float) -> GateDecision:
    """점수가 문턱 이상이면 연다(같으면 연다). 근거가 없으면 닫는다."""
    if not scores:
        return GateDecision(False, float("-inf"), threshold, None)
    best = max(range(len(scores)), key=lambda i: scores[i])
    score = float(scores[best])
    return GateDecision(score >= threshold, score, threshold, best)


def supported(scores: Sequence[float], policy: ReaderPolicy, logit: float) -> list[float]:
    """1등 근거의 점수에 두 번째 모델의 관련도를 더한 점수 목록. 나머지 근거는 판정에 쓰지 않는다."""
    best = max(range(len(scores)), key=lambda i: scores[i])
    out = [float("-inf")] * len(scores)
    out[best] = scores[best] + policy.support_weight * logit + policy.support_offset
    return out


def closed_reason(evidence: Sequence[gen.EvidenceItem]) -> str:
    return "독해 점수가 문턱보다 낮아 보류했어요" if evidence else "근거가 없어 독해 게이트를 열 수 없어요"


def sentence_for_span(text: str, start: int, end: int) -> str:
    """문자 범위 [start, end)를 품은 문장 하나. 범위가 글 밖이면 빈 문자열, 문장을 못 찾으면 범위 글자만."""
    if not (0 <= start < end <= len(text)):
        return ""
    span = text[start:end]
    for sentence in gen.split_sentences(text):
        if span in sentence:
            return sentence
    return span


def gated_extractive(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    scores: Sequence[float],
    policy: ReaderPolicy,
    spans: Sequence[tuple[int, int] | None] | None = None,
    *,
    max_sentences: int = 3,
    min_overlap: float = 0.5,
    deduplicate: bool = False,
    rare_terms: bool = False,
    rules: frozenset[str] | None = None,
) -> tuple[gen.GenResult, GateDecision]:
    """게이트가 닫히면 보류, 열리면 '독해 문장 + 추출형 문장'을 합쳐 답한다.

    - scores: 근거마다의 독해 점수(policy.score 종류).
    - spans: QA 모델이 고른 정답 span [start, end). cross-encoder 게이트면 None.
    - 답 문장: 게이트 1등 근거의 span을 품은 문장을 먼저 넣고, gen.extractive가 고른 문장을
      중복 없이 이어 붙인다. 합쳐 max_sentences를 넘지 않는다.
    - 지시문으로 보이는 문장과 물어본 칸이 사람 검토 보류인 행은 답에 넣지 않는다(gen.extractive와 같은 규칙).
    - 부모 문맥 확장처럼 여러 청크를 합친 근거(members > 1)에서는 span 문장을 쓰지 않는다
      (인용 위치를 원문 한 청크로 되짚을 수 없으므로).
    """
    if len(scores) != len(evidence):
        raise ValueError("근거 수와 점수 수가 달라요")
    if spans is not None and len(spans) != len(evidence):
        raise ValueError("근거 수와 span 수가 달라요")
    decision = decide(scores, policy.threshold)
    if not evidence or not decision.open:
        notes = {**decision.note(), "reason": closed_reason(evidence)}
        return gen.GenResult(None, [], "abstained", notes=notes), decision
    base = gen.extractive(
        question, evidence, max_sentences, min_overlap, deduplicate=deduplicate, rare_terms=rare_terms, rules=rules
    )
    sentences: list[str] = []
    support: dict[str, list[str]] = {}
    reader_sentence = False
    if spans is not None and decision.best_index is not None:
        item = evidence[decision.best_index]
        span = spans[decision.best_index]
        if span is not None and len(item.members) <= 1:
            sentence = sentence_for_span(item.text, span[0], span[1]).strip()
            if sentence and gen.usable_sentence(question, sentence):
                sentences.append(sentence)
                support[item.chunk_id] = item.member_ids()
                reader_sentence = True
    if base.status == "answered" and base.answer:
        for sentence in gen.split_sentences(base.answer):
            text = sentence.strip()
            if text and text not in sentences and len(sentences) < max_sentences:
                sentences.append(text)
        for cid in base.citations:
            support.setdefault(cid, list(base.support.get(cid) or [cid]))
    notes = {**base.notes, **decision.note(), "reader_sentence": reader_sentence}
    if not sentences:
        reason = base.notes.get("reason", "독해 게이트는 열렸지만 답으로 쓸 문장이 없어요")
        return gen.GenResult(None, [], "abstained", notes={**notes, "reason": reason}), decision
    return gen.GenResult(" ".join(sentences), list(support), "answered", notes=notes, support=support), decision
