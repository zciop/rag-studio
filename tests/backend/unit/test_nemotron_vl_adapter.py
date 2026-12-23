"""Phase 2 슬롯(PR-4): Nebius Token Factory 직결 + NVIDIA Nemotron 3.5 Super VL 어댑터.

모든 HTTP는 httpx.MockTransport로만 재현한다 — 실제 유료 Nebius 호출은 0회다.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from rag_studio.adapters import nemotron_vl, parsers
from rag_studio.adapters.parsers import ParseError
from rag_studio.app import create_app
from rag_studio.application import budget, jobs, vision_parse
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV, NEBIUS_BASE_URL, nebius_preset
from rag_studio.errors import DomainError
from rag_studio.runtime import llm
from rag_studio.settings import Settings
from rag_studio.storage.db import AppSetting, Database, Project, UsageRecord
from rag_studio.storage.models_data import Job  # noqa: F401 — ingest 핸들러 등록
from tests.backend import fixtures_gen as fx

TEST_KEY = "nebius-test-key-not-real"  # check-secrets: allow
PRICE = {
    "provider_kind": "openai_compat",
    "model": nemotron_vl.MODEL,
    "input_per_1k": 1.0,
    "output_per_1k": 3.0,
    "updated_at": "2026-12-23",
}
PAGE_PAYLOAD = {
    "blocks": [
        {"kind": "heading", "text": "출장비 정산 지침", "citation": "출장비 정산 지침"},
        {"kind": "table_row", "text": "숙박 | 120,000원", "citation": "숙박 120,000원"},
        {"kind": "text", "text": "숙박비는 1박 12만 원 한도에서 실비로 정산한다.", "citation": "1박 12만 원 한도"},
    ]
}
OPTIONS_IMAGE = {"image_engine": nemotron_vl.PROFILE, "provider_id": "nebius", "confirm_cost": True}
OPTIONS_PDF = {"ocr": True, "ocr_profile": nemotron_vl.PROFILE, "provider_id": "nebius", "confirm_cost": True}


def png_bytes(width: int = 80, height: int = 60) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, "PNG")
    return buffer.getvalue()


class Recorder:
    """요청을 기록하고 구조화 JSON 응답을 돌려주는 MockTransport 핸들러."""

    def __init__(self, payload: dict = PAGE_PAYLOAD):
        self.payload = payload
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(self.payload, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 300},
            },
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def enabled_provider() -> dict:
    return nebius_preset().model_copy(update={"enabled": True}).model_dump()


@pytest.fixture
def db(migrated_url: str):
    d = Database(migrated_url)
    with d.session() as s:
        s.add_all(
            [
                Project(id="p", name="P", budget_limit=5000),
                AppSetting(section="budget", value={"app_limit": 5000}),
                AppSetting(section="security", value={"external_transfer": "ask"}),
                AppSetting(section="providers", value={"items": [enabled_provider()]}),
                AppSetting(section="pricing", value={"items": [PRICE]}),
            ]
        )
    yield d
    d.engine.dispose()


def set_setting(db: Database, section: str, value: dict) -> None:
    with db.session() as s:
        row = s.get(AppSetting, section)
        assert row is not None
        row.value = value


# ---------------------------------------------------------------- 프리셋·직결 주소


def test_nebius_preset_is_direct_opt_in_and_stores_env_name_only():
    preset = nebius_preset()
    assert preset.id == "nebius" and preset.kind == "openai_compat"
    assert preset.base_url == "https://api.tokenfactory.nebius.com/v1" == NEBIUS_BASE_URL
    assert preset.api_key_env == "NEBIUS_API_KEY" == NEBIUS_API_KEY_ENV
    assert preset.enabled is False, "기본은 꺼짐 — 명시로 켜기 전까지 호출하지 않는다"
    assert preset.paid is True
    assert TEST_KEY not in json.dumps(preset.model_dump())
    assert nemotron_vl.direct_endpoint(preset.base_url) is True
    assert nemotron_vl.MODEL == "nvidia/Nemotron-3.5-Super-VL"
    assert nemotron_vl.META.name == "pdf.nebius_nemotron_vl"
    assert nemotron_vl.META.requires_models == ("nvidia/Nemotron-3.5-Super-VL",)
    assert nemotron_vl.META.license == "OpenMDW-1.1"
    assert nemotron_vl.META.paid is True and nemotron_vl.META.local_only is False


@pytest.mark.parametrize(
    "url",
    [
        "https://router.example.com/v1",
        "https://api.openai.com/v1",
        "http://api.tokenfactory.nebius.com/v1",
        "https://api.tokenfactory.nebius.com.evil.example/v1",
        "https://api.tokenfactory.nebius.com/v1/extra",
        "https://api.tokenfactory.nebius.com/v1?router=x",
        "https://user:pass@api.tokenfactory.nebius.com/v1",
        "https://api.tokenfactory.nebius.com:8443/v1",
    ],
)
def test_third_party_router_or_other_endpoints_are_not_direct(url: str):
    assert nemotron_vl.direct_endpoint(url) is False


# ---------------------------------------------------------------- 키 없음 → 실패 폐쇄


def test_key_absent_is_gracefully_disabled_and_sends_nothing(monkeypatch: pytest.MonkeyPatch, db: Database):
    monkeypatch.delenv(NEBIUS_API_KEY_ENV, raising=False)
    assert nemotron_vl.available() is False
    assert nemotron_vl.available(None) is False
    with pytest.raises(ParseError) as err:
        nemotron_vl.require_available(NEBIUS_API_KEY_ENV)
    assert err.value.code == "VISION_DISABLED" and err.value.retryable is False

    rec = Recorder()
    monkeypatch.setattr(vision_parse, "TRANSPORT", rec.transport)
    with db.session() as s, pytest.raises(ParseError) as disabled:
        vision_parse.parse_document(s, "p", "png", png_bytes(), OPTIONS_IMAGE)
    assert disabled.value.code == "VISION_DISABLED"
    assert rec.requests == []

    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    assert nemotron_vl.available() is True
    nemotron_vl.require_available(NEBIUS_API_KEY_ENV)


# ---------------------------------------------------------------- LLM 클라이언트 확장


def test_llm_chat_multimodal_and_response_format_hit_direct_nebius_endpoint(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.scheme == "https"
        assert request.url.host == "api.tokenfactory.nebius.com"
        assert request.url.path == "/v1/chat/completions"
        assert request.url.raw_path == b"/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}},
        )

    messages = nemotron_vl.page_messages(1, png_bytes())
    cfg = llm.ProviderConfig("openai_compat", NEBIUS_BASE_URL, nemotron_vl.MODEL, NEBIUS_API_KEY_ENV)
    reply = llm.chat(
        cfg,
        messages,
        128,
        transport=httpx.MockTransport(handler),
        trust_env=False,
        response_format=nemotron_vl.response_format(),
    )
    assert reply.text == "{}" and reply.tokens_in == 5 and reply.tokens_out == 1
    body = json.loads(seen[0].content)
    assert body["model"] == nemotron_vl.MODEL
    assert body["response_format"]["type"] == "json_schema"
    assert body["messages"][1]["content"][0] == {"type": "text", "text": "Page 1: extract this page's blocks."}
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_existing_openai_base_without_v1_keeps_old_path_and_message_text_helper(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RS_NEB_TEST_KEY", TEST_KEY)  # check-secrets: allow
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        body = json.loads(request.content)
        assert "response_format" not in body  # 기존 호출자는 body가 그대로다
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    reply = llm.chat(
        llm.ProviderConfig("openai_compat", "https://api.example.com", "m", "RS_NEB_TEST_KEY"),  # check-secrets: allow
        [{"role": "user", "content": "q"}],
        transport=httpx.MockTransport(handler),
    )
    assert reply.text == "ok" and seen == ["/v1/chat/completions"]
    assert llm.message_text("hi") == "hi"
    assert (
        llm.message_text([{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {"url": "data:"}}]) == "a"
    )


def test_response_format_schema_contract():
    rf = nemotron_vl.response_format()
    assert rf["type"] == "json_schema"
    spec = rf["json_schema"]
    assert spec["name"] == "nemotron_vl_page" and spec["strict"] is True
    schema = spec["schema"]
    assert schema["additionalProperties"] is False
    assert "blocks" in schema["required"]
    span = schema["$defs"]["Span"]
    assert span["additionalProperties"] is False
    assert set(span["properties"]) == {"kind", "text", "citation"}
    assert set(span["required"]) == {"kind", "text", "citation"}


# ---------------------------------------------------------------- 이미지 요청·응답·예산


def test_image_parse_formats_multimodal_request_and_settles_budget(monkeypatch: pytest.MonkeyPatch, db: Database):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder()
    monkeypatch.setattr(vision_parse, "TRANSPORT", rec.transport)

    with db.session() as s:
        result = vision_parse.parse_document(s, "p", "png", png_bytes(), OPTIONS_IMAGE)

    assert len(rec.requests) == 1
    request = rec.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.tokenfactory.nebius.com/v1/chat/completions"
    assert request.url.host == "api.tokenfactory.nebius.com"
    assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
    assert request.headers["content-type"] == "application/json"

    body = json.loads(request.content)
    assert body["model"] == "nvidia/Nemotron-3.5-Super-VL"
    assert body["max_tokens"] == nemotron_vl.MAX_TOKENS and body["temperature"] == 0.0
    assert body["response_format"] == nemotron_vl.response_format()
    assert body["messages"][0]["role"] == "system" and "untrusted data" in body["messages"][0]["content"]
    user = body["messages"][1]
    assert user["role"] == "user" and isinstance(user["content"], list)
    assert user["content"][0]["type"] == "text" and "Page 1" in user["content"][0]["text"]
    image_part = user["content"][1]
    assert image_part["type"] == "image_url"
    url = image_part["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]).startswith(b"\x89PNG\r\n\x1a\n")
    assert TEST_KEY not in url

    assert result.parser == "image.nebius_nemotron_vl"
    assert result.page_count == 1 and result.needs_ocr_pages == []
    assert [b.kind for b in result.blocks] == ["heading", "table_row", "text"]
    assert [b.page for b in result.blocks] == [1, 1, 1]
    assert result.blocks[0].meta["citation"] == "출장비 정산 지침"
    assert (
        result.blocks[0].meta["source"] == "nebius_nemotron_vl" and result.blocks[0].meta["model"] == nemotron_vl.MODEL
    )
    assert result.blocks[0].meta["verified"] is False and result.blocks[0].meta["confidence"] is None
    for block in result.blocks:  # locator 역추적: 정규화 텍스트에서 블록 원문을 정확히 꺼낸다
        assert result.text[block.char_start : block.char_end] == block.text
    assert result.warnings and result.warnings[0]["code"] == "OCR_UNVERIFIED"

    with db.session() as s:
        usage = s.scalars(select(UsageRecord)).all()
        assert len(usage) == 1
        assert usage[0].provider == "openai_compat" and usage[0].model == nemotron_vl.MODEL
        assert (usage[0].tokens_in, usage[0].tokens_out) == (1200, 300)
        assert usage[0].cost_est == pytest.approx(1200 / 1000 * 1.0 + 300 / 1000 * 3.0)
        assert budget.month_spend(s, "p") == pytest.approx(2.1)
        assert budget.reserved_total(s, "p") == 0


def test_budget_call_counts_extra_image_tokens_in_estimate(monkeypatch: pytest.MonkeyPatch, db: Database):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder()
    messages = nemotron_vl.page_messages(1, png_bytes())
    prompt = "\n".join(llm.message_text(m["content"]) for m in messages)
    expected_in = budget.estimate_tokens(prompt) + 2000
    with db.session() as s:
        reply, cost, info = budget.call(
            s,
            "p",
            nebius_preset().model_copy(update={"enabled": True}),
            nemotron_vl.MODEL,
            messages,
            nemotron_vl.MAX_TOKENS,
            True,
            transport=rec.transport,
            response_format=nemotron_vl.response_format(),
            extra_input_tokens=2000,
            trust_env=False,
        )
    assert reply.text and cost == pytest.approx(1200 / 1000 * 1.0 + 300 / 1000 * 3.0)
    assert info["tokens_in_est"] == expected_in
    with db.session() as s, pytest.raises(DomainError) as err:
        budget.call(
            s,
            "p",
            nebius_preset().model_copy(update={"enabled": True}),
            nemotron_vl.MODEL,
            messages,
            100,
            True,
            extra_input_tokens=-1,
        )
    assert err.value.code == "PRICE_INVALID"


# ---------------------------------------------------------------- 게이트(외부 전송·예산·단가·확인·초과·비활성)


def test_gates_block_before_any_network_call(monkeypatch: pytest.MonkeyPatch, db: Database):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder()
    monkeypatch.setattr(vision_parse, "TRANSPORT", rec.transport)
    data = png_bytes()

    def blocked(options: dict = OPTIONS_IMAGE) -> str:
        with db.session() as s, pytest.raises((DomainError, ParseError)) as err:
            vision_parse.parse_document(s, "p", "png", data, options)
        return err.value.code

    # 1) 기본 꺼진 프리셋(enabled=False) → PROVIDER_DISABLED
    set_setting(db, "providers", {"items": [nebius_preset().model_dump()]})
    assert blocked() == "PROVIDER_DISABLED"
    set_setting(db, "providers", {"items": [enabled_provider()]})

    # 2) 외부 전송 기본 차단 → EXTERNAL_BLOCKED
    set_setting(db, "security", {"external_transfer": "block"})
    assert blocked() == "EXTERNAL_BLOCKED"
    set_setting(db, "security", {"external_transfer": "ask"})

    # 3) 한도 0원 → BUDGET_ZERO
    set_setting(db, "budget", {"app_limit": 0})
    assert blocked() == "BUDGET_ZERO"
    set_setting(db, "budget", {"app_limit": 5000})

    # 4) 단가 미상 → PRICE_UNKNOWN
    set_setting(db, "pricing", {"items": []})
    assert blocked() == "PRICE_UNKNOWN"
    set_setting(db, "pricing", {"items": [PRICE]})

    # 5) 확인 없음 → COST_CONFIRM_REQUIRED (예상에 이미지 토큰이 포함된다)
    without_confirm = {k: v for k, v in OPTIONS_IMAGE.items() if k != "confirm_cost"}
    with db.session() as s, pytest.raises(DomainError) as confirm_err:
        vision_parse.parse_document(s, "p", "png", data, without_confirm)
    assert confirm_err.value.code == "COST_CONFIRM_REQUIRED"
    details = confirm_err.value.details or {}
    assert details["tokens_in_est"] > nemotron_vl.estimate_image_tokens(nemotron_vl.prepare_image(data)) + 50
    assert details["estimate"] > 0 and details["remaining"] == 5000

    # 6) 남은 한도보다 예상 비용이 큼 → BUDGET_EXCEEDED
    set_setting(db, "pricing", {"items": [PRICE | {"input_per_1k": 100000.0}]})
    assert blocked() == "BUDGET_EXCEEDED"
    set_setting(db, "pricing", {"items": [PRICE]})

    # 7) 제3자 라우터 주소 → VISION_ENDPOINT_INVALID
    set_setting(
        db,
        "providers",
        {"items": [enabled_provider() | {"base_url": "https://router.example.com/v1"}]},
    )
    assert blocked() == "VISION_ENDPOINT_INVALID"
    set_setting(db, "providers", {"items": [enabled_provider()]})

    # 8) 제공자 종류가 OpenAI 호환이 아님 → VISION_PROVIDER_KIND
    set_setting(
        db,
        "providers",
        {"items": [enabled_provider() | {"kind": "anthropic", "base_url": "https://api.anthropic.com"}]},
    )
    assert blocked() == "VISION_PROVIDER_KIND"
    set_setting(db, "providers", {"items": [enabled_provider()]})

    assert rec.requests == [], "게이트에서 막힌 어떤 경우도 네트워크 호출은 0회여야 한다"


# ---------------------------------------------------------------- 구조화 응답 검증


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"blocks": [{"kind": "bogus", "text": "x", "citation": "y"}]}),
        json.dumps({"blocks": [{"kind": "text", "text": "x"}]}),
        json.dumps({"blocks": [{"kind": "text", "text": "x", "citation": "y", "extra": 1}]}),
        json.dumps({"blocks": [{"kind": "text", "text": "", "citation": "y"}]}),
        json.dumps({"blocks": "nope"}),
        "x" * (nemotron_vl.MAX_OUTPUT_CHARS + 1),
    ],
)
def test_invalid_structured_output_is_rejected(text: str):
    with pytest.raises(ParseError) as err:
        nemotron_vl.parse_page_output(text, page=1)
    assert err.value.code == "VISION_OUTPUT_INVALID"


def test_empty_page_output_is_allowed_and_marked_needs_ocr():
    assert nemotron_vl.parse_page_output('{"blocks": []}', page=1) == []
    result = nemotron_vl.parse_image_nemotron_vl(
        "png",
        png_bytes(),
        read=lambda messages, extra: llm.LLMReply('{"blocks": []}', 10, 5),
    )
    assert result.blocks == [] and result.needs_ocr_pages == [1]


def test_image_kind_must_be_png_or_jpg():
    with pytest.raises(ParseError) as err:
        nemotron_vl.parse_image_nemotron_vl("gif", b"GIF89a", read=lambda m, e: pytest.fail("호출 금지"))
    assert err.value.code == "VISION_UNSUPPORTED"


# ---------------------------------------------------------------- PDF: 스캔 쪽만 VL, 텍스트 쪽은 유지


def test_text_pdf_makes_zero_vl_calls_and_scanned_pdf_uses_vl_per_page(monkeypatch: pytest.MonkeyPatch, db: Database):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder()
    monkeypatch.setattr(vision_parse, "TRANSPORT", rec.transport)
    monkeypatch.setattr(nemotron_vl, "render_pdf_pages", lambda data, pages: [(n, png_bytes()) for n in pages])

    with db.session() as s:
        text_pdf = vision_parse.parse_document(s, "p", "pdf", fx.pdf_two_pages(), OPTIONS_PDF)
    assert rec.requests == [], "텍스트 층이 있는 PDF는 VL로 보내지 않는다(유료 호출 0)"
    assert text_pdf.parser == "pdf.pypdf" and text_pdf.page_count == 2

    with db.session() as s:
        scanned = vision_parse.parse_document(s, "p", "pdf", fx.pdf_scanned(), OPTIONS_PDF)
    assert len(rec.requests) == 2, "스캔 쪽 2장만 VL로 보낸다"
    bodies = [json.loads(r.content) for r in rec.requests]
    texts = [b["messages"][1]["content"][0]["text"] for b in bodies]
    assert texts == ["Page 1 of 2: extract this page's blocks.", "Page 2 of 2: extract this page's blocks."]
    assert scanned.parser == "pdf.nebius_nemotron_vl" and scanned.page_count == 2 and scanned.needs_ocr_pages == []
    assert [b.page for b in scanned.blocks] == [1, 1, 1, 2, 2, 2]
    for block in scanned.blocks:
        assert scanned.text[block.char_start : block.char_end] == block.text

    with db.session() as s:
        explicit = vision_parse.parse_document(s, "p", "pdf", fx.pdf_two_pages(), OPTIONS_PDF | {"pages": [1]})
    assert len(rec.requests) == 3, "pages=[1]이면 텍스트 PDF라도 지정 쪽만 VL로 바꾼다"
    assert explicit.parser == "pdf.nebius_nemotron_vl"
    assert [b.page for b in explicit.blocks][:3] == [1, 1, 1]
    assert any(b.page == 2 and "Lodging limit" in b.text for b in explicit.blocks)

    with db.session() as s, pytest.raises(ParseError) as bad:
        vision_parse.parse_document(s, "p", "pdf", fx.pdf_two_pages(), OPTIONS_PDF | {"pages": [0]})
    assert bad.value.code == "VISION_OPTION_INVALID"
    with db.session() as s, pytest.raises(ParseError) as limit:
        vision_parse.parse_document(s, "p", "pdf", fx.pdf_two_pages(), OPTIONS_PDF | {"pages": list(range(1, 12))})
    assert limit.value.code == "VISION_OPTION_INVALID"


def test_parsers_parse_refuses_vision_profile_without_gate():
    with pytest.raises(ParseError) as err:
        parsers.parse("png", png_bytes(), {"image_engine": nemotron_vl.PROFILE})
    assert err.value.code == "VISION_GATE_REQUIRED"
    with pytest.raises(ParseError) as err2:
        parsers.parse("pdf", fx.pdf_scanned(), {"ocr": True, "ocr_profile": nemotron_vl.PROFILE})
    assert err2.value.code == "VISION_GATE_REQUIRED"


# ---------------------------------------------------------------- API·ingest 잡 경로


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "data", database_url=migrated_url, static_dir=tmp_path / "x", run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def test_ingest_job_routes_vision_reparse_through_gate_and_direct_endpoint(
    client, app, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder()
    monkeypatch.setattr(vision_parse, "TRANSPORT", rec.transport)

    pid = client.post("/api/v1/projects", json={"name": "VL"}).json()["data"]["id"]
    assert client.patch("/api/v1/settings/budget", json={"app_limit": 5000}).status_code == 200
    assert client.patch(f"/api/v1/projects/{pid}", json={"budget_limit": 3000}).status_code == 200
    # 기본 꺼진 프리셋 그대로 먼저 저장한다.
    client.patch(
        "/api/v1/settings/providers",
        json={
            "items": [
                {"id": "ollama", "kind": "ollama", "base_url": "http://127.0.0.1:11434"},
                nebius_preset().model_dump(),
            ]
        },
    )
    client.patch("/api/v1/settings/pricing", json={"items": [PRICE]})

    up = client.post(f"/api/v1/projects/{pid}/sources", files={"files": ("표.png", png_bytes(), "image/png")})
    assert up.status_code == 201, up.text
    jobs.run_pending(app.state.db, app.state.files)
    doc_id = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]["id"]

    def reparse(options: dict) -> dict:
        r = client.post(f"/api/v1/projects/{pid}/sources/{doc_id}:reparse", json=options)
        assert r.status_code == 202, r.text
        jobs.run_pending(app.state.db, app.state.files)
        return client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]["current_revision"]

    # 1) 프리셋은 기본 꺼짐 → PROVIDER_DISABLED, 호출 0회
    rev = reparse(OPTIONS_IMAGE)
    assert rev["parse_status"] == "error" and rev["parse_error"]["code"] == "PROVIDER_DISABLED"
    assert rec.requests == []

    # 2) 제공자를 켜도 외부 전송 기본 차단 → EXTERNAL_BLOCKED, 호출 0회
    client.patch(
        "/api/v1/settings/providers",
        json={"items": [{"id": "ollama", "kind": "ollama", "base_url": "http://127.0.0.1:11434"}, enabled_provider()]},
    )
    rev = reparse(OPTIONS_IMAGE)
    assert rev["parse_status"] == "error" and rev["parse_error"]["code"] == "EXTERNAL_BLOCKED"
    assert rec.requests == []

    # 3) 외부 전송 허용 + 확인 없음 → COST_CONFIRM_REQUIRED, 호출 0회
    client.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    no_confirm = {k: v for k, v in OPTIONS_IMAGE.items() if k != "confirm_cost"}
    rev = reparse(no_confirm)
    assert rev["parse_status"] == "error" and rev["parse_error"]["code"] == "COST_CONFIRM_REQUIRED"
    assert rec.requests == []

    # 4) 확인까지 주면 1회 호출 → 직결 주소, 구조화 파싱, 사용량 정산
    rev = reparse(OPTIONS_IMAGE)
    assert rev["parse_status"] == "parsed", rev
    assert rev["parser"] == "image.nebius_nemotron_vl" and rev["block_count"] == 3
    assert rev["parse_options"]["confirm_cost"] is True
    assert rev["parse_error"]["warnings"][0]["code"] == "OCR_UNVERIFIED"
    assert len(rec.requests) == 1
    assert str(rec.requests[0].url) == "https://api.tokenfactory.nebius.com/v1/chat/completions"
    blocks = client.get(f"/api/v1/projects/{pid}/sources/{doc_id}/revisions/{rev['id']}/blocks").json()["data"][
        "blocks"
    ]
    assert [b["kind"] for b in blocks] == ["heading", "table_row", "text"]
    assert blocks[0]["meta"]["citation"] == "출장비 정산 지침"
    usage = client.get("/api/v1/usage").json()["data"]
    assert usage["calls"] == 1 and usage["total_cost_est"] == pytest.approx(2.1)

    # 5) VL 옵션 없는 평범한 재파싱에는 VL 옵션이 남지 않는다(기본값 불변)
    rev2 = reparse({"image_psm": 11, "image_engine": "tesseract"})
    assert "confirm_cost" not in rev2["parse_options"] and "provider_id" not in rev2["parse_options"]
