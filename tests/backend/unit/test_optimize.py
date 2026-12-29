"""P1-01: 단계별 자동 최적화, 독립 최종 평가, 새 지표. 외부 호출 0회."""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.app import create_app
from rag_studio.application import auto_optimize, jobs, optimize_plan, pipelines, research
from rag_studio.runtime import answer_metrics, engine, memory
from rag_studio.settings import Settings
from rag_studio.storage.models_data import CaseResultRow, Chunk, EvaluationRow, IndexRow, Job, ResearchRunRow

pytestmark = pytest.mark.usefixtures("steady_clock")

ANIMALS = (
    "수달 고래 여우 사슴 늑대 참새 부엉이 거북 문어 연어 토끼 고슴도치 두루미 황새 너구리 다람쥐 표범 물개 해마 가재"
)
TRAPS = ["제주", "포항", "목포", "속초", "군산", "통영", "동해", "태안"]
CITIES = ["부산", "대구", "광주", "인천"]


@pytest.fixture(autouse=True)
def no_outside_network(monkeypatch: pytest.MonkeyPatch):
    original = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"외부 연결 시도: {address}")
        return original(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def data(response) -> Any:
    assert response.status_code < 300, response.text
    return response.json()["data"]


def code(response) -> str:
    assert response.status_code >= 400, response.text
    return response.json()["error"]["code"]


def drain(app) -> None:
    while jobs.run_one(app.state.db, app.state.files):
        pass


def corpus() -> list[str]:
    """도시마다 문서 하나. 같은 동물의 사실이 서로 다른 문서에 있다."""
    names = ANIMALS.split()
    return [
        "\n\n".join(f"{city} {animal} 보호소의 정원은 {i * 10 + j + 3}마리다." for i, animal in enumerate(names))
        for j, city in enumerate(CITIES)
    ]


def questions() -> list[dict[str, Any]]:
    """두 도시를 함께 묻는다. 근거가 둘이라 결과를 하나만 남기는 구성은 반드시 하나를 놓친다."""
    docs, out = corpus(), []
    for a, b in (("부산", "대구"), ("광주", "인천"), ("부산", "인천"), ("대구", "광주")):
        for i, animal in enumerate(ANIMALS.split()):
            quotes = [
                {"doc": f"doc{CITIES.index(c)}.md", "quote": docs[CITIES.index(c)].split("\n\n")[i]} for c in (a, b)
            ]
            out.append(
                {
                    "question": f"{a}와 {b}의 {animal} 보호소 정원은 몇 마리인가요?",
                    "answerable": True,
                    "reference_answer": " ".join(q["quote"] for q in quotes),
                    "gold_quotes": quotes,
                }
            )
    return out


def dataset(client: TestClient, base: str, name: str, rows: list[dict[str, Any]], split: str) -> str:
    did = data(client.post(f"{base}/datasets", json={"name": name}))["id"]
    rows = [{"external_id": f"{name}{i}", **q} for i, q in enumerate(rows)]
    data(client.post(f"{base}/datasets/{did}:commit-questions", json={"rows": rows, "official_split": split}))
    for c in data(client.get(f"{base}/datasets/{did}/cases")):
        data(client.patch(f"{base}/cases/{c['id']}", json={"review_status": "reviewed"}))
    return data(client.post(f"{base}/datasets/{did}:freeze"))["frozen"]["id"]


def setup(client: TestClient, app, *, k: int = 1, tests: int = 40, answer: bool = False) -> dict[str, Any]:
    pid = data(client.post("/api/v1/projects", json={"name": "최적화", "language": "ko"}))["id"]
    base = f"/api/v1/projects/{pid}"
    for n, text in enumerate(corpus()):
        client.post(f"{base}/sources", files={"files": (f"doc{n}.md", text.encode())}).raise_for_status()
    drain(app)
    data(
        client.post(
            f"{base}/snapshots", json={"chunk_config": {"method": "paragraph", "max_chars": 50, "overlap_chars": 0}}
        )
    )
    drain(app)
    nodes = [
        {"id": "src", "type": "source.snapshot", "params": {}},
        {"id": "ix", "type": "index.bm25", "params": {"tokenizer": "char_bigram"}},
        {"id": "q", "type": "query.input", "params": {}},
        {"id": "bm", "type": "retrieve.bm25", "params": {"k": k}},
    ]
    edges = [["src", "ix"], ["ix", "bm"], ["q", "bm"]]
    online = ["q", "bm"]
    if answer:
        nodes.append({"id": "ans", "type": "answer.extractive", "params": {}})
        edges += [["bm", "ans"], ["q", "ans"]]
        online.append("ans")
    spec = {"schema_version": 1, "nodes": nodes, "edges": edges, "lanes": {"offline": ["src", "ix"], "online": online}}
    data(client.put(f"{base}/pipelines/default/draft", json=spec))
    data(client.post(f"{base}/indexes", json={}))
    drain(app)
    vid = data(client.post(f"{base}/pipelines/default/versions", json={}))["id"]
    data(client.post(f"{base}/pipelines/default/versions/{vid}:activate"))
    rows = questions()
    traps = [{"question": f"{x} 등대는 언제 세웠나요?", "answerable": False} for x in TRAPS] if answer else []
    return {
        "base": base,
        "vid": vid,
        "rows": rows,
        "dev": dataset(client, base, "탐색", [*rows[:20], *traps[:4]], "dev"),
        "test": dataset(client, base, "최종", [*rows[20 : 20 + tests], *traps[4:]], "test"),
    }


def body(x: dict[str, Any], **over: Any) -> dict[str, Any]:
    return {"dataset_id": x["dev"], "final_dataset_id": x["test"], "confirmed": True, **over}


def optimize(client: TestClient, app, x: dict[str, Any], **over: Any) -> dict[str, Any]:
    run = data(client.post(f"{x['base']}/research:optimize", json=body(x, **over)))
    drain(app)
    return data(client.get(f"{x['base']}/research/{run['id']}"))


def active(client: TestClient, x: dict[str, Any]) -> str:
    return next(v["id"] for v in data(client.get(f"{x['base']}/pipelines/default/versions")) if v["active"])


def force(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    """시험할 후보를 하나로 고정한다. 결과는 실제 색인과 실제 평가로 잰다."""

    def offers(raw: dict[str, Any], stage: str, k: int, **_: Any) -> list[dict[str, Any]]:
        node, params = change["node"], change["params"]
        spec = optimize_plan._set(raw, node, **params)
        return [{"label": change["label"], "spec": spec}] if spec != raw else []

    monkeypatch.setattr(optimize_plan, "candidates", offers)


WIDE = {"label": "후보 5개", "node": "bm", "params": {"k": 5}}


# ---------------------------------------------------------------- 전체 흐름


def test_stages_then_one_final_test_then_approval_and_rollback(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    pre = data(
        client.post(
            f"{x['base']}/research:optimize-preflight", json={k: v for k, v in body(x).items() if k != "confirmed"}
        )
    )
    assert pre["ready"] and pre["dev_cases"] == 20 and pre["review_cases"] == 40 and pre["max_cost_estimate"] == 0
    assert (
        code(client.post(f"{x['base']}/research:optimize", json={**body(x), "confirmed": False})) == "CONFIRM_REQUIRED"
    )
    run = optimize(client, app, x, stages=["embedding", "search", "rerank"])
    assert run["status"] == "awaiting_approval" and active(client, x) == x["vid"]  # 승인 전에는 바뀌지 않는다
    first = run["rounds"][0]
    assert [c["outcome"] for c in first["candidates"]] == ["baseline", "improved"]
    assert first["accepted_version_id"] == run["recommended_version_id"]
    paired = first["candidates"][1]["paired"]
    assert paired["n"] == 20 and paired["better"] == 20 and paired["worse"] == 0 and paired["small_sample"]
    final = run["review"]
    assert final["passed"] and final["cases"] == 40 and final["paired"]["n"] == 40
    assert final["paired"]["ci95"][0] > 0 and final["paired"]["diff"] == pytest.approx(
        final["candidate"]["metrics"]["ndcg"]["value"] - final["baseline"]["metrics"]["ndcg"]["value"]
    )
    assert run["usage"]["external_calls"] == 0
    url = f"{x['base']}/research/{run['id']}"
    done = data(client.post(f"{url}:approve", json={"confirmed": True}))
    assert done["status"] == "approved" and active(client, x) == run["recommended_version_id"]
    data(client.post(f"{url}:rollback", json={"confirmed": True}))
    assert active(client, x) == x["vid"]


def test_slow_winner_is_dropped_before_the_final_questions(client: TestClient, app, monkeypatch):
    """캐시 때문에 빨라 보인 구성은 최종 문항을 쓰기 전에 캐시 없이 다시 재고, 한도를 넘으면 그 앞 구성으로 돌아간다."""
    x = setup(client, app)
    force(monkeypatch, WIDE)
    real = auto_optimize._measured

    def slow_without_cache(s: Any, row: Any) -> dict[str, Any]:
        got = real(s, row)
        return (
            got
            if auto_optimize.evaluations.summary(s, row)["execution"]["cache_enabled"]
            else {**got, "p95_ms": 99_999.0}
        )

    monkeypatch.setattr(auto_optimize, "_measured", slow_without_cache)
    run = optimize(client, app, x, stages=["search"], cache=True)
    assert run["status"] == "completed" and active(client, x) == x["vid"]
    assert run["recommended_version_id"] is None and run["review"] is None
    assert "최종 문항은 쓰지 않았어요" in run["reason"]


def test_interrupted_speed_check_never_spends_the_final_questions(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    real = auto_optimize._measured

    def half(s: Any, row: Any) -> dict[str, Any]:
        got = real(s, row)
        cached = auto_optimize.evaluations.summary(s, row)["execution"]["cache_enabled"]
        return got if cached else {**got, "executed": got["total"] - 1}

    monkeypatch.setattr(auto_optimize, "_measured", half)
    run = optimize(client, app, x, stages=["search"], cache=True)
    assert run["status"] == "completed" and run["review"] is None and run["recommended_version_id"] is None
    assert "응답 시간을 다 재지 못해" in run["reason"]


def test_generation_is_tried_once_more_after_a_gain(client: TestClient, app, monkeypatch):
    """답변 설정 하나를 받아들이면 남은 설정을 한 번만 더 시험한다. 이미 잰 구성은 다시 재지 않는다."""
    x = setup(client, app, answer=True)
    run = optimize(client, app, x, stages=["generation"], mode="answer", limits={"max_evaluations": 12})
    stages = [r["stage"] for r in run["rounds"]]
    gained = run["rounds"][0]["accepted_version_id"] is not None
    assert stages == (["generation"] * 2 if gained else ["generation"])
    tried = [c["version_id"] for r in run["rounds"] for c in r["candidates"][1:]]
    assert len(tried) == len(set(tried))
    tight = optimize(client, app, x, stages=["generation"], mode="answer", limits={"max_evaluations": 4})
    assert [r["stage"] for r in tight["rounds"]] == ["generation"]  # 평가 횟수 한도는 그대로 지킨다


def test_final_questions_are_used_once_and_never_in_search(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = optimize(client, app, x, stages=["search"])
    with app.state.db.session() as s:
        rows = list(s.scalars(select(EvaluationRow)))
        test = [ev for ev in rows if ev.split == "test"]
        assert (
            len(test) == 2
            and test[0].case_ids == test[1].case_ids
            and not test[0].preflight["conditions"]["execution_cache"]
        )
        assert all(ev.dataset_id == x["dev"] for ev in rows if ev.split == "dev")
    data(client.post(f"{x['base']}/research/{run['id']}:cancel"))
    assert code(client.post(f"{x['base']}/research:optimize", json=body(x, stages=["search"]))) in (
        "RESEARCH_BUSY",
        "FINAL_SET_REQUIRED",
    )
    # 평가 화면에서도 같은 test 문항을 다시 실행할 수 없다
    again = {
        "dataset_id": x["test"],
        "version_id": x["vid"],
        "split": "test",
        "confirm_final": True,
        "mode": "retrieve",
    }
    assert code(client.post(f"{x['base']}/evaluations", json=again)) == "EVAL_BLOCKED"


def test_small_or_uncertain_final_result_keeps_baseline(client: TestClient, app, monkeypatch):
    x = setup(client, app, tests=10)
    force(monkeypatch, WIDE)
    run = optimize(client, app, x, stages=["search"])
    assert run["status"] == "completed" and not run["review"]["passed"]
    assert any("적어요" in r for r in run["review"]["reasons"]) and active(client, x) == x["vid"]
    url = f"{x['base']}/research/{run['id']}"
    assert (
        code(client.post(f"{url}:approve", json={"confirmed": True, "accept_unreviewed": True}))
        == "RESEARCH_APPROVE_BLOCKED"
    )


def test_no_improvement_keeps_baseline_and_saves_final_questions(client: TestClient, app, monkeypatch):
    x = setup(client, app, k=5)
    force(monkeypatch, {"label": "후보 1개", "node": "bm", "params": {"k": 1}})
    run = optimize(client, app, x, stages=["search"])
    assert run["status"] == "completed" and "최종 문항은 쓰지 않았어요" in run["reason"]
    worse = run["rounds"][0]["candidates"][1]
    assert worse["paired"]["diff"] < 0 and worse["outcome"] == "rejected" and "낮아졌어요" in worse["reasons"][0]
    assert run["review"] is None
    assert data(
        client.post(
            f"{x['base']}/research:optimize-preflight", json={k: v for k, v in body(x).items() if k != "confirmed"}
        )
    )["ready"]


def test_real_stages_change_one_thing_at_a_time(client: TestClient, app):
    """후보를 고정하지 않고 실제 단계 목록으로 끝까지 실행한다."""
    x = setup(client, app, k=2)
    run = optimize(client, app, x, limits={"max_candidates": 2, "max_evaluations": 12, "max_minutes": 10})
    assert run["status"] in ("completed", "awaiting_approval")
    stages = [r["stage"] for r in run["rounds"]]
    assert stages == [s for s in ("chunking", "embedding", "search", "rerank") if s in stages] and "chunking" in stages
    assert run["used_evaluations"] <= 12
    chunk = run["rounds"][0]["candidates"][1]
    assert {c["parameter"] for c in chunk["diff"]} <= {"max_chars", "overlap_chars"} and chunk["paired"]["n"] == 20
    for r in run["rounds"][1:]:
        assert all(c["diff"] for c in r["candidates"][1:])
        assert r["repeat"]["diff"] == 0  # 같은 구성을 다시 재면 같은 값이다


# ---------------------------------------------------------------- 안전·한도·중단


def test_new_answers_to_unanswerable_questions_block_a_candidate(client: TestClient, app, monkeypatch):
    """평균이 올라도 답이 없는 질문에 새로 답하면 채택하지 않는다."""
    x = setup(client, app, k=5, answer=True)
    real = auto_optimize.safety

    def seen(before, after):
        for row in after:
            if not row.diagnosis["evaluated_input"]["answerable"] and row.evaluation_id != before[0].evaluation_id:
                row.answer_status = "answered"
        return real(before, after)

    monkeypatch.setattr(auto_optimize, "safety", seen)
    force(monkeypatch, {"label": "문장 5개", "node": "ans", "params": {"max_sentences": 1}})
    run = optimize(client, app, x, mode="answer", stages=["generation"])
    row = run["rounds"][0]["candidates"][1]
    assert row["outcome"] == "rejected" and any("새로 답함" in r for r in row["reasons"])
    assert run["status"] == "completed" and active(client, x) == x["vid"]


def test_answer_mode_scores_abstention_and_answers_together(client: TestClient, app, monkeypatch):
    x = setup(client, app, k=5, answer=True)
    force(monkeypatch, {"label": "문장 1개", "node": "ans", "params": {"max_sentences": 1}})
    run = optimize(client, app, x, mode="answer", stages=["generation"])
    base = run["rounds"][0]["candidates"][0]
    assert (
        base["metrics"]["answer_overall_f1"]["eligible"] == 24 and base["metrics"]["answer_lang_f1"]["eligible"] == 20
    )
    assert base["metrics"]["key_fact_recall"]["eligible"] == 0  # 핵심 사실이 없으면 0점이 아니라 제외
    assert base["peak_rss_mib"] and base["tokens_in"] is None


def test_evaluation_limit_and_cancel(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = optimize(client, app, x, limits={"max_evaluations": 2}, stages=["embedding", "search"])
    assert run["used_evaluations"] == 2 and len(run["rounds"]) == 1
    assert any(s["detail"].get("skipped", "").startswith("평가 횟수") for s in run["steps"])


def test_interrupted_optimization_resumes_with_same_result(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = data(client.post(f"{x['base']}/research:optimize", json=body(x, stages=["search"])))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(40):
        with app.state.db.session() as s:
            job = s.scalars(select(Job).where(Job.status == "queued", Job.kind == "evaluation.run")).first()
            if job is not None:
                job.status = "running"
                break
        jobs.run_one(app.state.db, app.state.files)
    research.recover(app.state.db)
    jobs.mark_interrupted(app.state.db)
    drain(app)
    assert data(client.get(url))["status"] == "interrupted"
    data(client.post(f"{url}:resume"))
    drain(app)
    after = data(client.get(url))
    assert after["status"] == "awaiting_approval" and after["review"]["passed"]
    data(client.post(f"{url}:cancel"))


def test_crashed_final_test_keeps_baseline(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = data(client.post(f"{x['base']}/research:optimize", json=body(x, stages=["search"])))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(60):
        if data(client.get(url))["phase"] == "opt_final":
            break
        jobs.run_one(app.state.db, app.state.files)
    with app.state.db.session() as s:
        job = s.scalars(select(Job).where(Job.status == "queued", Job.kind == "evaluation.run")).first()
        job.status, job.ended_at = "failed", jobs.now()
    drain(app)
    after = data(client.get(url))
    assert (
        after["status"] == "completed"
        and "끝까지 실행하지 못했어요" in after["reason"]
        and active(client, x) == x["vid"]
    )


def test_inputs_are_checked_before_anything_runs(client: TestClient, app):
    x = setup(client, app, tests=5)
    url = f"{x['base']}/research:optimize"
    assert code(client.post(url, json=body(x, final_dataset_id=x["dev"]))) == "FINAL_SET_REQUIRED"
    assert client.post(url, json=body(x, stages=["generation"])).status_code == 422
    assert client.post(url, json=body(x, stages=["search", "search"])).status_code == 422
    overlap = dataset(client, x["base"], "겹침", x["rows"][:3], "test")
    assert code(client.post(url, json=body(x, final_dataset_id=overlap))) in ("FINAL_SET_REQUIRED", "REVIEW_OVERLAP")
    with app.state.db.session() as s:
        assert s.scalars(select(ResearchRunRow)).first() is None


def test_report_files_reproduce_the_numbers(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = optimize(client, app, x, stages=["search"])
    url = f"{x['base']}/research/{run['id']}"
    report = data(client.get(f"{url}/report"))
    assert report["review"] == run["review"] and report["recommended_spec"]["nodes"]
    assert all(
        v["case_sha256"] and v["seed" if "seed" in v else "k"] is not None for v in report["evaluations"].values()
    )
    lines = client.get(f"{url}/cases.csv").text.strip().splitlines()
    assert len(lines) == 1 + 2 * 20 + 2 * 40 and lines[0].startswith("stage,candidate,version_id")
    data(client.post(f"{url}:cancel"))


# ---------------------------------------------------------------- 지표·결합·순위


def test_language_f1_uses_words_for_english_and_characters_for_korean():
    assert answer_metrics.language_f1("The Eiffel Tower!", "eiffel tower") == 1
    assert answer_metrics.language_f1("in the tower", "eiffel tower") == pytest.approx(0.5)
    assert answer_metrics.language_f1("서울특별시", "서울시") == pytest.approx(0.75)
    assert answer_metrics.language_f1("", "서울") == 0


@pytest.mark.parametrize(
    ("answer", "answerable", "status", "error", "expected"),
    [
        (None, False, "abstained", None, ("excluded", 1.0)),
        ("부산", False, "answered", None, ("excluded", 0.0)),
        (None, True, "abstained", None, (0.0, 0.0)),
        ("서울", True, "answered", None, (1.0, 1.0)),
        (None, True, None, "TIMEOUT", ("failed", 0.0)),
        (None, True, "answered", None, ("unsupported", None)),
    ],
)
def test_overall_f1_counts_abstention(answer, answerable, status, error, expected):
    got = answer_metrics.extra_values("", answer, "서울", answerable, status, error)
    lang, overall = got["answer_lang_f1"], got["answer_overall_f1"]
    assert (lang.value if isinstance(expected[0], float) else lang.status) == expected[0]
    assert overall.value == expected[1]


def test_key_facts_are_literal_and_separate():
    got = answer_metrics.extra_values("", "정원은 30 마리다", "30마리", True, "answered", None, ["30마리", "부산"])
    assert got["key_fact_recall"].value == 0.5


def test_human_score_is_stored_apart_from_automatic_metrics(client: TestClient, app):
    x = setup(client, app, tests=2)
    made = data(
        client.post(f"{x['base']}/evaluations", json={"dataset_id": x["dev"], "split": "dev", "mode": "retrieve"})
    )
    drain(app)
    url = f"{x['base']}/evaluations/{made['evaluation_id']}"
    before = data(client.get(url))
    case = data(client.get(f"{url}/cases"))[0]
    data(client.put(f"{url}/cases/{case['id']}/human-score", json={"score": 0.5, "note": "일부만 맞음"}))
    after = data(client.get(url))
    assert after["human"] == {"rated": 1, "total": 20, "mean": 0.5} and after["metrics"] == before["metrics"]
    assert code(client.put(f"{url}/cases/{case['id']}/human-score", json={"score": 0.7})) == "VALIDATION_ERROR"
    data(client.put(f"{url}/cases/{case['id']}/human-score", json={"score": None}))
    assert data(client.get(url))["human"]["mean"] is None


def test_memory_is_measured_not_guessed():
    value = memory.current_rss_mib()
    assert value is not None and 10 < value < 64_000


def test_tied_chunks_keep_the_same_order_in_a_new_project(client: TestClient, app):
    """점수가 같은 조각의 순서는 내용으로 정해진다. 프로젝트를 새로 만들어도 순위가 같다."""
    orders = []
    for _ in range(3):
        x = setup(client, app, tests=1)
        with app.state.db.session() as s:
            pid = x["base"].rsplit("/", 1)[1]
            rows = s.scalars(select(Chunk).where(Chunk.project_id == pid).order_by(Chunk.id))
            orders.append([c.text for c in rows])
    assert orders[0] == orders[1] == orders[2]


@pytest.mark.parametrize(
    ("question", "mixed"), [("How many otters live there?", False), ("수달은 몇 마리인가요?", True)]
)
def test_cross_language_question_uses_dense_only(question: str, mixed: bool):
    """질문과 자료의 언어가 다르면 단어 검색을 섞지 않는다. 같으면 지금처럼 섞는다."""
    chunks = [
        engine.ChunkRecord(f"c{i}", f"{a} 보호소의 정원은 {i}마리다. 물고기를 먹고 산다.")
        for i, a in enumerate(ANIMALS.split())
    ]
    raw = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {}},
            {"id": "b", "type": "index.bm25", "params": {"tokenizer": "char_bigram"}},
            {"id": "d", "type": "index.dense", "params": {"embedder": "hash"}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "rb", "type": "retrieve.bm25", "params": {"k": 5}},
            {"id": "rd", "type": "retrieve.dense", "params": {"k": 5}},
            {"id": "f", "type": "fuse.rrf", "params": {"top": 5, "cross_language": "dense"}},
        ],
        "edges": [
            ["src", "b"],
            ["src", "d"],
            ["b", "rb"],
            ["d", "rd"],
            ["q", "rb"],
            ["q", "rd"],
            ["rb", "f"],
            ["rd", "f"],
        ],
        "lanes": {"offline": ["src", "b", "d"], "online": ["q", "rb", "rd", "f"]},
    }
    spec = pipelines.parse_spec(raw)
    art = engine.build_offline(spec, chunks)
    hits, stages, notes = engine.run_online(spec, art, question)
    dense = [c.chunk_id for st in stages if st.name.startswith("rd:") for c in st.candidates]
    used = [n for n in notes if n["kind"] == "cross_language"]
    assert bool(used) is not mixed
    if not mixed:
        assert [h.chunk_id for h in hits] == dense


# ---------------------------------------------------------------- 보류 한도·색인 재사용


def _case(cid: str, status: str, answerable: bool = True) -> Any:
    return SimpleNamespace(
        case_id=cid, answer_status=status, diagnosis={"evaluated_input": {"answerable": answerable}}, failed=False
    )


def test_newly_withheld_answers_are_counted_only_for_answerable_questions():
    before = [_case("a", "answered"), _case("b", "answered"), _case("c", "abstained"), _case("t", "answered", False)]
    after = [_case("a", "abstained"), _case("b", "answered"), _case("c", "answered"), _case("t", "abstained", False)]
    assert auto_optimize.lost_answers(before, after) == {"before": 2, "after": 2, "lost": ["a"], "ratio": 0.5}
    run: Any = SimpleNamespace(input={"limits": {}})
    assert "2개 중 1개" in auto_optimize._lost_reason(run, {"before": 2, "lost": ["a"], "ratio": 0.5})[0]
    assert auto_optimize._lost_reason(run, {"before": 10, "lost": ["a"], "ratio": 0.1}) == []


def test_loaded_index_is_reused_until_a_file_changes(client: TestClient, app, monkeypatch):
    """같은 색인은 한 번만 읽는다. 파일이 바뀌면 다시 읽고, 받은 쪽이 바꿔도 보관한 색인은 그대로다."""
    x = setup(client, app, tests=1)
    pid = x["base"].rsplit("/", 1)[1]
    reads: list[int] = []
    real = pipelines._read_artifacts
    monkeypatch.setattr(pipelines, "_read_artifacts", lambda *a: reads.append(1) or real(*a))
    pipelines._loaded.clear()
    with app.state.db.session() as s:
        row = s.scalars(select(IndexRow).where(IndexRow.project_id == pid)).first()
        first = pipelines.load_artifacts(app.state.files, row)
        count = len(first.corpus)
        first.corpus.clear()
        again = pipelines.load_artifacts(app.state.files, row)
        assert len(reads) == 1 and len(again.corpus) == count
        key = pipelines._key(row.id, "corpus.json")
        content = app.state.files.get(pid, key)
        app.state.files.put(pid, key, content.replace("수달".encode(), "사자".encode()))
        changed = pipelines.load_artifacts(app.state.files, row)
        assert len(reads) == 2 and any("사자" in c.text for c in changed.corpus.values())
        app.state.files.put(pid, key, b"broken")
        with pytest.raises(Exception):  # noqa: B017  손상된 파일을 이전 색인으로 숨기지 않는다
            pipelines.load_artifacts(app.state.files, row)


def test_real_candidate_wins_when_facts_are_split_from_their_heading(client: TestClient, app):
    """후보를 고정하지 않는다. 제목과 사실이 다른 조각으로 갈라진 자료에서 실제 청킹 후보가 최종 평가까지 통과한다."""
    pid = data(client.post("/api/v1/projects", json={"name": "갈라진 제목", "language": "ko"}))["id"]
    base = f"/api/v1/projects/{pid}"
    rows, animals = [], ANIMALS.split()[:10]
    for n, city in enumerate(CITIES):
        parts = []
        for i, animal in enumerate(animals):
            fact = f"{animal} 정원은 {n * 10 + i + 3}마리다. 매일 아침에 수를 센다."
            parts += [
                f"{city} {i + 1}호 보호소 안내문이다. 이 시설은 {city} 시청이 관리하고 주말에는 문을 닫는다.",
                fact,
            ]
            question = f"{city} {i + 1}호 보호소의 {animal} 정원은 몇 마리인가요?"
            rows.append({"question": question, "gold_quotes": [{"doc": f"doc{n}.md", "quote": fact}]})
        text = "\n\n".join(parts)
        client.post(f"{base}/sources", files={"files": (f"doc{n}.md", text.encode())}).raise_for_status()
    drain(app)
    config = {"method": "paragraph", "max_chars": 60, "overlap_chars": 0}
    data(client.post(f"{base}/snapshots", json={"chunk_config": config}))
    drain(app)
    spec = data(client.post(f"{base}/recommendations", json={}))["candidates"][0]["spec"]
    data(client.put(f"{base}/pipelines/default/draft", json=spec))
    data(client.post(f"{base}/indexes", json={}))
    drain(app)
    vid = data(client.post(f"{base}/pipelines/default/versions", json={}))["id"]
    data(client.post(f"{base}/pipelines/default/versions/{vid}:activate"))
    dev = [r for i, r in enumerate(rows) if i % 5 == 0]
    test = [r for i, r in enumerate(rows) if i % 5]
    x = {
        "base": base,
        "dev": dataset(client, base, "탐색", dev, "dev"),
        "test": dataset(client, base, "최종", test, "test"),
    }
    run = optimize(client, app, x, k=1, stages=["chunking"])
    assert run["status"] == "awaiting_approval" and run["review"]["passed"], run["reason"]
    assert run["review"]["paired"]["ci95"][0] > 0 and run["review"]["cases"] == 32
    assert [(c["parameter"], c["before"], c["after"]) for c in run["recommended_diff"]][0] == ("max_chars", 60, 120)
    data(client.post(f"{base}/research/{run['id']}:approve", json={"confirmed": True}))
    hits = data(client.get(f"{base}/pipelines/default/versions"))
    assert next(v for v in hits if v["active"])["id"] == run["recommended_version_id"]


# ---------------------------------------------------------------- 독립 검토에서 찾은 결함


def begin(client: TestClient, app, x: dict[str, Any], phase: str | None = None, **over: Any) -> str:
    """실행을 접수하고 원하는 단계가 접수될 때까지만 진행한다."""
    run = data(client.post(f"{x['base']}/research:optimize", json=body(x, **over)))
    url = f"{x['base']}/research/{run['id']}"
    for _ in range(80):
        if phase is None or data(client.get(url))["phase"] == phase:
            return url
        jobs.run_one(app.state.db, app.state.files)
    raise AssertionError(phase)


@pytest.mark.parametrize("indexed", [True, False])
def test_new_sources_during_search_stop_before_the_final_questions(client: TestClient, app, monkeypatch, indexed):
    """활성 구성이 최신 자료를 따라가도 기준과 후보를 다른 자료로 재지 않는다. 최종 문항도 쓰지 않는다."""
    x = setup(client, app)
    force(monkeypatch, WIDE)
    url = begin(client, app, x, "opt_measure", stages=["search"])
    config = {"method": "paragraph", "max_chars": 200, "overlap_chars": 0}
    data(client.post(f"{x['base']}/snapshots", json={"chunk_config": config}))
    if indexed:
        while not any(s["chunk_config"]["max_chars"] == 200 for s in data(client.get(f"{x['base']}/snapshots"))):
            jobs.run_one(app.state.db, app.state.files)
        data(client.post(f"{x['base']}/indexes", json={}))
    drain(app)
    run = data(client.get(url))
    assert run["status"] == "completed" and "자료가 바뀌었어요" in run["reason"] and len(run["rounds"]) == 1
    assert run["review"] is None and active(client, x) == x["vid"]
    with app.state.db.session() as s:
        assert not s.scalars(select(EvaluationRow).where(EvaluationRow.split == "test")).all()


def test_only_the_snapshot_in_use_can_be_optimized(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    old = data(client.get(f"{x['base']}/snapshots"))[0]["id"]
    config = {"method": "paragraph", "max_chars": 200, "overlap_chars": 0}
    data(client.post(f"{x['base']}/snapshots", json={"chunk_config": config}))
    drain(app)
    pre = data(client.post(f"{x['base']}/research:optimize-preflight", json=plain(x, snapshot_id=old)))
    assert not pre["ready"] and pre["blocker"]["code"] == "CONDITION_MISMATCH"


def plain(x: dict[str, Any], **over: Any) -> dict[str, Any]:
    return {k: v for k, v in body(x, **over).items() if k != "confirmed"}


def test_missing_index_is_built_and_both_final_runs_use_the_same_sources(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    with app.state.db.session() as s:
        for row in s.scalars(select(IndexRow)):
            row.status = "failed"
    run = optimize(client, app, x, stages=["search"])
    assert run["status"] == "awaiting_approval" and run["pins_snapshot"] is True
    with app.state.db.session() as s:
        finals = s.scalars(select(EvaluationRow).where(EvaluationRow.split == "test")).all()
        assert len(finals) == 2 and len({e.snapshot_id for e in finals}) == 1


def test_interrupted_final_evaluation_continues_where_it_stopped(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    url = begin(client, app, x, "opt_final", stages=["search"])
    with app.state.db.session() as s:
        job = s.scalars(select(Job).where(Job.status == "queued", Job.kind == "evaluation.run")).first()
        assert job is not None
        job.status, stopped = "running", job.id
    research.recover(app.state.db)
    jobs.mark_interrupted(app.state.db)
    drain(app)
    assert data(client.get(url))["status"] == "interrupted"
    assert code(client.post(f"/api/v1/jobs/{stopped}:retry")) == "FINAL_TEST_USED"  # 연구 밖에서는 다시 못 한다
    data(client.post(f"{url}:resume"))
    drain(app)
    run = data(client.get(url))
    assert run["status"] == "awaiting_approval" and run["review"]["cases"] == 40
    with app.state.db.session() as s:
        ids = s.scalars(select(EvaluationRow.id).where(EvaluationRow.split == "test")).all()
        rows = s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id.in_(ids))).all()
        assert len(ids) == 2 and len(rows) == 80


def test_answer_errors_count_as_failures_and_lost_answers():
    before = [_case("a", "answered"), _case("b", "answered"), _case("t", "abstained", False)]
    after = [_case("a", "error"), _case("b", "answered"), _case("t", "error", False)]
    for row in (*before, *after):
        row.values = {}
    assert auto_optimize.safety(before, after)["failed"] == ["a", "t"]
    assert auto_optimize.safety(after, after)["failed"] == []
    assert auto_optimize.lost_answers(before, after)["lost"] == ["a"]


def test_one_broken_candidate_does_not_discard_earlier_gains(client: TestClient, app, monkeypatch):
    x = setup(client, app)

    def offers(raw: dict[str, Any], stage: str, k: int, **_: Any) -> list[dict[str, Any]]:
        if stage == "search":
            return [{"label": "후보 5개", "spec": optimize_plan._set(raw, "bm", k=5)}]
        broken = {"label": "못 만드는 색인", "spec": optimize_plan._set(raw, "ix", k1=0.9)}
        return [broken, {"label": "후보 4개", "spec": optimize_plan._set(raw, "bm", k=4)}] if stage == "rerank" else []

    monkeypatch.setattr(optimize_plan, "candidates", offers)
    real = pipelines.engine.build_node

    def build(spec: Any, *a: Any, **k: Any) -> Any:
        if any(n.params.get("k1") == 0.9 for n in spec.nodes):
            raise MemoryError("색인 메모리 부족")
        return real(spec, *a, **k)

    monkeypatch.setattr(pipelines.engine, "build_node", build)
    run = optimize(client, app, x, stages=["search", "rerank"])
    assert run["status"] == "awaiting_approval", run["reason"]
    last = run["rounds"][1]["candidates"]
    assert [c["outcome"] for c in last] == ["baseline", "incomplete", "unchanged"]
    assert last[1]["reasons"][0].startswith("색인을 만들지 못했어요")


def test_final_questions_that_cannot_be_scored_are_reported_first(client: TestClient, app):
    x = setup(client, app, tests=1)
    blank = [{"question": f"{i}번 등대는 언제 세웠나요?", "answerable": False} for i in range(30)]
    x["test"] = dataset(client, x["base"], "섞인 문항", [*x["rows"][30:40], *blank], "test")
    pre = data(client.post(f"{x['base']}/research:optimize-preflight", json=plain(x)))
    assert pre["ready"] and "10개" in pre["warnings"][0]
    x["test"] = dataset(client, x["base"], "답 없음", [{**q, "question": "또 " + q["question"]} for q in blank], "test")
    pre = data(client.post(f"{x['base']}/research:optimize-preflight", json=plain(x)))
    assert not pre["ready"] and pre["blocker"]["code"] == "FINAL_SET_REQUIRED"


def test_cancel_after_final_started_says_the_questions_are_spent(client: TestClient, app, monkeypatch):
    x = setup(client, app)
    force(monkeypatch, WIDE)
    url = begin(client, app, x, "opt_final", stages=["search"])
    assert "다시 쓸 수 없어요" in data(client.post(f"{url}:cancel"))["reason"]
    drain(app)
    assert data(client.get(url))["status"] == "cancelled" and active(client, x) == x["vid"]


def test_result_files_are_only_for_optimization_runs(client: TestClient, app):
    x = setup(client, app, tests=1)
    start = {"purpose": "정원 찾기", "dataset_id": x["dev"], "confirmed": True}
    rid = data(client.post(f"{x['base']}/research", json=start))["id"]
    drain(app)
    for name in ("report", "cases.csv"):
        assert code(client.get(f"{x['base']}/research/{rid}/{name}")) == "REPORT_UNSUPPORTED"


def test_restored_project_keeps_the_order_of_tied_chunks(client: TestClient, app):
    x = setup(client, app, tests=1)
    pid = x["base"].rsplit("/", 1)[1]
    raw = client.post(f"{x['base']}:export-project").content
    new_pid = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    with app.state.db.session() as s:
        orders = [
            [c.text for c in s.scalars(select(Chunk).where(Chunk.project_id == p).order_by(Chunk.id))]
            for p in (pid, new_pid)
        ]
    assert orders[0] == orders[1] and len(orders[0]) == 40


def test_sources_added_after_the_final_void_the_approval(client: TestClient, app, monkeypatch):
    """승인을 기다리는 동안 자료가 늘었으면 그 평가로는 승인할 수 없다. 확인 표시를 보내도 마찬가지다."""
    x = setup(client, app)
    force(monkeypatch, WIDE)
    run = optimize(client, app, x, stages=["search"])
    url = f"{x['base']}/research/{run['id']}"
    config = {"method": "paragraph", "max_chars": 50, "overlap_chars": 0}
    data(client.post(f"{x['base']}/snapshots", json={"chunk_config": config}))
    drain(app)
    assert data(client.get(url))["sources_changed"] is False  # 같은 내용의 스냅샷을 다시 만들었을 뿐이다
    client.post(
        f"{x['base']}/sources", files={"files": ("new.md", "제주 수달 정원은 9마리다.".encode())}
    ).raise_for_status()
    drain(app)
    data(client.post(f"{x['base']}/snapshots", json={"chunk_config": config}))
    drain(app)
    assert data(client.get(url))["sources_changed"] is True
    for extra in ({}, {"accept_changed_sources": True}):
        assert code(client.post(f"{url}:approve", json={"confirmed": True, **extra})) == "EVIDENCE_STALE"
    assert active(client, x) == x["vid"]
    assert data(client.get(url))["status"] == "awaiting_approval"


def test_read_characters_include_neighbours_and_evidence_limit(client: TestClient, app, monkeypatch):
    """화면의 '읽은 글자'는 답변에 실제로 넘긴 근거의 길이다."""
    x = setup(client, app, k=5, answer=True)

    def offers(raw: dict[str, Any], stage: str, k: int, **_: Any) -> list[dict[str, Any]]:
        wide = next(v for v in optimize_plan.improvement_graph.variants(raw, k) if v["technique"] == "expand.parent")
        return [wide, {"label": "근거 1개", "spec": optimize_plan._set(raw, "ans", evidence_k=1)}]

    monkeypatch.setattr(optimize_plan, "candidates", offers)
    run = optimize(client, app, x, mode="answer", stages=["generation"])
    base, wide, one = [c["context_chars"] for c in run["rounds"][0]["candidates"]]
    assert wide > base * 1.5 and one < base * 0.5


def test_default_limit_tries_every_kind_of_change():
    """단계마다 3개까지만 시험해도(제품 기본값) 한 종류가 자리를 다 차지하지 않는다."""
    raw = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": "s"}},
            {"id": "ix", "type": "index.bm25", "params": {"tokenizer": "kiwi"}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm", "type": "retrieve.bm25", "params": {"k": 5}},
            {"id": "ans", "type": "answer.extractive", "params": {}},
        ],
        "edges": [["src", "ix"], ["ix", "bm"], ["q", "bm"], ["q", "ans"], ["bm", "ans"]],
        "lanes": {"offline": ["src", "ix"], "online": ["q", "bm", "ans"]},
    }

    def first(spec: dict[str, Any], stage: str) -> list[str]:
        found = optimize_plan.candidates(spec, stage, 5, embedders=["onnx.e5_small_q8"], cross_models=[])
        return [c["label"] for c in found[:3]]

    assert "의미 검색 추가 onnx.e5_small_q8" in first(raw, "embedding")
    assert first(raw, "generation") == ["보류 기준 0.5", "답변 문장 1개", "보류 기준 0.7"]
    assert len({label.split()[0] for label in first(raw, "search")}) > 1  # BM25 값만 시험하지 않는다
    hybrid = optimize_plan.with_dense(raw, 5, "onnx.e5_small_q8")
    assert hybrid and first(hybrid, "search") == ["BM25 k1=0.9 b=0.4", "의미 검색 비중 0.7", "질의 확장 추가"]
