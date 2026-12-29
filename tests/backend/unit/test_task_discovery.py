"""v6 A02 도구 추천·A04 적합성 판정·C03 계획 완료 수집기: 예측만 채우고 기대값·출처는 그대로 옮긴다."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import acceptance_collect as collect
from rag_studio.application import acceptance_kits as kits
from rag_studio.application import jobs
from rag_studio.runtime import suitability, task_discovery
from rag_studio.settings import Settings
from rag_studio.storage.models_data import ResearchRunRow, ResearchStepRow


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.mark.parametrize(
    ("role", "goal", "first"),
    [
        ("student", "시험 전에 복습 문제로 공부하고 싶어요", "practice"),
        ("researcher", "논문 주장마다 근거와 출처를 확인하고 싶어요", "claims"),
        ("developer", "검색 품질이 낮아 파이프라인 구성과 청크 설정을 점검", "pipeline"),
        ("designer_pm", "사용자 인터뷰에서 요구사항을 정리", "needs"),
        ("worker", "작년과 올해 규정이 바뀐 차이를 비교", "compare"),
        ("worker", "표의 월별 합계와 평균을 계산", "numbers"),
    ],
)
def test_recommendation_puts_the_fitting_tool_first_with_reasons(role, goal, first):
    got = task_discovery.recommend(role, goal)
    assert got["tools"][0]["tool"] == first and len(got["tools"]) == 3
    assert any(r.startswith("단서:") for r in got["tools"][0]["reasons"])


def test_recommendation_without_goal_falls_back_to_role_and_rejects_unknown_role():
    assert task_discovery.recommend("teacher", "")["tools"][0]["tool"] == "practice"
    with pytest.raises(ValueError):
        task_discovery.recommend("pirate", "x")


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("사내 규정 문서에서 출장비 근거를 찾아 답해 줘", "rag"),
        ("주문 테이블에서 월별 매출 합계와 건수를 뽑아 줘", "sql"),
        ("매일 아침 알림을 보내고 일정을 자동으로 예약해 줘", "agent"),
        ("이 문장을 영어로 번역하고 다듬어 줘", "general"),
        ("안녕", "unsure"),
    ],
)
def test_suitability_labels_and_stays_unsure_without_cues(text, label):
    got = suitability.classify(text)
    assert got["label"] == label
    if label != "unsure":
        assert got["cues"][label]


def test_suitability_tie_is_unsure():
    assert suitability.classify("문서에서 합계")["label"] == "unsure"


def test_collectors_fill_predictions_and_keep_labels_and_source():
    body = {
        "source": "independent",
        "collected_by": "전문가",
        "collected_at": "2026-12-29",
        "tasks": [
            {"task_id": f"t{i}", "role": "student", "goal": "복습 문제 시험", "expected": ["practice"]}
            for i in range(20)
        ],
    }
    out = collect.tasks_a02(body)
    assert out["source"] == "independent" and out["records"][0]["expected"] == ["practice"]
    assert out["records"][0]["predicted"][0] == "practice"
    assert kits.score(out)["verdict"] == "PASS"
    cases = {
        "source": "sample",
        "collected_by": "x",
        "collected_at": "x",
        "cases": [{"case_id": "c1", "text": "테이블 쿼리로 합계", "expected": "sql"}],
    }
    got = collect.cases_a04(cases)
    assert got["records"] == [{"case_id": "c1", "expected": "sql", "predicted": "sql"}]
    assert kits.score(got)["verdict"] == "TOO_FEW"
    with pytest.raises(kits.KitError):
        collect.tasks_a02({"tasks": [{"task_id": "t", "role": "pirate", "goal": "x"}]})


def test_api_endpoints(app):
    c = TestClient(app)
    r = c.get("/api/v1/tools:recommend", params={"role": "developer", "goal": "정확도 평가"})
    assert r.status_code == 200 and r.json()["data"]["tools"][0]["tool"] == "evaluate"
    assert c.get("/api/v1/tools:recommend", params={"role": "x"}).status_code == 422
    assert c.post("/api/v1/suitability:classify", json={"text": "DB 쿼리로 집계"}).json()["data"]["label"] == "sql"
    assert c.post("/api/v1/suitability:classify", json={"text": ""}).status_code == 422
    body = {
        "source": "sample",
        "collected_by": "x",
        "collected_at": "x",
        "tasks": [{"task_id": "t", "role": "student", "goal": "복습", "expected": ["practice"]}],
    }  # noqa: E501
    assert c.post("/api/v1/acceptance/kits/A02:collect", json=body).json()["data"]["kit"] == "A02"


def test_c03_collector_reads_finished_research_runs(app):
    c = TestClient(app)
    pid = c.post("/api/v1/projects", json={"name": "연구"}).json()["data"]["id"]
    other = c.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    with app.state.db.session() as s:
        for rid, status, n in (("res_a", "completed", 3), ("res_b", "failed", 1), ("res_c", "awaiting_approval", 5)):
            s.add(ResearchRunRow(id=rid, project_id=pid, kind="improve", status=status, config={}, state={}))
            s.flush()
            for i in range(n):
                s.add(
                    ResearchStepRow(
                        id=jobs.new_id("st"), project_id=pid, run_id=rid, seq=i, kind="plan", source="engine", detail={}
                    )
                )
        s.commit()
    body = {
        "source": "independent",
        "collected_by": "x",
        "collected_at": "x",
        "tasks": [
            {"task_id": "a", "research_run_id": "res_a", "necessary_steps": 3},
            {"task_id": "b", "research_run_id": "res_b", "necessary_steps": 2},
            {"task_id": "c", "research_run_id": "res_c", "necessary_steps": 4},
        ],
    }
    r = c.post(f"/api/v1/projects/{pid}/acceptance/kits/C03:collect", json=body).json()["data"]
    assert [(x["completed"], x["steps"]) for x in r["records"]] == [(True, 3), (False, 1), (True, 5)]
    assert kits.score(r)["verdict"] == "TOO_FEW"  # 20개 미만
    assert c.post(f"/api/v1/projects/{other}/acceptance/kits/C03:collect", json=body).status_code == 422
