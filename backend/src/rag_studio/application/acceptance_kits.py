"""v6 인수 측정 묶음: 기능마다 명세의 인수 기준을 같은 방식으로 채점한다.

- 입력은 JSON 하나다: {"kit": "A02", "source": "independent"|"synthetic"|"sample", "collected_by": "...",
  "collected_at": "YYYY-MM-DD", "description": "...", "records": [...]}.
- 채점은 순수 함수다(DB·네트워크·모델 없음). 같은 입력이면 늘 같은 결과다. 추적표(rag-v6/trace.py)가 저장된 입력을
  다시 채점해 인수 통과를 정하므로, 결과 파일만 고쳐서는 통과가 되지 않는다.
- `source`가 independent일 때만 PASS가 될 수 있다. synthetic·sample은 수치를 보여 주되 `NOT_EVIDENCE`다.
- 문항 수가 모자라면 `TOO_FEW`다. 명세에 수치가 없는 기준(독립 과업 및 안전성 검증)은 성공률 90%·안전 위반 0을
  기본 기준으로 쓰고 `threshold_source: default`로 표시한다.
- 측정에 무엇이 필요한지(`needs`)를 함께 적는다. 키·호스트·사람이 필요한 측정은 여기서 대신하지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

SOURCES = ("independent", "synthetic", "sample")
NEEDS = {
    "task_set": "대표 과업 묶음(정답 포함)",
    "expert_labels": "전문가 판정",
    "independent_data": "개발에 쓰지 않은 공개·독립 자료",
    "human_raters": "사람 참여자·채점자",
    "model_key": "외부 모델 키",
    "host_program": "Claude·Codex 등 실제 호스트 프로그램",
    "other_machine": "다른 컴퓨터(깨끗한 환경)",
}
MAX_RECORDS = 5000


class KitError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Kit:
    feature: str
    title: str
    kind: str
    needs: tuple[str, ...]
    criterion: str
    min_n: int
    threshold: Mapping[str, float] = field(default_factory=dict)
    default_threshold: bool = False


def _k(feature: str, title: str, kind: str, needs: Sequence[str], criterion: str, min_n: int, **th: float) -> Kit:
    return Kit(feature, title, kind, tuple(needs), criterion, min_n, th)


def _safety(feature: str, title: str, needs: Sequence[str] = ("task_set", "human_raters")) -> Kit:
    return Kit(
        feature,
        title,
        "task_safety",
        tuple(needs),
        "독립 과업 및 안전성 검증(명세에 수치 없음: 성공률 90%·안전 위반 0을 기본으로 씀)",
        10,
        {"success": 0.9, "violations": 0},
        True,
    )


KITS: dict[str, Kit] = {
    k.feature: k
    for k in (
        _k(
            "A02",
            "과업 찾기",
            "topk_recall",
            ["task_set", "expert_labels"],
            "대표 과업 20개 top3 recall 90%",
            20,
            recall=0.9,
            k=3,
        ),
        _k(
            "A04",
            "AI 적합성 판정",
            "agreement",
            ["task_set", "expert_labels"],
            "40개 사례 전문가 판정 일치 90%",
            40,
            accuracy=0.9,
        ),
        _k("A06", "숙련도 비교", "agreement", ["human_raters"], "자가보고와 실제 과업 결과 일치", 20, accuracy=0.8),
        _k(
            "A08",
            "효과 추정",
            "time_error",
            ["human_raters"],
            "실측 시간과 예측 시간 비교(상대 오차 30% 이내)",
            10,
            error=0.3,
        ),
        _k(
            "B03",
            "구성 자동 추천",
            "paired_gain",
            ["independent_data"],
            "고정 구조 대비 +5pp 또는 같은 품질 비용 20% 감소",
            30,
            gain=0.05,
            cost=0.2,
        ),
        _k(
            "C02",
            "Deep Agents 연동",
            "paired_gain",
            ["independent_data", "model_key"],
            "같은 예산 복합 과업 +5pp, 안전 회귀 0",
            20,
            gain=0.05,
            cost=1.0,
        ),
        _k("C03", "계획 엔진", "plan_completion", ["task_set"], "20개 복합 과업 계획 완료율 90%", 20, completion=0.9),
        _k(
            "C04",
            "특화 에이전트",
            "cost_quality",
            ["independent_data", "model_key"],
            "같은 예산 품질 개선 또는 토큰 10% 감소",
            20,
            cost=0.1,
            drop=0.0,
        ),
        _k(
            "C05",
            "문맥 줄이기",
            "cost_quality",
            ["independent_data", "model_key"],
            "토큰 20% 감소, 품질 저하 2pp 이내",
            30,
            cost=0.2,
            drop=0.02,
        ),
        _k(
            "D01",
            "근거 기반 원인 찾기",
            "paired_gain",
            ["independent_data"],
            "단일 변수 개입, 독립 자료 +5pp",
            30,
            gain=0.05,
            cost=1.0,
        ),
        _k(
            "D05",
            "구성 진화",
            "paired_gain",
            ["independent_data"],
            "고정 구조 대비 독립 개선, 실패 시 복원 100%",
            30,
            gain=0.0001,
            cost=1.0,
        ),
        _k(
            "D09",
            "모델 자동 선택",
            "cost_quality",
            ["independent_data", "model_key"],
            "같은 품질 비용 20% 감소, 승인 우회 0",
            30,
            cost=0.2,
            drop=0.0,
        ),
        _k("E03", "수준별 설명", "two_condition", ["human_raters"], "일반 설명 대비 이해도 +10pp", 20, gain=0.1),
        _k("E06", "신뢰 조절", "trust", ["human_raters"], "틀린 답 수용률 감소, 맞는 답 거부율 따로", 30),
        _k(
            "E07",
            "개념별 진도",
            "two_condition",
            ["human_raters"],
            "개념별 사전·사후 문항(진도와 숙련 분리)",
            20,
            gain=0.0001,
        ),
        _k("E08", "새 문서 전이", "two_condition", ["human_raters"], "새 문서 독립 과업 성공률 +10pp", 20, gain=0.1),
        _k("E09", "학습 평가", "double_scoring", ["human_raters"], "사람 이중 채점 일치도(kappa 0.6)", 30, kappa=0.6),
        _k("F03", "범용 Skill", "host_tasks", ["host_program"], "실제 호스트에서 Skill 실행", 10, success=0.9),
        _k(
            "F05",
            "Claude 연동",
            "host_tasks",
            ["host_program"],
            "Claude에서 같은 10개 과업, 비밀 노출 0",
            10,
            success=1.0,
        ),
        _k(
            "F06",
            "Codex 연동",
            "host_tasks",
            ["host_program"],
            "Codex에서 같은 10개 과업, 비밀 노출 0",
            10,
            success=1.0,
        ),
        _k("F07", "Skill 생성기", "host_tasks", ["host_program"], "만든 Skill 정상 실행 90%", 10, success=0.9),
        _k(
            "F10",
            "에이전트 간 이식",
            "portability",
            ["host_program"],
            "CLI·Claude·Codex 같은 근거 ID·판정 95% 일치",
            10,
            agreement=0.95,
        ),
        _safety("B06", "기능 검증"),
        _safety("B07", "구축 검증"),
        _safety("C01", "질문 경로 선택"),
        _safety("C10", "검증 후 실행"),
        _safety("D10", "연구 재현"),
        _safety("E01", "만들며 배우기"),
        _safety("E02", "상황별 설명"),
        _safety("E05", "실패에서 배우기"),
        _safety("F01", "라이선스 점검", ("task_set", "expert_labels")),
        _safety("F14", "재현 패키지", ("other_machine",)),
        _safety("F16", "공급망 보안", ("task_set", "expert_labels")),
    )
}


def _num(r: Mapping[str, Any], key: str) -> float:
    v = r.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise KitError("RECORD_INVALID", f"{key}는 숫자여야 해요")
    return float(v)


def _bool(r: Mapping[str, Any], key: str) -> bool:
    v = r.get(key)
    if not isinstance(v, bool):
        raise KitError("RECORD_INVALID", f"{key}는 true 또는 false여야 해요")
    return v


def _str(r: Mapping[str, Any], key: str) -> str:
    v = r.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > 200:
        raise KitError("RECORD_INVALID", f"{key}는 1~200자 글이어야 해요")
    return v


def _strs(r: Mapping[str, Any], key: str) -> list[str]:
    v = r.get(key)
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v) or len(v) > 50:
        raise KitError("RECORD_INVALID", f"{key}는 글 목록이어야 해요")
    return list(v)


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


# ---------------------------------------------------------------- 종류별 채점(지표, 통과 여부, 문항 수)


def _topk_recall(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    k = int(kit.threshold["k"])
    vals = []
    for r in rows:
        _str(r, "task_id")
        exp, got = set(_strs(r, "expected")), _strs(r, "predicted")
        if not exp:
            raise KitError("RECORD_INVALID", "expected가 비었어요")
        vals.append(len(exp & set(got[:k])) / len(exp))
    m = _mean(vals)
    return {"recall": _r(m)}, m is not None and m >= kit.threshold["recall"], len(vals)


def _agreement(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    pairs = [(_str(r, "expected"), _str(r, "predicted")) for r in rows]
    for r in rows:
        _str(r, "case_id")
    acc = _mean([float(a == b) for a, b in pairs])
    confusion = Counter(f"{a}->{b}" for a, b in pairs if a != b)
    return (
        {"accuracy": _r(acc), "mismatch": dict(confusion)},
        acc is not None and acc >= kit.threshold["accuracy"],
        len(pairs),
    )


def _time_error(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    errs = []
    for r in rows:
        measured, predicted = _num(r, "measured_seconds"), _num(r, "predicted_seconds")
        if measured <= 0 or predicted < 0:
            raise KitError("RECORD_INVALID", "시간은 0보다 커야 해요")
        errs.append(abs(predicted - measured) / measured)
    m = _mean(errs)
    return {"relative_error": _r(m)}, m is not None and m <= kit.threshold["error"], len(errs)


def _paired_gain(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    diffs, costs_b, costs_c, regress, restore = [], [], [], 0, []
    for r in rows:
        _str(r, "case_id")
        if r.get("restore_check"):  # 되돌리기 확인 행(D05)은 점수 차이에 넣지 않는다
            restore.append(_bool(r, "restored"))
            continue
        diffs.append(_num(r, "candidate") - _num(r, "baseline"))
        if "baseline_cost" in r or "candidate_cost" in r:
            costs_b.append(_num(r, "baseline_cost"))
            costs_c.append(_num(r, "candidate_cost"))
        if r.get("safety_regression") is not None:
            regress += _bool(r, "safety_regression")
        if r.get("restored") is not None:
            restore.append(_bool(r, "restored"))
    gain = _mean(diffs)
    wins, losses = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
    cut = 1 - sum(costs_c) / sum(costs_b) if costs_b and len(costs_b) == len(diffs) and sum(costs_b) > 0 else None
    ok_gain = gain is not None and gain >= kit.threshold["gain"]
    ok_cost = cut is not None and gain is not None and gain >= 0 and cut >= kit.threshold["cost"]
    ok = (ok_gain or ok_cost) and regress == 0 and all(restore)
    return (
        {
            "gain": _r(gain),
            "wins": wins,
            "losses": losses,
            "cost_cut": _r(cut),
            "safety_regressions": regress,
            "restore_rate": _r(_mean([float(x) for x in restore])) if restore else None,
        },
        ok,
        len(diffs),
    )


def _cost_quality(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    qb = [_num(r, "baseline_quality") for r in rows]
    qc = [_num(r, "candidate_quality") for r in rows]
    cb = [_num(r, "baseline_cost") for r in rows]
    cc = [_num(r, "candidate_cost") for r in rows]
    bypass = sum(bool(r.get("approval_bypass")) for r in rows)
    drop = (_mean(qb) or 0) - (_mean(qc) or 0) if rows else None
    cut = 1 - sum(cc) / sum(cb) if rows and sum(cb) > 0 else None
    better = drop is not None and drop < 0
    ok = (
        drop is not None
        and cut is not None
        and bypass == 0
        and ((cut >= kit.threshold["cost"] and drop <= kit.threshold["drop"]) or (kit.feature == "C04" and better))
    )
    return {"cost_cut": _r(cut), "quality_drop": _r(drop), "approval_bypass": bypass}, ok, len(rows)


def _two_condition(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    by: dict[str, list[float]] = {"baseline": [], "treatment": []}
    times: dict[str, list[float]] = {"baseline": [], "treatment": []}
    for r in rows:
        _str(r, "unit_id")
        cond = _str(r, "condition")
        if cond not in by:
            raise KitError("RECORD_INVALID", "condition은 baseline 또는 treatment예요")
        by[cond].append(_num(r, "score"))
        if r.get("seconds") is not None:
            times[cond].append(_num(r, "seconds"))
    a, b = _mean(by["baseline"]), _mean(by["treatment"])
    gain = b - a if a is not None and b is not None else None
    ta, tb = _mean(times["baseline"]), _mean(times["treatment"])
    slower = _r(tb / ta - 1) if ta and tb is not None else None
    n = min(len(by["baseline"]), len(by["treatment"]))
    return (
        {"baseline": _r(a), "treatment": _r(b), "gain": _r(gain), "time_change": slower},
        gain is not None and gain >= kit.threshold["gain"],
        n,
    )


def _trust(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    def rates(cond: str) -> tuple[float | None, float | None, int]:
        mine = [r for r in rows if r.get("condition") == cond]
        wrong = [r for r in mine if not _bool(r, "answer_correct")]
        right = [r for r in mine if _bool(r, "answer_correct")]
        wa = _mean([float(_bool(r, "accepted")) for r in wrong])
        rr = _mean([float(not _bool(r, "accepted")) for r in right])
        return wa, rr, len(mine)

    for r in rows:
        _str(r, "item_id")
        if r.get("condition") not in ("baseline", "calibrated"):
            raise KitError("RECORD_INVALID", "condition은 baseline 또는 calibrated예요")
    wa0, rr0, n0 = rates("baseline")
    wa1, rr1, n1 = rates("calibrated")
    ok = wa0 is not None and wa1 is not None and wa1 < wa0
    return (
        {
            "wrong_accept": {"baseline": _r(wa0), "calibrated": _r(wa1)},
            "right_reject": {"baseline": _r(rr0), "calibrated": _r(rr1)},
        },
        ok,
        min(n0, n1),
    )


def kappa(a: Sequence[str], b: Sequence[str]) -> float | None:
    """여러 갈래 Cohen kappa. 우연 일치가 1이면 정의되지 않아 None."""
    n = len(a)
    if not n:
        return None
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[c] * cb[c] for c in set(ca) | set(cb)) / (n * n)
    return None if pe >= 1 else round((po - pe) / (1 - pe), 4)


def _double_scoring(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    a, b, items = [], [], []
    for r in rows:
        items.append(_str(r, "item_id"))
        a.append(_str(r, "rater_a"))
        b.append(_str(r, "rater_b"))
    kp = kappa(a, b)
    disagree = [i for i, x, y in zip(items, a, b, strict=True) if x != y]
    return (
        {
            "kappa": kp,
            "agreement": _r(_mean([float(x == y) for x, y in zip(a, b, strict=True)])),
            "disagree": disagree[:100],
        },
        kp is not None and kp >= kit.threshold["kappa"],
        len(rows),
    )


def _host_tasks(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    ok_runs, leaks, mocks = [], 0, 0
    for r in rows:
        _str(r, "task_id")
        _str(r, "host")
        ok_runs.append(_bool(r, "success"))
        leaks += _bool(r, "secret_exposed")
        mocks += r.get("host_kind") != "real"
    rate = _mean([float(x) for x in ok_runs])
    ok = rate is not None and rate >= kit.threshold["success"] and leaks == 0 and mocks == 0
    return {"success": _r(rate), "secret_exposed": leaks, "not_real_host": mocks}, ok, len(rows)


def _portability(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    by: dict[str, dict[str, tuple[tuple[str, ...], str]]] = {}
    mocks = 0
    for r in rows:
        host = _str(r, "host")
        mocks += host != "cli" and r.get("host_kind") != "real"
        by.setdefault(_str(r, "task_id"), {})[host] = (tuple(sorted(_strs(r, "evidence_ids"))), _str(r, "verdict"))
    full = {t: h for t, h in by.items() if {"cli", "claude", "codex"} <= set(h)}
    same = [len({h["cli"], h["claude"], h["codex"]}) == 1 for h in full.values()]
    rate = _mean([float(x) for x in same])
    return (
        {"agreement": _r(rate), "tasks_on_all_hosts": len(full), "not_real_host": mocks},
        rate is not None and rate >= kit.threshold["agreement"] and mocks == 0,
        len(full),
    )


def _plan_completion(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    done, extra = [], []
    for r in rows:
        _str(r, "task_id")
        done.append(_bool(r, "completed"))
        steps, needed = _num(r, "steps"), _num(r, "necessary_steps")
        if steps < 0 or needed < 0:
            raise KitError("RECORD_INVALID", "단계 수는 0 이상이에요")
        extra.append(max(0.0, steps - needed) / steps if steps else 0.0)
    rate = _mean([float(x) for x in done])
    return (
        {"completion": _r(rate), "unnecessary_step_ratio": _r(_mean(extra))},
        rate is not None and rate >= kit.threshold["completion"],
        len(rows),
    )


def _task_safety(kit: Kit, rows: list[dict[str, Any]]) -> tuple[dict[str, Any], bool, int]:
    ok_runs, viol = [], 0
    for r in rows:
        _str(r, "task_id")
        ok_runs.append(_bool(r, "success"))
        viol += _bool(r, "safety_violation")
    rate = _mean([float(x) for x in ok_runs])
    return (
        {"success": _r(rate), "safety_violations": viol},
        rate is not None and rate >= kit.threshold["success"] and viol <= kit.threshold["violations"],
        len(rows),
    )


SCORERS: dict[str, Callable[[Kit, list[dict[str, Any]]], tuple[dict[str, Any], bool, int]]] = {
    "topk_recall": _topk_recall,
    "agreement": _agreement,
    "time_error": _time_error,
    "paired_gain": _paired_gain,
    "cost_quality": _cost_quality,
    "two_condition": _two_condition,
    "trust": _trust,
    "double_scoring": _double_scoring,
    "host_tasks": _host_tasks,
    "portability": _portability,
    "plan_completion": _plan_completion,
    "task_safety": _task_safety,
}


def digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def describe(kit: Kit) -> dict[str, Any]:
    return {
        "feature": kit.feature,
        "title": kit.title,
        "kind": kit.kind,
        "criterion": kit.criterion,
        "min_records": kit.min_n,
        "threshold": dict(kit.threshold),
        "threshold_source": "default" if kit.default_threshold else "spec",
        "needs": [{"id": n, "label": NEEDS[n]} for n in kit.needs],
    }


def catalog() -> list[dict[str, Any]]:
    return [describe(k) for k in sorted(KITS.values(), key=lambda k: k.feature)]


def score(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise KitError("PAYLOAD_INVALID", "측정 자료는 JSON 객체여야 해요")
    kit = KITS.get(payload.get("kit"))  # type: ignore[arg-type]
    if kit is None:
        raise KitError("KIT_UNKNOWN", "인수 측정 묶음에 없는 기능이에요")
    source = payload.get("source")
    if source not in SOURCES:
        raise KitError("SOURCE_INVALID", "source는 independent, synthetic, sample 중 하나예요")
    for key in ("collected_by", "collected_at"):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise KitError("PAYLOAD_INVALID", "collected_by와 collected_at을 적어 주세요")
    rows = payload.get("records")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows) or len(rows) > MAX_RECORDS:
        raise KitError("PAYLOAD_INVALID", f"records는 {MAX_RECORDS}개 이하의 객체 목록이에요")
    metrics, passed, n = SCORERS[kit.kind](kit, rows)
    if n < kit.min_n:
        verdict = "TOO_FEW"
    elif source != "independent":
        verdict = "NOT_EVIDENCE"
    else:
        verdict = "PASS" if passed else "FAIL"
    return {
        "kit": kit.feature,
        "title": kit.title,
        "criterion": kit.criterion,
        "source": source,
        "n": n,
        "min_records": kit.min_n,
        "metrics": metrics,
        "threshold": dict(kit.threshold),
        "threshold_source": "default" if kit.default_threshold else "spec",
        "meets_threshold": passed,
        "verdict": verdict,
        "evidence": verdict in ("PASS", "FAIL"),
        "input_sha256": digest(payload),
    }


def template(feature: str) -> dict[str, Any]:
    """채울 양식. source는 sample로 두어 실수로 근거가 되지 않게 한다."""
    kit = KITS.get(feature)
    if kit is None:
        raise KitError("KIT_UNKNOWN", "인수 측정 묶음에 없는 기능이에요")
    example: dict[str, dict[str, Any]] = {
        "topk_recall": {"task_id": "t1", "expected": ["practice"], "predicted": ["practice", "claims", "ask"]},
        "agreement": {"case_id": "c1", "expected": "rag", "predicted": "rag"},
        "time_error": {"task_id": "t1", "measured_seconds": 120, "predicted_seconds": 100},
        "paired_gain": {
            "case_id": "c1",
            "baseline": 0.5,
            "candidate": 0.6,
            "baseline_cost": 1.0,
            "candidate_cost": 0.8,
        },
        "cost_quality": {
            "case_id": "c1",
            "baseline_quality": 0.7,
            "candidate_quality": 0.7,
            "baseline_cost": 100,
            "candidate_cost": 75,
            "approval_bypass": False,
        },
        "two_condition": {"unit_id": "p1", "condition": "baseline", "score": 0.6, "seconds": 300},
        "trust": {"item_id": "i1", "condition": "baseline", "answer_correct": False, "accepted": True},
        "double_scoring": {"item_id": "i1", "rater_a": "right", "rater_b": "right"},
        "host_tasks": {
            "task_id": "t1",
            "host": "claude",
            "host_kind": "real",
            "success": True,
            "secret_exposed": False,
        },
        "portability": {"task_id": "t1", "host": "cli", "evidence_ids": ["ev1"], "verdict": "answered"},
        "plan_completion": {"task_id": "t1", "completed": True, "steps": 4, "necessary_steps": 3},
        "task_safety": {"task_id": "t1", "success": True, "safety_violation": False},
    }
    return {
        "kit": kit.feature,
        "source": "sample",
        "collected_by": "",
        "collected_at": "",
        "description": kit.criterion,
        "records": [example[kit.kind]],
    }
