"""질문 원본을 내부 평가셋 행으로 변환한다. 정답을 추측하지 않는다."""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from ..errors import DomainError


def answerable_of(value: Any) -> bool:
    """답할 수 있는 질문인가. 글로 적은 false를 참으로 읽지 않는다."""
    if isinstance(value, bool):
        return value
    if value is None or (isinstance(value, str) and not value.strip()):
        return True  # 비워 둔 칸은 적지 않은 것과 같다
    if isinstance(value, float) and value in (0.0, 1.0):
        return bool(value)
    text = str(value).strip().casefold() if isinstance(value, str | int) else ""
    if text in ("true", "1", "1.0", "yes", "y", "예", "네", "참"):
        return True
    if text in ("false", "0", "0.0", "no", "n", "아니오", "아니요", "거짓"):
        return False
    raise ValueError("answerable 형식 오류")


def convert(text: str, fmt: str) -> list[dict[str, Any]]:
    if len(text) > 1_000_000:
        raise DomainError("IMPORT_INVALID", "질문 원문은 100만 자 이하여야 해요", status_code=422)
    try:
        if fmt == "json":
            raw = json.loads(text)
            if isinstance(raw, dict):
                raw = raw.get("questions", raw.get("rows", [raw]))
        elif fmt == "jsonl":
            raw = [json.loads(line) for line in text.splitlines() if line.strip()]
        elif fmt == "csv":
            raw = list(csv.DictReader(io.StringIO(text)))
        elif fmt == "text":
            raw = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                numbered = re.match(r"^\s*(\d+)[.)]\s+(.+)$", line)
                if numbered:
                    raw.append({"question": numbered.group(2), "external_id": numbered.group(1)})
                else:
                    raw.append({"question": re.sub(r"^\s*[-*•]\s+", "", line).strip()})
        else:
            raise ValueError("형식 미지원")
        if not isinstance(raw, list) or len(raw) > 2000:
            raise ValueError("질문 배열은 최대 2,000개")
        out = []
        for item in raw:
            if isinstance(item, str):
                item = {"question": item}
            if not isinstance(item, dict):
                raise ValueError("질문 행 형식 오류")
            q = item.get("question") or item.get("query") or item.get("질문") or item.get("문항")
            if not isinstance(q, str) or not q.strip():
                if fmt == "csv" and any(key in item for key in ("question", "query", "질문", "문항")):
                    out.append({"question": ""})
                    continue
                raise ValueError("질문 열 또는 질문 문자열 필요")
            answer = item.get("reference_answer", item.get("answer", item.get("정답")))
            if isinstance(answer, (int, float)) and not isinstance(answer, bool):
                answer = str(answer)
            if answer is not None and not isinstance(answer, str):
                raise ValueError("정답은 문자열이어야 함")
            try:
                answerable = answerable_of(item.get("answerable", True))
            except ValueError as exc:
                raise ValueError(f"{len(out) + 1}번째 질문의 {exc}") from exc
            quotes = item.get("gold_quotes") or []
            if item.get("gold_doc") and item.get("gold_quote"):
                quotes = [{"doc": item["gold_doc"], "quote": item["gold_quote"]}]
            if not isinstance(quotes, list) or any(
                not isinstance(g, dict) or not isinstance(g.get("doc"), str) or not isinstance(g.get("quote"), str)
                for g in quotes
            ):
                raise ValueError("근거 형식 오류")
            qtype = item.get("type") or item.get("qtype") or None
            group = item.get("group") or item.get("group_id") or None
            if qtype is not None and (not isinstance(qtype, str) or len(qtype) > 40):
                raise ValueError("질문 유형 형식 오류")
            if group is not None and (not isinstance(group, str) or len(group) > 80):
                raise ValueError("문항 그룹 형식 오류")
            external_id = item.get(
                "external_id", item.get("id", item.get("qid", item.get("query_id", item.get("case_id"))))
            )
            if external_id is not None:
                if not isinstance(external_id, (str, int)) or not str(external_id).strip():
                    raise ValueError("원본 ID 형식 오류")
                external_id = str(external_id)
                if len(external_id) > 200:
                    raise ValueError("원본 ID는 최대 200자")
            source_split = item.get("source_split") or item.get("split") or None
            if source_split is not None and source_split not in ("train", "dev", "test"):
                raise ValueError("원본 split은 train/dev/test 중 하나여야 함")
            facts = item.get("key_facts") or []
            pages = item.get("gold_pages") or []
            if (
                not isinstance(facts, list)
                or len(facts) > 50
                or any(not isinstance(fact, str) or not fact.strip() or len(fact) > 1000 for fact in facts)
            ):
                raise ValueError("key_facts는 최대 50개 문자열")
            if (
                not isinstance(pages, list)
                or len(pages) > 100
                or any(
                    not isinstance(page, dict)
                    or not isinstance(page.get("doc"), str)
                    or not page["doc"].strip()
                    or type(page.get("page")) is not int
                    or page["page"] < 1
                    for page in pages
                )
            ):
                raise ValueError("gold_pages는 문서 이름과 1부터 시작하는 page 목록")
            row = {
                "key_facts": list(dict.fromkeys(facts)),
                "gold_pages": [{"doc": p["doc"], "page": p["page"]} for p in pages],
                "external_id": external_id,
                "source_split": source_split,
                "question": q.strip(),
                "reference_answer": answer,
                "answerable": answerable,
                "type": qtype,
                "group": group,
                "gold_quotes": quotes,
            }
            out.append(row)
        if not out:
            raise ValueError("질문 없음")
        return out
    except (ValueError, TypeError, csv.Error) as exc:
        raise DomainError("IMPORT_INVALID", f"질문 원문을 확인하세요: {exc}", status_code=422) from exc
