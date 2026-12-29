"""블라인드 사람 검수의 계산 부분(P5-05). DB도 네트워크도 쓰지 않아 화면과 스크립트가 같이 부른다.

양식에는 가린 질문·근거·답과 임의 번호만 담는다. 어느 구성의 답인지, 원래 순서, 정답, 자동 점수는 풀이 열쇠에만 있다.
실제 참여자(study)와 지어낸 응답(rehearsal)은 번호를 만드는 소금부터 달라 한 파일에 섞이지 않는다.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import json
from collections.abc import Iterable, Mapping
from itertools import combinations
from typing import Any, NamedTuple

from ..errors import DomainError
from .crowd_review import COLUMNS, VERDICTS

FORM_COLUMNS = [*COLUMNS, "OUTPUT:verdict", "ASSIGNMENT:worker_id"]
PREFIX = {"study": "P", "rehearsal": "TEST"}


class Item(NamedTuple):
    """한 구성이 한 문항에 낸 답."""

    system: str
    case: str
    question: str
    answer: str
    evidence: str


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=422)


def rater_codes(kind: str, count: int) -> list[str]:
    return [f"{PREFIX[kind]}-{i:02d}" for i in range(1, count + 1)]


def _token(salt: str, item: Item) -> str:
    # 구성이 아니라 보이는 글로 만든다. 두 구성이 같은 근거로 같은 답을 내면 한 번만 묻고 양쪽에 센다.
    text = json.dumps([item.question, item.answer, item.evidence], ensure_ascii=False)
    return hmac.new(salt.encode(), text.encode(), hashlib.sha256).hexdigest()[:20]


def key(items: Iterable[Item], salt: str) -> dict[str, list[list[str]]]:
    """풀이 열쇠: 임의 번호 → [구성, 문항]. 평가자에게 주지 않는다."""
    out: dict[str, list[list[str]]] = {}
    for x in items:
        out.setdefault(_token(salt, x), []).append([x.system, x.case])
    return out


def tasks(items: Iterable[Item], salt: str, rater: str) -> list[dict[str, str]]:
    """한 사람이 볼 문항. 순서는 사람마다 다르고 구성·원래 순서와 관계가 없다."""
    found = {_token(salt, x): x for x in items}
    order = sorted(found, key=lambda t: hmac.new(salt.encode(), f"{rater}|{t}".encode(), hashlib.sha256).digest())
    return [dict(zip(COLUMNS, (t, found[t].question, found[t].answer, found[t].evidence), strict=True)) for t in order]


def tsv(rows: list[dict[str, str]], rater: str, verdicts: Mapping[str, str] | None = None) -> str:
    buffer = io.StringIO()
    out = csv.DictWriter(buffer, FORM_COLUMNS, dialect="excel-tab", lineterminator="\n")
    out.writeheader()
    for r in rows:
        said = (verdicts or {}).get(r["INPUT:task_id"], "")
        out.writerow({**r, "OUTPUT:verdict": said, "ASSIGNMENT:worker_id": rater})
    return buffer.getvalue()


# ---------------------------------------------------------------- 응답 읽기와 계산


def read(
    text: str, keys: Mapping[str, Mapping[str, Any]], codes: Mapping[str, list[str]]
) -> tuple[str, dict[str, dict[str, float]]]:
    """응답 파일 하나 → (종류, {평가자 번호: {문항 번호: 점수}}). 한 줄이라도 틀리면 아무것도 돌려주지 않는다."""
    try:
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), dialect="excel-tab")
        lines = list(reader)
    except csv.Error as exc:
        raise _error("REVIEW_FORMAT", "탭으로 나눈 결과 파일이 아니에요") from exc
    needed = ("INPUT:task_id", "OUTPUT:verdict", "ASSIGNMENT:worker_id")
    if missing := [c for c in needed if c not in (reader.fieldnames or [])]:
        raise _error("REVIEW_FORMAT", f"필요한 열이 없어요: {', '.join(missing)}")
    kinds: set[str] = set()
    votes: dict[str, dict[str, float]] = {}
    for n, line in enumerate(lines, 2):
        task, said, rater = ((line[c] or "").strip() for c in needed)
        kind = next((k for k, x in keys.items() if task in x), None)
        if kind is None:
            raise _error("REVIEW_UNKNOWN_TASK", f"{n}번째 줄: 이 검수에서 만든 문항이 아니에요")
        kinds.add(kind)
        if rater not in codes[kind]:
            raise _error("REVIEW_RATER_UNKNOWN", f"{n}번째 줄: 이 검수에서 나눠 준 평가자 번호가 아니에요")
        if not said:
            continue  # 답하지 않은 문항. 0점이 아니라 누락으로 센다
        verdict = VERDICTS.get(said.lower())
        if verdict is None:
            raise _error("REVIEW_FORMAT", f"{n}번째 줄: 판정(맞음·일부 맞음·틀림)이나 작업자 번호를 확인하세요")
        mine = votes.setdefault(rater, {})
        if mine.get(task, verdict) != verdict:
            raise _error("REVIEW_CONFLICT", f"{n}번째 줄: 같은 사람이 같은 문항에 다른 판정을 적었어요")
        mine[task] = verdict
    if len(kinds) > 1:
        raise _error("REVIEW_KIND_MIXED", "실제 검수와 예행 응답이 한 파일에 섞여 있어요")
    if not votes:
        raise _error("REVIEW_EMPTY", "읽을 수 있는 판정이 없어요")
    return kinds.pop(), votes


def _agreement(units: list[list[float]]) -> dict[str, Any]:
    """두 사람 이상이 본 답만으로 계산한다. 단순 일치율과 Krippendorff alpha(점수 차이의 제곱)."""
    units = [u for u in units if len(u) > 1]
    if not units:
        return {"tasks": 0, "exact": None, "alpha": None}
    pairs = [[a == b for a, b in combinations(u, 2)] for u in units]
    values = [v for u in units for v in u]
    n = len(values)
    seen = sum(sum((a - b) ** 2 for a in u for b in u) / (len(u) - 1) for u in units) / n
    chance = sum((a - b) ** 2 for a in values for b in values) / (n * (n - 1))
    return {
        "tasks": len(units),
        "exact": sum(sum(p) / len(p) for p in pairs) / len(pairs),
        # 모두 같은 점수만 주면 우연 일치와 가를 수 없다. 1이 아니라 해당 없음이다.
        "alpha": 1 - seen / chance if chance else None,
    }


def score(
    answer_key: Mapping[str, list[list[str]]],
    responses: Mapping[str, Mapping[str, float]],
    planned: int,
    systems: Iterable[str],
) -> dict[str, Any]:
    """평가자·응답·누락 수와 일치도, 구성별 평균. 응답이 없으면 점수는 None(미측정)이다."""
    votes: dict[str, list[float]] = {}
    for mine in responses.values():
        for t, v in mine.items():
            votes.setdefault(t, []).append(v)
    mean = {t: sum(v) / len(v) for t, v in votes.items()}
    given = sum(len(x) for x in responses.values())
    listed = []
    for name in systems:
        ids = {i for i, owners in answer_key.items() if any(owner == name for owner, _ in owners)}
        rated = ids & mean.keys()
        value = sum(mean[i] for i in rated) / len(rated) if rated else None
        listed.append({"system": name, "answers": len(ids), "rated": len(rated), "mean": value})
    return {
        "raters": len(responses),
        "planned_raters": planned,
        "absent_raters": planned - len(responses),
        "tasks": len(answer_key),
        "responses": given,
        "missing": len(responses) * len(answer_key) - given,
        "single_rated": sum(len(v) == 1 for v in votes.values()),
        "unrated": len(answer_key) - len(votes),
        "agreement": _agreement(list(votes.values())),
        "systems": listed,
    }


# ---------------------------------------------------------------- 오프라인 양식

TEXT = {
    "ko": {
        "title": "답변 검수",
        "intro": "질문과 근거를 읽고 답이 맞는지 골라 주세요. 근거에 없는 내용이면 틀림이에요. "
        "답은 여러 방식으로 만들었고, 어느 방식인지는 적혀 있지 않아요.",
        "privacy": "이 파일은 인터넷에 연결하지 않아요. 이름이나 이메일을 적지 마세요. "
        "다 고르면 응답 파일을 저장해 양식을 준 사람에게 돌려주세요.",
        "test": "예행용 양식이에요. 이 응답은 실제 참여자 수에 넣지 않아요.",
        "rater": "평가자 번호",
        "question": "질문",
        "evidence": "근거",
        "answer": "답",
        "none": "보여 줄 근거가 없어요",
        "correct": "맞음",
        "partial": "일부 맞음",
        "wrong": "틀림",
        "save": "응답 파일 저장",
        "done": "고른 문항",
        "item": "문항",
    },
    "en": {
        "title": "Answer review",
        "intro": "Read the question and the evidence, then choose whether the answer is right. "
        "Choose Wrong if the evidence does not support it. "
        "The answers come from different setups, and the form does not say which.",
        "privacy": "This file does not use the internet. Do not enter your name or email. "
        "When you finish, save the response file and return it to the person who sent you this form.",
        "test": "This is a rehearsal form. Its responses are not counted as real participants.",
        "rater": "Rater code",
        "question": "Question",
        "evidence": "Evidence",
        "answer": "Answer",
        "none": "No evidence to show",
        "correct": "Correct",
        "partial": "Partly correct",
        "wrong": "Wrong",
        "save": "Save response file",
        "done": "Answered",
        "item": "Item",
    },
}

# 앱 밖에서 여는 파일이라 앱의 색 토큰을 불러오지 못한다. 색을 새로 정하지 않고 시스템 색 이름만 쓴다.
STYLE = (
    ":root{color-scheme:light dark}body{font:1rem/1.6 system-ui,sans-serif;max-width:44rem;margin:0 auto;padding:1rem}"
    "fieldset{margin:1.5rem 0;padding:1rem;border:1px solid GrayText;border-radius:.5rem;min-width:0}"
    "p,dd{overflow-wrap:anywhere}dt{font-weight:600}dd{margin:0 0 .75rem}"
    "label{display:inline-flex;align-items:center;gap:.5rem;min-height:2.75rem;margin-right:1.25rem}"
    "footer{position:sticky;bottom:0;padding:.75rem 0;background:Canvas;border-top:1px solid GrayText}"
    "button{font:inherit;min-height:2.75rem;padding:0 1rem}"
)
SCRIPT = """
const f=document.forms[0],rows=JSON.parse(document.getElementById("rows").textContent);
const code=f.dataset.rater,cols=["INPUT:task_id","OUTPUT:verdict","ASSIGNMENT:worker_id"];
const said=r=>new FormData(f).get(r)||"";
const count=()=>{document.getElementById("n").textContent=rows.filter(said).length};
let saved=true;
f.addEventListener("change",()=>{saved=false;count()});
f.addEventListener("submit",e=>{e.preventDefault();
const text=[cols,...rows.map(r=>[r,said(r),code])].map(x=>x.join("\\t")).join("\\n")+"\\n";
const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([text],{type:"text/tab-separated-values"}));
a.download="responses-"+code+".tsv";a.click();saved=true});
addEventListener("beforeunload",e=>{if(!saved)e.preventDefault()});
count();
"""


def page(rows: list[dict[str, str]], rater: str, kind: str, lang: str) -> str:
    """브라우저에서 바로 여는 양식. 밖으로 연결할 수 없게 막고, 응답은 파일로만 저장한다."""
    t, e = TEXT[lang], html.escape
    parts = []
    for n, r in enumerate(rows, 1):
        tid = e(r["INPUT:task_id"])
        picks = "".join(
            f'<label><input type="radio" name="{tid}" value="{v}">{e(t[v])}</label>'
            for v in ("correct", "partial", "wrong")
        )
        parts.append(
            f"<fieldset><legend>{e(t['item'])} {n} / {len(rows)}</legend><dl>"
            f"<dt>{e(t['question'])}</dt><dd>{e(r['INPUT:question'])}</dd>"
            f"<dt>{e(t['evidence'])}</dt><dd>{e(r['INPUT:evidence']) or e(t['none'])}</dd>"
            f"<dt>{e(t['answer'])}</dt><dd>{e(r['INPUT:answer'])}</dd></dl>{picks}</fieldset>"
        )
    ids = json.dumps([r["INPUT:task_id"] for r in rows])
    test = f"<p><strong>{e(t['test'])}</strong></p>" if kind == "rehearsal" else ""
    return (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; form-action 'none'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{e(t['title'])} {e(rater)}</title><style>{STYLE}</style></head><body><main>"
        f"<h1>{e(t['title'])}</h1>{test}<p>{e(t['intro'])}</p><p>{e(t['privacy'])}</p>"
        f'<p>{e(t["rater"])}: {e(rater)}</p><form data-rater="{e(rater)}">{"".join(parts)}'
        f'<footer><p role="status">{e(t["done"])}: <span id="n">0</span> / {len(rows)}</p>'
        f"<button>{e(t['save'])}</button></footer></form></main>"
        f'<script type="application/json" id="rows">{ids}</script><script>{SCRIPT}</script></body></html>'
    )
