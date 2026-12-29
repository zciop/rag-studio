"""연구 에이전트(P0-03): 전체 흐름, 모델 계약(정상·오류·429·시간 초과·잘못된 JSON·예산), 안전 한도, 보관·복원."""

from __future__ import annotations

import copy
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from rag_studio.app import create_app
from rag_studio.application import evaluations, jobs, learning, research, research_models, research_plan
from rag_studio.domain import research as R
from rag_studio.runtime import llm
from rag_studio.settings import Settings
from rag_studio.storage.db import AppSetting, BudgetReservation
from rag_studio.storage.migrate import downgrade, upgrade
from rag_studio.storage.models_data import (
    EvalCaseRow,
    EvaluationRow,
    ExperimentRow,
    Job,
    Pipeline,
    PipelineVersion,
    ResearchRunRow,
    ResearchStepRow,
)

QUESTIONS = json.loads(resources.files("rag_studio.samples").joinpath("questions.json").read_text(encoding="utf-8"))[
    "questions"
]
PURPOSE = "직원이 사내 규정을 근거와 함께 찾는다"
OLLAMA = {"kind": "provider", "provider_id": "ollama", "model": "fixture"}


@pytest.fixture(autouse=True)
def no_outside_network(monkeypatch: pytest.MonkeyPatch):
    """루프백이 아닌 연결은 시도만 해도 실패한다. 이 파일의 모든 시험은 외부 호출 0회다."""
    original = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"외부 연결 시도: {address}")
        return original(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(research_models, "_sleep", lambda seconds, deadline, cancelled: not cancelled())


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def data(response) -> Any:
    assert response.is_success, response.text
    return response.json()["data"]


def code(response) -> str:
    assert not response.is_success, response.text
    return response.json()["error"]["code"]


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def dataset(client: TestClient, base: str, name: str, questions: list[dict[str, Any]], split: str = "dev") -> str:
    did = data(client.post(f"{base}/datasets", json={"name": name}))["id"]
    rows = [{"external_id": f"{name}{i}", **q} for i, q in enumerate(questions)]
    data(client.post(f"{base}/datasets/{did}:commit-questions", json={"rows": rows, "official_split": split}))
    for c in data(client.get(f"{base}/datasets/{did}/cases")):
        data(client.patch(f"{base}/cases/{c['id']}", json={"review_status": "reviewed"}))
    return data(client.post(f"{base}/datasets/{did}:freeze"))["frozen"]["id"]


def setup(client: TestClient, app, *, answer: dict[str, Any] | None = None) -> dict[str, str]:
    """검색 결과를 한 개만 남기는 활성 구성. 두 번째 이후 근거를 놓쳐 고칠 실패가 실제로 생긴다."""
    pid = data(client.post("/api/v1/projects:sample"))["id"]
    base = f"/api/v1/projects/{pid}"
    drain(app)
    client.post(f"{base}/snapshots", json={})
    drain(app)
    with app.state.db.session() as s:
        snapshot = data(client.get(f"{base}/snapshots"))[0]["id"]
        spec = copy.deepcopy(learning.recommend(s, pid, snapshot, "unknown")["candidates"][0]["spec"])
    next(n for n in spec["nodes"] if n["type"] == "retrieve.bm25")["params"]["k"] = 1
    if answer is not None:
        spec = research_plan.attach_answer(spec, answer)
    data(client.put(f"{base}/pipelines/default/draft", json=spec))
    client.post(f"{base}/indexes", json={})
    drain(app)
    vid = data(client.post(f"{base}/pipelines/default/versions", json={}))["id"]
    data(client.post(f"{base}/pipelines/default/versions/{vid}:activate"))
    rows = [{k: q[k] for k in ("question", "answerable", "type", "gold_quotes")} for q in QUESTIONS]
    return {"base": base, "pid": pid, "vid": vid, "dev": dataset(client, base, "연구", rows[:12]), "rows": rows}  # type: ignore[dict-item]


def body(x: dict[str, str], **over: Any) -> dict[str, Any]:
    return {"purpose": PURPOSE, "dataset_id": x["dev"], "confirmed": True, **over}


def study(client: TestClient, app, x: dict[str, str], **over: Any) -> dict[str, Any]:
    run = data(client.post(f"{x['base']}/research", json=body(x, **over)))
    drain(app)
    return data(client.get(f"{x['base']}/research/{run['id']}"))


def active(client: TestClient, x: dict[str, str]) -> str:
    return next(v["id"] for v in data(client.get(f"{x['base']}/pipelines/default/versions")) if v["active"])


def steps(run: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [s for s in run["steps"] if s["kind"] == kind]


# ---------------------------------------------------------------- 전체 흐름


@pytest.mark.usefixtures("steady_clock")
@pytest.mark.parametrize("kind", ["rules", "mock"])
def test_full_flow_measures_then_waits_for_approval(client: TestClient, app, kind: str):
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    pre = data(
        client.post(
            f"{x['base']}/research:preflight",
            json={
                k: v for k, v in body(x, planner={"kind": kind}, review_dataset_id=review).items() if k != "confirmed"
            },
        )
    )
    assert pre["ready"] and pre["baseline"] == "active" and pre["sends"] == [] and pre["max_cost_estimate"] == 0
    run = study(client, app, x, planner={"kind": kind}, review_dataset_id=review)
    assert run["status"] == "awaiting_approval", run["reason"]
    assert [s["kind"] for s in run["steps"][:4]] == ["goal", "profile", "design", "baseline"]
    # 분석은 규칙·Mock, 측정은 언제나 실제 실행으로 표시된다
    assert {s["source"] for s in run["steps"] if s["kind"] in ("goal", "design")} == {kind}
    assert {s["source"] for s in run["steps"] if s["kind"] in ("baseline", "remeasure", "review")} == {"engine"}
    first = run["rounds"][0]
    base_row = next(c for c in first["candidates"] if c["outcome"] == "baseline")
    chosen = next(c for c in first["candidates"] if c["version_id"] == first["accepted_version_id"])
    assert base_row["executed"] == base_row["total"] == run["dev_cases"] == 12
    assert chosen["metrics"]["ndcg"]["value"] > base_row["metrics"]["ndcg"]["value"]
    assert run["review"]["passed"] and run["review"]["cases"] == 8
    assert run["recommended_diff"] and run["usage"]["model_calls"] == 0 and run["usage"]["cost"] == 0
    assert run["used_evaluations"] <= 12
    assert active(client, x) == x["vid"]  # 승인 전에는 그대로

    url = f"{x['base']}/research/{run['id']}"
    assert code(client.post(f"{url}:approve", json={})) == "CONFIRM_REQUIRED"
    with app.state.db.session() as s:  # 실험 답변 규칙을 켠 후보는 검토를 통과했어도 채택하지 않는다
        version = s.get(PipelineVersion, run["recommended_version_id"])
        kept = version.spec
        node = {"id": "x", "type": "answer.extractive", "params": {"other_topic": True}}
        version.spec = kept | {"nodes": [*kept["nodes"], node]}
    assert code(client.post(f"{url}:approve", json={"confirmed": True})) == "EXPERIMENTAL_NOT_ADOPTABLE"
    assert active(client, x) == x["vid"]
    with app.state.db.session() as s:
        s.get(PipelineVersion, run["recommended_version_id"]).spec = kept
    assert data(client.post(f"{url}:approve", json={"confirmed": True}))["status"] == "approved"
    assert active(client, x) == run["recommended_version_id"]
    assert code(client.post(f"{url}:approve", json={"confirmed": True})) == "RESEARCH_APPROVE_BLOCKED"
    assert code(client.post(f"{url}:rollback", json={})) == "CONFIRM_REQUIRED"
    assert data(client.post(f"{url}:rollback", json={"confirmed": True}))["status"] == "rolled_back"
    assert active(client, x) == x["vid"]


@pytest.mark.usefixtures("steady_clock")
def test_unreviewed_result_needs_explicit_acceptance_and_other_paths_are_closed(client: TestClient, app):
    x = setup(client, app)
    run = study(client, app, x)
    url = f"{x['base']}/research/{run['id']}"
    assert run["status"] == "awaiting_approval" and run["review"] is None
    assert code(client.post(f"{url}:approve", json={"confirmed": True})) == "UNREVIEWED_CONFIRM_REQUIRED"
    vid = run["recommended_version_id"]
    # 버전 화면이나 실험 화면에서 우회해 적용할 수 없다
    direct = client.post(f"{x['base']}/pipelines/default/versions/{vid}:activate")
    assert code(direct) == "RESEARCH_REVIEW_REQUIRED"
    eid = run["rounds"][0]["experiment_id"]
    cand = next(c for c in data(client.get(f"{x['base']}/experiments/{eid}"))["candidates"] if c["version_id"] == vid)
    assert (
        code(client.post(f"{x['base']}/experiments/{eid}/candidates/{cand['id']}:activate", json={"confirm": True}))
        == "RESEARCH_REVIEW_REQUIRED"
    )
    assert (
        code(client.post(f"{x['base']}/experiments/{eid}/candidates", json={"version_id": x["vid"]}))
        == "CYCLE_REVIEW_REQUIRED"
    )
    # 연구 뒤에 활성 버전이 바뀌면 덮어쓰지 않는다
    with app.state.db.session() as s:
        s.scalars(select(Pipeline).where(Pipeline.project_id == x["pid"])).one().active_version_id = None
    accept = {"confirmed": True, "accept_unreviewed": True}
    assert code(client.post(f"{url}:approve", json=accept)) == "CONDITION_MISMATCH"


def test_answer_mode_keeps_answer_node_and_separates_stages(client: TestClient, app):
    x = setup(client, app, answer={"id": "ans", "type": "answer.extractive", "params": {"evidence_k": 1}})
    run = study(client, app, x, mode="answer", limits={"max_rounds": 1, "max_evaluations": 6})
    assert run["rounds"][0]["primary_metric"] == "answer_char_f1"
    with app.state.db.session() as s:
        for c in run["rounds"][0]["candidates"]:
            ev = s.get(EvaluationRow, c["evaluation_id"])
            assert ev is not None and ev.mode == "answer"
    found = steps(run, "evidence")[0]["detail"]
    assert set(found["by_stage"]) <= {"retrieval", "generation", "system", "scoring"}
    assert sum(found["by_stage"].values()) == found["failed"] == len(found["cases"]) > 0


def test_test_split_is_never_read(client: TestClient, app):
    x = setup(client, app)
    hidden = dataset(client, x["base"], "최종", x["rows"][12:], split="test")  # type: ignore[arg-type]
    assert code(client.post(f"{x['base']}/research", json=body(x, dataset_id=hidden))) == "DATASET_NOT_READY"
    assert code(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=hidden))) == "DATASET_NOT_READY"
    assert code(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=x["dev"]))) == "REVIEW_OVERLAP"
    study(client, app, x)
    with app.state.db.session() as s:
        test_ids = set(s.scalars(select(EvalCaseRow.id).where(EvalCaseRow.dataset_id == hidden)))
        assert test_ids
        for ev in s.scalars(select(EvaluationRow)):
            assert ev.split == "dev" and not test_ids & set(ev.case_ids)


