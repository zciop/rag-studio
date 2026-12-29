"""v2 실행기: 같은 조건일 때만 견주고, 재사용 비용을 나누고, 승인 없이는 소켓을 하나도 열지 않는다."""

from __future__ import annotations

import copy
import json
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import studio_vl_experiment as x  # pyright: ignore[reportMissingImports]
import studio_vl_manifest as m  # pyright: ignore[reportMissingImports]

from rag_studio.adapters import nemotron_vl
from rag_studio.application import region_recovery
from rag_studio.domain import run_mode
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV
from rag_studio.storage.db import AppSetting, BudgetReservation, Database, Project
from rag_studio.storage.migrate import upgrade

from .test_nemotron_vl_adapter import PRICE, enabled_provider

LIVE_ENV = {NEBIUS_API_KEY_ENV: "test-only", run_mode.ENV: "LIVE"}


@pytest.fixture(scope="module")
def rehearsal() -> dict[str, Any]:
    book = m.rehearsal_book({"text": 1, "ruled": 1, "scan": 1, "image": 1})
    with x.offline() as tried:
        out = x.experiment(book, x.Reads(x.mock_reader(0.3)), m.load())
    assert tried == []
    return out


# ---------------------------------------------------------------- 비교와 집계


def test_every_arm_uses_the_same_questions_and_f_stays_unmeasured(rehearsal) -> None:
    arms = rehearsal["arms"]
    assert rehearsal["mode"] == "MOCK" and not rehearsal["registered_result"]
    assert len({json.dumps(arms[a]["identity"], sort_keys=True) for a in x.RUN_ARMS}) == 1
    assert all(arms[a]["counts"]["total"] == 12 and arms[a]["counts"]["unanswerable"] == 4 for a in x.RUN_ARMS)
    assert arms["F"] == {"status": "NOT_MEASURED", "reason": "NO_HUMAN_REVIEW"}
    human = next(c for c in rehearsal["contrasts"] if c["id"] == "human")
    assert not human["comparable"] and human["verdict"] == "NOT_MEASURED"
    assert {t["verdict"] for t in rehearsal["targets"]} == {"NOT_JUDGED"}


def test_reused_answers_are_not_billed_twice(rehearsal) -> None:
    arms, cost = rehearsal["arms"], rehearsal["cost"]
    assert [arms[a]["model_calls"] for a in x.RUN_ARMS] == [0, 4, 2, 2, 4]
    assert [arms[a]["fresh_calls"] for a in x.RUN_ARMS] == [0, 4, 2, 0, 0]
    assert arms["D"]["simulated_cost_usd"] == arms["C"]["simulated_cost_usd"] > 0
    assert arms["D"]["simulated_fresh_cost_usd"] == 0
    assert cost["simulated_usd_with_reuse"] < cost["simulated_usd_each_arm_alone"]
    assert cost["actual_usd"] == 0 and cost["external_calls"] == 0
    # MOCK에는 모델 응답 시간이 없다. 0ms라고 적지 않는다
    assert arms["B"]["model_ms"] == {"p50": None, "p95": None} and arms["B"]["tokens_estimated"]


def test_the_check_is_the_only_difference_between_b_and_e() -> None:
    d = m.rehearsal_book({"ruled": 1})[0]
    reads = x.Reads(x.mock_reader(0.5))
    texts = [[b.text for b in x.read_pages(d, reads).blocks] for _ in range(2)]
    texts.append([b.text for b in x.compare.trusted(x.read_pages(d, reads)).blocks])
    assert texts[0] == texts[1] == texts[2] and len(reads.kept) == 1


def row(doc: str, q: int, state: str) -> dict[str, Any]:
    return {"doc": doc, "q": q, "state": state, "answerable": state not in ("unsupported", "right_hold")}


