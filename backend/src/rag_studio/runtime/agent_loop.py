"""v6 C02·C04 에이전트 실행기: 계획(할 일 목록)·도구 호출·하위 에이전트·가상 메모장을 갖춘 반복 실행.

Deep Agents가 쓰는 구성(계획 도구, 하위 에이전트, 파일 메모)을 이 저장소 안에서 직접 구현한다. 모델은 호출하는 쪽이
`ModelFn`으로 넘긴다(Studio에서는 예산·승인 경계 `budget.call`을 거친다). 이 모듈은 네트워크를 직접 쓰지 않는다.

- 모델은 단계마다 JSON 하나로 답한다: {"action": "<도구>", "input": {...}} 또는 {"action": "final", "answer": "...",
  "evidence_ids": [...]}. JSON이 아니면 한 번 고쳐 달라고 다시 묻고, 그래도 아니면 실패로 끝낸다.
- 도구는 허용 목록에 있는 것만 부른다. 기본 도구: write_todos(계획), write_note·read_note(가상 메모장, 메모리 안),
  task(하위 에이전트, 허용된 도구 일부만 받음). 바깥 도구(검색 등)는 호출하는 쪽이 넘긴다. 모두 읽기 전용이어야 한다.
- 예산: 단계 수, 모델 호출 수, 토큰 수(모델이 알려 준 사용량), 마감 시각. 하나라도 넘으면 `budget_exhausted`로 멈춘다.
- 최종 답의 근거 ID는 이번 실행에서 도구가 실제로 돌려준 ID만 받는다. 나머지는 버리고 `dropped_evidence`에 적는다.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

ModelFn = Callable[[Sequence[Mapping[str, Any]]], tuple[str, Mapping[str, Any]]]
ToolFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]
BUILTIN = ("write_todos", "write_note", "read_note", "task")
MAX_NOTE = 20_000
_JSON = re.compile(r"\{.*\}", re.S)


class AgentError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    run: ToolFn
    read_only: bool = True


@dataclass(frozen=True)
class Specialist:
    name: str
    instructions: str
    tools: tuple[str, ...]


@dataclass
class Limits:
    max_steps: int = 8
    max_model_calls: int = 12
    max_tokens: int = 20_000
    deadline: float | None = None  # time.monotonic() 기준


@dataclass
class _State:
    todos: list[dict[str, Any]] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)
    evidence: set[str] = field(default_factory=set)
    calls: int = 0
    tokens: int = 0
    steps: list[dict[str, Any]] = field(default_factory=list)


def _parse(text: str) -> dict[str, Any] | None:
    m = _JSON.search(text or "")
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return out if isinstance(out, dict) and isinstance(out.get("action"), str) else None


def _system(goal: str, tools: Mapping[str, str], specialists: Sequence[Specialist]) -> str:
    lines = [
        "너는 문서 근거로만 답하는 연구 도우미다. 도구로 근거를 찾고, 근거가 없으면 모른다고 답한다.",
        '매 단계 JSON 하나로만 답한다. 도구: {"action": 이름, "input": {...}}. 끝: {"action": "final", '
        '"answer": 글, "evidence_ids": [도구가 준 id]}.',
        "도구:",
        *(f"- {name}: {desc}" for name, desc in tools.items()),
    ]
    if specialists:
        lines.append('task 도구의 input은 {"specialist": 이름, "goal": 글}. 하위 에이전트:')
        lines += [f"- {sp.name}: {sp.instructions}" for sp in specialists]
    lines.append(f"목표: {goal}")
    return "\n".join(lines)


class AgentLoop:
    def __init__(
        self,
        model: ModelFn,
        tools: Sequence[Tool],
        *,
        specialists: Sequence[Specialist] = (),
        limits: Limits | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        for t in tools:
            if not t.read_only:
                raise AgentError("TOOL_NOT_READ_ONLY", f"쓰기 도구는 넣을 수 없어요: {t.name}")
            if t.name in BUILTIN or t.name == "final":
                raise AgentError("TOOL_NAME_RESERVED", f"예약된 도구 이름이에요: {t.name}")
        self.model, self.tools = model, {t.name: t for t in tools}
        self.specialists = {sp.name: sp for sp in specialists}
        for sp in specialists:
            unknown = set(sp.tools) - set(self.tools)
            if unknown:
                raise AgentError("SPECIALIST_TOOL_UNKNOWN", f"하위 에이전트 도구가 없어요: {sorted(unknown)}")
        self.limits = limits or Limits()
        self.clock = clock

    # ------------------------------------------------------------ 모델·예산
    def _ask(self, st: _State, messages: list[dict[str, Any]]) -> str:
        lim = self.limits
        if st.calls >= lim.max_model_calls or st.tokens >= lim.max_tokens:
            raise _Budget("모델 호출·토큰 한도에 닿았어요")
        if lim.deadline is not None and self.clock() >= lim.deadline:
            raise _Budget("시간 한도에 닿았어요")
        st.calls += 1
        text, usage = self.model(messages)
        st.tokens += int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        return text

    # ------------------------------------------------------------ 도구
    def _call(self, st: _State, name: str, args: Mapping[str, Any], allowed: Sequence[str], depth: int) -> Any:
        if name == "write_todos":
            items = args.get("todos")
            if not isinstance(items, list) or len(items) > 20:
                return {"error": "todos는 20개 이하 목록이에요"}
            st.todos = [
                {
                    "task": str(x.get("task", x)) if isinstance(x, dict) else str(x),
                    "done": bool(isinstance(x, dict) and x.get("done")),
                }
                for x in items
            ]  # noqa: E501
            return {"todos": st.todos}
        if name == "write_note":
            key, text = str(args.get("name", "")), str(args.get("text", ""))
            if not key or len(text) > MAX_NOTE:
                return {"error": "메모 이름과 20000자 이하 글이 필요해요"}
            st.notes[key] = text
            return {"saved": key}
        if name == "read_note":
            return {"text": st.notes.get(str(args.get("name", "")))}
        if name == "task":
            sp = self.specialists.get(str(args.get("specialist", "")))
            if sp is None or depth > 0:
                return {"error": "부를 수 없는 하위 에이전트예요"}
            sub = self._run(str(args.get("goal", "")), sp.tools, st, depth + 1, sp.instructions)
            return {"answer": sub["answer"], "evidence_ids": sub["evidence_ids"], "status": sub["status"]}
        if name not in allowed:
            return {"error": f"허용되지 않은 도구예요: {name}"}
        out = dict(self.tools[name].run(args))
        for item in out.get("results", []) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                st.evidence.add(item["id"])
        return out

    # ------------------------------------------------------------ 반복
    def _run(self, goal: str, allowed: Sequence[str], st: _State, depth: int, role: str = "") -> dict[str, Any]:
        names = {n: self.tools[n].description for n in allowed}
        names |= {
            "write_todos": "계획(할 일 목록)을 적는다. input {todos: [글]}",
            "write_note": "메모장에 적는다. input {name, text}",
            "read_note": "메모장을 읽는다. input {name}",
        }
        if depth == 0 and self.specialists:
            names["task"] = "하위 에이전트에게 일을 맡긴다"
        system = _system(goal, names, list(self.specialists.values()) if depth == 0 else [])
        if role:
            system = f"역할: {role}\n" + system
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": goal}]
        for _ in range(self.limits.max_steps):
            reply = _parse(self._ask(st, messages))
            if reply is None:
                messages.append({"role": "user", "content": "JSON 하나로만 다시 답해 주세요."})
                reply = _parse(self._ask(st, messages))
                if reply is None:
                    raise AgentError("AGENT_OUTPUT_INVALID", "모델 답이 정한 JSON 형식이 아니에요")
            action = reply["action"]
            if action == "final":
                asked = [x for x in reply.get("evidence_ids") or [] if isinstance(x, str)]
                kept = [x for x in asked if x in st.evidence]
                st.steps.append({"depth": depth, "action": "final"})
                return {
                    "status": "completed",
                    "answer": str(reply.get("answer", "")),
                    "evidence_ids": kept,
                    "dropped_evidence": [x for x in asked if x not in st.evidence],
                }
            raw = reply.get("input")
            args: dict[str, Any] = raw if isinstance(raw, dict) else {}
            result = self._call(st, action, args, allowed, depth)
            st.steps.append({"depth": depth, "action": action, "ok": "error" not in result})
            messages.append({"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)})
            messages.append({"role": "user", "content": "도구 결과: " + json.dumps(result, ensure_ascii=False)[:6000]})
        raise _Budget("단계 한도에 닿았어요")

    def run(self, goal: str, *, tools: Sequence[str] | None = None) -> dict[str, Any]:
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 4000:
            raise AgentError("GOAL_INVALID", "목표를 4000자 안에서 적어 주세요")
        st = _State()
        allowed = list(tools) if tools is not None else list(self.tools)
        try:
            out = self._run(goal.strip(), allowed, st, 0)
        except _Budget as exc:
            out = {
                "status": "budget_exhausted",
                "answer": "",
                "evidence_ids": [],
                "dropped_evidence": [],
                "reason": str(exc),
            }  # noqa: E501
        return {
            **out,
            "todos": st.todos,
            "notes": sorted(st.notes),
            "usage": {"model_calls": st.calls, "tokens": st.tokens},
            "steps": st.steps,
        }


class _Budget(Exception):
    pass
