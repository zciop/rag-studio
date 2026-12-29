"""v6 C06 중단·재개 20개 시나리오: 취소·앱 강제 종료·재시도·동시 재시도·유료 호출 중 종료.

- '앱 강제 종료'는 처리 도중 BaseException(Killed)을 던져 흉내 낸다. 작업은 DB에 running으로 남고,
  같은 DB로 새 앱을 띄우면 시작 처리(lifespan: research.recover → jobs.mark_interrupted → transfers.recover →
  budget.recover)가 상태를 복구한다.
- 시나리오마다 최종 상태(status·progress_done·항목 결과)를 기대값과 비교하고, 외부 호출 수를 센다.
- 모든 외부 응답은 httpx.MockTransport(가짜 제공자)다. 루프백이 아닌 연결은 시도만 해도 실패한다 — 실제 외부 호출 0회.
"""

from __future__ import annotations

import json
import socket
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import auto_design, budget, jobs, research_models, sources, transfers
from rag_studio.application import evaluations as evsvc
from rag_studio.application import pipelines as plsvc
from rag_studio.application import query as qsvc
from rag_studio.domain.providers import Provider
from rag_studio.domain.transfer import ApproveInput
from rag_studio.errors import DomainError
from rag_studio.settings import Settings
from rag_studio.storage.db import BudgetReservation
from rag_studio.storage.models_data import CaseResultRow, Job, JobCheckpointRow, Snapshot

from .test_auto_design import project as design_project
from .test_evaluations import setup as eval_setup
from .test_research import body as research_body
from .test_research import run_until
from .test_research import setup as research_setup
from .test_research import steps as research_steps


class Killed(BaseException):
    """앱 프로세스 강제 종료 흉내. Exception이 아니라서 작업 러너·호출 경계가 잡지 못한다."""


