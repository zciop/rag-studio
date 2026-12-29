"""P5-06: 저장된 연구 기록에서 분모·회귀·비용·한계·재현 조건을 되살리고, 재현 명령을 실제로 실행한다."""

from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import MetaData, select

from rag_studio import replay as cli
from rag_studio.application import adoption, evaluations, replay
from rag_studio.runtime import llm
from rag_studio.settings import Settings
from rag_studio.storage.models_data import (
    CaseResultRow,
    Document,
    EvaluationRow,
    PipelineVersion,
    ResearchRunRow,
    ResearchStepRow,
    Snapshot,
    utcnow,
)

from .test_research import active, app, body, client, code, data, drain, no_outside_network, setup, study  # noqa: F401


@pytest.fixture
def world(client, app):  # noqa: F811
    x = setup(client, app)
    run = study(client, app, x)
    return {**x, "run": run, "url": f"{x['base']}/research/{run['id']}"}


def dump(app) -> dict[str, list[Any]]:  # noqa: F811
    meta = MetaData()
    with app.state.db.engine.connect() as c:
        meta.reflect(c)
        return {t.name: sorted(map(repr, c.execute(select(t)))) for t in meta.sorted_tables}


def codes(found: dict[str, Any]) -> set[str]:
    return {b["code"] for b in found["reproduce"]["blockers"]}


def test_denominators_come_from_the_stored_cases(client, app, world):  # noqa: F811
    got = data(client.get(f"{world['url']}/replay"))
    first = world["run"]["rounds"][0]
    assert {e["evaluation_id"] for e in got["evaluations"]} == {
        c["evaluation_id"] for r in world["run"]["rounds"] for c in r["candidates"]
    }
    base = next(e for e in got["evaluations"] if e["role"] == "baseline")
    recorded = next(c for c in first["candidates"] if c["outcome"] == "baseline")
    assert (base["executed"], base["total"]) == (12, 12) and base["matches_record"] is True
    with app.state.db.session() as s:
        rows = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == base["evaluation_id"])))
        assert base["result_sha256"] == adoption.result_sha256(rows)
    for m, v in base["metrics"].items():
        states = [r.values[m]["status"] for r in rows if m in r.values]
        assert v["scored"] == states.count("scored") and v["excluded"] == states.count("excluded")
        assert v["value"] == recorded["metrics"][m]["value"]
    assert got["regressions"]["compared"] == 12 and got["regressions"]["improved"] > 0
    assert got["regressions"]["worsened"] == len(got["regressions"]["cases"])
    assert got["cost"]["evaluations"] == 0 and got["cost"]["planner"]["external_calls"] == 0
    assert {"SMALL_SAMPLE", "DEV_ONLY", "RETRIEVAL_ONLY", "NOT_REVIEWED_SEPARATELY"} <= set(got["caveats"])
    assert got["reproduce"]["possible"] and base["reproduction"]["code_sha256"]


def test_a_changed_case_record_is_reported_not_hidden(client, app, world):  # noqa: F811
    base = data(client.get(f"{world['url']}/replay"))["pair"]["baseline"]
    with app.state.db.session() as s:
        s.delete(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == base)).first())
    got = data(client.get(f"{world['url']}/replay"))
    row = next(e for e in got["evaluations"] if e["evaluation_id"] == base)
    assert (row["executed"], row["total"]) == (11, 12) and row["result_sha256"] is None
    assert row["matches_record"] is False and {"INCOMPLETE", "RECORD_MISMATCH"} <= set(got["caveats"])
    assert got["regressions"] is None and codes(got) == {"NOT_FINISHED"}


def test_reading_writes_nothing_and_calls_no_model(client, app, world, monkeypatch):  # noqa: F811
    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("조회 중 실행")

    monkeypatch.setattr(evaluations, "run_case", boom)
    monkeypatch.setattr(llm, "stream", boom)
    monkeypatch.setattr(llm, "chat", boom)
    before = dump(app)
    for path in ("", "/replay", "/human-review"):
        data(client.get(world["url"] + path))
    data(client.get(f"{world['base']}/research?q=연차&status=awaiting_approval"))
    assert dump(app) == before


