"""P4-04 채택 관문: 나빠진 구성은 어느 경로로도 쓰이지 않고, 승인·거절·차단·되돌리기가 기록으로 남는다."""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.runtime import adoption as policy
from rag_studio.runtime import route
from rag_studio.settings import Settings
from rag_studio.storage.models_data import AdoptionEvent, CaseResultRow, EvaluationRow

pytestmark = pytest.mark.usefixtures("steady_clock")


def rows(marks: str, score: Any = None, **extra: Any) -> list[policy.Case]:
    """한 글자가 문항 하나: r 맞음, m 값 섞임, w 틀림, h 보류, f 바른 거절, u 근거 없는 답, x 실행 실패."""
    names = dict(r="right", m="mixed", w="wrong", h="held", f="refused", u="unsupported", x="failed")
    return [
        policy.Case(str(i), names[c], {"q": float(c in "rf") if score is None else score}, 10.0, **extra)  # type: ignore[arg-type]
        for i, c in enumerate(marks)
    ]


def codes(verdict: dict[str, Any]) -> set[str]:
    return {r["code"] for r in verdict["reasons"]}


@pytest.mark.parametrize(
    ("before", "after", "decision", "code"),
    [
        ("rrww" * 10, "rwww" * 10, "blocked", "LESS_ACCURATE"),
        ("rhhh" * 10, "rwhh" * 10, "blocked", "MORE_WRONG"),
        ("rhhh" * 10, "rmhh" * 10, "blocked", "MORE_MIXED"),
        ("rfff" * 10, "rfuf" * 10, "blocked", "MORE_UNSUPPORTED"),
        ("rrhh" * 10, "rrhx" * 10, "blocked", "NEW_FAILURE"),
        ("rwww" * 10, "rhww" * 10, "review", "MORE_ABSTAINED"),
        ("rwhh" * 10, "wrrr" * 10, "review", "LOST_CORRECT"),
        ("rwhh" * 10, "rwhh" * 10, "review", "NO_GAIN"),
        ("rwhh", "rrrr", "review", "SMALL_SAMPLE"),
        ("rwhh" * 10, "rrhh" * 10, "adopt", None),
        ("", "", "not_comparable", "DIFFERENT_CASES"),
    ],
)
def test_policy(before: str, after: str, decision: str, code: str | None):
    got = policy.judge(rows(before), rows(after), "q")
    assert got["decision"] == decision and (code is None or code in codes(got))
    assert got["improved"] is (decision == "adopt")  # 같거나 표본이 적으면 개선이라고 하지 않는다


@pytest.mark.parametrize(("after", "asked"), [(10.0, False), (59.0, False), (61.0, True), (6468.0, True)])
def test_policy_asks_when_a_better_candidate_is_slower(after: float, asked: bool):
    """더 맞혀도 느려졌으면 확인을 받는다. 50ms 이하의 흔들림은 느려진 것으로 보지 않는다."""
    slow = [replace(r, latency_ms=after) for r in rows("rrhh" * 10)]
    got = policy.judge(rows("rwhh" * 10), slow, "q")
    assert ("SLOWER" in codes(got)) is asked and got["decision"] == ("review" if asked else "adopt")


def test_policy_reports_the_lost_questions_and_never_hides_them_behind_a_better_total():
    got = policy.judge(rows("r" + "w" * 39), rows("w" + "r" * 39), "q")
    lost = next(r for r in got["reasons"] if r["code"] == "LOST_CORRECT")
    assert lost["cases"] == ["0"] and got["decision"] == "review"
    assert policy.unaccepted(got, []) == ["LOST_CORRECT"] and policy.unaccepted(got, ["LOST_CORRECT"]) == []