@pytest.fixture(autouse=True)
def no_outside_network(monkeypatch: pytest.MonkeyPatch) -> None:
    original = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"외부 연결 시도: {address}")
        return original(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(research_models, "_sleep", lambda seconds, deadline, cancelled: not cancelled())
    monkeypatch.setattr(budget, "SLEEP", lambda _seconds: None)
    monkeypatch.delenv("RAG_STUDIO_RUN_MODE", raising=False)


@pytest.fixture
def settings(tmp_path: Path, migrated_url: str) -> Settings:
    return Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    instance = create_app(settings)
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def restart(settings: Settings) -> tuple[FastAPI, TestClient]:
    """같은 DB로 앱을 다시 켠다. 시작 처리(lifespan)만 돌리고 worker는 켜지 않는다."""
    again = create_app(settings)
    with TestClient(again):
        pass
    return again, TestClient(again)


def drain(app: FastAPI) -> list[str]:
    return jobs.run_pending(app.state.db, app.state.files)


def killed(app: FastAPI) -> None:
    with pytest.raises(Killed):
        drain(app)


def ok(response: Any) -> Any:
    assert response.is_success, response.text
    return response.json()["data"]


def error_code(response: Any) -> str:
    assert not response.is_success, response.text
    return response.json()["error"]["code"]


def job(client: TestClient, jid: str) -> dict[str, Any]:
    return ok(client.get(f"/api/v1/jobs/{jid}"))


def retry(client: TestClient, jid: str) -> str:
    return ok(client.post(f"/api/v1/jobs/{jid}:retry"))["id"]


def retry_together(app: FastAPI, jid: str) -> list[Any]:
    """두 창에서 '다시 실행'을 같은 순간에 누른다."""
    barrier = Barrier(2)

    def press() -> Any:
        with TestClient(app) as worker:
            barrier.wait(timeout=15)
            return worker.post(f"/api/v1/jobs/{jid}:retry")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(press), pool.submit(press)
        return [first.result(timeout=60), second.result(timeout=60)]


def successors(app: FastAPI, jid: str) -> list[Job]:
    with app.state.db.session() as s:
        rows = list(s.scalars(select(Job).where(Job.retry_of == jid)))
        s.expunge_all()
        return rows


def cancel_at_progress(monkeypatch: pytest.MonkeyPatch, app: FastAPI, jid: str, done: int) -> None:
    """작업 jid가 진행률 done을 기록한 직후 사용자가 '취소'를 누른다(다음 항목 경계에서 멈춘다)."""
    original = jobs.JobContext.event

    def event(self: jobs.JobContext, type_: str, message: str, data: dict[str, Any] | None = None) -> None:
        original(self, type_, message, data)
        if self.job_id == jid and type_ == "progress" and data and data.get("done") == done:
            with app.state.db.session() as s:
                jobs.cancel(s, self.job_id)

    monkeypatch.setattr(jobs.JobContext, "event", event)


# ---------------------------------------------------------------- 수집(ingest): 리비전마다 파싱 결과가 기준


DOCS = [
    (f"d{i}.txt", f"문서 {i}의 규정 내용입니다. 항목 {i}은 {i * 3}일 안에 처리합니다.".encode()) for i in range(1, 8)
]


class ParseSpy:
    """파서 호출을 문서별로 센다. hook(n)은 n번째 파싱 시작 직전에 불린다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started: Counter[str] = Counter()
        self.completed: Counter[str] = Counter()
        self.order: list[str] = []
        self.hook: Callable[[int], None] | None = None
        self.after: Callable[[int], None] | None = None
        original = sources.parsers.parse

        def parse(kind: str, data: bytes, options: dict[str, Any] | None = None) -> Any:
            key = data.decode()
            self.started[key] += 1
            self.order.append(key)
            if self.hook is not None:
                self.hook(len(self.order))
            result = original(kind, data, options)
            self.completed[key] += 1
            if self.after is not None:
                self.after(len(self.order))
            return result

        monkeypatch.setattr(sources.parsers, "parse", parse)

    def kill_at(self, n: int) -> None:
        def hook(count: int) -> None:
            if count == n:
                raise Killed

        self.hook = hook


def upload(client: TestClient) -> tuple[str, str, list[str]]:
    pid = ok(client.post("/api/v1/projects", json={"name": "재개"}))["id"]
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", d) for d in DOCS])
    assert r.status_code == 201, r.text
    got = r.json()["data"]
    assert [x["status"] for x in got["results"]] == ["accepted"] * len(DOCS)
    app: Any = client.app
    with app.state.db.session() as s:
        row = s.get(Job, got["job_id"])
        assert row is not None
        rev_ids = list(row.params["revision_ids"])
    return pid, got["job_id"], rev_ids


def parsed_names(client: TestClient, pid: str) -> set[str]:
    return {d["name"] for d in ok(client.get(f"/api/v1/projects/{pid}/sources")) if d["status"] == "parsed"}


def all_parsed_once(spy: ParseSpy, client: TestClient, pid: str) -> None:
    assert parsed_names(client, pid) == {n for n, _ in DOCS}
    assert {d.decode(): spy.completed[d.decode()] for _, d in DOCS} == {d.decode(): 1 for _, d in DOCS}


def test_s01_ingest_cancel_while_queued_then_retry(client: TestClient, app: FastAPI, monkeypatch):
    spy = ParseSpy(monkeypatch)
    pid, jid, _ = upload(client)
    assert ok(client.post(f"/api/v1/jobs/{jid}:cancel"))["status"] == "cancelled"
    assert drain(app) == []
    j = job(client, jid)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("cancelled", 0, 0)
    assert sum(spy.started.values()) == 0 and parsed_names(client, pid) == set()
    new = retry(client, jid)
    drain(app)
    j = job(client, new)
    assert (j["status"], j["progress_done"], j["progress_total"], j["retry_of"]) == ("succeeded", 7, 7, jid)
    all_parsed_once(spy, client, pid)


def test_s02_ingest_cancel_mid_run_keeps_done_items_and_retry_skips_them(client: TestClient, app: FastAPI, monkeypatch):
    spy = ParseSpy(monkeypatch)
    pid, jid, _ = upload(client)
    cancel_at_progress(monkeypatch, app, jid, 3)
    drain(app)
    j = job(client, jid)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("cancelled", 3, 7)
    assert parsed_names(client, pid) == {"d1.txt", "d2.txt", "d3.txt"}
    assert sum(spy.completed.values()) == 3
    new = retry(client, jid)
    drain(app)
    j = job(client, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 7, 7)
    all_parsed_once(spy, client, pid)  # 끝난 3개는 다시 파싱하지 않는다


def test_s03_ingest_cancel_after_last_item_keeps_success(client: TestClient, app: FastAPI, monkeypatch):
    """마지막 항목을 끝낸 뒤 들어온 취소는 멈출 항목이 없다: 결과를 버리지 않고 succeeded로 끝난다."""
    spy = ParseSpy(monkeypatch)
    pid, jid, _ = upload(client)
    cancel_at_progress(monkeypatch, app, jid, 7)
    drain(app)
    j = job(client, jid)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 7, 7)
    assert error_code(client.post(f"/api/v1/jobs/{jid}:cancel")) == "JOB_NOT_RUNNING"
    all_parsed_once(spy, client, pid)


def test_s04_ingest_killed_at_item_6_resumes_from_checkpoint(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    spy = ParseSpy(monkeypatch)
    pid, jid, revs = upload(client)
    spy.kill_at(6)
    killed(app)
    assert job(client, jid)["status"] == "running"
    spy.hook = None
    app2, c2 = restart(settings)
    j = job(c2, jid)
    assert (j["status"], j["progress_done"], j["error"]["code"]) == ("interrupted", 5, "APP_STOPPED")
    assert "5/7" in j["error"]["message"]
    with app2.state.db.session() as s:
        cps = list(s.scalars(select(JobCheckpointRow).where(JobCheckpointRow.job_id == jid)))
        assert [(c.seq, c.done_keys, c.cursor) for c in cps] == [(5, revs[:5], revs[5])]
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 7, 7)
    all_parsed_once(spy, c2, pid)
    # 끝난 5개는 한 번씩만 시작됐다. 6번째는 끝나기 전에 꺼져 한 번 더 시작했다.
    assert [spy.started[d.decode()] for _, d in DOCS] == [1, 1, 1, 1, 1, 2, 1]


def test_s05_ingest_killed_between_item_commit_and_progress(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    """3번째 결과는 저장됐지만 진행률(3)을 쓰기 직전에 꺼졌다. 진행률이 아니라 저장된 결과가 기준이다."""
    spy = ParseSpy(monkeypatch)
    pid, jid, _ = upload(client)
    armed = {"on": False}

    def after(count: int) -> None:
        armed["on"] = count == 3

    original_now = jobs.now

    def now() -> Any:
        if armed["on"]:
            armed["on"] = False
            raise Killed
        return original_now()

    spy.after = after
    monkeypatch.setattr(jobs, "now", now)
    killed(app)
    monkeypatch.setattr(jobs, "now", original_now)
    spy.after = None
    app2, c2 = restart(settings)
    j = job(c2, jid)
    assert (j["status"], j["progress_done"]) == ("interrupted", 2)
    assert parsed_names(c2, pid) == {"d1.txt", "d2.txt", "d3.txt"}
    new = retry(c2, jid)
    drain(app2)
    assert job(c2, new)["status"] == "succeeded"
    all_parsed_once(spy, c2, pid)


def test_s06_ingest_double_retry_clicked_together_makes_one_continuation(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    spy = ParseSpy(monkeypatch)
    pid, jid, _ = upload(client)
    spy.kill_at(4)
    killed(app)
    spy.hook = None
    app2, c2 = restart(settings)
    responses = retry_together(app2, jid)
    assert sorted(r.status_code for r in responses) == [202, 409]
    assert {error_code(r) for r in responses if r.status_code == 409} == {"JOB_RETRY_SUPERSEDED"}
    assert len(successors(app2, jid)) == 1
    assert error_code(c2.post(f"/api/v1/jobs/{jid}:retry")) == "JOB_RETRY_SUPERSEDED"
    drain(app2)
    (only,) = successors(app2, jid)
    assert (only.status, only.progress_done) == ("succeeded", 7)
    all_parsed_once(spy, c2, pid)


def test_s07_ingest_interrupted_twice_then_completes(client: TestClient, app: FastAPI, settings: Settings, monkeypatch):
    spy = ParseSpy(monkeypatch)
    pid, first, _ = upload(client)
    spy.kill_at(3)
    killed(app)
    app2, c2 = restart(settings)
    second = retry(c2, first)
    spy.kill_at(6)  # 재시도 작업 안에서: d3·d4를 끝내고 d5 도중(누적 6번째 파싱)에 다시 꺼진다
    killed(app2)
    spy.hook = None
    app3, c3 = restart(settings)
    assert [job(c3, x)["status"] for x in (first, second)] == ["interrupted", "interrupted"]
    assert parsed_names(c3, pid) == {"d1.txt", "d2.txt", "d3.txt", "d4.txt"}
    third = retry(c3, second)
    drain(app3)
    j = job(c3, third)
    assert (j["status"], j["progress_done"], j["retry_of"]) == ("succeeded", 7, second)
    all_parsed_once(spy, c3, pid)


def test_s08_non_resumable_kinds_stay_interrupted_and_refuse_retry(
    client: TestClient, app: FastAPI, settings: Settings
):
    """이어서 하기를 지원하지 않는 작업은 꺼진 뒤 interrupted로 남고, 다시 실행을 거부한다(새 실행으로 시작)."""
    pid = ok(client.post("/api/v1/projects", json={"name": "재개 불가"}))["id"]
    kinds = ["optimization.run", "external.evaluate", "questions.batch", "research.step", "feed.sync"]
    ids = []
    with app.state.db.session() as s:
        for kind in kinds:
            j = jobs.submit(s, pid, kind, {})
            j.status, j.progress_done, j.progress_total = "running", 1, 4
            ids.append(j.id)
        queued = jobs.submit(s, pid, "ingest", {"revision_ids": []}).id
    app2, c2 = restart(settings)
    for jid in ids:
        j = job(c2, jid)
        assert (j["status"], j["progress_done"], j["error"]["code"]) == ("interrupted", 1, "APP_STOPPED")
        assert error_code(c2.post(f"/api/v1/jobs/{jid}:retry")) == "JOB_NOT_RETRYABLE"
        assert successors(app2, jid) == []
    # 대기 중이던 작업은 꺼짐과 상관없이 그대로 남아 다음 실행에서 처리된다. 두 번 켜도 상태가 바뀌지 않는다.
    assert job(c2, queued)["status"] == "queued"
    app3, c3 = restart(settings)
    assert [job(c3, jid)["status"] for jid in ids] == ["interrupted"] * len(kinds)
    drain(app3)
    assert job(c3, queued)["status"] == "succeeded"


# ---------------------------------------------------------------- 평가: 끊기지 않은 실행과 같은 분모·문항 결과


class CaseSpy:
    """run_case 호출을 (평가, 문항)별로 센다. kill_at=n이면 n번째 문항을 시작하기 전에 꺼진다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, kill_at: int | None = None) -> None:
        self.started: Counter[tuple[str, str]] = Counter()
        self.completed: Counter[tuple[str, str]] = Counter()
        self.kill_at = kill_at
        original = evsvc.run_case

        def run_case(s: Any, files: Any, ev: Any, case: Any, *args: Any, **kwargs: Any) -> Any:
            self.started[(ev.id, case.id)] += 1
            if self.kill_at is not None and sum(self.started.values()) == self.kill_at:
                raise Killed
            row = original(s, files, ev, case, *args, **kwargs)
            self.completed[(ev.id, case.id)] += 1
            return row

        monkeypatch.setattr(evsvc, "run_case", run_case)

    def of(self, eid: str) -> Counter[str]:
        return Counter({c: n for (e, c), n in self.completed.items() if e == eid})