def test_missing_values_stay_missing(client, app, world):  # noqa: F811
    with app.state.db.session() as s:
        for ev in s.scalars(select(EvaluationRow)):
            ev.preflight = {k: v for k, v in ev.preflight.items() if k not in ("reproduction", "budget_scope_version")}
    got = data(client.get(f"{world['url']}/replay"))
    assert got["cost"]["evaluations"] is None and "COST_UNKNOWN" in got["caveats"]
    assert all(e["reproduction"] is None and e["cost"] is None for e in got["evaluations"])
    assert got["reproduce"]["notes"] == ["NO_CONDITIONS_RECORD"]


def test_rerun_gives_the_same_result_and_keeps_the_active_setup(client, app, world):  # noqa: F811
    before = active(client, world)
    started = data(client.post(f"{world['url']}:rerun"))
    assert [p["status"] for p in started["reruns"][0]["pairs"]] == ["running", "running"]
    assert len(data(client.post(f"{world['url']}:rerun"))["reruns"]) == 1  # 두 번 눌러도 한 번
    drain(app)
    pairs = data(client.get(f"{world['url']}/replay"))["reruns"][0]["pairs"]
    assert {p["role"] for p in pairs} == {"baseline", "candidate"}
    assert all(p["status"] == "done" and p["same"] and p["changed_cases"] == [] and p["same_code"] for p in pairs)
    assert active(client, world) == before
    assert data(client.get(world["url"]))["status"] == "awaiting_approval"
    # 결과가 달라지면 같다고 하지 않는다
    with app.state.db.session() as s:
        row = s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == pairs[0]["again"])).first()
        row.failed, changed = True, row.case_id
    pairs = data(client.get(f"{world['url']}/replay"))["reruns"][0]["pairs"]
    assert pairs[0]["same"] is False and pairs[0]["changed_cases"] == [changed] and pairs[1]["same"]


def test_deleted_sources_stay_visible_and_block_the_rerun(client, app, world):  # noqa: F811
    doc = data(client.get(f"{world['base']}/sources"))[0]
    with app.state.db.session() as s:
        s.get(Document, doc["id"]).deleted_at = utcnow()
    got = data(client.get(f"{world['url']}/replay"))
    assert got["sources"]["deleted"] == 1
    assert [d["name"] for d in got["sources"]["documents"] if d["deleted"]] == [doc["name"]]
    assert codes(got) == {"SOURCES_DELETED"} and got["reproduce"]["command"] is None
    assert got["evaluations"][0]["executed"] == 12  # 기록은 남는다
    row = data(client.get(f"{world['base']}/research"))[0]
    assert row["sources"]["deleted_names"] == [doc["name"]] and row["blockers"] == ["SOURCES_DELETED"]
    refused = client.post(f"{world['url']}:rerun")
    assert code(refused) == "REPLAY_BLOCKED"
    assert {b["code"] for b in refused.json()["error"]["details"]["blockers"]} == {"SOURCES_DELETED"}
    # 문서 기록까지 지워지면 이름을 지어내지 않고, 삭제됐다는 사실은 그대로 보인다
    with app.state.db.session() as s:
        s.get(Document, doc["id"]).deleted_at = None
        for snap in s.scalars(select(Snapshot)):
            snap.revision_ids = [*snap.revision_ids, "rev_gone"]
    got = data(client.get(f"{world['url']}/replay"))
    assert [d["name"] for d in got["sources"]["documents"] if d["deleted"]] == [None]
    assert "SOURCES_DELETED" in codes(got)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s, ev: setattr(ev, "split", "test"), "FINAL_TEST_ONCE"),
        (lambda s, ev: setattr(ev, "preflight", {**ev.preflight, "conditions": {"external": True}}), "EXTERNAL_SYSTEM"),
        (lambda s, ev: setattr(ev, "snapshot_id", "snap_none"), "SNAPSHOT_MISSING"),
        (
            lambda s, ev: setattr(
                ev, "preflight", {**ev.preflight, "conditions": {**ev.preflight["conditions"], "judge": {"model": "m"}}}
            ),
            "MODEL_CALL_NEEDED",
        ),
        (
            lambda s, ev: setattr(ev, "preflight", {**ev.preflight, "case_input_hashes": {ev.case_ids[0]: "x"}}),
            "CASES_CHANGED",
        ),
    ],
)
def test_every_reason_it_cannot_be_reproduced_is_kept(client, app, world, change, expected):  # noqa: F811
    eid = data(client.get(f"{world['url']}/replay"))["pair"]["candidate"]
    with app.state.db.session() as s:
        change(s, s.get(EvaluationRow, eid))
    got = data(client.get(f"{world['url']}/replay"))
    assert expected in {b["code"] for b in got["reproduce"]["blockers"] if b["evaluation_id"] == eid}
    assert code(client.post(f"{world['url']}:rerun")) == "REPLAY_BLOCKED"