def test_start_requires_confirmation_and_one_run_at_a_time(client: TestClient, app):
    x = setup(client, app)
    url = f"{x['base']}/research"
    assert code(client.post(url, json=body(x, confirmed=False))) == "CONFIRM_REQUIRED"
    assert client.post(url, json=body(x, limits={"max_rounds": 4})).status_code == 422
    assert client.post(url, json=body(x, planner={"kind": "provider"})).status_code == 422
    assert client.post(url, json=body(x, command="rm -rf /")).status_code == 422
    # 예전에 쓰던 형식의 키: 저장소에 실제 키를 넣지 않는다
    secret = "sk-" + "a" * 40
    assert code(client.post(url, json=body(x, purpose=f"키는 {secret}"))) == "RESEARCH_SECRET"
    first = data(client.post(url, json=body(x)))
    assert code(client.post(url, json=body(x))) == "RESEARCH_BUSY"
    assert data(client.post(f"{url}/{first['id']}:cancel"))["status"] == "cancelled"
    drain(app)
    after = data(client.get(f"{url}/{first['id']}"))
    assert after["status"] == "cancelled" and not after["rounds"]
    other = data(client.post("/api/v1/projects", json={"name": "다른 프로젝트"}))["id"]
    assert client.get(f"/api/v1/projects/{other}/research/{first['id']}").status_code == 404
    assert client.post(f"/api/v1/projects/{other}/research/{first['id']}:cancel").status_code == 404
    assert data(client.get(f"/api/v1/projects/{other}/research")) == []


def test_cancel_while_evaluating_stops_queued_work(client: TestClient, app):
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    assert jobs.run_one(app.state.db, app.state.files)  # 설계 단계까지만
    cancelled = data(client.post(f"{x['base']}/research/{run['id']}:cancel"))
    assert cancelled["status"] == "cancelled"
    drain(app)
    with app.state.db.session() as s:
        assert not s.scalars(select(Job.id).where(Job.status.in_(("queued", "running")))).all()
    assert active(client, x) == x["vid"]


def test_interrupted_step_resumes_without_repeating_finished_steps(client: TestClient, app):
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    url = f"{x['base']}/research/{run['id']}"
    assert code(client.post(f"{url}:resume")) == "RESEARCH_RESUME_BLOCKED"
    jobs.run_one(app.state.db, app.state.files)
    with app.state.db.session() as s:
        row = s.get(ResearchRunRow, run["id"])
        assert row is not None and row.state["phase"] == "measure"
        step = s.get(Job, row.state["pending_step"])
        assert step is not None
        step.status = "interrupted"
    assert data(client.get(url))["status"] == "interrupted"
    assert data(client.post(f"{url}:resume"))["status"] == "running"
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval"
    assert len(steps(after, "design")) == 1 and len(steps(after, "baseline")) == 1


