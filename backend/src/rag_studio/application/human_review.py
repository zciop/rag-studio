"""연구의 기준과 추천안을 사람이 블라인드로 비교한다(P5-05). 파일을 만들고 읽을 뿐 어디에도 올리지 않는다.

풀이 열쇠와 응답은 연구 기록에만 둔다. 평가자는 P-01처럼 나눠 준 번호로만 남고 이름·이메일은 받지 않는다.
"""

from __future__ import annotations

import copy
import secrets
from typing import Any

from sqlalchemy.orm import Session

from ..domain.human_review import Kind, ReviewCreateInput, ReviewImportInput
from ..errors import DomainError, NotFoundError
from ..storage.models_data import EvaluationRow, ResearchRunRow
from . import adoption, blind_review, crowd_review, final_test, jobs, replay, research

KINDS: tuple[Kind, ...] = ("study", "rehearsal")


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=409)


def _pair(s: Session, run: ResearchRunRow) -> tuple[dict[str, str], str | None]:
    """견줄 두 평가와, 없으면 그 이유. 별도 검토 문항으로 잰 결과가 있으면 그것을 쓴다."""
    ids = dict((run.state.get("review_evaluations") if run.state.get("review") else None) or replay.sides(run))
    if run.status == "running":
        return {}, "RUNNING"
    if set(ids) != {"baseline", "candidate"}:
        return {}, "NO_CANDIDATE"
    rows = [s.get(EvaluationRow, x) for x in ids.values()]
    if any(ev is None or not adoption.measured(s, ev) for ev in rows):
        return {}, "NOT_FINISHED"
    if any(ev is not None and ev.mode != "answer" for ev in rows):
        return {}, "RETRIEVAL_ONLY"
    return ids, None


def _items(s: Session, ids: dict[str, str]) -> tuple[list[blind_review.Item], dict[str, int], dict[str, int]]:
    items: list[blind_review.Item] = []
    hidden: dict[str, int] = {}
    skipped: dict[str, int] = {}
    for role, eid in ids.items():
        found, counts, none = crowd_review.answers(s, eid)
        crowd_review.merge(hidden, counts)
        skipped[role] = none
        items += [blind_review.Item(role, *a) for a in found]
    return items, hidden, skipped


def _saved(run: ResearchRunRow, kind: str) -> dict[str, Any] | None:
    return (run.state.get("human_review") or {}).get(kind)


def _out(s: Session, run: ResearchRunRow) -> dict[str, Any]:
    ids, reason = _pair(s, run)
    out: dict[str, Any] = {"available": reason is None, "reason": reason, "evaluations": ids}
    if reason is None:
        items, hidden, skipped = _items(s, ids)
        out["preview"] = {"answers": len(items), "hidden": hidden, "no_answer": skipped}
    for kind in KINDS:
        made = _saved(run, kind) or {"key": {}, "responses": {}, "raters": 0, "created_at": None}
        out[kind] = {
            "created_at": made["created_at"],
            "forms": blind_review.rater_codes(kind, made["raters"]),
            # 실제 참여자와 지어낸 응답은 따로 센다. 둘을 더한 값은 어디에도 내지 않는다.
            **blind_review.score(made["key"], made["responses"], made["raters"], ("baseline", "candidate")),
        }
    return out


def status(s: Session, pid: str, rid: str) -> dict[str, Any]:
    return _out(s, research._get(s, pid, rid))


def create(s: Session, pid: str, rid: str, body: ReviewCreateInput) -> dict[str, Any]:
    final_test.lock(s)
    run = research._get(s, pid, rid)
    ids, reason = _pair(s, run)
    if reason is not None:
        raise _error("REVIEW_NOT_READY", "기준과 추천안의 답변 평가가 모두 끝난 연구에서만 사람에게 맡길 수 있어요")
    old = _saved(run, body.kind)
    if old and old["responses"]:
        raise _error("REVIEW_STARTED", "이미 응답을 받은 검수예요. 양식을 다시 만들면 받은 응답을 쓸 수 없어요")
    items, _, _ = _items(s, ids)
    if not items:
        raise _error("REVIEW_EMPTY", "사람이 읽을 답이 없어요")
    salt = secrets.token_hex(32)
    state = copy.deepcopy(run.state)
    state["human_review"] = {
        **(state.get("human_review") or {}),
        body.kind: {
            "salt": salt,
            "evaluations": ids,
            "raters": body.raters,
            "key": blind_review.key(items, salt),
            "responses": {},
            "created_at": jobs.now().isoformat(),
        },
    }
    run.state = state
    return _out(s, run)


def form(s: Session, pid: str, rid: str, rater: str, fmt: str, lang: str) -> str:
    run = research._get(s, pid, rid)
    for kind in KINDS:
        x = _saved(run, kind)
        if x and rater in blind_review.rater_codes(kind, x["raters"]):
            items, _, _ = _items(s, x["evaluations"])
            if blind_review.key(items, x["salt"]).keys() != x["key"].keys():
                raise _error("REVIEW_CHANGED", "양식을 만든 뒤 답이 바뀌었거나 지워졌어요. 양식을 다시 만드세요")
            rows = blind_review.tasks(items, x["salt"], rater)
            return blind_review.page(rows, rater, kind, lang) if fmt == "html" else blind_review.tsv(rows, rater)
    raise NotFoundError("검수 양식")


def answer_key(s: Session, pid: str, rid: str, kind: Kind) -> dict[str, Any]:
    """풀이 열쇠. 양식과 다른 파일로만 준다."""
    x = _saved(research._get(s, pid, rid), kind)
    if x is None:
        raise NotFoundError("검수 양식")
    return {"kind": kind, "do_not_share_with_raters": True, "evaluations": x["evaluations"], "key": x["key"]}


def import_responses(s: Session, pid: str, rid: str, body: ReviewImportInput) -> dict[str, Any]:
    final_test.lock(s)
    run = research._get(s, pid, rid)
    saved = {k: x for k in KINDS if (x := _saved(run, k))}
    if not saved:
        raise _error("REVIEW_NOT_EXPORTED", "이 연구에서 만든 양식의 응답만 읽을 수 있어요")
    codes = {k: blind_review.rater_codes(k, x["raters"]) for k, x in saved.items()}
    kind, votes = blind_review.read(body.text, {k: x["key"] for k, x in saved.items()}, codes)
    if kind == "study" and not body.confirm_people:
        raise _error(
            "REVIEW_PEOPLE_CONFIRM", "실제 사람이 직접 채운 응답인지 확인하세요. 지어낸 응답은 예행으로만 받아요"
        )
    state = copy.deepcopy(run.state)
    # 같은 사람이 다시 낸 파일은 더하지 않고 바꾼다.
    state["human_review"][kind]["responses"].update(votes)
    run.state = state
    return {**_out(s, run), "imported": {"kind": kind, "raters": sorted(votes)}}
