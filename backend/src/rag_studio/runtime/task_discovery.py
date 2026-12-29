"""v6 A02 과업 찾기: 역할과 하려는 일(글)로 Studio 도구를 순위대로 추천한다. 모델을 부르지 않는다.

- 점수 = 역할 기본 점수 + 글에 나온 단서 수(단서마다 1, 같은 단서는 한 번). 같으면 도구 순서로 정한다.
- 추천마다 까닭(역할·단서)을 붙여 사람이 확인할 수 있게 한다.
  정답 여부는 인수 측정(A02)에서 사람이 정한 기대 도구와 견준다.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 1

#: 도구 id → (이름, 단서). 단서는 소문자로 비교한다.
TOOLS: dict[str, tuple[str, tuple[str, ...]]] = {
    "ask": ("자료에 질문하기", ("질문", "찾아", "알려", "궁금", "답", "검색", "ask", "find", "look up", "question")),
    "practice": (
        "복습 문제",
        ("복습", "문제", "시험", "퀴즈", "외우", "공부", "학습", "quiz", "exam", "study", "practice"),
    ),
    "claims": (
        "주장별 근거",
        ("주장", "근거", "출처", "논문", "인용", "사실 확인", "claim", "citation", "source", "evidence"),
    ),
    "pipeline": (
        "구성 점검",
        ("구성", "파이프라인", "검색 품질", "청크", "색인", "설정", "pipeline", "chunk", "index", "retrieval"),
    ),
    "needs": (
        "요구사항 정리",
        ("요구사항", "인터뷰", "사용자 문제", "불편", "기능 요청", "requirement", "interview", "user need"),
    ),
    "evaluate": (
        "평가하기",
        ("평가", "정확도", "점수", "맞는지", "검증", "측정", "evaluate", "accuracy", "measure", "benchmark"),
    ),
    "optimize": ("자동 개선", ("개선", "더 좋게", "올리", "최적", "튜닝", "improve", "optimize", "tune", "better")),
    "compare": ("판 비교", ("비교", "바뀐", "개정", "차이", "이전 판", "compare", "difference", "changed", "version")),
    "numbers": (
        "표 숫자 계산",
        ("합계", "평균", "계산", "표", "숫자", "증가율", "total", "average", "sum", "table", "calculate"),
    ),
    "export": ("내보내기", ("내보내", "배포", "공유", "다른 곳에서", "패키지", "export", "deploy", "share", "package")),
}
ROLE_PRIOR: dict[str, dict[str, float]] = {
    "student": {"practice": 2, "ask": 1.5, "claims": 0.5},
    "teacher": {"practice": 2, "claims": 1, "ask": 1},
    "researcher": {"claims": 2, "ask": 1, "compare": 1, "evaluate": 0.5},
    "developer": {"pipeline": 2, "evaluate": 1.5, "optimize": 1, "export": 0.5},
    "designer_pm": {"needs": 2, "ask": 1, "compare": 0.5},
    "worker": {"ask": 2, "numbers": 1, "compare": 1, "claims": 0.5},
    "general": {"ask": 2, "practice": 0.5, "compare": 0.5},
}
ORDER = tuple(TOOLS)


def _hits(goal: str, cues: tuple[str, ...]) -> list[str]:
    low = goal.lower()
    return [c for c in cues if re.search(re.escape(c), low)]


def recommend(role: str, goal: str, k: int = 3) -> dict[str, Any]:
    if role not in ROLE_PRIOR:
        raise ValueError("role")
    if not isinstance(goal, str) or len(goal) > 2000:
        raise ValueError("goal")
    rows = []
    for tid, (label, cues) in TOOLS.items():
        found = _hits(goal, cues)
        prior = ROLE_PRIOR[role].get(tid, 0.0)
        rows.append(
            {
                "tool": tid,
                "label": label,
                "score": round(prior + len(found), 2),
                "reasons": ([f"역할:{role}"] if prior else []) + [f"단서:{c}" for c in found],
            }
        )
    rows.sort(key=lambda r: (-r["score"], ORDER.index(r["tool"])))
    top = [r for r in rows if r["score"] > 0][: max(1, min(k, len(rows)))]
    return {"version": VERSION, "role": role, "tools": top}
