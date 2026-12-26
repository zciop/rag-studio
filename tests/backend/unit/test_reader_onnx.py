"""P2-01b Reader ONNX 어댑터: 목업 세션으로 점수·span·정책 경계·예외 안전성을 검사한다.

모델 다운로드 0, 네트워크 0 — 세션과 토크나이저를 주입하고, 소켓은 autouse fixture가 막는다.
"""

from __future__ import annotations

import math
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from rag_studio.runtime import generate as gen
from rag_studio.runtime import reader_gate as gate
from rag_studio.runtime import reader_onnx as ronnx

KO_TEXT = "직원은 매년 15일의 연차 유급휴가를 받는다. 신청은 하루 전까지 한다."
EN_TEXT = "Employees receive 15 days of annual leave each year. Requests must be made one day in advance."
KO_Q = "연차 휴가는 1년에 며칠인가요?"
EN_Q = "How many days of annual leave do employees get?"
KO_SPAN_Q = "휴가 일수는?"
KO_PARTS = [gen.EvidenceItem("c1", KO_TEXT), gen.EvidenceItem("c2", "회식비는 팀별로 월 10만 원까지 지원한다.")]
EN_PARTS = [
    gen.EvidenceItem("c1", EN_TEXT),
    gen.EvidenceItem("c2", "Team dinners are supported up to 100,000 won per month."),
]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("테스트 중 네트워크 호출은 금지")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)


class FakeEncoding:
    def __init__(
        self,
        ids: Sequence[int],
        attention_mask: Sequence[int],
        type_ids: Sequence[int],
        sequence_ids: Sequence[int | None],
        offsets: Sequence[tuple[int, int]],
    ) -> None:
        self.ids = list(ids)
        self.attention_mask = list(attention_mask)
        self.type_ids = list(type_ids)
        self.sequence_ids = list(sequence_ids)
        self.offsets = list(offsets)


class FakeTokenizer:
    """공백 토큰 가짜 토크나이저: [CLS] 질문토큰… [SEP] 근거토큰… [SEP]. 문자 위치는 실제 값."""

    def __init__(self, *, zero_offsets: bool = False) -> None:
        self.zero_offsets = zero_offsets

    def encode(self, question: str, text: str) -> FakeEncoding:
        q_tokens, p_tokens = question.split(), text.split()
        offsets: list[tuple[int, int]] = []
        cursor = 0
        for token in p_tokens:
            start = text.index(token, cursor)
            offsets.append((start, start + len(token)))
            cursor = start + len(token)
        if self.zero_offsets:
            offsets = [(0, 0)] * len(p_tokens)
        n_q, n_p = len(q_tokens), len(p_tokens)
        ids = [1, *range(10, 10 + n_q), 2, *range(100, 100 + n_p), 2]
        return FakeEncoding(
            ids=ids,
            attention_mask=[1] * len(ids),
            type_ids=[0, *([0] * n_q), 0, *([1] * n_p), 1],
            sequence_ids=[None, *([0] * n_q), None, *([1] * n_p), None],
            offsets=[(0, 0), *([(0, 0)] * n_q), (0, 0), *offsets, (0, 0)],
        )


def passage_token_index(question: str, token_in_passage: int) -> int:
    """FakeTokenizer 인코딩에서 질문 토큰 수를 반영한 절대 토큰 위치."""
    return len(question.split()) + 2 + token_in_passage


class FakeInputSpec:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeSession:
    def __init__(
        self,
        responder: Callable[[Mapping[str, np.ndarray]], list[np.ndarray]],
        *,
        input_names: Sequence[str] = ("input_ids", "attention_mask", "token_type_ids"),
    ) -> None:
        self.responder = responder
        self.input_names = list(input_names)
        self.feeds: list[dict[str, np.ndarray]] = []

    def get_inputs(self) -> list[FakeInputSpec]:
        return [FakeInputSpec(name) for name in self.input_names]

    def run(self, output_names: Sequence[str] | None, input_feed: Mapping[str, np.ndarray]) -> list[np.ndarray]:
        feed = dict(input_feed)
        self.feeds.append(feed)
        return self.responder(feed)


