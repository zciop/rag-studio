"""적응형 라우팅(P3-05): RAG가 필요한지, 어떤 구조와 어떤 급의 모델이 맞는지 규칙으로 고른다.

- 순수 함수다. 모델·네트워크·DB를 쓰지 않아 같은 입력이면 늘 같은 선택과 이유가 나온다.
- 이유는 코드와 값으로만 돌려준다. 화면이 한국어와 영어 문장으로 바꾼다.
- 고른 구조는 출발점이다. 품질은 평가하기 전까지 알 수 없다.
- 구현하지 않은 구조는 unsupported로 두고 추천하지 않는다.
- 외부 모델은 선택지로 알려 줄 뿐 여기서 부르지 않는다. 막는 이유가 하나라도 있으면 blocked다.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, DivisionByZero, InvalidOperation, localcontext
from typing import Any, Literal

VERSION = "1.0"
Architecture = Literal["basic", "hybrid", "sql", "corrective", "graph", "multimodal", "agentic"]
Status = Literal["ready", "setup", "not_needed", "unsupported"]
SMALL_CORPUS_CHARS = 3_000  # 사람이 바로 읽을 수 있는 한 쪽 남짓
LARGE_CORPUS_CHUNKS = 5_000

_GREETING = re.compile(
    r"^(?:안녕(?:하세요|하십니까)?|반가워요?|고마워요?|감사합니다|"
    r"hi|hello|hey|thanks|thank you|good (?:morning|afternoon|evening))[\s!.?~]*$",
    re.I,
)
_ARITHMETIC = re.compile(r"^[\d\s.,+\-*/×÷()%]+$")
_ASK_TAIL = re.compile(
    r"(?:\s*(?:=|은|는|을|를|의 값|계산해 ?줘|계산해 ?주세요|얼마(?:야|예요|인가요)?|몇(?:이야|인가요)?))*\s*\??\s*$"
)
_ASK_HEAD = re.compile(r"^\s*(?:what is|what's|calculate|compute)\s+", re.I)
_SYNTHESIS = re.compile(
    r"요약|정리해|설명해|왜|이유|비교|차이|장단점|제안|"
    r"summari[sz]e|explain|why|compare|difference|pros and cons|recommend",
    re.I,
)
_MULTI = re.compile(r"그리고|또한|각각|동시에|\band\b.+\band\b|both .+ and|respectively|as well as", re.I)
_NUMERIC = re.compile(
    r"합계|평균|총|증가율|감소율|비율|최대|최소|몇|얼마|집계|매출|금액|"
    r"\b(?:sum|total|average|mean|maximum|minimum|how much|how many|percent|ratio|growth|revenue|amount)\b",
    re.I,
)


@dataclass(frozen=True)
class Traits:
    """라우팅에 쓰는 사실. 모르는 값은 None으로 두고 추측하지 않는다."""

    documents: int = 0
    chunks: int = 0
    chars: int | None = None
    spreadsheets: int = 0
    table_signal: bool = False
    references: int = 0
    image_regions: int = 0  # 아직 읽지 않은 그림 영역
    unchecked_pdfs: int = 0  # 영역 분석을 하지 않은 PDF
    dense_ready: bool = False
    vision_ready: bool = False
    task: str = "general"
    purpose: str = ""
    priority: str = "balanced"
    profile: str = "unknown"
    local_models: tuple[str, ...] | None = None  # None: 확인하지 못함
    high_model: str | None = None
    high_blockers: tuple[str, ...] = ("EXTERNAL_BLOCKED",)
    personal: int = 0  # 자료에서 찾은 개인정보 형태의 글


def reason(code: str, **values: Any) -> dict[str, Any]:
    return {"code": code, "values": values}


def calculate(question: str) -> str | None:
    """질문이 순수한 사칙연산이면 계산한 값. 글자가 섞이거나 뜻이 갈리면 None."""
    if len(question) > 200:
        return None
    text = _ASK_TAIL.sub("", _ASK_HEAD.sub("", question.strip()))
    if len(text) > 100 or not _ARITHMETIC.match(text) or not re.search(r"\d\s*[+\-*/×÷]\s*[\d(]", text) or "%" in text:
        return None
    if re.fullmatch(r"\d{1,4}/\d{1,2}(?:/\d{1,4})?|\d+(?:-\d+)+", text):
        return None  # 붙여 쓴 12/25, 010-1234는 날짜, 전화번호, 범위일 수 있다
    source = text.replace("×", "*").replace("÷", "/").strip()
    if re.search(r"\d,(?!\d{3}(?:\D|$))|\*\*|//", source):
        return None
    try:
        with localcontext() as context:
            context.prec = 28
            value = _value(ast.parse(source.replace(",", ""), mode="eval").body)
    except (SyntaxError, ValueError, InvalidOperation, DivisionByZero, RecursionError):
        return None
    shown = f"{value.quantize(Decimal('0.0000000001')) if value.as_tuple().exponent < -10 else value:f}"  # type: ignore[operator]
    return shown.rstrip("0").rstrip(".") if "." in shown else shown


def _value(node: ast.expr) -> Decimal:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        inner = _value(node.operand)
        return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.BinOp):
        a, b = _value(node.left), _value(node.right)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.Div):
            return a / b
    raise ValueError("사칙연산이 아니다")


def need(t: Traits, question: str | None) -> dict[str, Any]:
    """RAG가 필요한지. 확실할 때만 필요 없다고 한다."""
    if question is not None:
        if _GREETING.match(question.strip()):
            return {"needed": False, "instead": "chat", "result": None, "reasons": [reason("GREETING")]}
        if (value := calculate(question)) is not None:
            return {"needed": False, "instead": "calculator", "result": value, "reasons": [reason("ARITHMETIC")]}
        return {"needed": True, "instead": None, "result": None, "reasons": [reason("ASKS_ABOUT_SOURCES")]}
    if t.documents and t.spreadsheets == t.documents and _NUMERIC.search(t.purpose):
        why = [reason("ONLY_SPREADSHEETS", count=t.spreadsheets), reason("NUMERIC_PURPOSE")]
        return {"needed": False, "instead": "sheet", "result": None, "reasons": why}
    if t.documents == 1 and t.chars is not None and 0 < t.chars <= SMALL_CORPUS_CHARS and not t.image_regions:
        return {
            "needed": False,
            "instead": "read",
            "result": None,
            "reasons": [reason("SMALL_CORPUS", chars=t.chars)],
        }
    return {
        "needed": True,
        "instead": None,
        "result": None,
        "reasons": [reason("SEARCH_NEEDED", documents=t.documents, chunks=t.chunks)],
    }


def architectures(t: Traits) -> list[dict[str, Any]]:
    """구조마다 쓸 수 있는지와 그 이유. 순서는 늘 같다."""

    def row(id: Architecture, status: Status, *reasons: dict[str, Any], experimental: bool = False) -> dict[str, Any]:
        return {"id": id, "status": status, "experimental": experimental, "reasons": list(reasons)}

    small = t.profile == "low" or t.chunks > LARGE_CORPUS_CHUNKS
    linked = t.references > 0 and t.documents > 1
    return [
        row("basic", "ready", reason("LIGHTEST"), *([reason("RESOURCE_LIMIT", chunks=t.chunks)] if small else [])),
        row("hybrid", "ready", reason("KEYWORD_AND_MEANING" if t.dense_ready else "TWO_KEYWORD_METHODS")),
        row("sql", "ready", reason("SPREADSHEETS_FOUND", count=t.spreadsheets))
        if t.spreadsheets
        else row("sql", "not_needed", reason("NO_SPREADSHEETS")),
        row("corrective", "ready", reason("RETRY_WHEN_WEAK"), experimental=True),
        row("graph", "ready", reason("REFERENCES_FOUND", count=t.references), experimental=True)
        if linked
        else row("graph", "not_needed", reason("NO_REFERENCES")),
        row(
            "multimodal",
            "ready" if t.vision_ready else "setup",
            reason("IMAGE_REGIONS_FOUND", count=t.image_regions),
            *([] if t.vision_ready else [reason("VISION_READER_MISSING")]),
        )
        if t.image_regions
        else row("multimodal", "setup", reason("PDF_NOT_CHECKED", count=t.unchecked_pdfs))
        if t.unchecked_pdfs
        else row("multimodal", "not_needed", reason("NO_IMAGE_REGIONS")),
        row("agentic", "unsupported", reason("NOT_IMPLEMENTED")),
    ]


def pick(t: Traits, rows: list[dict[str, Any]]) -> tuple[Architecture, list[dict[str, Any]]]:
    """추천 하나와 그 이유. ready인 구조만 고른다. 실험적 구조는 품질을 먼저 고른 때만 추천한다."""
    ready = {r["id"] for r in rows if r["status"] == "ready"}
    if t.profile == "low" or t.priority == "latency" or t.chunks > LARGE_CORPUS_CHUNKS:
        code = "PREFERS_SPEED" if t.priority == "latency" else "RESOURCE_LIMIT"
        return "basic", [reason(code, chunks=t.chunks)]
    if "sql" in ready and t.spreadsheets == t.documents and _NUMERIC.search(t.purpose):
        return "sql", [reason("NUMERIC_PURPOSE"), reason("CALCULATED_NOT_GENERATED")]
    if t.task == "complex" and "graph" in ready and t.priority == "quality":
        return "graph", [reason("COMPLEX_TASK"), reason("REFERENCES_FOUND", count=t.references)]
    if t.task == "technical" and t.priority == "quality":
        return "corrective", [reason("EXACT_TERMS_TASK"), reason("RETRY_WHEN_WEAK")]
    return "hybrid", [
        reason("BALANCED_START"),
        reason("KEYWORD_AND_MEANING" if t.dense_ready else "TWO_KEYWORD_METHODS"),
    ]


def model(t: Traits, question: str | None, held: bool = False) -> dict[str, Any]:
    """모델 단계. 모델 없이 되는 일은 모델을 쓰지 않고, 필요하면 로컬부터 쓴다.

    held는 로컬에서 답을 보류했다는 뜻이다. 그때도 고성능 모델은 제안만 하고 사용자의 동의를 받아야 한다.
    """
    text = question if question is not None else t.purpose
    hard = [code for code, rule in (("NEEDS_SYNTHESIS", _SYNTHESIS), ("SEVERAL_PARTS", _MULTI)) if rule.search(text)]
    if question is None and t.task == "complex" and "SEVERAL_PARTS" not in hard:
        hard.append("SEVERAL_PARTS")
    local = next(iter(t.local_models or ()), None)
    if not hard:
        tier, why = "none", [reason("NUMERIC_LOOKUP" if _NUMERIC.search(text) else "SIMPLE_LOOKUP")]
    elif local:
        tier, why = "local", [*(reason(c) for c in hard), reason("LOCAL_FIRST", model=local)]
    else:
        tier = "none"
        why = [*(reason(c) for c in hard), reason("LOCAL_UNKNOWN" if t.local_models is None else "LOCAL_MODEL_MISSING")]
    blockers = list(t.high_blockers) + (["PERSONAL_DATA"] if t.personal else [])
    if t.high_model is None and "NO_HIGH_MODEL" not in blockers:
        blockers.append("NO_HIGH_MODEL")
    useful = bool(hard) and (held or tier == "none")
    return {
        "tier": tier,
        "model": local if tier == "local" else None,
        "external": False,
        "reasons": why,
        "upgrade": {
            "suggested": useful and not blockers,
            "model": t.high_model,
            "external": True,
            "needs_consent": True,
            "status": "blocked" if blockers else "available",
            "blockers": blockers,
            "reasons": [reason("HELD_LOCALLY")] if held and hard else [reason("HIGH_NOT_NEEDED")] if not useful else [],
        },
    }


def decide(t: Traits, question: str | None = None, held: bool = False) -> dict[str, Any]:
    rows = architectures(t)
    chosen, why = pick(t, rows)
    first = []
    if t.image_regions:
        first.append(reason("RECOVER_FIRST", count=t.image_regions))
    if t.personal:
        first.append(reason("PERSONAL_DATA_FOUND", count=t.personal))
    return {
        "version": VERSION,
        "rag": need(t, question),
        "recommended": chosen,
        "reasons": why,
        "architectures": rows,
        "model": model(t, question, held),
        "before": first,
        "measured": False,  # 규칙으로 고른 출발점이다. 평가 결과가 아니다
    }


def adoptable(base: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """측정한 두 결과를 견줘 새 구성을 자동으로 쓸 수 있는지. 호출을 아꼈다는 이유만으로는 통과하지 못한다.

    값은 correct·wrong·abstained·unsupported(근거 없는 답)와 total(문항 수).
    total이 0이거나 서로 다르면 판단하지 않는다.
    """
    total = base.get("total")
    if not total or total != new.get("total"):
        return {"ok": None, "reasons": [reason("NOT_COMPARABLE")]}
    checks = (
        ("LESS_ACCURATE", base["correct"] - new["correct"]),
        ("MORE_WRONG", new["wrong"] - base["wrong"]),
        ("MORE_ABSTAINED", new["abstained"] - base["abstained"]),
        ("MORE_UNSUPPORTED", new["unsupported"] - base["unsupported"]),
    )
    bad = [reason(code, count=diff) for code, diff in checks if diff > 0]
    return {"ok": not bad, "reasons": bad}