def test_policy_is_never_looser_than_the_route_rule():
    marks = "rmwhfu"
    pairs = [(a + b, c + d) for a in "rmwh" for b in "fu" for c in "rmwh" for d in "fu"]

    def judged(x: str) -> dict[str, int]:
        n = {m: x.count(m) for m in marks}
        return {
            "correct": n["r"],
            "wrong": n["w"] + n["m"],
            "abstained": n["h"],
            "unsupported": n["u"],
            "total": len(x),
        }

    for before, after in pairs:
        mine = policy.judge(rows(before * 20), rows(after * 20), "q")
        if mine["decision"] == "adopt":
            assert route.adoptable(judged(before * 20), judged(after * 20))["ok"], (before, after)


def test_policy_needs_the_same_questions():
    assert policy.judge(rows("rr"), rows("r"), "q")["decision"] == "not_comparable"


# ---------------------------------------------------------------- 실제 경로


@pytest.fixture
def app(tmp_path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def ok(response) -> Any:
    assert response.status_code < 300, response.text
    return response.json()["data"]


def code(response) -> str:
    assert response.status_code >= 400, response.text
    return response.json()["error"]["code"]


@pytest.fixture
def world(client: TestClient, app) -> dict[str, Any]:
    """평가까지 끝난 구성 둘. 점수는 시험마다 set_scores로 정한다."""
    pid = ok(client.post("/api/v1/projects:sample"))["id"]
    drain(app)
    api = f"/api/v1/projects/{pid}"
    ok(client.post(f"{api}/snapshots", json={}))
    drain(app)
    raw = plsvc.guided_template(embedder="hash")
    versions = []
    for top in (20, 5):
        spec = copy.deepcopy(raw)
        next(n for n in spec["nodes"] if n["id"] == "fuse")["params"]["top"] = top
        ok(client.put(f"{api}/pipelines/default/draft", json=spec))
        versions.append(ok(client.post(f"{api}/pipelines/default/versions", json={"note": str(top)}))["id"])
    ok(client.post(f"{api}/pipelines/default/versions/{versions[0]}:activate"))
    ok(client.post(f"{api}/indexes", json={}))
    drain(app)
    did = ok(client.post(f"{api}/datasets", json={"name": "기준"}))["id"]
    client.post(f"{api}/datasets/{did}:import-sample")
    for c in ok(client.get(f"{api}/datasets/{did}/cases")):
        client.patch(f"{api}/cases/{c['id']}", json={"review_status": "reviewed"})
    frozen = ok(client.post(f"{api}/datasets/{did}:freeze"))["frozen"]["id"]
    exp = ok(client.post(f"{api}/experiments", json={"name": "x", "dataset_id": frozen, "split": "dev"}))["id"]
    cands = [ok(client.post(f"{api}/experiments/{exp}/candidates", json={"version_id": v})) for v in versions]
    drain(app)
    return {"pid": pid, "api": api, "a": versions[0], "b": versions[1], "exp": f"{api}/experiments/{exp}", "c": cands}


def set_scores(app, x: dict[str, Any], a: float, b: float) -> None:
    with app.state.db.session() as s:
        for side, value in ((0, a), (1, b)):
            for r in s.scalars(
                select(CaseResultRow).where(CaseResultRow.evaluation_id == x["c"][side]["evaluation_id"])
            ):
                r.values = {
                    m: {**v, "value": value} if v and v["status"] == "scored" and m == "ndcg" else v
                    for m, v in r.values.items()
                }


def events(client: TestClient, x: dict[str, Any]) -> list[tuple[str, str]]:
    return [(e["action"], e["source"]) for e in ok(client.get(f"{x['api']}/adoption-events"))]


def current(client: TestClient, x: dict[str, Any]) -> str:
    return next(v["id"] for v in ok(client.get(f"{x['api']}/pipelines/default/versions")) if v["active"])


def test_worse_candidate_is_blocked_on_every_path(client: TestClient, app, world):
    set_scores(app, world, 0.9, 0.1)
    api, b = world["api"], world["b"]
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    every = ["LOST_EVIDENCE", "LOST_CORRECT", "MORE_ABSTAINED", "SLOWER", "COSTLIER"]
    paths = {
        "experiment": (apply, {"confirm": True, "accept": every}),
        "builder": (f"{api}/pipelines/default/versions/{b}:activate", {"accept": every}),
        "restore": (f"{api}/pipelines/default/versions/{b}:restore", {"accept": every}),
    }
    for source, (url, body) in paths.items():
        assert code(client.post(url, json=body)) == "ADOPTION_BLOCKED", source
        assert events(client, world)[0] == ("blocked", source)
    # 같은 설정을 새 버전으로 저장해도 판정은 따라간다
    spec = plsvc.guided_template(embedder="hash")
    next(n for n in spec["nodes"] if n["id"] == "fuse")["params"]["top"] = 5
    ok(client.put(f"{api}/pipelines/default/draft", json=spec))
    again = ok(client.post(f"{api}/pipelines/default/versions", json={"note": "사본"}))["id"]
    assert code(client.post(f"{api}/pipelines/default/versions/{again}:activate")) == "ADOPTION_BLOCKED"
    pv = ok(client.post(f"{api}/exports:preview", json={"version_id": b}))
    assert "ADOPTION_BLOCKED" in {x["code"] for x in pv["blockers"]}
    assert current(client, world) == world["a"]
    shown = next(c for c in ok(client.get(world["exp"]))["candidates"] if c["label"] == "B")
    assert shown["adoption"]["decision"] == "blocked" and shown["adoption"]["improved"] is False
    assert [(c["node"], c["a"], c["b"]) for c in shown["changes"]] == [("fuse", 20, 5)]


def test_approve_apply_rollback_is_recorded_and_a_second_click_changes_nothing(client: TestClient, app, world):
    set_scores(app, world, 0.5, 0.9)
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    seen = ok(client.get(f"{world['api']}/pipelines/default/versions/{world['b']}/adoption"))
    assert seen["decision"] == "review" and seen["improved"] is False  # 표본이 30문항보다 적다
    assert "SMALL_SAMPLE" in {r["code"] for r in seen["reasons"]}
    body = {"confirm": True, "accept": seen["must_accept"]}
    ok(client.post(apply, json=body))
    before = events(client, world)
    assert before[:2] == [("apply", "experiment"), ("approve", "experiment")]
    ok(client.post(apply, json=body))
    assert events(client, world) == before and current(client, world) == world["b"]
    # 전에 쓰던 구성은 점수가 낮아도 되돌릴 수 있다
    ok(client.post(f"{world['api']}/pipelines/default/versions/{world['a']}:activate"))
    assert events(client, world)[0] == ("rollback", "builder") and current(client, world) == world["a"]


def test_loss_must_be_accepted_by_name(client: TestClient, app, world):
    set_scores(app, world, 0.5, 0.9)
    with app.state.db.session() as s:
        r = s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == world["c"][1]["evaluation_id"])).all()
        hit = next(x for x in r if (x.values.get("recall") or {}).get("value"))
        hit.values = {**hit.values, "recall": {**hit.values["recall"], "value": 0.0}}
        lost = hit.case_id
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    refused = client.post(apply, json={"confirm": True})
    assert code(refused) == "ADOPTION_REVIEW_REQUIRED"
    why = {r["code"]: r["cases"] for r in refused.json()["error"]["details"]["reasons"]}
    assert lost in why["LOST_EVIDENCE"]
    assert current(client, world) == world["a"]


