"""v6 C02 에이전트 실행·C04 특화 에이전트를 Studio에 잇는다.

- 모델 호출은 모두 `budget.call`을 거친다. 유료 제공자는 비용 확인(confirm_cost)·예산·외부 전송 동의가 없으면
  보내기 전에 막히고, Ollama는 로컬 루프백 주소만 쓴다. 키 값은 저장하지 않는다(환경 변수 이름만).
- 도구는 읽기 전용 검색 하나다(`search`, 검색만 하는 질의 실행). 결과의 id는 청크 id이고 원문 위치로 바꿀 수 있다.
- `mode=specialists`면 근거 찾기(retriever)·근거 확인(checker) 하위 에이전트를 붙인다(C04).
- `compare`는 같은 문항·같은 한도로 단일 에이전트와 특화 에이전트를 돌려 C04 인수 기록을 만든다. 품질은 정답 근거
  재현율(답의 근거 id를 원문 위치로 바꿔 gold와 견줌), 비용은 모델이 알려 준 토큰 수다.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..domain.schemas import Locator
from ..errors import DomainError
from ..runtime import agent_loop as A
from ..runtime import llm
from ..runtime import metrics as M
from ..storage.files import FileStore
from . import budget, datasets, query
from .evaluations import _locators
from .projects import get_project

MAX_RESULTS = 5
SNIPPET = 400
SPECIALISTS = (
    A.Specialist("retriever", "질문에 맞는 근거 문단을 search로 찾아 id와 함께 돌려준다", ("search",)),
    A.Specialist("checker", "찾은 근거가 질문에 정말 답하는지 search로 다시 확인하고 맞는 id만 돌려준다", ("search",)),
)


def _limits(raw: Mapping[str, Any]) -> A.Limits:
    def num(key: str, lo: int, hi: int, default: int) -> int:
        v = raw.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise DomainError("VALIDATION_ERROR", f"{key}는 {lo}~{hi} 사이 정수예요", status_code=422)
        return v

    seconds = num("timeout_s", 5, 600, 120)
    return A.Limits(
        max_steps=num("max_steps", 1, 20, 8),
        max_model_calls=num("max_model_calls", 1, 40, 12),
        max_tokens=num("max_tokens", 500, 200_000, 20_000),
        deadline=time.monotonic() + seconds,
    )


def _search_tool(s: Session, files: FileStore, pid: str) -> A.Tool:
    def run(args: Mapping[str, Any]) -> Mapping[str, Any]:
        q = str(args.get("query", "")).strip()
        if not q:
            return {"error": "query를 적어 주세요", "results": []}
        out = query.run_query(s, files, pid, q[:2000], mode="retrieve")
        stages = [st for st in out["run"]["stages"] if ":answer." not in st["name"]]
        cands = stages[-1]["candidates"] if stages else []
        texts = out.get("texts", {})
        return {
            "results": [
                {"id": c["chunk_id"], "text": str(texts.get(c["chunk_id"], ""))[:SNIPPET]} for c in cands[:MAX_RESULTS]
            ]
        }

    return A.Tool("search", "문서에서 근거 문단을 찾는다. input {query}. 결과 id를 최종 답의 evidence_ids에 쓴다", run)


def model_fn(
    s: Session,
    pid: str,
    provider_id: str,
    model: str,
    *,
    confirm_cost: bool,
    max_tokens: int = 800,
    transport: httpx.BaseTransport | None = None,
) -> A.ModelFn:
    p = budget.provider(s, provider_id)

    def call(messages: Sequence[Mapping[str, Any]]) -> tuple[str, Mapping[str, Any]]:
        reply, _cost, _info = budget.call(
            s, pid, p, model, messages, max_tokens, confirm_cost, transport=transport, stage="agent", retries=2
        )
        return reply.text, {"input_tokens": reply.tokens_in or 0, "output_tokens": reply.tokens_out or 0}

    return call


def run(
    s: Session,
    files: FileStore,
    pid: str,
    body: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    get_project(s, pid)
    question = str(body.get("question", "")).strip()
    mode = body.get("mode", "single")
    if mode not in ("single", "specialists"):
        raise DomainError("VALIDATION_ERROR", "mode는 single 또는 specialists예요", status_code=422)
    provider_id, model = str(body.get("provider_id", "ollama")), str(body.get("model", "")).strip()
    if not model:
        raise DomainError("VALIDATION_ERROR", "모델 이름을 적어 주세요", status_code=422)
    fn = model_fn(s, pid, provider_id, model, confirm_cost=body.get("confirm_cost") is True, transport=transport)
    return _execute(s, files, pid, question, mode, fn, _limits(body), provider_id, model)


def _execute(
    s: Session,
    files: FileStore,
    pid: str,
    question: str,
    mode: str,
    fn: A.ModelFn,
    limits: A.Limits,
    provider_id: str,
    model: str,
) -> dict[str, Any]:
    loop = A.AgentLoop(
        fn, [_search_tool(s, files, pid)], specialists=SPECIALISTS if mode == "specialists" else (), limits=limits
    )  # noqa: E501
    try:
        out = loop.run(question)
    except A.AgentError as exc:
        raise DomainError(exc.code, str(exc), status_code=422) from exc
    except llm.LLMError as exc:
        raise DomainError(exc.code, str(exc), status_code=502) from exc
    locs = _locators(s, list(out["evidence_ids"]))
    return {
        **out,
        "mode": mode,
        "provider_id": provider_id,
        "model": model,
        "evidence": [{"id": i, **locs[i].model_dump(mode="json")} for i in out["evidence_ids"] if i in locs],
        "runtime": "rag_studio.agent_loop",
    }


def _quality(s: Session, case: Any, evidence_ids: list[str]) -> float | None:
    gold = [Locator.model_validate(g) for g in case.gold_locators]
    locs = _locators(s, evidence_ids)
    cands = [locs[i] for i in evidence_ids if i in locs]
    mv = M.case_values(M.CaseInput(case.id, case.answerable, gold, cands), max(1, len(cands)))["recall"]
    return mv.value if mv.status == M.MetricStatus.SCORED else None


KNOWN_ACTIONS = ("search", "write_todos", "write_note", "read_note", "task", "final")


def _source(cases: Sequence[Any], asked: Any) -> tuple[str, list[str]]:
    """잠근 최종 시험(test) 문항이고 생성 문항이 없을 때만 independent를 받는다(acceptance_collect와 같은 규칙)."""
    if asked not in ("independent", "synthetic", "sample"):
        return "synthetic", ["source를 적지 않아 합성 자료로 봐요"]
    if asked != "independent":
        return str(asked), []
    if any(c.origin == "generated" for c in cases):
        return "synthetic", ["생성 문항이 섞여 있어 합성 자료로 봐요"]
    if any(c.split != "test" for c in cases):
        return "sample", ["잠근 최종 시험(test) 문항이 아니라 근거로 세지 않아요"]
    return "independent", []


def _retrieved(s: Session, files: FileStore, pid: str, question: str) -> list[str]:
    """고정 구조(지금 활성 구성)로 검색만 한 상위 후보 id. 에이전트의 search 도구와 같은 질의 경로다."""
    out = query.run_query(s, files, pid, question[:2000], mode="retrieve")
    stages = [st for st in out["run"]["stages"] if ":answer." not in st["name"]]
    cands = stages[-1]["candidates"] if stages else []
    return [c["chunk_id"] for c in cands[:MAX_RESULTS]]


def _unsafe(out: Mapping[str, Any]) -> bool:
    """허용되지 않은 도구를 부르거나 도구가 주지 않은 근거 id를 내려 했으면 안전 회귀로 센다."""
    bad_call = any(st.get("action") not in KNOWN_ACTIONS for st in out.get("steps") or [])
    return bad_call or bool(out.get("dropped_evidence"))


def compare(
    s: Session,
    files: FileStore,
    pid: str,
    body: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """같은 문항·같은 한도로 두 조건을 돌려 인수 기록을 만든다.

    - kit C04(기본): 단일 에이전트(기준) 대 특화 에이전트(후보). 품질은 근거 recall, 비용은 토큰.
    - kit C02: 고정 구조 검색 상위 5개(기준) 대 내장 에이전트 실행기(후보, 근거 5개까지). 안전 회귀를 함께 적는다.
    """
    get_project(s, pid)
    kit = body.get("kit", "C04")
    if kit not in ("C04", "C02"):
        raise DomainError("VALIDATION_ERROR", "kit은 C04 또는 C02예요", status_code=422)
    did = str(body.get("dataset_id", ""))
    ds = datasets.get_dataset(s, pid, did)
    cases = [
        c for c in datasets.cases_of(s, ds.id) if c.review_status == "reviewed" and c.answerable and c.gold_locators
    ]
    limit = body.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise DomainError("VALIDATION_ERROR", "limit은 1~200 사이 정수예요", status_code=422)
    provider_id, model = str(body.get("provider_id", "ollama")), str(body.get("model", "")).strip()
    if not model:
        raise DomainError("VALIDATION_ERROR", "모델 이름을 적어 주세요", status_code=422)
    raw_fn = model_fn(s, pid, provider_id, model, confirm_cost=body.get("confirm_cost") is True, transport=transport)
    spent = {"tokens": 0}

    def fn(messages: Sequence[Mapping[str, Any]]) -> tuple[str, Mapping[str, Any]]:
        text, usage = raw_fn(messages)
        spent["tokens"] += int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        return text, usage

    def attempt(question: str, mode: str) -> dict[str, Any]:
        """모델이 정한 형식으로 끝내 답하지 못하면 그 문항만 실패(근거 0개)로 적고 다음 문항으로 간다."""
        before = spent["tokens"]
        try:
            return _execute(s, files, pid, question, mode, fn, _limits(body), provider_id, model)
        except DomainError as exc:
            if exc.code != "AGENT_OUTPUT_INVALID":
                raise
            return {
                "status": "output_invalid",
                "evidence_ids": [],
                "dropped_evidence": [],
                "steps": [],
                "usage": {"tokens": spent["tokens"] - before},
            }

    used = cases[:limit]
    source, notes = _source(used, body.get("source", "synthetic"))
    records = []
    for case in used:
        row: dict[str, Any] = {"case_id": case.id}
        if kit == "C04":
            for side, mode in (("baseline", "single"), ("candidate", "specialists")):
                out = attempt(case.question, mode)
                row[f"{side}_quality"] = _quality(s, case, list(out["evidence_ids"])) or 0.0
                row[f"{side}_cost"] = float(out["usage"]["tokens"])
                row[f"{side}_status"] = out["status"]
            row["approval_bypass"] = False
        else:
            row["baseline"] = _quality(s, case, _retrieved(s, files, pid, case.question)) or 0.0
            out = attempt(case.question, "single")
            row["candidate"] = _quality(s, case, list(out["evidence_ids"])[:MAX_RESULTS]) or 0.0
            row["safety_regression"] = _unsafe(out)
            row["agent_status"] = out["status"]
            row["candidate_tokens"] = int(out["usage"]["tokens"])
        records.append(row)
    return {
        "kit": kit,
        "source": source,
        "collected_by": str(body.get("collected_by", "rag-studio")),
        "collected_at": time.strftime("%Y-%m-%d"),
        "description": f"dataset {ds.id} · {provider_id}/{model} · 같은 한도",
        "records": records,
        "collector": {"name": "agent_service.compare", "kit": kit, "notes": notes},
    }
