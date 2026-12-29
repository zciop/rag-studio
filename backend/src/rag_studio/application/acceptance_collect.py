"""v6 인수 측정 수집기: 사람이 정한 정답(기대값)이 담긴 과업 묶음에 제품을 실제로 돌려 채점용 기록을 만든다.

- 수집기는 예측만 채운다. 기대값·출처(source)·수집자는 입력에서 그대로 옮기고 바꾸지 않는다.
- 모델·외부 호출 없음. 연구 실행(C03)은 이미 끝난 실행 기록만 읽는다.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..runtime import suitability, task_discovery
from ..storage.models_data import ResearchRunRow, ResearchStepRow
from .acceptance_kits import KitError
from .projects import get_project

DONE = ("completed", "awaiting_approval", "approved", "rolled_back")  # 계획을 끝까지 돈 상태


def _head(body: Any, kit: str) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise KitError("PAYLOAD_INVALID", "과업 묶음은 JSON 객체여야 해요")
    items = body.get("tasks") if "tasks" in body else body.get("cases")
    if not isinstance(items, list) or not items or len(items) > 5000 or not all(isinstance(x, dict) for x in items):
        raise KitError("PAYLOAD_INVALID", "tasks(또는 cases)는 1~5000개의 객체 목록이에요")
    return {
        "kit": kit,
        "source": body.get("source"),
        "collected_by": body.get("collected_by"),
        "collected_at": body.get("collected_at"),
        "description": body.get("description", ""),
        "items": items,
    }


def _text(x: dict[str, Any], key: str, limit: int = 2000) -> str:
    v = x.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise KitError("RECORD_INVALID", f"{key}를 적어 주세요")
    return v


def tasks_a02(body: Any) -> dict[str, Any]:
    """[{task_id, role, goal, expected:[도구]}] → top3 추천을 predicted로 채운다."""
    h = _head(body, "A02")
    records = []
    for x in h.pop("items"):
        role = _text(x, "role", 40)
        try:
            got = task_discovery.recommend(role, _text(x, "goal"), k=3)
        except ValueError as exc:
            raise KitError("RECORD_INVALID", f"역할이나 하려는 일이 올바르지 않아요: {exc}") from exc
        records.append(
            {
                "task_id": _text(x, "task_id", 200),
                "expected": x.get("expected"),
                "predicted": [t["tool"] for t in got["tools"]],
            }
        )
    return {**h, "records": records, "collector": {"name": "task_discovery", "version": task_discovery.VERSION}}


def cases_a04(body: Any) -> dict[str, Any]:
    """[{case_id, text, expected: rag|sql|agent|general}] → 판정을 predicted로 채운다(unsure는 그대로 틀림)."""
    h = _head(body, "A04")
    records = []
    for x in h.pop("items"):
        got = suitability.classify(_text(x, "text", 4000))
        records.append({"case_id": _text(x, "case_id", 200), "expected": x.get("expected"), "predicted": got["label"]})
    return {**h, "records": records, "collector": {"name": "suitability", "version": suitability.VERSION}}


def runs_c03(s: Session, pid: str, body: Any) -> dict[str, Any]:
    """[{task_id, research_run_id, necessary_steps}] → 끝난 연구 실행의 완료 여부와 단계 수를 채운다."""
    get_project(s, pid)
    h = _head(body, "C03")
    records = []
    for x in h.pop("items"):
        rid = _text(x, "research_run_id", 40)
        run = s.get(ResearchRunRow, rid)
        if run is None or run.project_id != pid:
            raise KitError("RECORD_INVALID", f"이 프로젝트의 연구 실행이 아니에요: {rid}")
        steps = s.scalar(select(func.count()).select_from(ResearchStepRow).where(ResearchStepRow.run_id == rid)) or 0
        records.append(
            {
                "task_id": _text(x, "task_id", 200),
                "completed": run.status in DONE,
                "steps": int(steps),
                "necessary_steps": x.get("necessary_steps"),
                "research_run_id": rid,
            }
        )
    return {**h, "records": records, "collector": {"name": "research_runs", "version": 1}}


# ---------------------------------------------------------------- 평가 두 개로 짝 비교(B03·D01·D05·C02·D09·C05)

PAIRED_KITS = ("B03", "D01", "D05", "C02")
COST_KITS = ("D09", "C05")


def _cost(row: Any) -> float | None:
    """문항 하나의 비용: 금액을 쟀으면 금액, 아니면 모델이 알려 준 토큰 수. 모르면 None."""
    dna = (row.diagnosis or {}).get("evidence_dna") or {}
    cost, tokens = dna.get("cost") or {}, dna.get("tokens") or {}
    if cost.get("measured") and isinstance(cost.get("amount"), int | float) and cost.get("paid_call"):
        return float(cost["amount"])
    if tokens.get("measured") and isinstance(tokens.get("input"), int) and isinstance(tokens.get("output"), int):
        return float(tokens["input"] + tokens["output"])
    return None


def _paid(row: Any) -> bool:
    return bool((((row.diagnosis or {}).get("evidence_dna") or {}).get("cost") or {}).get("paid_call"))


def _source(s: Session, ev: Any, asked: Any) -> tuple[str, list[str]]:
    """평가 조건으로 근거가 될 수 있는지 본다. 개발 문항·생성 문항이면 independent를 받지 않는다."""
    from .datasets import cases_of

    notes = []
    if asked not in ("independent", "synthetic", "sample"):
        raise KitError("SOURCE_INVALID", "source는 independent, synthetic, sample 중 하나예요")
    if asked != "independent":
        return str(asked), notes
    cases = {c.id: c for c in cases_of(s, ev.dataset_id)}
    used = [cases[c] for c in ev.case_ids if c in cases]
    if any(c.origin == "generated" for c in used):
        notes.append("생성 문항이 섞여 있어 합성 자료로 봐요")
        return "synthetic", notes
    if ev.split != "test":
        notes.append("잠근 최종 시험(test) 문항이 아니라 개발 문항이라 근거로 세지 않아요")
        return "sample", notes
    return "independent", notes


def evaluations_pair(s: Session, pid: str, body: Any) -> dict[str, Any]:
    """같은 평가셋·스냅샷·split·k·mode의 기준(baseline)·후보(candidate) 평가로 문항별 짝 기록을 만든다.

    실행 실패로 채점된 문항은 지표 정책(실패 0점, 분모 포함)대로 0점으로 넣고 그 수를 collector.failed_as_zero에 적는다.
    """
    from .evaluations import get_evaluation, results_of

    get_project(s, pid)
    if not isinstance(body, dict):
        raise KitError("PAYLOAD_INVALID", "요청은 JSON 객체여야 해요")
    kit = body.get("kit")
    if kit not in PAIRED_KITS + COST_KITS:
        raise KitError("KIT_UNKNOWN", "평가 짝으로 잴 수 있는 기능이 아니에요")
    try:
        base = get_evaluation(s, pid, str(body.get("baseline_evaluation_id", "")))
        cand = get_evaluation(s, pid, str(body.get("candidate_evaluation_id", "")))
    except Exception as exc:  # noqa: BLE001 — 없는 평가는 기록 오류로 알린다
        raise KitError("RECORD_INVALID", "이 프로젝트의 평가가 아니에요") from exc
    same = {
        "dataset": base.dataset_id == cand.dataset_id,
        "snapshot": base.snapshot_id == cand.snapshot_id,
        "split": base.split == cand.split,
        "k": base.k == cand.k,
        "finished": base.results is not None and cand.results is not None,
        "different_config": base.config_hash != cand.config_hash,
    }
    if not all(same.values()):
        bad = [k for k, ok in same.items() if not ok]
        raise KitError("PAIR_INVALID", "같은 조건에서 끝낸 서로 다른 구성의 평가 두 개만 견줘요: " + ", ".join(bad))
    metric = str(body.get("metric", "recall"))
    source, notes = _source(s, cand, body.get("source"))
    a = {r.case_id: r for r in results_of(s, base.id)}
    b = {r.case_id: r for r in results_of(s, cand.id)}
    tracked = None
    if kit in COST_KITS or kit == "B03":
        from .budget import evaluation_cost

        tracked = evaluation_cost(s, cand.id)["tracked_calls"]
    records = []
    failed_as_zero = 0
    for cid in [c for c in base.case_ids if c in a and c in b]:
        va, vb = (a[cid].values or {}).get(metric) or {}, (b[cid].values or {}).get(metric) or {}
        # 지표 정책과 같게: 실행 실패(failed)는 0점으로 분모에 넣고, 정의상 제외·미지원은 짝에서 뺀다
        if va.get("status") not in ("scored", "failed") or vb.get("status") not in ("scored", "failed"):
            continue
        if "failed" in (va.get("status"), vb.get("status")):
            failed_as_zero += 1
        va = {"value": va["value"] if va.get("status") == "scored" else 0.0}
        vb = {"value": vb["value"] if vb.get("status") == "scored" else 0.0}
        ca, cb = _cost(a[cid]), _cost(b[cid])
        if kit in COST_KITS:
            if ca is None or cb is None:
                continue
            records.append(
                {
                    "case_id": cid,
                    "baseline_quality": va["value"],
                    "candidate_quality": vb["value"],
                    "baseline_cost": ca,
                    "candidate_cost": cb,
                    # 유료 호출이 있었는데 예산 경계에 예약이 하나도 없으면 승인을 건너뛴 것이다
                    "approval_bypass": _paid(b[cid]) and not tracked,
                }
            )
        else:
            row = {"case_id": cid, "baseline": va["value"], "candidate": vb["value"]}
            if ca is not None and cb is not None:
                row |= {"baseline_cost": ca, "candidate_cost": cb}
            records.append(row)
    if kit == "D05":
        records += restore_checks(s, pid, body.get("rolled_back_research_ids") or [])
    return {
        "kit": kit,
        "source": source,
        "collected_by": body.get("collected_by"),
        "collected_at": body.get("collected_at"),
        "description": f"{metric} · {base.id} 대 {cand.id} · split {cand.split}",
        "records": records,
        "collector": {"name": "evaluations_pair", "metric": metric, "notes": notes, "failed_as_zero": failed_as_zero},
    }


def restore_checks(s: Session, pid: str, run_ids: Any) -> list[dict[str, Any]]:
    """되돌린 연구 실행마다 이전 버전으로 돌아갔는지(되돌리기 단계 기록 + 지금 활성 버전)를 확인한다."""
    from ..storage.models_data import Pipeline, PipelineVersion

    if not isinstance(run_ids, list) or len(run_ids) > 200:
        raise KitError("RECORD_INVALID", "rolled_back_research_ids는 200개 이하 목록이에요")
    out = []
    for rid in run_ids:
        run = s.get(ResearchRunRow, str(rid))
        if run is None or run.project_id != pid:
            raise KitError("RECORD_INVALID", f"이 프로젝트의 연구 실행이 아니에요: {rid}")
        adoption = (run.state or {}).get("adoption") or {}
        step = s.scalar(
            select(func.count())
            .select_from(ResearchStepRow)
            .where(ResearchStepRow.run_id == run.id, ResearchStepRow.kind == "rollback")
        )
        prev = s.get(PipelineVersion, str(adoption.get("previous_version_id") or ""))
        pipe = s.get(Pipeline, prev.pipeline_id) if prev is not None else None
        active = pipe.active_version_id if pipe is not None else None
        out.append(
            {
                "case_id": f"restore:{run.id}",
                "restore_check": True,
                "restored": run.status == "rolled_back"
                and bool(step)
                and adoption.get("status") == "rolled_back"
                and active == adoption.get("previous_version_id"),
            }
        )
    return out


def replays(s: Session, pid: str, body: Any) -> dict[str, Any]:
    """다시 실행한 연구(replay rerun)에서 결과가 같았는지로 D10·F14 기록을 만든다.

    F14(재현 패키지)는 기록된 실행 환경이 다른 곳에서 다시 돌린 짝만 근거로 센다. 같으면 source를 sample로 바꾼다.
    """
    from . import replay as replay_svc
    from .evaluations import get_evaluation

    get_project(s, pid)
    if not isinstance(body, dict) or body.get("kit") not in ("D10", "F14"):
        raise KitError("KIT_UNKNOWN", "다시 실행 기록으로 잴 수 있는 기능이 아니에요")
    ids = body.get("research_run_ids")
    if not isinstance(ids, list) or not ids or len(ids) > 200:
        raise KitError("RECORD_INVALID", "research_run_ids는 1~200개 목록이에요")
    records, other = [], []
    for rid in ids:
        try:
            out = replay_svc.replay(s, pid, str(rid))
        except Exception as exc:  # noqa: BLE001
            raise KitError("RECORD_INVALID", f"이 프로젝트의 연구 실행이 아니에요: {rid}") from exc
        for item in out["reruns"]:
            for p in item["pairs"]:
                if p["status"] != "done":
                    continue
                envs = [
                    ((get_evaluation(s, pid, p[x]).preflight.get("reproduction") or {}).get("environment") or {})
                    for x in ("original", "again")
                ]
                # 기록된 실행 환경(운영체제·파이썬·패키지)이 달라야 다른 환경에서 다시 돌린 것으로 본다
                moved = bool(envs[0]) and bool(envs[1]) and envs[0] != envs[1]
                other.append(moved)
                records.append(
                    {
                        "task_id": f"{rid}:{p['original']}",
                        "success": p["same"] is True,
                        "safety_violation": False,
                        "changed_cases": len(p.get("changed_cases") or []),
                        "other_machine": moved,
                    }
                )
    source = body.get("source")
    notes = []
    if body["kit"] == "F14" and source == "independent" and not (other and all(other)):
        source = "sample"
        notes.append("같은 컴퓨터에서 다시 돌린 기록이라 재현 패키지의 독립 근거가 아니에요")
    return {
        "kit": body["kit"],
        "source": source,
        "collected_by": body.get("collected_by"),
        "collected_at": body.get("collected_at"),
        "description": "연구 다시 실행 결과 비교",
        "records": records,
        "collector": {"name": "replays", "notes": notes},
    }
