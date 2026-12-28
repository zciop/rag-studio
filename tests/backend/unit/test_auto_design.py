"""P4-02 자동 구성: 설정 없이 후보를 같은 조건에서 비교하고, 사람이 만든 구성은 바꾸지 않는다."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import auto_design, budget, datasets, jobs
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Dataset
from tests.backend.unit.test_auto_evaluation import TOPICS, UNITS, review_all, workbook


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def no_external_call(monkeypatch: pytest.MonkeyPatch):
    def refuse(*_a, **_k):
        raise AssertionError("외부 호출을 하면 안 된다")

    monkeypatch.setattr(budget, "call", refuse)


def upload(client: TestClient, app, pid: str, *files: tuple[str, bytes]) -> None:
    assert client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files]).is_success
    jobs.run_pending(app.state.db, app.state.files)


def project(client: TestClient, app) -> str:
    pid = client.post("/api/v1/projects", json={"name": "자동"}).json()["data"]["id"]
    files = [
        (
            f"{a} 안내.md",
            f"# {a} 안내\n{a} {b}은 {n}{UNITS[b]}입니다.\n{a} 담당자는 매주 {n + 1}회 점검합니다.\n".encode(),
        )
        for a, b, n in TOPICS
    ]
    upload(client, app, pid, *files, ("지점 실적.xlsx", workbook()))
    return pid


def run(client: TestClient, app, pid: str) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/auto-design", json={})
    assert r.status_code == 202, r.text
    jobs.run_pending(app.state.db, app.state.files)
    data = client.get(f"/api/v1/projects/{pid}/auto-design").json()["data"]
    assert data["run"]["status"] == "succeeded", data["run"]["error"]
    return data


MORE = [
    ("수영", "강습 인원", "20명"),
    ("주차", "월 요금", "70000원"),
    ("사물함", "보관 기간", "45일"),
    ("헬스", "이용 시간", "90분"),
]


def test_one_click_builds_and_activates_the_first_pipeline(client: TestClient, app):
    pid = project(client, app)
    more = [(f"{a} 안내.md", f"# {a} 안내\n{a} {b}은 {v}입니다.\n".encode()) for a, b, v in MORE]
    upload(client, app, pid, *more)
    before = client.get(f"/api/v1/projects/{pid}/auto-design").json()["data"]
    assert before["run"] is None and before["estimate"]["seconds"] is None  # 재기 전에는 시간을 지어내지 않는다
    assert before["estimate"]["keeps_existing"] is False
    data = run(client, app, pid)
    got, stages = data["run"]["result"], {x["stage"]: x for x in data["run"]["stages"]}
    assert all(x["done"] for x in stages.values()) and set(stages) == set(auto_design.STAGES)
    assert got["active"] and got["cost"] == 0 and got["external_calls"] == 0 and got["basis"] == "draft"
    rows = stages["candidates"]["rows"]
    assert [r["id"] for r in rows][:3] == ["fast", "balanced", "quality"]
    for r in rows:
        m = r["measured"]
        assert m["answerable"] == rows[0]["measured"]["answerable"] == stages["questions"]["answerable"]
        assert m["right"] + m["mixed"] + m["wrong"] + m["held"] == m["answerable"]
        assert m["unsupported"] + m["refused"] == m["unanswerable"]
    dims = {d["name"]: d for d in got["dimensions"]}
    assert dims["chunking"]["compared"] and dims["answer"]["compared"] and dims["rerank"]["compared"]
    assert dims["embedding"] == {"name": "embedding", "compared": False, "reason": "MODEL_NOT_INSTALLED"}
    q = client.post(f"/api/v1/projects/{pid}/query", json={"question": "캠핑 정원은 얼마인가요?"})
    assert q.is_success and "12명" in q.json()["data"]["run"]["answer"]
    assert client.get(f"/api/v1/projects/{pid}/auto-design").json()["data"]["estimate"]["seconds"] is not None


def test_double_click_makes_one_job(client: TestClient, app):
    pid = project(client, app)
    ids = {client.post(f"/api/v1/projects/{pid}/auto-design", json={}).json()["data"]["job_id"] for _ in range(3)}
    assert len(ids) == 1
    jobs.run_pending(app.state.db, app.state.files)


def test_manual_configuration_is_preserved(client: TestClient, app):
    pid = project(client, app)
    base = f"/api/v1/projects/{pid}"
    assert client.post(f"{base}/snapshots", json={}).is_success
    jobs.run_pending(app.state.db, app.state.files)
    draft = client.get(f"{base}/pipelines/default/draft").json()["data"]
    spec = draft["spec"]
    next(n for n in spec["nodes"] if n["type"] == "retrieve.bm25")["params"]["k"] = 7
    saved = client.put(f"{base}/pipelines/default/draft", json=spec, headers={"If-Match": str(draft["etag"])})
    assert saved.is_success, saved.text
    upload(client, app, pid, ("새 자료.md", "# 새 자료\n새 자료 보관 기간은 30일입니다.\n".encode()))
    before = client.get(f"{base}/pipelines/default/draft").json()["data"]
    snaps = client.get(f"{base}/snapshots").json()["data"]
    data = run(client, app, pid)
    got = data["run"]["result"]
    assert data["estimate"]["keeps_existing"] and not got["active"]
    after = client.get(f"{base}/pipelines/default/draft").json()["data"]
    assert (after["spec"], after["etag"], after["active_version_id"]) == (before["spec"], before["etag"], None)
    # 기존 구성이 보던 '최신 자료'도 바뀌지 않는다. 새 스냅샷은 실험용이다.
    added = [x for x in client.get(f"{base}/snapshots").json()["data"] if x["id"] not in {y["id"] for y in snaps}]
    assert added and all(x["experimental"] for x in added)


def test_design_documents_never_enter_the_final_test(client: TestClient, app):
    pid = project(client, app)
    run(client, app, pid)
    used = set(client.get(f"/api/v1/projects/{pid}").json()["data"]["settings"]["design_documents"])
    assert 0 < len(used) < 6
    client.post(f"/api/v1/projects/{pid}/auto-evaluation", json={"count": 30})
    jobs.run_pending(app.state.db, app.state.files)
    made = next(d for d in client.get(f"/api/v1/projects/{pid}/datasets").json()["data"])
    # 생성 이력이 있어도 검수 수는 사라지지 않는다
    assert made["review"] == {"draft": made["case_count"], "reviewed": 0, "excluded": 0}
    did = made["id"]
    review_all(client, app, pid, did)
    assert client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").is_success
    with app.state.db.session() as s:
        assert s.get(Dataset, did) is not None
        test = [c for c in datasets.cases_of(s, did) if c.split == "test"]
        assert test
        assert not {g["document_id"] for c in test for g in c.gold_locators} & used


def test_nothing_readable_is_refused_with_a_reason(client: TestClient, app):
    pid = client.post("/api/v1/projects", json={"name": "빈"}).json()["data"]["id"]
    r = client.post(f"/api/v1/projects/{pid}/auto-design", json={})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SNAPSHOT_EMPTY"
    assert client.get("/api/v1/projects/prj_none/auto-design").status_code == 404


def test_cancel_then_retry_reuses_the_snapshot(client: TestClient, app):
    pid = project(client, app)
    jid = client.post(f"/api/v1/projects/{pid}/auto-design", json={}).json()["data"]["job_id"]
    assert client.post(f"/api/v1/jobs/{jid}:cancel").is_success
    assert client.post(f"/api/v1/jobs/{jid}:retry").status_code == 202
    jobs.run_pending(app.state.db, app.state.files)
    first = client.get(f"/api/v1/projects/{pid}/auto-design").json()["data"]["run"]
    assert first["status"] == "succeeded"
    second = run(client, app, pid)["run"]
    assert second["stages"][0]["reused"] is True


def row(
    id: str, right: int, wrong: int = 0, held: int = 0, unsupported: int = 0, answerable: int = 20, found: int = 0
) -> dict:
    m = {"right": right, "mixed": 0, "wrong": wrong, "held": held, "unsupported": unsupported, "gold_found": found}
    return {"id": id, "measured": {**m, "answerable": answerable, "unanswerable": 5}}


def test_pick_never_trades_safety_for_accuracy():
    base = row("balanced", 12, 2, 6)
    assert auto_design.pick([base, row("quality", 15, 2, 3)], "balanced") == ("quality", "MEASURED_BETTER")
    assert auto_design.pick([base, row("quality", 15, 3, 2)], "balanced") == ("balanced", "RECOMMENDED_HELD")
    assert auto_design.pick([base, row("quality", 15, 2, 3, 1)], "balanced") == ("balanced", "RECOMMENDED_HELD")
    found = row("quality", 12, 2, 6, found=18)
    assert auto_design.pick([base, found], "balanced") == ("quality", "MEASURED_BETTER")
    # 모두 보류하면 안전해 보여도 뽑히지 않는다
    assert auto_design.pick([base, row("quality", 0, 0, 20)], "balanced") == ("balanced", "RECOMMENDED_HELD")
    few = [row("balanced", 1, answerable=4), row("quality", 4, answerable=4)]
    assert auto_design.pick(few, "balanced") == ("balanced", "TOO_FEW_QUESTIONS")


def test_some_groups_are_left_for_the_final_test():
    groups = [f"g{i}" for i in range(10)]
    assert len(auto_design.compare_groups(groups)) == 6
    assert len(auto_design.compare_groups(groups[:3])) == 1
    assert len(auto_design.compare_groups(groups[:2])) == 2