def arm(rows: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    made = {"status": "MEASURED", "mode": "MOCK", "identity": {"documents": "d"}, "reader": "r", **x.measures(rows)}
    return {**made, "simulated_cost_usd": 0.0, "rows": rows, **more}


def test_new_wrong_answers_and_over_abstention_are_counted_apart() -> None:
    before = [row("a", 0, "wrong"), row("a", 1, "correct"), row("b", 0, "correct"), row("b", 1, "right_hold")]
    after = [row("a", 0, "correct"), row("a", 1, "wrong"), row("b", 0, "abstained"), row("b", 1, "unsupported")]
    c = x.contrast(arm(before), arm(after))
    assert (c["new_wrong"], c["wrong_removed"], c["lost_correct"], c["new_unsupported"]) == (1, 1, 2, 1)
    assert c["wrong_per_question"]["change"] == 0 and c["over_abstention"]["change"] == pytest.approx(0.3333)
    assert c["verdict"] == "NO_DIFFERENCE_SHOWN" and not c["adoptable"]["ok"]


def test_fewer_wrong_answers_bought_with_abstention_are_not_adopted() -> None:
    before = [row(f"d{i}", 0, "wrong" if i % 2 else "correct") for i in range(20)]
    after = [row(f"d{i}", 0, "abstained") for i in range(20)]
    c = x.contrast(arm(before), arm(after))
    assert c["verdict"] == "FEWER_WRONG" and c["lost_correct"] == 10
    assert {r["code"] for r in c["adoptable"]["reasons"]} == {"LESS_ACCURATE", "MORE_ABSTAINED"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"identity": {"documents": "other"}}, "documents"),
        ({"reader": "another"}, "reader"),
        ({"rows": [row("a", 0, "correct"), row("a", 9, "wrong")]}, "question_set"),
    ],
)
def test_different_conditions_get_no_verdict(change: dict[str, Any], reason: str) -> None:
    rows = [row("a", 0, "correct"), row("a", 1, "wrong")]
    c = x.contrast(arm(rows), arm(rows) | change)
    assert c == {"comparable": False, "reasons": [reason], "verdict": "NOT_COMPARABLE"}


def test_a_zero_denominator_is_na_and_one_document_has_no_interval() -> None:
    only_unanswerable = x.measures([row("a", 0, "right_hold")])
    assert only_unanswerable["accuracy"] is None and only_unanswerable["wrong_among_answered"] is None
    assert only_unanswerable["unsupported_answers"] == 0.0  # 재서 0인 것은 0이다
    assert only_unanswerable["wrong_per_question_ci95"] is None
    assert x.measures([])["wrong_per_question"] is None


def test_the_interval_resamples_documents_not_questions() -> None:
    clustered = [row(f"d{i}", q, "wrong" if i < 2 else "correct") for i in range(4) for q in range(50)]
    spread = [row(f"d{i}", q, "wrong" if q % 2 else "correct") for i in range(4) for q in range(50)]
    wide, narrow = (x.measures(r)["wrong_per_question_ci95"] for r in (clustered, spread))
    assert wide[1] - wide[0] > 0.5 and narrow == [0.5, 0.5]


def test_an_unusable_reply_stays_in_the_call_count_and_is_not_resent() -> None:
    d = m.rehearsal_book({"scan": 1})[0]

    class Broken:
        name, mode, config, model, calls = "broken", "MOCK", "c", "m", 0

        def read(self, region: Any) -> Any:
            Broken.calls += 1
            return x.RegionReply("not json", 10, 5)

    reads = x.Reads(lambda _d: Broken())
    for _ in range(2):
        reads.begin()
        x.read_regions(d, reads)
    assert Broken.calls == 1
    assert reads.bill("MOCK")["failed_reads"] == 1 and reads.bill("MOCK")["model_calls"] == 1


def test_calls_stop_before_the_approved_limit() -> None:
    book = m.rehearsal_book({"scan": 3})
    reads = x.Reads(x.mock_reader(0.0), cap_usd=0.01)
    with pytest.raises(x.BudgetStop):
        for d in book:
            x.read_regions(d, reads)
    assert 0 < reads.spent <= 0.01 and len(reads.kept) < 3


# ---------------------------------------------------------------- 전송 차단


def test_the_guard_blocks_outside_and_allows_this_computer() -> None:
    server = socket.create_server(("127.0.0.1", 0))
    try:
        with x.offline() as tried:
            socket.create_connection(server.getsockname()).close()
            with pytest.raises(httpx.ConnectError):
                httpx.get("https://api.tokenfactory.nebius.com/v1/models", trust_env=False)
            with socket.socket() as s, pytest.raises(x.NetworkBlocked):
                s.connect(("203.0.113.1", 443))
        assert tried == ["api.tokenfactory.nebius.com", "203.0.113.1"]
    finally:
        server.close()


def test_dry_run_needs_no_credentials(capsys: pytest.CaptureFixture[str]) -> None:
    assert x.main(["dry-run"], env={}) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["key_present"] is False and plan["network_attempts"] == 0
    assert plan["main_result"]["calls_at_most"] == 0 and plan["rehearsal_same_size"]["page_reads"] == 80
    assert {"OWNER_CONFIRMATION_MISSING", "MATERIAL_SHORT", "KEY_MISSING"} <= set(plan["blockers"])


