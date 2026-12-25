"""2026-12-26 점검 회귀 시험: 비용 잠금(C3) · 로컬 서버 조작(C4) · 비밀 검사 규칙(1-5) · Nemotron VL 안전장치(2-3).

모든 외부 응답은 httpx.MockTransport로 만든다. 실제 Nebius 호출은 0회다.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio import secret_patterns
from rag_studio.adapters import nemotron_vl
from rag_studio.adapters.parsers import ParseError
from rag_studio.app import create_app
from rag_studio.application import budget, vision_parse
from rag_studio.application import query as query_svc
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV, NEBIUS_MODELS
from rag_studio.errors import DomainError
from rag_studio.runtime import llm
from rag_studio.settings import Settings
from rag_studio.storage.db import AppSetting, BudgetReservation, Database, UsageRecord
from rag_studio.storage.files import LocalFileStore
from tests.backend import fixtures_gen as fx

from .test_budget_reservations import P, db  # noqa: F401 — 같은 예산 fixture
from .test_nemotron_vl_adapter import OPTIONS_IMAGE, OPTIONS_PDF, PAGE_PAYLOAD, enabled_provider, png_bytes
from .test_nemotron_vl_adapter import PRICE as VL_PRICE

OK = {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
MESSAGES = [{"role": "user", "content": "q"}]
Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def key_and_no_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    monkeypatch.setenv("RS_TEST_KEY", "test-only")  # check-secrets: allow
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, "test-only")
    waits: list[float] = []
    monkeypatch.setattr(budget, "SLEEP", waits.append)
    return waits


def paid(db: Database, handler: Handler, **kw: Any) -> tuple[llm.LLMReply, float | None, dict[str, Any]]:  # noqa: F811
    with db.session() as s:
        return budget.call(s, "a", P, "m", MESSAGES, 100, True, transport=httpx.MockTransport(handler), **kw)


def refuse(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused")


def cut(_: httpx.Request) -> httpx.Response:
    raise httpx.ReadError("closed")


# ---------------------------------------------------------------- C3. 비용 잠금


@pytest.mark.parametrize(
    ("first", "code", "state"),
    [
        (refuse, "LLM_UNREACHABLE", "released"),
        (lambda _: httpx.Response(529, json={"message": "System is overloaded."}), "LLM_OVERLOADED", "released"),
        (
            lambda _: httpx.Response(200, json={**OK, "choices": [{"message": {"content": None}}]}),
            "LLM_RESPONSE_INVALID",
            "settled",
        ),
        (
            lambda _: httpx.Response(200, json={**OK, "choices": [{"finish_reason": "length", "message": {}}]}),
            "LLM_OUTPUT_TRUNCATED",
            "settled",
        ),
    ],
)
def test_transient_failure_does_not_lock_later_paid_calls(db: Database, first: Handler, code: str, state: str):  # noqa: F811
    with pytest.raises(llm.LLMError) as err:
        paid(db, first)
    assert err.value.code == code
    with db.session() as s:
        row = s.scalars(select(BudgetReservation)).one()
        assert row.state == state
        assert row.actual_cost == (pytest.approx(0.11) if state == "settled" else None)  # 10 × 1원 + 10 × 10원, 1K 기준
        assert row.receipt is not None and row.receipt["error"] == code
    assert paid(db, lambda _: httpx.Response(200, json=OK))[0].text == "ok"


@pytest.mark.parametrize(
    ("first", "code"),
    [
        (cut, "LLM_STREAM_INTERRUPTED"),
        (lambda _: httpx.Response(200, text="<html>gateway</html>"), "LLM_RESPONSE_INVALID"),
        (lambda _: httpx.Response(500), "LLM_HTTP"),
    ],
)
def test_unknown_charge_still_locks_until_the_owner_settles_it(db: Database, first: Handler, code: str):  # noqa: F811
    with pytest.raises(llm.LLMError) as err:  # JSON이 아니거나 끊겨도 정해진 오류로 온다
        paid(db, first)
    assert err.value.code == code
    with pytest.raises(DomainError) as locked:  # 과금됐는지 모르면 지금처럼 막는다
        paid(db, lambda _: httpx.Response(200, json=OK))
    assert locked.value.code == "BUDGET_RECONCILIATION_REQUIRED"
    with db.session() as s:
        item = budget.open_items(s)[0]
        assert item["error"] == code and item["estimate"] > 0
        budget.resolve(s, item["id"], 0)
    with db.session() as s:
        assert budget.open_items(s) == [] and budget.unresolved_count(s) == 0
        assert s.scalars(select(UsageRecord)).one().cost_est == 0
    assert paid(db, lambda _: httpx.Response(200, json=OK))[0].text == "ok"


def test_settled_amount_counts_toward_the_limit_and_only_once(db: Database):  # noqa: F811
    with pytest.raises(llm.LLMError):
        paid(db, cut)
    with db.session() as s:
        item = budget.open_items(s)[0]
        budget.resolve(s, item["id"], 9.5)
        assert budget.month_spend(s) == pytest.approx(9.5)
    with db.session() as s, pytest.raises(DomainError) as again:
        budget.resolve(s, item["id"], 0)
    assert again.value.code == "NOT_FOUND"
    with db.session() as s, pytest.raises(DomainError) as over:
        budget.call(s, "a", P, "m", MESSAGES, 100, True, transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    assert over.value.code == "BUDGET_EXCEEDED"


def test_only_refused_requests_are_retried_after_the_wait_the_provider_asked(
    db: Database,  # noqa: F811
    key_and_no_wait: list[float],
):
    replies = [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(529), httpx.Response(200, json=OK)]
    reply, cost, _ = paid(db, lambda _: replies.pop(0), retries=2, stage="answer")
    assert reply.text == "ok" and cost == pytest.approx(0.11)
    assert key_and_no_wait[0] == 7 and 8 <= key_and_no_wait[1] <= 9
    with db.session() as s:
        rows = {r.state: r for r in s.scalars(select(BudgetReservation))}
        receipt = rows["settled"].receipt
        assert receipt is not None and receipt["retries"] == 2 and receipt["stage"] == "answer"
    calls: list[int] = []

    def server_error(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500)

    with pytest.raises(llm.LLMError):
        paid(db, server_error, retries=2)
    assert len(calls) == 1  # 과금됐을 수 있는 실패는 다시 보내지 않는다


def test_receipt_keeps_what_the_plan_promises_without_text_or_keys(db: Database):  # noqa: F811
    body = {
        **OK,
        "choices": [{"message": {"content": "비밀 답"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 4},
            "completion_tokens_details": {"reasoning_tokens": 3},
        },
    }
    paid(db, lambda _: httpx.Response(200, json=body, headers={"x-request-id": "req-1"}), stage="smoke")
    with db.session() as s:
        receipt = s.scalars(select(BudgetReservation)).one().receipt
    assert receipt is not None
    want = {
        "request_id": "req-1",
        "status": 200,
        "cached_tokens": 4,
        "reasoning_tokens": 3,
        "finish": "stop",
        "tokens_in": 10,
        "tokens_out": 10,
        "stage": "smoke",
        "endpoint": "api.example.com",
    }
    assert want.items() <= receipt.items()
    assert receipt["latency_ms"] >= 0 and len(receipt["request_sha256"]) == len(receipt["response_sha256"]) == 64
    dumped = json.dumps(receipt, ensure_ascii=False)
    assert "비밀 답" not in dumped and "test-only" not in dumped


# ---------------------------------------------------------------- C4. 다른 사이트의 로컬 서버 조작


@pytest.fixture
def client(tmp_path: Path, migrated_url: str) -> TestClient:
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    # 실제 소켓 연결처럼 보이게 한다. TestClient 기본값은 검사를 건너뛴다.
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


@pytest.mark.parametrize(
    "host", ["evil.example:8765", "127.0.0.1.evil.example", "", "127.0.0.1@evil.example", "10.0.0.5"]
)
def test_foreign_host_cannot_read_or_change_anything(client: TestClient, host: str):
    assert client.get("/api/v1/projects", headers={"Host": host}).status_code == 403
    r = client.patch("/api/v1/settings/security", json={"external_transfer": "ask"}, headers={"Host": host})
    assert r.status_code == 403 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    assert client.get("/api/v1/settings/security").json()["data"]["external_transfer"] == "block"


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "[::1]:8765"])
def test_this_pc_still_works(client: TestClient, host: str):
    assert client.get("/api/v1/health", headers={"Host": host}).status_code == 200
    r = client.post("/api/v1/projects", json={"name": "A"}, headers={"Host": host, "Origin": f"http://{host}"})
    assert r.status_code == 201
    assert client.post("/api/v1/projects", json={"name": "B"}, headers={"Host": host}).status_code == 201  # 스크립트


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_other_sites_cannot_send_changes(client: TestClient, headers: dict[str, str]):
    r = client.post("/api/v1/projects:sample", headers=headers)
    assert r.status_code == 403 and r.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    assert client.get("/api/v1/projects").json()["data"] == []


# ---------------------------------------------------------------- 1-5. 비밀 검사 규칙


@pytest.mark.parametrize(
    "line",
    [
        "key = nvapi-" + "a1" * 20,
        "NEBIUS_API_KEY=" + "Ab3" * 12,
        'NVIDIA_API_KEY: "' + "Ab3" * 12 + '"',
        "token: pypi-" + "AgEI1" * 8,
        "Bearer " + ".".join(("eyJ" + "a" * 20, "eyJ" + "b" * 20, "c" * 20)),
        "v1." + "CmQK" * 12,
    ],
)
def test_nebius_nvidia_pypi_and_jwt_keys_are_caught(line: str):
    assert secret_patterns.scan_line(line)


@pytest.mark.parametrize(
    "line",
    ["export NEBIUS_API_KEY='...'", "NEBIUS_API_KEY=${NEBIUS_API_KEY}", "api_key_env: NEBIUS_API_KEY", "v1.0 → v2.0"],
)
def test_placeholders_are_not_keys(line: str):
    assert secret_patterns.scan_line(line) == []


def test_key_files_are_forbidden():
    for path in ("a/server.pem", "credentials.json", "x/service-account-1.json", "home/id_rsa", ".pypirc", "k.p12"):
        assert secret_patterns.forbidden_path(path), path
    assert not secret_patterns.forbidden_path("docs/credentials.md")


# ---------------------------------------------------------------- 2-3. Nemotron VL


class Pages:
    """쪽마다 다른 답을 주는 Mock. 지정한 쪽은 원하는 응답으로 바꾼다."""

    def __init__(self, special: dict[int, httpx.Response] | None = None) -> None:
        self.special = special or {}
        self.sent: list[int] = []
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        page = int(body["messages"][1]["content"][0]["text"].split()[1].rstrip(":"))
        self.sent.append(page)
        self.bodies.append(body)
        if page in self.special:
            return self.special[page]
        payload = {"blocks": [{"kind": "text", "text": f"{page}쪽 글", "citation": f"{page}쪽"}]}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            },
        )


@pytest.fixture
def vl(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    with db.session() as s:
        for section, value in (
            ("budget", {"app_limit": 5000}),
            ("providers", {"items": [enabled_provider()]}),
            ("pricing", {"items": [VL_PRICE]}),
        ):
            row = s.get(AppSetting, section)
            assert row is not None
            row.value = value
        project = s.get(budget.Project, "a")
        assert project is not None
        project.budget_limit = 5000
    files = LocalFileStore(tmp_path / "files")
    monkeypatch.setattr(nemotron_vl, "render_pdf_pages", lambda data, pages: [(n, png_bytes()) for n in pages])

    def run(mock: Handler, data: bytes, options: dict[str, Any] = OPTIONS_PDF, kind: str = "pdf"):
        monkeypatch.setattr(vision_parse, "TRANSPORT", httpx.MockTransport(mock))
        with db.session() as s:
            return vision_parse.parse_document(s, "a", kind, data, options, files)

    run.files, run.db = files, db  # type: ignore[attr-defined]
    return run


def scanned(pages: int, monkeypatch: pytest.MonkeyPatch) -> bytes:
    """글자 층이 없는 쪽이 pages개인 문서. 쪽 수만 바꾸고 나머지는 실제 스캔 PDF 파서 결과를 쓴다."""
    real = nemotron_vl.parse_pdf(fx.pdf_scanned())
    real.page_count, real.needs_ocr_pages = pages, list(range(1, pages + 1))
    monkeypatch.setattr(nemotron_vl, "parse_pdf", lambda _: real)
    return fx.pdf_scanned()


def test_vision_request_has_room_for_a_table_and_turns_reasoning_off(vl):
    mock = Pages()
    vl(mock, png_bytes(), OPTIONS_IMAGE, "png")
    body = mock.bodies[0]
    assert body["max_tokens"] == nemotron_vl.MAX_TOKENS >= 2500  # 계획서가 잡은 회당 출력보다 커야 한다
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    vl(mock, png_bytes(90, 60), OPTIONS_IMAGE | {"vision_thinking": True}, "png")
    assert "chat_template_kwargs" not in mock.bodies[1]


def test_truncated_table_is_an_error_and_is_not_saved(vl):
    text = json.dumps(PAGE_PAYLOAD, ensure_ascii=False)
    reply = {"choices": [{"message": {"content": text}, "finish_reason": "length"}], "usage": OK["usage"]}
    mock = Pages({1: httpx.Response(200, json=reply)})
    with pytest.raises(ParseError) as err:
        vl(mock, png_bytes(), OPTIONS_IMAGE, "png")
    assert err.value.code == "VISION_OUTPUT_TRUNCATED" and "잘려" in err.value.message
    vl(Pages(), png_bytes(), OPTIONS_IMAGE, "png")


def test_paid_pages_survive_a_later_failure(vl):
    data = fx.pdf_scanned()  # 만들 때마다 생성 시각이 들어가 파일 지문이 달라지므로 한 번만 만든다
    failing = Pages({2: httpx.Response(400)})
    with pytest.raises(ParseError) as err:
        vl(failing, data)
    assert failing.sent == [1, 2] and "앞서 읽은 1쪽은 저장했어요" in err.value.message
    again = Pages()
    result = vl(again, data)
    assert again.sent == [2]  # 돈을 낸 1쪽은 다시 보내지 않는다
    assert [b.page for b in result.blocks] == [1, 2] and result.needs_ocr_pages == []


def test_twenty_page_scan_becomes_one_document_in_two_runs(vl, monkeypatch: pytest.MonkeyPatch):
    data = scanned(20, monkeypatch)
    first = Pages()
    partial = vl(first, data)
    assert first.sent == list(range(1, 11))
    assert partial.needs_ocr_pages == [] or partial.needs_ocr_pages == list(range(11, 21))
    assert partial.warnings[0]["code"] == "VISION_PAGES_REMAINING"
    second = Pages()
    done = vl(second, data)
    assert second.sent == list(range(11, 21))
    assert [b.page for b in done.blocks] == list(range(1, 21)) and done.needs_ocr_pages == []
    third = Pages()
    vl(third, data, OPTIONS_PDF | {"vision_refresh": True})
    assert third.sent == list(range(1, 11))  # 다시 읽겠다고 고르면 새로 보낸다


def test_preview_shows_cost_and_blockers_without_any_call(vl, monkeypatch: pytest.MonkeyPatch):
    data = scanned(12, monkeypatch)
    monkeypatch.setattr(vision_parse, "TRANSPORT", httpx.MockTransport(lambda _: pytest.fail("호출하면 안 된다")))
    with vl.db.session() as s:
        p = vision_parse.preview(s, vl.files, "a", "pdf", data, {})
        assert p["pages"] == list(range(1, 11)) and p["remaining"] == 2 and p["blocker"] is None
        one = nemotron_vl.MAX_TOKENS / 1000 * VL_PRICE["output_per_1k"]
        assert p["cost_max"] >= 10 * one
        row = s.get(AppSetting, "security")
        row.value = {"external_transfer": "block"}
        s.commit()
        assert vision_parse.preview(s, vl.files, "a", "pdf", data, {})["blocker"]["code"] == "EXTERNAL_BLOCKED"


def test_model_ids_are_checked_against_the_provider_before_the_first_call(client: TestClient, monkeypatch):
    def models(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and str(request.url) == "https://api.tokenfactory.nebius.com/v1/models"
        return httpx.Response(200, json={"data": [{"id": NEBIUS_MODELS[0]}, {"id": "nvidia/Nemotron-3.5-Lightning"}]})

    monkeypatch.setattr(query_svc, "TRANSPORT", httpx.MockTransport(models))
    client.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
    blocked = client.post("/api/v1/providers/nebius:models")
    assert blocked.status_code == 403  # 기본 차단이면 목록도 읽지 않는다
    client.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    data = client.post("/api/v1/providers/nebius:models").json()["data"]
    assert data["expected"] == [
        {"id": NEBIUS_MODELS[0], "found": True, "similar": []},
        {"id": NEBIUS_MODELS[1], "found": False, "similar": ["nvidia/Nemotron-3.5-Lightning"]},
    ]


def test_smoke_runs_through_the_ledger(client: TestClient, monkeypatch):
    monkeypatch.setattr(
        query_svc,
        "TRANSPORT",
        httpx.MockTransport(lambda _: httpx.Response(200, json=OK, headers={"x-request-id": "r"})),
    )
    pid = client.post("/api/v1/projects", json={"name": "S"}).json()["data"]["id"]
    client.patch("/api/v1/settings/budget", json={"app_limit": 5000})
    client.patch(f"/api/v1/projects/{pid}", json={"budget_limit": 5000})
    client.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    client.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
    client.patch("/api/v1/settings/pricing", json={"items": [{**VL_PRICE, "model": NEBIUS_MODELS[1]}]})
    body = {"model": NEBIUS_MODELS[1], "confirm": True, "project_id": pid, "sample": True}
    r = client.post("/api/v1/providers/nebius:test", json=body).json()["data"]
    assert r["ok"] is True and r["sample"] == "ok" and r["request_id"] == "r" and r["reservation_id"]
    assert client.get("/api/v1/usage").json()["data"]["calls"] == 1
    assert client.get("/api/v1/usage/unresolved").json()["data"] == []


# ---------------------------------------------------------------- 내보낸 서버의 접속 범위


def test_exported_server_answers_only_this_pc_or_hosts_the_owner_listed(monkeypatch: pytest.MonkeyPatch):
    from rag_studio.application.exports import TEMPLATE

    spec = importlib.util.spec_from_file_location("exported_server", TEMPLATE / "server.py")  # 패키지에 들어가는 파일
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "exported_server", server)
    spec.loader.exec_module(server)
    c = TestClient(server.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))
    assert c.get("/openapi.json").status_code == 200
    assert c.get("/openapi.json", headers={"Host": "evil.example"}).status_code == 403
    monkeypatch.setenv("RS_EXPORT_ALLOWED_HOSTS", "rag.internal")
    assert c.get("/openapi.json", headers={"Host": "rag.internal:8000"}).status_code == 200