def test_time_limit_stops_evaluation_and_keeps_baseline(client: TestClient, app):
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    jobs.run_one(app.state.db, app.state.files)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with app.state.db.session() as s:
        row = s.get(ResearchRunRow, run["id"])
        assert row is not None
        row.state = {**row.state, "deadline_at": past}
        for ev in s.scalars(select(EvaluationRow)):
            ev.preflight = {**ev.preflight, "deadline_at": past}
        from rag_studio.storage.models_data import ExperimentRow

        for e in s.scalars(select(ExperimentRow)):
            e.limits = {**e.limits, "deadline_at": past}
    drain(app)
    after = data(client.get(f"{x['base']}/research/{run['id']}"))
    assert after["status"] == "completed" and "시간 한도" in after["reason"]
    assert after["recommended_version_id"] is None and active(client, x) == x["vid"]


def run_until(app, kind: str) -> str:
    """kind 작업이 다음 차례가 될 때까지 실행하고 그 작업 ID를 준다."""
    for _ in range(50):
        with app.state.db.session() as s:
            row = s.scalars(
                select(Job).where(Job.status == "queued", Job.kind == kind).order_by(Job.created_at)
            ).first()
            if row is not None:
                return row.id
        assert jobs.run_one(app.state.db, app.state.files)
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["index.build", "learning.compare", "evaluation.run"])
def test_stop_during_measurement_pauses_and_resumes(client: TestClient, app, kind: str):
    """평가 도중 앱이 꺼지면 '개선 없음'으로 끝내지 않는다. 이어서 하면 끊기지 않은 실행과 같은 결과가 나온다."""
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    url = f"{x['base']}/research/{run['id']}"
    jid = run_until(app, kind)
    long_ago = datetime.now(UTC) - timedelta(hours=5)
    with app.state.db.session() as s:
        job = s.get(Job, jid)
        assert job is not None
        job.status, job.started_at, job.heartbeat_at = "interrupted", long_ago, long_ago
    drain(app)
    stopped = data(client.get(url))
    assert stopped["status"] == "interrupted" and stopped["rounds"] == []
    assert code(client.post(f"{x['base']}/research", json=body(x))) == "RESEARCH_BUSY"
    data(client.post(f"{url}:resume"))
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval", after["reason"]  # 꺼져 있던 5시간은 30분 한도에서 뺀다
    assert all(c["executed"] == c["total"] == 12 for r in after["rounds"] for c in r["candidates"])
    data(client.post(f"{url}:cancel"))


def test_stop_during_review_is_not_a_failed_review(client: TestClient, app):
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    run = data(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=review)))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(60):
        if data(client.get(url))["phase"] == "verify":
            break
        jobs.run_one(app.state.db, app.state.files)
    with app.state.db.session() as s:
        for job in s.scalars(select(Job).where(Job.status == "queued", Job.kind == "evaluation.run")):
            job.status = "interrupted"
    drain(app)
    assert data(client.get(url))["status"] == "interrupted"
    data(client.post(f"{url}:resume"))
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval" and after["review"]["passed"]


def restart_after(app, rid: str, hours: float, *, was_running: bool) -> None:
    """작업이 대기 중일 때 앱이 꺼지고 hours 뒤에 다시 켜진 상태. 시각을 모두 앞으로 당긴다."""
    away = timedelta(hours=hours)

    def earlier(value: str) -> str:
        return (datetime.fromisoformat(value) - away).isoformat()

    with app.state.db.session() as s:
        run = s.get(ResearchRunRow, rid)
        run.state = {**run.state, "deadline_at": earlier(run.state["deadline_at"])}
        for e in s.scalars(select(ExperimentRow)):
            if e.limits.get("deadline_at"):
                e.limits = {**e.limits, "deadline_at": earlier(e.limits["deadline_at"])}
        for ev in s.scalars(select(EvaluationRow)):
            if ev.preflight.get("deadline_at"):
                ev.preflight = {**ev.preflight, "deadline_at": earlier(ev.preflight["deadline_at"])}
        for job in s.scalars(select(Job)):
            for name in ("created_at", "started_at", "heartbeat_at", "ended_at"):
                if getattr(job, name) is not None:
                    setattr(job, name, getattr(job, name) - away)
        if was_running:
            first = s.scalars(
                select(Job).where(Job.status == "queued", Job.kind == "evaluation.run").order_by(Job.created_at, Job.id)
            ).first()
            first.status, first.started_at, first.heartbeat_at = "running", first.created_at, first.created_at
    research.recover(app.state.db)
    jobs.mark_interrupted(app.state.db)


@pytest.mark.parametrize("was_running", [True, False])
@pytest.mark.parametrize("phase", ["measure", "verify"])
def test_queued_evaluations_survive_a_night_off(client: TestClient, app, phase: str, was_running: bool):
    """대기하던 평가는 앱을 켜자마자 실행된다. 꺼져 있던 시간 때문에 한도에 걸려 후보가 탈락하면 안 된다."""
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    run = data(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=review)))
    url = f"{x['base']}/research/{run['id']}"
    if phase == "measure":
        run_until(app, "evaluation.run")
    else:
        for _ in range(60):
            if data(client.get(url))["phase"] == "verify":
                break
            jobs.run_one(app.state.db, app.state.files)
    restart_after(app, run["id"], 5, was_running=was_running)
    drain(app)
    if was_running:
        assert data(client.get(url))["status"] == "interrupted"
        data(client.post(f"{url}:resume"))
        drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval" and after["review"]["passed"], after["reason"]
    assert all(c["executed"] == c["total"] == 12 for r in after["rounds"] for c in r["candidates"])


def test_time_off_is_subtracted_once(client: TestClient, app):
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    run_until(app, "evaluation.run")

    def left() -> float:
        with app.state.db.session() as s:
            row = s.get(ResearchRunRow, run["id"])
            return (datetime.fromisoformat(row.state["deadline_at"]) - datetime.now(UTC)).total_seconds()

    before = left()
    restart_after(app, run["id"], 5, was_running=True)
    data_url = f"{x['base']}/research/{run['id']}"
    drain(app)
    data(client.post(f"{data_url}:resume"))
    assert left() == pytest.approx(before, abs=5)


def test_paused_time_is_not_charged_by_other_work(client: TestClient, app):
    """멈춘 연구를 두고 다른 작업을 한 뒤 앱을 다시 켜도, 멈춰 있던 시간은 한도에서 빠진다."""
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    run_until(app, "evaluation.run")

    def left() -> float:
        with app.state.db.session() as s:
            row = s.get(ResearchRunRow, run["id"])
            return (datetime.fromisoformat(row.state["deadline_at"]) - datetime.now(UTC)).total_seconds()

    before = left()
    restart_after(app, run["id"], 5, was_running=True)
    drain(app)
    with app.state.db.session() as s:  # 3시간 멈춰 둔 뒤 방금 다른 작업이 끝났다
        row = s.get(ResearchRunRow, run["id"])
        away = timedelta(hours=3)
        shift = {k: (datetime.fromisoformat(row.state[k]) - away).isoformat() for k in ("deadline_at", "clock_at")}
        row.state = {**row.state, **shift}
        for job in s.scalars(select(Job).where(Job.status == "interrupted")):
            job.ended_at = job.ended_at - away
        s.add(Job(id="job_other", project_id=x["pid"], kind="index.build", status="succeeded", ended_at=jobs.now()))
    research.recover(app.state.db)
    data(client.post(f"{x['base']}/research/{run['id']}:resume"))
    assert left() == pytest.approx(before, abs=8)


