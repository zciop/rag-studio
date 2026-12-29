"""P06 Builder · 버전 비교: 설정 차이 + 같은 조건에서 측정한 결과 차이, 그리고 되돌리기(이력을 지우지 않고 새 버전).

같은 조건 = 같은 평가셋·split·스냅샷·k·지표 정의. 조건이 다른 평가끼리는 결과 비교에 넣지 않는다.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import NotFoundError
from ..storage.models_data import EvaluationRow, ExperimentCandidateRow, ExperimentRow, PipelineVersion
from . import evaluations, final_test, jobs, pipelines

COMPARE_METRICS = ("recall", "ndcg", "mrr", "abstention_accuracy")


def get_version(s: Session, pid: str, vid: str) -> PipelineVersion:
    v = s.get(PipelineVersion, vid)
    if v is None or v.project_id != pid:
        raise NotFoundError("파이프라인 버전")
    return v


def _out(v: PipelineVersion) -> dict[str, Any]:
    return {"id": v.id, "seq": v.seq, "config_hash": v.config_hash, "note": v.note, "created_at": v.created_at}


def spec_changes(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    """두 PipelineSpec(JSON)의 차이: 노드 추가·삭제·타입·파라미터, 연결 추가·삭제, 레인 변경."""
    out: list[dict[str, Any]] = []
    na = {n["id"]: n for n in a.get("nodes", [])}
    nb = {n["id"]: n for n in b.get("nodes", [])}
    for nid in sorted(na.keys() - nb.keys()):
        out.append({"kind": "node_removed", "node": nid, "a": na[nid]["type"], "b": None})
    for nid in sorted(nb.keys() - na.keys()):
        out.append({"kind": "node_added", "node": nid, "a": None, "b": nb[nid]["type"]})
    for nid in sorted(na.keys() & nb.keys()):
        x, y = na[nid], nb[nid]
        if x["type"] != y["type"]:
            out.append({"kind": "type_changed", "node": nid, "a": x["type"], "b": y["type"]})
        px, py = x.get("params") or {}, y.get("params") or {}
        for key in sorted(px.keys() | py.keys()):
            if px.get(key) != py.get(key):
                out.append(
                    {"kind": "param_changed", "node": nid, "path": f"params.{key}", "a": px.get(key), "b": py.get(key)}
                )
    ea = {tuple(e) for e in a.get("edges", [])}
    eb = {tuple(e) for e in b.get("edges", [])}
    for e in sorted(ea - eb):
        out.append({"kind": "edge_removed", "node": f"{e[0]}→{e[1]}", "a": list(e), "b": None})
    for e in sorted(eb - ea):
        out.append({"kind": "edge_added", "node": f"{e[0]}→{e[1]}", "a": None, "b": list(e)})
    for lane in ("offline", "online"):
        la, lb = (a.get("lanes") or {}).get(lane, []), (b.get("lanes") or {}).get(lane, [])
        if sorted(la) != sorted(lb):
            out.append({"kind": "lane_changed", "node": lane, "a": la, "b": lb})
    return out


def impact(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    left, right = pipelines.parse_spec(a), pipelines.parse_spec(b)
    changes = spec_changes(a, b)
    known = {n.id for n in (*left.nodes, *right.nodes)}
    affected: set[str] = set()
    for change in changes:
        if change["kind"].startswith("edge_"):
            affected.update(change["b"] or change["a"])
        elif change["kind"] == "lane_changed":
            affected.update(change["a"] + change["b"])
        else:
            affected.add(change["node"])
    edges = [*left.edges, *right.edges]
    while True:
        expanded = affected | {y for x, y in edges if x in affected}
        if expanded == affected:
            break
        affected = expanded
    rebuild = left.config_hash("offline") != right.config_hash("offline")
    nodes = {n.id: n.type for n in (*left.nodes, *right.nodes)}
    if not changes:
        scope, recommendation = "unchanged", "설정 동일 — 데이터·모델 변경 여부는 별도 확인하세요."
    elif rebuild:
        scope, recommendation = "index", "색인을 다시 확인하고 동일 DEV 전체 검색·답변 지표를 비교하세요."
    elif affected and all(nodes.get(n, "").startswith("answer.") for n in affected):
        scope, recommendation = "answer", "답변 변경 — 동일 DEV에서 답변·인용·보류 지표를 우선 검증하세요."
    else:
        scope, recommendation = "retrieval", "검색 변경 — 동일 DEV에서 검색 순위와 후속 답변을 다시 검증하세요."
    return {
        "scope": scope,
        "affected_nodes": sorted(affected & known),
        "requires_index": rebuild,
        "recommendation": recommendation,
    }


def diff(s: Session, pid: str, a_id: str, b_id: str) -> dict[str, Any]:
    a, b = get_version(s, pid, a_id), get_version(s, pid, b_id)
    changes = spec_changes(a.spec, b.spec)
    evs = list(
        s.scalars(
            select(EvaluationRow)
            .where(
                EvaluationRow.project_id == pid,
                EvaluationRow.target.in_([a.id, b.id]),
                EvaluationRow.ended_at.is_not(None),
            )
            .order_by(EvaluationRow.ended_at.desc())
        )
    )
    latest: dict[tuple[Any, ...], dict[str, EvaluationRow]] = {}
    for e in evs:
        if e.preflight.get("conditions", {}).get("external") or len(evaluations.results_of(s, e.id)) != len(e.case_ids):
            continue
        latest.setdefault(evaluations.comparison_key(e), {}).setdefault(e.target, e)  # 조건·버전별 최신 하나
    results = []
    for cond, by in latest.items():
        if a.id not in by or b.id not in by:
            continue  # 같은 조건에서 둘 다 평가된 경우만 비교
        sa, sb = evaluations.summary(s, by[a.id]), evaluations.summary(s, by[b.id])
        results.append(
            {
                "condition": {
                    "dataset_id": cond[0],
                    "split": cond[1],
                    "snapshot_id": cond[2],
                    "k": cond[3],
                    "metric_def_version": cond[4],
                    "mode": cond[5],
                },
                "a": {
                    "evaluation_id": by[a.id].id,
                    "metrics": {m: sa["metrics"][m] for m in COMPARE_METRICS if m in sa["metrics"]},
                },
                "b": {
                    "evaluation_id": by[b.id].id,
                    "metrics": {m: sb["metrics"][m] for m in COMPARE_METRICS if m in sb["metrics"]},
                },
            }
        )
    exps = s.execute(
        select(ExperimentRow.id, ExperimentRow.name)
        .join(ExperimentCandidateRow, ExperimentCandidateRow.experiment_id == ExperimentRow.id)
        .where(ExperimentRow.project_id == pid, ExperimentCandidateRow.version_id.in_([a.id, b.id]))
        .group_by(ExperimentRow.id, ExperimentRow.name)
        .having(func.count(func.distinct(ExperimentCandidateRow.version_id)) == 2)
    ).all()
    return {
        "a": _out(a),
        "b": _out(b),
        "same_config": a.config_hash == b.config_hash,
        "impact": impact(a.spec, b.spec),
        "changes": changes,
        "spec_a": a.spec,
        "spec_b": b.spec,
        "results": results,
        "experiments": [{"id": i, "name": n} for i, n in exps],
    }


def restore(s: Session, pid: str, vid: str, accept: Collection[str] = ()) -> dict[str, Any]:
    """vid의 사본을 새 버전으로 만들고 활성화한다. 기존 버전·이력은 그대로 둔다."""
    final_test.lock(s)
    src = get_version(s, pid, vid)
    pipelines.require_manual_activation_allowed(s, pid, src.id)
    p = pipelines.get_pipeline(s, pid)
    previous = p.active_version_id
    seq = (s.scalar(select(func.max(PipelineVersion.seq)).where(PipelineVersion.pipeline_id == p.id)) or 0) + 1
    v = PipelineVersion(
        id=jobs.new_id("plv"),
        project_id=pid,
        pipeline_id=p.id,
        seq=seq,
        spec=dict(src.spec),
        config_hash=src.config_hash,
        offline_hash=src.offline_hash,
        note=f"v{src.seq} 되돌리기",
    )
    s.add(v)
    s.flush()
    pipelines.activate(s, pid, "default", v.id, source="restore", accept=accept)
    return {"version": _out(v), "restored_from": src.id, "previous_active_id": previous}
