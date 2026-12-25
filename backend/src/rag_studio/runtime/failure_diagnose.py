"""Failure Graph 경량판 — 실패 원인 4태그 분류, 원클릭 수정 프리셋, 같은 질문셋 재실행 Before/After 영수증.

설계와 UI 연결 계약은 docs/FAILURE_DIAGNOSE_LITE.md. 모델·DB·네트워크를 쓰지 않는 순수 함수만 둔다.
같은 입력이면 같은 출력이고, 모든 수치는 호출자가 넘긴 관측값에서만 계산한다(가짜 수치 없음).

4태그와 우선순위(위가 먼저):
1. unsupported_trap     근거 부족·함정: 답할 수 없는 질문(기대 근거 없음)인데 답을 시도
2. table_parse_broken   표 깨짐: 표 질문인데 표 구조 파싱이 손상·저신뢰이고 평가를 통과하지 못함
3. retrieval_miss       검색 누락: 기대 근거(gold)가 top-k 안에 없음
4. threshold_too_strict 문턱 과민: 기대 근거는 top-k 안에 있었는데 게이트/문턱이 막아 보류

태그 밖의 실패(실행 오류·오답·게이트 기록 없는 보류 등)는 태그를 None으로 두고 이유를 남긴다.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from . import reader_gate

Tag = Literal["retrieval_miss", "table_parse_broken", "unsupported_trap", "threshold_too_strict"]

DIAGNOSE_SCHEMA_VERSION = "failure-diagnose-lite-v1"
PLAN_SCHEMA_VERSION = "failure-diagnose-lite-plan-v1"
RECEIPT_SCHEMA_VERSION = "failure-diagnose-lite-receipt-v1"

TAGS: tuple[Tag, ...] = ("retrieval_miss", "table_parse_broken", "unsupported_trap", "threshold_too_strict")
# 분류는 이 순서로 먼저 맞는 태그 하나만 고른다.
TAG_PRIORITY: tuple[Tag, ...] = ("unsupported_trap", "table_parse_broken", "retrieval_miss", "threshold_too_strict")
TAG_LABEL: dict[str, str] = {
    "retrieval_miss": "검색 누락",
    "table_parse_broken": "표 깨짐",
    "unsupported_trap": "근거 부족·함정",
    "threshold_too_strict": "문턱 과민",
}

ANSWER_STATUSES: tuple[str, ...] = ("answered", "abstained", "error")
TABLE_PARSE_STATUSES: tuple[str, ...] = ("ok", "damaged", "low_confidence")
_BLOCKING_PARSE: tuple[str, ...] = ("damaged", "low_confidence")

# runtime/nodes.py 기본값(RetrieveP.k, AnswerExtractiveP.evidence_k).
# 호출자가 현재 값을 주지 않을 때 프리셋의 기준으로만 쓴다.
_DEFAULT_TOP_K = 20
_DEFAULT_EVIDENCE_K = 5
# docs/P2_01B_READER_GATE.md §4에서 실측한 '한 단계 낮은 문턱'.
# 고른 정책 문턱(reader_gate.POLICIES)과의 비율만큼 완화한다.
_RELAXED_THRESHOLD: dict[str, float] = {"ko": 0.867, "en": 5.24}

_PRESET_TEXT: dict[str, tuple[str, str]] = {
    "retrieval_miss": (
        "top_k 상향",
        "검색 후보 수(retrieve.k)와 근거 수(answer.evidence_k)를 늘려 top-k 밖으로 밀린 기대 근거를 회수합니다.",
    ),
    "table_parse_broken": (
        "VL 복구 대상 지정",
        "표 구조가 깨졌거나 신뢰도가 낮은 문항의 case_id를 표 복구(VL) 대상으로 지정해 표를 다시 읽습니다.",
    ),
    "unsupported_trap": (
        "Reader Gate 활성화",
        "근거 없는 함정·무근거 질문에 답하지 않도록 독해 게이트(reader_gate.enabled)를 켭니다.",
    ),
    "threshold_too_strict": (
        "문턱 완화",
        "게이트가 닫혀 보류된 문항이 통과하도록 독해 게이트 문턱을 P2-01B 실측 한 단계 아래 값으로 낮춥니다.",
    ),
}


@dataclass(frozen=True)
class CaseObservation:
    """문항 하나의 관측값. 호출자가 평가 결과에서 옮겨 담는다(이 모듈은 DB·모델을 읽지 않는다).

    - gold_ids: 기대 근거 문서/청크 ID. retrieved_ids: top-k 후보의 근거 ID(순위대로, top_k에서 자른다).
    - answer_status: answered | abstained | error | None(검색만 평가·답변 미실행).
    - passed: 평가 통과 여부. 주어지면 실패 여부를 이 값으로 먼저 정한다. 없으면 answer_status와
      gold/top-k로 파생한다(답변 가능+보류, 답변 불가+답변, 검색만+gold 누락이 실패).
    - is_table/table_parse: 표 질문 여부와 표 구조 파싱 상태(ok | damaged | low_confidence | None).
    - gate_open/gate_score/gate_threshold: 독해 게이트 판정과 점수·문턱(있다면).
    """

    case_id: str
    question: str = ""
    answerable: bool = True
    gold_ids: Sequence[str] = ()
    retrieved_ids: Sequence[str] = ()
    top_k: int = 5
    answer_status: str | None = None
    passed: bool | None = None
    is_table: bool = False
    table_parse: str | None = None
    gate_open: bool | None = None
    gate_score: float | None = None
    gate_threshold: float | None = None

    def __post_init__(self) -> None:
        if not self.case_id:
            raise ValueError("case_id가 비어 있어요")
        if isinstance(self.top_k, bool) or not isinstance(self.top_k, int) or self.top_k < 1:
            raise ValueError("top_k는 1 이상의 정수여야 해요")
        if self.answer_status is not None and self.answer_status not in ANSWER_STATUSES:
            raise ValueError(f"알 수 없는 answer_status예요: {self.answer_status}")
        if self.table_parse is not None and self.table_parse not in TABLE_PARSE_STATUSES:
            raise ValueError(f"알 수 없는 table_parse 상태예요: {self.table_parse}")
        for name, value in (("gate_score", self.gate_score), ("gate_threshold", self.gate_threshold)):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name}는 유한한 수여야 해요")


@dataclass(frozen=True)
class CaseDiagnosis:
    """문항 하나의 분류 결과. failed=False면 tag는 None이다."""

    case_id: str
    failed: bool
    tag: Tag | None
    label: str | None
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "failed": self.failed,
            "tag": self.tag,
            "label": self.label,
            "reason": self.reason,
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True)
class RunSnapshot:
    """같은 질문셋으로 실행한 평가 한 번의 관측값 묶음."""

    run_id: str
    cases: Sequence[CaseObservation] = ()

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id가 비어 있어요")


# ---------------------------------------------------------------- 분류


def _unique(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _top_ids(case: CaseObservation) -> list[str]:
    return list(case.retrieved_ids)[: case.top_k]


def _gold_ranks(case: CaseObservation) -> dict[str, int]:
    """top-k 안에서 기대 근거가 처음 나온 1-기반 순위. top-k 밖이면 빠진다."""
    top = _top_ids(case)
    ranks: dict[str, int] = {}
    for rank, rid in enumerate(top, 1):
        if rid in case.gold_ids and rid not in ranks:
            ranks[rid] = rank
    return ranks


def _missing_gold(case: CaseObservation) -> list[str]:
    top = set(_top_ids(case))
    return [g for g in _unique(case.gold_ids) if g not in top]


def gate_blocked(case: CaseObservation) -> bool | None:
    """게이트가 답을 막았나. gate_open이 있으면 그 값을 쓰고, 없으면 reader_gate.decide와 같은 규칙
    (점수 >= 문턱이면 연다)으로 비교한다. 판단 근거가 없으면 None — 문턱 과민으로 단정하지 않는다."""
    if case.gate_open is not None:
        return not case.gate_open
    if case.gate_score is not None and case.gate_threshold is not None:
        return float(case.gate_score) < float(case.gate_threshold)
    return None


def _derived_failure(case: CaseObservation) -> bool:
    if case.answer_status == "error":
        return True
    if case.answer_status == "answered":
        return not case.answerable
    if case.answer_status == "abstained":
        return case.answerable
    # 검색만 평가(answer_status 없음): 답변 가능 문항에서 기대 근거가 top-k 밖이면 실패.
    return case.answerable and bool(case.gold_ids) and bool(_missing_gold(case))


def _untagged_reason(case: CaseObservation, missing: list[str], blocked: bool | None) -> str:
    if not case.answerable:
        return "답변 불가 문항이 보류 외의 결과로 실패했어요(4태그 밖)"
    if not case.gold_ids:
        return "기대 근거(gold)가 지정되지 않아 검색 누락을 판단할 수 없어요"
    if case.answer_status == "abstained":
        if blocked is False:
            return "기대 근거가 top-k 안에 있었고 게이트도 열려 있었는데 보류했어요(4태그 밖: 추출·생성 단계 확인 필요)"
        if blocked is None:
            return "기대 근거는 top-k 안에 있었지만 게이트 판정 기록이 없어 문턱 과민으로 단정하지 않았어요"
    if case.answer_status == "answered":
        return "답했지만 평가를 통과하지 못했어요(4태그 밖: 오답·인용 불일치 확인 필요)"
    if missing:
        return f"기대 근거 {len(missing)}개가 top-{case.top_k} 밖에 있지만 실행 오류·종료 상태가 기록되지 않았어요"
    return "검색은 기대 근거를 찾았지만 평가를 통과하지 못했다고 기록됐어요(4태그 밖)"


def classify_case(case: CaseObservation) -> CaseDiagnosis:
    """문항 하나를 4태그 중 하나로 결정론 분류한다. 실패가 아니면 failed=False, tag=None."""
    if case.answer_status == "error":
        return CaseDiagnosis(
            case.case_id,
            True,
            None,
            None,
            "실행 오류(answer_status=error)는 4태그 밖이에요",
            {"answer_status": "error"},
        )
    failed = (not case.passed) if case.passed is not None else _derived_failure(case)
    if not failed:
        return CaseDiagnosis(case.case_id, False, None, None, "실패 아님", {})

    gold = _unique(case.gold_ids)
    ranks = _gold_ranks(case)
    missing = _missing_gold(case)
    common: dict[str, Any] = {
        "answerable": case.answerable,
        "answer_status": case.answer_status,
        "top_k": case.top_k,
        "gold_count": len(gold),
        "gold_ranks": ranks,
        "missing_gold_ids": missing,
    }

    # 1. unsupported_trap — 답할 수 없는 질문인데 답을 시도(가장 먼저).
    if not case.answerable and case.answer_status == "answered":
        return CaseDiagnosis(
            case.case_id,
            True,
            "unsupported_trap",
            TAG_LABEL["unsupported_trap"],
            "답할 수 없는 질문(기대 근거 없음)인데 답을 시도했어요",
            common,
        )

    # 2. table_parse_broken — 표 질문이고 파싱이 손상·저신뢰이며 실패. 검색 누락보다 위(재파싱이 먼저).
    if case.answerable and case.is_table and case.table_parse in _BLOCKING_PARSE:
        return CaseDiagnosis(
            case.case_id,
            True,
            "table_parse_broken",
            TAG_LABEL["table_parse_broken"],
            f"표 질문인데 표 구조 파싱 상태가 '{case.table_parse}'예요",
            {**common, "is_table": True, "table_parse": case.table_parse},
        )

    # 3. retrieval_miss — 기대 근거가 top-k 안에 하나라도 없음.
    if case.answerable and gold and missing:
        return CaseDiagnosis(
            case.case_id,
            True,
            "retrieval_miss",
            TAG_LABEL["retrieval_miss"],
            f"기대 근거 {len(gold)}개 중 {len(missing)}개가 top-{case.top_k} 안에 없어요",
            common,
        )

    # 4. threshold_too_strict — 기대 근거는 모두 top-k에 있었는데 게이트가 막아 보류.
    blocked = gate_blocked(case)
    if case.answerable and gold and not missing and case.answer_status == "abstained" and blocked is True:
        if case.gate_score is not None and case.gate_threshold is not None:
            detail = f"점수 {float(case.gate_score):g} < 문턱 {float(case.gate_threshold):g}"
        else:
            detail = "게이트 판정 닫힘"
        return CaseDiagnosis(
            case.case_id,
            True,
            "threshold_too_strict",
            TAG_LABEL["threshold_too_strict"],
            f"기대 근거가 top-{case.top_k} 안에 있었지만 독해 게이트가 막아 보류했어요({detail})",
            {
                **common,
                "gate_open": case.gate_open,
                "gate_score": case.gate_score,
                "gate_threshold": case.gate_threshold,
            },
        )

    return CaseDiagnosis(case.case_id, True, None, None, _untagged_reason(case, missing, blocked), common)


def classify_cases(cases: Sequence[CaseObservation]) -> list[CaseDiagnosis]:
    """문항 순서를 그대로 지켜 각 문항을 분류한다."""
    return [classify_case(case) for case in cases]


def tag_counts(diagnoses: Sequence[CaseDiagnosis]) -> dict[str, int]:
    """4태그별 건수. 실패가 없는 태그도 0으로 함께 돌려준다."""
    counts: dict[str, int] = {tag: 0 for tag in TAGS}
    for diagnosis in diagnoses:
        if diagnosis.tag is not None:
            counts[diagnosis.tag] += 1
    return counts


# ---------------------------------------------------------------- 원클릭 프리셋(파라미터 diff)


def _lookup(params: Mapping[str, Any] | None, path: str) -> tuple[Any, bool]:
    if not params:
        return None, False
    if path in params:
        return params[path], True
    node: Any = params
    for part in path.split("."):
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        else:
            return None, False
    return node, True


def _current(params: Mapping[str, Any] | None, path: str) -> tuple[Any, bool]:
    """현재 파라미터 값과 '값을 알 수 있는지'. None은 미상으로 본다."""
    value, known = _lookup(params, path)
    if not known or value is None:
        return None, False
    return value, True


def _current_positive_int(params: Mapping[str, Any] | None, path: str, default: int) -> int:
    value, known = _current(params, path)
    if not known:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{path}는 1 이상의 정수가 되어야 해요: {value!r}")
    return value


def _number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{path}는 유한한 수여야 해요: {value!r}")
    return float(value)


def _grow(value: int, min_step: int) -> int:
    return max(value * 2, value + min_step)


def _change(params: Mapping[str, Any] | None, path: str, to: Any) -> dict[str, Any]:
    current, known = _current(params, path)
    return {"path": path, "from": current if known else None, "from_known": known, "to": to}


def _language(params: Mapping[str, Any] | None) -> str:
    value, known = _current(params, "reader_gate.language")
    if not known:
        return "ko"
    if not isinstance(value, str) or not value.strip():
        raise ValueError("reader_gate.language는 비어 있지 않은 문자열이어야 해요")
    return value.strip().lower()


def preset_for(
    tag: str,
    *,
    current_params: Mapping[str, Any] | None = None,
    target_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """태그 하나의 원클릭 수정 프리셋(1줄 설명 + 적용할 파라미터 diff).

    current_params는 점 표기 경로의 현재 파라미터 값(예: {"retrieve.k": 20}) 또는 같은 모양의 중첩 dict다.
    현재 값을 모르는 항목은 from=None, from_known=False로 두고, to만 제안한다(현재 값 추측 금지).
    """
    if tag not in TAGS:
        raise ValueError(f"알 수 없는 실패 태그예요: {tag}")

    changes: list[dict[str, Any]]
    if tag == "retrieval_miss":
        top_k = _current_positive_int(current_params, "retrieve.k", _DEFAULT_TOP_K)
        evidence_k = _current_positive_int(current_params, "answer.evidence_k", _DEFAULT_EVIDENCE_K)
        changes = [
            _change(current_params, "retrieve.k", _grow(top_k, 10)),
            _change(current_params, "answer.evidence_k", _grow(evidence_k, 5)),
        ]
    elif tag == "table_parse_broken":
        targets = sorted(dict.fromkeys(str(case_id) for case_id in target_ids if case_id))
        if not targets:
            raise ValueError("table_parse_broken 프리셋은 복구 대상(case_id)이 하나 이상 필요해요")
        changes = [
            _change(current_params, "table_recovery.enabled", True),
            _change(current_params, "table_recovery.targets", targets),
        ]
    elif tag == "unsupported_trap":
        changes = [_change(current_params, "reader_gate.enabled", True)]
    else:  # threshold_too_strict
        language = _language(current_params)
        try:
            policy_threshold = reader_gate.policy_for(language).threshold
        except ValueError as exc:
            raise ValueError(f"독해 게이트를 재지 않은 언어라 문턱 프리셋을 만들 수 없어요: {language}") from exc
        relaxed = _RELAXED_THRESHOLD.get(language)
        if relaxed is None:
            raise ValueError(f"실측한 완화 문턱이 없는 언어예요: {language}")
        current_threshold, threshold_known = _current(current_params, "reader_gate.threshold")
        base = _number(current_threshold, "reader_gate.threshold") if threshold_known else policy_threshold
        if base <= 0:
            raise ValueError("reader_gate.threshold는 0보다 커야 해요")
        to = round(base * relaxed / policy_threshold, 3)
        changes = [
            {
                "path": "reader_gate.threshold",
                "from": base if threshold_known else None,
                "from_known": threshold_known,
                "to": to,
            }
        ]

    label, description = _PRESET_TEXT[tag]
    return {
        "id": f"failure_fix_{tag}",
        "tag": tag,
        "label": label,
        "description": description,
        "changes": changes,
    }


def build_fix_plan(
    diagnoses: Sequence[CaseDiagnosis],
    *,
    current_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """분류 결과에서 실패가 있는 태그만 TAG_PRIORITY 순으로 꺼내 원클릭 프리셋을 붙인다."""
    groups: dict[str, list[str]] = {tag: [] for tag in TAGS}
    untagged = 0
    failed = 0
    for diagnosis in diagnoses:
        if diagnosis.tag is not None:
            groups[diagnosis.tag].append(diagnosis.case_id)
            failed += 1
        elif diagnosis.failed:
            untagged += 1
            failed += 1
    items: list[dict[str, Any]] = []
    for tag in TAG_PRIORITY:
        case_ids = groups[tag]
        if not case_ids:
            continue
        items.append(
            {
                "tag": tag,
                "label": TAG_LABEL[tag],
                "count": len(case_ids),
                "case_ids": list(case_ids),
                "preset": preset_for(tag, current_params=current_params, target_ids=case_ids),
            }
        )
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "failed": failed,
        "untagged_failures": untagged,
        "items": items,
    }


def diagnose_run(
    run_id: str,
    cases: Sequence[CaseObservation],
    *,
    current_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """실행 한 번의 진단 묶음: 문항별 분류 + 4태그 건수 + 원클릭 수정 계획."""
    diagnoses = classify_cases(cases)
    failed = sum(1 for diagnosis in diagnoses if diagnosis.failed)
    plan = build_fix_plan(diagnoses, current_params=current_params)
    return {
        "schema_version": DIAGNOSE_SCHEMA_VERSION,
        "run_id": run_id,
        "total": len(diagnoses),
        "passed": len(diagnoses) - failed,
        "failed": failed,
        "counts": tag_counts(diagnoses),
        "untagged_failures": plan["untagged_failures"],
        "cases": [diagnosis.to_dict() for diagnosis in diagnoses],
        "fix_plan": plan["items"],
    }


# ---------------------------------------------------------------- Before / After 영수증


def _index_cases(cases: Sequence[CaseObservation], run_id: str) -> dict[str, CaseObservation]:
    out: dict[str, CaseObservation] = {}
    for case in cases:
        if case.case_id in out:
            raise ValueError(f"{run_id} 실행에 같은 case_id가 두 번 있어요: {case.case_id}")
        out[case.case_id] = case
    return out


def compare_runs(before: RunSnapshot, after: RunSnapshot) -> dict[str, Any]:
    """프리셋 적용 전후의 같은 질문셋 재실행 결과를 비교해 Before/After 영수증을 만든다.

    - 같은 질문셋이 아니면(case_id 집합이 다르면) ValueError.
    - improved: 이전 실패 → 이후 통과. regressed: 이전 통과 → 이후 실패. unchanged: 나머지.
    - net_delta = improved - regressed (= 이전 실패 수 - 이후 실패 수, 양수면 실패 감소).
    - 태그별 before/after/delta와 전이(resolved·stayed·moved_out·moved_in·new)를 함께 돌려준다.
    """
    before_map = _index_cases(before.cases, before.run_id)
    after_map = _index_cases(after.cases, after.run_id)
    if set(before_map) != set(after_map):
        only_before = sorted(set(before_map) - set(after_map))
        only_after = sorted(set(after_map) - set(before_map))
        raise ValueError(
            "같은 질문셋이 아니어서 비교할 수 없어요"
            f"(이전에만 {len(only_before)}건 {only_before[:3]}, 이후에만 {len(only_after)}건 {only_after[:3]})"
        )

    ids = list(before_map)
    before_diag = {cid: classify_case(before_map[cid]) for cid in ids}
    after_diag = {cid: classify_case(after_map[cid]) for cid in ids}

    improved_ids = [cid for cid in ids if before_diag[cid].failed and not after_diag[cid].failed]
    regressed_ids = [cid for cid in ids if not before_diag[cid].failed and after_diag[cid].failed]
    unchanged_ids = [cid for cid in ids if before_diag[cid].failed == after_diag[cid].failed]

    before_failed = sum(1 for d in before_diag.values() if d.failed)
    after_failed = sum(1 for d in after_diag.values() if d.failed)

    tags: dict[str, dict[str, Any]] = {}
    for tag in TAGS:
        before_ids = [cid for cid in ids if before_diag[cid].tag == tag]
        after_ids = [cid for cid in ids if after_diag[cid].tag == tag]
        tags[tag] = {
            "label": TAG_LABEL[tag],
            "before": len(before_ids),
            "after": len(after_ids),
            "delta": len(after_ids) - len(before_ids),
            "resolved": sum(1 for cid in before_ids if not after_diag[cid].failed),
            "stayed": sum(1 for cid in before_ids if after_diag[cid].tag == tag),
            "moved_out": sum(1 for cid in before_ids if after_diag[cid].failed and after_diag[cid].tag != tag),
            "moved_in": sum(1 for cid in after_ids if before_diag[cid].failed and before_diag[cid].tag != tag),
            "new": sum(1 for cid in after_ids if not before_diag[cid].failed),
        }

    untagged_before = sum(1 for d in before_diag.values() if d.failed and d.tag is None)
    untagged_after = sum(1 for d in after_diag.values() if d.failed and d.tag is None)

    improved = len(improved_ids)
    regressed = len(regressed_ids)
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "same_question_set": True,
        "total": len(ids),
        "before_run": before.run_id,
        "after_run": after.run_id,
        "improved": improved,
        "regressed": regressed,
        "unchanged": len(unchanged_ids),
        "net_delta": improved - regressed,
        "improved_case_ids": improved_ids,
        "regressed_case_ids": regressed_ids,
        "before": {"run_id": before.run_id, "passed": len(ids) - before_failed, "failed": before_failed},
        "after": {"run_id": after.run_id, "passed": len(ids) - after_failed, "failed": after_failed},
        "tags": tags,
        "untagged_failures": {
            "before": untagged_before,
            "after": untagged_after,
            "delta": untagged_after - untagged_before,
        },
    }