@pytest.mark.usefixtures("steady_clock")
def test_crashed_review_is_a_failed_review(client: TestClient, app, monkeypatch):
    """실행 오류로 끝난 검토는 '검토하지 않음'으로 넘기지 않는다."""
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    run = data(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=review)))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(60):
        if data(client.get(url))["phase"] == "verify":
            break
        jobs.run_one(app.state.db, app.state.files)

    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("fixture")

    monkeypatch.setattr(evaluations, "run_case", broken)
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "completed" and not after["review"]["passed"]
    assert code(client.post(f"{url}:approve", json={"confirmed": True, "accept_unreviewed": True})) == (
        "RESEARCH_APPROVE_BLOCKED"
    )


@pytest.mark.usefixtures("steady_clock")
def test_unexecuted_review_is_not_a_failed_review(client: TestClient, app):
    """한도가 남아 있어도 다 실행하지 못한 검토는 탈락이 아니라 '검토하지 못함'이다."""
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    run = data(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=review)))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(60):
        if data(client.get(url))["phase"] == "verify":
            break
        jobs.run_one(app.state.db, app.state.files)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with app.state.db.session() as s:
        row = s.get(ResearchRunRow, run["id"])
        ev = s.get(EvaluationRow, row.state["review_evaluations"]["candidate"])
        ev.preflight = {**ev.preflight, "deadline_at": past}
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval" and after["review"] is None
    assert code(client.post(f"{url}:approve", json={"confirmed": True})) == "UNREVIEWED_CONFIRM_REQUIRED"


def test_stalled_stream_ends_at_the_total_deadline():
    """조각 하나를 보낸 뒤 멈춘 서버. 읽기 제한이 조각마다 새로 시작해도 전체 마감에 끝난다."""
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        conn, _ = server.accept()
        conn.recv(65536)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nConnection: close\r\n\r\n")
        time.sleep(0.8)
        conn.sendall(json.dumps({"message": {"content": "a"}, "done": False}).encode() + b"\n")
        time.sleep(5)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    cfg = llm.ProviderConfig("ollama", f"http://127.0.0.1:{server.getsockname()[1]}", "m", timeout=1.0)
    began = time.monotonic()
    with pytest.raises(llm.LLMError) as caught:
        llm.stream(cfg, [{"role": "user", "content": "q"}], trust_env=False)
    server.close()
    assert caught.value.code == "LLM_TIMEOUT" and time.monotonic() - began < 1.6


def test_silent_server_can_be_cancelled_before_the_first_chunk():
    server = socket.create_server(("127.0.0.1", 0))
    cfg = llm.ProviderConfig("ollama", f"http://127.0.0.1:{server.getsockname()[1]}", "m", timeout=30.0)
    began = time.monotonic()
    with pytest.raises(llm.LLMError) as caught:
        llm.stream(
            cfg, [{"role": "user", "content": "q"}], trust_env=False, cancel=lambda: time.monotonic() - began > 0.3
        )
    server.close()
    assert caught.value.code == "LLM_CANCELLED" and time.monotonic() - began < 5


@pytest.mark.usefixtures("steady_clock")
def test_time_limit_covers_review_and_leaves_it_unreviewed(client: TestClient, app):
    x = setup(client, app)
    review = dataset(client, x["base"], "검토", x["rows"][12:])  # type: ignore[arg-type]
    run = data(client.post(f"{x['base']}/research", json=body(x, review_dataset_id=review)))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(60):
        if data(client.get(url))["phase"] == "verify":
            break
        jobs.run_one(app.state.db, app.state.files)
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with app.state.db.session() as s:
        row = s.get(ResearchRunRow, run["id"])
        assert row is not None
        reviews = [s.get(EvaluationRow, e) for e in row.state["review_evaluations"].values()]
        assert all(ev is not None and ev.preflight["deadline_at"] == row.state["deadline_at"] for ev in reviews)
        row.state = {**row.state, "deadline_at": past}
        for ev in reviews:
            assert ev is not None
            ev.preflight = {**ev.preflight, "deadline_at": past}
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval" and after["review"] is None and "시간 한도" in after["reason"]
    assert code(client.post(f"{url}:approve", json={"confirmed": True})) == "UNREVIEWED_CONFIRM_REQUIRED"


@pytest.mark.usefixtures("steady_clock")
def test_approved_version_stays_usable_after_manual_change(client: TestClient, app):
    x = setup(client, app)
    run = study(client, app, x)
    accept = {"confirmed": True, "accept_unreviewed": True}
    data(client.post(f"{x['base']}/research/{run['id']}:approve", json=accept))
    versions = f"{x['base']}/pipelines/default/versions"
    data(client.post(f"{versions}/{x['vid']}:activate"))
    data(client.post(f"{versions}/{run['recommended_version_id']}:activate"))
    assert active(client, x) == run["recommended_version_id"]


# ---------------------------------------------------------------- 모델 계약(고정 응답)


class Model:
    """Ollama·OpenAI 호환 스트리밍을 전송 계층에서 재현한다. 실제 모델이 아니다."""

    def __init__(self, reply) -> None:
        self.reply = reply
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return self.reply(req, json.loads(req.content), len(self.requests))


def user_message(sent: dict[str, Any]) -> dict[str, Any]:
    return json.loads(sent["messages"][1]["content"])


def kind_of(sent: dict[str, Any]) -> str:
    keys = user_message(sent)["output_schema"]["properties"]
    return "goal" if "task" in keys else "design" if "picks" in keys else "hypotheses"


def ollama_stream(text: str, *, done: bool = True, reason: str = "stop") -> httpx.Response:
    lines = [json.dumps({"message": {"content": text[i : i + 40]}, "done": False}) for i in range(0, len(text), 40)]
    if done:
        lines.append(
            json.dumps(
                {
                    "message": {"content": ""},
                    "done": True,
                    "done_reason": reason,
                    "prompt_eval_count": 100,
                    "eval_count": 20,
                }
            )
        )
    return httpx.Response(200, text="\n".join(lines) + "\n")


def good(sent: dict[str, Any], value: Any = 10, option: str | None = None) -> str:
    """활성 구성의 실제 약점(검색 결과 수)을 고르는 답."""
    kind, content = kind_of(sent), user_message(sent)["data"]
    if kind == "goal":
        return json.dumps(
            {"task": "general", "priority": "quality", "constraints": [], "risks": [], "rationale": "규정 검색"}
        )
    if kind == "design":
        return json.dumps({"picks": [{"candidate": content["candidates"][0]["id"], "reason": "기준과 비교"}]})
    menu = {o.get("parameter") or o["technique"]: o["id"] for o in content["options"]}
    case = content["failures"][0]
    change = {"option": option or menu["k"], "value": value}
    return json.dumps(
        {
            "hypotheses": [
                {"statement": "후보 부족", "stage": case["stage"], "cases": [case["ref"]], "changes": [change]}
            ]
        }
    )


