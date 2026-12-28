"""Failure Graph 경량판 배선 — 평가 결과 → 실패 4태그 진단 → 승인한 프리셋 재실행 → Before/After 영수증.

`runtime/failure_diagnose.py`(PR #20)의 순수 함수는 그대로 두고, 평가 결과(`CaseResultRow`)를
`CaseObservation`으로 옮겨 담는 어댑터와 재실행·영수증 API 서비스만 둔다.

- 분류·diff·영수증 계산은 모두 `runtime.failure_diagnose`가 한다(새 추측 로직 없음).
- 이 서비스는 평가가 이미 기록한 관측값만 옮긴다: 기대 근거·top-k 후보·답변 상태·평가 지표·
  인용된 표 셀 신뢰도(`evidence_dna.cells`)·독해 게이트 판정(`evidence_dna.gate`).
  기록이 없는 값은 비워 두고 태그를 지어내지 않는다.
- 재실행은 기존 파이프라인 버전을 바꾸지 않고 온라인 파라미터만 바꾼 새 버전을 만들어
  같은 평가셋·같은 문항으로 평가 Job을 제출한다. 파이프라인 버전 설정에 실제로 있는 값
  (retrieve.k, answer.evidence_k, reader_gate.*)만 적용한다. 표 깨짐은 설정이 아니라 자료를 고치는 일이라
  `table_recovery`가 따로 맡는다: 보류된 수식 칸을 로컬에서 다시 계산해 읽은 새 자료 버전을 만든다.
  바꿔도 결과가 같을 제안(예: 검색기 하나에서 후보만 더 찾기)이나 모델이 없는 제안은 이유를 돌려주고 실행하지 않는다.
  유료 외부 호출이 필요한 재실행은 차단한다.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..adapters import parsers
from ..domain.schemas import Locator
from ..errors import DomainError
from ..runtime import failure_diagnose as fd
from ..runtime.nodes import REGISTRY, validate_spec
from ..storage.files import FileStore
from ..storage.models_data import (
    CaseResultRow,
    DocumentRevision,
    EvalCaseRow,
    EvaluationRow,
    Job,
    Pipeline,
    PipelineVersion,
)
from . import evaluations, jobs, pipelines, sources
from .pipelines import parse_spec

# 평가 "통과" 판정에 쓰는 하드 지표. 상태가 scored이고 값이 1 미만이면 실패로 본다.
# (ndcg·answer_exact_match 같은 순위·표현 비교 지표는 통과/실패를 가르지 않는다 — 제품 계약의 품질 검토 항목)
PASS_METRICS: tuple[str, ...] = ("recall", "abstention_accuracy", "citation_validity")

# 지금 파이프라인 버전 설정에 실제로 있어 자동 적용할 수 있는 프리셋 경로.
# path → (노드 타입 접두, 파라미터 이름)
WIRED_PATHS: dict[str, tuple[str, str]] = {
    "retrieve.k": ("retrieve.", "k"),
    "answer.evidence_k": ("answer.", "evidence_k"),
    "reader_gate.enabled": ("answer.", "reader_gate"),
    "reader_gate.threshold": ("answer.", "reader_threshold"),
}
# 후보를 더 찾아도 앞 순위가 바뀌지 않는 검색기. 하나만 쓰고 뒤에 순위를 바꾸는 단계가 없으면 결과가 같다.
PLAIN_RETRIEVERS = {"retrieve.bm25", "retrieve.sparse", "retrieve.dense"}
RERANKING = ("fuse.", "rerank.", "filter.")

BLOCKER_TEXT = {
    "PRESET_NOT_WIRED": "아직 지원하지 않는 수정이에요",
    "NODE_MISSING": "이 구성에는 바꿀 단계가 없어요",
    "VALUE_OUT_OF_RANGE": "제안한 값이 허용 범위를 넘어요",
    "NO_EFFECT": "후보를 더 찾아도 상위 결과가 바뀌지 않아요",
    "MODEL_MISSING": pipelines.READER_NEEDED,
}


# ---------------------------------------------------------------- 평가 결과 → CaseObservation


def _evaluated_input(row: CaseResultRow, case: EvalCaseRow | None) -> dict[str, Any]:
    evaluated = row.diagnosis.get("evaluated_input") if isinstance(row.diagnosis, dict) else None
    if isinstance(evaluated, dict) and evaluated:
        return evaluated
    return evaluations.case_input_snapshot(case) if case is not None else {}


def _gate_of(row: CaseResultRow) -> tuple[bool | None, float | None, float | None]:
    """독해 게이트 판정(기록됐을 때만). 점수가 매겨지지 않은 닫힘은 문턱 과민으로 보지 않는다."""
    dna = row.diagnosis.get("evidence_dna") if isinstance(row.diagnosis, dict) else None
    gate = dna.get("gate") if isinstance(dna, dict) else None
    if not isinstance(gate, dict) or gate.get("enabled") is not True or gate.get("scored") is not True:
        return None, None, None
    open_ = gate.get("open")
    if not isinstance(open_, bool):
        return None, None, None
    score = gate.get("score")
    threshold = gate.get("threshold")
    score = float(score) if isinstance(score, int | float) and not isinstance(score, bool) else None
    threshold = float(threshold) if isinstance(threshold, int | float) and not isinstance(threshold, bool) else None
    return open_, score, threshold


def _table_parse_of(row: CaseResultRow) -> str | None:
    """인용된 표 셀의 신뢰도 기록만 읽는다. 기록이 없으면 None(손상 여부를 지어내지 않는다)."""
    dna = row.diagnosis.get("evidence_dna") if isinstance(row.diagnosis, dict) else None
    cells = dna.get("cells") if isinstance(dna, dict) else None
    if not isinstance(cells, dict):
        return None
    total = cells.get("total")
    if not isinstance(total, int) or total <= 0:
        return None
    # 인용한 청크에 보류 셀이 있다는 사실만으로는 표가 깨졌다고 보지 않는다. 답에 필요한 셀이 가려졌을 때만 센다.
    review = cells.get("review_in_answer", cells.get("needs_human_review"))
    review = review if isinstance(review, int) else 0
    return "low_confidence" if review > 0 else "ok"


def _failed_by_metrics(values: Mapping[str, Any]) -> bool:
    for metric in PASS_METRICS:
        v = values.get(metric)
        if not isinstance(v, dict) or v.get("status") != "scored":
            continue
        value = v.get("value")
        if isinstance(value, int | float) and not isinstance(value, bool) and value < 1:
            return True
    return False


def _passed(row: CaseResultRow, evaluated: Mapping[str, Any], answer_status: str | None) -> bool:
    if row.failed or answer_status == "error":
        return False
    if row.cause:
        return False
    if _failed_by_metrics(row.values or {}):
        return False
    answerable = evaluated.get("answerable", True)
    if answerable is False and answer_status == "answered":
        return False
    return not (answerable is True and answer_status == "abstained")


def observation_from_result(row: CaseResultRow, case: EvalCaseRow | None, *, k: int) -> fd.CaseObservation:
    """평가 문항 결과 하나를 CaseObservation으로 옮긴다.

    gold와 후보는 원문 위치(Locator)로 맞춘다: 기대 근거마다 `gold:{i}` ID를 주고,
    후보가 앞에서부터 아직 못 찾은 기대 근거와 겹치면(1자 이상, Locator.matches) 그 ID를 쓴다.
    이는 Recall 계산(runtime.metrics.relevance)과 같은 일대일 매칭 규칙이다.
    """
    evaluated = _evaluated_input(row, case)
    raw_gold = evaluated.get("gold_locators") or []
    golds = [Locator.model_validate(g) for g in raw_gold]
    gold_ids = [f"gold:{i}" for i in range(len(golds))]
    found: set[int] = set()
    retrieved: list[str] = []
    for idx, cand in enumerate(row.candidates or []):
        hit: int | None = None
        locator = cand.get("locator") if isinstance(cand, dict) else None
        if isinstance(locator, dict):
            try:
                cand_loc = Locator.model_validate(locator)
            except ValidationError:
                cand_loc = None
            if cand_loc is not None:
                for gi, gold in enumerate(golds):
                    if gi not in found and gold.matches(cand_loc):
                        hit = gi
                        found.add(gi)
                        break
        if hit is not None:
            retrieved.append(gold_ids[hit])
        else:
            chunk = cand.get("chunk_id") if isinstance(cand, dict) else None
            rank = cand.get("rank") if isinstance(cand, dict) else None
            retrieved.append(f"cand:{chunk or rank or idx}")

    raw_status = row.answer_status if row.answer_status in fd.ANSWER_STATUSES else None
    answer_status = "error" if (row.failed or raw_status == "error") else raw_status
    is_table = evaluated.get("qtype") == "table"
    gate_open, gate_score, gate_threshold = _gate_of(row)
    return fd.CaseObservation(
        case_id=row.case_id,
        question=str(evaluated.get("question") or ""),
        answerable=bool(evaluated.get("answerable", True)),
        gold_ids=gold_ids,
        retrieved_ids=retrieved,
        top_k=k,
        answer_status=answer_status,
        passed=_passed(row, evaluated, answer_status),
        is_table=is_table,
        table_parse=_table_parse_of(row) if is_table else None,
        gate_open=gate_open,
        gate_score=gate_score,
        gate_threshold=gate_threshold,
    )


def observations_of(s: Session, ev: EvaluationRow) -> list[fd.CaseObservation]:
    """평가 하나의 문항 결과를 문항 순서(seq)대로 옮긴 목록. 아직 실행하지 않은 문항은 없다고 본다."""
    cases = {c.id: c for c in s.scalars(select(EvalCaseRow).where(EvalCaseRow.id.in_(ev.case_ids)))}
    return [observation_from_result(row, cases.get(row.case_id), k=ev.k) for row in evaluations.results_of(s, ev.id)]


# ---------------------------------------------------------------- 현재 파라미터·적용 가능성


def _same_value(values: list[Any]) -> tuple[bool, Any]:
    if not values:
        return False, None
    first = values[0]
    return all(v == first for v in values), first


def current_params(spec: Mapping[str, Any] | None, rows: list[CaseResultRow]) -> dict[str, Any]:
    """프리셋의 from 값을 채울 '지금 버전의 실제 값'. 알 수 없는 값은 넣지 않는다."""
    out: dict[str, Any] = {}
    nodes = list((spec or {}).get("nodes") or []) if isinstance(spec, Mapping) else []
    retr = [n for n in nodes if isinstance(n, dict) and str(n.get("type", "")).startswith("retrieve.")]
    retr_k = [(n.get("params") or {}).get("k") for n in retr if isinstance((n.get("params") or {}).get("k"), int)]
    ok, value = _same_value(retr_k)
    if ok:
        out["retrieve.k"] = value
    answers = [n for n in nodes if isinstance(n, dict) and str(n.get("type", "")).startswith("answer.")]
    ev_k = [
        (n.get("params") or {}).get("evidence_k")
        for n in answers
        if isinstance((n.get("params") or {}).get("evidence_k"), int)
    ]
    ok, value = _same_value(ev_k)
    if ok:
        out["answer.evidence_k"] = value

    gates_set = [(n.get("params") or {}).get("reader_gate") for n in answers]
    if answers:
        active_languages = [g for g in gates_set if isinstance(g, str) and g != "off"]
        out["reader_gate.enabled"] = bool(active_languages)
        if active_languages:
            out["reader_gate.language"] = active_languages[0]

    # 문턱처럼 실행할 때 정해지는 값은 평가 문항의 Evidence DNA 기록에서 지난 실행에 실제로 쓰인 값만 읽는다.
    gates: list[dict[str, Any]] = []
    for row in rows:
        dna = row.diagnosis.get("evidence_dna") if isinstance(row.diagnosis, dict) else None
        gate = dna.get("gate") if isinstance(dna, dict) else None
        if isinstance(gate, dict) and isinstance(gate.get("enabled"), bool):
            gates.append(gate)
    if gates:
        out["reader_gate.enabled"] = any(g["enabled"] for g in gates)
        active = next((g for g in gates if g["enabled"]), None)
        if active is not None:
            language = active.get("language")
            if isinstance(language, str) and language.strip():
                out["reader_gate.language"] = language.strip()
            threshold = active.get("threshold")
            if isinstance(threshold, int | float) and not isinstance(threshold, bool):
                out["reader_gate.threshold"] = float(threshold)
    return out


def _question_language(observations: list[fd.CaseObservation], case_ids: list[str]) -> str:
    """켤 Reader Gate의 언어. 해당 문항의 질문에 한글이 더 많으면 한국어 모델을 쓴다."""
    wanted = set(case_ids)
    questions = [o.question for o in observations if o.case_id in wanted]
    korean = sum(any("가" <= ch <= "힣" for ch in q) for q in questions)
    return "ko" if korean * 2 >= len(questions) else "en"


def _deeper_search_can_help(spec_raw: Mapping[str, Any], k: int) -> bool:
    """후보 수(retrieve.k)를 늘리면 상위 k개가 달라질 수 있는 구성인가."""
    online = set((spec_raw.get("lanes") or {}).get("online") or [])
    nodes = [n for n in spec_raw.get("nodes") or [] if isinstance(n, dict) and n.get("id") in online]
    retrievers = [n for n in nodes if str(n.get("type", "")).startswith("retrieve.")]
    if len(retrievers) != 1 or retrievers[0].get("type") not in PLAIN_RETRIEVERS:
        return True
    if any(str(n.get("type", "")).startswith(RERANKING) for n in nodes):
        return True
    depth = params_of_raw(retrievers[0]).get("k")
    return isinstance(depth, int) and depth < k


def params_of_raw(node: Mapping[str, Any]) -> dict[str, Any]:
    """노드에 적힌 값에 기본값을 채운다. 알 수 없는 노드면 적힌 값만."""
    raw = dict(node.get("params") or {})
    ntype = str(node.get("type", ""))
    try:
        return REGISTRY[ntype].params.model_validate(raw).model_dump() if ntype in REGISTRY else raw
    except ValidationError:
        return raw


def _apply_changes(
    spec_raw: Mapping[str, Any], changes: list[dict[str, Any]], language: str = "ko"
) -> tuple[dict[str, Any], list[str], list[dict[str, str]]]:
    """프리셋 changes를 파이프라인 spec 사본에 적용한다. (새 spec, 바뀐 노드 id, 적용 불가 사유)."""
    raw = copy.deepcopy(dict(spec_raw))
    nodes = raw.get("nodes") or []
    touched: list[str] = []
    blockers: list[dict[str, str]] = []
    for change in changes:
        path = str(change.get("path", ""))
        wired = WIRED_PATHS.get(path)
        if wired is None:
            blockers.append({"code": "PRESET_NOT_WIRED", "path": path})
            continue
        prefix, param = wired
        targets = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("type", ""))
            fields = REGISTRY[ntype].params.model_fields if ntype in REGISTRY else {}
            if ntype.startswith(prefix) and param in fields:
                targets.append(node)
        if not targets:
            blockers.append({"code": "NODE_MISSING", "path": path})
            continue
        for node in targets:
            # 화면의 '켜기'는 노드에서 언어별 모델을 고르는 값이다.
            value = language if path == "reader_gate.enabled" and change.get("to") is True else change.get("to")
            trial = {**(node.get("params") or {}), param: value}
            try:
                REGISTRY[str(node["type"])].params.model_validate(trial)
            except ValidationError:
                blockers.append({"code": "VALUE_OUT_OF_RANGE", "path": path})
                break
            node["params"] = trial
            nid = str(node.get("id"))
            if nid not in touched:
                touched.append(nid)
    return raw, touched, blockers


def _applicability(
    spec_raw: Mapping[str, Any] | None, changes: list[dict[str, Any]], language: str = "ko", k: int | None = None
) -> tuple[bool, list[str], list[dict[str, str]]]:
    if not isinstance(spec_raw, Mapping):
        return False, [], [{"code": "NODE_MISSING", "path": str(changes[0].get("path", "")) if changes else ""}]
    raw, touched, blockers = _apply_changes(spec_raw, changes, language)
    if blockers:
        return False, touched, blockers
    paths = [str(c.get("path", "")) for c in changes]
    if "retrieve.k" in paths and k is not None and not _deeper_search_can_help(spec_raw, k):
        return False, touched, [{"code": "NO_EFFECT", "path": "retrieve.k"}]
    if any(p.startswith("reader_gate.") for p in paths) and not pipelines.reader_ready(language):
        return False, touched, [{"code": "MODEL_MISSING", "path": paths[0]}]
    try:
        spec = parse_spec(raw)
    except DomainError:
        return False, touched, [{"code": "VALUE_OUT_OF_RANGE", "path": str(changes[0].get("path", ""))}]
    if validate_spec(spec):
        return False, touched, [{"code": "VALUE_OUT_OF_RANGE", "path": str(changes[0].get("path", ""))}]
    return True, touched, []


# ---------------------------------------------------------------- 진단


def version_of(s: Session, ev: EvaluationRow) -> PipelineVersion | None:
    return s.get(PipelineVersion, ev.target) if ev.target else None


def linked_reruns(s: Session, pid: str, eid: str) -> list[EvaluationRow]:
    rows = s.scalars(
        select(EvaluationRow).where(EvaluationRow.project_id == pid).order_by(EvaluationRow.created_at.desc())
    ).all()
    linked = []
    for e in rows:
        fix = e.preflight.get("failure_fix") if isinstance(e.preflight, dict) else None
        if isinstance(fix, dict) and fix.get("source_evaluation_id") == eid:
            linked.append(e)
    return linked


def rerun_status(s: Session, e: EvaluationRow) -> str:
    """completed: 모든 문항 실행 · running: 진행 중 · stopped: 취소·실패·중단으로 더 실행되지 않음."""
    if e.ended_at is not None:
        return "completed"
    job = s.get(Job, e.job_id) if e.job_id else None
    return "running" if job is not None and job.status not in jobs.TERMINAL else "stopped"


def _rerun_out(s: Session, e: EvaluationRow) -> dict[str, Any]:
    fix = e.preflight.get("failure_fix") or {}
    return {
        "evaluation_id": e.id,
        "job_id": e.job_id,
        "tag": fix.get("tag"),
        "label": fix.get("label"),
        "preset_label": fix.get("preset_label"),
        "changes": fix.get("changes") or [],
        "applied_nodes": fix.get("applied_nodes") or [],
        "version_id": fix.get("version_id"),
        "version_seq": fix.get("version_seq"),
        "status": rerun_status(s, e),
        "executed": len(evaluations.results_of(s, e.id)),
        "total": len(e.case_ids),
        "created_at": e.created_at,
        "ended_at": e.ended_at,
    }


def diagnosis(s: Session, pid: str, eid: str) -> dict[str, Any]:
    """평가 하나의 실패 4태그 진단·프리셋 diff·자동 적용 가능성."""
    ev = evaluations.get_evaluation(s, pid, eid)
    rows = evaluations.results_of(s, ev.id)
    observations = observations_of(s, ev)
    version = version_of(s, ev)
    params = current_params(version.spec if version is not None else None, rows)
    result = fd.diagnose_run(ev.id, observations, current_params=params)

    spec_raw = version.spec if version is not None else None
    has_answer = "answer.evidence_k" in params or "reader_gate.enabled" in params
    plan: list[dict[str, Any]] = []
    for item in result["fix_plan"]:
        preset = item["preset"]
        if not has_answer:  # 검색만 하는 구성에는 근거 수를 바꿀 답변 노드가 없다
            preset = {**preset, "changes": [c for c in preset["changes"] if c["path"] != "answer.evidence_k"]}
        language = str(params.get("reader_gate.language") or _question_language(observations, item["case_ids"]))
        applicable, touched, blockers = _applicability(spec_raw, preset["changes"], language, ev.k)
        plan.append(
            {
                **item,
                "preset": preset,
                "language": language,
                "applicable": applicable,
                "apply_blockers": blockers,
                "target_nodes": touched,
            }
        )
    result["fix_plan"] = plan
    try:
        eligible(s, ev)
        result["rerun_blocker"] = None
    except DomainError as exc:
        result["rerun_blocker"] = {"code": exc.code, "message": exc.message}
    result["evaluation_id"] = ev.id
    result["current_params"] = params
    result["param_sources"] = {
        "retrieve.k": "pipeline_version" if "retrieve.k" in params else "unknown",
        "answer.evidence_k": "pipeline_version" if "answer.evidence_k" in params else "unknown",
        "reader_gate": "pipeline_version" if "reader_gate.enabled" in params else "unknown",
        "table_recovery": "unknown",
    }
    # 문항 하나에서 시작한 원인 확인 실험(tag 없음)은 문항 화면에 따로 보인다.
    linked = [e for e in linked_reruns(s, pid, ev.id) if e.preflight["failure_fix"].get("tag")]
    result["latest_rerun"] = _rerun_out(s, linked[0]) if linked else None
    return result


# ---------------------------------------------------------------- 깨진 표 다시 읽기(로컬, 외부 호출 없음)

MAX_RECOVERY_DOCS = 10
FILL = {"xlsx_fill_formulas": True}


def _held(result: parsers.ParseResult) -> dict[str, str]:
    """사람 검토로 보류된 칸: '시트!주소' → 화면에 보일 글."""
    return {
        f"{b.meta.get('sheet')}!{c['address']}": str(c["part"])
        for b in result.blocks
        for c in b.meta.get("cells") or []
        if c.get("needs_human_review")
    }


def table_recovery(s: Session, files: FileStore, pid: str, eid: str, *, confirmed: bool) -> dict[str, Any]:
    """표 깨짐 문항이 읽은 엑셀을 메모리에서 다시 읽어 채워지는 칸을 보여 준다. 승인하면 새 자료 버전을 만든다.

    기존 자료 버전과 평가는 그대로 둔다. 직접 계산한 값은 답에 쓰되 검증됨으로 올리지 않는다."""
    ev = evaluations.get_evaluation(s, pid, eid)
    broken = {
        o.case_id
        for o in observations_of(s, ev)
        if (found := fd.classify_case(o)).failed and found.tag == "table_parse_broken"
    }
    ids: dict[str, None] = {}
    for row in evaluations.results_of(s, ev.id):
        if row.case_id in broken:
            for cand in row.candidates or []:
                locator = cand.get("locator") if isinstance(cand, dict) else None
                if isinstance(locator, dict) and locator.get("document_id"):
                    ids.setdefault(str(locator["document_id"]))
    documents: list[dict[str, Any]] = []
    for doc_id in list(ids)[:MAX_RECOVERY_DOCS]:
        try:
            doc = sources.get_document(s, pid, doc_id)
        except DomainError:
            continue  # 평가한 뒤 지운 자료
        rev = s.get(DocumentRevision, doc.current_revision_id or "")
        if rev is None or rev.kind != "xlsx" or rev.parse_status != "parsed":
            continue
        data = files.get(pid, rev.storage_key.split("/", 2)[2])
        try:
            before = _held(parsers.parse(rev.kind, data, rev.parse_options))
            again = parsers.parse(rev.kind, data, {**(rev.parse_options or {}), **FILL})
        except parsers.ParseError:
            continue
        after = _held(again)
        parts = {
            f"{b.meta.get('sheet')}!{c['address']}": str(c["part"])
            for b in again.blocks
            for c in b.meta.get("cells") or []
        }
        filled = [name for name in before if name not in after]
        if before:
            documents.append(
                {
                    "document_id": doc.id,
                    "name": doc.name,
                    "held": len(before),
                    "filled": len(filled),
                    "cells": [{"address": n, "before": before[n], "after": parts.get(n)} for n in filled[:20]],
                }
            )
    targets = [d for d in documents if d["filled"]]
    started: list[str] = []
    if confirmed:
        if not targets:
            raise DomainError(
                "TABLE_RECOVERY_EMPTY",
                "다시 읽어도 채울 수 있는 칸이 없어요. Excel에서 다시 계산해 저장한 뒤 올려 주세요",
            )
        started = [sources.reparse(s, pid, d["document_id"], dict(FILL)) for d in targets]
    return {"evaluation_id": ev.id, "cases": len(broken), "documents": documents, "job_ids": started}


# ---------------------------------------------------------------- 승인한 프리셋으로 같은 질문셋 재실행


def eligible(s: Session, ev: EvaluationRow) -> None:
    rows = evaluations.results_of(s, ev.id)
    if ev.ended_at is None:
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "완료된 평가만 수정 재실행할 수 있어요", status_code=409)
    if len(rows) != len(ev.case_ids) or len(rows) == 0:
        raise DomainError(
            "FIX_RERUN_NOT_ELIGIBLE", "모든 문항이 실행된 평가만 수정 재실행할 수 있어요", status_code=409
        )
    conditions = ev.preflight.get("conditions") or {}
    if conditions.get("external"):
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "외부 RAG 평가는 이 화면에서 재실행할 수 없어요", status_code=409)
    if ev.split == "test":
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "최종 test 평가는 다시 실행할 수 없어요", status_code=409)
    if s.info.get("remote"):
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "수정 재실행은 로컬 실행에서만 지원해요", status_code=409)


def _replay_body(ev: EvaluationRow, version_id: str) -> dict[str, Any]:
    conditions = ev.preflight.get("conditions") or {}
    body: dict[str, Any] = {
        "dataset_id": conditions.get("dataset_id", ev.dataset_id),
        "split": conditions.get("split", ev.split),
        "mode": conditions.get("mode", ev.mode),
        "k": conditions.get("k", ev.k),
        "metrics": conditions.get("metrics", ev.metrics),
        "limits": conditions.get("limits", ev.limits),
        "execution_cache": bool(conditions.get("execution_cache")),
        "execution_cache_persistent": bool(conditions.get("execution_cache_persistent")),
        "version_id": version_id,
    }
    if conditions.get("judge"):
        body["judge"] = conditions["judge"]
    return body


def rerun(s: Session, pid: str, eid: str, body: dict[str, Any]) -> dict[str, Any]:
    """승인한 태그의 프리셋 diff를 새 파이프라인 버전에 적용해 같은 문항으로 평가 Job을 제출한다.

    - 현재 활성 버전·기존 버전은 바꾸지 않는다(새 버전은 비활성 후보).
    - 유료 외부 호출이 필요한 조건이면 차단한다(이 평가 화면의 재실행은 무료 로컬 경로만).
    """
    if body.get("confirmed") is not True:
        raise DomainError("CONFIRM_REQUIRED", "제안한 diff를 확인하고 승인해야 실행할 수 있어요", status_code=422)
    tag = body.get("tag")
    if tag not in fd.TAGS:
        raise DomainError("VALIDATION_ERROR", "알 수 없는 실패 태그예요", status_code=422)
    ev = evaluations.get_evaluation(s, pid, eid)
    eligible(s, ev)
    version = version_of(s, ev)
    if version is None:
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "평가 대상 파이프라인 버전을 찾을 수 없어요", status_code=409)

    diag = diagnosis(s, pid, eid)
    item = next((x for x in diag["fix_plan"] if x["tag"] == tag), None)
    if item is None:
        raise DomainError(
            "VALIDATION_ERROR", "이 평가에는 해당 실패 태그가 없어 프리셋을 적용할 수 없어요", status_code=422
        )
    if not item["applicable"]:
        reasons = " · ".join(dict.fromkeys(BLOCKER_TEXT[b["code"]] for b in item["apply_blockers"]))
        raise DomainError(
            "FIX_NOT_APPLICABLE",
            f"이 수정은 지금 적용할 수 없어요: {reasons}",
            status_code=409,
            details={"blockers": item["apply_blockers"]},
        )
    if diag["latest_rerun"] and diag["latest_rerun"]["status"] == "running":
        raise DomainError(
            "FIX_RERUN_IN_PROGRESS",
            "이 평가의 수정 재실행이 아직 진행 중이에요 — 끝난 뒤 영수증을 확인하세요",
            status_code=409,
            details={"evaluation_id": diag["latest_rerun"]["evaluation_id"]},
        )

    raw, touched, _ = _apply_changes(version.spec, item["preset"]["changes"], item["language"])
    fix = {
        "tag": item["tag"],
        "label": item["label"],
        "preset_id": item["preset"]["id"],
        "preset_label": item["preset"]["label"],
        "changes": item["preset"]["changes"],
        "applied_nodes": touched,
    }
    return launch(s, pid, ev, version, raw, fix, f"실패 원인 수정: {item['label']} → {item['preset']['label']}")


def launch(
    s: Session,
    pid: str,
    ev: EvaluationRow,
    version: PipelineVersion,
    raw: dict[str, Any],
    fix: dict[str, Any],
    note: str,
) -> dict[str, Any]:
    """바꾼 구성을 새 버전으로 만들어 같은 문항으로 다시 평가한다. 색인을 바꾸거나 돈이 드는 재실행은 막는다."""
    spec = parse_spec(raw)
    issues = validate_spec(spec)
    if issues:
        raise DomainError(
            "SPEC_INVALID",
            "수정한 구성이 파이프라인 검증을 통과하지 못했어요",
            status_code=422,
            details={"issues": issues},
        )
    if spec.config_hash("offline") != version.offline_hash:
        raise DomainError(
            "FIX_NOT_APPLICABLE",
            "이 프리셋은 색인을 다시 만들어야 하는 구축 레인 파라미터를 바꿔 자동 재실행할 수 없어요",
            status_code=409,
        )

    pipeline = s.get(Pipeline, version.pipeline_id)
    if pipeline is None or pipeline.project_id != pid:
        raise DomainError("FIX_RERUN_NOT_ELIGIBLE", "평가 대상 파이프라인을 찾을 수 없어요", status_code=409)
    seq = (s.scalar(select(func.max(PipelineVersion.seq)).where(PipelineVersion.pipeline_id == pipeline.id)) or 0) + 1
    new_version = PipelineVersion(
        id=jobs.new_id("plv"),
        project_id=pid,
        pipeline_id=pipeline.id,
        seq=seq,
        spec=raw,
        config_hash=spec.config_hash(),
        offline_hash=spec.config_hash("offline"),
        note=note,
    )
    s.add(new_version)
    s.flush()

    replay = _replay_body(ev, new_version.id)
    try:
        pf = evaluations.preflight(s, pid, replay)
    except DomainError as exc:
        raise DomainError("FIX_RERUN_BLOCKED", exc.message, status_code=409) from exc
    blocks: list[dict[str, Any]] = list(pf["blockers"])
    if list(pf["case_ids"]) != list(ev.case_ids) or (
        ev.preflight.get("case_input_sha256") is not None
        and pf.get("case_input_sha256") != ev.preflight.get("case_input_sha256")
    ):
        blocks.append(
            {
                "code": "FIX_QUESTION_SET_CHANGED",
                "message": "원래 평가와 같은 질문셋이 아니어서 비교할 수 없어요 — 평가셋 문항을 확인하세요",
            }
        )
    if pf["est_cost"] not in (0, 0.0):
        blocks.append(
            {
                "code": "FIX_PAID_BLOCKED",
                "message": "유료 외부 호출이 필요한 재실행은 이 버튼으로 할 수 없어요 — 무료 로컬에서만 재실행해요",
            }
        )
    if blocks:
        raise DomainError(
            "FIX_RERUN_BLOCKED",
            "수정 재실행 전 점검을 통과하지 못했어요: " + " · ".join(str(b.get("message")) for b in blocks),
            status_code=409,
            details={"blockers": blocks},
        )
    try:
        new_ev, job_id = evaluations.create(s, pid, replay)
    except DomainError as exc:
        raise DomainError("FIX_RERUN_BLOCKED", exc.message, status_code=409, details=exc.details) from exc
    new_ev.preflight = {
        **new_ev.preflight,
        "failure_fix": {
            **fix,
            "source_evaluation_id": ev.id,
            "version_id": new_version.id,
            "version_seq": new_version.seq,
        },
    }
    return {
        "evaluation_id": new_ev.id,
        "job_id": job_id,
        "source_evaluation_id": ev.id,
        "tag": fix.get("tag"),
        "changes": fix["changes"],
        "applied_nodes": fix["applied_nodes"],
        "version_id": new_version.id,
        "version_seq": new_version.seq,
    }


# ---------------------------------------------------------------- Before/After 영수증


def receipt(s: Session, pid: str, before_eid: str, after_eid: str) -> dict[str, Any]:
    """같은 질문셋의 두 평가 결과로 Before/After 영수증을 만든다(계산은 runtime.compare_runs)."""
    if before_eid == after_eid:
        raise DomainError("VALIDATION_ERROR", "서로 다른 두 평가를 골라야 영수증을 만들 수 있어요", status_code=422)
    before = evaluations.get_evaluation(s, pid, before_eid)
    after = evaluations.get_evaluation(s, pid, after_eid)
    rows_b = evaluations.results_of(s, before.id)
    rows_a = evaluations.results_of(s, after.id)
    if len(rows_b) != len(before.case_ids) or len(rows_a) != len(after.case_ids):
        raise DomainError(
            "FIX_RECEIPT_INCOMPLETE",
            "두 평가 모두 모든 문항이 실행된 뒤에 영수증을 만들 수 있어요",
            status_code=409,
        )
    obs_b = observations_of(s, before)
    obs_a = observations_of(s, after)
    try:
        rec = fd.compare_runs(fd.RunSnapshot(before.id, obs_b), fd.RunSnapshot(after.id, obs_a))
    except ValueError as exc:
        raise DomainError("FIX_QUESTION_SET_CHANGED", str(exc), status_code=409) from exc
    version_b = version_of(s, before)
    version_a = version_of(s, after)
    params_b = current_params(version_b.spec if version_b else None, rows_b)
    params_a = current_params(version_a.spec if version_a else None, rows_a)
    diag_b = fd.diagnose_run(before.id, obs_b, current_params=params_b)
    diag_a = fd.diagnose_run(after.id, obs_a, current_params=params_a)
    fix = after.preflight.get("failure_fix") if isinstance(after.preflight, dict) else None
    return {
        "schema_version": rec["schema_version"],
        "before_evaluation_id": before.id,
        "after_evaluation_id": after.id,
        "fix": fix,
        "receipt": rec,
        "before": {
            "passed": diag_b["passed"],
            "failed": diag_b["failed"],
            "counts": diag_b["counts"],
            "untagged_failures": diag_b["untagged_failures"],
        },
        "after": {
            "passed": diag_a["passed"],
            "failed": diag_a["failed"],
            "counts": diag_a["counts"],
            "untagged_failures": diag_a["untagged_failures"],
        },
    }