def cross_session(logit: float, **kwargs: Any) -> FakeSession:
    return FakeSession(lambda feeds: [np.array([[logit]], dtype=np.float64)], **kwargs)


def raising_session(error: Exception, **kwargs: Any) -> FakeSession:
    def responder(feeds: Mapping[str, np.ndarray]) -> list[np.ndarray]:
        raise error

    return FakeSession(responder, **kwargs)


def qa_session(
    span: tuple[int, int],
    *,
    span_logit: float,
    null_logit: float,
    fill: float = -100.0,
    **kwargs: Any,
) -> FakeSession:
    def responder(feeds: Mapping[str, np.ndarray]) -> list[np.ndarray]:
        n = int(feeds["input_ids"].shape[1])
        start = np.full((1, n), fill, dtype=np.float64)
        end = np.full((1, n), fill, dtype=np.float64)
        start[0, 0] = end[0, 0] = null_logit / 2
        start[0, span[0]] = end[0, span[1]] = span_logit / 2
        return [start, end]

    return FakeSession(responder, **kwargs)


class StubRunner:
    """점수만 돌려주는 최소 러너(세션 없이 예외·비유한 값 경로를 검사)."""

    def __init__(self, value: float, *, kind: gate.ScoreKind = "logit", span: tuple[int, int] | None = None) -> None:
        self.value = value
        self.kind: gate.ScoreKind = kind
        self.span = span
        self.calls = 0

    def score(self, question: str, passage: str) -> ronnx.ReaderScore:
        self.calls += 1
        return ronnx.ReaderScore(self.value, self.span)


class RaisingRunner:
    def __init__(self, *, kind: gate.ScoreKind = "logit") -> None:
        self.kind: gate.ScoreKind = kind

    def score(self, question: str, passage: str) -> ronnx.ReaderScore:
        raise RuntimeError("세션 실패")


# ---------------------------------------------------------------- 명세·정책


def test_model_specs_match_reader_gate_policies():
    ko, en = ronnx.model_specs("ko"), ronnx.model_specs("en")
    ko_policy, en_policy = gate.policy_for("ko"), gate.policy_for("en")
    assert ko.gate.repo == ko_policy.model == "onnx-community/bge-reranker-v2-m3-ONNX"
    assert ko.gate.kind == "cross" and ko.gate.file == "onnx/model_quantized.onnx"
    assert ko.sentence is not None and ko.sentence.repo == ko_policy.sentence_model
    assert ko.sentence.kind == "qa" and ko.sentence.file == "onnx/model.onnx"
    assert en.gate.repo == en_policy.model == "holisticon/deberta-v3-large-squad2-onnx"
    assert en.gate.kind == "qa" and en.gate.file == "model.onnx" and en.sentence is None
    for spec in (ko.gate, ko.sentence, en.gate):
        assert len(spec.revision) == 40 and all(c in "0123456789abcdef" for c in spec.revision)
        assert spec.tokenizer_file == "tokenizer.json"
    with pytest.raises(ValueError):
        ronnx.model_specs("fr")


# ---------------------------------------------------------------- 디코드(순수 함수)