def use(monkeypatch: pytest.MonkeyPatch, reply) -> Model:
    model = Model(reply)
    monkeypatch.setattr(research_models, "TRANSPORT", httpx.MockTransport(model))
    return model


def test_model_plan_is_structured_streamed_and_sends_no_gold(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    model = use(monkeypatch, lambda req, sent, n: ollama_stream(good(sent)))
    run = study(client, app, x, planner=OLLAMA)
    assert run["status"] == "awaiting_approval", run["reason"]
    assert steps(run, "goal")[0]["source"] == steps(run, "design")[0]["source"] == "local"
    sent = [json.loads(r.content) for r in model.requests]
    assert all(b["stream"] and b["format"]["type"] == "object" for b in sent)
    assert run["usage"] == {
        "model_calls": len(sent),
        "external_calls": 0,
        "tokens_in": 100 * len(sent),
        "tokens_out": 20 * len(sent),
        "cost": 0,
    }
    text = "\n".join(b["messages"][1]["content"] for b in sent)
    for q in QUESTIONS:
        for g in q["gold_quotes"]:
            assert g["quote"] not in text  # 정답 근거 원문을 보내지 않는다


def test_model_choice_is_tested_but_measurement_decides(client: TestClient, app, monkeypatch):
    """모델이 고른 변경을 실제로 재고, 나아지지 않으면 모델 말과 상관없이 채택하지 않는다."""
    x = setup(client, app)

    def reply(req, sent, n):
        return ollama_stream(good(sent, value=7 if kind_of(sent) == "hypotheses" else None))

    use(monkeypatch, reply)
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    tested = [h for h in run["hypotheses"] if h["source"] == "local"]
    assert tested and tested[0]["changes"][0]["parameter"] == "k" and tested[0]["changes"][0]["after"] == 7
    assert tested[0]["outcome"] in ("unchanged", "improved", "rejected") and tested[0]["evaluation_id"]
    row = next(c for c in run["rounds"][1]["candidates"] if c["hypothesis"] == tested[0]["id"])
    assert row["outcome"] == tested[0]["outcome"] and row["executed"] == 12


@pytest.mark.parametrize(
    ("option", "value", "problem"),
    [
        ("k", 9999, "범위"),
        ("k", True, "숫자"),
        ("k", "rm -rf", "숫자"),
        ("k", float("inf"), "숫자"),
        ("k", 10**400, "범위"),
    ],
)
def test_out_of_range_change_is_not_run(client: TestClient, app, monkeypatch, option, value, problem):
    x = setup(client, app)
    use(monkeypatch, lambda req, sent, n: ollama_stream(good(sent, value=value)))
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    bad = next(h for h in run["hypotheses"] if h["source"] == "local")
    assert bad["outcome"] == "invalid" and problem in bad["problem"] and bad["changes"] == []
    assert steps(run, "hypotheses")[0]["source"] == "rules"  # 쓸 수 있는 가설이 없으면 규칙으로 이어 간다


def test_unusable_change_and_wrong_language_are_repaired_once(client: TestClient, app, monkeypatch):
    x = setup(client, app)

    def reply(req, sent, n):
        first = len(sent["messages"]) == 2
        kind = kind_of(sent)
        answer = json.loads(good(sent, value=9999 if first and kind == "hypotheses" else 8))
        if first and kind == "goal":
            answer["rationale"] = "检索效果"
        return ollama_stream(json.dumps(answer))

    model = use(monkeypatch, reply)
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    assert steps(run, "goal")[0]["detail"]["rationale"] == "규정 검색"
    fixes = [json.loads(q.content)["messages"][-1]["content"] for q in model.requests[1::3]]
    assert "한국어" in fixes[0]
    tested = next(h for h in run["hypotheses"] if h["source"] == "local")
    assert tested["outcome"] != "invalid" and tested["changes"][0]["after"] == 8


def test_injected_instructions_cannot_add_actions(client: TestClient, app, monkeypatch):
    """모델이 자료 속 지시를 따라 목록 밖 행동을 내놓아도 규격에서 거절된다."""
    x = setup(client, app)

    def reply(req, sent, n):
        answer = json.loads(good(sent))
        if kind_of(sent) == "hypotheses":
            answer["hypotheses"][0]["changes"] = [{"option": "activate", "value": "now"}]
            answer["run"] = "curl http://example.com"
        return ollama_stream(json.dumps(answer))

    use(monkeypatch, reply)
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    step = steps(run, "hypotheses")[0]
    assert step["source"] == "rules" and step["model"]["error"]["code"] == "MODEL_OUTPUT_INVALID"
    assert active(client, x) == x["vid"]


FAILURES = {
    "429": (lambda: httpx.Response(429, headers={"Retry-After": "1"}), "LLM_RATE_LIMIT", 3),
    "500": (lambda: httpx.Response(500), "LLM_HTTP", 3),
    "400": (lambda: httpx.Response(400), "LLM_HTTP", 1),
    "잘못된 JSON": (lambda: ollama_stream("{이건 JSON이 아님"), "MODEL_OUTPUT_INVALID", 2),
    "잘린 답": (lambda: ollama_stream('{"task": "general"', reason="length"), "MODEL_OUTPUT_INVALID", 2),
    "끊긴 응답": (lambda: ollama_stream("{", done=False), "LLM_STREAM_INTERRUPTED", 3),
}


@pytest.mark.parametrize("name", FAILURES)
def test_model_failures_fall_back_to_rules(client: TestClient, app, monkeypatch, name: str):
    reply, expected, calls = FAILURES[name]
    x = setup(client, app)
    use(monkeypatch, lambda req, sent, n: reply())
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1, "max_model_calls": 30})
    goal = steps(run, "goal")[0]
    assert goal["source"] == "rules" and not goal["model"]["used"]
    assert goal["model"]["error"]["code"] == expected and len(goal["model"]["calls"]) == calls
    assert run["status"] == "awaiting_approval"  # 모델이 없어도 실측과 추천은 끝까지 간다


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_timeout_and_connection_errors_are_reported(client: TestClient, app, monkeypatch, error):
    x = setup(client, app)

    def reply(req, sent, n):
        raise error("재현")

    use(monkeypatch, reply)
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    want = "LLM_TIMEOUT" if error is httpx.ReadTimeout else "LLM_UNREACHABLE"
    assert steps(run, "goal")[0]["model"]["error"]["code"] == want


def test_call_timeout_setting_is_used(client: TestClient, app, monkeypatch):
    """로컬 CPU 모델은 한 번에 1분 넘게 걸린다. 사용자가 정한 제한이 60초로 줄어들면 안 된다."""
    x = setup(client, app)
    model = use(monkeypatch, lambda req, sent, n: ollama_stream(good(sent)))
    study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1, "call_timeout_s": 300})
    assert 290 < model.requests[0].extensions["timeout"]["read"] <= 300.001


