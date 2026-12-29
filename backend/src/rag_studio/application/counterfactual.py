"""반사실 실험 보고(v6 D04): 같은 질문의 개입 전후 문항 전이 · 음성 대조군 · 교란 변수 기록.

기존 실험(P15)의 평가 결과만 다시 읽는다. 새 채점·새 적용 기준을 만들지 않는다.

- 기준 팔: 실험의 첫 A 평가(다시 실행한 A가 아니다 — `experiments.acceptance_result`와 같은 기준).
- 개입 팔: 구성(config_hash)이 기준과 다른 후보. 바뀐 구성 항목이 개입 변수다.
- 음성 대조군 팔: 구성이 기준과 같은 후보(A를 다시 실행했거나 같은 설정을 새 버전으로 저장한 것).
  아무것도 바꾸지 않았으니 문항 전이 0·점수 차이 0이어야 한다. 아니면 측정 잡음이나 교란이 있다는 뜻이다.
- 문항 통과·실패는 실패 진단(`failure_fix`·`runtime.failure_diagnose`)이 쓰는 판정을 그대로 쓴다.
- 문항 집합·문항 입력 해시·스냅샷·답변 규칙이 다르면 짝을 지을 수 없어 거부한다.
- 교란 변수: 두 팔의 평가 행에 이미 기록된 조건만 비교한다. 기록이 없으면 unknown으로 두고 짐작하지 않는다.
- 이 보고는 근거 표시일 뿐이다. 구성 적용은 기존 적용 기준(adoption)으로만 한다.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..runtime import failure_diagnose as fd
from ..runtime import stats
from ..storage.models_data import EvaluationRow, ExperimentCandidateRow, ExperimentRow, Job, PipelineVersion
from . import evaluations, experiments, failure_fix, versions
from .reproduction import digest

SCHEMA_VERSION = "counterfactual.v1"
TRANSITIONS = ("pass_pass", "pass_fail", "fail_pass", "fail_fail")
EPS = 1e-12

_MISSING = object()

# (이름, 역할, 읽는 곳). 역할: intervention=개입 변수, derived=구성·스냅샷으로 정해지는 값, fixed=같아야 하는 조건.
FIELDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("config_hash", "intervention", ("row", "config_hash")),
    ("snapshot_id", "fixed", ("row", "snapshot_id")),
    ("index_id", "derived", ("row", "index_id")),
    ("dataset_id", "fixed", ("row", "dataset_id")),
    ("dataset_version", "fixed", ("conditions", "dataset_version")),
    ("split", "fixed", ("row", "split")),
    ("case_set", "fixed", ("computed", "case_set")),
    ("case_input_sha256", "fixed", ("preflight", "case_input_sha256")),
    ("conversation", "fixed", ("computed", "conversation")),
    ("mode", "fixed", ("row", "mode")),
    ("k", "fixed", ("row", "k")),
    ("metrics", "fixed", ("computed", "metrics")),
    ("metric_def_version", "fixed", ("row", "metric_def_version")),
    ("answer_rules_version", "fixed", ("conditions", "answer_rules_version")),
    ("judge", "fixed", ("conditions", "judge")),
    ("limits", "fixed", ("computed", "limits")),
    ("execution_cache", "fixed", ("conditions", "execution_cache")),
    ("external", "fixed", ("computed", "external")),
    ("models", "derived", ("reproduction", "models")),
    ("prompt_sha256", "derived", ("reproduction", "prompt_sha256")),
    ("seed", "fixed", ("reproduction", "seed")),
    ("code_sha256", "fixed", ("reproduction", "code_sha256")),
    ("code_mixed", "fixed", ("reproduction", "mixed")),
    ("environment_sha256", "fixed", ("reproduction", "environment_sha256")),
    ("source_revisions", "fixed", ("reproduction", "source_revisions")),
)


def _read(ev: EvaluationRow, where: tuple[str, ...]) -> Any:
    kind, key = where
    pf = ev.preflight or {}
    if kind == "row":
        return getattr(ev, key)
    if kind == "preflight":
        return pf.get(key, _MISSING)
    if kind == "conditions":
        cond = pf.get("conditions")
        return cond.get(key, _MISSING) if isinstance(cond, dict) else _MISSING
    if kind == "reproduction":
        rep = pf.get("reproduction")
        if not isinstance(rep, dict) or not rep:
            return _MISSING
        if key == "mixed":  # 접수 뒤 코드가 바뀌어 두 코드의 결과가 섞였다는 표시. 없으면 섞이지 않은 것
            return bool(rep.get("mixed"))
        return rep.get(key, _MISSING)
    # computed
    if key == "case_set":
        return sorted(ev.case_ids)
    if key == "conversation":
        return pf.get("conversation", _MISSING)
    if key == "metrics":
        return sorted(ev.metrics)
    if key == "limits":
        return ev.limits
    if key == "external":  # 외부 평가에서만 적는 표시. 조건 기록이 있는데 없으면 로컬 실행이다
        cond = pf.get("conditions")
        return bool(cond.get("external")) if isinstance(cond, dict) else _MISSING
    raise AssertionError(key)  # pragma: no cover


def _show(value: Any) -> Any:
    """긴 값(문항 목록·한도 등)은 요약 해시로 보여 준다. 비교는 원래 값으로 한다."""
    if value is _MISSING:
        return None
    if isinstance(value, (list, dict)) and len(json.dumps(value, ensure_ascii=False, default=str)) > 120:
        return {"sha256": digest(value), "size": len(value)}
    return value


def confounders(
    base: EvaluationRow, other: EvaluationRow, base_v: PipelineVersion | None, other_v: PipelineVersion | None
) -> dict[str, Any]:
    """두 팔의 기록된 조건 비교. 개입 변수(구성 차이) 밖에서 달라진 것을 교란 변수로 적는다."""
    config_same = base.config_hash == other.config_hash
    rows = []
    for name, role, where in FIELDS:
        a, b = _read(base, where), _read(other, where)
        status = "unknown" if a is _MISSING or b is _MISSING else "same" if a == b else "differs"
        # 구성에서 나오는 값(색인·모델·프롬프트)은 구성이 같을 때만 같아야 한다
        confound = status == "differs" and (role == "fixed" or (role == "derived" and config_same))
        rows.append(
            {
                "field": name,
                "role": role,
                "status": status,
                "baseline": _show(a),
                "candidate": _show(b),
                "confounder": confound,
            }
        )
    changes = versions.spec_changes(base_v.spec, other_v.spec) if base_v and other_v else None
    return {
        "fields": rows,
        "intervention": {
            "config_same": config_same,
            "spec_changes": changes,  # None: 버전 기록이 없어 알 수 없음
            "variables": sorted({f"{c['node']}.{c.get('path') or c['kind']}" for c in changes}) if changes else [],
        },
        "confounders": [r["field"] for r in rows if r["confounder"]],
        "unknown": [r["field"] for r in rows if r["status"] == "unknown"],
    }


def _evaluation(s: Session, c: ExperimentCandidateRow) -> tuple[EvaluationRow, Job | None]:
    ev = s.get(EvaluationRow, c.evaluation_id)
    if ev is None:  # pragma: no cover - 후보는 항상 평가와 함께 만든다
        raise NotFoundError("평가")
    return ev, (s.get(Job, ev.job_id) if ev.job_id else None)


def _require_complete(s: Session, c: ExperimentCandidateRow) -> EvaluationRow:
    ev, job = _evaluation(s, c)
    if job is None or job.status not in experiments.TERMINAL:
        raise DomainError(
            "CANDIDATE_NOT_READY",
            f"후보 {c.label}의 평가가 아직 끝나지 않았어요 — 끝난 뒤 반사실 보고를 만드세요",
            status_code=409,
        )
    if not experiments._complete(s, ev, job):  # noqa: SLF001 - 실험 비교와 같은 완료 판정
        raise DomainError(
            "CANDIDATE_INCOMPLETE",
            f"후보 {c.label}의 전체 문항 평가가 끝나지 않았어요 — 다시 실행한 뒤 비교하세요",
            status_code=409,
        )
    return ev


def pairable(base: EvaluationRow, other: EvaluationRow) -> list[str]:
    """짝을 지을 수 없는 이유. 비어 있으면 같은 질문·같은 스냅샷이다."""
    reasons = []
    if set(base.case_ids) != set(other.case_ids) or len(base.case_ids) != len(other.case_ids):
        reasons.append("문항 집합이 달라요")
    if (base.preflight or {}).get("case_input_sha256") != (other.preflight or {}).get("case_input_sha256"):
        reasons.append("문항 입력(질문·정답 근거) 해시가 달라요")
    if (base.preflight or {}).get("conversation", {}) != (other.preflight or {}).get("conversation", {}):
        reasons.append("대화 맥락이 달라요")
    if base.snapshot_id != other.snapshot_id:
        reasons.append("스냅샷이 달라요")
    if evaluations.answer_rules(base) != evaluations.answer_rules(other):
        reasons.append("답변 규칙 버전이 달라요")
    return reasons


def _outcomes(s: Session, ev: EvaluationRow, metric: str) -> dict[str, dict[str, Any]]:
    scores = experiments._scores(s, ev.id, metric)  # noqa: SLF001 - 실험 비교와 같은 점수(제외·미지원 뺌, 실패 0점)
    seqs = {r.case_id: r.seq for r in evaluations.results_of(s, ev.id)}
    out = {}
    for obs in failure_fix.observations_of(s, ev):
        out[obs.case_id] = {
            "passed": not fd.classify_case(obs).failed,
            "score": scores.get(obs.case_id),
            "seq": seqs.get(obs.case_id),
        }
    return out


def paired(s: Session, e: ExperimentRow, base: EvaluationRow, other: EvaluationRow, metric: str) -> dict[str, Any]:
    """같은 문항 쌍의 통과 전이와 주 지표 차이."""
    a, b = _outcomes(s, base, metric), _outcomes(s, other, metric)
    ids = sorted(a, key=lambda cid: (a[cid]["seq"] is None, a[cid]["seq"] or 0, cid))
    cases = []
    for cid in ids:
        x, y = a[cid], b[cid]
        transition = f"{'pass' if x['passed'] else 'fail'}_{'pass' if y['passed'] else 'fail'}"
        delta = None if x["score"] is None or y["score"] is None else y["score"] - x["score"]
        cases.append(
            {
                "case_id": cid,
                "seq": x["seq"],
                "transition": transition,
                "baseline": {"passed": x["passed"], "score": x["score"]},
                "candidate": {"passed": y["passed"], "score": y["score"]},
                "score_delta": delta,
            }
        )
    counts = {t: sum(1 for c in cases if c["transition"] == t) for t in TRANSITIONS}
    n = len(cases)
    scored = [c for c in cases if c["score_delta"] is not None]
    res = stats.paired_bootstrap(
        [c["baseline"]["score"] for c in scored], [c["candidate"]["score"] for c in scored], seed=e.seed
    )
    return {
        "n": n,
        "transitions": counts,
        "flipped": counts["pass_fail"] + counts["fail_pass"],
        "pass_rate": {
            "baseline": (counts["pass_pass"] + counts["pass_fail"]) / n if n else None,
            "candidate": (counts["pass_pass"] + counts["fail_pass"]) / n if n else None,
            "delta": (counts["fail_pass"] - counts["pass_fail"]) / n if n else None,
        },
        "metric": {
            "name": metric,
            "n": res.n,
            "baseline": res.mean_a if res.n else None,
            "candidate": res.mean_b if res.n else None,
            "delta": res.diff if res.n else None,
            "changed_cases": sum(1 for c in scored if abs(c["score_delta"]) > EPS),
            "ci95": [res.ci_low, res.ci_high] if res.n else None,
            "p_value": res.p_value if res.n else None,
            "significant": res.significant if res.n else False,
            "small_sample": res.small_sample,
            "seed": res.seed,
        },
        "cases": cases,
    }


def _version(s: Session, c: ExperimentCandidateRow) -> PipelineVersion | None:
    return s.get(PipelineVersion, c.version_id)


def _arm(c: ExperimentCandidateRow, ev: EvaluationRow) -> dict[str, Any]:
    return {
        "candidate_id": c.id,
        "label": c.label,
        "version_id": c.version_id,
        "evaluation_id": ev.id,
        "config_hash": ev.config_hash,
        "rerun_of": c.rerun_of,
    }


def report(
    s: Session,
    pid: str,
    eid: str,
    *,
    candidate: str | None = None,
    control: str | None = None,
    metric: str | None = None,
) -> dict[str, Any]:
    e = experiments.get(s, pid, eid)
    experiments._guard_split(s, e.dataset_id, e.split)  # noqa: SLF001 - 최종 test 문항은 비교에 쓰지 않는다
    metric = metric or e.primary_metric
    if metric not in e.metrics:
        raise DomainError("VALIDATION_ERROR", f"이 실험에 없는 지표예요: {metric}", status_code=422)
    cands = experiments.candidates_of(s, eid)
    by_id = {c.id: c for c in cands}
    for given in (candidate, control):
        if given is not None and given not in by_id:
            raise NotFoundError("후보")
    baseline = next((c for c in cands if c.label == "A" and c.rerun_of is None), None)
    if baseline is None:
        raise DomainError("NO_BASELINE", "기준 후보 A가 없어요 — 지금 구성을 먼저 후보로 넣으세요", status_code=409)
    base_ev = _require_complete(s, baseline)

    # 개입 팔: 고른 후보, 없으면 구성이 다른 최신 후보 중 라벨이 가장 앞선 것
    if candidate is not None:
        arm = by_id[candidate]
    else:
        others = []
        for c in experiments._latest_per_label(cands):  # noqa: SLF001 - 라벨별 최신 실행
            ev, _job = _evaluation(s, c)
            if c.label != "A" and ev.config_hash != base_ev.config_hash:
                others.append(c)
        if not others:
            raise DomainError(
                "NO_INTERVENTION_ARM", "기준과 구성이 다른 후보가 없어요 — 바꾼 구성을 후보로 넣으세요", status_code=409
            )
        arm = others[0]
    if arm.id == baseline.id:
        raise DomainError("INTERVENTION_IS_BASELINE", "기준 A와 다른 후보를 고르세요", status_code=422)
    if control == baseline.id:
        raise DomainError("CONTROL_IS_BASELINE", "음성 대조군은 기준 A를 다시 잰 다른 실행이어야 해요", status_code=422)
    arm_ev = _require_complete(s, arm)
    if arm_ev.config_hash == base_ev.config_hash:
        raise DomainError(
            "INTERVENTION_IS_CONTROL",
            "이 후보는 기준과 구성이 같아 개입이 없어요 — 음성 대조군(control)으로 고르세요",
            status_code=409,
        )
    problems = pairable(base_ev, arm_ev)
    if problems:
        raise DomainError(
            "COUNTERFACTUAL_UNPAIRED",
            "같은 질문·같은 스냅샷으로 잰 평가끼리만 반사실 비교를 해요: " + " · ".join(problems),
            status_code=409,
            details={"reasons": problems, "baseline_evaluation_id": base_ev.id, "candidate_evaluation_id": arm_ev.id},
        )
    base_v, arm_v = _version(s, baseline), _version(s, arm)
    intervention = paired(s, e, base_ev, arm_ev, metric)

    # 음성 대조군 팔: 기준과 구성이 같은 다른 후보 실행(가장 최근). 직접 고르면 그것만 본다.
    pool = [by_id[control]] if control is not None else list(reversed(cands))
    nc: dict[str, Any] = {"run": False, "status": "missing", "arm": None}
    for c in pool:
        if c.id == baseline.id:
            continue
        ev, job = _evaluation(s, c)
        if ev.config_hash != base_ev.config_hash:
            if control is not None:
                raise DomainError("NOT_A_NEGATIVE_CONTROL", "음성 대조군은 기준과 구성이 같아야 해요", status_code=422)
            continue
        kind = "rerun" if c.label == baseline.label else "same_config_version"
        if job is None or job.status not in experiments.TERMINAL or not experiments._complete(s, ev, job):  # noqa: SLF001
            nc = {"run": False, "status": "incomplete", "arm": {**_arm(c, ev), "kind": kind}}
            if control is not None:
                break
            continue
        unpaired = pairable(base_ev, ev)
        if unpaired:
            nc = {"run": False, "status": "unpaired", "reasons": unpaired, "arm": {**_arm(c, ev), "kind": kind}}
            if control is not None:
                break
            continue
        result = paired(s, e, base_ev, ev, metric)
        delta = result["metric"]["delta"]
        clean = result["flipped"] == 0 and result["metric"]["changed_cases"] == 0 and (delta is None or delta == 0)
        nc = {
            "run": True,
            "status": "passed" if clean else "failed",
            "arm": {**_arm(c, ev), "kind": kind},
            "transitions": result["transitions"],
            "flipped": result["flipped"],
            "pass_rate_delta": result["pass_rate"]["delta"],
            "metric_delta": delta,
            "changed_cases": result["metric"]["changed_cases"],
            "confounders": confounders(base_ev, ev, base_v, _version(s, c)),
        }
        break

    conf = confounders(base_ev, arm_ev, base_v, arm_v)
    reasons = []
    if not nc["run"]:
        reasons.append("음성 대조군을 돌리지 않았어요 — 기준 A를 다시 실행해 대조군을 만드세요")
    elif nc["status"] == "failed":
        reasons.append("음성 대조군에서도 결과가 바뀌었어요 — 측정 잡음·교란을 먼저 확인하세요")
    if conf["confounders"]:
        reasons.append("개입 말고도 달라진 조건이 있어요: " + ", ".join(conf["confounders"]))
    if conf["unknown"]:
        reasons.append("기록이 없어 같은지 알 수 없는 조건이 있어요: " + ", ".join(conf["unknown"]))
    if nc["run"] and nc["confounders"]["confounders"]:
        reasons.append("음성 대조군의 조건이 기준과 달라요: " + ", ".join(nc["confounders"]["confounders"]))
    controlled = not reasons
    if not intervention["metric"]["significant"]:
        reasons.append("개입 전후 차이를 확인하지 못했어요(95% 구간이 0을 포함하거나 채점 문항 없음)")
    evidence = not reasons
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": e.id,
        "metric": metric,
        "baseline": _arm(baseline, base_ev),
        "candidate": _arm(arm, arm_ev),
        "paired": intervention,
        "negative_control": nc,
        "confounders": conf,
        "verdict": {
            "controlled": controlled,  # 음성 대조군 통과 · 교란 변수 없음 · 알 수 없는 조건 없음
            "evidence": evidence,  # 위 조건 + 95% 구간이 0을 포함하지 않음
            "adoptable": evidence,
            "reasons": reasons,
            "warnings": ["표본이 작아요(채점 문항 30개 미만)"] if intervention["metric"]["small_sample"] else [],
            # 이 보고는 구성을 적용하지 않는다. 적용은 기존 적용 기준만 판단한다.
            "note": "구성 적용은 기존 적용 기준(adoption)으로만 판단해요. "
            "같은 평가셋 안의 비교라 독립 자료 검증은 아니에요",
        },
    }
