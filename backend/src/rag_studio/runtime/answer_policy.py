"""추출형 답변에 더한 규칙의 목록과 상태. 앱·API·평가·내보내기가 모두 여기만 본다.

규칙마다 하나씩 켜고 끌 수 있다. 개발 자료에서 정답을 하나도 잃지 않고 오답·보류·근거 없는 답도 늘리지 않으면서
나아진 것이 있는 규칙만 STANDARD에 둔다. 나머지는 EXPERIMENTAL이고, 규칙별 측정은 rag-v5/STATE.md에 있다.
실험 규칙은 답변 노드 설정에서 사람이 켤 때만 작동한다. 자동 구성·최적화·연구는 켜지 않는다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

NAMED_DOCUMENT = "named_document"  # 번호로 부른 문서(412호)로만 답하고, 없는 문서면 보류
TITLED_DOCUMENT = "titled_document"  # 번호 없이 제목으로 부른 문서. 값만 다른 같은 문장을 가진 문서들 사이에서만
ASKED_QUANTITY = "asked_quantity"  # 수량을 물었으면 수량을 말한 문장만 답이 된다
ASKED_FORMULA = "asked_formula"  # 수식을 물었으면 읽힌 수식이 든 문장만 답이 된다
UNRELATED_SENTENCE = "unrelated_sentence"  # 훨씬 약하게 맞는 다른 문서의 문장을 덧붙이지 않는다
OTHER_TOPIC = "other_topic"  # 질문을 구별하는 드문 낱말이 근거에 거의 없으면 보류

RULES = (NAMED_DOCUMENT, TITLED_DOCUMENT, ASKED_QUANTITY, ASKED_FORMULA, UNRELATED_SENTENCE, OTHER_TOPIC)
STANDARD: frozenset[str] = frozenset({NAMED_DOCUMENT, TITLED_DOCUMENT, UNRELATED_SENTENCE})
EXPERIMENTAL: frozenset[str] = frozenset(RULES) - STANDARD


def active(params: Any) -> frozenset[str]:
    """이 답변 노드에서 작동하는 규칙."""
    return STANDARD | {r for r in EXPERIMENTAL if getattr(params, r, False) is True}


def switched_on(spec: Mapping[str, Any]) -> frozenset[str]:
    """구성에서 사람이 켠 실험 규칙."""
    return frozenset(r for n in spec["nodes"] for r in EXPERIMENTAL if (n.get("params") or {}).get(r) is True)