def test_decode_qa_picks_best_span_and_probabilities():
    enc = FakeEncoding(
        ids=[1, 10, 2, 100, 101],
        attention_mask=[1] * 5,
        type_ids=[0, 0, 0, 1, 1],
        sequence_ids=[None, 0, None, 1, 1],
        offsets=[(0, 0), (0, 0), (0, 0), (2, 5), (6, 9)],
    )
    start = np.array([0.5, 50.0, 9.0, 2.0, -1.0])  # 질문 토큰(50.0)은 커도 span으로 고르지 않는다
    end = np.array([0.25, 50.0, 9.0, 1.5, 3.0])
    decoded = ronnx.decode_qa(enc, [start, end])
    assert decoded.span_logit == pytest.approx(5.0)  # start[3] + end[4]
    assert decoded.null_logit == pytest.approx(0.75)  # [CLS]·[CLS] = start[0] + end[0]
    assert (decoded.start, decoded.end) == (2, 9)
    ps0 = math.exp(0.5) / (math.exp(0.5) + math.exp(2.0) + math.exp(-1.0))
    pt0 = math.exp(0.25) / (math.exp(0.25) + math.exp(1.5) + math.exp(3.0))
    assert decoded.p_null == pytest.approx(ps0 * pt0)

    diagonal = ronnx.decode_qa(enc, [start[None, :], end[None, :]], max_answer_tokens=1)
    assert diagonal.span_logit == pytest.approx(3.5)  # start[3] + end[3]
    assert (diagonal.start, diagonal.end) == (2, 5)


def test_decode_qa_rejects_broken_outputs():
    enc = FakeEncoding(
        ids=[1, 10, 2, 100],
        attention_mask=[1] * 4,
        type_ids=[0, 0, 0, 1],
        sequence_ids=[None, 0, None, 1],
        offsets=[(0, 0), (0, 0), (0, 0), (1, 4)],
    )
    good = np.zeros((1, 4))
    with pytest.raises(ValueError):
        ronnx.decode_qa(enc, [good])
    with pytest.raises(ValueError):
        ronnx.decode_qa(enc, [good, np.zeros((1, 3))])
    with pytest.raises(ValueError):
        ronnx.decode_qa(enc, [np.array([[0.0, float("nan"), 0.0, 0.0]]), good])
    no_passage = FakeEncoding([1, 10, 2], [1, 1, 1], [0, 0, 0], [None, 0, None], [(0, 0)] * 3)
    with pytest.raises(ValueError):
        ronnx.decode_qa(no_passage, [np.zeros((1, 3)), np.zeros((1, 3))])
    with pytest.raises(ValueError):
        ronnx.decode_qa(enc, [good, good], max_answer_tokens=0)


def test_cross_logit_validates_shape_and_finiteness():
    assert ronnx.cross_logit([np.array([[1.5]])]) == 1.5
    assert ronnx.cross_logit([np.array(1.5)]) == 1.5
    with pytest.raises(ValueError):
        ronnx.cross_logit([])
    with pytest.raises(ValueError):
        ronnx.cross_logit([np.array([[1.0, 2.0]])])
    with pytest.raises(ValueError):
        ronnx.cross_logit([np.array([[float("inf")]])])


# ---------------------------------------------------------------- 러너(목업 세션)


def test_cross_runner_builds_feeds_with_and_without_token_type_ids():
    tok = FakeTokenizer()
    session = cross_session(1.5)
    runner = ronnx.CrossEncoderRunner(session, tok)
    assert runner.kind == "logit"
    scored = runner.score("연차?", KO_TEXT)
    assert scored.score == 1.5 and scored.span is None
    feed = session.feeds[0]
    assert {"input_ids", "attention_mask", "token_type_ids"} == set(feed)
    assert feed["input_ids"].shape == (1, 1 + 1 + 1 + len(KO_TEXT.split()) + 1)
    assert feed["input_ids"].dtype == np.int64
    assert feed["token_type_ids"].shape == feed["input_ids"].shape
    assert feed["token_type_ids"].tolist()[0][-6:] == [1] * 6  # 근거 구간 토큰 유형은 1

    plain = cross_session(0.25, input_names=("input_ids", "attention_mask"))
    ronnx.CrossEncoderRunner(plain, tok).score("연차?", KO_TEXT)
    assert set(plain.feeds[0]) == {"input_ids", "attention_mask"}


def test_runners_validate_session_inputs_and_limits():
    with pytest.raises(ValueError):
        ronnx.CrossEncoderRunner(cross_session(1.0, input_names=("input_ids",)), FakeTokenizer())
    with pytest.raises(ValueError):
        ronnx.CrossEncoderRunner(cross_session(1.0), FakeTokenizer(), max_length=8)
    with pytest.raises(ValueError):
        ronnx.CrossEncoderRunner(cross_session(1.0), FakeTokenizer(), max_length=100).score("q", " ".join(["w"] * 120))
    with pytest.raises(ValueError):
        ronnx.QaRunner(cross_session(1.0), FakeTokenizer(), kind="logit")


