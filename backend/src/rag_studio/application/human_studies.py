"""v6 사람 참여 평가: 프로토콜 → 참여자 응답 저장 → 분석(인수 측정 묶음으로 채점).

- 연구마다 기능 하나(kit)를 잰다. 프로토콜(안내·조건·문항·받을 칸)은 만들 때 정하고 바꾸지 않는다.
- 참여자는 가명 번호(참여자 1, 2 …)만 쓴다. 이름·연락처·자유 서술은 받지 않는다(메모 200자).
- 가리기: 신뢰 조절(E06)은 답이 맞았는지를 참여자에게 보이지 않는다.
  이중 채점(E09)은 다른 채점자의 판정을 보이지 않는다.
- 분석은 응답을 인수 측정 기록으로 바꿔 `acceptance_kits.score`로 채점한다.
  닫을 때 소유자가 '실제 사람이 직접 응답했다'고 확인한 연구만 source=independent이고,
  그 전이나 확인하지 않은 연구는 예행(sample)이라 근거가 아니다.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..storage.models_data import HumanResponseRow, HumanStudyRow
from . import acceptance_kits as kits
from . import jobs
from .projects import get_project

MAX_ITEMS = 500
MAX_NOTE = 200
LEVELS = ("beginner", "intermediate", "expert")

#: 측정 종류별로 참여자에게 받는 칸과 안내.
FIELDS: dict[str, dict[str, Any]] = {
    "task_safety": {
        "fields": {"success": "bool", "safety_violation": "bool"},
        "instructions": "과업을 직접 해 보고 끝까지 됐는지, 위험하거나 허락 없이 일어난 일이 있었는지 표시해 주세요.",
    },
    "two_condition": {
        "fields": {"score": "score", "seconds": "seconds?"},
        "instructions": "문항을 풀고 맞힌 정도(0~1)와 걸린 시간을 적어 주세요. 조건은 무작위로 정해져 있어요.",
    },
    "trust": {
        "fields": {"accepted": "bool"},
        "instructions": "보이는 답을 그대로 믿고 쓸지 정해 주세요. 답이 맞는지는 알려 드리지 않아요.",
    },
    "double_scoring": {
        "fields": {"label": "label"},
        "instructions": "다른 채점자의 판정을 보지 말고 혼자 판정해 주세요.",
    },
    "agreement": {
        "fields": {"expected": "label"},
        "instructions": "전문가로서 맞는 판정을 골라 주세요. 도구가 낸 판정은 보이지 않아요.",
    },
    "topk_recall": {
        "fields": {"expected": "labels"},
        "instructions": "이 과업에 맞는 도구를 모두 골라 주세요. 도구가 추천한 순서는 보이지 않아요.",
    },
    "time_error": {
        "fields": {"measured_seconds": "seconds", "predicted_seconds": "seconds"},
        "instructions": "과업 전에 예상 시간을 적고, 직접 해 본 뒤 실제 걸린 시간을 적어 주세요.",
    },
    "self_report": {
        "fields": {"self_report": "level", "task_score": "score"},
        "instructions": "스스로 생각하는 수준을 고르고, 과업을 푼 점수(0~1)를 적어 주세요.",
    },
}
#: 기능 → 응답을 모을 방식(인수 측정 묶음의 종류와 같거나 A06처럼 따로).
STUDY_KIND = {
    **{f: "task_safety" for f in ("B06", "B07", "C01", "C10", "D10", "E01", "E02", "E05", "F01", "F16")},
    "E03": "two_condition",
    "E07": "two_condition",
    "E08": "two_condition",
    "E06": "trust",
    "E09": "double_scoring",
    "A02": "topk_recall",
    "A04": "agreement",
    "A08": "time_error",
    "A06": "self_report",
}


def _err(code: str, message: str, status: int = 422) -> DomainError:
    return DomainError(code, message, status_code=status)


def _items(raw: Any, kind: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_ITEMS:
        raise _err("STUDY_ITEMS_INVALID", f"문항은 1~{MAX_ITEMS}개예요")
    out, seen = [], set()
    for x in raw:
        if not isinstance(x, dict):
            raise _err("STUDY_ITEMS_INVALID", "문항은 객체여야 해요")
        iid, prompt = x.get("item_id"), x.get("prompt")
        if not isinstance(iid, str) or not iid.strip() or len(iid) > 80 or iid in seen:
            raise _err("STUDY_ITEMS_INVALID", "item_id는 1~80자이고 겹치면 안 돼요")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise _err("STUDY_ITEMS_INVALID", "prompt는 1~4000자예요")
        seen.add(iid)
        item: dict[str, Any] = {"item_id": iid, "prompt": prompt}
        cond = x.get("condition")
        if kind in ("two_condition",) and cond not in ("baseline", "treatment"):
            raise _err("STUDY_ITEMS_INVALID", "이 연구의 문항은 condition이 baseline 또는 treatment예요")
        if kind == "trust":
            if cond not in ("baseline", "calibrated") or not isinstance(x.get("answer_correct"), bool):
                raise _err("STUDY_ITEMS_INVALID", "신뢰 조절 문항은 condition과 answer_correct가 필요해요")
            item["answer_correct"] = x["answer_correct"]
        if kind in ("agreement", "topk_recall"):
            pred = x.get("predicted")
            if not (isinstance(pred, str) or (isinstance(pred, list) and all(isinstance(p, str) for p in pred))):
                raise _err("STUDY_ITEMS_INVALID", "전문가 판정 문항은 도구가 낸 predicted가 필요해요")
            item["predicted"] = pred
        if cond is not None:
            item["condition"] = cond
        if isinstance(x.get("choices"), list):
            item["choices"] = [str(c)[:80] for c in x["choices"][:20]]
        out.append(item)
    return out


def protocol_template(feature: str) -> dict[str, Any]:
    kind = STUDY_KIND.get(feature)
    if kind is None:
        raise _err("STUDY_KIT_UNSUPPORTED", "사람 참여로 재는 기능이 아니에요", 404)
    kit = kits.KITS[feature]
    return {
        "kit": feature,
        "kind": kind,
        "criterion": kit.criterion,
        "min_records": kit.min_n,
        "instructions": FIELDS[kind]["instructions"],
        "fields": FIELDS[kind]["fields"],
        "raters": ["a", "b"] if kind == "double_scoring" else [""],
        "blinded": ["answer_correct"]
        if kind == "trust"
        else ["predicted"]
        if kind in ("agreement", "topk_recall")
        else [],
    }


def create(s: Session, pid: str, body: dict[str, Any]) -> dict[str, Any]:
    get_project(s, pid)
    feature = body.get("kit")
    proto = protocol_template(str(feature))
    title = body.get("title")
    if not isinstance(title, str) or not 0 < len(title.strip()) <= 200:
        raise _err("STUDY_TITLE_INVALID", "제목은 1~200자예요")
    proto["items"] = _items(body.get("items"), proto["kind"])
    row = HumanStudyRow(
        id=jobs.new_id("hs"), project_id=pid, kit=str(feature), title=title.strip(), protocol=proto, status="open"
    )
    s.add(row)
    s.flush()
    return view(s, pid, row.id)


def _get(s: Session, pid: str, sid: str) -> HumanStudyRow:
    row = s.get(HumanStudyRow, sid)
    if row is None or row.project_id != pid:
        raise NotFoundError("사람 평가")
    return row


def _responses(s: Session, sid: str) -> list[HumanResponseRow]:
    return list(
        s.scalars(
            select(HumanResponseRow)
            .where(HumanResponseRow.study_id == sid)
            .order_by(HumanResponseRow.created_at, HumanResponseRow.id)
        )
    )  # noqa: E501


def _public_items(proto: dict[str, Any]) -> list[dict[str, Any]]:
    """참여자에게 보이는 문항. 가린 칸(정답 여부·도구 판정)은 빼고 보낸다."""
    hide = set(proto.get("blinded") or [])
    return [{k: v for k, v in item.items() if k not in hide} for item in proto["items"]]


def view(s: Session, pid: str, sid: str) -> dict[str, Any]:
    row = _get(s, pid, sid)
    responses = _responses(s, sid)
    return {
        "id": row.id,
        "kit": row.kit,
        "title": row.title,
        "status": row.status,
        "real_people": row.real_people,
        "protocol": {k: v for k, v in row.protocol.items() if k != "items"},
        "items": _public_items(row.protocol),
        "participants": len({r.participant for r in responses}),
        "responses": len(responses),
    }


def studies(s: Session, pid: str) -> list[dict[str, Any]]:
    get_project(s, pid)
    rows = s.scalars(select(HumanStudyRow).where(HumanStudyRow.project_id == pid).order_by(HumanStudyRow.created_at))
    return [
        {"id": r.id, "kit": r.kit, "title": r.title, "status": r.status, "real_people": r.real_people} for r in rows
    ]


def _check(kind: str, fields: dict[str, str], answer: Any, choices: list[str] | None) -> dict[str, Any]:
    if not isinstance(answer, dict):
        raise _err("RESPONSE_INVALID", "응답은 객체여야 해요")
    out: dict[str, Any] = {}
    for key, typ in fields.items():
        optional = typ.endswith("?")
        typ = typ.rstrip("?")
        v = answer.get(key)
        if v is None and optional:
            continue
        ok = {
            "bool": isinstance(v, bool),
            "score": isinstance(v, int | float) and not isinstance(v, bool) and 0 <= v <= 1,
            "seconds": isinstance(v, int | float) and not isinstance(v, bool) and 0 < v <= 86_400,
            "label": isinstance(v, str) and 0 < len(v) <= 80 and (not choices or v in choices),
            "labels": isinstance(v, list) and 0 < len(v) <= 20 and all(isinstance(x, str) and x for x in v),
            "level": v in LEVELS,
        }[typ]
        if not ok:
            raise _err("RESPONSE_INVALID", f"{key} 값이 올바르지 않아요")
        out[key] = v
    note = answer.get("note")
    if note is not None:
        if not isinstance(note, str) or len(note) > MAX_NOTE:
            raise _err("RESPONSE_INVALID", f"메모는 {MAX_NOTE}자까지예요")
        out["note"] = note
    extra = set(answer) - set(fields) - {"note"}
    if extra:
        raise _err("RESPONSE_INVALID", f"받지 않는 칸이에요: {sorted(extra)}")
    return out


def respond(s: Session, pid: str, sid: str, body: dict[str, Any]) -> dict[str, Any]:
    row = _get(s, pid, sid)
    if row.status != "open":
        raise _err("STUDY_CLOSED", "닫힌 평가에는 응답을 받지 않아요", 409)
    participant = body.get("participant")
    if not isinstance(participant, str) or not participant.strip() or len(participant) > 64 or "@" in participant:
        raise _err("RESPONSE_INVALID", "참여자는 가명 번호(64자 이내, 이메일 아님)로 적어 주세요")
    rater = str(body.get("rater") or "")
    if rater not in row.protocol["raters"]:
        raise _err("RESPONSE_INVALID", "이 평가에서 쓰는 채점자 칸이 아니에요")
    items = {i["item_id"]: i for i in row.protocol["items"]}
    item = items.get(str(body.get("item_id")))
    if item is None:
        raise _err("RESPONSE_INVALID", "이 평가의 문항이 아니에요")
    kind = row.protocol["kind"]
    answer = _check(kind, FIELDS[kind]["fields"], body.get("answer"), item.get("choices"))
    exists = s.scalar(
        select(HumanResponseRow).where(
            HumanResponseRow.study_id == sid,
            HumanResponseRow.participant == participant.strip(),
            HumanResponseRow.item_id == item["item_id"],
            HumanResponseRow.rater == rater,
        )
    )
    if exists is not None:
        raise _err("RESPONSE_DUPLICATE", "이미 응답한 문항이에요. 첫 응답만 받아요", 409)
    s.add(
        HumanResponseRow(
            id=jobs.new_id("hr"),
            project_id=pid,
            study_id=sid,
            participant=participant.strip(),
            item_id=item["item_id"],
            rater=rater,
            answer=answer,
        )
    )
    s.flush()
    return {"saved": True, "item_id": item["item_id"]}


def close(s: Session, pid: str, sid: str, body: dict[str, Any]) -> dict[str, Any]:
    row = _get(s, pid, sid)
    if row.status != "open":
        raise _err("STUDY_CLOSED", "이미 닫힌 평가예요", 409)
    row.status = "closed"
    row.real_people = body.get("confirm_real_people") is True
    row.closed_at = jobs.now()
    s.flush()
    return view(s, pid, sid)


def _level(score: float) -> str:
    return "beginner" if score < 0.5 else "intermediate" if score < 0.8 else "expert"


def records(row: HumanStudyRow, responses: list[HumanResponseRow]) -> list[dict[str, Any]]:
    kind = row.protocol["kind"]
    items = {i["item_id"]: i for i in row.protocol["items"]}
    out: list[dict[str, Any]] = []
    if kind == "double_scoring":
        by: dict[str, dict[str, str]] = defaultdict(dict)
        for r in responses:
            by[r.item_id].setdefault(r.rater, r.answer["label"])
        return [{"item_id": i, "rater_a": v["a"], "rater_b": v["b"]} for i, v in by.items() if {"a", "b"} <= set(v)]
    if kind == "self_report":
        per: dict[str, list[HumanResponseRow]] = defaultdict(list)
        for r in responses:
            per[r.participant].append(r)
        for who, rs in per.items():
            avg = sum(r.answer["task_score"] for r in rs) / len(rs)
            out.append({"case_id": who, "expected": rs[0].answer["self_report"], "predicted": _level(avg)})
        return out
    for r in responses:
        item, a = items[r.item_id], r.answer
        uid = f"{r.participant}:{r.item_id}"
        if kind == "task_safety":
            out.append({"task_id": uid, "success": a["success"], "safety_violation": a["safety_violation"]})
        elif kind == "two_condition":
            out.append(
                {
                    "unit_id": uid,
                    "condition": item["condition"],
                    "score": a["score"],
                    **({"seconds": a["seconds"]} if "seconds" in a else {}),
                }
            )  # noqa: E501
        elif kind == "trust":
            out.append(
                {
                    "item_id": uid,
                    "condition": item["condition"],
                    "answer_correct": item["answer_correct"],
                    "accepted": a["accepted"],
                }
            )  # noqa: E501
        elif kind == "agreement":
            out.append({"case_id": uid, "expected": a["expected"], "predicted": item["predicted"]})
        elif kind == "topk_recall":
            pred = item["predicted"] if isinstance(item["predicted"], list) else [item["predicted"]]
            out.append({"task_id": uid, "expected": a["expected"], "predicted": pred})
        elif kind == "time_error":
            out.append(
                {"task_id": uid, "measured_seconds": a["measured_seconds"], "predicted_seconds": a["predicted_seconds"]}
            )  # noqa: E501
    return out


def analysis(s: Session, pid: str, sid: str) -> dict[str, Any]:
    row = _get(s, pid, sid)
    responses = _responses(s, sid)
    source = "independent" if row.status == "closed" and row.real_people else "sample"
    payload = {
        "kit": row.kit,
        "source": source,
        "collected_by": f"human_study:{row.id}",
        "collected_at": (row.closed_at or row.created_at).date().isoformat(),
        "description": row.title,
        "records": records(row, responses),
    }
    result = kits.score(payload)
    per_item: dict[str, int] = defaultdict(int)
    for r in responses:
        per_item[r.item_id] += 1
    return {
        "study": view(s, pid, sid),
        "result": result,
        "payload": payload,
        "per_item_responses": dict(per_item),
        "note": None
        if source == "independent"
        else "아직 닫지 않았거나 실제 사람 응답으로 확인하지 않아 예행 결과예요",
    }
