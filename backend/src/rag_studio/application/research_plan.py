"""연구 에이전트의 계산 부분: 실패 증거, 허용된 변경 목록, 변경 적용과 차이 계산. DB·네트워크를 쓰지 않는다."""

from __future__ import annotations

import copy
import math
from typing import Any

from ..domain.research import HypothesisOut
from ..runtime import diagnose, diagnostic_planner, improvement_graph
from ..runtime.nodes import REGISTRY, validate_spec
from .pipelines import parse_spec

# 연구 에이전트가 바꿀 수 있는 설정의 전부. 제공자·모델·자료 범위·필터 조건은 일부러 넣지 않았다.
RETRIEVAL_PARAMS: dict[str, tuple[str, ...]] = {
    "index.bm25": ("tokenizer", "k1", "b"),
    "index.sparse": ("tokenizer",),
    "query.context": ("max_turns",),
    "query.decompose": ("max_queries",),
    "query.expand": ("max_queries",),
    "retrieve.bm25": ("k",),
    "retrieve.sparse": ("k",),
    "retrieve.dense": ("k",),
    "retrieve.adaptive": ("k", "min_hits"),
    "retrieve.corrective": ("k", "min_coverage", "quality_k"),
    "retrieve.graph": ("k", "seed_k", "max_depth", "additions"),
    "retrieve.multihop": ("k", "max_hops"),
    "fuse.rrf": ("top", "k", "dense_weight"),
    "rerank.lexical": ("top", "strategy", "lexical_weight"),
    "rerank.cross": ("prefix", "weight"),
    "expand.parent": ("window",),
}
GENERATION_PARAMS: dict[str, tuple[str, ...]] = {
    "answer.extractive": ("evidence_k", "max_sentences", "min_overlap", "deduplicate", "rare_terms"),
    "answer.llm": ("evidence_k", "max_tokens", "temperature", "prompt_profile"),
}
# 평가 k보다 적게 남기면 지표가 떨어질 수밖에 없는 '남길 개수' 설정
WIDTHS = {("rerank.lexical", "top"), ("fuse.rrf", "top")} | {
    (t, "k") for t in RETRIEVAL_PARAMS if t.startswith("retrieve.")
}
STAGE_OF = {
    "search": "retrieval",
    "evidence_input": "generation",
    "answer": "generation",
    "manual": "system",
    "metric_definition": "scoring",
}
PROMPT_CASES = 12


def _specified(value: Any) -> Any:
    return round(value, 4) if isinstance(value, float) else value


def failures(rows: list[dict[str, Any]], metrics: list[str], mode: str, spec: dict[str, Any] | None) -> dict[str, Any]:
    """문항 결과(evaluations.case_result_out)를 검색·생성·실행·채점 문제로 나눈다.

    spec이 없으면 외부 RAG다. 내부 단계를 보지 못했으므로 어떤 원인도 관측으로 적지 않는다.
    """
    external = spec is None
    types = set() if spec is None else {n["type"] for n in spec["nodes"]}
    cases: list[dict[str, Any]] = []
    for row in rows:
        evidence = diagnostic_planner.route([row], metrics, mode, types)["evidence"]
        if not evidence:
            continue
        route = next(iter(evidence))
        values = row["values"]
        stage = STAGE_OF[route]
        if external and stage != "system":
            measured = values.get("recall", {}).get("status") == "scored"
            # 검색 결과를 받지 못한 외부 RAG는 검색 문제인지 생성 문제인지 알 수 없다.
            stage = stage if measured else "unknown"
        cause = row.get("confirmed_cause") or row.get("cause")
        diagnosis = row.get("diagnosis") or {}
        lost = [v["lost_at"] for v in diagnosis.get("verdicts", []) if v.get("lost_at")]
        notes = [h["evidence"] for h in diagnosis.get("hypotheses", [])]
        cases.append(
            {
                "ref": f"C{len(cases) + 1}",
                "case_id": row["case_id"],
                "seq": row["seq"],
                "question": str((diagnosis.get("evaluated_input") or {}).get("question", ""))[:300],
                "stage": stage,
                "basis": "unobserved" if external else "observed",
                "cause": None if external else cause,
                "cause_label": None if external or not cause else diagnose.CAUSE_LABEL.get(cause),
                "lost_at": lost[0] if lost else None,
                "note": notes[0] if notes else None,
                "answer_status": row.get("answer_status"),
                "scores": {
                    m: _specified(values[m]["value"])
                    for m in metrics
                    if values.get(m, {}).get("status") in ("scored", "failed") and values[m].get("value") is not None
                },
            }
        )
    stages = ("retrieval", "generation", "system", "scoring", "unknown")
    return {
        "external": external,
        "total": len(rows),
        "failed": len(cases),
        "by_stage": {st: n for st in stages if (n := sum(c["stage"] == st for c in cases))},
        "by_cause": {
            label: n for label in diagnose.CAUSE_LABEL.values() if (n := sum(c["cause_label"] == label for c in cases))
        },
        "cases": cases,
    }