def test_qa_runner_score_kinds_and_span():
    tok = FakeTokenizer()
    span = (passage_token_index(EN_Q, 2), passage_token_index(EN_Q, 3))  # "15" … "days"
    expected_span = (EN_TEXT.index("15"), EN_TEXT.index("15 days") + len("15 days"))
    results = {}
    for kind in ("margin", "span", "p_ans"):
        session = qa_session(span, span_logit=10.0, null_logit=3.67)
        results[kind] = ronnx.QaRunner(session, tok, kind=kind).score(EN_Q, EN_TEXT)
        assert results[kind].span == expected_span
        assert results[kind].span_logit == pytest.approx(10.0)
        assert results[kind].null_logit == pytest.approx(3.67)
    assert results["margin"].score == pytest.approx(10.0 - 3.67)
    assert results["span"].score == pytest.approx(10.0)
    assert results["p_ans"].score == pytest.approx(1.0 - results["p_ans"].p_null)
    assert 0.99 < results["p_ans"].score <= 1.0


def test_qa_runner_returns_no_span_when_offsets_are_empty():
    tok = FakeTokenizer(zero_offsets=True)
    span = (passage_token_index(EN_Q, 2), passage_token_index(EN_Q, 3))
    scored = ronnx.QaRunner(qa_session(span, span_logit=10.0, null_logit=3.67), tok, kind="margin").score(EN_Q, EN_TEXT)
    assert scored.span is None and scored.score == pytest.approx(6.33)


# ---------------------------------------------------------------- 정책 경계(ko·en)


def ko_reader(
    gate_logit: float, *, sentence_session: FakeSession | None = None
) -> tuple[ronnx.PolicyReader, FakeSession]:
    policy = gate.policy_for("ko")
    span = (passage_token_index(KO_SPAN_Q, 2), passage_token_index(KO_SPAN_Q, 2))  # "15일의"
    sentence = sentence_session or qa_session(span, span_logit=4.0, null_logit=1.0)
    reader = ronnx.PolicyReader(
        policy=policy,
        gate_runner=ronnx.CrossEncoderRunner(cross_session(gate_logit), FakeTokenizer()),
        sentence_runner=ronnx.QaRunner(sentence, FakeTokenizer(), kind="span"),
    )
    return reader, sentence


def test_ko_policy_opens_at_threshold_with_reader_sentence():
    reader, sentence = ko_reader(1.026)  # 문턱과 같으면 연다
    assert gen.extractive(KO_SPAN_Q, KO_PARTS, 3, 0.5).status == "abstained"  # 문장은 독해 모델에서만
    result, decision = reader.answer(KO_SPAN_Q, KO_PARTS)
    assert decision.open and decision.score == pytest.approx(1.026) and decision.best_index == 0
    assert result.status == "answered" and result.answer == "직원은 매년 15일의 연차 유급휴가를 받는다."
    assert result.citations == ["c1"] and result.notes["reader_sentence"] is True
    assert result.notes["kind"] == "reader_gate" and result.notes["threshold"] == 1.026
    assert len(sentence.feeds) == 1  # 열렸을 때만 1등 근거 한 건에 문장 선택 모델을 돌린다


def test_ko_policy_closes_just_below_threshold_without_sentence_model():
    reader, sentence = ko_reader(1.025)
    result, decision = reader.answer(KO_Q, KO_PARTS)
    assert not decision.open and decision.score == pytest.approx(1.025) and decision.best_index == 0
    assert result.status == "abstained" and result.answer is None and result.citations == []
    assert result.notes["open"] is False and "문턱보다 낮아" in result.notes["reason"]
    assert sentence.feeds == []