def test_rejected_candidate_needs_a_new_evaluation(client: TestClient, app, world):
    set_scores(app, world, 0.5, 0.9)
    cand = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}"
    first = ok(client.post(f"{cand}:reject", json={"reason": "느려요"}))
    assert ok(client.post(f"{cand}:reject", json={}))["id"] == first["id"]
    assert code(client.post(f"{cand}:activate", json={"confirm": True})) == "CANDIDATE_REJECTED"
    url = f"{world['api']}/pipelines/default/versions/{world['b']}"
    assert code(client.post(f"{url}:activate")) == "CANDIDATE_REJECTED"
    ok(client.post(f"{cand}:rerun", json={}))
    drain(app)
    assert ok(client.get(f"{url}/adoption"))["rejected"] is False


def test_changed_sources_void_the_evidence(client: TestClient, app, world):
    set_scores(app, world, 0.5, 0.9)
    client.post(f"{world['api']}/sources", files={"files": ("new.md", "새 자료다.".encode())}).raise_for_status()
    drain(app)
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    assert code(client.post(apply, json={"confirm": True})) == "EVIDENCE_STALE"
    assert ok(client.get(f"{world['api']}/pipelines/default/versions/{world['b']}/adoption"))["stale"] == [
        "SOURCES_CHANGED"
    ]


