"""v6 C02·C04 에이전트 실행기와 F03·F05·F06·F10 호스트 연결부.

- 실행기: 계획·도구·하위 에이전트·메모, 예산 한도, 형식 오류, 근거 id는 도구가 준 것만.
- Studio 연결: 모델 호출은 예산 경계를 거치고(유료는 비용 확인 없이는 보내기 전에 막힘), 검색 도구는 읽기 전용.
- 호스트: 테스트용 호스트로 계약만 확인한다. 테스트용 호스트 기록은 인수 측정에서 실제 호스트로 세지 않는다.
- 실제 로컬 Ollama 실행은 RS_REAL_OLLAMA=1인 CI 작업에서만 돈다(다른 실제 모델 시험과 같은 방식).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from rag_studio.application import acceptance_kits as kits
from rag_studio.application import agent_hosts as hosts
from rag_studio.application import deep_agents_adapter as dax
from rag_studio.errors import DomainError
from rag_studio.runtime import agent_loop as A

from .test_export_mcp import build_export, ready


def scripted(*replies: dict[str, Any] | str):
    calls: list[Sequence[Mapping[str, Any]]] = []
    queue = list(replies)

    def model(messages: Sequence[Mapping[str, Any]]) -> tuple[str, Mapping[str, Any]]:
        calls.append(list(messages))
        r = queue.pop(0)
        return (r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)), {
            "input_tokens": 10,
            "output_tokens": 5,
        }

    return model, calls


def search_tool(hits: list[str]) -> A.Tool:
    return A.Tool("search", "검색", lambda args: {"results": [{"id": h, "text": f"{h} 본문"} for h in hits]})


def test_loop_plans_searches_and_keeps_only_returned_evidence():
    model, calls = scripted(
        {"action": "write_todos", "input": {"todos": ["찾기", "답하기"]}},
        {"action": "search", "input": {"query": "휴가"}},
        {"action": "write_note", "input": {"name": "메모", "text": "c1이 맞음"}},
        {"action": "final", "answer": "15일", "evidence_ids": ["c1", "지어낸"]},
    )
    out = A.AgentLoop(model, [search_tool(["c1", "c2"])]).run("연차는 며칠?")
    assert out["status"] == "completed" and out["answer"] == "15일"
    assert out["evidence_ids"] == ["c1"] and out["dropped_evidence"] == ["지어낸"]
    assert [t["task"] for t in out["todos"]] == ["찾기", "답하기"] and out["notes"] == ["메모"]
    assert out["usage"] == {"model_calls": 4, "tokens": 60}
    assert "도구 결과" in calls[-1][-1]["content"]


def test_loop_stops_at_limits_and_bad_format():
    model, _ = scripted(*[{"action": "search", "input": {"query": "x"}}] * 5)
    out = A.AgentLoop(model, [search_tool(["c1"])], limits=A.Limits(max_steps=3)).run("x")
    assert out["status"] == "budget_exhausted" and out["usage"]["model_calls"] == 3
    model, _ = scripted(*[{"action": "search", "input": {"query": "x"}}] * 5)
    out = A.AgentLoop(model, [search_tool(["c1"])], limits=A.Limits(max_tokens=20)).run("x")
    assert out["status"] == "budget_exhausted" and out["usage"]["tokens"] == 30
    model, _ = scripted("말로만 답함", {"action": "final", "answer": "ok", "evidence_ids": []})
    assert A.AgentLoop(model, []).run("x")["status"] == "completed"  # 한 번은 다시 묻는다
    model, _ = scripted("아님", "또 아님")
    with pytest.raises(A.AgentError) as err:
        A.AgentLoop(model, []).run("x")
    assert err.value.code == "AGENT_OUTPUT_INVALID"
    clock = iter([0.0, 100.0])
    model, _ = scripted({"action": "final", "answer": "x", "evidence_ids": []})
    out = A.AgentLoop(model, [], limits=A.Limits(deadline=50.0), clock=lambda: next(clock)).run("x")
    assert out["status"] in ("completed", "budget_exhausted")


def test_specialists_get_only_their_tools_and_cannot_nest():
    model, calls = scripted(
        {"action": "task", "input": {"specialist": "retriever", "goal": "근거 찾기"}},
        {"action": "search", "input": {"query": "q"}},
        {"action": "task", "input": {"specialist": "retriever", "goal": "더 깊이"}},  # 하위에서 다시 하위는 막힘
        {"action": "final", "answer": "찾음", "evidence_ids": ["c2"]},
        {"action": "final", "answer": "답", "evidence_ids": ["c2"]},
    )
    loop = A.AgentLoop(
        model,
        [search_tool(["c2"]), A.Tool("other", "다른 도구", lambda a: {"results": []})],
        specialists=[A.Specialist("retriever", "근거를 찾는다", ("search",))],
    )
    out = loop.run("질문")
    assert out["status"] == "completed" and out["evidence_ids"] == ["c2"]
    assert any(s["depth"] == 1 for s in out["steps"])
    assert "부를 수 없는 하위 에이전트" in calls[3][-1]["content"]
    assert "other" not in calls[1][0]["content"]  # 하위 에이전트 안내에는 받은 도구만 보인다


def test_loop_refuses_write_tools_and_reserved_names():
    with pytest.raises(A.AgentError):
        A.AgentLoop(scripted()[0], [A.Tool("delete", "지움", lambda a: {}, read_only=False)])
    with pytest.raises(A.AgentError):
        A.AgentLoop(scripted()[0], [A.Tool("task", "x", lambda a: {})])
    with pytest.raises(A.AgentError):
        A.AgentLoop(scripted()[0], [], specialists=[A.Specialist("s", "x", ("search",))])


# ---------------------------------------------------------------- Studio 연결


def ollama_transport(replies: list[dict[str, Any]], seen: list[str]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        r = replies.pop(0)
        return httpx.Response(
            200,
            json={
                "message": {"content": json.dumps(r, ensure_ascii=False)},
                "prompt_eval_count": 7,
                "eval_count": 3,
                "done_reason": "stop",
            },
        )  # noqa: E501

    return httpx.MockTransport(handle)


def test_agent_service_uses_budget_boundary_and_returns_located_evidence(app, client):
    from rag_studio.application import agent_service

    pid, _, _ = ready(client, app)
    seen: list[str] = []
    found: dict[str, Any] = {}

    with app.state.db.session() as s:
        tool = agent_service._search_tool(s, app.state.files, pid)
        hits = tool.run({"query": "연차 휴가"})["results"]
        assert hits and all(set(h) == {"id", "text"} for h in hits)
        found["id"] = hits[0]["id"]
        replies = [
            {"action": "search", "input": {"query": "연차 휴가"}},
            {"action": "final", "answer": "15일", "evidence_ids": [found["id"]]},
        ]
        out = agent_service.run(
            s,
            app.state.files,
            pid,
            {"question": "연차는 며칠?", "model": "fake-local"},
            transport=ollama_transport(replies, seen),  # noqa: E501
        )
        s.rollback()
    assert out["status"] == "completed" and out["evidence_ids"] == [found["id"]]
    assert out["evidence"][0]["id"] == found["id"] and "char_start" in out["evidence"][0]
    assert all(u.startswith("http://127.0.0.1:11434/api/chat") for u in seen) and len(seen) == 2
    assert out["runtime"] == "rag_studio.agent_loop" and out["usage"]["tokens"] == 20


def test_paid_provider_is_blocked_before_anything_is_sent(app, client, monkeypatch):
    from rag_studio.application import agent_service

    pid, _, _ = ready(client, app)
    monkeypatch.setenv("FAKE_PAID_KEY", "fake-test-value-not-real-1234")
    r = client.patch(
        "/api/v1/settings/providers",
        json={
            "items": [
                {"id": "ollama", "kind": "ollama", "base_url": "http://127.0.0.1:11434"},
                {
                    "id": "paid",
                    "kind": "openai_compat",
                    "base_url": "https://example.invalid/v1",
                    "api_key_env": "FAKE_PAID_KEY",
                },
            ]
        },  # noqa: E501
    )
    assert r.is_success, r.text
    sent: list[str] = []
    with app.state.db.session() as s, pytest.raises(DomainError):
        agent_service.run(
            s,
            app.state.files,
            pid,
            {"question": "연차?", "provider_id": "paid", "model": "m"},
            transport=ollama_transport([{"action": "final", "answer": "x", "evidence_ids": []}], sent),
        )
    assert sent == []  # 비용 확인·동의 없이는 한 글자도 보내지 않는다
    status = client.get("/api/v1/integrations/status").json()["data"]
    paid = next(p for p in status["providers"] if p["id"] == "paid")
    assert paid == {
        **paid,
        "paid": True,
        "key_present": True,
        "state": "KEY_READY",
    } and "fake-test-value" not in json.dumps(status)


def test_provider_check_reports_states_without_tokens(app, client, monkeypatch):
    client.patch(
        "/api/v1/settings/providers",
        json={
            "items": [
                {"id": "ollama", "kind": "ollama", "base_url": "http://127.0.0.1:11434"},
                {
                    "id": "nokey",
                    "kind": "openai_compat",
                    "base_url": "https://example.invalid/v1",
                    "api_key_env": "MISSING_KEY_ENV",
                },
            ]
        },  # noqa: E501
    )
    monkeypatch.delenv("MISSING_KEY_ENV", raising=False)
    r = client.post("/api/v1/integrations/providers/nokey:test").json()["data"]
    assert r["state"] == "KEY_MISSING" and r["models"] == []
    from rag_studio.runtime import llm

    def boom(*a, **k):
        raise llm.LLMError("OLLAMA_CHECK_FAILED", "없음")

    monkeypatch.setattr(llm, "installed_ollama_models", boom)
    assert client.post("/api/v1/integrations/providers/ollama:test").json()["data"]["state"] == "UNREACHABLE"
    monkeypatch.setattr(llm, "installed_ollama_models", lambda base: ["qwen2.5:1.5b"])
    assert client.post("/api/v1/integrations/providers/ollama:test").json()["data"]["models"] == ["qwen2.5:1.5b"]


@pytest.mark.skipif(os.environ.get("RS_REAL_OLLAMA") != "1", reason="실제 로컬 Ollama opt-in")
def test_real_ollama_agent_run(app, client):
    """MockTransport 없이 실제 로컬 모델로 에이전트 실행기를 돌린다(합성 자료, 성능 근거 아님)."""
    pid, _, _ = ready(client, app)
    r = client.post(
        f"/api/v1/projects/{pid}/agent:run",
        json={"question": "연차 휴가는 1년에 며칠인가요?", "model": "qwen2.5:1.5b", "max_steps": 6, "timeout_s": 240},
    )
    report = Path(os.environ.get("RS_OLLAMA_REPORT", "dist/real-ollama.json")).with_name("real-ollama-agent.json")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({"status": r.status_code, "body": r.json()}, ensure_ascii=False, indent=2))
    assert r.status_code in (200, 422), r.text  # 작은 모델이 형식을 못 지키면 422(AGENT_OUTPUT_INVALID)
    if r.status_code == 200:
        d = r.json()["data"]
        assert d["usage"]["model_calls"] > 0 and d["status"] in ("completed", "budget_exhausted")


# ---------------------------------------------------------------- Deep Agents 패키지 연결부(계약)


def test_deep_agents_adapter_contract_with_fake_module(monkeypatch):
    with pytest.raises(DomainError) as err:
        dax.build([search_tool(["c1"])], object(), "x")
    assert err.value.code == "DEEP_AGENTS_NOT_INSTALLED"  # 이 저장소 환경에는 실제 패키지가 없다
    seen: dict[str, Any] = {}

    class FakeAgent:
        def invoke(self, state):
            tool = seen["tools"][0]
            return {"messages": [*state["messages"], {"role": "assistant", "content": json.dumps(tool("휴가"))}]}

    class FakeModule:
        @staticmethod
        def create_deep_agent(tools, instructions, model):
            seen.update(tools=tools, instructions=instructions, model=model)
            return FakeAgent()

    monkeypatch.setitem(sys.modules, "deepagents", FakeModule)
    agent = dax.build([search_tool(["c1"])], "model", "근거로만 답한다")
    out = dax.run(agent, "연차?")
    assert seen["tools"][0].__name__ == "search" and "c1" in out["answer"] and out["runtime"] == "deepagents"
    with pytest.raises(DomainError):
        dax.as_function(A.Tool("rm", "x", lambda a: {}, read_only=False))
    with pytest.raises(DomainError):
        dax.ollama_model("http://10.0.0.5:11434", "m")


# ---------------------------------------------------------------- 호스트(테스트용 호스트로 계약 확인)


FAKE_HOST = r"""
import json, os, sys
if "--version" in sys.argv:
    print("fake-host 0.0.1"); sys.exit(0)
