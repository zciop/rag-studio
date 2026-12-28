"""실패 판정 7종(rag_runtime, PLAN PART 09 · P14): 추적(Stage별 후보 위치)만으로 원인을 구분한다. LLM을 쓰지 않는다.

판정 순서(위쪽 단계가 우선):
1. system_error   시스템 오류: 실행 예외·시간 초과·색인 오류. 근거 부족으로 세지 않는다.
2. no_data        데이터 없음: gold 리비전이 평가 스냅샷에 없음(재매핑 필요). 7종 밖의 예외 상태.
3. 검색 단계(빠진 gold마다 판정하고, 가장 위쪽 원인을 문항 원인으로)
   - retrieval_miss 검색 누락: 어떤 retrieve 단계 후보에도 없음
   - filter_drop    필터 탈락: 앞 단계에 있다가 filter 단계에서 빠짐
   - rerank_drop    재순위 탈락: 앞 단계에 있다가 rerank 단계 top에서 빠짐
   - rank_low       순위 낮음: 융합 top에서 잘렸거나, 최종 후보에 있지만 k 밖
4. 생성 단계(검색은 성공)
   - abstain_wrong     근거 부족 판단: 답변 가능 + 근거가 생성 입력에 있었는데 '자료에 없음'으로 보류
   - generation_error  생성/인용 오류: 생성 오류·위조 인용·답변 불가 문항에 답함·인용이 gold와 겹치지 않음
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ..domain.schemas import Locator

CAUSES = (
    "retrieval_miss",
    "rank_low",
    "filter_drop",
    "rerank_drop",
    "abstain_wrong",
    "generation_error",
    "system_error",
)
CAUSE_LABEL = {
    "retrieval_miss": "검색 누락",
    "rank_low": "순위 낮음",
    "filter_drop": "필터 탈락",
    "rerank_drop": "재순위 탈락",
    "abstain_wrong": "근거 부족 판단",
    "generation_error": "생성/인용 오류",
    "system_error": "시스템 오류",
    "no_data": "데이터 없음",
    # 아래는 추적만으로 정하지 않는다. 문항 분석(failure_case)의 가설을 사람이 확정할 때 쓴다.
    "structure_loss": "문서 구조 손실",
    "row_column": "행·열 선택",
    "period_unit": "기간·단위",
    "calculation": "계산",
    "over_abstain": "과보류",
}
_UPSTREAM = ("retrieval_miss", "filter_drop", "rerank_drop", "rank_low")


@dataclass(frozen=True)
class StageView:
    name: str  # "노드ID:노드타입"
    candidates: Sequence[Locator]  # 순위대로

    @property
    def type(self) -> str:
        return self.name.split(":", 1)[-1]


@dataclass
class CaseTrace:
    answerable: bool
    gold: Sequence[Locator]
    stages: Sequence[StageView] = ()  # 검색 단계(생성 제외), 실행 순서
    k: int = 5
    gold_in_snapshot: bool = True
    system_error: str | None = None
    answer_status: str | None = None  # answered | abstained | error | None(검색만)
    answer_error_code: str | None = None
    citations: Sequence[Locator] = ()
    evidence: Sequence[Locator] = ()  # 생성 입력(근거)
    notes: dict[str, Any] = field(default_factory=dict)
    edges: Sequence[tuple[str, str]] = ()  # 실제 버전의 DAG 연결


def _rank(cands: Sequence[Locator], g: Locator) -> int | None:
    return next((i for i, c in enumerate(cands, 1) if g.matches(c)), None)


def _graph_loss(t: CaseTrace, ranks: dict[str, int | None]) -> StageView | None:
    """최종 선택 후보의 조상 노드에서 실제 연결된 후보 손실만 찾는다."""
    if not t.edges or not t.stages:
        return None
    by_id = {st.name.split(":", 1)[0]: st for st in t.stages if st.type != "selected_candidates"}
    target = t.stages[-1].name.split(":", 1)[0]
    ancestors = {target}
    while True:
        expanded = ancestors | {a for a, b in t.edges if b in ancestors}
        if expanded == ancestors:
            break
        ancestors = expanded
    losses = []
    for a, b in t.edges:
        if a in by_id and b in by_id and b in ancestors:
            parent, child = by_id[a], by_id[b]
            if ranks[parent.name] is not None and ranks[child.name] is None:
                losses.append(child)
    return next((st for st in reversed(t.stages) if st in losses), None)


def gold_verdicts(t: CaseTrace) -> list[dict[str, Any]]:
    """gold마다 단계별 순위와 판정. DAG가 있으면 실제 연결의 손실만 진단한다."""
    out = []
    final = t.stages[-1].candidates if t.stages else []
    for gi, g in enumerate(t.gold):
        ranks = {st.name: _rank(st.candidates, g) for st in t.stages}
        fr = _rank(final, g)
        v: dict[str, Any] = {"gold_index": gi, "ranks": ranks, "lost_at": None, "verdict": "ok", "final_rank": fr}
        # 병렬 분기나 인접 문맥 확장에서 근거가 다시 등장하면 앞 단계 누락을 실패로 집계하지 않는다.
        if fr is not None:
            if fr > t.k:
                v["verdict"] = "rank_low"
        else:
            observed = [i for i, st in enumerate(t.stages) if ranks[st.name] is not None]
            lost = _graph_loss(t, ranks) if t.edges else t.stages[observed[-1] + 1] if observed else None
            if lost is None:
                v["verdict"] = "retrieval_miss"
            else:
                v["lost_at"] = lost.name
                v["verdict"] = (
                    "filter_drop"
                    if lost.type.startswith("filter.")
                    else "rerank_drop"
                    if lost.type.startswith("rerank.")
                    else "rank_low"
                )
        out.append(v)
    return out


def evidence_coverage(t: CaseTrace) -> dict[str, Any] | None:
    """Trace-only overlap coverage, not semantic entailment or a replacement for Recall."""
    if t.system_error or not t.answerable or not t.gold or not t.gold_in_snapshot or t.answer_status is None:
        return None
    final = t.stages[-1].candidates[: t.k] if t.stages else []
    found = [i for i, gold in enumerate(t.gold) if any(gold.matches(c) for c in final)]
    supplied = [i for i, gold in enumerate(t.gold) if any(gold.matches(c) for c in t.evidence)]
    total = len(t.gold)
    return {
        "gold": total,
        "retrieved": len(found),
        "supplied": len(supplied),
        "missing_input_indices": sorted(set(found) - set(supplied)),
        "status": (
            "retrieval_incomplete"
            if len(found) < total
            else "generation_input_incomplete"
            if len(supplied) < total
            else "complete"
        ),
    }


def classify(t: CaseTrace) -> dict[str, Any]:
    """{cause | None, verdicts, hypotheses[{cause, label, strength, evidence}]}. None = 실패 아님."""
    if t.system_error:
        return _out("system_error", [], f"실행 실패: {t.system_error}")
    if t.answerable and t.gold and not t.gold_in_snapshot:
        return _out("no_data", [], "정답 근거의 리비전이 평가 스냅샷에 없어요(재매핑 필요)")
    verdicts = gold_verdicts(t) if (t.answerable and t.gold) else []
    missing = [v for v in verdicts if v["verdict"] != "ok"]
    if missing:
        cause = min((v["verdict"] for v in missing), key=_UPSTREAM.index)
        hyps = [_hyp(cause, "strong", _why(cause, missing, len(verdicts)))]
        for other in sorted({v["verdict"] for v in missing} - {cause}, key=_UPSTREAM.index):
            hyps.append(_hyp(other, "medium", _why(other, missing, len(verdicts))))
        return {"cause": cause, "verdicts": verdicts, "hypotheses": hyps}
    if t.answer_status is None:  # 검색만 평가
        return {"cause": None, "verdicts": verdicts, "hypotheses": []}
    if t.answer_status == "error":
        code = t.answer_error_code or "생성 오류"
        return {
            "cause": "generation_error",
            "verdicts": verdicts,
            "hypotheses": [_hyp("generation_error", "strong", f"생성 단계 오류({code})")],
        }
    if not t.answerable:
        if t.answer_status == "answered":
            return {
                "cause": "generation_error",
                "verdicts": verdicts,
                "hypotheses": [_hyp("generation_error", "strong", "자료에 없는 질문인데 답을 만들었어요")],
            }
        return {"cause": None, "verdicts": verdicts, "hypotheses": []}
    if t.answer_status == "abstained":
        in_ev = sum(1 for g in t.gold if any(g.matches(e) for e in t.evidence))
        strength = "strong" if in_ev else "medium"
        msg = (
            f"정답 근거 {in_ev}/{len(t.gold)}개가 생성 입력에 있었는데 '자료에 없음'으로 답했어요"
            if in_ev
            else "검색 top-k에는 있었지만 생성 입력(근거 수)에서 빠져 답을 보류했어요"
        )
        return {"cause": "abstain_wrong", "verdicts": verdicts, "hypotheses": [_hyp("abstain_wrong", strength, msg)]}
    if t.gold and not any(g.matches(c) for g in t.gold for c in t.citations):
        return {
            "cause": "generation_error",
            "verdicts": verdicts,
            "hypotheses": [_hyp("generation_error", "medium", "답의 인용이 정답 근거와 겹치지 않아요")],
        }
    return {"cause": None, "verdicts": verdicts, "hypotheses": []}


def _hyp(cause: str, strength: str, evidence: str) -> dict[str, str]:
    return {"cause": cause, "label": CAUSE_LABEL[cause], "strength": strength, "evidence": evidence}


def _out(cause: str, verdicts: list[dict[str, Any]], msg: str) -> dict[str, Any]:
    return {"cause": cause, "verdicts": verdicts, "hypotheses": [_hyp(cause, "strong", msg)]}


def _why(cause: str, missing: list[dict[str, Any]], n_gold: int) -> str:
    vs = [v for v in missing if v["verdict"] == cause]
    head = f"정답 근거 {n_gold}개 중 {len(vs)}개"
    if cause == "retrieval_miss":
        return f"{head}가 어떤 검색 단계 후보에도 없어요"
    if cause in ("filter_drop", "rerank_drop"):
        return f"{head}가 {vs[0]['lost_at']} 단계에서 빠졌어요"
    lost = vs[0]["lost_at"]
    if lost:
        return f"{head}가 {lost} 단계 top에서 잘렸어요"
    fr = vs[0].get("final_rank")
    return f"{head}가 최종 후보 {fr}위로 k 밖이에요" if fr else f"{head}가 최종 후보에 없어요"