def en_reader(margin: float) -> ronnx.PolicyReader:
    policy = gate.policy_for("en")
    span = (passage_token_index(EN_Q, 2), passage_token_index(EN_Q, 3))
    null = 10.0 - margin
    return ronnx.PolicyReader(
        policy=policy,
        gate_runner=ronnx.QaRunner(qa_session(span, span_logit=10.0, null_logit=null), FakeTokenizer(), kind="margin"),
        # 확인 모델의 몫(가중치 × 로짓 + offset)이 0이 되게 해 문턱만 본다
        support_runner=StubRunner(-policy.support_offset / policy.support_weight),
    )


def test_en_policy_opens_at_threshold_and_uses_gate_span():
    reader = en_reader(6.33)
    result, decision = reader.answer(EN_Q, EN_PARTS)
    assert decision.open and decision.score == pytest.approx(6.33) and decision.best_index == 0
    assert result.status == "answered" and result.notes["reader_sentence"] is True
    assert (result.answer or "").startswith("Employees receive 15 days of annual leave each year.")
    assert result.citations == ["c1"]


def test_en_policy_closes_just_below_threshold_even_when_extractive_would_answer():
    reader = en_reader(6.32)
    assert gen.extractive(EN_Q, EN_PARTS, 3, 0.5).status == "answered"
    result, decision = reader.answer(EN_Q, EN_PARTS)
    assert not decision.open and decision.score == pytest.approx(6.32)
    assert result.status == "abstained" and result.answer is None and result.citations == []


def test_ko_without_sentence_runner_keeps_extractive_answer():
    reader = ronnx.PolicyReader(
        policy=gate.policy_for("ko"),
        gate_runner=ronnx.CrossEncoderRunner(cross_session(2.5), FakeTokenizer()),
    )
    plain = gen.extractive(KO_Q, KO_PARTS, 3, 0.5)
    result, decision = reader.answer(KO_Q, KO_PARTS)
    assert decision.open and result.status == "answered" and result.answer == plain.answer
    assert result.notes["reader_sentence"] is False


# ---------------------------------------------------------------- 예외 안전성


def test_en_support_changes_only_the_best_evidence_and_is_required():
    policy = gate.policy_for("en")
    qa = StubRunner(5.0, kind="margin", span=(0, 5))
    weak, strong = StubRunner(-3.0), StubRunner(3.0)
    closed = ronnx.read(EN_Q, EN_PARTS, policy, qa, support_runner=weak)[1]
    opened = ronnx.read(EN_Q, EN_PARTS, policy, qa, support_runner=strong)[1]
    assert not closed.open and closed.score == pytest.approx(5.0 - 3 * 1.39 + 1.63)
    assert opened.open and opened.score == pytest.approx(5.0 + 3 * 1.39 + 1.63)
    assert strong.calls == 1  # 1등 근거 하나만 다시 본다
    with pytest.raises(ValueError):
        ronnx.read(EN_Q, EN_PARTS, policy, qa)
    result, decision = ronnx.read(EN_Q, EN_PARTS, policy, qa, support_runner=RaisingRunner())
    assert not decision.open and result.notes["reader_error"] == "RuntimeError"


def test_gate_inference_failure_abstains():
    policy = gate.policy_for("en")
    failing = ronnx.QaRunner(raising_session(RuntimeError("onnx 실패")), FakeTokenizer(), kind="margin")
    result, decision = ronnx.read(EN_Q, EN_PARTS, policy, failing, support_runner=StubRunner(0.0))
    assert not decision.open and decision.score == float("-inf") and decision.best_index is None
    assert result.status == "abstained" and result.answer is None and result.citations == []
    assert result.notes["reason"] == "독해 모델 실행에 실패해 보류했어요"
    assert result.notes["reader_error"] == "RuntimeError"
    assert result.notes["score"] is None  # JSON에 무한대를 남기지 않는다


def test_nonfinite_gate_score_abstains():
    policy = gate.policy_for("ko")
    runner = StubRunner(float("nan"))
    result, decision = ronnx.read(KO_Q, KO_PARTS, policy, runner)
    assert not decision.open and result.status == "abstained" and result.notes["reader_error"] == "ValueError"


