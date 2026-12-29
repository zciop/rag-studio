"""쓴 글에서 역할·목적을 짐작하고, 지원하지 않는 요청을 찾는다. 짐작은 제안일 뿐이고 답으로 저장하지 않는다."""

from __future__ import annotations

import re
from collections.abc import Collection

ROLES = ("student", "teacher", "researcher", "developer", "designer_pm", "worker", "general")
GOALS = ("ask", "practice", "compare", "build", "plan", "numbers", "changes")
# 질문 순서. 뒤로 갈수록 답하지 않아도 되는 것이다.
STEPS = ("target", "purpose", "role", "goals", "personal", "external", "budget", "expertise")

_ROLE = {
    "student": r"학생|수험|시험\s*공부|복습|과제|student|homework|exam prep",
    "teacher": r"교사|교수|강사|선생|수업|출제|채점|teacher|instructor|lecture",
    "researcher": r"연구|논문|문헌|가설\s*검증|research|paper|literature",
    "developer": r"개발자|API|파이프라인|배포|코드|developer|pipeline|deploy",
    "designer_pm": r"기획|디자이너|사용자\s*(?:문제|조사|인터뷰)|요구\s*사항"
    r"|designer|product manager|user (?:research|interview)",
    "worker": r"규정|업무|사내|고객\s*문의|매뉴얼|policy|handbook|support team",
}
_GOAL = {
    "practice": r"문제(?:를|집|\s*풀)|퀴즈|복습|시험지|오답|quiz|practice|flashcard",
    "compare": r"비교|상충|차이|교차|검증|compare|conflict|contradict",
    "build": r"파이프라인|API|내보내|배포|평가셋|pipeline|export|benchmark",
    "plan": r"요구\s*사항|사용자\s*문제|기획|가설|requirement|pain point|hypothes",
    "numbers": r"합계|평균|계산|통계|금액|sum|average|total|statistic",
    "changes": r"바뀐|변경|개정|최신|change|revision|latest",
    "ask": r"질문|답변|찾아|검색|문의|question|answer|search|find",
}
# 이 제품이 하지 않는 일. 되는 척하지 않고 대신 할 수 있는 일을 함께 알려 준다.
_UNSUPPORTED = {
    "AGENT": r"에이전트|알아서\s*(?:처리|실행)|자동으로\s*(?:예약|주문|신청)|autonomous|agent",
    "SEND": r"(?:메일|메시지|문자|슬랙).{0,8}(?:보내|발송|전송)|send (?:an? )?(?:e-?mail|message)",
    "LIVE_WEB": r"실시간|인터넷\s*검색|웹\s*검색|뉴스\s*검색|real[- ]time|web search|browse the web",
    "MAKE_MEDIA": r"(?:그림|이미지|영상|음성).{0,6}(?:만들|생성|그려)"
    r"|(?:generate|create|draw).{0,12}(?:image|video|audio)",
}
TOOLS_FOR_ROLE = {
    "student": ("practice",),
    "teacher": ("practice", "claims"),
    "researcher": ("claims",),
    "developer": ("pipeline",),
    "designer_pm": ("needs", "claims"),
    "worker": ("claims",),
}
TOOLS_FOR_GOAL = {
    "practice": "practice",
    "compare": "claims",
    "changes": "claims",
    "build": "pipeline",
    "plan": "needs",
}


def _found(rules: dict[str, str], text: str) -> list[str]:
    return [k for k, pattern in rules.items() if re.search(pattern, text, re.I)]


def suggest(text: str) -> dict[str, list[str]]:
    return {"role": _found(_ROLE, text)[:2], "goals": _found(_GOAL, text)[:4]}


def unsupported(text: str) -> list[str]:
    return _found(_UNSUPPORTED, text)


def tools(role: str | None, goals: Collection[str]) -> list[str]:
    """추천 순서. 추천하지 않은 도구도 누구나 쓸 수 있다."""
    picked = [TOOLS_FOR_GOAL[g] for g in GOALS if g in goals and g in TOOLS_FOR_GOAL]
    return list(dict.fromkeys([*picked, *TOOLS_FOR_ROLE.get(role or "", ())]))
