"""17 실패 분석: 관찰 사실·가설·검증 결과를 나누고, 실패를 재현하고, 원인마다 정해 둔 실험 하나를 돌린다.

- 재현은 같은 버전·같은 스냅샷으로 다시 실행해 기록한다. 유료 모델이 필요하면 실행하지 않는다.
- 실험은 온라인 설정 하나만 바꾼 새 버전을 같은 문항으로 다시 평가한다. TEST 분할은 쓸 수 없다.
- 가설이 맞았는지는 재실행 결과로만 판단하고, 원인을 확정하는 것은 사람이다.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..domain.schemas import Locator
from ..errors import DomainError, NotFoundError
from ..runtime import diagnose
from ..runtime import failure_case as fc
from ..runtime import metrics as M
from ..runtime.nodes import REGISTRY, validate_spec
from ..storage.files import FileStore
from ..storage.models_data import CaseResultRow, DocumentRevision, EvalCaseRow, EvaluationRow, RunRow
from . import evaluations, failure_fix, query, region_recovery, sources
from .pipelines import parse_spec

MAX_REPRODUCTIONS = 10


def _case(s: Session, pid: str, eid: str, crid: str) -> tuple[EvaluationRow, CaseResultRow]:
    ev = evaluations.get_evaluation(s, pid, eid)
    row = s.get(CaseResultRow, crid)
    if row is None or row.evaluation_id != ev.id:
        raise NotFoundError("문항 결과")
    return ev, row


def _payload(s: Session, pid: str, run_id: str | None) -> dict[str, Any]:
    run = s.get(RunRow, run_id) if run_id else None
    return run.payload if run is not None and run.project_id == pid else {}


class Reader:
    """원문과 칸을 개정본마다 한 번만 읽는다."""

    def __init__(self, files: FileStore | None, pid: str) -> None:
        self.files, self.pid = files, pid
        self._text: dict[str, str] = {}
        self._blocks: dict[str, list[dict[str, Any]]] = {}
        self._regions: dict[str, dict[int, list[str]] | None] = {}

    def text(self, loc: Locator) -> str:
        if self.files is None:
            return ""
        if loc.revision_id not in self._text:
            self._text[loc.revision_id] = sources.read_text(self.files, self.pid, loc.revision_id)
        return self._text[loc.revision_id][loc.char_start : loc.char_end]

    def cells(self, loc: Locator) -> list[dict[str, Any]]:
        if self.files is None:
            return []
        if loc.revision_id not in self._blocks:
            self._blocks[loc.revision_id] = sources.read_blocks(self.files, self.pid, loc.revision_id)
        return [
            c
            for b in self._blocks[loc.revision_id]
            if b["locator"]["char_start"] < loc.char_end and b["locator"]["char_end"] > loc.char_start
            for c in (b.get("meta") or {}).get("cells") or []
            if isinstance(c, dict)
        ]

    def unread(self, s: Session, gold: list[Locator]) -> list[str] | None:
        """정답 근거 쪽에서 아직 읽지 않은 그림 영역. 분석한 문서가 하나도 없으면 None."""
        if self.files is None:
            return None
        out: list[str] = []
        known = False
        for loc in gold:
            if loc.revision_id not in self._regions:
                rev = s.get(DocumentRevision, loc.revision_id)
                mine = rev is not None and rev.project_id == self.pid
                self._regions[loc.revision_id] = _unread(self.files, self.pid, rev) if rev and mine else None
            pages = self._regions[loc.revision_id]
            if pages is None or loc.page is None:
                continue
            known = True
            out += [r for r in pages.get(loc.page, []) if r not in out]
        return out if known else None


def _unread(files: FileStore, pid: str, rev: DocumentRevision) -> dict[int, list[str]] | None:
    """쪽마다 아직 읽지 않은 그림 영역. 영역 분석을 한 적이 없으면 None."""
    found = region_recovery.saved_analysis(files, pid, rev.sha256) if rev.kind == "pdf" else None
    if found is None:
        return None
    done = ((rev.parse_options or {}).get(region_recovery.OPTION) or {}).get("regions") or []
    return {
        p["page"]: [r["id"] for r in p["regions"] if r["need"] == "image" and r["id"] not in done]
        for p in found["pages"]
    }


def facts(s: Session, pid: str, ev: EvaluationRow, row: CaseResultRow, reader: Reader) -> fc.Facts:
    """평가 결과·실행 기록·원문에서 관찰에 쓸 값을 옮긴다."""
    given = row.diagnosis.get("evaluated_input") or {}
    if not given and (case := s.get(EvalCaseRow, row.case_id)) is not None:
        given = evaluations.case_input_snapshot(case)
    payload = _payload(s, pid, row.run_id)
    run, gen = payload.get("run") or {}, payload.get("generation") or {}
    gold = [Locator.model_validate(g) for g in given.get("gold_locators") or []]
    verdicts = row.diagnosis.get("verdicts") or []
    coverage = row.diagnosis.get("generation_evidence") or {}
    table = gen.get("table") if isinstance(gen.get("table"), dict) else None
    used = [c.get("locator") for c in (table or {}).get("cells") or []]
    placed = bool(used) and all(used)
    spans = [Locator.model_validate(x) for c in run.get("citations") or [] for x in c.get("support") or [c["locator"]]]
    human = row.diagnosis.get("human") or {}
    return fc.Facts(
        question=str(given.get("question") or ""),
        answerable=given.get("answerable") is not False,
        reference=given.get("reference_answer"),
        answer=str(table.get("result") or "") if table else run.get("answer"),
        status=row.answer_status,
        error=row.failure_reason or (run.get("error") or {}).get("code") if row.failed or run.get("error") else None,
        gold_total=len(gold),
        gold_in_snapshot=row.cause != "no_data",
        gold_retrieved=sum(v.get("verdict") == "ok" for v in verdicts),
        gold_supplied=coverage.get("supplied"),
        gold_text="\n".join(reader.text(g) for g in gold).strip() or None,
        gold_cells=[c for g in gold for c in reader.cells(g)],
        cited_gold=any(g.matches(x) for g in gold for x in spans) if gold and spans else None,
        table=table,
        used_gold_cells=sum(any(g.matches(Locator.model_validate(x)) for g in gold) for x in used)
        if placed and gold
        else None,
        guard=gen.get("number_guard") if isinstance(gen.get("number_guard"), dict) else None,
        uncomputed=gen.get("uncomputed"),
        excluded=len(gen.get("excluded_numbers") or []),
        human=human.get("score"),
        unread=reader.unread(s, gold),
    )


# ---------------------------------------------------------------- 실험


def _node_changes(spec: dict[str, Any], prefix: str, param: str, to: Any) -> list[dict[str, Any]]:
    out = []
    for node in spec.get("nodes") or []:
        kind = str(node.get("type", ""))
        if not kind.startswith(prefix) or kind not in REGISTRY or param not in REGISTRY[kind].params.model_fields:
            continue
        now = failure_fix.params_of_raw(node).get(param)
        value = to(now) if callable(to) else to
        if value != now:
            out.append({"node": node["id"], "path": f"{prefix.rstrip('.')}.{param}", "from": now, "to": value})
    return out


def changes_of(name: str, spec: dict[str, Any]) -> list[dict[str, Any]]:
    """실험이 바꿀 값. 이미 그 값이면 빈 목록이다."""
    if name == "table_calc":
        return _node_changes(spec, "answer.", "tables", True)
    if name == "fewer_sentences":
        return _node_changes(spec, "answer.", "max_sentences", 1)
    more = _node_changes(spec, "answer.", "evidence_k", lambda n: min(20, n + 5))
    if name == "more_evidence":
        return more
    return [*_node_changes(spec, "retrieve.", "k", lambda n: min(200, max(40, n * 2))), *more]


def _applied(spec: dict[str, Any], changes: list[dict[str, Any]]) -> dict[str, Any] | None:
    raw = copy.deepcopy(spec)
    nodes = {n["id"]: n for n in raw.get("nodes") or []}
    for c in changes:
        node = nodes[c["node"]]
        node["params"] = {**(node.get("params") or {}), c["path"].split(".")[-1]: c["to"]}
        try:
            REGISTRY[node["type"]].params.model_validate(node["params"])
        except ValidationError:
            return None
    try:
        return None if validate_spec(parse_spec(raw)) else raw
    except DomainError:
        return None


def _blocked(s: Session, ev: EvaluationRow) -> str | None:
    """실험을 돌릴 수 없는 이유 코드."""
    if ev.split == "test":
        return "TEST_SPLIT"
    if s.info.get("remote"):
        return "LOCAL_ONLY"
    if (ev.preflight.get("conditions") or {}).get("external"):
        return "EXTERNAL"
    if ev.ended_at is None:
        return "NOT_FINISHED"
    return None


def options(s: Session, ev: EvaluationRow, cause: str) -> list[dict[str, Any]]:
    version = failure_fix.version_of(s, ev)
    why = _blocked(s, ev)
    out = []
    for name in fc.EXPERIMENTS.get(cause, ()):
        changes = changes_of(name, version.spec) if version is not None else []
        stop = why or ("NO_CHANGE" if not changes or version is None else None)
        if stop is None and version is not None and _applied(version.spec, changes) is None:
            stop = "INVALID"
        out.append({"id": name, "changes": changes, "blocked": stop})
    return out


# ---------------------------------------------------------------- 전후 비교


def measures(s: Session, pid: str, ev: EvaluationRow, reader: Reader) -> dict[str, Any]:
    """평가 하나의 정답·오답·보류·오류 수와 응답 시간·메모리·비용. 재지 못한 값은 None이다."""
    rows = evaluations.results_of(s, ev.id)
    outcomes = {r.case_id: fc.outcome(facts(s, pid, ev, r, reader)) for r in rows}
    count = {k: sum(v == k for v in outcomes.values()) for k in ("right", "mixed", "wrong", "held", "error", "unknown")}
    judged = len(rows) - count["unknown"]
    times = [r.latency_ms for r in rows if r.latency_ms is not None]
    costs = [_payload(s, pid, r.run_id).get("evidence_dna", {}).get("cost") or {} for r in rows]
    known = all(c.get("measured") for c in costs)
    return {
        "evaluation_id": ev.id,
        "total": len(rows),
        "judged": judged,
        **count,
        "accuracy": count["right"] / judged if judged else None,
        "wrong_rate": count["wrong"] / judged if judged else None,
        "held_rate": count["held"] / judged if judged else None,
        "latency_ms": {"p50": M.percentile(times, 0.5), "p95": M.percentile(times, 0.95)},
        "peak_rss_mib": evaluations.resources(rows)["peak_rss_mib"],
        "cost": sum(float(c.get("amount") or 0) for c in costs) if costs and known else None,
        "outcomes": outcomes,
    }


def _verdict(before: str, after: str | None, status: str) -> str:
    if status == "running":
        return "running"
    if status != "completed" or after in (None, "error", "unknown"):
        return "inconclusive"
    if before != "right" and after == "right":
        return "supported"
    return "refuted"


def verifications(
    s: Session, pid: str, ev: EvaluationRow, row: CaseResultRow, reader: Reader, *, detail: bool = True
) -> list[dict[str, Any]]:
    """이 문항에서 시작한 실험의 결과. 가설이 맞았는지와 전체 문항에 미친 영향을 함께 낸다."""
    mine = [
        e
        for e in failure_fix.linked_reruns(s, pid, ev.id)
        if (e.preflight.get("failure_fix") or {}).get("case_result_id") == row.id
    ]
    if not mine:
        return []
    base = measures(s, pid, ev, reader)
    out = []
    for e in mine:
        fix = e.preflight["failure_fix"]
        status = failure_fix.rerun_status(s, e)
        after = measures(s, pid, e, reader) if status == "completed" else None
        was = base["outcomes"].get(row.case_id, "unknown")
        now = after["outcomes"].get(row.case_id) if after else None
        item: dict[str, Any] = {
            "evaluation_id": e.id,
            "cause": fix.get("cause"),
            "experiment": fix.get("experiment"),
            "changes": fix.get("changes") or [],
            "version_seq": fix.get("version_seq"),
            "status": status,
            "verdict": _verdict(was, now, status),
            "case": {"before": was, "after": now},
            "created_at": e.created_at,
        }
        if after and detail:
            pairs = [(base["outcomes"].get(k), v) for k, v in after["outcomes"].items()]
            item["before"] = {k: v for k, v in base.items() if k != "outcomes"}
            item["after"] = {k: v for k, v in after.items() if k != "outcomes"}
            item["improved"] = sum(b != "right" and a == "right" for b, a in pairs)
            item["regressed"] = sum(b == "right" and a != "right" for b, a in pairs)
        out.append(item)
    return out


def analysis(s: Session, files: FileStore | None, pid: str, eid: str, crid: str) -> dict[str, Any]:
    ev, row = _case(s, pid, eid, crid)
    reader = Reader(files, pid)
    f = facts(s, pid, ev, row, reader)
    seen = fc.observe(f)
    checks = verifications(s, pid, ev, row, reader)
    hypotheses = []
    for h in fc.hypothesize(f, seen):
        tried = [c["verdict"] for c in checks if c["cause"] == h["cause"]]
        state = (
            "confirmed"
            if row.confirmed_cause == h["cause"]
            else next((v for v in ("supported", "running", "refuted", "inconclusive") if v in tried), "untested")
        )
        hypotheses.append(
            {
                **h,
                "label": diagnose.CAUSE_LABEL[h["cause"]],
                "state": state,
                "experiments": options(s, ev, h["cause"]),
            }
        )
    return {
        "case_result_id": row.id,
        "evaluation_id": ev.id,
        "run_id": row.run_id,
        "split": ev.split,
        "outcome": fc.outcome(f),
        "observations": [o.out() for o in seen],
        "hypotheses": hypotheses,
        "verifications": checks,
        "reproductions": row.diagnosis.get("reproductions") or [],
        "confirmed_cause": row.confirmed_cause,
    }


def reproduce(s: Session, files: FileStore, pid: str, eid: str, crid: str) -> dict[str, Any]:
    """같은 버전·스냅샷·이전 질문으로 다시 실행해 같은 결과가 나오는지 본다. 유료 모델은 부르지 않는다."""
    ev, row = _case(s, pid, eid, crid)
    if (ev.preflight.get("conditions") or {}).get("external"):
        raise DomainError("REPRODUCE_UNAVAILABLE", "외부 RAG 평가는 여기서 재현할 수 없어요", status_code=409)
    if s.info.get("remote"):
        raise DomainError("REPRODUCE_UNAVAILABLE", "실패 재현은 로컬 실행에서만 지원해요", status_code=409)
    given = row.diagnosis.get("evaluated_input") or {}
    if not given.get("question"):
        raise DomainError("REPRODUCE_UNAVAILABLE", "실행한 질문 기록이 없어 재현할 수 없어요", status_code=409)
    history = ((ev.preflight.get("conversation") or {}).get(row.case_id) or {}).get("history", [])
    out = query.run_query(
        s,
        files,
        pid,
        str(given["question"]),
        version_id=ev.target,
        mode=ev.mode,
        confirm_cost=False,
        group_id=ev.id,
        snapshot_id=ev.snapshot_id,
        history=history,
    )
    old = _payload(s, pid, row.run_id)
    was, now = old.get("run") or {}, out["run"]

    def shown(run: dict[str, Any]) -> list[str]:
        found = [st for st in run.get("stages") or [] if ":answer." not in st["name"]]
        return [c["chunk_id"] for c in found[-1]["candidates"][: ev.k]] if found else []

    def rules(payload: dict[str, Any]) -> Any:
        return (payload.get("generation") or {}).get("answer_rules_version")

    same_answer = was.get("answer") == now.get("answer") and was.get("answer_status") == now.get("answer_status")
    record = {
        "run_id": now["run_id"],
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        # 원래 실행이 오류로 끝나 답이 없으면 견줄 수 없다.
        "same_answer": same_answer if was else None,
        "same_evidence": shown(was) == shown(now) if was else None,
        "answer": now.get("answer"),
        "answer_status": now.get("answer_status"),
        "latency_ms": now.get("latency_ms"),
        "rules_changed": rules(old) != rules(out) if was else None,
    }
    kept = list(row.diagnosis.get("reproductions") or [])
    row.diagnosis = {**row.diagnosis, "reproductions": [record, *kept][:MAX_REPRODUCTIONS]}
    return record


STOP_TEXT = {
    "TEST_SPLIT": "최종 test 문항으로는 개선 실험을 할 수 없어요",
    "LOCAL_ONLY": "개선 실험은 로컬 실행에서만 지원해요",
    "EXTERNAL": "외부 RAG 평가는 여기서 실험할 수 없어요",
    "NOT_FINISHED": "평가가 끝난 뒤 실험할 수 있어요",
    "NO_CHANGE": "이 구성에는 바꿀 값이 없어요",
    "INVALID": "바꾼 구성이 검증을 통과하지 못했어요",
}


def experiment(s: Session, pid: str, eid: str, crid: str, body: dict[str, Any]) -> dict[str, Any]:
    """가설 하나를 확인하는 실험. 설정 하나를 바꾼 새 버전을 같은 문항 전체로 다시 평가한다."""
    ev, row = _case(s, pid, eid, crid)
    cause, name = body.get("cause"), body.get("experiment")
    if not isinstance(cause, str) or name not in fc.EXPERIMENTS.get(cause, ()):
        raise DomainError("VALIDATION_ERROR", "이 원인에 정해 둔 실험이 아니에요", status_code=422)
    if body.get("confirmed") is not True:
        raise DomainError("CONFIRM_REQUIRED", "바뀌는 값을 확인하고 승인해야 실행할 수 있어요", status_code=422)
    option = next(o for o in options(s, ev, cause) if o["id"] == name)
    if option["blocked"]:
        raise DomainError("EXPERIMENT_BLOCKED", STOP_TEXT[option["blocked"]], status_code=409)
    failure_fix.eligible(s, ev)
    version = failure_fix.version_of(s, ev)
    raw = _applied(version.spec, option["changes"]) if version is not None else None
    if version is None or raw is None:
        raise DomainError("EXPERIMENT_BLOCKED", STOP_TEXT["INVALID"], status_code=409)
    if any(failure_fix.rerun_status(s, e) == "running" for e in failure_fix.linked_reruns(s, pid, ev.id)):
        raise DomainError(
            "FIX_RERUN_IN_PROGRESS",
            "이 평가의 수정 재실행이 아직 진행 중이에요 — 끝난 뒤 영수증을 확인하세요",
            status_code=409,
        )
    fix = {
        "cause": cause,
        "experiment": name,
        "case_result_id": row.id,
        "label": diagnose.CAUSE_LABEL[cause],
        "changes": option["changes"],
        "applied_nodes": list(dict.fromkeys(c["node"] for c in option["changes"])),
    }
    return failure_fix.launch(s, pid, ev, version, raw, fix, f"원인 확인 실험: {diagnose.CAUSE_LABEL[cause]}")


def breakdown(s: Session, files: FileStore | None, pid: str, eid: str) -> dict[str, Any]:
    """평가 전체의 문항별 결과와 첫 번째 가설. 사람이 확정한 원인은 가설과 따로 센다."""
    ev = evaluations.get_evaluation(s, pid, eid)
    reader = Reader(files, pid)
    items, causes = [], {}
    for row in evaluations.results_of(s, ev.id):
        f = facts(s, pid, ev, row, reader)
        result = fc.outcome(f)
        first = next(iter(fc.hypothesize(f, fc.observe(f))), None)
        cause = first["cause"] if first else None
        if result not in ("right", "unknown"):
            slot = causes.setdefault(cause or "undetermined", {"count": 0, "confirmed": 0})
            slot["count"] += 1
            slot["confirmed"] += bool(row.confirmed_cause)
        items.append(
            {
                "id": row.id,
                "seq": row.seq,
                "question": f.question,
                "outcome": result,
                "cause": cause,
                "confirmed_cause": row.confirmed_cause,
            }
        )
    total = {k: sum(i["outcome"] == k for i in items) for k in ("right", "wrong", "held", "error", "unknown")}
    ranked = dict(sorted(causes.items(), key=lambda kv: -kv[1]["count"]))
    return {"evaluation_id": ev.id, "split": ev.split, "outcomes": total, "causes": ranked, "items": items}