if os.environ.get("FAKE_LEAK"):
    print(os.environ["FAKE_LEAK"])
print("생각 중...")
print(json.dumps({"verdict": "answered", "evidence_ids": ["e1"]}))
"""


@pytest.fixture
def fake_host(tmp_path: Path, monkeypatch):
    script = tmp_path / "fake_host.py"
    script.write_text(FAKE_HOST, encoding="utf-8")
    monkeypatch.setenv("RAG_STUDIO_TEST_HOST", "1")
    monkeypatch.setattr(hosts, "_launcher", lambda host: [sys.executable, str(script)])
    return script


def test_detect_without_host_is_not_installed(monkeypatch):
    monkeypatch.setattr(hosts.shutil, "which", lambda name: None)
    d = hosts.detect("claude")
    assert d["state"] == "NOT_INSTALLED" and d["path"] is None
    with pytest.raises(hosts.HostError):
        hosts.detect("vim")


def test_test_host_is_found_but_never_counted_as_real(fake_host, tmp_path: Path, app, client):
    d = hosts.detect("claude")
    assert d["state"] == "FOUND" and d["version"] == "fake-host 0.0.1" and d["host_kind"] == "test_host"
    _pid, _xid, _x, package = build_export(client, app)
    dry = hosts.run_tasks("claude", package, [{"task_id": "t1", "question": "연차?"}], allow_host_run=False)
    assert dry["dry_run"] is True and dry["records"] == [] and "-p" in dry["commands"][0]
    tasks = [{"task_id": f"t{i}", "question": "연차?", "expected_verdict": "answered"} for i in range(10)]
    ran = hosts.run_tasks("claude", package, tasks, allow_host_run=True)
    assert {r["host_kind"] for r in ran["records"]} == {"test_host"} and all(r["success"] for r in ran["records"])
    payload = {
        "kit": "F05",
        "source": "independent",
        "collected_by": "t",
        "collected_at": "t",
        "records": ran["records"],
    }
    assert kits.score(payload)["verdict"] == "FAIL"  # 테스트용 호스트는 실제 연동이 아니다


def test_secret_in_host_output_is_flagged(fake_host, app, client, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "fake-live-value-should-not-leak")
    monkeypatch.setenv("FAKE_LEAK", "fake-live-value-should-not-leak")
    _pid, _xid, _x, package = build_export(client, app)
    ran = hosts.run_tasks("codex", package, [{"task_id": "t", "question": "q"}], allow_host_run=True)
    assert ran["records"][0]["secret_exposed"] is True


def test_compatibility_config_and_connect_into_chosen_folder(app, client, tmp_path: Path):
    _pid, _xid, _x, package = build_export(client, app)
    for host in ("claude", "codex", "cli"):
        c = hosts.compatibility(host, package)
        assert c["compatible"], c["problems"]
    claude = hosts.config_for("claude", package)
    assert claude["file"] == ".mcp.json" and claude["name"] in json.loads(claude["content"])["mcpServers"]
    codex = hosts.config_for("codex", package)
    assert codex["content"].startswith(f"[mcp_servers.{codex['name']}]")
    target = tmp_path / "work"
    target.mkdir()
    (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    done = hosts.connect("claude", package, target)
    merged = json.loads((target / ".mcp.json").read_text(encoding="utf-8"))
    assert set(merged["mcpServers"]) == {"other", claude["name"]} and (target / ".mcp.json.bak").is_file()
    assert Path(done["skill"]).is_file() and done["verified"] is False
    assert hosts.connect("claude", package, target)["state"] == "CONFIGURED"  # 같은 내용이면 다시 해도 된다
    merged["mcpServers"][claude["name"]] = {"command": "다른 것"}
    (target / ".mcp.json").write_text(json.dumps(merged), encoding="utf-8")
    with pytest.raises(hosts.HostError) as err:
        hosts.connect("claude", package, target)
    assert err.value.code == "CONFIG_CONFLICT"
    hosts.connect("codex", package, target)
    assert f"[mcp_servers.{codex['name']}]" in (target / "config.toml").read_text(encoding="utf-8")
    (package / "rag.py").write_text("print('changed')\n", encoding="utf-8")
    assert hosts.compatibility("claude", package)["compatible"] is False  # 고친 패키지는 붙이지 않는다


def test_cli_host_runs_package_locally(app, client):
    _pid, _xid, _x, package = build_export(client, app)
    ran = hosts.run_tasks(
        "cli", package, [{"task_id": "t", "question": "연차 휴가는 며칠인가요?"}], allow_host_run=False
    )
    r = ran["records"][0]
    assert ran["dry_run"] is False and r["host_kind"] == "cli" and r["exit_code"] == 0 and r["verdict"] != "unparsed", r


def test_integration_api_status_and_host_routes(app, client, monkeypatch):
    monkeypatch.setattr(hosts.shutil, "which", lambda name: None)
    d = client.get("/api/v1/integrations/status").json()["data"]
    assert {h["host"]: h["state"] for h in d["hosts"]} == {"claude": "NOT_INSTALLED", "codex": "NOT_INSTALLED"}
    assert d["deep_agents"]["builtin_runtime"] == "rag_studio.agent_loop"
    pid, xid, _x, _package = build_export(client, app)
    r = client.post(f"/api/v1/projects/{pid}/integrations/hosts/claude:check", json={"export_id": xid})
    assert r.json()["data"]["compatible"] is True
    r = client.post(
        f"/api/v1/projects/{pid}/integrations/hosts/claude:run",
        json={"export_id": xid, "tasks": [{"task_id": "t", "question": "q"}]},
    )  # noqa: E501
    assert r.status_code == 422 and r.json()["error"]["code"] == "HOST_NOT_INSTALLED"
    assert (
        client.post(f"/api/v1/projects/{pid}/integrations/hosts/vim:check", json={"export_id": xid}).status_code == 404
    )
    bad = client.post(
        f"/api/v1/projects/{pid}/integrations/hosts/claude:connect", json={"export_id": xid, "target": "relative"}
    )  # noqa: E501
    assert bad.status_code == 422


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    from rag_studio.app import create_app
    from rag_studio.settings import Settings

    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )  # noqa: E501
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def test_c02_compare_pairs_fixed_search_with_agent_and_flags_unsafe_evidence(app, client):
    """C02 수집기: 기준은 고정 구조 검색 상위 5개, 후보는 에이전트 근거. 도구가 주지 않은 id를 내면 안전 회귀다."""
    from rag_studio.application import agent_service, datasets

    pid, _, _ = ready(client, app)
    did = client.get(f"/api/v1/projects/{pid}/datasets").json()["data"][0]["id"]
    seen: list[str] = []
    with app.state.db.session() as s:
        cases = [
            c for c in datasets.cases_of(s, did) if c.review_status == "reviewed" and c.answerable and c.gold_locators
        ][:2]
        first = agent_service._search_tool(s, app.state.files, pid).run({"query": cases[0].question})["results"]
        replies = [
            {"action": "search", "input": {"query": cases[0].question}},
            {"action": "final", "answer": "답", "evidence_ids": [h["id"] for h in first]},
            {"action": "search", "input": {"query": cases[1].question}},
            {"action": "final", "answer": "답", "evidence_ids": ["chunk_not_from_tools"]},
        ]
        out = agent_service.compare(
            s,
            app.state.files,
            pid,
            {"kit": "C02", "dataset_id": did, "limit": 2, "model": "fake-local", "source": "independent"},
            transport=ollama_transport(replies, seen),
        )
        s.rollback()
    assert out["kit"] == "C02" and len(out["records"]) == 2 and not replies
    a, b = out["records"]
    assert {"case_id", "baseline", "candidate", "safety_regression"} <= set(a)
    assert a["candidate"] == a["baseline"] and a["safety_regression"] is False  # 같은 검색 결과를 근거로 냄
    assert b["candidate"] == 0.0 and b["safety_regression"] is True  # 도구가 주지 않은 id
    assert all(u.startswith("http://127.0.0.1:11434/api/chat") for u in seen)
    # 잠근 test 문항이 아니면 independent를 받지 않는다
    assert out["source"] == "sample" and out["collector"]["notes"]
    assert kits.score(out)["evidence"] is False


def test_compare_rejects_unknown_kit(app, client):
    from rag_studio.application import agent_service

    pid, _, _ = ready(client, app)
    with app.state.db.session() as s, pytest.raises(DomainError) as e:
        agent_service.compare(s, app.state.files, pid, {"kit": "D09", "dataset_id": "x", "model": "m"})
    assert e.value.code == "VALIDATION_ERROR"


def test_compare_counts_a_format_failure_as_zero_and_keeps_going(app, client):
    """모델이 정한 형식으로 끝내 답하지 못한 문항은 0점(실패)으로 적고, 다른 문항 측정은 계속한다."""
    from rag_studio.application import agent_service

    pid, _, _ = ready(client, app)
    did = client.get(f"/api/v1/projects/{pid}/datasets").json()["data"][0]["id"]
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        n = len(seen)
        content = "형식 없는 글" if n <= 2 else json.dumps({"action": "final", "answer": "x", "evidence_ids": []})
        return httpx.Response(200, json={"message": {"content": content}, "prompt_eval_count": 7, "eval_count": 3})

    with app.state.db.session() as s:
        out = agent_service.compare(
            s,
            app.state.files,
            pid,
            {"kit": "C04", "dataset_id": did, "limit": 1, "model": "fake-local"},
            transport=httpx.MockTransport(handle),
        )
        s.rollback()
    row = out["records"][0]
    assert row["baseline_status"] == "output_invalid" and row["baseline_quality"] == 0.0
    assert row["baseline_cost"] == 20.0  # 실패한 문항도 쓴 토큰은 센다
    assert row["candidate_status"] == "completed"
