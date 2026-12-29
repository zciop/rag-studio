"""v6 A04 AI 적합성 판정: 하려는 일을 RAG·SQL·일반 AI·Agent 중 무엇으로 푸는 게 맞는지 단서로 가른다.

- 모델을 부르지 않는다. 단서 점수가 가장 높은 쪽을 고르되, 둘째와 같으면 `unsure`다(억지로 정하지 않는다).
- rag: 자기 문서·규정·매뉴얼에서 근거를 찾아 답하는 일. sql: 표·DB의 집계·필터·정렬.
  agent: 여러 단계를 스스로 실행하거나 외부 시스템에 쓰는 일. general: 자기 자료 없이 쓰기·요약·번역·아이디어.
- 판정마다 단서를 붙인다. 정답 여부는 인수 측정(A04)에서 전문가 판정과 견준다.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 1
LABELS = ("rag", "sql", "agent", "general")
CUES: dict[str, tuple[str, ...]] = {
    "rag": (
        "문서", "규정", "매뉴얼", "설명서", "정책", "계약서", "보고서에서", "자료에서", "근거", "출처", "조항",
        "사내",
        "document", "manual", "policy", "handbook", "according to", "citation", "our files", "knowledge base",
    ),
    "sql": (
        "테이블", "db", "데이터베이스", "쿼리", "집계", "합계", "평균", "건수", "몇 건", "매출 순위", "월별",
        "필터", "정렬",
        "엑셀", "csv", "sql", "table", "database", "query", "aggregate", "sum of", "count of", "group by", "per month",
    ),
    "agent": (
        "자동으로", "예약", "보내", "발송", "등록해", "실행해", "여러 단계", "매일", "알림", "업데이트해", "연동",
        "api 호출",
        "workflow", "automate", "schedule", "send", "book", "multi-step", "trigger", "take action", "update the",
    ),
    "general": (
        "번역", "요약해", "아이디어", "초안", "글쓰기", "브레인스토밍", "문장", "다듬", "시 써", "이메일 써",
        "translate", "brainstorm", "draft", "rewrite", "poem", "ideas", "write a",
    ),
}  # fmt: skip


def classify(text: str) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise ValueError("text")
    low = text.lower()
    found = {lab: [c for c in CUES[lab] if re.search(re.escape(c), low)] for lab in LABELS}
    scores = {lab: len(v) for lab, v in found.items()}
    ranked = sorted(LABELS, key=lambda lab: (-scores[lab], LABELS.index(lab)))
    top = ranked[0]
    label = "unsure" if scores[top] == 0 or scores[top] == scores[ranked[1]] else top
    return {"version": VERSION, "label": label, "scores": scores, "cues": {k: v for k, v in found.items() if v}}