def test_retry_then_success_and_repair_once(client: TestClient, app, monkeypatch):
    x = setup(client, app)

    def reply(req, sent, n):
        if n == 1:
            return httpx.Response(429)
        if n == 2:
            return ollama_stream('{"task": "없는 분류"}')
        return ollama_stream(good({"messages": sent["messages"][:2]}))

    model = use(monkeypatch, reply)
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    goal = steps(run, "goal")[0]
    assert goal["source"] == "local" and [c["status"] for c in goal["model"]["calls"]] == [
        "LLM_RATE_LIMIT",
        "MODEL_OUTPUT_INVALID",
        "ok",
    ]
    assert len(json.loads(model.requests[2].content)["messages"]) == 4  # 틀린 답과 이유를 함께 보낸다


def test_model_call_limit_counts_retries(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    model = use(monkeypatch, lambda req, sent, n: httpx.Response(500))
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1, "max_model_calls": 2})
    assert len(model.requests) == 2 == run["usage"]["model_calls"]
    assert steps(run, "design")[0]["model"]["error"]["code"] == "MODEL_CALL_LIMIT"


def test_call_limit_holds_across_rounds(client: TestClient, app, monkeypatch):
    """라운드가 바뀔 때 호출 수가 되돌아가면 한도를 넘겨 부르게 된다."""
    x = setup(client, app)
    model = use(monkeypatch, lambda req, sent, n: ollama_stream(good(sent, value=5 + n)))
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 3, "max_evaluations": 24, "max_model_calls": 3})
    assert len(model.requests) == 3 == run["usage"]["model_calls"]


def test_call_saved_before_crash_counts_as_unknown(client: TestClient, app, monkeypatch):
    """목적 분석 호출 뒤 앱이 꺼져도 호출 수와 비용이 0으로 돌아가지 않는다."""
    x = setup(client, app)

    class Crash(BaseException):
        pass

    def reply(req, sent, n):
        if n == 2:
            raise Crash
        return ollama_stream(good(sent))

    model = use(monkeypatch, reply)
    run = data(client.post(f"{x['base']}/research", json=body(x, planner=OLLAMA, limits={"max_model_calls": 4})))
    with pytest.raises(Crash):
        drain(app)
    jobs.mark_interrupted(app.state.db)
    url = f"{x['base']}/research/{run['id']}"
    stopped = data(client.get(url))
    assert stopped["status"] == "interrupted" and stopped["usage"]["model_calls"] == 2
    data(client.post(f"{url}:resume"))
    drain(app)
    assert len(model.requests) <= 4 and data(client.get(url))["usage"]["model_calls"] == len(model.requests)


def test_cancel_during_stream_discards_reply(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    run_id: list[str] = []

    def reply(req, sent, n):
        data(client.post(f"{x['base']}/research/{run_id[0]}:cancel"))
        return ollama_stream(good(sent))

    model = use(monkeypatch, reply)
    run_id.append(data(client.post(f"{x['base']}/research", json=body(x, planner=OLLAMA)))["id"])
    drain(app)
    run = data(client.get(f"{x['base']}/research/{run_id[0]}"))
    assert run["status"] == "cancelled" and len(model.requests) == 1
    assert [s["kind"] for s in run["steps"]] == ["finish"]


def test_too_long_input_is_not_sent(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    monkeypatch.setattr(research_models, "CONTEXT_TOKENS", research_models.MAX_TOKENS + 50)
    model = use(monkeypatch, lambda req, sent, n: ollama_stream(good(sent)))
    run = study(client, app, x, planner=OLLAMA, limits={"max_rounds": 1})
    assert not model.requests and steps(run, "goal")[0]["model"]["error"]["code"] == "MODEL_INPUT_TOO_LONG"


# ---------------------------------------------------------------- 외부 제공자: 차단·예산·정산(고정 응답)

NEBIUS = {
    "id": "nebius",
    "kind": "openai_compat",
    "base_url": "https://api.tokenfactory.nebius.com/v1",
    "api_key_env": "NEBIUS_API_KEY",
    "enabled": True,
}
PRICE = {
    "provider_kind": "openai_compat",
    "model": "fixture",
    "input_per_1k": 0.1,
    "output_per_1k": 0.2,
    "updated_at": "2026-12-24",
}
EXTERNAL = {"kind": "provider", "provider_id": "nebius", "model": "fixture"}


def configure(app, *, transfer: str = "ask", price: bool = True, limit: float = 1000, provider: Any = None) -> None:
    with app.state.db.session() as s:
        for section, value in {
            "providers": {"items": [provider or NEBIUS]},
            "security": {"external_transfer": transfer},
            "pricing": {"items": [PRICE] if price else []},
            "budget": {"app_limit": limit},
        }.items():
            s.merge(AppSetting(section=section, value=value))


def sse(text: str, *, usage: bool = True) -> httpx.Response:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}"]
    lines.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}")
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 100}})}")
    return httpx.Response(200, text="\n\n".join([*lines, "data: [DONE]", ""]))


def budgeted(client: TestClient, app, x: dict[str, str]) -> None:
    data(client.patch(f"/api/v1/projects/{x['pid']}", json={"budget_limit": 500}))