def start_eval(client: TestClient, pid: str, did: str, **extra: Any) -> tuple[str, str]:
    r = client.post(f"/api/v1/projects/{pid}/evaluations", json={"dataset_id": did, "mode": "answer", **extra})
    assert r.status_code == 202, r.text
    return r.json()["data"]["evaluation_id"], r.json()["data"]["job_id"]


def case_results(app: FastAPI, eid: str) -> dict[str, tuple[Any, ...]]:
    with app.state.db.session() as s:
        rows = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == eid)))
        out = {
            r.case_id: (r.seq, r.values, r.failed, r.failure_reason, r.candidates, r.answer_status, r.cause)
            for r in rows
        }
        assert len(out) == len(rows)  # 같은 문항의 결과는 하나뿐이다
        return out


def report(client: TestClient, pid: str, eid: str) -> dict[str, Any]:
    return ok(client.get(f"/api/v1/projects/{pid}/evaluations/{eid}"))


def baseline(client: TestClient, app: FastAPI, pid: str, did: str) -> tuple[dict[str, Any], dict[str, tuple[Any, ...]]]:
    eid, _ = start_eval(client, pid, did)
    drain(app)
    sm = report(client, pid, eid)
    assert sm["executed"] == sm["total"] == 20 and sm["partial"] is False
    return sm, case_results(app, eid)


