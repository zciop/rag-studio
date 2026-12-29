"""여러 사람에게 맡기는 답변 평가. Toloka가 쓰는 TSV로 내보내고 결과를 다시 읽는다.

파일에는 가린 질문·답·근거와 임의 번호만 담는다. 정답, 자동 점수, 프로젝트·문서 이름은 담지 않는다.
결과는 자동 지표·LLM 판정·내가 매긴 점수와 섞지 않고 따로 저장한다. Toloka 호출은 하지 않는다.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import secrets
from collections import Counter
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from ..adapters.redact import merge, redact
from ..errors import DomainError
from ..storage.models_data import EvalCaseRow, EvaluationRow, RunRow
from . import evaluations, jobs

COLUMNS = ["INPUT:task_id", "INPUT:question", "INPUT:answer", "INPUT:evidence"]
VERDICTS = {
    **dict.fromkeys(("1", "1.0", "correct", "맞음"), 1.0),
    **dict.fromkeys(("0.5", "partial", "일부 맞음"), 0.5),
    **dict.fromkeys(("0", "0.0", "wrong", "틀림"), 0.0),
}
EVIDENCE_CHARS = 2000


def _error(code: str, message: str, status: int = 422) -> DomainError:
    return DomainError(code, message, status_code=status)


def _token(ev: EvaluationRow, case_id: str) -> str:
    salt = str(ev.preflight["review_salt"]).encode()
    return hmac.new(salt, case_id.encode(), hashlib.sha256).hexdigest()[:20]


def _salted(s: Session, pid: str, eid: str) -> EvaluationRow:
    ev = evaluations.get_evaluation(s, pid, eid)
    if ev.mode != "answer":
        raise _error("REVIEW_ANSWER_ONLY", "답변까지 평가한 결과만 사람에게 맡길 수 있어요", 409)
    if not ev.ended_at:
        raise _error("REVIEW_NOT_FINISHED", "평가가 끝난 뒤에 내보내세요", 409)
    if not ev.preflight.get("review_salt"):
        ev.preflight = {**ev.preflight, "review_salt": secrets.token_hex(32)}
    return ev


class Answer(NamedTuple):
    case_id: str
    question: str
    answer: str
    evidence: str


def answers(s: Session, eid: str) -> tuple[list[Answer], dict[str, int], int]:
    """사람이 읽을 답. 개인정보를 가리고 표에 넣을 수 있게 다듬는다. (답, 가린 개수, 읽을 답이 없는 문항 수)"""
    hidden: dict[str, int] = {}

    def clean(text: str) -> str:
        out, counts = redact(" ".join(text.split()))
        merge(hidden, counts)
        return out

    rows, skipped = [], 0
    for r in evaluations.results_of(s, eid):
        run = s.get(RunRow, r.run_id) if r.run_id else None
        case = s.get(EvalCaseRow, r.case_id)
        answer = ((run.payload.get("run") or {}).get("answer") or "") if run is not None else ""
        if r.answer_status != "answered" or not answer or run is None or case is None:
            skipped += 1  # 보류와 오류는 읽을 답이 없다
            continue
        payload = run.payload
        texts = {**payload.get("texts", {}), **payload.get("evidence_context", {})}
        used = [
            c["chunk_id"]
            for st in payload["run"].get("stages", [])
            if ":answer." in st["name"]
            for c in st["candidates"]
        ]
        # 먼저 가리고 자른다. 거꾸로 하면 경계에 걸린 번호를 알아보지 못한다.
        evidence = clean(" ".join(texts.get(c, "") for c in dict.fromkeys(used)))[:EVIDENCE_CHARS]
        rows.append(Answer(r.case_id, *map(_cell, (clean(run.question), clean(answer), evidence))))
    return rows, hidden, skipped


def _rows(s: Session, pid: str, eid: str) -> tuple[list[list[str]], dict[str, int], int]:
    ev = _salted(s, pid, eid)
    found, hidden, skipped = answers(s, eid)
    # 번호 순서로 섞어 원래 문항 순서를 드러내지 않는다.
    return sorted([_token(ev, a.case_id), *a[1:]] for a in found), hidden, skipped


def _cell(text: str) -> str:
    """표 프로그램이 수식으로 실행하지 않게 한다."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text


