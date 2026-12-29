"""P4-06 작업 도구: 복습 문제, 주장 근거 추적, 구성 점검, 요구사항 정리.

- 역할로 막지 않는다. 역할은 추천 순서에만 쓴다.
- 모델과 외부 서비스를 부르지 않는다. 자료에 적힌 문장과 실제 평가 기록만 쓴다.
- 결과 항목은 모두 원문 위치와 해시를 가진다. 근거가 없는 것은 결과가 아니라 held에 이유와 함께 남긴다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.workspace import Attempt, ClaimsInput, NeedsInput, PipelineInput, PracticeInput
from ..errors import DomainError, NotFoundError
from ..runtime import answer_match, material_profile, question_design
from ..runtime.generate import ANSWER_RULES_VERSION, INJECTION
from ..runtime.tokenize import get_tokenizer
from ..storage.files import FileStore
from ..storage.models_data import (
    Dataset,
    Document,
    DocumentRevision,
    EvalCaseRow,
    EvaluationRow,
    Job,
    PipelineVersion,
    ToolRun,
)
from . import (
    adoption,
    auto_evaluation,
    datasets,
    evaluations,
    final_test,
    jobs,
    pipelines,
    snapshots,
    source_analysis,
    sources,
    versions,
)
from .projects import get_project

KIND = "tool.run"
VERSION = "1"
MAX_ITEMS = 60
CLOSE = 0.6  # 주장의 낱말 가운데 이만큼 들어 있는 문장은 사람이 볼 만하다
INPUTS: dict[str, type[BaseModel]] = {
    "practice": PracticeInput,
    "claims": ClaimsInput,
    "pipeline": PipelineInput,
    "needs": NeedsInput,
}
ROLES = {
    "practice": ("student", "teacher"),
    "claims": ("researcher", "teacher", "worker"),
    "pipeline": ("developer",),
    "needs": ("designer_pm",),
}
_SENTENCE = re.compile(r"(?:[^.!?。\n]|[.](?=\d))+[.!?。]?")
_END = re.compile(r"\s*(?:입니다|이에요|예요|이다|임)?\s*[.。!]*$")


# ---------------------------------------------------------------- 자료와 근거


def _documents(s: Session, pid: str) -> list[tuple[Document, DocumentRevision]]:
    return [
        (d, r)
        for d, r in s.execute(
            select(Document, DocumentRevision)
            .join(DocumentRevision, Document.current_revision_id == DocumentRevision.id)
            .where(Document.project_id == pid, Document.deleted_at.is_(None))
            .order_by(Document.created_at, Document.id)
        )
        if r.parse_status == "parsed" and r.block_count
    ]


def _evidence(document_id: str, revision_id: str, page: int | None, start: int, end: int, text: str) -> dict[str, Any]:
    quote = text[start:end]
    if not quote.strip():
        raise ValueError("근거 위치에 글이 없다")
    return {
        "document_id": document_id,
        "revision_id": revision_id,
        "page": page,
        "char_start": start,
        "char_end": end,
        "sha256": hashlib.sha256(quote.encode()).hexdigest(),
    }


class _Doc:
    """문서 하나의 글과, 글자 위치로 쪽을 찾는 방법."""

    def __init__(self, files: FileStore, pid: str, doc: Document, rev: DocumentRevision) -> None:
        self.id, self.name, self.revision_id = doc.id, doc.name, rev.id
        self.text = sources.read_text(files, pid, rev.id)
        self.blocks = sources.read_blocks(files, pid, rev.id)
        self.profile = source_analysis.profile_of(files, pid, rev, doc.name)
        self.facts = [material_profile.Fact(*x) for x in self.profile["facts"]]
        self._sentences: list[tuple[int, int, str]] | None = None
        self._words: list[set[str]] | None = None

    def page(self, start: int) -> int | None:
        for b in self.blocks:
            if b.get("char_start", 0) <= start < b.get("char_end", 0):
                return b.get("page")
        return None

    def evidence(self, start: int, end: int) -> dict[str, Any]:
        return _evidence(self.id, self.revision_id, self.page(start), start, end, self.text)

    @property
    def sentences(self) -> list[tuple[int, int, str]]:
        """사람이 쓴 문장. 표의 행, 제목, 앱에 내리는 지시처럼 보이는 문장은 뺀다."""
        if self._sentences is None:
            self._sentences = []
            for m in _SENTENCE.finditer(self.text):
                raw = m.group(0)
                body = raw.strip().lstrip("-*• ").strip()
                if not 8 <= len(body) <= 400 or body[0] in "#|" or body.count("|") >= 2 or INJECTION.search(body):
                    continue
                start = m.start() + raw.index(body)
                self._sentences.append((start, start + len(body), body))
        return self._sentences

    @property
    def words(self) -> list[set[str]]:
        if self._words is None:
            self._words = [_words(x[2]) for x in self.sentences]
        return self._words


def _load(s: Session, files: FileStore, pid: str) -> list[_Doc]:
    return [_Doc(files, pid, d, r) for d, r in _documents(s, pid)]


def _words(text: str) -> set[str]:
    return {w for w in get_tokenizer("multilingual").__call__(text) if len(w) > 1 or w.isdigit()}


# ---------------------------------------------------------------- 학생·교육자: 복습 문제


def _practice(
    s: Session, files: FileStore, pid: str, body: dict[str, Any], step: Callable[[], None]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    snap = pipelines.latest_snapshot(s, pid)
    material = auto_evaluation.Material.load(s, files, snap)
    step()
    # 평가셋에 있는 문항은 내지 않는다. 최종 시험 문항이 복습 문제로 새어 나가면 안 된다.
    known = [
        c.question
        for d in s.scalars(select(Dataset).where(Dataset.project_id == pid))
        for c in datasets.cases_of(s, d.id)
    ]
    count = body["count"]
    made = question_design.design(material.sources, material.corpus, count * 2, 11, known, material.other_tables)
    items: list[dict[str, Any]] = []
    answers: dict[str, Any] = {}
    held: list[dict[str, Any]] = []
    for d in made.drafts:
        if not d.answerable or len(items) >= count:
            continue
        step()
        if flags := material.check(d):
            held.append({"item": d.question, "status": "NEEDS_REVIEW", "reason_code": flags[0].upper()})
            continue
        key = f"q{len(items) + 1}"
        found = [
            _evidence(g.document_id, g.revision_id, g.page, g.start, g.end, material.texts[g.revision_id])
            for g in d.golds
        ]
        items.append({"id": key, "type": d.kind, "difficulty": d.difficulty, "question": d.question})
        answers[key] = {"answer": d.answer, "evidence": found}
    if len(items) < count:
        why = {x["type"]: x["reason"] for x in made.plan if x.get("reason") and x["type"] != "unanswerable"}
        held.append(
            {"item": None, "status": "UNKNOWN", "reason_code": "NOT_ENOUGH_MATERIAL", "asked": count, "types": why}
        )
    return {"items": items, "answers": answers, "asked": count}, held


# ---------------------------------------------------------------- 연구자: 주장별 근거


def _key(f: material_profile.Fact) -> str:
    """값과 문장 끝맺음만 다른 문장은 같은 주장으로 본다."""
    before, _, after = f.template.partition("\0")
    return before.strip() + "\0" + _END.sub("", after).strip()


def _claims(
    s: Session, files: FileStore, pid: str, body: dict[str, Any], step: Callable[[], None]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    docs = _load(s, files, pid)
    given = body["claims"]
    by_key: dict[str, dict[str, list[material_profile.Fact]]] = defaultdict(lambda: defaultdict(list))
    for d in docs:
        for f in d.facts:
            by_key[_key(f)][d.id].append(f)
    if not given:
        ranked = sorted(by_key.items(), key=lambda x: (-len(x[1]), x[0]))
        shown = [next(iter(owners.values()))[0].sentence for _, owners in ranked[:20]]
        given = list(dict.fromkeys(shown))
    items: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for n, claim in enumerate(given, 1):
        step()
        fact = next(iter(material_profile.facts(claim)), None)
        plain = material_profile.squeeze(_END.sub("", claim))
        words = _words(claim)
        rows = []
        for d in docs:
            same = by_key[_key(fact)].get(d.id, []) if fact else []
            row: dict[str, Any] | None = None
            if fact and same:
                values = {material_profile.squeeze(x.value) for x in same}
                hit = next(
                    (x for x in same if material_profile.squeeze(x.value) == material_profile.squeeze(fact.value)), None
                )
                if hit is not None and len(values) == 1:
                    row = {"status": "SUPPORTED", "evidence": [d.evidence(hit.start, hit.end)]}
                else:  # 다른 값만 있거나, 한 문서 안에서도 값이 갈린다
                    row = {"status": "CONFLICT", "evidence": [d.evidence(x.start, x.end) for x in same[:3]]}
            elif not fact:
                at = next(
                    (x for x in d.sentences if plain and plain == material_profile.squeeze(_END.sub("", x[2]))), None
                )
                if at:
                    row = {"status": "SUPPORTED", "evidence": [d.evidence(at[0], at[1])]}
            if row is None and words:
                score, at = max(((len(words & w), -n) for n, w in enumerate(d.words)), default=(0, 0))
                if score / len(words) >= CLOSE:
                    best = d.sentences[-at]
                    row = {"status": "NEEDS_REVIEW", "evidence": [d.evidence(best[0], best[1])]}
            if row:
                rows.append({"document_id": d.id, "name": d.name, **row})
        missing = [d.name for d in docs if d.id not in {r["document_id"] for r in rows}]
        states = {r["status"] for r in rows}
        if not rows:
            held.append({"item": claim, "status": "UNKNOWN", "reason_code": "NO_EVIDENCE"})
            continue
        status = next(x for x in ("CONFLICT", "SUPPORTED", "NEEDS_REVIEW") if x in states)
        items.append({"id": f"c{n}", "claim": claim, "status": status, "documents": rows, "missing": missing[:50]})
    return {"items": items, "documents": len(docs), "auto": not body["claims"]}, held


# ---------------------------------------------------------------- 디자이너·PM: 문제·요구사항·가설

_PROBLEM = re.compile(
    r"불편|어렵|어려움|힘들|못\s*(?:찾|하|쓰|받)|할\s*수\s*없|안\s*(?:된다|됩니다|돼|보)|불만|헷갈|오래\s*걸|느리|실패|오류|복잡"
    r"|\b(?:difficult|hard to|confus\w*|frustrat\w*|can(?:no|')t|unable|slow|fail(?:s|ed)?|complain\w*|pain)\b",
    re.I,
)
_REQUIREMENT = re.compile(
    r"[가-힣]야\s*(?:한다|합니다|해요)|필요(?:하다|합니다|해요|가\s*있)|원(?:한다|합니다|해요)|요청(?:했|합니다|한다|이\s*있)|바란다|있으면\s*좋겠|지원해야"
    r"|\b(?:must|should|needs? to|require[sd]?|want(?:s|ed)?|request(?:s|ed)?)\b",
    re.I,
)


def _needs(
    s: Session, files: FileStore, pid: str, body: dict[str, Any], step: Callable[[], None]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    words: dict[str, set[str]] = {}
    left_out = 0
    for d in _load(s, files, pid):
        step()
        for start, end, text in d.sentences:
            kind = "problem" if _PROBLEM.search(text) else "requirement" if _REQUIREMENT.search(text) else None
            if kind is None:
                continue
            if len(items) >= MAX_ITEMS:
                left_out += 1
                continue
            key = f"{kind[0]}{sum(x['kind'] == kind for x in items) + 1}"
            words[key] = _words(_PROBLEM.sub(" ", _REQUIREMENT.sub(" ", text)))
            items.append({"id": key, "kind": kind, "name": d.name, "evidence": [d.evidence(start, end)]})
    held: list[dict[str, Any]] = []
    hypotheses = []
    wants = [x for x in items if x["kind"] == "requirement"]
    for p in (x for x in items if x["kind"] == "problem"):
        best = max(wants, key=lambda r: len(words[p["id"]] & words[r["id"]]), default=None)
        shared = words[p["id"]] & words[best["id"]] if best else set()
        if best is None or not shared:
            held.append({"item": p["id"], "status": "UNKNOWN", "reason_code": "NO_REQUIREMENT"})
            continue
        # 같은 낱말이 나온다는 것뿐이다. 요구를 들어주면 문제가 풀리는지는 자료에 없는 추론이다.
        hypotheses.append(
            {
                "id": f"h{len(hypotheses) + 1}",
                "problem": p["id"],
                "requirement": best["id"],
                "shared": sorted(shared)[:5],
                "status": "NEEDS_REVIEW",
            }
        )
    if left_out:
        held.append({"item": None, "status": "HOLD", "reason_code": "TOO_MANY", "count": left_out})
    if not items:
        held.append({"item": None, "status": "UNKNOWN", "reason_code": "NO_NEEDS_FOUND"})
    return {"items": items, "hypotheses": hypotheses}, held


# ---------------------------------------------------------------- 개발자: 구성 평가·비교·재현·설정


def _base_evaluation(s: Session, pid: str, wanted: str | None) -> EvaluationRow | None:
    """다시 잴 평가. 최종 시험은 한 번만 쓰므로 고르지 않는다."""
    if wanted:
        ev = evaluations.get_evaluation(s, pid, wanted)
        if ev.split == "test":
            raise DomainError("FINAL_NOT_REPEATED", "최종 시험 평가는 다시 실행하지 않아요", status_code=409)
        if (ev.preflight.get("conditions") or {}).get("external"):
            raise DomainError("REPRODUCE_LOCAL_ONLY", "외부 프로그램 평가는 여기서 다시 재지 않아요", status_code=409)
        return ev
    active = pipelines.get_pipeline(s, pid).active_version_id
    rows = s.scalars(
        select(EvaluationRow)
        .where(EvaluationRow.project_id == pid, EvaluationRow.target == active)
        .order_by(EvaluationRow.created_at.desc())
    )
    return next((ev for ev in rows if ev.split != "test" and adoption.measured(s, ev)), None)


def _dataset(s: Session, pid: str) -> tuple[str, str] | None:
    """잠근 평가셋 가운데 검수한 문항이 있는 가장 최근 것과, 개발용 split.

    잠그지 않은 평가셋은 쓰지 않는다. 여기서 재면 나중에 최종 시험이 될 문항이 미리 노출된다.
    """
    locked = select(Dataset).where(Dataset.project_id == pid, Dataset.frozen.is_(True))
    for d in s.scalars(locked.order_by(Dataset.created_at.desc())):
        rows = [c for c in datasets.cases_of(s, d.id) if c.review_status == "reviewed"]
        have = {c.split for c in rows}
        if found := next((x for x in ("dev", "train") if x in have), None):
            return d.id, found
    return None


def _submit_pipeline(s: Session, pid: str, body: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    base = _base_evaluation(s, pid, body["evaluation_id"])
    waits = []
    if base is None:
        found = _dataset(s, pid)
        if found is None:
            raise _not_ready("pipeline", ["LOCKED_QUESTIONS"])
        request = {"dataset_id": found[0], "split": found[1], "mode": "answer", "k": 5}
        base, job_id = evaluations.create(s, pid, request)
        waits.append(job_id)
    c = base.preflight["conditions"]
    request = {
        "dataset_id": base.dataset_id,
        "version_id": base.target,
        "split": base.split,
        "mode": base.mode,
        "k": base.k,
        "metrics": base.metrics,
        "limits": base.limits,
        "snapshot_id": base.snapshot_id,
        "judge": c.get("judge"),
    }
    again, job_id = evaluations.create(s, pid, {k: v for k, v in request.items() if v is not None})
    return {"original": base.id, "again": again.id}, [*waits, job_id]


def _pipeline(s: Session, pid: str, plan: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    first, again = (evaluations.get_evaluation(s, pid, plan[k]) for k in ("original", "again"))
    held: list[dict[str, Any]] = []
    done = [adoption.measured(s, x) for x in (first, again)]
    comparable = all(done) and adoption.condition(s, first) == adoption.condition(s, again)
    rows = [{r.case_id: r for r in evaluations.results_of(s, x.id)} for x in (first, again)]
    changed = [
        i
        for i in first.case_ids
        if all(i in r for r in rows) and len({adoption.result_sha256([r[i]]) for r in rows}) > 1
    ]
    if not all(done):
        held.append({"item": "reproduction", "status": "HOLD", "reason_code": "EVALUATION_INCOMPLETE"})
    elif not comparable:
        held.append({"item": "reproduction", "status": "HOLD", "reason_code": "CONDITIONS_CHANGED"})
    version = versions.get_version(s, pid, first.target)
    active_id = pipelines.get_pipeline(s, pid).active_version_id
    active = s.get(PipelineVersion, active_id) if active_id else None
    candidates = []
    hashes = {active.config_hash} if active else set()
    for v in s.scalars(
        select(PipelineVersion).where(PipelineVersion.project_id == pid).order_by(PipelineVersion.seq.desc()).limit(20)
    ):
        if v.config_hash in hashes:
            continue
        hashes.add(v.config_hash)
        verdict = adoption.check(s, pid, v, active)
        if verdict["decision"] == "unmeasured":
            held.append({"item": f"v{v.seq}", "status": "UNKNOWN", "reason_code": "NOT_MEASURED"})
            continue
        candidates.append(
            {
                "version_id": v.id,
                "seq": v.seq,
                "decision": verdict["decision"],
                "improved": verdict["improved"],
                "reasons": [{"code": r["code"], "count": r["count"]} for r in verdict["reasons"]],
                "changes": versions.spec_changes(active.spec, v.spec) if active else [],
            }
        )
    counts = adoption.outcome_counts(s, again) if done[1] else None
    return {
        "items": [],
        "reproduction": {
            "original": first.id,
            "again": again.id,
            "same": not changed if comparable else None,
            "changed_cases": changed if comparable else [],
            "cases": len(first.case_ids),
            "result_sha256": [adoption.result_sha256(list(r.values())) for r in rows] if all(done) else None,
        },
        "measured": counts,
        "candidates": candidates,
        "config": {
            "version_id": version.id,
            "seq": version.seq,
            "config_hash": version.config_hash,
            "spec": version.spec,
            "reproduction": first.preflight.get("reproduction"),
        },
    }, held


# ---------------------------------------------------------------- 등록부·실행

RUN: dict[str, Callable[..., tuple[dict[str, Any], list[dict[str, Any]]]]] = {
    "practice": _practice,
    "claims": _claims,
    "needs": _needs,
}


def _not_ready(tool: str, missing: list[str]) -> DomainError:
    return DomainError(
        "TOOL_NOT_READY",
        "이 도구에 필요한 것이 아직 없어요. 화면에서 모자란 것을 먼저 준비하세요",
        status_code=409,
        details={"tool": tool, "missing": missing},
    )


def _missing(s: Session, pid: str, tool: str, readable: int) -> list[str]:
    if not readable:
        return ["SOURCES"]
    if tool == "practice":
        return [] if snapshots.latest_regular(s, pid) else ["SNAPSHOT"]
    if tool == "pipeline":
        if pipelines.get_pipeline(s, pid).active_version_id is None:
            return ["ACTIVE_VERSION"]
        if _base_evaluation(s, pid, None) or _dataset(s, pid):
            return []
        reviewed = s.scalar(
            select(EvalCaseRow.id)
            .where(EvalCaseRow.project_id == pid, EvalCaseRow.review_status == "reviewed")
            .limit(1)
        )
        return ["LOCKED_QUESTIONS" if reviewed else "REVIEWED_QUESTIONS"]
    return []


def catalog(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    readable = len(_documents(s, pid))
    out = []
    for x in INPUTS:
        missing = _missing(s, pid, x, readable)
        out.append({"id": x, "version": VERSION, "roles": list(ROLES[x]), "ready": not missing, "missing": missing})
    return out


def start(s: Session, pid: str, tool: str, raw: dict[str, Any]) -> dict[str, Any]:
    get_project(s, pid)
    if tool not in INPUTS:
        raise NotFoundError("도구")
    body = INPUTS[tool].model_validate(raw).model_dump(mode="json")
    final_test.lock(s)
    for row in s.scalars(
        select(ToolRun).where(ToolRun.project_id == pid, ToolRun.tool_id == tool, ToolRun.status == "queued")
    ):
        job = s.get(Job, row.job_id or "")
        if row.input["body"] == body and job is not None and job.status in ("queued", "running"):
            return summary(row, job)  # 같은 요청을 두 번 눌렀다
    if missing := _missing(s, pid, tool, len(_documents(s, pid))):
        raise _not_ready(tool, missing)
    plan, waits = _submit_pipeline(s, pid, body) if tool == "pipeline" else ({}, [])
    snap = snapshots.latest_regular(s, pid)
    row = ToolRun(
        id=jobs.new_id("tlr"),
        project_id=pid,
        tool_id=tool,
        tool_version=VERSION,
        status="queued",
        run_mode="LOCAL",
        snapshot_id=snap.id if snap else None,
        answer_rules_version=ANSWER_RULES_VERSION,
        input={"body": body, "plan": plan, "sources": sorted(snapshots.current_revisions(s, pid))},
        result={},
        held=[],
        attempts=[],
        created_at=jobs.now(),
    )
    job = jobs.submit(s, pid, KIND, {"run_id": row.id, "job_ids": waits})
    row.job_id = job.id
    s.add(row)
    s.flush()
    return summary(row, job)


def _each_evidence(result: Mapping[str, Any]) -> list[list[dict[str, Any]]]:
    """항목마다 붙어 있는 근거. 문제와 정답은 따로 두므로 정답에서 찾는다."""
    answers = result.get("answers") or {}
    out = []
    for item in result.get("items", []):
        if "documents" in item:
            out += [d["evidence"] for d in item["documents"]] or [[]]
        else:
            out.append(item.get("evidence") or (answers.get(item["id"]) or {}).get("evidence") or [])
    return out


def _guard(files: FileStore, pid: str, result: Mapping[str, Any], allowed: Sequence[str]) -> None:
    """저장하기 전에 근거를 원문과 다시 맞춘다. 하나라도 어긋나면 결과로 남기지 않는다."""
    texts: dict[str, str] = {}
    for found in _each_evidence(result):
        if not found:
            raise DomainError("TOOL_EVIDENCE_MISSING", "근거가 없는 항목은 결과로 저장하지 않아요", stage="tool")
        for e in found:
            rid = e["revision_id"]
            text = texts.setdefault(rid, sources.read_text(files, pid, rid)) if rid in allowed else ""
            quote = text[e["char_start"] : e["char_end"]]
            if hashlib.sha256(quote.encode()).hexdigest() != e["sha256"]:
                raise DomainError("TOOL_EVIDENCE_MISMATCH", "근거가 원문과 맞지 않아 저장하지 않았어요", stage="tool")


@jobs.handler(KIND)
def _run(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="tool")

    def step() -> None:
        with ctx.db.session() as other:
            if jobs.get_job(other, ctx.job_id).cancel_requested:
                raise jobs.Cancelled()

    for _ in ctx.items(["run"]):
        with ctx.db.session() as s:
            row = get(s, ctx.project_id, ctx.params["run_id"])
            tool, given = row.tool_id, dict(row.input)
            if tool == "pipeline":
                result, held = _pipeline(s, ctx.project_id, given["plan"])
            else:
                if set(given["sources"]) != snapshots.current_revisions(s, ctx.project_id):
                    raise DomainError(
                        "SOURCES_CHANGED",
                        "시작한 뒤에 자료가 바뀌었어요. 다시 실행하세요",
                        status_code=409,
                        stage="tool",
                    )
                result, held = RUN[tool](s, files, ctx.project_id, given["body"], step)
                _guard(files, ctx.project_id, result, given["sources"])
        step()
        with ctx.db.session() as s:
            row = get(s, ctx.project_id, ctx.params["run_id"])
            row.result, row.held, row.job_id = result, held, ctx.job_id
            row.status, row.ended_at = "partial" if held else "succeeded", jobs.now()


# ---------------------------------------------------------------- 보기·풀이·파일


def get(s: Session, pid: str, rid: str) -> ToolRun:
    get_project(s, pid)
    row = s.get(ToolRun, rid)
    if row is None or row.project_id != pid:
        raise NotFoundError("도구 실행 기록")
    return row


def summary(row: ToolRun, job: Job | None) -> dict[str, Any]:
    status = row.status
    if status == "queued" and job is not None:
        status = {"succeeded": "failed", "partial": "failed", "interrupted": "failed"}.get(job.status, job.status)
    return {
        "id": row.id,
        "tool_id": row.tool_id,
        "tool_version": row.tool_version,
        "status": status,
        "run_mode": row.run_mode,
        "input": row.input["body"],
        "job_id": row.job_id,
        "error": job.error if job else None,
        "items": len(row.result.get("items", [])),
        "held_count": len(row.held),
        "external_calls": 0,
        "cost": 0,
        "created_at": row.created_at,
        "ended_at": row.ended_at,
    }


def runs(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(
        select(ToolRun)
        .where(ToolRun.project_id == pid)
        .order_by(ToolRun.created_at.desc(), ToolRun.id.desc())
        .limit(50)
    )
    return [summary(r, s.get(Job, r.job_id or "")) for r in rows]


def _last(attempts: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {a["item"]: a for a in attempts}


def view(s: Session, files: FileStore, pid: str, rid: str) -> dict[str, Any]:
    row = get(s, pid, rid)
    texts: dict[str, str] = {}
    names = {d.id: d.name for d in s.scalars(select(Document).where(Document.project_id == pid))}

    def quoted(e: Mapping[str, Any]) -> dict[str, Any]:
        text = texts.setdefault(e["revision_id"], sources.read_text(files, pid, e["revision_id"]))
        quote = text[e["char_start"] : e["char_end"]]
        ok = hashlib.sha256(quote.encode()).hexdigest() == e["sha256"]
        return {**e, "name": names.get(e["document_id"]), "quote": quote if ok else None, "verified": ok}

    def filled(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: [quoted(e) for e in v] if k == "evidence" else filled(v) for k, v in x.items()}
        return [filled(v) for v in x] if isinstance(x, list) else x

    result = dict(row.result)
    answers = result.pop("answers", None)
    last = _last(row.attempts)
    out = {
        **summary(row, s.get(Job, row.job_id or "")),
        "result": filled(result),
        "held": row.held,
        "stale": set(row.input["sources"]) != snapshots.current_revisions(s, pid),
    }
    if answers is not None:
        # 풀기 전에는 정답을 내려 주지 않는다. 화면에서 가리는 것만으로는 정답이 분리되지 않는다.
        out["solved"] = {k: {**a, **filled(answers[k])} for k, a in last.items()}
        out["wrong"] = [k for k, a in last.items() if a["grade"] != "right"]
    return out


def attempt(s: Session, files: FileStore, pid: str, rid: str, body: Attempt) -> dict[str, Any]:
    final_test.lock(s)
    row = get(s, pid, rid)
    s.refresh(row)
    answers = row.result.get("answers") or {}
    question = next((x["question"] for x in row.result.get("items", []) if x["id"] == body.item), None)
    if question is None or body.item not in answers:
        raise NotFoundError("문제")
    grade = answer_match.grade(body.response, answers[body.item]["answer"], question) if body.response else "wrong"
    tries = sum(a["item"] == body.item for a in row.attempts) + 1
    row.attempts = [
        *row.attempts[-499:],
        {
            "item": body.item,
            "response": body.response,
            "grade": grade or "NEEDS_REVIEW",
            "tries": tries,
            "at": jobs.now().isoformat(),
        },
    ]
    s.flush()
    return view(s, files, pid, rid)


TEXT = {
    "ko": {
        "practice": "복습 문제",
        "answers": "정답과 근거",
        "claims": "주장별 근거 보고서",
        "needs": "사용자 문제·요구사항 정리",
        "pipeline": "구성 점검 보고서",
        "problem": "사용자 문제",
        "requirement": "요구사항",
        "hypotheses": "확인하지 않은 추론",
        "hypothesis": "{0}을(를) 들어주면 {1}이(가) 줄어들 수 있어요. 자료에 적힌 사실이 아니에요.",
        "held": "근거가 없거나 더 봐야 하는 것",
        "missing": "이 주장을 다루지 않은 자료",
        "same": "같은 조건으로 다시 재니 결과가 같았어요",
        "different": "같은 조건으로 다시 쟀는데 {0}문항의 결과가 달랐어요",
        "unknown": "다시 잰 결과를 비교하지 못했어요",
        "candidates": "다른 버전",
        "note": "이 컴퓨터에서 자료의 문장과 실제 평가 기록만으로 만들었어요. 외부 호출 0회, 비용 0원.",
        "page": "{0}쪽",
    },
    "en": {
        "practice": "Practice questions",
        "answers": "Answers and evidence",
        "claims": "Evidence report by claim",
        "needs": "User problems and requirements",
        "pipeline": "Pipeline check report",
        "problem": "User problems",
        "requirement": "Requirements",
        "hypotheses": "Unverified inferences",
        "hypothesis": "Meeting {0} may reduce {1}. The sources do not state this.",
        "held": "No evidence, or needs a closer look",
        "missing": "Sources that do not cover this claim",
        "same": "A second run under the same conditions gave the same results",
        "different": "A second run under the same conditions changed {0} results",
        "unknown": "The second run could not be compared",
        "candidates": "Other versions",
        "note": "Made on this computer from source sentences and real evaluation records. 0 external calls, no cost.",
        "page": "p. {0}",
    },
}
FILES = {
    "practice": ("questions", "answers"),
    "claims": ("report",),
    "needs": ("report",),
    "pipeline": ("report", "config"),
}


def file(s: Session, files: FileStore, pid: str, rid: str, kind: str, lang: str) -> tuple[str, str]:
    """(파일 이름, 내용). 문제지에는 정답이 들어가지 않는다."""
    row = get(s, pid, rid)
    if row.status not in ("succeeded", "partial") or kind not in FILES[row.tool_id]:
        raise NotFoundError("파일")
    t = TEXT[lang]
    if kind == "config":
        return f"pipeline-{rid}.json", json.dumps(row.result["config"], ensure_ascii=False, indent=2) + "\n"
    shown = view(s, files, pid, rid)
    result = shown["result"]
    lines = [f"# {t['answers'] if kind == 'answers' else t[row.tool_id]}", "", t["note"], ""]

    def cite(e: Mapping[str, Any]) -> str:
        where = f" ({t['page'].format(e['page'])})" if e["page"] else ""
        return f"> {e['quote'] or 'UNKNOWN'}\n>\n> — {e['name']}{where} · {e['char_start']}-{e['char_end']}"

    if row.tool_id == "practice":
        for n, x in enumerate(result["items"], 1):
            lines.append(f"{n}. {x['question']}")
            if kind == "answers":
                a = row.result["answers"][x["id"]]
                quoted = _quotes(files, pid, s, a["evidence"])
                lines += ["", f"   **{a['answer']}**", "", *(cite(e) for e in quoted), ""]
        return f"{kind}-{rid}.md", "\n".join(lines) + "\n"
    if row.tool_id == "claims":
        for x in result["items"]:
            lines += [f"## [{x['status']}] {x['claim']}", ""]
            for d in x["documents"]:
                lines += [f"**{d['status']}** · {d['name']}", "", *(cite(e) for e in d["evidence"]), ""]
            if x["missing"]:
                lines += [f"{t['missing']}: {', '.join(x['missing'])}", ""]
    elif row.tool_id == "needs":
        for k in ("problem", "requirement"):
            lines += [f"## {t[k]}", ""]
            for x in (x for x in result["items"] if x["kind"] == k):
                lines += [f"**{x['id']}**", "", *(cite(e) for e in x["evidence"]), ""]
        lines += [f"## {t['hypotheses']} (NEEDS_REVIEW)", ""]
        lines += [
            f"- {h['id']}: {t['hypothesis'].format(h['requirement'], h['problem'])}" for h in result["hypotheses"]
        ]
        lines.append("")
    else:
        r = result["reproduction"]
        said = (
            t["unknown"]
            if r["same"] is None
            else t["same"]
            if r["same"]
            else t["different"].format(len(r["changed_cases"]))
        )
        lines += [f"- v{result['config']['seq']} · {result['config']['config_hash']}", f"- {said} (n={r['cases']})", ""]
        lines += [f"## {t['candidates']}", ""]
        for c in result["candidates"]:
            why = ", ".join(f"{x['code']}({x['count']})" for x in c["reasons"])
            lines.append(f"- v{c['seq']}: {c['decision']}" + (f" — {why}" if why else ""))
        lines.append("")
    if shown["held"]:
        lines += [f"## {t['held']}", ""]
        lines += [f"- [{h['status']}] {h['item'] or '—'} · {h['reason_code']}" for h in shown["held"]]
    return f"{row.tool_id}-{rid}.md", "\n".join(lines) + "\n"


def _quotes(files: FileStore, pid: str, s: Session, found: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in found:
        doc = s.get(Document, e["document_id"])
        quote = sources.read_text(files, pid, e["revision_id"])[e["char_start"] : e["char_end"]]
        ok = hashlib.sha256(quote.encode()).hexdigest() == e["sha256"]
        out.append({**e, "name": doc.name if doc else None, "quote": quote if ok else None})
    return out
