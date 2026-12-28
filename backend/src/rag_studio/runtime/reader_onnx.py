"""P2-01b Reader Gate용 ONNX 독해 어댑터 — 선택 설치, 다운로드·네트워크 없음.

`reader_gate.POLICIES`의 두 언어 정책을 그대로 구현한다(docs/P2_01B_READER_GATE.md §3).

- ko: 게이트 `onnx-community/bge-reranker-v2-m3-ONNX` q8 cross-encoder logit
      + 문장 선택 `onnx-community/mdeberta-v3-base-squad2-ONNX` fp32 span
- en: 게이트·문장 선택 모두 `holisticon/deberta-v3-large-squad2-onnx` fp32 margin
      + 1등 근거만 ko 게이트와 같은 cross-encoder로 한 번 더 확인

모델 가중치는 Hugging Face 모델 카드의 `license: None`(미표기)이라 기본 번들에 넣지 않는다.
이 모듈은 파일을 내려받지 않는다. 앱의 모델 라이브러리가 설치한 폴더(`load_policy_reader`)나 로컬 파일 경로만 받는다.
세션과 토크나이저는 주입할 수 있어 CI에서는 목업 세션으로 결정론적으로 검사한다(모델 다운로드 0, 네트워크 0).

onnxruntime과 tokenizers는 Studio의 기본 의존성이고 함수 안에서 늦게 import한다. 없으면 무엇을 설치할지 담은
ImportError를 낸다.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from . import generate as gen
from . import reader_gate as gate
from .cross_encoder import installed_files
from .llm import LLMError

INSTALL_HINT = (
    "독해 모델을 실행하려면 onnxruntime과 tokenizers가 필요해요. `pip install onnxruntime tokenizers`로 설치한 뒤 "
    "설정 > 모델 라이브러리에서 모델 파일을 받아 주세요(모델 카드 license: None, 기본 번들 없음)."
)

# exp/reader-probe(커밋 a16d0c3)가 QA 모델 출력에서 정답 span을 고를 때 쓴 최대 토큰 길이(j − i < 40).
MAX_ANSWER_TOKENS = 40


@dataclass(frozen=True)
class ReaderModelSpec:
    """독해 모델 한 개의 고정 명세. revision은 Hugging Face API로 2026-12-25에 확인한 커밋 SHA다."""

    key: str
    kind: Literal["cross", "qa"]
    repo: str
    revision: str
    file: str
    tokenizer_file: str = "tokenizer.json"
    note: str = ""

    @property
    def id(self) -> str:
        """모델 라이브러리의 설치 폴더 이름."""
        return f"reader.{self.key}"

    @property
    def files(self) -> tuple[str, ...]:
        return (self.file, self.tokenizer_file)


READER_MODELS: dict[str, ReaderModelSpec] = {
    "ko_gate": ReaderModelSpec(
        key="ko_gate",
        kind="cross",
        repo="onnx-community/bge-reranker-v2-m3-ONNX",
        revision="6f5ff65298512715a1e669753bc754d2bc8f367b",
        file="onnx/model_quantized.onnx",
        note="ko 게이트 cross logit, en 1등 근거 확인 (q8, 571 MB)",
    ),
    "ko_span": ReaderModelSpec(
        key="ko_span",
        kind="qa",
        repo="onnx-community/mdeberta-v3-base-squad2-ONNX",
        revision="2ff2ab03627f6f3e83c3570d8c937caee33b47b5",
        file="onnx/model.onnx",
        note="ko 문장 선택 QA span (fp32, 1.15 GB)",
    ),
    "en": ReaderModelSpec(
        key="en",
        kind="qa",
        repo="holisticon/deberta-v3-large-squad2-onnx",
        revision="d778f8e97285e7f2c3715dd865fb4157576d90b1",
        file="model.onnx",
        note="en 게이트·문장 선택 QA margin (fp32, 1.74 GB)",
    ),
}

_SUPPORT_MODELS = {"en": "ko_gate"}
_LANGUAGE_MODELS: dict[str, tuple[str, str | None]] = {"ko": ("ko_gate", "ko_span"), "en": ("en", None)}


@dataclass(frozen=True)
class PolicyModelSpecs:
    """한 언어 정책이 쓰는 모델 명세. sentence·support는 따로 쓰지 않으면 None."""

    gate: ReaderModelSpec
    sentence: ReaderModelSpec | None = None
    support: ReaderModelSpec | None = None


def model_specs(language: str) -> PolicyModelSpecs:
    """reader_gate 정책과 모델 명세가 같은지 확인하고 돌려준다(어긋나면 실패)."""
    policy = gate.policy_for(language)
    gate_key, sentence_key = _LANGUAGE_MODELS[language]
    gate_spec = READER_MODELS[gate_key]
    sentence_spec = READER_MODELS[sentence_key] if sentence_key is not None else None
    if gate_spec.repo != policy.model:
        raise ValueError(f"{language} 게이트 모델이 reader_gate 정책과 달라요: {gate_spec.repo} != {policy.model}")
    if (sentence_spec is not None) != (policy.sentence_model is not None):
        raise ValueError(f"{language} 문장 선택 모델 유무가 reader_gate 정책과 달라요")
    if sentence_spec is not None and sentence_spec.repo != policy.sentence_model:
        raise ValueError(f"{language} 문장 선택 모델이 reader_gate 정책과 달라요: {sentence_spec.repo}")
    if (gate_spec.kind == "cross") != (policy.score == "logit"):
        raise ValueError(f"{language} 게이트 점수 종류가 모델 종류와 달라요: {policy.score}")
    support_key = _SUPPORT_MODELS.get(language)
    support_spec = READER_MODELS[support_key] if support_key is not None else None
    if (support_spec.repo if support_spec else None) != policy.support_model:
        raise ValueError(f"{language} 확인 모델이 reader_gate 정책과 달라요")
    return PolicyModelSpecs(gate=gate_spec, sentence=sentence_spec, support=support_spec)


class InputSpec(Protocol):
    @property
    def name(self) -> str: ...


class OnnxSession(Protocol):
    """onnxruntime.InferenceSession이 만족하는 최소 인터페이스(테스트에서는 목업)."""

    def get_inputs(self) -> Sequence[InputSpec]: ...

    def run(self, output_names: Sequence[str] | None, input_feed: Mapping[str, np.ndarray]) -> Sequence[Any]: ...


class PairEncoding(Protocol):
    """tokenizers.Encoding 중 우리가 쓰는 필드만."""

    @property
    def ids(self) -> Sequence[int]: ...
    @property
    def attention_mask(self) -> Sequence[int]: ...
    @property
    def type_ids(self) -> Sequence[int]: ...
    @property
    def sequence_ids(self) -> Sequence[int | None]: ...
    @property
    def offsets(self) -> Sequence[tuple[int, int]]: ...


class PairTokenizer(Protocol):
    def encode(self, question: str, text: str) -> PairEncoding: ...


@dataclass(frozen=True)
class ReaderScore:
    """근거 한 건의 독해 점수. QA 모델이면 span과 로짓 구성도 담는다."""

    score: float
    span: tuple[int, int] | None = None
    span_logit: float | None = None
    null_logit: float | None = None
    p_null: float | None = None


@dataclass(frozen=True)
class QaDecode:
    """QA 모델 출력에서 고른 최고 span. start·end는 근거 글 안의 문자 위치 [start, end)."""

    span_logit: float
    null_logit: float
    p_null: float
    start: int
    end: int


class ReaderRunner(Protocol):
    """질문·근거 한 쌍을 점수화하는 러너. kind는 reader_gate.ScoreKind 중 하나."""

    @property
    def kind(self) -> gate.ScoreKind: ...

    def score(self, question: str, passage: str) -> ReaderScore: ...


def _optional_module(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise ImportError(f"{INSTALL_HINT} (빠진 모듈: {name})") from exc


def _input_names(session: OnnxSession, names: Sequence[str] | None) -> frozenset[str]:
    got = frozenset(names if names is not None else (item.name for item in session.get_inputs()))
    if not {"input_ids", "attention_mask"} <= got:
        raise ValueError("ONNX 세션에 input_ids·attention_mask 입력이 없어요")
    return got


def _encode(tokenizer: PairTokenizer, question: str, passage: str) -> PairEncoding:
    try:
        return tokenizer.encode(question, passage)
    except Exception as exc:  # 질문이 너무 길면 tokenizers가 자르지 못하고 오류를 낸다 → 보류로 이어지게 ValueError
        raise ValueError(f"질문·근거를 토큰으로 바꾸지 못했어요: {type(exc).__name__}") from exc


def _feeds(enc: PairEncoding, input_names: frozenset[str], *, max_length: int) -> dict[str, np.ndarray]:
    ids = list(enc.ids)
    mask = list(enc.attention_mask)
    n = len(ids)
    if n == 0:
        raise ValueError("빈 입력은 점수화할 수 없어요")
    if n > max_length:
        raise ValueError(f"토큰 길이({n})가 상한({max_length})을 넘었어요")
    if len(mask) != n:
        raise ValueError("input_ids와 attention_mask 길이가 달라요")
    feeds: dict[str, np.ndarray] = {
        "input_ids": np.asarray([ids], dtype=np.int64),
        "attention_mask": np.asarray([mask], dtype=np.int64),
    }
    if "token_type_ids" in input_names:
        type_ids = list(enc.type_ids)
        if len(type_ids) != n:
            raise ValueError("token_type_ids 길이가 input_ids와 달라요")
        feeds["token_type_ids"] = np.asarray([type_ids], dtype=np.int64)
    return feeds


def cross_logit(outputs: Sequence[Any]) -> float:
    """cross-encoder 출력 하나(배치 1)에서 로짓을 꺼낸다. 모양·유한성을 확인한다."""
    if not outputs:
        raise ValueError("ONNX 세션이 출력을 내지 않았어요")
    raw = np.asarray(outputs[0], dtype=np.float64)
    if raw.size != 1:
        raise ValueError(f"cross-encoder 출력 모양이 이상해요: {raw.shape}")
    value = float(raw.reshape(-1)[0])
    if not math.isfinite(value):
        raise ValueError("cross-encoder 로짓이 유한한 수가 아니에요")
    return value


def _logit_row(raw: Any, name: str) -> np.ndarray:
    try:
        arr = np.asarray(raw, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 로짓을 숫자 배열로 읽을 수 없어요") from exc
    if arr.ndim == 2 and arr.shape[0] == 1:
        arr = arr[0]
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"{name} 로짓 모양이 이상해요: {arr.shape}")
    return arr


def decode_qa(
    encoding: PairEncoding, outputs: Sequence[Any], *, max_answer_tokens: int = MAX_ANSWER_TOKENS
) -> QaDecode:
    """QA 모델 start·end 로짓에서 최고 점수 span을 고른다(exp/reader-probe와 같은 규칙).

    - 정답 span 점수 = start[i] + end[j] (i ≤ j, j − i < max_answer_tokens, 둘 다 두 번째 시퀀스 토큰).
    - null 점수 = start[0] + end[0] ([CLS]·[CLS]).
    - p_null = softmax(start, [CLS]+근거 토큰)[0] × softmax(end, [CLS]+근거 토큰)[0].
    """
    if not 1 <= max_answer_tokens <= 4096:
        raise ValueError("max_answer_tokens는 1~4096이어야 해요")
    if len(outputs) < 2:
        raise ValueError("QA 세션은 start·end 로짓 두 개를 내야 해요")
    s = _logit_row(outputs[0], "start")
    t = _logit_row(outputs[1], "end")
    n = s.size
    seq_ids = list(encoding.sequence_ids)
    offsets = list(encoding.offsets)
    if len(t) != n or len(seq_ids) != n or len(encoding.ids) != n or len(offsets) != n:
        raise ValueError("QA 로짓 길이와 토큰 정보 길이가 달라요")
    if not (np.isfinite(s).all() and np.isfinite(t).all()):
        raise ValueError("QA 로짓에 유한한 수가 아닌 값이 있어요")
    ok = np.fromiter((sid == 1 for sid in seq_ids), dtype=bool, count=n)
    if not ok.any():
        raise ValueError("근거 구간(두 번째 시퀀스) 토큰이 없어요")

    null_logit = float(s[0] + t[0])
    s2 = np.where(ok, s, -np.inf)
    t2 = np.where(ok, t, -np.inf)
    idx = np.arange(n)
    allowed = (idx[None, :] >= idx[:, None]) & (idx[None, :] - idx[:, None] < max_answer_tokens)
    joint = np.where(allowed, s2[:, None] + t2[None, :], -np.inf)
    i, j = np.unravel_index(int(np.argmax(joint)), joint.shape)
    span_logit = float(joint[i, j])
    if not math.isfinite(span_logit):
        raise ValueError("유효한 정답 span이 없어요")

    keep = ok.copy()
    keep[0] = True

    def cls_prob(logits: np.ndarray) -> float:
        z = np.where(keep, logits, -np.inf)
        e = np.exp(z - z.max())
        return float(e[0] / e.sum())

    p_null = cls_prob(s) * cls_prob(t)
    start, end = offsets[i], offsets[j]
    return QaDecode(span_logit, null_logit, p_null, int(start[0]), int(end[1]))


class CrossEncoderRunner:
    """cross-encoder ONNX 세션(ko 게이트: bge-reranker-v2-m3 q8)을 쌍 로짓으로 감싼다."""

    kind: Literal["logit"] = "logit"

    def __init__(
        self,
        session: OnnxSession,
        tokenizer: PairTokenizer,
        *,
        input_names: Sequence[str] | None = None,
        max_length: int = 512,
    ) -> None:
        if not 16 <= max_length <= 4096:
            raise ValueError("max_length는 16~4096이어야 해요")
        self.session = session
        self.tokenizer = tokenizer
        self.max_length = max_length
        self.input_names = _input_names(session, input_names)

    def score(self, question: str, passage: str) -> ReaderScore:
        enc = _encode(self.tokenizer, question, passage)
        outputs = self.session.run(None, _feeds(enc, self.input_names, max_length=self.max_length))
        return ReaderScore(score=cross_logit(outputs))


class QaRunner:
    """span 추출 QA ONNX 세션(en: deberta-v3-large, ko 문장 선택: mdeberta fp32)을 감싼다."""

    def __init__(
        self,
        session: OnnxSession,
        tokenizer: PairTokenizer,
        *,
        kind: gate.ScoreKind = "margin",
        input_names: Sequence[str] | None = None,
        max_length: int = 512,
        max_answer_tokens: int = MAX_ANSWER_TOKENS,
    ) -> None:
        if kind == "logit":
            raise ValueError("QA 모델은 logit 점수를 낼 수 없어요")
        if not 16 <= max_length <= 4096:
            raise ValueError("max_length는 16~4096이어야 해요")
        if not 1 <= max_answer_tokens < max_length:
            raise ValueError("max_answer_tokens는 1 이상 max_length 미만이어야 해요")
        self.session = session
        self.tokenizer = tokenizer
        self.kind: gate.ScoreKind = kind
        self.max_length = max_length
        self.max_answer_tokens = max_answer_tokens
        self.input_names = _input_names(session, input_names)

    def score(self, question: str, passage: str) -> ReaderScore:
        enc = _encode(self.tokenizer, question, passage)
        outputs = self.session.run(None, _feeds(enc, self.input_names, max_length=self.max_length))
        decoded = decode_qa(enc, outputs, max_answer_tokens=self.max_answer_tokens)
        value = gate.qa_score(
            self.kind,
            span_logit=decoded.span_logit,
            null_logit=decoded.null_logit,
            p_null=decoded.p_null,
        )
        span = (decoded.start, decoded.end) if 0 <= decoded.start < decoded.end else None
        return ReaderScore(value, span, decoded.span_logit, decoded.null_logit, decoded.p_null)


def load_onnx_session(model_path: Path, *, intra_op_num_threads: int = 2) -> OnnxSession:
    """로컬 ONNX 파일 하나로 CPU 세션을 만든다. 내려받지 않는다(파일이 없으면 FileNotFoundError)."""
    ort = _optional_module("onnxruntime")
    path = Path(model_path)
    if not path.is_file():
        raise FileNotFoundError(f"ONNX 모델 파일이 없어요: {path}")
    if not 1 <= intra_op_num_threads <= 64:
        raise ValueError("intra_op_num_threads는 1~64여야 해요")
    options = ort.SessionOptions()
    options.intra_op_num_threads = intra_op_num_threads
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


def load_tokenizer(tokenizer_path: Path, *, max_length: int = 512) -> PairTokenizer:
    """tokenizer.json을 읽고 질문은 그대로, 근거(두 번째 시퀀스)만 max_length로 자른다(패딩 없음)."""
    tokenizers = _optional_module("tokenizers")
    path = Path(tokenizer_path)
    if not path.is_file():
        raise FileNotFoundError(f"토크나이저 파일이 없어요: {path}")
    if not 16 <= max_length <= 4096:
        raise ValueError("max_length는 16~4096이어야 해요")
    tokenizer = tokenizers.Tokenizer.from_file(str(path))
    tokenizer.no_padding()
    tokenizer.enable_truncation(max_length=max_length, strategy="only_second")
    return tokenizer


def _find_tokenizer(model_path: Path, tokenizer_file: str = "tokenizer.json") -> Path:
    """모델 옆 폴더 또는 그 위 폴더에서 tokenizer.json을 찾는다(onnex repo는 보통 위 폴더)."""
    for folder in (model_path.parent, model_path.parent.parent):
        candidate = folder / tokenizer_file
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"토크나이저 파일({tokenizer_file})을 {model_path.parent} 위아래에서 찾지 못했어요")


SessionFactory = Callable[..., OnnxSession]
TokenizerFactory = Callable[..., PairTokenizer]


def build_runner(
    spec: ReaderModelSpec,
    model_path: Path,
    tokenizer_path: Path | None = None,
    *,
    score_kind: gate.ScoreKind | None = None,
    max_length: int = 512,
    session_factory: SessionFactory = load_onnx_session,
    tokenizer_factory: TokenizerFactory = load_tokenizer,
) -> ReaderRunner:
    """명세 하나로 러너를 만든다. 파일은 로컬에 있어야 하며 없으면 내려받지 않고 실패한다."""
    model = Path(model_path)
    tok = Path(tokenizer_path) if tokenizer_path is not None else _find_tokenizer(model, spec.tokenizer_file)
    session = session_factory(model)
    tokenizer = tokenizer_factory(tok, max_length=max_length)
    if spec.kind == "cross":
        if score_kind not in (None, "logit"):
            raise ValueError(f"cross-encoder 모델에는 logit만 쓸 수 있어요: {score_kind}")
        return CrossEncoderRunner(session, tokenizer, max_length=max_length)
    if score_kind is None:
        raise ValueError("QA 모델에는 점수 종류(margin·span·p_ans)가 필요해요")
    return QaRunner(session, tokenizer, kind=score_kind, max_length=max_length)


@dataclass(frozen=True)
class PolicyReader:
    """한 언어 정책용 게이트·문장 선택 러너 묶음."""

    policy: gate.ReaderPolicy
    gate_runner: ReaderRunner
    sentence_runner: ReaderRunner | None = None
    support_runner: ReaderRunner | None = None

    def answer(
        self,
        question: str,
        evidence: Sequence[gen.EvidenceItem],
        *,
        max_sentences: int = 3,
        min_overlap: float = 0.5,
        deduplicate: bool = False,
        rare_terms: bool = False,
        rules: frozenset[str] | None = None,
        checkpoint: Callable[[], None] | None = None,
    ) -> tuple[gen.GenResult, gate.GateDecision]:
        return read(
            question,
            evidence,
            self.policy,
            self.gate_runner,
            self.sentence_runner,
            self.support_runner,
            max_sentences=max_sentences,
            min_overlap=min_overlap,
            deduplicate=deduplicate,
            rare_terms=rare_terms,
            rules=rules,
            checkpoint=checkpoint,
        )

    def judge(
        self,
        question: str,
        evidence: Sequence[gen.EvidenceItem],
        *,
        checkpoint: Callable[[], None] | None = None,
    ) -> tuple[gen.GenResult | None, gate.GateDecision]:
        """LLM 답변 앞에서 판정만 한다. 닫히거나 모델 실행이 실패하면 보류 결과를, 열리면 None을 돌려준다."""
        try:
            scores = [x.score for x in _score_all(self.gate_runner, question, evidence, checkpoint)]
            scores = _with_support(scores, self.policy, self.support_runner, question, evidence, checkpoint)
        except LLMError:
            raise  # 시간 초과·취소는 모델 실패가 아니다
        except Exception as exc:  # 모델·세션 오류는 답하지 않는 쪽(보류)으로 닫는다
            decision = gate.decide([], self.policy.threshold)
            return _abstain(decision, READER_FAILED, reader_error=type(exc).__name__), decision
        decision = gate.decide(scores, self.policy.threshold)
        return (None if decision.open else _abstain(decision, gate.closed_reason(evidence))), decision


def reader_files(language: str) -> list[ReaderModelSpec]:
    """한 언어 정책에 필요한 모델 명세."""
    specs = model_specs(language)
    return [m for m in (specs.gate, specs.sentence, specs.support) if m is not None]


def missing_models(root: Path, language: str, *, verify: bool = False) -> list[ReaderModelSpec]:
    """모델 라이브러리 폴더에 없거나 고정 revision과 다른 모델."""
    return [
        m for m in reader_files(language) if installed_files(root / m.id, m.revision, m.files, verify=verify) is None
    ]


def load_policy_reader(root: Path, language: str) -> PolicyReader:
    """모델 라이브러리 폴더에서 한 언어의 판독기를 만든다. 해시가 다르거나 없으면 실패한다."""
    if missing := missing_models(root, language, verify=True):
        raise ValueError(f"독해 모델이 없거나 해시가 달라요: {', '.join(m.id for m in missing)}")
    specs = model_specs(language)
    return build_policy_reader(
        language,
        gate_model=root / specs.gate.id / specs.gate.file,
        sentence_model=root / specs.sentence.id / specs.sentence.file if specs.sentence else None,
        support_model=root / specs.support.id / specs.support.file if specs.support else None,
    )


def build_policy_reader(
    language: str,
    *,
    gate_model: Path,
    gate_tokenizer: Path | None = None,
    sentence_model: Path | None = None,
    sentence_tokenizer: Path | None = None,
    support_model: Path | None = None,
    support_tokenizer: Path | None = None,
    max_length: int = 512,
    session_factory: SessionFactory = load_onnx_session,
    tokenizer_factory: TokenizerFactory = load_tokenizer,
) -> PolicyReader:
    """언어 정책(ko·en)대로 로컬 ONNX 파일에서 PolicyReader를 만든다. 네트워크·다운로드 0.

    ko는 문장 선택 모델(mdeberta fp32)이 정책의 일부라 sentence_model이 필수다.
    en은 게이트 모델이 문장 선택까지 하므로 sentence_model을 받지 않고, 1등 근거를 확인할 support_model이 필수다.
    """
    policy = gate.policy_for(language)
    specs = model_specs(language)
    if specs.sentence is not None and sentence_model is None:
        raise ValueError(f"{language} 정책은 문장 선택 모델이 필요해요: sentence_model 경로를 넘겨 주세요")
    if specs.sentence is None and sentence_model is not None:
        raise ValueError(f"{language} 정책은 게이트 모델 하나로 문장 선택까지 해요: sentence_model을 넘기지 마세요")
    if (specs.support is None) != (support_model is None):
        need = "필요해요" if specs.support else "쓰지 않아요"
        raise ValueError(f"{language} 정책은 1등 근거를 확인하는 모델이 {need}: support_model")
    gate_runner = build_runner(
        specs.gate,
        gate_model,
        gate_tokenizer,
        score_kind=policy.score,
        max_length=max_length,
        session_factory=session_factory,
        tokenizer_factory=tokenizer_factory,
    )
    sentence_runner: ReaderRunner | None = None
    if specs.sentence is not None and sentence_model is not None:
        sentence_runner = build_runner(
            specs.sentence,
            sentence_model,
            sentence_tokenizer,
            score_kind="span",
            max_length=max_length,
            session_factory=session_factory,
            tokenizer_factory=tokenizer_factory,
        )
    support_runner: ReaderRunner | None = None
    if specs.support is not None and support_model is not None:
        support_runner = build_runner(
            specs.support,
            support_model,
            support_tokenizer,
            score_kind="logit",
            max_length=max_length,
            session_factory=session_factory,
            tokenizer_factory=tokenizer_factory,
        )
    return PolicyReader(policy, gate_runner, sentence_runner, support_runner)


def _abstain(decision: gate.GateDecision, reason: str, **extra: Any) -> gen.GenResult:
    return gen.GenResult(None, [], "abstained", notes={**decision.note(), "reason": reason, **extra})


READER_FAILED = "독해 모델 실행에 실패해 보류했어요"


def _score_all(
    runner: ReaderRunner,
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    checkpoint: Callable[[], None] | None = None,
) -> list[ReaderScore]:
    out: list[ReaderScore] = []
    for item in evidence:
        if checkpoint is not None:
            checkpoint()
        scored = runner.score(question, item.text)
        if not math.isfinite(scored.score):
            raise ValueError("독해 점수가 유한한 수가 아니에요")
        out.append(scored)
    return out


def _with_support(
    scores: list[float],
    policy: gate.ReaderPolicy,
    runner: ReaderRunner | None,
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    checkpoint: Callable[[], None] | None = None,
) -> list[float]:
    """정책이 확인 모델을 쓰면 1등 근거만 한 번 더 점수화해 더한다. 러너가 없으면 문턱이 맞지 않으므로 실패한다."""
    if policy.support_model is None or not scores:
        return scores
    if runner is None or runner.kind != "logit":
        raise ValueError("이 정책은 1등 근거를 확인하는 관련도 모델이 필요해요")
    best = max(range(len(scores)), key=lambda i: scores[i])
    return gate.supported(scores, policy, _score_all(runner, question, [evidence[best]], checkpoint)[0].score)


def read(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    policy: gate.ReaderPolicy,
    gate_runner: ReaderRunner,
    sentence_runner: ReaderRunner | None = None,
    support_runner: ReaderRunner | None = None,
    *,
    max_sentences: int = 3,
    min_overlap: float = 0.5,
    deduplicate: bool = False,
    rare_terms: bool = False,
    rules: frozenset[str] | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> tuple[gen.GenResult, gate.GateDecision]:
    """reader_gate 정책대로 근거를 점수화하고 `reader_gate.gated_extractive`로 답·보류를 정한다.

    - 점수는 근거마다 `gate_runner.score`, 문장 선택은 정책에 따라 다르다.
      - QA 게이트(en): 게이트 러너가 돌려준 span을 그대로 쓴다.
      - cross 게이트(ko): 게이트가 열렸을 때만 1등 근거 한 건에 `sentence_runner`를 돌려 span 문장을 얻는다.
    - 예외 안전: 게이트 추론이 실패하면(세션 오류·비유한 값·모양 불일치) 답하지 않고 보류한다.
      문장 선택 추론만 실패하면 span 문장을 빼고 추출형 답으로 계속한다.
    - 러너 점수 종류가 정책과 다르거나 sentence 러너가 QA가 아니면 설정 오류이므로 ValueError를 올린다.
    """
    if gate_runner.kind != policy.score:
        raise ValueError(f"게이트 러너 점수 종류({gate_runner.kind})가 정책({policy.score})과 달라요")
    if sentence_runner is not None:
        if sentence_runner.kind == "logit":
            raise ValueError("span 문장 선택은 QA 모델(span을 내는 모델)만 할 수 있어요")
        if policy.sentence_model is None:
            raise ValueError("이 정책에는 문장 선택 모델이 없어요")
        if gate_runner.kind != "logit":
            raise ValueError("QA 게이트 러너가 span을 내므로 sentence_runner를 따로 넘기지 마세요")
    if policy.support_model is not None and (support_runner is None or support_runner.kind != "logit"):
        raise ValueError("이 정책은 1등 근거를 확인하는 관련도 모델이 필요해요: support_runner")

    if not evidence:
        return gate.gated_extractive(
            question, evidence, [], policy, None, max_sentences=max_sentences, min_overlap=min_overlap
        )

    try:
        gate_scores = _score_all(gate_runner, question, evidence, checkpoint)
        scores = _with_support(
            [item.score for item in gate_scores], policy, support_runner, question, evidence, checkpoint
        )
    except LLMError:
        raise  # 시간 초과·취소는 모델 실패가 아니다
    except Exception as exc:  # 모델·세션 오류는 답하지 않는 쪽(보류)으로 닫는다
        decision = gate.decide([], policy.threshold)
        return _abstain(decision, READER_FAILED, reader_error=type(exc).__name__), decision

    spans: list[tuple[int, int] | None] | None = None
    if gate_runner.kind != "logit":
        spans = [item.span for item in gate_scores]
    notes_extra: dict[str, Any] = {}
    if policy.sentence_model is not None and gate_runner.kind == "logit":
        decision = gate.decide(scores, policy.threshold)
        if decision.open and decision.best_index is not None and sentence_runner is not None:
            picked_spans: list[tuple[int, int] | None] = [None] * len(evidence)
            spans = picked_spans
            try:
                picked = sentence_runner.score(question, evidence[decision.best_index].text)
                picked_spans[decision.best_index] = picked.span
            except Exception as exc:  # 문장 선택만 실패하면 span 문장 없이 추출형 답으로 계속한다
                notes_extra["reader_span_error"] = type(exc).__name__

    result, decision = gate.gated_extractive(
        question,
        evidence,
        scores,
        policy,
        spans,
        max_sentences=max_sentences,
        min_overlap=min_overlap,
        deduplicate=deduplicate,
        rare_terms=rare_terms,
        rules=rules,
    )
    if notes_extra:
        result.notes.update(notes_extra)
    return result, decision
