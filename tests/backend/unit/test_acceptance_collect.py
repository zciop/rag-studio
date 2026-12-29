"""v6 평가 짝·다시 실행 수집기: 같은 조건 평가만 견주고, 개발·생성 문항이나 같은 환경 재실행은 근거로 세지 않는다."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import acceptance_collect as collect
from rag_studio.application import acceptance_kits as kits
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Pipeline, PipelineVersion, ResearchRunRow, ResearchStepRow


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def version(client: TestClient, app, pid: str, top: int) -> str:
    spec = plsvc.guided_template(embedder="hash")
    for n in spec["nodes"]:
        if n["id"] == "fuse":
            n["params"]["top"] = top
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    return vid


def two_evaluations(client: TestClient, app) -> tuple[str, str, str]:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    drain(app)
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for c in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    ids = []
    for top in (3, 10):
        version(client, app, pid, top)
        r = client.post(f"/api/v1/projects/{pid}/evaluations", json={"dataset_id": did, "k": 5})
        assert r.status_code == 202, r.json()
        drain(app)
        ids.append(r.json()["data"]["evaluation_id"])
    return pid, ids[0], ids[1]


def body(kit: str, a: str, b: str, **kw: Any) -> dict[str, Any]:
    return {
        "kit": kit,
        "baseline_evaluation_id": a,
        "candidate_evaluation_id": b,
        "source": "independent",
        "collected_by": "검토자",
        "collected_at": "2026-12-29",
        **kw,
    }


def test_pair_builds_per_case_records_and_downgrades_dev_questions(app):
    client = TestClient(app)
    pid, a, b = two_evaluations(client, app)
    with app.state.db.session() as s:
        out = collect.evaluations_pair(s, pid, body("B03", a, b))
    assert out["records"] and all(set(r) >= {"case_id", "baseline", "candidate"} for r in out["records"])
    assert out["source"] != "independent" and out["collector"]["notes"]  # 잠근 test 문항이 아니다
    assert kits.score(out)["verdict"] in ("NOT_EVIDENCE", "TOO_FEW")
    r = client.post(f"/api/v1/projects/{pid}/acceptance:collect-pair", json=body("D01", a, b))
    assert r.status_code == 200 and r.json()["data"]["kit"] == "D01"


def test_pair_refuses_same_or_mismatched_evaluations(app):
    client = TestClient(app)
    pid, a, b = two_evaluations(client, app)
    with app.state.db.session() as s:
        with pytest.raises(kits.KitError) as err:
            collect.evaluations_pair(s, pid, body("B03", a, a))
        assert err.value.code == "PAIR_INVALID"
        with pytest.raises(kits.KitError) as err:
            collect.evaluations_pair(s, pid, body("A02", a, b))
        assert err.value.code == "KIT_UNKNOWN"
        with pytest.raises(kits.KitError):
            collect.evaluations_pair(s, pid, body("B03", a, "ev_missing"))
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.post(f"/api/v1/projects/{other}/acceptance:collect-pair", json=body("B03", a, b)).status_code == 422


def test_cost_kits_skip_cases_without_measured_cost(app):
    client = TestClient(app)
    pid, a, b = two_evaluations(client, app)
    with app.state.db.session() as s:
        out = collect.evaluations_pair(s, pid, body("D09", a, b, source="sample"))
    # 검색만 한 평가에도 토큰 0이 측정돼 있으면 기록이 생기고, 유료 호출이 없으니 승인 우회도 없다.
    assert all(r["approval_bypass"] is False for r in out["records"])


def test_restore_checks_follow_rollback_records(app):
    client = TestClient(app)
    pid, _a, _b = two_evaluations(client, app)
    with app.state.db.session() as s:
        pipe = s.query(Pipeline).filter(Pipeline.project_id == pid).one()
        versions = (
            s.query(PipelineVersion).filter(PipelineVersion.pipeline_id == pipe.id).order_by(PipelineVersion.seq).all()
        )  # noqa: E501
        first, second = versions[0].id, versions[-1].id
        adoption = {"status": "rolled_back", "previous_version_id": first, "active_version_id": second}
        s.add(
            ResearchRunRow(
                id="res_ok",
                project_id=pid,
                kind="improve",
                status="rolled_back",
                config={},
                state={"adoption": adoption},
            )
        )  # noqa: E501
        s.add(
            ResearchRunRow(
                id="res_bad",
                project_id=pid,
                kind="improve",
                status="rolled_back",
                config={},
                state={"adoption": adoption},
            )
        )  # noqa: E501
        s.flush()
        s.add(
            ResearchStepRow(
                id=jobs.new_id("st"),
                project_id=pid,
                run_id="res_ok",
                seq=0,
                kind="rollback",
                source="engine",
                detail={},
            )
        )  # noqa: E501
        pipe.active_version_id = first
        s.commit()
        checks = collect.restore_checks(s, pid, ["res_ok", "res_bad"])
    assert [c["restored"] for c in checks] == [True, False]  # 되돌리기 단계 기록이 없으면 복원으로 보지 않는다
    rows = [{"case_id": f"c{i}", "baseline": 0.5, "candidate": 0.6} for i in range(30)]
    good = {
        "kit": "D05",
        "source": "independent",
        "collected_by": "x",
        "collected_at": "x",
        "records": rows + checks[:1],
    }
    assert kits.score(good)["verdict"] == "PASS" and kits.score(good)["metrics"]["restore_rate"] == 1.0
    bad = {**good, "records": rows + checks}
    assert kits.score(bad)["verdict"] == "FAIL"


def test_replays_collector_needs_other_environment_for_f14(app, monkeypatch):
    client = TestClient(app)
    pid, a, b = two_evaluations(client, app)
    from rag_studio.application import replay as replay_svc

    monkeypatch.setattr(
        replay_svc,
        "replay",
        lambda s, p, rid: {
            "reruns": [
                {"at": "t", "pairs": [{"original": a, "again": b, "status": "done", "same": True, "changed_cases": []}]}
            ]
        },  # noqa: E501
    )
    with app.state.db.session() as s:
        d10 = collect.replays(
            s,
            pid,
            {
                "kit": "D10",
                "research_run_ids": ["r1"],
                "source": "independent",
                "collected_by": "x",
                "collected_at": "x",
            },
        )  # noqa: E501
        f14 = collect.replays(
            s,
            pid,
            {
                "kit": "F14",
                "research_run_ids": ["r1"],
                "source": "independent",
                "collected_by": "x",
                "collected_at": "x",
            },
        )  # noqa: E501
    assert d10["records"][0]["success"] is True and d10["source"] == "independent"
    assert f14["source"] == "sample" and f14["collector"]["notes"]  # 같은 환경에서 다시 돌린 기록
    with app.state.db.session() as s, pytest.raises(kits.KitError):
        collect.replays(s, pid, {"kit": "B03", "research_run_ids": ["r1"]})


def test_pair_counts_failed_cases_as_zero_like_the_metric_policy(app):
    """실행 실패로 채점된 문항은 빼지 않고 0점으로 넣는다(지표 정책: 실패 0점·분모 포함). 제외 문항은 뺀다."""
    from sqlalchemy import select

    from rag_studio.storage.models_data import CaseResultRow

    client = TestClient(app)
    pid, a, b = two_evaluations(client, app)
    with app.state.db.session() as s:
        rows = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == b)))
        scored = [r for r in rows if (r.values or {}).get("recall", {}).get("status") == "scored"]
        assert len(scored) >= 2
        failed, excluded = scored[0], scored[1]
        failed.values = {**failed.values, "recall": {"status": "failed", "value": 0.0, "reason": "시간 초과"}}
        excluded.values = {**excluded.values, "recall": {"status": "excluded", "value": None, "reason": "gold 없음"}}
        failed_id, excluded_id = failed.case_id, excluded.case_id
    with app.state.db.session() as s:
        out = collect.evaluations_pair(s, pid, body("D01", a, b))
    got = {r["case_id"]: r for r in out["records"]}
    assert got[failed_id]["candidate"] == 0.0 and excluded_id not in got
    assert out["collector"]["failed_as_zero"] == 1