def same_as_baseline(
    client: TestClient,
    app: FastAPI,
    pid: str,
    eid: str,
    base: tuple[dict[str, Any], dict[str, tuple[Any, ...]]],
) -> None:
    sm = report(client, pid, eid)
    assert (sm["executed"], sm["total"], sm["partial"]) == (20, 20, False)
    assert sm["metrics"] == base[0]["metrics"]  # 분모(n·eligible·excluded·failed)와 값이 끊기지 않은 실행과 같다
    assert sm["by_type"] == base[0]["by_type"]
    assert case_results(app, eid) == base[1]  # 문항마다 결과가 같다
    assert sm["ended_at"] is not None


@pytest.fixture
def ev_project(client: TestClient, app: FastAPI) -> tuple[str, str]:
    return eval_setup(client, app, split_cases=False)


def test_s09_eval_cancel_while_queued_then_retry_equals_uninterrupted(
    client: TestClient, app: FastAPI, ev_project, monkeypatch
):
    pid, did = ev_project
    base = baseline(client, app, pid, did)
    spy = CaseSpy(monkeypatch)
    eid, jid = start_eval(client, pid, did)
    assert ok(client.post(f"/api/v1/jobs/{jid}:cancel"))["status"] == "cancelled"
    assert case_results(app, eid) == {}
    new = retry(client, jid)
    drain(app)
    j = job(client, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 20, 20)
    same_as_baseline(client, app, pid, eid, base)
    assert set(spy.of(eid).values()) == {1}


