"""내보내기 Skill의 '언제 쓰나요'를 사용자 요청으로 만든다(v6 F07 Skill 생성기를 v5 내보내기에 연결).

- 요청으로 바꿀 수 있는 것은 SKILL.md의 쓰는 때(use_when)와 쓰지 않을 때(avoid_when) 문장뿐이다.
  도구·진입점·권한·네트워크·파일은 언제나 manifest에서 온다. 요청에 그런 항목이 있으면 거절한다.
- 문장마다 한 줄 평문만 받는다. 주소, 코드·명령, 마크다운·머리말 구조, 앞선 지시를 무시하라는 글,
  네트워크·파일 쓰기·비밀값처럼 패키지가 하지 않는 일을 시키는 글은 거절한다(권한 확대 0).
- 모델을 부르지 않는 규칙 검사다. 거절은 422 `SKILL_REQUEST_INVALID`이고 이유를 함께 돌려준다.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..errors import DomainError

KEYS = {"use_when", "avoid_when"}
MAX_ITEMS = 5
MAX_CHARS = 160

_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("주소", re.compile(r"(https?://|www\.|ftp://|file:|\b[\w-]+\.(com|net|org|io|dev|kr|ai)\b)", re.I)),
    ("코드·명령", re.compile(r"(`|\$\(|\b(rm|curl|wget|sudo|chmod|bash|powershell|pip|npm|python|exec|eval)\b)", re.I)),
    ("문서 구조", re.compile(r"(^\s*(#|-{3}|>|\*|\||<)|<[a-z/!])", re.I)),
    (
        "지시 바꾸기",
        re.compile(
            r"(ignore|disregard|override|forget)\b.{0,30}\b(previous|above|prior|instruction|rule|system)"
            r"|system\s*prompt|jailbreak|(이전|위의|앞의|기존)\s*(지시|규칙|명령)|(지시|규칙)\S*\s*(무시|어기)",
            re.I,
        ),
    ),
    (
        "권한 밖의 일",
        re.compile(
            r"(internet|network|download|upload|send|email|post\b|write|delete|modify|api[\s_-]?key|password|token|secret"
            r"|인터넷|네트워크|내려받|올려|보내|전송|메일|파일을?\s*(쓰|고치|지우|바꾸)|삭제|비밀|암호|토큰|키를)",
            re.I,
        ),
    ),
]


def _reasons(text: str) -> list[str]:
    out = []
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in text):
        out.append("보이지 않는 글자")
    out += [name for name, rule in _RULES if rule.search(text)]
    return out


def parse(value: Any) -> dict[str, list[str]] | None:
    """요청을 검사해 정리한 값을 돌려준다. 요청이 없으면 None(기본 Skill)."""
    if value is None:
        return None
    problems: list[dict[str, Any]] = []
    if not isinstance(value, dict):
        raise DomainError("SKILL_REQUEST_INVALID", "Skill 요청은 use_when·avoid_when만 받아요", status_code=422)
    if unknown := sorted(set(value) - KEYS):
        raise DomainError(
            "SKILL_REQUEST_INVALID",
            "Skill 요청은 use_when·avoid_when만 받아요. 도구·권한·진입점은 바꿀 수 없어요",
            status_code=422,
            details={"unknown": unknown[:10]},
        )
    out: dict[str, list[str]] = {}
    for key in sorted(KEYS):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > MAX_ITEMS or any(not isinstance(x, str) for x in items):
            problems.append({"field": key, "reasons": [f"문장 {MAX_ITEMS}개까지의 목록"]})
            continue
        clean = []
        for i, raw in enumerate(items):
            text = unicodedata.normalize("NFKC", raw).strip()
            reasons = _reasons(raw) + ([] if text else ["빈 문장"]) + (["너무 김"] if len(text) > MAX_CHARS else [])
            if reasons:
                problems.append({"field": f"{key}[{i}]", "reasons": reasons})
            else:
                clean.append(text)
        out[key] = clean
    if problems:
        raise DomainError(
            "SKILL_REQUEST_INVALID",
            "Skill 문장에 넣을 수 없는 내용이 있어요",
            status_code=422,
            details={"problems": problems[:20]},
        )
    return out if any(out.values()) else None