def prompt_cases(evidence: dict[str, Any], stages: list[str]) -> list[dict[str, Any]]:
    """모델에 보낼 실패 문항. 원인이 한쪽에 몰리지 않게 번갈아 고른다. 정답·근거 원문은 넣지 않는다."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for case in evidence["cases"]:
        if case["stage"] in stages:
            groups.setdefault((case["stage"], case["cause"] or ""), []).append(case)
    picked: list[dict[str, Any]] = []
    while len(picked) < PROMPT_CASES and any(groups.values()):
        for members in groups.values():
            if members and len(picked) < PROMPT_CASES:
                picked.append(members.pop(0))
    keys = ("ref", "question", "stage", "basis", "cause", "lost_at", "note", "answer_status", "scores")
    return [{k: c[k] for k in keys if c[k] is not None} for c in sorted(picked, key=lambda c: int(c["ref"][1:]))]


# ---------------------------------------------------------------- 허용된 변경


def options(raw: dict[str, Any], mode: str, k: int, stages: list[str]) -> list[dict[str, Any]]:
    """지금 구성에서 바꿀 수 있는 것의 전체 목록. 모델은 여기 있는 번호만 고를 수 있다."""
    out: list[dict[str, Any]] = []

    def add(item: dict[str, Any]) -> None:
        out.append({"id": f"O{len(out) + 1}", **item})

    tables = []
    if "retrieval" in stages:
        tables.append(("retrieval", RETRIEVAL_PARAMS))
    if "generation" in stages and mode == "answer":
        tables.append(("generation", GENERATION_PARAMS))
    for stage, table in tables:
        for node in raw["nodes"]:
            kind = REGISTRY[node["type"]]
            properties = kind.schema().get("properties", {})
            for name in table.get(node["type"], ()):
                info = properties[name]
                item = {
                    "stage": stage,
                    "node": node["id"],
                    "node_type": node["type"],
                    "parameter": name,
                    "meaning": info.get("title", name),
                    "current": node["params"].get(name, info.get("default")),
                }
                if "enum" in info:
                    item["choices"] = info["enum"]
                elif info.get("type") == "boolean":
                    item["choices"] = [True, False]
                else:
                    low = info["minimum"]
                    item["min"] = max(low, k) if (node["type"], name) in WIDTHS else low
                    item["max"] = info["maximum"]
                    item["integer"] = info["type"] == "integer"
                add(item)
        if stage == "retrieval":
            for variant in improvement_graph.variants(raw, k):
                add({"stage": stage, "technique": variant["technique"], "meaning": variant["label"]})
    return out


def apply(raw: dict[str, Any], hypothesis: HypothesisOut, menu: list[dict[str, Any]], k: int) -> dict[str, Any]:
    """가설의 변경을 구성에 적용한다. 목록 밖의 번호·범위 밖의 값·단계 불일치는 ValueError."""
    by_id = {o["id"]: o for o in menu}
    chosen = []
    for change in hypothesis.changes:
        option = by_id.get(change.option)
        if option is None:
            raise ValueError(f"{change.option}: 허용된 변경 목록에 없어요")
        if option["stage"] != hypothesis.stage:
            raise ValueError(f"{change.option}: 가설의 단계({hypothesis.stage})와 다른 단계의 변경이에요")
        chosen.append((option, change.value))
    if not chosen:
        raise ValueError("시험할 변경이 없어요")
    if len({o["id"] for o, _ in chosen}) != len(chosen):
        raise ValueError("같은 변경을 두 번 골랐어요")
    if sum("technique" in o for o, _ in chosen) > 1:
        raise ValueError("기술 추가는 후보마다 하나만 할 수 있어요")
    spec = copy.deepcopy(raw)
    for option, _value in chosen:  # 구조 변경을 먼저 해도 기존 노드 ID는 유지된다
        if "technique" in option:
            variant = next(v for v in improvement_graph.variants(raw, k) if v["technique"] == option["technique"])
            spec = copy.deepcopy(variant["spec"])
    for option, value in chosen:
        if "technique" in option:
            continue
        name = f"{option['node']}.{option['parameter']}"
        if "choices" in option:
            # 1 == True이므로 자료형까지 비교한다
            if not any(type(value) is type(c) and value == c for c in option["choices"]):
                raise ValueError(f"{name}: {option['choices']} 중에서 골라야 해요")
        else:
            number = isinstance(value, int | float) and not isinstance(value, bool)
            if not number or (isinstance(value, float) and not math.isfinite(value)):
                raise ValueError(f"{name}: 숫자가 필요해요")
            # 아주 큰 정수는 실수로 바꿀 수 없으므로 변환보다 범위를 먼저 본다.
            if not option["min"] <= value <= option["max"]:
                raise ValueError(f"{name}: {option['min']}~{option['max']} 범위를 벗어났어요")
            if option["integer"]:
                if float(value) != int(value):
                    raise ValueError(f"{name}: 정수가 필요해요")
                value = int(value)
        if value == option["current"]:
            raise ValueError(f"{name}: 지금 값과 같아요")
        node = next((n for n in spec["nodes"] if n["id"] == option["node"]), None)
        if node is None or option["parameter"] not in REGISTRY[node["type"]].schema().get("properties", {}):
            raise ValueError(f"{name}: 함께 고른 기술 추가로 없어진 설정이에요")
        node["params"][option["parameter"]] = value
    issues = validate_spec(parse_spec(spec))
    if issues:
        raise ValueError("; ".join(i["message"] for i in issues[:3]))
    return spec


def diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """두 구성의 실제 차이. 모델의 설명이 아니라 구성에서 계산한다."""
    old = {n["id"]: n for n in before["nodes"]}
    new = {n["id"]: n for n in after["nodes"]}
    out: list[dict[str, Any]] = []
    for nid, node in new.items():
        prior = old.get(nid)
        if prior is None:
            out.append({"op": "add_node", "node": nid, "after": node["type"]})
            continue
        if prior["type"] != node["type"]:
            out.append({"op": "replace_node", "node": nid, "before": prior["type"], "after": node["type"]})
        for name in sorted({*prior["params"], *node["params"]}):
            if node["type"] == "source.snapshot":
                continue

            def value(n: dict[str, Any], name: str = name) -> Any:
                default = REGISTRY[n["type"]].schema().get("properties", {}).get(name, {}).get("default")
                return n["params"].get(name, default)

            if value(prior) != value(node):
                out.append({"op": "set", "node": nid, "parameter": name, "before": value(prior), "after": value(node)})
    out += [{"op": "remove_node", "node": nid, "before": n["type"]} for nid, n in old.items() if nid not in new]
    return out


def attach_answer(raw: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    """검색 구성의 마지막에 기준 구성과 같은 답변 노드를 붙인다."""
    spec = copy.deepcopy(raw)
    query = next(n["id"] for n in spec["nodes"] if n["type"] == "query.input")
    sink = spec["lanes"]["online"][-1]
    nid = answer["id"]
    while any(n["id"] == nid for n in spec["nodes"]):
        nid += "_a"
    spec["nodes"].append({"id": nid, "type": answer["type"], "params": copy.deepcopy(answer["params"])})
    spec["edges"] += [[sink, nid], [query, nid]]
    spec["lanes"]["online"].append(nid)
    return spec


# ---------------------------------------------------------------- 모델 없이 만드는 답

# 근거를 찾았지만 순위가 낮으면 순서를 바꾸는 기술부터, 아예 못 찾았으면 더 넓게 찾는 기술부터 시험한다.
# 뒤쪽 기술(대화 맥락·질문 분해)은 그런 문항이 없으면 결과가 거의 바뀌지 않는다.
RANK_FIRST = ("rerank.lexical", "retrieve.sparse", "query.expand", "expand.parent")
MISS_FIRST = ("query.expand", "retrieve.sparse", "retrieve.graph", "retrieve.corrective", "retrieve.adaptive")
LAST = ("query.decompose", "query.context")


def order_techniques(evidence: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """규칙 후보를 실패 종류에 맞는 순서로 놓는다. 값만 바꾸는 후보는 앞선 두 기술 다음에 둔다."""
    recalls = [c["scores"].get("recall") for c in evidence["cases"] if c["stage"] == "retrieval"]
    missed = sum(x is not None and x < 1 for x in recalls)
    first = MISS_FIRST if missed * 2 > len(recalls) else RANK_FIRST
    order = [*first, *(t for t in (*RANK_FIRST, *MISS_FIRST) if t not in first), *LAST]

    def rank(c: dict[str, Any]) -> float:
        technique = c.get("technique")
        return order.index(technique) if technique in order else 1.5

    return sorted(candidates, key=rank)


def rule_statements(evidence: dict[str, Any], stages: list[str]) -> list[dict[str, Any]]:
    """관측된 원인마다 가설 하나. 문장은 실패 분류표에서 그대로 만든다."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for case in evidence["cases"]:
        if case["stage"] in stages:
            label = case["cause_label"] or ("원인 미관측" if evidence["external"] else "지표 미달")
            groups.setdefault((case["stage"], label), []).append(case)
    ordered = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    return [
        {
            "statement": (
                f"{label}: 실패 {evidence['failed']}문항 중 {len(members)}문항. {members[0]['note'] or ''}".strip()
            ),
            "stage": stage,
            "cases": [c["ref"] for c in members][:12],
        }
        for (stage, label), members in ordered[:4]
    ]


def mock_reply(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """규격 확인용 고정 응답. 판단이 아니라 목록의 앞쪽을 기계적으로 고른다."""
    note = "Mock 응답이에요. 모델의 판단이 아니에요."
    if kind == "goal":
        return {"task": "general", "priority": "balanced", "constraints": [], "risks": [], "rationale": note}
    if kind == "design":
        return {"picks": [{"candidate": c["id"], "reason": note} for c in data["candidates"][: data["limit"]]]}
    first = data["failures"][0]
    out: dict[str, Any] = {"statement": note, "stage": first["stage"], "cases": [first["ref"]]}
    if kind == "diagnosis":
        return {"hypotheses": [out]}
    found = []
    for option in data["options"]:
        if option["stage"] != first["stage"]:
            continue
        value: Any = None
        if "choices" in option:
            value = next(c for c in option["choices"] if c != option["current"])
        elif "min" in option:
            value = min(option["max"], max(option["min"], option["current"] * 2 or 1))
            if value == option["current"]:
                continue
        found.append({**out, "changes": [{"option": option["id"], "value": value}]})
    return {"hypotheses": found[: data["limit"]]}