def test_better_than_an_old_baseline_is_not_enough(client: TestClient, app, world):
    """실험의 기준 A보다 나아도, 지금 쓰는 구성과 견준 적이 없으면 적용하지 않는다."""
    set_scores(app, world, 0.5, 0.9)
    api = world["api"]
    spec = plsvc.guided_template(embedder="hash")
    next(n for n in spec["nodes"] if n["id"] == "fuse")["params"]["top"] = 11
    ok(client.put(f"{api}/pipelines/default/draft", json=spec))
    other = ok(client.post(f"{api}/pipelines/default/versions", json={"note": "다른 구성"}))["id"]
    ok(client.post(f"{api}/pipelines/default/versions/{other}:activate"))
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    assert code(client.post(apply, json={"confirm": True})) == "NOT_COMPARABLE"
    assert current(client, world) == other


def test_two_clicks_at_once_apply_once(client: TestClient, app, world):
    set_scores(app, world, 0.5, 0.9)
    apply = f"{world['exp']}/candidates/{world['c'][1]['candidate_id']}:activate"
    accept = ok(client.get(f"{world['api']}/pipelines/default/versions/{world['b']}/adoption"))["must_accept"]
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda _: client.post(apply, json={"confirm": True, "accept": accept}), range(4)))
    assert all(r.status_code == 200 for r in got), [r.text for r in got]
    assert [a for a, _ in events(client, world)].count("apply") == 2  # 처음 A 적용과 이번 한 번


def test_evaluation_records_how_to_reproduce_it(client: TestClient, app, world):
    with app.state.db.session() as s:
        made = [s.get(EvaluationRow, c["evaluation_id"]).preflight["reproduction"] for c in world["c"]]
    for m in made:
        assert all(len(m[k]) == 64 for k in ("code_sha256", "environment_sha256", "dataset_sha256", "prompt_sha256"))
        assert m["evaluator"]["metric_def_version"] and m["seed"] is not None and "max_cost" in m["budget"]
    assert made[0]["config_hash"] != made[1]["config_hash"]
    assert {k: v for k, v in made[0].items() if k != "config_hash"} == {
        k: v for k, v in made[1].items() if k != "config_hash"
    }


def test_same_run_gives_the_same_result_hash(client: TestClient, app, world):
    from rag_studio.application import adoption, evaluations

    ok(client.post(f"{world['exp']}/candidates/{world['c'][0]['candidate_id']}:rerun", json={}))
    drain(app)
    with app.state.db.session() as s:
        ids = s.scalars(select(EvaluationRow.id).where(EvaluationRow.target == world["a"])).all()
        assert len(ids) == 2
        assert len({adoption.result_sha256(evaluations.results_of(s, i)) for i in ids}) == 1


def test_events_stay_inside_the_project(client: TestClient, app, world):
    other = ok(client.post("/api/v1/projects", json={"name": "B"}))["id"]
    assert ok(client.get(f"/api/v1/projects/{other}/adoption-events")) == []
    assert client.get("/api/v1/projects/none/adoption-events").status_code == 404
    url = f"/api/v1/projects/{other}/pipelines/default/versions/{world['b']}/adoption"
    assert client.get(url).status_code == 404
    with app.state.db.session() as s:
        assert {e.project_id for e in s.scalars(select(AdoptionEvent))} == {world["pid"]}