def test_external_planner_is_blocked_by_default(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    model = use(monkeypatch, lambda req, sent, n: sse("{}"))
    monkeypatch.setenv("NEBIUS_API_KEY", "test-value")  # check-secrets: allow
    configure(app, transfer="block")
    listed = {p.get("provider_id") or p["kind"]: p for p in data(client.get("/api/v1/research-planners"))}
    assert listed["nebius"]["source"] == "external" and listed["nebius"]["reason"] == "EXTERNAL_BLOCKED"
    pre_body = {k: v for k, v in body(x, planner=EXTERNAL, limits={"max_cost": 100}).items() if k != "confirmed"}
    blocked = data(client.post(f"{x['base']}/research:preflight", json=pre_body))
    assert not blocked["ready"] and blocked["blocker"]
    assert not client.post(
        f"{x['base']}/research", json=body(x, planner=EXTERNAL, limits={"max_cost": 100}, confirm_cost=True)
    ).is_success
    configure(app, price=False)
    budgeted(client, app, x)
    assert not data(client.post(f"{x['base']}/research:preflight", json=pre_body))["ready"]  # 단가를 모르면 막는다
    assert not model.requests


@pytest.mark.usefixtures("steady_clock")
def test_external_contract_reserves_settles_and_stops_at_budget(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    monkeypatch.setenv("NEBIUS_API_KEY", "test-value")  # check-secrets: allow
    configure(app)
    budgeted(client, app, x)
    model = use(monkeypatch, lambda req, sent, n: sse(good(sent)))
    url, planner = f"{x['base']}/research", {"planner": EXTERNAL}
    assert code(client.post(url, json=body(x, **planner, confirm_cost=True))) == "RESEARCH_COST_REQUIRED"
    assert (
        code(client.post(url, json=body(x, **planner, limits={"max_cost": 900}, confirm_cost=True)))
        == "BUDGET_EXCEEDED"
    )
    assert code(client.post(url, json=body(x, **planner, limits={"max_cost": 100}))) == "COST_CONFIRM_REQUIRED"
    assert not model.requests
    run = study(client, app, x, **planner, limits={"max_cost": 100, "max_rounds": 1}, confirm_cost=True)
    sent = [json.loads(r.content) for r in model.requests]
    assert sent and all(b["response_format"]["json_schema"]["strict"] and b["stream"] for b in sent)
    assert all(r.headers["authorization"] == "Bearer test-value" for r in model.requests)  # check-secrets: allow
    # 토큰 1000 × 0.1/1k + 100 × 0.2/1k = 0.12원씩
    assert run["usage"]["cost"] == pytest.approx(0.12 * len(sent)) and run["usage"]["external_calls"] == len(sent)
    assert steps(run, "goal")[0]["source"] == "external"
    call = steps(run, "goal")[0]["model"]["calls"][0]
    assert call["price_version"].startswith("2026-12-24#") and call["reservation_id"]
    with app.state.db.session() as s:
        assert {b.state for b in s.scalars(select(BudgetReservation))} == {"settled"}

    # 한 번의 예약보다 작은 한도에서는 보내지 않고 규칙으로 이어 간다
    before = len(model.requests)
    data(client.post(f"{url}/{run['id']}:approve", json={"confirmed": True, "accept_unreviewed": True}))
    small = study(client, app, x, **planner, limits={"max_cost": 0.01, "max_rounds": 1}, confirm_cost=True)
    assert len(model.requests) == before and small["usage"]["model_calls"] == 0 and small["usage"]["cost"] == 0
    assert steps(small, "goal")[0]["source"] == "rules" and steps(small, "goal")[0]["model"]["error"]


def test_cost_limit_covers_every_call_in_a_step(client: TestClient, app, monkeypatch):
    """목적 분석에 쓴 비용이 같은 단계의 설계 호출 한도에서 빠져야 한다."""
    x = setup(client, app)
    monkeypatch.setenv("NEBIUS_API_KEY", "test-value")  # check-secrets: allow
    configure(app)
    budgeted(client, app, x)

    def reply(req, sent, n):
        text = f"data: {json.dumps({'choices': [{'delta': {'content': good(sent)}, 'finish_reason': 'stop'}]})}"
        usage = f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 11000, 'completion_tokens': 0}})}"
        return httpx.Response(200, text="\n\n".join([text, usage, "data: [DONE]", ""]))

    model = use(monkeypatch, reply)
    run = study(client, app, x, planner=EXTERNAL, limits={"max_cost": 1.2, "max_rounds": 1}, confirm_cost=True)
    assert len(model.requests) == 1 and run["usage"]["cost"] == pytest.approx(1.1)
    assert steps(run, "design")[0]["source"] == "rules"


