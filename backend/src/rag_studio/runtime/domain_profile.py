"""자료의 분야를 낱말만 보고 추정한다. 모델을 부르지 않는다.

- 서로 다른 단서가 셋 이상이고, 둘째 분야보다 1.5배 넘게 나올 때만 분야를 정한다. 아니면 '알 수 없음'이다.
- 추정마다 원문 위치를 남겨 사람이 까닭을 확인할 수 있게 한다. 품질 점수가 아니며 구성을 바꾸는 데 쓰지 않는다.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 1
UNKNOWN = "unknown"
MIN_TERMS = 3  # 서로 다른 단서
LEAD = 1.5  # 둘째 분야와의 차이
CAP = 5  # 한 낱말을 되풀이한 글이 이기지 않게 한다
SAMPLE_CHARS = 60_000
QUOTE = 40

#: 분야를 가르는 낱말. '분석'이나 '관리'처럼 어디에나 나오는 말은 넣지 않는다.
TERMS: dict[str, tuple[str, ...]] = {
    "policy": (
        "시행령", "시행규칙", "부칙", "조례", "규정", "개정", "벌칙", "과태료", "제1조", "제2조", "준수하여야", "위반",
        "계약", "약관", "법률", "regulation", "statute", "pursuant to", "hereinafter", "provision", "compliance",
        "liability", "terms and conditions", "clause", "penalty", "eligibility",
    ),
    "finance": (
        "매출", "영업이익", "순이익", "자산", "부채", "자본", "배당", "주주", "회계", "감가상각", "예산", "현금흐름",
        "revenue", "net income", "earnings", "operating income", "cash flow", "shareholders", "dividend",
        "depreciation", "fiscal", "assets", "liabilities", "securities",
    ),
    "technical": (
        "설치", "설정", "오류 코드", "펌웨어", "소프트웨어", "서버", "사용 설명서", "전원", "배선", "정비", "사양",
        "데이터베이스", "installation", "configure", "configuration", "firmware", "software", "server", "error code",
        "api", "database", "troubleshooting", "voltage", "command line",
    ),
    "medical": (
        "환자", "진료", "처방", "복용", "투여", "부작용", "질환", "증상", "의약품", "임상", "수술", "patient",
        "patients", "clinical", "dosage", "symptoms", "diagnosis", "disease", "treatment", "adverse",
        "cancer", "therapy",
    ),
    "education": (
        "강의", "수강", "학습 목표", "과제", "교과", "학생", "시험 범위", "학점", "교재", "단원", "syllabus",
        "coursework", "students", "curriculum", "homework", "lecture", "learning objectives", "semester",
        "classroom", "grading",
    ),
    "research": (
        "선행 연구", "연구 방법", "가설", "실험군", "대조군", "참고문헌", "초록", "표본", "통계적으로 유의", "논문",
        "abstract", "hypothesis", "methodology", "related work", "statistically significant", "et al", "references",
        "we propose", "experiments", "control group",
    ),
}  # fmt: skip
DOMAINS = tuple(TERMS)


def _pattern(term: str) -> re.Pattern[str]:
    # 영어는 낱말 단위로 본다. 한국어는 조사가 붙으므로 뒤쪽은 열어 둔다.
    if term.isascii():
        return re.compile(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", re.I)
    return re.compile(rf"(?<![가-힣]){re.escape(term)}")


_PATTERNS = {d: [(t, _pattern(t)) for t in terms] for d, terms in TERMS.items()}


def estimate(text: str) -> dict[str, Any]:
    """{domain, status, evidence, scores}. status는 늘 'estimated'나 'unknown'이며 확정하지 않는다."""
    sample = text[:SAMPLE_CHARS]
    scores: dict[str, int] = {}
    found: dict[str, list[tuple[int, str, int, int]]] = {}
    for domain, patterns in _PATTERNS.items():
        for term, pattern in patterns:
            if hits := list(pattern.finditer(sample)):
                scores[domain] = scores.get(domain, 0) + min(len(hits), CAP)
                found.setdefault(domain, []).append((len(hits), term, hits[0].start(), hits[0].end()))
    ranked = sorted(scores, key=lambda d: (-scores[d], d))
    out: dict[str, Any] = {
        "version": VERSION,
        "domain": UNKNOWN,
        "status": UNKNOWN,
        "scores": {d: scores[d] for d in ranked},
        "evidence": [],
    }
    if not ranked or len(found[ranked[0]]) < MIN_TERMS:
        return out
    top = ranked[0]
    if len(ranked) > 1 and scores[top] < LEAD * scores[ranked[1]]:
        return out
    for count, term, start, end in sorted(found[top], key=lambda x: (-x[0], x[2]))[:3]:
        a, b = max(0, start - QUOTE), min(len(sample), end + QUOTE)
        out["evidence"].append({"term": term, "count": count, "char_start": a, "char_end": b, "quote": sample[a:b]})
    return out | {"domain": top, "status": "estimated"}
