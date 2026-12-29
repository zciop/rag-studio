"""노드 레지스트리(rag_runtime, PLAN PART 11 '규칙').

node type → (레인, 파라미터 모델(JSON Schema 원천), 입력 포트, 출력 포트, 설명).
UI 노드 라이브러리·인스펙터 폼·검증·실행이 모두 이 표에서 나온다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..domain.schemas import PipelineSpec
from .reasoning import Validity

Lane = Literal["offline", "online"]


class _P(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceSnapshotP(_P):
    snapshot_id: str = Field("", title="스냅샷", description="비우면 가장 최근 스냅샷")


class IndexBM25P(_P):
    tokenizer: Literal["kiwi", "char_bigram", "multilingual"] = Field(
        "kiwi",
        title="토크나이저",
        description="한국어는 Kiwi, 영어·여러 언어는 multilingual, 설치가 어려우면 문자 bigram",
    )
    k1: float = Field(1.2, ge=0.1, le=3.0, title="k1", description="단어 반복의 효과 상한")
    b: float = Field(0.75, ge=0.0, le=1.0, title="b", description="문서 길이 보정 정도")


class IndexDenseP(_P):
    embedder: Literal["onnx.e5_small_q8", "onnx.bge_m3_q8", "hash"] = Field(
        "onnx.e5_small_q8",
        title="임베딩 모델",
        description="BGE-M3는 모델 라이브러리에서 따로 설치. hash는 테스트용(의미 이해 없음)",
    )


class QueryInputP(_P):
    pass


class RetrieveP(_P):
    k: int = Field(20, ge=1, le=200, title="후보 수 (Top-K)", description="다음 단계로 넘길 후보 수")


class FuseRRFP(_P):
    k: int = Field(60, ge=1, le=1000, title="RRF k", description="순위 결합 상수. 보통 60")
    top: int = Field(10, ge=1, le=200, title="결합 후 남길 수")
    dense_weight: float = Field(
        0.5, ge=0.0, le=1.0, title="의미 검색 비중", description="직접 BM25+Dense 두 갈래에서만 변경"
    )
    cross_language: Literal["mix", "dense"] = Field(
        "mix",
        title="질문과 자료의 언어가 다를 때",
        description="dense는 의미 검색이 찾은 자료의 언어가 질문과 다르면 단어 검색 결과를 섞지 않아요",
    )


class IndexSparseP(_P):
    method: Literal["tfidf"] = Field(
        "tfidf", title="방식", description="TF-IDF(모델 불필요). 학습형 sparse(BGE-M3)는 선택 설치"
    )
    tokenizer: Literal["kiwi", "char_bigram", "multilingual"] = Field("kiwi", title="토크나이저")


class QueryExpandP(_P):
    method: Literal["keywords"] = Field("keywords", title="방식", description="원 질문 + 핵심어(명사·용언) 질의")
    max_queries: int = Field(2, ge=1, le=3, title="질의 수")


class RerankLexicalP(_P):
    top: int = Field(10, ge=1, le=100, title="남길 수")
    tokenizer: Literal["kiwi", "char_bigram", "multilingual"] = Field("kiwi", title="토크나이저")
    strategy: Literal["coverage", "rank_blend"] = Field(
        "coverage", title="재순위 방식", description="기존 포함률 또는 원래 검색 순위를 보존하는 순위 결합"
    )
    lexical_weight: float = Field(0.25, ge=0.0, le=1.0, title="결합 시 핵심어 순위 비중")


class RerankCrossP(_P):
    model: Literal["onnx.minilm_cross_q8", "onnx.bge_reranker_v2_m3_q8"] = Field(
        "onnx.minilm_cross_q8", title="재순위 모델", description="MiniLM은 영어, BGE는 한국어·영어 등 여러 언어"
    )
    prefix: int = Field(20, ge=1, le=50, title="모델 평가 후보 수")
    weight: float = Field(0.25, ge=0, le=1, title="신경망 순위 비중")


class ExpandParentP(_P):
    window: int = Field(1, ge=0, le=3, title="앞뒤 청크 수", description="찾은 청크 앞뒤로 함께 읽을 청크 수")


class ReaderP(_P):
    """답변 노드가 함께 쓰는 Reader Gate 설정."""

    reader_gate: Literal["off", "ko", "en"] = Field(
        "off",
        title="Reader Gate",
        description="켜면 로컬 모델이 근거에 답이 있는지 먼저 확인하고, 없으면 보류해요. 모델은 설정에서 설치하세요",
    )
    reader_threshold: float = Field(
        0.0, ge=0.0, le=20.0, title="Reader Gate 문턱", description="0이면 언어별로 재어 둔 값을 써요"
    )


class AnswerExtractiveP(ReaderP):
    evidence_k: int = Field(5, ge=1, le=20, title="근거 후보 수", description="답을 만들 때 읽을 상위 후보 수")
    max_sentences: int = Field(3, ge=1, le=10, title="최대 문장 수")
    min_overlap: float = Field(
        0.34, ge=0.0, le=1.0, title="최소 겹침", description="질문 핵심어 중 문장에 있어야 하는 비율. 못 넘으면 보류"
    )
    deduplicate: bool = Field(False, title="중복 근거 문장 제거")
    rare_terms: bool = Field(False, title="희귀 핵심어 우선 (실험)", description="입력 근거 내 드문 질문 단어에 가중치")
    tables: bool = Field(
        False,
        title="표 계산",
        description="엑셀 표·PDF 선 표를 묻는 질문이면 맞는 칸을 찾아 계산. 확실하지 않으면 문장으로 답함",
    )
    # 아래 셋은 answer_policy.EXPERIMENTAL과 이름이 같다. 사람이 켤 때만 작동한다.
    other_topic: bool = Field(
        False,
        title="핵심 낱말이 없으면 보류 (실험)",
        description="근거 없는 답이 줄지만 맞던 답도 일부 보류해요. 같은 문항으로 비교한 뒤 켜세요",
    )
    asked_quantity: bool = Field(
        False,
        title="수량을 물으면 수량만 답하기 (실험)",
        description="수량이 없는 문장은 답에 쓰지 않아요. 보류가 늘어요",
    )
    asked_formula: bool = Field(
        False, title="읽지 못한 수식이면 보류 (실험)", description="수식을 물었는데 읽힌 수식이 없으면 보류해요"
    )


class AnswerLLMP(ReaderP):
    provider_id: str = Field("ollama", title="제공자", description="앱 설정 > AI 모델·API의 제공자 ID")
    model: str = Field("qwen2.5:7b", title="모델")
    evidence_k: int = Field(5, ge=1, le=20, title="근거 후보 수")
    max_tokens: int = Field(512, ge=16, le=4096, title="최대 출력 토큰")
    temperature: float = Field(0.0, ge=0.0, le=1.0, title="온도")
    prompt_profile: Literal["legacy", "grounded"] = Field("legacy", title="근거 답변 프롬프트")
    recover_missing_citation: bool = Field(False, title="인용 누락 시 로컬 재시도 (실험)")
    context_keep: float = Field(
        1.0,
        ge=0.3,
        le=1.0,
        title="문맥 예산",
        description="1이면 그대로. 1보다 작으면 겹치는 근거를 빼고 근거 글자 수의 이 비율 안에서만 모델에 넘겨요",
    )


class ContextP(_P):
    max_turns: int = Field(2, ge=1, le=5, title="이전 질문 수")


class DecomposeP(_P):
    max_queries: int = Field(3, ge=2, le=4, title="최대 하위 질의 수")


class TemporalP(_P):
    reference_date: str = Field("", title="기준일 (YYYY-MM-DD)", description="비우면 상대 시간은 해석하지 않아요")
    validity: dict[str, Validity] = Field(
        default_factory=dict,
        title="리비전별 유효기간",
        description="effective_from/to/subject, facts: 항목별 value/unit (내보내기에 포함)",
    )

    @model_validator(mode="after")
    def valid_reference(self) -> TemporalP:
        if self.reference_date:
            date.fromisoformat(self.reference_date)
        return self


class TemporalRetrieveP(TemporalP):
    k: int = Field(20, ge=1, le=200, title="후보 수 (Top-K)")


class AdaptiveP(RetrieveP):
    min_hits: int = Field(3, ge=1, le=20, title="추가 검색 기준 후보 수")
    focus_codes: bool = Field(False, title="오류 코드 중심 추가 검색")


class CorrectiveP(RetrieveP):
    min_coverage: float = Field(0.65, ge=0.0, le=1.0, title="핵심어 커버리지 재검색 기준")
    quality_k: int = Field(3, ge=1, le=10, title="커버리지 확인 후보 수")


class MultiHopP(RetrieveP):
    max_hops: int = Field(2, ge=1, le=3, title="최대 검색 단계")
    bridge_terms: bool = Field(
        False, title="영어 고유명사 연결 검색 (실험)", description="명시 참조가 없을 때만 추가 검색"
    )


class GraphIndexP(_P):
    metadata_titles: bool = Field(False, title="파일 이름 참조 연결")


class IndexedGraphRetrieveP(RetrieveP):
    seed_k: int = Field(2, ge=1, le=5, title="그래프 시작 근거 수")
    max_depth: int = Field(2, ge=1, le=2, title="최대 관계 단계")
    additions: int = Field(1, ge=1, le=3, title="추가 근거 최대 수")


class GraphRetrieveP(RetrieveP):
    seed_k: int = Field(2, ge=1, le=5, title="그래프 시작 근거 수")
    max_depth: int = Field(2, ge=1, le=2, title="최대 관계 단계")
    additions: int = Field(1, ge=1, le=3, title="추가 근거 최대 수")
    metadata_titles: bool = Field(False, title="파일 이름 참조 연결 (실험)")


class FilterMetaP(_P):
    expr: dict[str, Any] = Field(default_factory=dict, title="조건", description='예: {"year": {"gte": 2025}}')


@dataclass(frozen=True)
class NodeType:
    type: str
    lane: Lane
    label: str
    description: str
    params: type[_P]
    inputs: tuple[str, ...]  # 포트 타입(같은 타입 여러 개 허용 시 '*' 접미)
    output: str
    glossary: str | None = None

    def schema(self) -> dict[str, Any]:
        return self.params.model_json_schema()


REGISTRY: dict[str, NodeType] = {
    n.type: n
    for n in [
        NodeType(
            "source.snapshot",
            "offline",
            "스냅샷",
            "청크가 확정된 불변 스냅샷을 색인 입력으로",
            SourceSnapshotP,
            (),
            "corpus",
            "chunk",
        ),
        NodeType(
            "index.bm25", "offline", "BM25 색인", "키워드 검색 색인", IndexBM25P, ("corpus",), "bm25_index", "bm25"
        ),
        NodeType(
            "index.graph",
            "offline",
            "문서 관계 색인 (실험적)",
            "원문에 나타난 제목과 참조 관계를 저장해요",
            GraphIndexP,
            ("corpus",),
            "graph_index",
            "evidence_graph",
        ),
        NodeType(
            "index.dense",
            "offline",
            "Dense 색인",
            "문장 벡터 색인(임베딩)",
            IndexDenseP,
            ("corpus",),
            "dense_index",
            "embedding",
        ),
        NodeType("query.input", "online", "질문", "사용자 질문", QueryInputP, (), "query"),
        NodeType(
            "query.context",
            "online",
            "대화 맥락 (실험적)",
            "명시적 후속 질문에 이전 질문만 연결",
            ContextP,
            ("query",),
            "query",
            "conversation_context",
        ),
        NodeType(
            "query.decompose",
            "online",
            "질문 분해 (실험적)",
            "독립 질문을 제한된 하위 질의로 분해",
            DecomposeP,
            ("query",),
            "query",
            "question_decomposition",
        ),
        NodeType(
            "retrieve.adaptive",
            "online",
            "적응형 BM25 (실험적)",
            "후보 부족 시 핵심어로 한 번 더 검색",
            AdaptiveP,
            ("query", "bm25_index"),
            "candidates",
            "adaptive_retrieval",
        ),
        NodeType(
            "retrieve.corrective",
            "online",
            "Corrective BM25 (실험적)",
            "후보와 핵심어가 부족하면 한 번 재검색하고 기존 순위를 유지하며 보충",
            CorrectiveP,
            ("query", "bm25_index"),
            "candidates",
        ),
        NodeType(
            "retrieve.multihop",
            "online",
            "Multi-hop (실험적)",
            "원문의 명시적 참조를 따라 추가 검색",
            MultiHopP,
            ("query", "bm25_index"),
            "candidates",
            "multi_hop",
        ),
        NodeType(
            "retrieve.graph",
            "online",
            "근거 관계 검색 (실험적)",
            "BM25 시작 근거에서 실제 원문에 나타난 제목·명시 참조 관계만 추적",
            GraphRetrieveP,
            ("query", "bm25_index"),
            "candidates",
            "evidence_graph",
        ),
        NodeType(
            "retrieve.graph_indexed",
            "online",
            "저장된 관계 검색 (실험적)",
            "BM25 시작 근거에서 저장된 원문 관계를 탐색해요",
            IndexedGraphRetrieveP,
            ("query", "bm25_index", "graph_index"),
            "candidates",
            "evidence_graph",
        ),
        NodeType(
            "retrieve.temporal",
            "online",
            "유효기간 우선 검색 (실험적)",
            "검수된 유효기간으로 검색 대상부터 제한한 뒤 BM25 후보를 찾아요",
            TemporalRetrieveP,
            ("query", "bm25_index"),
            "candidates",
            "temporal_reasoning",
        ),
        NodeType(
            "filter.temporal",
            "online",
            "시간 필터 (실험적)",
            "기준일·리비전 유효기간 필터 및 겹침 경고",
            TemporalP,
            ("query", "candidates"),
            "candidates",
            "temporal_reasoning",
        ),
        NodeType(
            "retrieve.bm25",
            "online",
            "BM25 검색",
            "키워드로 후보 찾기",
            RetrieveP,
            ("query", "bm25_index"),
            "candidates",
            "bm25",
        ),
        NodeType(
            "retrieve.dense",
            "online",
            "Dense 검색",
            "의미로 후보 찾기",
            RetrieveP,
            ("query", "dense_index"),
            "candidates",
            "dense",
        ),
        NodeType(
            "fuse.rrf",
            "online",
            "RRF 결합",
            "여러 검색 결과를 순위로 합치기",
            FuseRRFP,
            ("candidates*",),
            "candidates",
            "rrf",
        ),
        NodeType(
            "index.sparse",
            "offline",
            "Sparse 색인",
            "TF-IDF 희소 벡터 색인",
            IndexSparseP,
            ("corpus",),
            "sparse_index",
            "sparse",
        ),
        NodeType(
            "query.expand",
            "online",
            "질의 확장",
            "질문을 여러 형태로 바꿔 각각 검색 후 RRF로 결합",
            QueryExpandP,
            ("query",),
            "query",
            "multi_query",
        ),
        NodeType(
            "retrieve.sparse",
            "online",
            "Sparse 검색",
            "희소 벡터 코사인으로 후보 찾기",
            RetrieveP,
            ("query", "sparse_index"),
            "candidates",
            "sparse",
        ),
        NodeType(
            "rerank.lexical",
            "online",
            "재순위(핵심어)",
            "질문 핵심어를 많이 담은 후보를 위로",
            RerankLexicalP,
            ("query", "candidates"),
            "candidates",
            "rerank",
        ),
        NodeType(
            "rerank.cross",
            "online",
            "Cross-Encoder (실험)",
            "설치된 모델로 상위 후보를 재순위, 나머지 순위 보존",
            RerankCrossP,
            ("query", "candidates"),
            "candidates",
            "rerank",
        ),
        NodeType(
            "expand.parent",
            "online",
            "부모 문맥 확장",
            "찾은 청크 앞뒤를 함께 묶고 겹치는 후보를 하나로",
            ExpandParentP,
            ("candidates",),
            "candidates",
            "parent_child",
        ),
        NodeType(
            "answer.extractive",
            "online",
            "추출형 답변",
            "근거 문장을 그대로 골라 답(생성 모델 없음, 0원)",
            AnswerExtractiveP,
            ("query", "candidates"),
            "answer",
            "extractive_answer",
        ),
        NodeType(
            "answer.llm",
            "online",
            "LLM 답변",
            "근거만 보고 LLM이 답을 쓰고 [번호]로 인용",
            AnswerLLMP,
            ("query", "candidates"),
            "answer",
            "llm_answer",
        ),
        NodeType(
            "filter.meta",
            "online",
            "메타데이터 필터",
            "조건에 맞지 않는 후보 제외(탈락 기록)",
            FilterMetaP,
            ("candidates",),
            "candidates",
        ),
    ]
}


class SpecError(Exception):
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        super().__init__("; ".join(i["message"] for i in issues))
        self.issues = issues


def validate_spec(spec: PipelineSpec) -> list[dict[str, Any]]:
    """레지스트리 기준 검증: 노드 타입·레인·파라미터·포트 타입·필수 입력·출력. 문제 목록(비면 통과)."""
    issues: list[dict[str, Any]] = []
    nodes = {n.id: n for n in spec.nodes}
    lane_of = {i: "offline" for i in spec.lanes.offline} | {i: "online" for i in spec.lanes.online}
    for n in spec.nodes:
        nt = REGISTRY.get(n.type)
        if nt is None:
            issues.append(
                {"node": n.id, "code": "NODE_TYPE_UNKNOWN", "message": f"{n.id}: 알 수 없는 노드 타입 {n.type}"}
            )
            continue
        if lane_of.get(n.id) != nt.lane:
            issues.append(
                {"node": n.id, "code": "NODE_LANE", "message": f"{n.id}: {nt.label}은 {nt.lane} 레인 노드예요"}
            )
        try:
            nt.params.model_validate(n.params)
        except ValidationError as e:
            for err in e.errors():
                loc = ".".join(str(x) for x in err["loc"])
                issues.append(
                    {"node": n.id, "code": "PARAM_INVALID", "param": loc, "message": f"{n.id}.{loc}: {err['msg']}"}
                )
    incoming: dict[str, list[str]] = {n.id: [] for n in spec.nodes}
    for a, b in spec.edges:
        incoming[b].append(a)
        if lane_of[a] == "online" and lane_of[b] == "offline":
            issues.append({"node": b, "code": "LANE_DIRECTION", "message": "질문에서 구축 레인으로 연결할 수 없어요"})
        ta, tb = REGISTRY.get(nodes[a].type), REGISTRY.get(nodes[b].type)
        if ta and tb and not any(p.rstrip("*") == ta.output for p in tb.inputs):
            issues.append(
                {
                    "node": b,
                    "code": "PORT_MISMATCH",
                    "message": f"{a}({ta.output}) → {b}: {tb.label}은 {', '.join(tb.inputs) or '입력 없음'}을 받아요",
                }
            )
    for n in spec.nodes:
        nt = REGISTRY.get(n.type)
        if not nt:
            continue
        got = [REGISTRY[nodes[s].type].output for s in incoming[n.id] if nodes[s].type in REGISTRY]
        if n.type == "fuse.rrf" and n.params.get("dense_weight", 0.5) != 0.5:
            types = sorted(nodes[src].type for src in incoming[n.id])
            if types != ["retrieve.bm25", "retrieve.dense"]:
                issues.append(
                    {
                        "node": n.id,
                        "code": "FUSION_WEIGHT_INPUT",
                        "message": "가중 결합에는 BM25와 Dense 직접 입력이 필요해요",
                    }
                )
        for p in nt.inputs:
            if not p.endswith("*") and got.count(p) > 1:
                issues.append(
                    {"node": n.id, "code": "PORT_MULTIPLE", "message": f"{n.id}: {p} 입력은 하나만 연결하세요"}
                )
            if p.rstrip("*") not in got:
                issues.append(
                    {
                        "node": n.id,
                        "code": "INPUT_MISSING",
                        "message": f"{n.id}: {p.rstrip('*')} 입력이 연결되지 않았어요",
                    }
                )
    outs = [n for n in spec.nodes if n.id in spec.lanes.online and not any(a == n.id for a, _ in spec.edges)]
    if spec.lanes.online and not any(
        REGISTRY.get(n.type) and REGISTRY[n.type].output in ("candidates", "answer") for n in outs
    ):
        issues.append({"node": None, "code": "NO_OUTPUT", "message": "질문 레인의 마지막 노드가 후보나 답을 내야 해요"})
    for root in ("source.snapshot", "query.input"):
        roots = [n for n in spec.nodes if n.type == root]
        if len(roots) != 1:
            issues.append({"node": None, "code": "ROOT_COUNT", "message": f"{root} 노드는 하나씩 필요해요"})
    answers = [n for n in spec.nodes if REGISTRY.get(n.type) and REGISTRY[n.type].output == "answer"]
    terminal_count = sum(REGISTRY.get(n.type) is not None and REGISTRY[n.type].output == "candidates" for n in outs)
    if not answers and terminal_count > 1:
        issues.append(
            {
                "node": None,
                "code": "OUTPUT_MULTIPLE",
                "message": "최종 후보가 여러 갈래예요 — 결합하거나 하나로 연결하세요",
            }
        )
    if len(answers) > 1:
        issues.append({"node": answers[1].id, "code": "ANSWER_MULTIPLE", "message": "답변 노드는 하나만 둘 수 있어요"})
    return issues


def params_of(spec: PipelineSpec, node_id: str) -> BaseModel:
    n = next(x for x in spec.nodes if x.id == node_id)
    return REGISTRY[n.type].params.model_validate(n.params)
