"""v6.1 Evidence DNA 영수증 — 단계별 실측 ms·인용 원문 대조·독해 게이트 판정·토큰/비용.

모든 숫자는 실제 실행에서 잰 값이거나, 그 단계가 돌지 않았으면 None(미측정 —)이다.
가짜 숫자를 채우지 않는다. 독해 게이트(reader_gate)는 기본 꺼짐이고, 점수를 주입했을 때만
결정론적으로 열고 닫는다(ONNX 모델 다운로드 없음).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Any

from . import generate as gen
from . import reader_gate as gate

TIMELINE_KEYS: tuple[str, ...] = ("retrieve", "rerank", "gate", "verify", "format")

_CITE = re.compile(r"\[(\d+)\]")


# ---------------------------------------------------------------- 1. 단계별 실측 ms 타임라인


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _node_type(stage: Any) -> str:
    name = str(_field(stage, "name", ""))
    return name.split(":", 1)[1] if ":" in name else name


def _is_answer(stage: Any) -> bool:
    return ":answer." in str(_field(stage, "name", ""))


def classify_stages(stages: Sequence[Any]) -> tuple[list[Any], list[Any]]:
    """엔진 단계를 retrieve(검색·융합·확장·필터)와 rerank로 나눈다. answer 단계는 생성이라 뺀다."""
    retrieve: list[Any] = []
    rerank: list[Any] = []
    for st in stages:
        if _is_answer(st):
            continue
        if _node_type(st).startswith("rerank."):
            rerank.append(st)
        else:
            retrieve.append(st)
    return retrieve, rerank


def _ms(stages: Sequence[Any]) -> float | None:
    if not stages:
        return None
    return round(sum(float(_field(st, "latency_ms", 0.0) or 0.0) for st in stages), 3)


def stage_timings(
    stages: Sequence[Any],
    *,
    gate_ms: float | None = None,
    verify_ms: float | None = None,
    format_ms: float | None = None,
) -> list[dict[str, Any]]:
    """5단계(retrieve / rerank / gate / verify / format) 실측 타임라인.

    retrieve·rerank는 엔진이 단계마다 잰 latency_ms의 합(단계가 없으면 None).
    gate·verify·format은 호출자가 perf_counter로 잰 값(그 단계를 돌지 않았으면 None).
    """
    retrieve, rerank = classify_stages(stages)
    rows = [
        ("retrieve", _ms(retrieve), "engine_stages", len(retrieve)),
        ("rerank", _ms(rerank), "engine_stages", len(rerank)),
        ("gate", None if gate_ms is None else round(gate_ms, 3), "perf_counter", None if gate_ms is None else 1),
        (
            "verify",
            None if verify_ms is None else round(verify_ms, 3),
            "perf_counter",
            None if verify_ms is None else 1,
        ),
        (
            "format",
            None if format_ms is None else round(format_ms, 3),
            "perf_counter",
            None if format_ms is None else 1,
        ),
    ]
    return [
        {
            "key": key,
            "duration_ms": duration,
            "measured": duration is not None,
            "source": source,
            "steps": steps,
        }
        for key, duration, source, steps in rows
    ]


def timings_total(timings: Sequence[dict[str, Any]]) -> float:
    return round(sum(float(t["duration_ms"]) for t in timings if t.get("measured")), 3)


# ---------------------------------------------------------------- 2. 인용 원문 대조(QUOTE VERIFIED)


def _fold(text: str) -> tuple[str, list[int]]:
    """NFKC·소문자·공백 접기. 접힌 글자마다 원문 위치를 함께 돌려준다."""
    chars: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        folded = unicodedata.normalize("NFKC", ch).casefold()
        for c in folded:
            if c.isspace():
                if not chars or chars[-1] == " ":
                    continue
                chars.append(" ")
                origin.append(i)
            else:
                chars.append(c)
                origin.append(i)
    if chars and chars[-1] == " ":
        chars.pop()
        origin.pop()
    return "".join(chars), origin


def _span_in(folded: tuple[str, list[int]], size: int, quote: str) -> tuple[int, int] | None:
    """접어 둔 글에서 인용을 찾아 원문 [start, end) 위치로 되돌린다."""
    text, origin = folded
    wanted, _ = _fold(quote)
    pos = text.find(wanted) if wanted else -1
    if pos < 0:
        return None
    return origin[pos], min(origin[pos + len(wanted) - 1] + 1, size)


def find_span(chunk_text: str, quote: str) -> tuple[int, int] | None:
    """인용 문장이 근거 글 안에 그대로 있는가. 있으면 원문 [start, end) 위치."""
    return _span_in(_fold(chunk_text), len(chunk_text), quote)


_PER_ONE = re.compile(r"(?<![\d.,])1(?=\s?(?:년|회|번|인)(?:에|당|\s))")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> list[str]:
    """쉼표를 뗀 숫자 목록. 바꿔 쓴 문장도 숫자만은 근거와 같아야 한다. '매년'을 '1년에'로 쓴 1은 세지 않는다."""
    plain = _PER_ONE.sub(" ", unicodedata.normalize("NFKC", text))
    return [n.replace(",", "") for n in _NUMBER.findall(plain)]


def _missing_numbers(quote: str, source: str) -> list[str]:
    """답에만 있는 숫자. 날짜의 앞 0과 50%·0.5처럼 적는 법만 다른 값은 같은 숫자로 본다."""
    have = {Decimal(n) for n in _numbers(source)}
    percent = set(re.findall(r"(\d[\d,]*(?:\.\d+)?)\s?%", unicodedata.normalize("NFKC", f"{quote} {source}")))
    scaled = {Decimal(p.replace(",", "")) for p in percent}

    def known(n: Decimal) -> bool:
        return n in have or (n in scaled and n / 100 in have) or (n * 100 in scaled and n * 100 in have)

    return [n for n in _numbers(quote) if not known(Decimal(n))]


def _cit_fields(c: Any) -> tuple[str, str, int | None, int | None]:
    loc = _field(c, "locator", None)
    return (
        str(_field(c, "id", "")),
        str(_field(c, "chunk_id", "")),
        _field(c, "evidence_no", None),
        _field(loc, "page", None) if loc is not None else None,
    )


def _cell_at(text: str, cell: dict[str, Any]) -> tuple[int, int] | None:
    """청크 글에서 'B4 (머리글): 값' 칸의 위치. 주소와 값이 함께 있어야 한다."""
    for m in re.finditer(rf"(?<![A-Z0-9]){re.escape(cell['address'])} \(", text):
        end = re.search(r" \| (?=[A-Z]{1,3}\d+ \()|\n", text[m.start() :])
        piece = text[m.start() : m.start() + end.start()] if end else text[m.start() :]
        if re.search(rf"\): ?{re.escape(str(cell['value']))}(?![\d.])", piece):
            return m.start(), m.start() + len(piece)
    return None


def _cell_in(text: str, cell: dict[str, Any]) -> bool:
    return _cell_at(text, cell) is not None


def verify_quotes(
    answer: str | None,
    citations: Sequence[Any],
    texts: dict[str, str],
    *,
    support: dict[str, list[str]] | None = None,
    generated: bool = False,
    machine_read: Collection[str] = (),
    table: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """답 문장마다 인용한 근거 청크 글 안에 그대로 존재하는지 결정론 대조한다.

    - 답에 [n]이 있으면 그 번호의 인용만, 없으면(추출형) 인용된 모든 근거를 본다.
    - 인용 하나라도 대조에 실패하면 전체 quote_verified=false. 답·인용이 없으면 None(미측정).
    - quote_verified는 글자가 같은지만 뜻한다. generated=True(LLM이 쓴 답)면 글자가 다르다는 이유로 틀렸다고 하지 않고
      quote_state로 구분한다: exact(글자 일치) · paraphrased(바꿔 씀, 뜻은 확인 안 함) ·
      numbers_missing(인용한 근거에 없는 숫자가 답에 있음) · mismatch(옮겨 적은 답인데 원문에 없음).
    - table은 표 계산 답의 칸 목록이다. 답 문장 대신 쓴 칸이 인용한 청크에 있는지 보고 calculated로 표시한다.
    - machine_read는 OCR·비전 모델이 읽은 청크다. 글자가 같아도 원본 이미지와 같다는 뜻은 아니어서 따로 표시한다.
    """
    citations = list(citations)
    entries: list[dict[str, Any]] = []
    if not answer or not citations:
        return {
            "quote_verified": None,
            "quote_state": None,
            "machine_read": False,
            "checked": 0,
            "verified": 0,
            "checked_sentences": 0,
            "matched_sentences": 0,
            "unmatched_sentences": [],
            "citations": [],
        }
    per: dict[int, dict[str, Any]] = {}
    by_no: dict[int, list[int]] = {}
    for idx, c in enumerate(citations):
        cid, chunk_id, evidence_no, page = _cit_fields(c)
        per[idx] = {
            "citation_id": cid,
            "chunk_id": chunk_id,
            "evidence_no": evidence_no,
            "checked_sentences": 0,
            "matched_sentences": 0,
            "quote": None,
            "match_span": None,
            "quote_verified": None,
        }
        if evidence_no is not None:
            by_no.setdefault(int(evidence_no), []).append(idx)
    folded_cache: dict[str, tuple[str, list[int]]] = {}

    def span_for(chunk_id: str, quote: str) -> tuple[int, int] | None:
        text = texts.get(chunk_id)
        if text is None:
            return None
        if chunk_id not in folded_cache:
            folded_cache[chunk_id] = _fold(text)
        return _span_in(folded_cache[chunk_id], len(text), quote)

    if table is not None:
        for idx, row in per.items():
            sources = (support or {}).get(row["chunk_id"]) or [row["chunk_id"]]
            cells = [c for c in table["cells"] if c["chunk_id"] in sources]
            hits = [c for c in cells if _cell_in(texts.get(c["chunk_id"], ""), c)]
            row["checked_sentences"], row["matched_sentences"] = len(cells), len(hits)
            row["quote_verified"] = len(hits) == len(cells) if cells else None
            row["machine_read"] = any(cid in machine_read for cid in sources)
            page = _cit_fields(citations[idx])[3]
            at = _cell_at(texts[hits[0]["chunk_id"]], hits[0]) if hits else None
            if at is not None:
                row["quote"] = f"{hits[0]['address']}: {hits[0]['value']}"
                row["match_span"] = {"chunk_id": hits[0]["chunk_id"], "start": at[0], "end": at[1], "page": page}
        rows = list(per.values())
        judged = [r for r in rows if r["quote_verified"] is not None]
        total, hit = sum(r["checked_sentences"] for r in rows), sum(r["matched_sentences"] for r in rows)
        whole = bool(judged) and total >= len(table["cells"]) and hit == total
        return {
            "quote_verified": whole,
            "quote_state": "calculated" if whole else "mismatch",
            "machine_read": any(r["machine_read"] for r in rows),
            "missing_numbers": [],
            "checked": len(judged),
            "verified": sum(1 for r in judged if r["quote_verified"]),
            "checked_sentences": total,
            "matched_sentences": hit,
            "unmatched_sentences": [],
            "citations": rows,
        }

    checked_sentences = 0
    matched_sentences = 0
    unmatched: list[str] = []
    missing_numbers: list[str] = []

    def cited_text(rows: Sequence[int]) -> str:
        ids = [i for idx in rows for i in (support or {}).get(per[idx]["chunk_id"]) or [per[idx]["chunk_id"]]]
        return "\n".join(texts.get(i, "") for i in dict.fromkeys(ids))

    def match_in(row: dict[str, Any], quote: str) -> tuple[str, int, int] | None:
        chunk_ids = (support or {}).get(row["chunk_id"]) or [row["chunk_id"]]
        for chunk_id in chunk_ids:
            span = span_for(chunk_id, quote)
            if span is not None:
                return chunk_id, span[0], span[1]
        return None

    def record(row: dict[str, Any], quote: str, found: tuple[str, int, int] | None) -> None:
        row["checked_sentences"] += 1
        if found is None:
            return
        row["matched_sentences"] += 1
        if row["quote"] is None:
            row["quote"] = quote
            row["match_span"] = {"chunk_id": found[0], "start": found[1], "end": found[2], "page": None}

    for raw_sentence in gen.split_sentences(answer):
        sentence = raw_sentence.strip()
        if not sentence:
            continue
        nums = sorted({int(n) for n in _CITE.findall(sentence)})
        quote = re.sub(r"\s+([.,!?;:。])", r"\1", _CITE.sub("", sentence)).strip()
        if not quote:
            continue
        checked_sentences += 1
        if nums:
            # [n]을 단 문장은 그 번호의 인용마다 대조 결과를 남긴다.
            targets = sorted({i for n in nums for i in by_no.get(n, [])})
            any_hit = False
            for idx in targets:
                found = match_in(per[idx], quote)
                record(per[idx], quote, found)
                any_hit = any_hit or found is not None
        else:
            # 추출형은 문장마다 실제로 들어 있던 근거 한 곳에만 붙인다.
            targets = list(range(len(citations)))
            any_hit = False
            for idx in targets:
                found = match_in(per[idx], quote)
                if found is not None:
                    record(per[idx], quote, found)
                    any_hit = True
                    break
            if not any_hit:
                # 어느 근거에도 없는 문장은 인용 전부에 미일치로 센다.
                for idx in targets:
                    record(per[idx], quote, None)
        if any_hit:
            matched_sentences += 1
        else:
            unmatched.append(quote)
            if generated:
                missing_numbers += _missing_numbers(quote, cited_text(targets))

    for idx, row in per.items():
        if row["checked_sentences"] == 0:
            row["quote_verified"] = None
        else:
            row["quote_verified"] = (
                row["matched_sentences"] == row["checked_sentences"] and row["matched_sentences"] > 0
            )
        page = _cit_fields(citations[idx])[3]
        sources = (support or {}).get(row["chunk_id"]) or [row["chunk_id"]]
        row["machine_read"] = any(cid in machine_read for cid in sources)
        if row["match_span"] is not None and page is not None:
            row["match_span"]["page"] = page
        entries.append(row)
    verified = sum(1 for row in entries if row["quote_verified"] is True)
    checked = sum(1 for row in entries if row["quote_verified"] is not None)
    overall = (verified == checked) if checked > 0 else None
    read_by_model = any(row["machine_read"] for row in entries)
    if overall is None:
        state = None
    elif overall:
        state = "exact"
    elif not generated:
        state = "mismatch"
    else:
        state = "numbers_missing" if missing_numbers else "paraphrased"
    return {
        "quote_verified": overall,
        "quote_state": state,
        "machine_read": read_by_model,
        "missing_numbers": list(dict.fromkeys(missing_numbers))[:20],
        "checked": checked,
        "verified": verified,
        "checked_sentences": checked_sentences,
        "matched_sentences": matched_sentences,
        "unmatched_sentences": unmatched[:20],
        "citations": entries,
    }


# ---------------------------------------------------------------- 3. 독해 게이트(reader_gate) opt-in


def parse_gate_request(value: Any) -> dict[str, Any] | None:
    """요청의 reader_gate 옵션을 읽는다. 꺼짐(None/False)이면 None. 잘못된 값은 ValueError."""
    if value is None or value is False:
        return None
    if value is True:
        return {"language": "ko", "scores": None, "spans": None, "source": "none"}
    if not isinstance(value, dict):
        raise ValueError("reader_gate는 true 또는 {enabled, language, scores, spans} 객체여야 해요")
    if value.get("enabled") is False:
        return None
    language = value.get("language") or "ko"
    if not isinstance(language, str):
        raise ValueError("reader_gate.language는 문자열이어야 해요")
    gate.policy_for(language)  # 측정하지 않은 언어는 ValueError로 실패한다
    scores = value.get("scores")
    if scores is not None:
        if not isinstance(scores, list) or any(
            isinstance(s, bool) or not isinstance(s, (int, float)) or not math.isfinite(float(s)) for s in scores
        ):
            raise ValueError("reader_gate.scores는 유한한 숫자 목록이어야 해요")
        scores = [float(s) for s in scores]
    spans = value.get("spans")
    if spans is not None:
        if not isinstance(spans, list):
            raise ValueError("reader_gate.spans는 [시작, 끝] 목록이어야 해요")
        cleaned: list[list[int] | None] = []
        for span in spans:
            if span is None:
                cleaned.append(None)
            elif (
                isinstance(span, (list, tuple))
                and len(span) == 2
                and all(isinstance(x, int) and not isinstance(x, bool) for x in span)
                and 0 <= span[0] < span[1]
            ):
                cleaned.append([span[0], span[1]])
            else:
                raise ValueError("reader_gate.spans의 각 항목은 [시작, 끝] 정수 쌍 또는 null이어야 해요")
        spans = cleaned
    return {
        "language": language,
        "scores": scores,
        "spans": spans,
        "source": "injected" if scores is not None else "none",
    }


def disabled_gate() -> dict[str, Any]:
    return {
        "enabled": False,
        "open": None,
        "score": None,
        "threshold": None,
        "language": None,
        "scored": False,
        "best_index": None,
        "reason": None,
    }


NO_READER_SCORE = "독해 점수가 없어 게이트를 열지 못했어요 — 모델 라이브러리에서 Reader Gate 모델을 설치하세요"


def gate_view(
    policy: gate.ReaderPolicy,
    decision: gate.GateDecision | None,
    *,
    source: str,
    reason: str | None = None,
    reader_sentence: bool = False,
) -> dict[str, Any]:
    """화면·평가 기록에 남기는 게이트 판정. decision이 없으면 점수가 없어 닫힌 것이다."""
    scored = decision is not None and decision.best_index is not None
    return {
        "enabled": True,
        "language": policy.language,
        "policy_model": policy.model,
        "score_kind": policy.score,
        "threshold": policy.threshold,
        "source": source,
        "open": bool(decision and decision.open),
        "score": round(decision.score, 4) if decision is not None and scored else None,
        "scored": scored,
        "best_index": decision.best_index if decision is not None else None,
        "reason": reason,
        "reader_sentence": reader_sentence,
    }


def _injected(options: dict[str, Any], evidence_count: int) -> tuple[gate.ReaderPolicy, str, list[float] | None]:
    policy = gate.policy_for(str(options.get("language") or "ko"))
    scores = options.get("scores")
    if scores is not None and len(scores) != evidence_count:
        raise ValueError("reader_gate.scores 개수가 근거 개수와 달라요")
    return policy, str(options.get("source", "none")), scores


def apply_reader_gate(
    question: str,
    evidence: Sequence[gen.EvidenceItem],
    options: dict[str, Any],
    *,
    max_sentences: int = 3,
    min_overlap: float = 0.34,
) -> tuple[gen.GenResult, dict[str, Any]]:
    """요청이 직접 준 점수로 판정하고 답을 만든다. 점수가 없으면 닫힌 것으로 본다.

    닫힘 → 보류(notes.reason에 사유). 열림 → 게이트 1등 근거의 문장 + 추출형 문장(notes.reader_sentence).
    모델로 점수를 내는 길은 runtime/answering.py가 맡는다.
    """
    policy, source, scores = _injected(options, len(evidence))
    if scores is None:
        note = gate.decide([], policy.threshold).note()
        res = gen.GenResult(None, [], "abstained", notes={**note, "reason": NO_READER_SCORE})
        return res, gate_view(policy, None, source=source, reason=NO_READER_SCORE)
    spans = options.get("spans")
    if spans is not None and len(spans) != len(evidence):
        raise ValueError("reader_gate.spans 개수가 근거 개수와 달라요")
    res, decision = gate.gated_extractive(
        question, evidence, scores, policy, spans, max_sentences=max_sentences, min_overlap=min_overlap
    )
    return res, gate_view(
        policy,
        decision,
        source=source,
        reason=res.notes.get("reason"),
        reader_sentence=bool(res.notes.get("reader_sentence")),
    )


def gate_decision_only(options: dict[str, Any], evidence_count: int) -> tuple[bool, dict[str, Any]]:
    """LLM 답변 노드 앞에서 요청이 준 점수로 판정만 한다(열리면 LLM 호출 진행, 닫히면 보류)."""
    policy, source, scores = _injected(options, evidence_count)
    if scores is None:
        return False, gate_view(policy, None, source=source, reason=NO_READER_SCORE)
    decision = gate.decide(scores, policy.threshold)
    reason = None if decision.open else "독해 점수가 문턱보다 낮아 보류했어요"
    return decision.open, gate_view(policy, decision, source=source, reason=reason)


# ---------------------------------------------------------------- 4. Evidence DNA 영수증


def build_evidence_dna(
    *,
    mode: str,
    answer_status: str | None,
    gate_info: dict[str, Any] | None,
    quote: dict[str, Any],
    cells: dict[str, Any],
    abstain_reason: str | None,
    tokens_in: int | None,
    tokens_out: int | None,
    cost: float | None,
    llm_called: bool,
    paid_call: bool,
    timings: Sequence[dict[str, Any]] | None = None,
    truncated: bool = False,
) -> dict[str, Any]:
    """응답·평가 기록에 남기는 Evidence DNA 요약(근거 상태·게이트·보류 사유·실측 토큰/비용)."""
    review_reasons: list[str] = []
    if cells.get("needs_human_review", 0) > 0:
        review_reasons.append("low_confidence_cells")
    quote_state = quote.get("quote_verified")
    match = quote.get("quote_state")
    notices: list[str] = []
    if answer_status == "answered" and quote_state is False:
        if match == "paraphrased":
            # 바꿔 쓴 답은 글자 대조로 맞고 틀림을 가릴 수 없다. 틀렸다고 표시하지 않고 확인하지 못했다고 밝힌다.
            notices.append("meaning_unchecked")
        else:
            review_reasons.append("quote_numbers_missing" if match == "numbers_missing" else "quote_unverified")
    if answer_status == "answered" and quote_state is None:
        review_reasons.append("quote_not_checked")
    if answer_status == "answered" and quote.get("machine_read"):
        review_reasons.append("machine_read_source")
    if answer_status == "answered" and truncated:
        review_reasons.append("answer_truncated")
    if cells.get("stored_formula_used", 0) > 0:
        notices.append("stored_formula_used")
    if cells.get("human_approved_used", 0) > 0:
        notices.append("human_approved_used")
    required = bool(review_reasons) and answer_status == "answered"
    if answer_status == "error":
        status = "error"
    elif answer_status == "abstained":
        status = "abstained"
    elif answer_status == "answered":
        status = "review_required" if required else ("verified" if quote_state is True else "unverified")
    else:
        status = "retrieve_only" if mode == "retrieve" else "no_answer"
    if tokens_in is not None and tokens_out is not None:
        tokens = {"input": tokens_in, "output": tokens_out, "measured": True, "llm_called": llm_called}
    elif llm_called:
        tokens = {"input": None, "output": None, "measured": False, "llm_called": True}
    else:
        tokens = {"input": 0, "output": 0, "measured": True, "llm_called": False}
    if cost is not None:
        cost_info = {"amount": cost, "measured": True, "paid_call": True}
    elif paid_call:
        cost_info = {"amount": None, "measured": False, "paid_call": True}
    else:
        cost_info = {"amount": 0.0, "measured": True, "paid_call": False}
    return {
        "version": 1,
        "status": status,
        "gate": gate_info if gate_info is not None else disabled_gate(),
        "quote_verified": quote_state,
        "quote": quote,
        "cells": cells,
        "abstain_reason": abstain_reason,
        "human_review": {"required": required, "reasons": review_reasons},
        "notices": notices,
        "tokens": tokens,
        "cost": cost_info,
        "stage_total_ms": timings_total(timings) if timings is not None else None,
    }
