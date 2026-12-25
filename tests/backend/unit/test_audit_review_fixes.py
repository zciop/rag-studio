"""2026-12-26 독립 검토에서 나온 문제의 회귀 시험. 외부 응답은 모두 httpx.MockTransport다."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import func, select

from rag_studio.app import create_app
from rag_studio.application import budget, jobs, vision_parse
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV
from rag_studio.errors import DomainError
from rag_studio.runtime import cell_evidence, evidence_receipt, question_import
from rag_studio.settings import Settings
from rag_studio.storage.db import BudgetReservation
from rag_studio.storage.models_data import RunRow

from .test_nemotron_vl_adapter import OPTIONS_PDF, PAGE_PAYLOAD, enabled_provider
from .test_nemotron_vl_adapter import PRICE as VL_PRICE

UI = {**OPTIONS_PDF, "pages": None, "vision_thinking": False}  # 화면이 보내는 값


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "data", database_url=migrated_url, static_dir=tmp_path / "no", run_worker=False)
    )


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check_rebinding_is_blocked(port: int, alive: Callable[[], bool]) -> None:
    base = f"http://127.0.0.1:{port}/api/v1/projects"
    for _ in range(600):
        assert alive()
        try:
            assert httpx.get(base, trust_env=False).status_code == 200
            break
        except httpx.TransportError:
            time.sleep(0.1)
    evil = {"Host": f"evil.example:{port}", "X-Forwarded-For": "testclient"}
    assert httpx.get(base, headers=evil, trust_env=False).status_code == 403
    evil["Origin"] = f"http://evil.example:{port}"
    assert httpx.post(base, headers=evil, json={"name": "x"}, trust_env=False).status_code == 403


def test_a_forwarded_header_cannot_pass_the_host_check(tmp_path: Path):
    """사용자가 켜는 명령 그대로 띄워 실제 소켓으로 확인한다."""
    port = free_port()
    command = [sys.executable, "-m", "rag_studio.cli", "--local", "--no-browser", "--port", str(port)]
    env = os.environ | {"RAG_STUDIO_DATA_DIR": str(tmp_path / "data"), "PYTHONUTF8": "1"}
    process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check_rebinding_is_blocked(port, lambda: process.poll() is None)
    finally:
        process.terminate()
        process.wait(20)


def test_a_server_that_trusts_proxy_headers_is_still_safe(app):
    """다른 명령으로 띄워 X-Forwarded-For가 연결 주소를 바꾸는 경우다. 내보낸 서버도 uvicorn 기본값이라 이렇다."""
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", proxy_headers=True))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        check_rebinding_is_blocked(port, thread.is_alive)
    finally:
        server.should_exit = True
        thread.join(20)


def scan(pages: int) -> bytes:
    pdf, out = PdfWriter(), io.BytesIO()
    for _ in range(pages):
        pdf.add_blank_page(200, 200)
    pdf.write(out)
    return out.getvalue()


def test_the_preview_shows_what_the_run_will_really_send(app, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, "test-only")
    monkeypatch.setattr(budget, "SLEEP", lambda _s: None)
    c, sent, fail_from = TestClient(app), [0], [99]

    def answer(_: httpx.Request) -> httpx.Response:
        sent[0] += 1
        if sent[0] >= fail_from[0]:
            return httpx.Response(400, json={})
        body = {"choices": [{"message": {"content": json.dumps(PAGE_PAYLOAD)}, "finish_reason": "stop"}]}
        return httpx.Response(200, json=body | {"usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    monkeypatch.setattr(vision_parse, "TRANSPORT", httpx.MockTransport(answer))
    for section, value in {
        "providers": {"items": [enabled_provider()]},
        "pricing": {"items": [VL_PRICE]},
        "security": {"external_transfer": "ask"},
        "budget": {"app_limit": 100000},
    }.items():
        assert c.patch(f"/api/v1/settings/{section}", json=value).status_code == 200
    pid = c.post("/api/v1/projects", json={"name": "p"}).json()["data"]["id"]
    assert c.patch(f"/api/v1/projects/{pid}", json={"budget_limit": 100000}).status_code == 200
    c.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("s.pdf", scan(4)))])
    jobs.run_pending(app.state.db, app.state.files)
    doc = c.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]["id"]

    def preview(options: dict[str, Any]) -> list[int]:
        r = c.post(f"/api/v1/projects/{pid}/sources/{doc}:vision-preview", json=options)
        assert r.status_code == 200, r.text
        return r.json()["data"]["pages"]

    def run(options: dict[str, Any]) -> int:
        before = sent[0]
        assert c.post(f"/api/v1/projects/{pid}/sources/{doc}:reparse", json=options).status_code == 202
        jobs.run_pending(app.state.db, app.state.files)
        return sent[0] - before

    # API로 한 쪽만 읽은 뒤: 이어받는 설정으로 보면 보낼 쪽이 없고, 화면의 설정으로 보면 세 쪽이다.
    assert run({**OPTIONS_PDF, "pages": [1]}) == 1
    assert preview({}) == [] and preview(UI) == [2, 3, 4]
    assert run(UI) == 3
    # API로 추론을 켜고 실패한 뒤: 미리보기가 '무료'라고 하면 실제로도 부르지 않는다.
    fail_from[0] = sent[0] + 2
    run({**OPTIONS_PDF, "vision_thinking": True})
    fail_from[0] = 10**6
    assert preview({}) == [2, 3, 4]  # 이어받으면 유료다. 전에는 무료라고 했다
    assert preview(UI) == [] and run({**UI, "confirm_cost": False}) == 0


def test_blank_answerable_means_the_default_not_an_error():
    rows = question_import.convert("question,answerable,reference_answer\n연차는?,,15일\n환불은?,false,\n", "csv")
    assert [r["answerable"] for r in rows] == [True, False]
    for value, wanted in ((None, True), ("", True), ("참", True), (1.0, True), ("거짓", False), ("0.0", False)):
        text = json.dumps([{"question": "q", "answerable": value, "reference_answer": "a" if wanted else None}])
        assert question_import.convert(text, "json")[0]["answerable"] is wanted
    with pytest.raises(DomainError, match="2번째 질문"):
        question_import.convert("question,answerable\n연차는?,true\n환불은?,아마도\n", "csv")


def test_old_indexes_keep_formula_results_withheld_until_the_file_is_read_again():
    """v6.1 색인의 메타에는 수식이 없어 저장된 값이 맞는지 다시 계산할 수 없다. 맞다고 보고 답하지 않는다."""
    old = {
        "address": "B4",
        "type": "f",
        "needs_human_review": True,
        "usable_as_evidence": False,
        "reason": "unverified",
        "part": "B4 (매출): 999 (저장된 수식 결과)",
    }
    assert "999" not in cell_evidence.sanitize_text(f"A4 (구분): 합계 | {old['part']}", [old])
    assert not hasattr(cell_evidence, "current_contract")


@pytest.mark.parametrize(
    ("answer", "source", "missing"),
    [
        ("시행일은 2026년 1월 5일이에요 [1]", "시행일 2026-01-05", []),
        ("할인율은 50%예요 [1]", "할인율 0.5", []),
        ("할인율은 0.5예요 [1]", "할인율 50%", []),
        ("할인율은 50%예요 [1]", "할인율 0.05", ["50"]),
        ("금액은 50원이에요 [1]", "금액 0.5원", ["50"]),
        ("시행일은 2026년 1월 6일이에요 [1]", "시행일 2026-01-05", ["6"]),
    ],
)
def test_same_number_written_another_way_is_not_missing(answer: str, source: str, missing: list[str]):
    out = evidence_receipt.verify_quotes(
        answer, [{"id": "c", "chunk_id": "x", "evidence_no": 1}], {"x": source}, generated=True
    )
    assert (out["quote_state"] == "numbers_missing") == bool(missing)
    assert evidence_receipt._missing_numbers(re.sub(r"\[\d+\]", "", answer), source) == missing


def test_ledger_times_carry_their_time_zone(app):
    c = TestClient(app)
    pid = c.post("/api/v1/projects", json={"name": "p"}).json()["data"]["id"]
    with app.state.db.session() as s:
        s.add(
            BudgetReservation(
                id="r1",
                project_id=pid,
                provider="nebius",
                model="m",
                input_per_1k=1,
                output_per_1k=1,
                estimate=1,
                state="unknown",
            )
        )
        s.commit()
    row = c.get("/api/v1/usage/unresolved").json()["data"]
    stamps = re.findall(r'"created_at": "([^"]+)"', json.dumps(row))
    assert stamps and all(x.endswith(("+00:00", "Z")) for x in stamps)


def test_an_unconfirmed_paid_compare_leaves_no_run(app, monkeypatch: pytest.MonkeyPatch):
    from rag_studio.api import query as query_api

    pid = TestClient(app).post("/api/v1/projects", json={"name": "p"}).json()["data"]["id"]
    calls = {"n": 0}

    def run_query(s: Any, _fs: Any, project: str, question: str, **kw: Any) -> dict[str, Any]:
        calls["n"] += 1
        if kw["version_id"] == "paid":
            raise DomainError("COST_CONFIRM_REQUIRED", "ask", status_code=409, details={"estimate": 5, "remaining": 9})
        s.add(
            RunRow(
                id="run1",
                project_id=project,
                group_id=kw["group_id"],
                kind="query",
                target="v",
                config_hash="h",
                status="succeeded",
                question=question,
                payload={},
            )
        )
        s.flush()
        return {"snapshot_id": "s"}

    monkeypatch.setattr(query_api.svc, "run_query", run_query)
    r = TestClient(app).post(
        f"/api/v1/projects/{pid}/query:compare", json={"question": "q", "version_ids": ["free", "paid"]}
    )
    assert r.status_code == 409 and calls["n"] == 2
    with app.state.db.session() as s:
        assert s.scalar(select(func.count()).select_from(RunRow)) == 0