def test_history_is_found_by_period_status_sources_and_failure(client, app, world):  # noqa: F811
    base = f"{world['base']}/research"
    diag = data(
        client.post(
            f"{base}:diagnose", json={"evaluation_id": data(client.get(f"{world['url']}/replay"))["pair"]["baseline"]}
        )
    )
    drain(app)
    rows = data(client.get(base))
    assert [r["id"] for r in rows] == [diag["id"], world["run"]["id"]]
    assert all(r["sources"]["seq"] == 1 and r["dataset"]["name"] and r["failures"]["total"] == 12 for r in rows)

    def ids(**params: str) -> list[str]:
        return [r["id"] for r in data(client.get(base, params=params))]

    assert ids(status="completed") == [diag["id"]] and ids(status="awaiting_approval") == [world["run"]["id"]]
    assert ids(until="2020-01-01T00:00:00Z") == [] and len(ids(since="2020-01-01T00:00:00+09:00")) == 2
    assert len(ids(snapshot=rows[0]["sources"]["snapshot_id"])) == 2 and ids(snapshot="none") == []
    cause = next(iter(rows[0]["failures"]["causes"]))
    assert diag["id"] in ids(cause=cause) and ids(cause="calculation") == []
    with app.state.db.session() as s:
        found = s.scalars(
            select(ResearchStepRow).where(ResearchStepRow.run_id == diag["id"], ResearchStepRow.kind == "evidence")
        )
        question = found.one().detail["cases"][0]["question"]
    assert diag["id"] in ids(q=question) and ids(q="없는말 zzz") == []
    assert code(client.get(base, params={"since": "어제"})) == "VALIDATION_ERROR"


def test_other_projects_cannot_read_it(client, app, world):  # noqa: F811
    other = data(client.post("/api/v1/projects", json={"name": "B"}))["id"]
    url = f"/api/v1/projects/{other}/research/{world['run']['id']}"
    for path in ("/replay", "/human-review", "/human-review/key?kind=study", "/human-review/forms/P-01"):
        assert client.get(url + path).status_code == 404
    assert client.post(f"{url}:rerun").status_code == 404
    assert data(client.get(f"/api/v1/projects/{other}/research")) == []


def test_a_run_that_measured_nothing_says_so(client, app, world):  # noqa: F811
    with app.state.db.session() as s:
        run = s.get(ResearchRunRow, world["run"]["id"])
        run.state = {
            k: v for k, v in run.state.items() if k not in ("origin_evaluation_id", "rounds", "recommended_version_id")
        }
    got = data(client.get(f"{world['url']}/replay"))
    assert got["evaluations"] == [] and codes(got) == {"NOTHING_MEASURED"} and not got["reproduce"]["possible"]
    assert got["cost"]["evaluations"] is None and got["regressions"] is None


# ---------------------------------------------------------------- 재현 명령


@pytest.fixture
def folder(tmp_path: Path):
    """앱의 기본 배치(데이터 폴더 안 app.db)에서 만든 연구."""
    from fastapi.testclient import TestClient

    from rag_studio.app import create_app
    from rag_studio.storage.migrate import upgrade

    settings = Settings(data_dir=tmp_path / "home", database_url="", run_worker=False)
    settings.data_dir.mkdir()
    upgrade(settings.database_url)
    made = create_app(settings)
    with TestClient(made) as c:
        x = setup(c, made)
        run = study(c, made, x)
        yield {
            "settings": settings,
            "app": made,
            "client": c,
            **x,
            "run": run,
            "url": f"{x['base']}/research/{run['id']}",
        }