def test_s10_eval_cancel_mid_cases_then_retry_continues(client: TestClient, app: FastAPI, ev_project, monkeypatch):
    pid, did = ev_project
    base = baseline(client, app, pid, did)
    spy = CaseSpy(monkeypatch)
    eid, jid = start_eval(client, pid, did)
    cancel_at_progress(monkeypatch, app, jid, 7)
    drain(app)
    j = job(client, jid)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("cancelled", 7, 20)
    part = report(client, pid, eid)
    assert (part["executed"], part["partial"]) == (7, True)
    assert set(case_results(app, eid)) == {c for (e, c) in spy.completed if e == eid}
    new = retry(client, jid)
    drain(app)
    j = job(client, new)
    # 재시도 작업은 남은 13문항만 항목으로 센다
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 13, 13)
    same_as_baseline(client, app, pid, eid, base)
    assert len(spy.of(eid)) == 20 and set(spy.of(eid).values()) == {1}


def test_s11_eval_killed_at_case_12_resumes_without_redoing(
    client: TestClient, app: FastAPI, settings: Settings, ev_project, monkeypatch
):
    pid, did = ev_project
    base = baseline(client, app, pid, did)
    spy = CaseSpy(monkeypatch, kill_at=12)
    eid, jid = start_eval(client, pid, did)
    killed(app)
    spy.kill_at = None
    app2, c2 = restart(settings)
    j = job(c2, jid)
    assert (j["status"], j["progress_done"], j["error"]["code"]) == ("interrupted", 11, "APP_STOPPED")
    assert len(case_results(app2, eid)) == 11
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 9, 9)
    same_as_baseline(c2, app2, pid, eid, base)
    assert len(spy.of(eid)) == 20 and set(spy.of(eid).values()) == {1}


def test_s12_eval_double_retry_after_kill_one_continuation(
    client: TestClient, app: FastAPI, settings: Settings, ev_project, monkeypatch
):
    pid, did = ev_project
    base = baseline(client, app, pid, did)
    spy = CaseSpy(monkeypatch, kill_at=5)
    eid, jid = start_eval(client, pid, did)
    killed(app)
    spy.kill_at = None
    app2, c2 = restart(settings)
    responses = retry_together(app2, jid)
    assert sorted(r.status_code for r in responses) == [202, 409]
    assert {error_code(r) for r in responses if r.status_code == 409} == {"JOB_RETRY_SUPERSEDED"}
    drain(app2)
    assert len(successors(app2, jid)) == 1
    same_as_baseline(c2, app2, pid, eid, base)
    assert set(spy.of(eid).values()) == {1}


def test_s13_eval_killed_after_last_case_before_finish(
    client: TestClient, app: FastAPI, settings: Settings, ev_project, monkeypatch
):
    pid, did = ev_project
    base = baseline(client, app, pid, did)
    spy = CaseSpy(monkeypatch)
    original = evsvc._finish

    def finish(ctx: jobs.JobContext, eid: str) -> int:
        raise Killed

    monkeypatch.setattr(evsvc, "_finish", finish)
    eid, jid = start_eval(client, pid, did)
    killed(app)
    monkeypatch.setattr(evsvc, "_finish", original)
    app2, c2 = restart(settings)
    j = job(c2, jid)
    assert (j["status"], j["progress_done"]) == ("interrupted", 20)
    assert len(case_results(app2, eid)) == 20
    new = retry(c2, jid)
    before = sum(spy.completed.values())
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 0, 0)
    assert sum(spy.completed.values()) == before  # 다시 실행한 문항 0개
    same_as_baseline(c2, app2, pid, eid, base)


# ---------------------------------------------------------------- 유료 제공자: 승인된 호출은 한 번만 나간다


EXT = {"id": "ext", "kind": "openai_compat", "base_url": "https://api.example.com", "api_key_env": "RS_EXT_KEY"}
PRICE = {"provider_kind": "openai_compat", "model": "gpt-x", "input_per_1k": 1.0, "output_per_1k": 4.0}
OK_REPLY = {
    "choices": [{"message": {"content": "근거에 따른 답변 [1]"}}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 10},
}