@pytest.fixture
def sockets(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """소켓을 만들기만 해도 기록하고 막는다."""
    made: list[Any] = []

    def refuse(*args: Any, **_kw: Any) -> Any:
        made.append(args)
        raise AssertionError("연결을 만들면 안 된다")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return made


def test_a_key_alone_sends_nothing(sockets, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["run", "--reader", "nebius", "--out", str(tmp_path / "o.json"), "--max-usd", "1"]
    args += ["--approve", m.digest(m.load())]
    assert x.main(args, env=LIVE_ENV) == x.EXIT_BLOCKED
    said = capsys.readouterr().out
    assert "OWNER_CONFIRMATION_MISSING" in said and "KEY_MISSING" not in said and "test-only" not in said
    assert sockets == [] and list(tmp_path.iterdir()) == []


@pytest.fixture
def ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """모든 승인이 갖춰졌다고 꾸민 시험용 목록. 저장소의 목록은 이 상태가 될 수 없다."""
    monkeypatch.setattr(m, "PROPOSALS", {"pages_80": {"pages": 2, "normal": 1, "damaged": 0, "scanned": 1}})
    manifest, folder = copy.deepcopy(m.load()), tmp_path / "material"
    folder.mkdir()
    manifest["documents"], manifest["proposals"] = [], m.PROPOSALS
    for d in m.rehearsal_book({"text": 1, "scan": 1}):
        name = d["name"].removesuffix(".pdf")
        (folder / d["name"]).write_bytes(d["data"])
        (folder / f"{name}.questions.json").write_text(json.dumps(d["questions"]), encoding="utf-8")
        manifest["documents"].append(
            {**m._generated(d), "id": name, "origin": "public", "source": "https://example.invalid", "held": True}
            | {"counts_in_main_result": True, "excluded_because": []}
        )
    manifest |= {"secured": m.secured(manifest), "shortfall": m.shortfall(manifest), "status": "REGISTERED"}
    manifest["owner_confirmation"] = {
        "confirmed_on": "2027-01-05",
        "reference": "test",
        "proposal": "pages_80",
        "content_sha256": m.digest(manifest),
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    url = f"sqlite:///{(data / 'app.db').as_posix()}"
    upgrade(url)
    db = Database(url)
    with db.session() as s:
        s.add_all(
            [
                Project(id="p", name="P", budget_limit=5000),
                AppSetting(section="budget", value={"app_limit": 5000}),
                AppSetting(section="security", value={"external_transfer": "ask"}),
                AppSetting(section="providers", value={"items": [enabled_provider()]}),
                AppSetting(section="pricing", value={"items": [PRICE]}),
            ]
        )
    out = tmp_path / "live.json"
    args = {
        "--manifest": path,
        "--reader": "nebius",
        "--material": folder,
        "--data": data,
        "--project": "p",
        "--approve": m.digest(manifest)[:16],
        "--max-usd": 1,
        "--out": out,
    }
    for name, value in LIVE_ENV.items():
        monkeypatch.setenv(name, value)
    yield {"args": args, "db": db, "manifest": manifest, "folder": folder}
    db.engine.dispose()


def call(ready: dict[str, Any], env: dict[str, str] | None = None, **change: Any) -> int:
    args = {**ready["args"], **{f"--{k.replace('_', '-')}": v for k, v in change.items()}}
    return x.main(["run", *(str(v) for kv in args.items() for v in kv)], env=LIVE_ENV if env is None else env)


@pytest.mark.parametrize(
    ("change", "env", "reason"),
    [
        ({"approve": "abc"}, None, "RUN_NOT_APPROVED"),
        ({"max_usd": 0}, None, "BUDGET_NOT_SET"),
        ({"max_usd": "nan"}, None, "BUDGET_NOT_SET"),
        ({"max_usd": 50}, None, "BUDGET_NOT_SET"),
        ({"max_usd": 0.001}, None, "BUDGET_TOO_SMALL"),
        ({"project": ""}, None, "APP_PROJECT_MISSING"),
        ({}, {NEBIUS_API_KEY_ENV: "test-only"}, "RUN_MODE_NOT_LIVE"),
        ({}, {run_mode.ENV: "LIVE"}, "KEY_MISSING"),
    ],
)
def test_one_missing_approval_is_enough_to_stop(
    ready, sockets, capsys: pytest.CaptureFixture[str], change: dict[str, Any], env: dict[str, str] | None, reason: str
) -> None:
    assert call(ready, env, **change) == x.EXIT_BLOCKED
    assert f"막는 이유: {reason}\n" in capsys.readouterr().out  # 다른 조건은 모두 갖춰졌다
    assert sockets == []


def test_changed_material_stops_before_sending(ready, sockets, capsys: pytest.CaptureFixture[str]) -> None:
    next(ready["folder"].glob("scan*.pdf")).write_bytes(b"%PDF-1.4")
    assert call(ready) == x.EXIT_BLOCKED
    assert "MATERIAL_UNREADABLE" in capsys.readouterr().out and sockets == []


@pytest.mark.parametrize(
    ("section", "value", "code"),
    [
        ("security", {"external_transfer": "block"}, "EXTERNAL_BLOCKED"),
        ("budget", {"app_limit": 0}, "BUDGET_ZERO"),
        ("pricing", {"items": []}, "PRICE_UNKNOWN"),
    ],
)
def test_the_app_gate_still_applies_after_every_approval(
    ready, sockets, capsys: pytest.CaptureFixture[str], section: str, value: Any, code: str
) -> None:
    with ready["db"].session() as s:
        s.get(AppSetting, section).value = value
    assert call(ready) == x.EXIT_BLOCKED
    assert f"막는 이유: {code}\n" in capsys.readouterr().out
    assert sockets == [] and not ready["args"]["--out"].exists()


def test_an_approved_run_reads_each_picture_once_through_the_ledger(ready, monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 서버 대신 재현한 응답을 쓴다. 외부 연결은 막아 둔다."""
    sent: list[dict[str, Any]] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {
            "blocks": [],
            "tables": [
                {"title": "T", "unit": "", "label_columns": 1, "header_rows": [["Item", "2023"]], "rows": [["A", "1"]]}
            ],
        }
        table = nemotron_vl.PageOutput.model_validate(body).model_dump()
        return httpx.Response(
            200,
            json={
                "id": f"r{len(sent)}",
                "choices": [{"message": {"content": json.dumps(table)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(reply))
    with x.offline() as tried:
        assert call(ready) == 0
        out = json.loads(ready["args"]["--out"].read_text(encoding="utf-8"))
        assert tried == [] and len(sent) == 3  # 쪽 2장과 스캔 영역 1개. D와 E는 다시 쓴다
        assert out["mode"] == "LIVE" and out["cost"]["external_calls"] == 3
        assert out["cost"]["actual_usd"] is None and out["cost"]["actual_krw"] == pytest.approx(3 * 1.3)
        assert [out["arms"][a]["model_calls"] for a in x.RUN_ARMS] == [0, 2, 1, 1, 2]
        assert {t["verdict"] for t in out["targets"]} <= {"MET", "TARGET MISSED", "N/A"}
        assert call(ready) == 0 and len(sent) == 3  # 다시 돌려도 읽은 그림은 보내지 않는다
    with ready["db"].session() as s:
        assert [r.state for r in s.query(BudgetReservation)] == ["settled"] * 3


def test_an_unknown_failure_stops_the_run_and_a_billed_empty_reply_counts(
    ready, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """과금된 빈 응답은 읽지 못한 호출로 센다. 결과를 모르는 실패는 0점으로 채우지 않고 멈춘다."""
    sent: list[int] = []

    def reply(_: httpx.Request) -> httpx.Response:
        sent.append(1)
        if len(sent) > 1:
            return httpx.Response(500, json={"message": "?"})
        usage = {"prompt_tokens": 1000, "completion_tokens": 8192}
        return httpx.Response(200, json={"choices": [{"message": {}, "finish_reason": "length"}], "usage": usage})

    monkeypatch.setattr(region_recovery, "TRANSPORT", httpx.MockTransport(reply))
    assert call(ready) == x.EXIT_STOPPED
    assert "결과를 만들지 않았어요" in capsys.readouterr().out and len(sent) == 2
    assert not ready["args"]["--out"].exists()
    kept = json.loads(ready["args"]["--out"].with_suffix(".replies.json").read_text(encoding="utf-8"))
    assert [(r["error"], r["tokens_out"]) for r in kept.values()] == [("LLM_OUTPUT_TRUNCATED", 8192)]