def _tsv(rows: list[list[str]]) -> str:
    buffer = io.StringIO()
    out = csv.writer(buffer, dialect="excel-tab", lineterminator="\n")
    out.writerow([*COLUMNS, "GOLDEN:verdict", "HINT:text"])
    out.writerows([*row, "", ""] for row in rows)
    return buffer.getvalue()


def preview(s: Session, pid: str, eid: str) -> dict[str, Any]:
    rows, hidden, skipped = _rows(s, pid, eid)
    text = _tsv(rows)
    return {
        "tasks": len(rows),
        "skipped": skipped,
        "hidden": hidden,
        "rows": [dict(zip(COLUMNS, r, strict=True)) for r in rows],
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


def export(s: Session, pid: str, eid: str, preview_sha256: str) -> str:
    rows, _, _ = _rows(s, pid, eid)
    text = _tsv(rows)
    if not rows:
        raise _error("REVIEW_EMPTY", "사람이 읽을 답이 없어요", 409)
    if hashlib.sha256(text.encode()).hexdigest() != preview_sha256:
        raise _error("PREVIEW_CHANGED", "미리보기를 본 뒤 내용이 달라졌어요. 다시 확인하세요", 409)
    return text


def import_results(s: Session, pid: str, eid: str, text: str) -> dict[str, Any]:
    """결과 TSV를 한꺼번에 검사하고 저장한다. 한 줄이라도 틀리면 아무것도 바꾸지 않는다."""
    ev = evaluations.get_evaluation(s, pid, eid)
    if not ev.preflight.get("review_salt"):
        raise _error("REVIEW_NOT_EXPORTED", "이 평가에서 내보낸 파일의 결과만 읽을 수 있어요", 409)
    try:
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), dialect="excel-tab")
        lines = list(reader)
    except csv.Error as exc:
        raise _error("REVIEW_FORMAT", "탭으로 나눈 결과 파일이 아니에요") from exc
    needed = ("INPUT:task_id", "OUTPUT:verdict", "ASSIGNMENT:worker_id")
    if missing := [c for c in needed if c not in (reader.fieldnames or [])]:
        raise _error("REVIEW_FORMAT", f"필요한 열이 없어요: {', '.join(missing)}")
    results = {_token(ev, r.case_id): r for r in evaluations.results_of(s, eid)}
    votes: dict[str, dict[str, float]] = {}
    rejected = 0
    for n, line in enumerate(lines, 2):
        if (line.get("GOLDEN:verdict") or "").strip():
            continue  # 작업자 품질 확인용 문항
        if (line.get("ASSIGNMENT:status") or "").strip().upper() in ("REJECTED", "SKIPPED", "EXPIRED"):
            rejected += 1
            continue
        task, worker = (line["INPUT:task_id"] or "").strip(), (line["ASSIGNMENT:worker_id"] or "").strip()
        verdict = VERDICTS.get((line["OUTPUT:verdict"] or "").strip().lower())
        if task not in results:
            raise _error("REVIEW_UNKNOWN_TASK", f"{n}번째 줄: 이 평가에서 내보낸 문항이 아니에요")
        if verdict is None or not worker:
            raise _error("REVIEW_FORMAT", f"{n}번째 줄: 판정(맞음·일부 맞음·틀림)이나 작업자 번호를 확인하세요")
        votes.setdefault(task, {})[worker] = verdict
    if not votes:
        raise _error("REVIEW_EMPTY", "읽을 수 있는 판정이 없어요")
    for task, by_worker in votes.items():
        values = sorted(by_worker.values())
        row = results[task]
        # 작업자 번호는 저장하지 않는다.
        crowd = {
            "raters": len(values),
            "mean": sum(values) / len(values),
            "agreement": max(Counter(values).values()) / len(values),
            "at": jobs.now().isoformat(),
        }
        row.diagnosis = {**row.diagnosis, "crowd": crowd}
    return {"tasks": len(votes), "rejected": rejected, **evaluations.crowd_scores(evaluations.results_of(s, eid))}