def test_unknown_usage_is_unmeasured_and_stops_spending(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    monkeypatch.setenv("NEBIUS_API_KEY", "test-value")  # check-secrets: allow
    configure(app)
    budgeted(client, app, x)
    model = use(monkeypatch, lambda req, sent, n: sse(good(sent), usage=False))
    run = study(client, app, x, planner=EXTERNAL, limits={"max_cost": 100, "max_rounds": 1}, confirm_cost=True)
    assert len(model.requests) == 1  # 비용을 모르면 남은 한도를 0으로 본다
    assert run["usage"]["cost"] is None and run["usage"]["tokens_in"] is None  # 0원이 아니라 미측정


def test_adapter_without_streaming_is_rejected_before_call(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    configure(app, provider={**NEBIUS, "id": "claude", "kind": "anthropic"})
    planner = {"kind": "provider", "provider_id": "claude", "model": "fixture"}
    model = use(monkeypatch, lambda req, sent, n: sse("{}"))
    run = client.post(f"{x['base']}/research", json=body(x, planner=planner, confirm_cost=True))
    assert code(run) == "CAPABILITY_UNSUPPORTED" and not model.requests


# ---------------------------------------------------------------- 진단


def test_diagnose_internal_evaluation_reads_only(client: TestClient, app):
    x = setup(client, app)
    ev = data(
        client.post(
            f"{x['base']}/evaluations", json={"dataset_id": x["dev"], "split": "dev", "mode": "retrieve", "k": 5}
        )
    )
    drain(app)
    with app.state.db.session() as s:
        before = len(s.scalars(select(EvaluationRow.id)).all())
    url = f"{x['base']}/research:diagnose"
    run = data(client.post(url, json={"evaluation_id": ev["evaluation_id"], "planner": {"kind": "mock"}}))
    drain(app)
    run = data(client.get(f"{x['base']}/research/{run['id']}"))
    assert run["status"] == "completed" and run["hypotheses"]
    assert all(h["outcome"] == "untested" and h["basis"] == "observed" for h in run["hypotheses"])
    with app.state.db.session() as s:
        assert len(s.scalars(select(EvaluationRow.id)).all()) == before  # 새 평가를 만들지 않는다
    assert client.post(url, json={"evaluation_id": "eval_missing"}).status_code == 404


def test_external_rag_causes_stay_hypotheses():
    row = {
        "id": "r1",
        "case_id": "c1",
        "seq": 1,
        "failed": False,
        "cause": "retrieval_miss",
        "answer_status": "answered",
        "values": {
            "answer_exact_match": {"status": "scored", "value": 0.0},
            "recall": {"status": "unsupported", "value": None},
        },
        "diagnosis": {},
    }
    found = research_plan.failures([row], ["recall", "answer_exact_match"], "answer", None)
    assert found["external"] and found["cases"][0]["stage"] == "unknown"
    assert found["cases"][0]["cause"] is None and found["cases"][0]["basis"] == "unobserved"
    statements = research_plan.rule_statements(found, ["unknown"])
    assert "원인 미관측" in statements[0]["statement"]


# ---------------------------------------------------------------- 변경 목록


def test_options_never_offer_provider_model_or_data_scope(client: TestClient, app):
    x = setup(
        client, app, answer={"id": "ans", "type": "answer.llm", "params": {"provider_id": "ollama", "model": "m"}}
    )
    versions = data(client.get(f"{x['base']}/pipelines/default/versions"))
    spec = next(v["spec"] for v in versions if v["active"])
    menu = research_plan.options(spec, "answer", 5, ["retrieval", "generation"])
    names = {o.get("parameter") for o in menu}
    assert {"evidence_k", "prompt_profile"} <= names
    assert not names & {"provider_id", "model", "snapshot_id", "filters", "embedder"}
    assert len({o["id"] for o in menu}) == len(menu)
    pick = next(o for o in menu if o.get("parameter") == "evidence_k")
    h = R.HypothesisOut(statement="s", stage="retrieval", cases=["C1"], changes=[R.Change(option=pick["id"], value=2)])
    with pytest.raises(ValueError, match="다른 단계"):
        research_plan.apply(spec, h, menu, 5)


def test_rule_candidates_follow_failure_type():
    pool = [{"technique": t} for t in ("query.context", "query.expand", "rerank.lexical")] + [{"label": "k"}]

    def order(recall: float) -> list[str]:
        evidence = {"cases": [{"stage": "retrieval", "scores": {"recall": recall}}]}
        return [c.get("technique", "값") for c in research_plan.order_techniques(evidence, pool)]

    assert order(1.0) == ["rerank.lexical", "값", "query.expand", "query.context"]
    assert order(0.0)[0] == "query.expand" and order(0.0)[-1] == "query.context"


# ---------------------------------------------------------------- 스트리밍 어댑터


def test_stream_refuses_partial_or_unsupported_replies():
    cfg = llm.ProviderConfig("ollama", "http://127.0.0.1:11434", "m")
    message = [{"role": "user", "content": "q"}]

    def send(response: httpx.Response, **kwargs: Any) -> llm.LLMReply:
        return llm.stream(cfg, message, transport=httpx.MockTransport(lambda r: response), **kwargs)

    reply = send(ollama_stream("답변"), context_tokens=4096)
    assert (reply.text, reply.tokens_in, reply.tokens_out, reply.finish) == ("답변", 100, 20, "stop")
    for response, expected in (
        (ollama_stream("반", done=False), "LLM_STREAM_INTERRUPTED"),
        (httpx.Response(200, text='{"error": "boom"}\n'), "LLM_HTTP"),
        (httpx.Response(200, text="json 아님\n"), "LLM_RESPONSE_INVALID"),
    ):
        with pytest.raises(llm.LLMError) as e:
            send(response)
        assert e.value.code == expected
    with pytest.raises(llm.LLMError) as e:
        send(ollama_stream("답"), cancel=lambda: True)
    assert e.value.code == "LLM_CANCELLED"
    with pytest.raises(llm.LLMError) as e:
        llm.stream(llm.ProviderConfig("anthropic", "https://x.example.com", "m"), message)
    assert e.value.code == "CAPABILITY_UNSUPPORTED"


def test_keep_alive_lines_do_not_hide_cancel_or_timeout():
    """SSE 주석만 계속 오는 제공자에게 작업이 붙잡히지 않는다."""
    calls = 0

    class Endless(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal calls
            while calls < 1000:
                calls += 1
                yield b": keep-alive\n\n"

    cfg = llm.ProviderConfig("openai_compat", "https://api.example.com/v1", "m", "RS_TEST_KEY", timeout=1)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, stream=Endless()))
    with pytest.MonkeyPatch.context() as m:
        m.setenv("RS_TEST_KEY", "test-value")  # check-secrets: allow
        with pytest.raises(llm.LLMError) as e:
            llm.stream(cfg, [{"role": "user", "content": "q"}], transport=transport, cancel=lambda: calls > 3)
    assert e.value.code == "LLM_CANCELLED" and calls < 10


@pytest.mark.parametrize(
    ("status", "retryable", "rejected"),
    [(400, False, True), (404, False, True), (408, True, False), (500, True, False)],
)
def test_http_error_facts(status: int, retryable: bool, rejected: bool):
    """4xx는 생성 전에 거절된 것이라 예약을 풀지만, 408과 5xx는 과금 여부를 몰라 예약을 유지한다."""
    cfg = llm.ProviderConfig("ollama", "http://127.0.0.1:11434", "m")
    with pytest.raises(llm.LLMError) as e:
        llm.chat(cfg, [], transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    assert (e.value.retryable, e.value.rejected) == (retryable, rejected)


# ---------------------------------------------------------------- 보관·마이그레이션


def test_backup_restores_research_with_new_ids(client: TestClient, app):
    x = setup(client, app)
    run = study(client, app, x)
    raw = client.post(f"/api/v1/projects/{x['pid']}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    listed = data(client.get(f"/api/v1/projects/{new}/research"))
    assert len(listed) == 1 and listed[0]["id"] != run["id"] and listed[0]["status"] == run["status"]
    copied = data(client.get(f"/api/v1/projects/{new}/research/{listed[0]['id']}"))
    assert len(copied["steps"]) == len(run["steps"])
    assert copied["recommended_version_id"] not in (None, run["recommended_version_id"])
    versions = {v["id"] for v in data(client.get(f"/api/v1/projects/{new}/pipelines/default/versions"))}
    assert copied["recommended_version_id"] in versions
    assert {c["version_id"] for r in copied["rounds"] for c in r["candidates"]} <= versions


def test_backup_of_stopped_research_does_not_resume_elsewhere(client: TestClient, app):
    """앱이 꺼져 멈춘 연구를 백업하면, 가져온 쪽에서는 취소된 이력으로만 남는다."""
    x = setup(client, app)
    run = data(client.post(f"{x['base']}/research", json=body(x)))
    assert client.post(f"/api/v1/projects/{x['pid']}:export-project").status_code == 423  # 작업 중에는 백업하지 않는다
    with app.state.db.session() as s:
        for job in s.scalars(select(Job).where(Job.status.in_(("queued", "running")))):
            job.status = "interrupted"
    assert data(client.get(f"{x['base']}/research/{run['id']}"))["status"] == "interrupted"
    raw = client.post(f"/api/v1/projects/{x['pid']}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    copied = data(client.get(f"/api/v1/projects/{new}/research"))[0]
    assert copied["status"] == "cancelled"
    assert code(client.post(f"/api/v1/projects/{new}/research/{copied['id']}:resume")) == "RESEARCH_RESUME_BLOCKED"


def test_migration_0023_round_trip(db_url: str):
    from rag_studio.storage.db import Database, Project

    upgrade(db_url, "0022")
    db = Database(db_url)
    try:
        assert not inspect(db.engine).has_table(ResearchRunRow.__tablename__)
        upgrade(db_url)
        with db.session() as s:
            s.add(Project(id="prj_old", name="기존"))
            s.flush()
            s.add(
                ResearchRunRow(
                    id="res_1", project_id="prj_old", kind="improve", status="completed", config={}, state={}
                )
            )
            s.flush()
            s.add(ResearchStepRow(id="rst_1", project_id="prj_old", run_id="res_1", seq=1, kind="goal", source="rules"))
        downgrade(db_url, "0022")
        assert not inspect(db.engine).has_table(ResearchStepRow.__tablename__)
        upgrade(db_url)
        with db.session() as s:
            assert s.scalars(select(Project.name).where(Project.id == "prj_old")).all() == ["기존"]
            assert s.scalars(select(ResearchRunRow)).all() == []
    finally:
        db.engine.dispose()
        downgrade(db_url)


def test_phase_job_cannot_be_retried_outside_research(client: TestClient, app):
    x = setup(client, app)
    run = study(client, app, x)
    with app.state.db.session() as s:
        job = s.scalars(select(Job).where(Job.kind == research.STEP_JOB)).first()
        assert job is not None
        job.status, jid = "failed", job.id
    assert code(client.post(f"/api/v1/jobs/{jid}:retry")) == "JOB_NOT_RETRYABLE"
    assert run["status"] == "awaiting_approval"