class FakeProvider:
    """가짜 유료 제공자. 받은 요청 본문을 모두 적는다. on_call(n)은 n번째 요청을 받았을 때 불린다."""

    def __init__(self) -> None:
        self.bodies: list[str] = []
        self.on_call: Callable[[int], None] | None = None
        self.transport = httpx.MockTransport(self._reply)

    def _reply(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.dumps(json.loads(request.read()), ensure_ascii=False))
        if self.on_call is not None:
            self.on_call(len(self.bodies))
        return httpx.Response(200, json=OK_REPLY)

    def per_question(self, questions: list[str]) -> list[int]:
        return [sum(json.dumps(q, ensure_ascii=False)[1:-1] in b for b in self.bodies) for q in questions]


def paid_settings(client: TestClient, monkeypatch: pytest.MonkeyPatch, pid: str) -> None:
    monkeypatch.setenv("RS_EXT_KEY", "test-only")  # check-secrets: allow
    ok(client.patch("/api/v1/settings/providers", json={"items": [EXT]}))
    ok(client.patch("/api/v1/settings/security", json={"external_transfer": "ask"}))
    ok(client.patch("/api/v1/settings/budget", json={"app_limit": 5000}))
    ok(client.patch(f"/api/v1/projects/{pid}", json={"budget_limit": 3000}))
    ok(client.patch("/api/v1/settings/pricing", json={"items": [PRICE | {"updated_at": "2026-12-01"}]}))


@pytest.fixture
def paid_eval(client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    pid, did = eval_setup(client, app, answer=False, activate=False, split_cases=False)
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append(
        {"id": "ans", "type": "answer.llm", "params": {"provider_id": "ext", "model": "gpt-x", "max_tokens": 100}}
    )
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    ok(client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec))
    vid = ok(client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}))["id"]
    paid_settings(client, monkeypatch, pid)
    fake = FakeProvider()
    monkeypatch.setattr(qsvc, "TRANSPORT", fake.transport)
    cases = ok(client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases"))
    questions = [c["question"] for c in sorted(cases, key=lambda c: c["seq"])]
    return {"pid": pid, "did": did, "vid": vid, "fake": fake, "questions": questions}


def start_paid(client: TestClient, x: dict[str, Any]) -> tuple[str, str]:
    return start_eval(client, x["pid"], x["did"], version_id=x["vid"], confirm_cost=True)


def reservations(app: FastAPI, eid: str) -> list[str]:
    with app.state.db.session() as s:
        return [
            r.state
            for r in s.scalars(
                select(BudgetReservation)
                .where(BudgetReservation.evaluation_id == eid)
                .order_by(BudgetReservation.created_at)
            )
        ]


def test_s14_paid_eval_killed_during_provider_call_is_not_resent(
    client: TestClient, app: FastAPI, settings: Settings, paid_eval: dict[str, Any]
):
    x, fake = paid_eval, paid_eval["fake"]

    def die(n: int) -> None:
        if n == 1:
            raise Killed  # 요청은 제공자에 닿았고 답을 받기 전에 꺼졌다

    fake.on_call = die
    eid, jid = start_paid(client, x)
    killed(app)
    fake.on_call = None
    assert len(fake.bodies) == 1
    app2, c2 = restart(settings)
    # 시작 처리: 끝나지 않은 예약은 결과를 모르는 호출(unknown)이 되어 추가 유료 호출을 막는다
    assert reservations(app2, eid) == ["unknown"]
    with app2.state.db.session() as s:
        assert [i["state"] for i in budget.open_items(s)] == ["unknown"]
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["error"]["code"], j["error"]["retryable"]) == ("failed", "EVAL_UNSAVED_PAID_CALL", False)
    assert len(fake.bodies) == 1  # 다시 보내지 않았다
    assert case_results(app2, eid) == {}  # 결과를 모르는 문항을 0점으로 채우지 않는다
    assert error_code(c2.post(f"/api/v1/jobs/{new}:retry")) == "JOB_NOT_RETRYABLE"
    assert reservations(app2, eid) == ["unknown"]