def test_gate_runner_exception_abstains():
    result, decision = ronnx.read(KO_Q, KO_PARTS, gate.policy_for("ko"), RaisingRunner())
    assert not decision.open and result.status == "abstained"
    assert result.notes["reader_error"] == "RuntimeError"


def test_sentence_runner_failure_falls_back_to_extractive():
    policy = gate.policy_for("ko")
    failing_sentence = raising_session(ValueError("span 실패"))
    reader = ronnx.PolicyReader(
        policy=policy,
        gate_runner=ronnx.CrossEncoderRunner(cross_session(5.0), FakeTokenizer()),
        sentence_runner=ronnx.QaRunner(failing_sentence, FakeTokenizer(), kind="span"),
    )
    plain = gen.extractive(KO_Q, KO_PARTS, 3, 0.5)
    result, decision = reader.answer(KO_Q, KO_PARTS)
    assert decision.open and result.status == "answered" and result.answer == plain.answer
    assert result.notes["reader_sentence"] is False and result.notes["reader_span_error"] == "ValueError"


def test_empty_evidence_abstains_without_calling_runner():
    runner = StubRunner(9.0, kind="margin")
    result, decision = ronnx.read(EN_Q, [], gate.policy_for("en"), runner, support_runner=StubRunner(0.0))
    assert not decision.open and decision.best_index is None and runner.calls == 0
    assert result.status == "abstained" and result.notes["reason"] == "근거가 없어 독해 게이트를 열 수 없어요"


def test_runner_configuration_mismatch_is_rejected():
    ko, en = gate.policy_for("ko"), gate.policy_for("en")
    qa = StubRunner(9.0, kind="margin", span=(0, 1))
    cross = StubRunner(9.0)
    with pytest.raises(ValueError):
        ronnx.read(KO_Q, KO_PARTS, ko, qa)
    with pytest.raises(ValueError):
        ronnx.read(EN_Q, EN_PARTS, en, cross)
    with pytest.raises(ValueError):
        ronnx.read(KO_Q, KO_PARTS, ko, cross, sentence_runner=cross)  # 문장 선택은 QA만
    with pytest.raises(ValueError):
        ronnx.read(EN_Q, EN_PARTS, en, qa, sentence_runner=StubRunner(1.0, kind="span"))  # en은 문장 선택 없음


# ---------------------------------------------------------------- 선택 의존성·로컬 파일


def test_missing_optional_dependency_raises_import_error_with_install_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    model = tmp_path / "model.onnx"
    model.write_bytes(b"not-a-model")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(ImportError) as exc_info:
        ronnx.load_onnx_session(model)
    message = str(exc_info.value)
    assert "pip install onnxruntime tokenizers" in message and "license: None" in message
    assert "rag-studio[reader]" not in message  # pyproject에 없는 extra를 안내하지 않는다
    with pytest.raises(ImportError):
        ronnx.build_policy_reader(
            "ko",
            gate_model=model,
            sentence_model=tmp_path / "sentence.onnx",
        )

    monkeypatch.setitem(sys.modules, "tokenizers", None)
    tokenizer = tmp_path / "tokenizer.json"
    with pytest.raises(ImportError) as exc_info:
        ronnx.load_tokenizer(tokenizer)
    assert "pip install onnxruntime tokenizers" in str(exc_info.value)


def test_local_loaders_never_download(tmp_path: Path):
    onnxruntime = pytest.importorskip("onnxruntime")
    assert onnxruntime is not None
    with pytest.raises(FileNotFoundError):
        ronnx.load_onnx_session(tmp_path / "missing.onnx")
    pytest.importorskip("tokenizers")
    with pytest.raises(FileNotFoundError):
        ronnx.load_tokenizer(tmp_path / "missing.json")