def command_of(world: dict[str, Any]) -> list[str]:
    return shlex.split(data(world["client"].get(f"{world['url']}/replay"))["reproduce"]["command"])


def test_the_printed_command_really_reproduces_the_result(folder):
    words = command_of(folder)
    assert words[:3] == ["uv", "run", "python"]
    before = dump(folder["app"])
    env = {**os.environ, "RAG_STUDIO_DATA_DIR": str(folder["settings"].data_dir), "PYTHONUTF8": "1", "DATABASE_URL": ""}
    # uv가 고르는 파이썬이 지금 이 파이썬이다. 나머지 인자는 화면에 보이는 그대로 실행한다.
    done = subprocess.run([sys.executable, *words[3:]], env=env, capture_output=True, encoding="utf-8", timeout=300)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["status"] == "same" and {p["role"] for p in out["pairs"]} == {"baseline", "candidate"}
    stored = {
        e["evaluation_id"]: e["result_sha256"]
        for e in data(folder["client"].get(f"{folder['url']}/replay"))["evaluations"]
    }
    for p in out["pairs"]:
        assert p["result_sha256"] == [stored[p["original"]]] * 2
    assert dump(folder["app"]) == before  # 원래 데이터는 읽기만 한다


def test_the_command_reports_a_difference_and_a_block(folder, capsys):
    pid, rid = folder["pid"], folder["run"]["id"]
    pair = data(folder["client"].get(f"{folder['url']}/replay"))["pair"]
    with folder["app"].state.db.session() as s:
        row = s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == pair["baseline"])).first()
        kept, row.failed = row.failed, not row.failed
        rowid = row.id
    out = cli.run(folder["settings"], pid, rid)
    assert out["status"] == "different" and [p["same"] for p in out["pairs"]] == [False, True]
    with folder["app"].state.db.session() as s:
        s.get(CaseResultRow, rowid).failed = kept
        s.get(EvaluationRow, pair["candidate"]).split = "test"
    assert cli.run(folder["settings"], pid, rid)["blockers"][0]["code"] == "FINAL_TEST_ONCE"
    os.environ["RAG_STUDIO_DATA_DIR"], old = str(folder["settings"].data_dir), os.environ.get("RAG_STUDIO_DATA_DIR")
    try:
        assert cli.main(["--project", pid, "--run", "res_none"]) == 2
    finally:
        os.environ.pop("RAG_STUDIO_DATA_DIR") if old is None else os.environ.update(RAG_STUDIO_DATA_DIR=old)
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_waiting_jobs_are_not_run_in_the_copy(folder, monkeypatch):
    from rag_studio.application import jobs

    ran = []
    monkeypatch.setitem(jobs.HANDLERS, "snapshot.create", lambda ctx: ran.append(ctx.job_id))
    with folder["app"].state.db.session() as s:
        jobs.submit(s, folder["pid"], "snapshot.create", {})
    assert cli.run(folder["settings"], folder["pid"], folder["run"]["id"])["status"] == "same" and ran == []


def test_the_command_does_not_reveal_the_data_folder(folder):
    assert str(folder["settings"].data_dir) not in json.dumps(command_of(folder))


def test_answer_model_setups_are_never_rerun(client, app, world):  # noqa: F811
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, replay.sides(s.get(ResearchRunRow, world["run"]["id"]))["candidate"])
        ev.mode = "answer"
        version = s.get(PipelineVersion, ev.target)
        spec = copy.deepcopy(version.spec)
        spec["nodes"].append({"id": "llm", "type": "answer.llm", "params": {"provider_id": "p", "model": "m"}})
        version.spec = spec
    assert "MODEL_CALL_NEEDED" in codes(data(client.get(f"{world['url']}/replay")))
    assert code(client.post(f"{world['url']}:rerun")) == "REPLAY_BLOCKED"


def test_times_say_they_are_utc(client, world):  # noqa: F811
    got = data(client.get(f"{world['url']}/replay"))
    listed = data(client.get(f"{world['base']}/research"))[0]
    times = [got["created_at"], got["ended_at"], listed["created_at"], listed["ended_at"]]
    assert all(datetime.fromisoformat(x).utcoffset() == timedelta(0) for x in times)