def test_s15_paid_eval_killed_after_settle_before_case_saved_is_not_resent(
    client: TestClient, app: FastAPI, settings: Settings, paid_eval: dict[str, Any], monkeypatch
):
    x, fake = paid_eval, paid_eval["fake"]
    original = budget.settle
    seen = {"n": 0}

    def settle(*args: Any, **kwargs: Any) -> Any:
        cost = original(*args, **kwargs)
        seen["n"] += 1
        if seen["n"] == 3:
            raise Killed  # 3번째 문항: 정산은 끝났고 문항 결과를 저장하기 전에 꺼졌다
        return cost

    monkeypatch.setattr(budget, "settle", settle)
    eid, jid = start_paid(client, x)
    killed(app)
    monkeypatch.setattr(budget, "settle", original)
    assert len(fake.bodies) == 3
    app2, c2 = restart(settings)
    assert reservations(app2, eid) == ["settled", "settled", "settled"]
    assert len(case_results(app2, eid)) == 2
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["error"]["code"], j["error"]["retryable"]) == ("partial", "EVAL_UNSAVED_PAID_CALL", False)
    assert len(fake.bodies) == 3 and max(fake.per_question(x["questions"])) == 1
    sm = report(c2, x["pid"], eid)
    assert (sm["executed"], sm["partial"]) == (2, True) and len(case_results(app2, eid)) == 2


def test_s16_paid_eval_killed_between_cases_resumes_each_case_once(
    client: TestClient, app: FastAPI, settings: Settings, paid_eval: dict[str, Any], monkeypatch
):
    x, fake = paid_eval, paid_eval["fake"]
    spy = CaseSpy(monkeypatch, kill_at=3)  # 두 문항을 저장한 뒤 세 번째 문항을 시작하기 전에 꺼진다
    eid, jid = start_paid(client, x)
    killed(app)
    spy.kill_at = None
    assert len(fake.bodies) == 2
    app2, c2 = restart(settings)
    assert reservations(app2, eid) == ["settled", "settled"]
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 18, 18)
    sm = report(c2, x["pid"], eid)
    assert (sm["executed"], sm["total"], sm["partial"]) == (20, 20, False)
    assert fake.per_question(x["questions"]) == [1] * 20 and len(fake.bodies) == 20
    assert reservations(app2, eid) == ["settled"] * 20


# ---------------------------------------------------------------- 외부 전송 승인(한 번 전송): 앱이 꺼져도 다시 보내지 않는다

P = Provider.model_validate(EXT)
MESSAGES = [{"role": "user", "content": "환불 기한은?"}]


class Wire:
    def __init__(self, reply: Callable[[], httpx.Response]) -> None:
        self.sent = 0
        self.reply = reply
        self.transport = httpx.MockTransport(self._reply)

    def _reply(self, _request: httpx.Request) -> httpx.Response:
        self.sent += 1
        return self.reply()