def test_module_imports_without_optional_packages():
    script = "\n".join(
        [
            "import sys",
            'for name in ("onnxruntime", "tokenizers", "transformers", "huggingface_hub"):',
            "    sys.modules[name] = None",
            "from rag_studio.runtime import reader_onnx as r",
            'print(r.READER_MODELS["en"].kind, r.model_specs("ko").gate.key)',
        ]
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "qa ko_gate"


def test_build_policy_reader_with_injected_factories_needs_no_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)  # 다운로드 경로 자체가 없어야 통과한다
    (tmp_path / "gate.onnx").write_bytes(b"gate")
    (tmp_path / "sentence.onnx").write_bytes(b"sentence")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    span = (passage_token_index(KO_SPAN_Q, 2), passage_token_index(KO_SPAN_Q, 2))
    sessions: dict[str, FakeSession] = {
        "gate.onnx": cross_session(1.5),
        "sentence.onnx": qa_session(span, span_logit=4.0, null_logit=1.0),
    }

    def session_factory(path: Path) -> FakeSession:
        return sessions[Path(path).name]

    def tokenizer_factory(path: Path, *, max_length: int = 512) -> FakeTokenizer:
        assert Path(path).name == "tokenizer.json" and max_length == 512
        return FakeTokenizer()

    reader = ronnx.build_policy_reader(
        "ko",
        gate_model=tmp_path / "gate.onnx",
        sentence_model=tmp_path / "sentence.onnx",
        session_factory=session_factory,
        tokenizer_factory=tokenizer_factory,
    )
    assert reader.policy == gate.policy_for("ko") and reader.sentence_runner is not None
    result, decision = reader.answer(KO_SPAN_Q, KO_PARTS)
    assert decision.open and result.answer == "직원은 매년 15일의 연차 유급휴가를 받는다."
    assert len(sessions["gate.onnx"].feeds) == len(KO_PARTS) and len(sessions["sentence.onnx"].feeds) == 1


def test_build_policy_reader_path_requirements(tmp_path: Path):
    gate_file = tmp_path / "gate.onnx"
    with pytest.raises(ValueError):
        ronnx.build_policy_reader("ko", gate_model=gate_file)  # ko는 문장 선택 모델 필수
    with pytest.raises(ValueError):
        ronnx.build_policy_reader("en", gate_model=gate_file, sentence_model=tmp_path / "s.onnx")
    with pytest.raises(ValueError):
        ronnx.build_policy_reader("fr", gate_model=gate_file)
    with pytest.raises(FileNotFoundError):
        ronnx._find_tokenizer(tmp_path / "gate.onnx")


def test_load_tokenizer_truncates_only_the_passage(tmp_path: Path):
    tokenizers = pytest.importorskip("tokenizers")
    vocab = {"[PAD]": 0, "[UNK]": 1, "[CLS]": 2, "[SEP]": 3, **{f"w{i}": i + 4 for i in range(80)}}
    raw = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocab=vocab, unk_token="[UNK]"))
    raw.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    raw.post_processor = tokenizers.processors.TemplateProcessing(
        single="[CLS] $A [SEP]",
        pair="[CLS] $A [SEP] $B:1 [SEP]:1",
        special_tokens=[("[CLS]", 2), ("[SEP]", 3)],
    )
    path = tmp_path / "tokenizer.json"
    raw.save(str(path))

    tok = ronnx.load_tokenizer(path, max_length=16)
    question = "w1 w2 w3 w4"
    passage = " ".join(f"w{i}" for i in range(4, 40))
    enc = tok.encode(question, passage)
    assert len(enc.ids) == 16 and sum(1 for s in enc.sequence_ids if s == 1) == 16 - 4 - 3
    session = cross_session(0.75)
    scored = ronnx.CrossEncoderRunner(session, tok, max_length=16).score(question, passage)
    assert scored.score == 0.75 and session.feeds[0]["input_ids"].shape == (1, 16)
    with pytest.raises(ValueError):
        ronnx.CrossEncoderRunner(cross_session(0.75), tok, max_length=16).score(" ".join(["w5"] * 30), passage)