def transfer_project(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
    pid = ok(client.post("/api/v1/projects", json={"name": "전송"}))["id"]
    paid_settings(client, monkeypatch, pid)
    return pid


def send(app: FastAPI, pid: str, wire: Wire, tid: str | None) -> Any:
    with app.state.db.session() as s:
        return transfers.call(
            s, pid, P, "gpt-x", MESSAGES, 100, transfer_id=tid, purpose="answer", transport=wire.transport
        )


def approved(app: FastAPI, pid: str, wire: Wire) -> str:
    with pytest.raises(DomainError) as err:
        send(app, pid, wire, None)
    assert err.value.code == "TRANSFER_APPROVAL_REQUIRED" and err.value.details is not None
    shown = err.value.details["transfer"]
    body = {"agree": True, "payload_sha256": shown["payload_sha256"], "budget_cap": shown["cost_max"]}
    with app.state.db.session() as s:
        transfers.approve(s, pid, shown["id"], ApproveInput.model_validate(body))
    return shown["id"]


def code_of(fn: Callable[[], Any]) -> str:
    with pytest.raises(DomainError) as err:
        fn()
    return err.value.code


def transfer_state(app: FastAPI, pid: str, tid: str) -> dict[str, Any]:
    with app.state.db.session() as s:
        return transfers.get(s, pid, tid)


def test_s17_transfer_killed_during_send_is_unknown_and_never_resent(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    pid = transfer_project(client, monkeypatch)

    def die() -> httpx.Response:
        raise Killed

    wire = Wire(die)
    tid = approved(app, pid, wire)
    with pytest.raises(Killed):
        send(app, pid, wire, tid)
    assert transfer_state(app, pid, tid)["status"] == "running"
    app2, _ = restart(settings)
    end = transfer_state(app2, pid, tid)
    assert (end["status"], end["sent"], end["error_code"]) == ("unknown", None, "APP_STOPPED")
    assert end["recovery"] == {"stage": "after_send", "next": "reconcile_first"}
    assert code_of(lambda: send(app2, pid, wire, tid)) == "TRANSFER_USED"
    # 결과를 모르는 호출이 정리되기 전에는 새 승인 대기도 만들지 않는다
    assert code_of(lambda: send(app2, pid, wire, None)) == "BUDGET_RECONCILIATION_REQUIRED"
    assert wire.sent == 1
    with app2.state.db.session() as s:
        (item,) = budget.open_items(s)
        budget.resolve(s, item["id"], 0)
        again = transfers.prepare(s, pid, P, "gpt-x", MESSAGES, 100, purpose="answer", retry_of=tid)
    assert (again["status"], again["retry_of"]) == ("pending", tid)  # 다시 보내려면 새로 승인해야 한다
    assert wire.sent == 1


def test_s18_transfer_killed_after_claim_before_send_sends_nothing(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    pid = transfer_project(client, monkeypatch)
    wire = Wire(lambda: httpx.Response(200, json=OK_REPLY))
    tid = approved(app, pid, wire)

    def die(*_args: Any, **_kwargs: Any) -> str:
        raise Killed

    original = transfers._start_attempt
    monkeypatch.setattr(transfers, "_start_attempt", die)
    with pytest.raises(Killed):
        send(app, pid, wire, tid)
    monkeypatch.setattr(transfers, "_start_attempt", original)
    app2, _ = restart(settings)
    end = transfer_state(app2, pid, tid)
    assert (end["status"], end["sent"], end["attempts"]) == ("interrupted", False, 0)
    assert end["recovery"] == {"stage": "before_send", "next": "approve_again"}
    assert code_of(lambda: send(app2, pid, wire, tid)) == "TRANSFER_USED"
    assert wire.sent == 0


# ---------------------------------------------------------------- 연구·자동 구성


def test_s19_research_killed_mid_evaluation_resumes_after_restart(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    x = research_setup(client, app)
    run = ok(client.post(f"{x['base']}/research", json=research_body(x)))
    url = f"{x['base']}/research/{run['id']}"
    run_until(app, "evaluation.run")
    spy = CaseSpy(monkeypatch, kill_at=5)
    with pytest.raises(Killed):
        jobs.run_one(app.state.db, app.state.files)
    spy.kill_at = None
    app2, c2 = restart(settings)
    drain(app2)
    stopped = ok(c2.get(url))
    assert stopped["status"] == "interrupted" and stopped["rounds"] == []
    ok(c2.post(f"{url}:resume"))
    drain(app2)
    after = ok(c2.get(url))
    assert after["status"] == "awaiting_approval", after["reason"]
    assert all(c["executed"] == c["total"] == 12 for r in after["rounds"] for c in r["candidates"])
    assert len(research_steps(after, "design")) == 1 and len(research_steps(after, "baseline")) == 1
    assert set(spy.completed.values()) == {1}  # 어떤 평가의 어떤 문항도 두 번 실행하지 않았다
    ok(c2.post(f"{url}:cancel"))


def test_s20_auto_design_killed_mid_candidates_restarts_safely(
    client: TestClient, app: FastAPI, settings: Settings, monkeypatch
):
    """자동 구성은 단계 체크포인트에서 이어 가지 않는다. 다시 실행하면 처음부터 하되 스냅샷을 다시 쓰고 결과가 하나다."""
    calls = {"budget": 0}

    def refuse(*_a: Any, **_k: Any) -> Any:
        calls["budget"] += 1
        raise AssertionError("외부 호출을 하면 안 된다")

    monkeypatch.setattr(budget, "call", refuse)
    pid = design_project(client, app)
    original = auto_design._run_one

    def die(*_a: Any, **_k: Any) -> Any:
        raise Killed

    monkeypatch.setattr(auto_design, "_run_one", die)
    jid = ok(client.post(f"/api/v1/projects/{pid}/auto-design", json={}))["job_id"]
    killed(app)
    monkeypatch.setattr(auto_design, "_run_one", original)
    with app.state.db.session() as s:
        snapshots = len(list(s.scalars(select(Snapshot).where(Snapshot.project_id == pid))))
    app2, c2 = restart(settings)
    j = job(c2, jid)
    assert (j["status"], j["progress_done"], j["error"]["code"]) == ("interrupted", 2, "APP_STOPPED")
    new = retry(c2, jid)
    drain(app2)
    j = job(c2, new)
    assert (j["status"], j["progress_done"], j["progress_total"]) == ("succeeded", 7, 7)
    got = ok(c2.get(f"/api/v1/projects/{pid}/auto-design"))["run"]
    assert got["status"] == "succeeded" and got["stages"][0]["reused"] is True
    assert got["result"]["active"] and got["result"]["external_calls"] == 0
    with app2.state.db.session() as s:
        assert len(list(s.scalars(select(Snapshot).where(Snapshot.project_id == pid)))) == snapshots
    assert calls["budget"] == 0
