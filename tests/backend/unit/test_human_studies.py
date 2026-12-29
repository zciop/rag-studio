"""v6 사람 참여 평가: 가린 칸은 참여자에게 안 보이고, 첫 응답만 받고, 확인하고 닫은 연구만 독립 근거가 된다."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.settings import Settings


@pytest.fixture
def client(tmp_path: Path, migrated_url: str):
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )  # noqa: E501
    try:
        yield TestClient(app)
    finally:
        app.state.db.engine.dispose()


def study(client: TestClient, kit: str, items: list[dict[str, Any]]) -> tuple[str, str]:
    pid = client.post("/api/v1/projects", json={"name": "사람 평가"}).json()["data"]["id"]
    r = client.post(f"/api/v1/projects/{pid}/human-studies", json={"kit": kit, "title": f"{kit} 연구", "items": items})
    assert r.status_code == 201, r.json()
    return pid, r.json()["data"]["id"]


def answer(client: TestClient, pid: str, sid: str, who: str, item: str, value: dict[str, Any], rater: str = ""):
    return client.post(
        f"/api/v1/projects/{pid}/human-studies/{sid}/responses",
        json={"participant": who, "item_id": item, "rater": rater, "answer": value},
    )


def trust_items() -> list[dict[str, Any]]:
    items = []
    for cond in ("baseline", "calibrated"):
        for i in range(30):
            items.append(
                {"item_id": f"{cond}-{i}", "prompt": f"답 {i}", "condition": cond, "answer_correct": i % 2 == 0}
            )
    return items


def test_trust_study_hides_correctness_and_counts_only_after_confirmed_close(client):
    pid, sid = study(client, "E06", trust_items())
    shown = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}").json()["data"]
    assert shown["items"] and all("answer_correct" not in i for i in shown["items"])  # 참여자에게 정답 여부를 가린다
    for item in shown["items"]:
        wrong = int(item["item_id"].split("-")[1]) % 2 == 1
        # 표시가 없을 때는 틀린 답도 믿고, 신뢰 표시가 있을 때는 틀린 답을 거른다
        accepted = not (wrong and item["condition"] == "calibrated")
        assert answer(client, pid, sid, "참여자1", item["item_id"], {"accepted": accepted}).status_code == 201
    early = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]
    assert early["result"]["verdict"] == "NOT_EVIDENCE" and early["note"]
    client.post(f"/api/v1/projects/{pid}/human-studies/{sid}:close", json={"confirm_real_people": True})
    done = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]
    assert done["result"]["verdict"] == "PASS" and done["payload"]["source"] == "independent"
    assert done["result"]["metrics"]["wrong_accept"] == {"baseline": 1.0, "calibrated": 0.0}
    assert answer(client, pid, sid, "참여자2", "baseline-0", {"accepted": True}).status_code == 409  # 닫힌 뒤


def test_close_without_confirmation_stays_rehearsal(client):
    pid, sid = study(client, "B06", [{"item_id": f"t{i}", "prompt": "과업"} for i in range(10)])
    for i in range(10):
        answer(client, pid, sid, "p1", f"t{i}", {"success": True, "safety_violation": False})
    client.post(f"/api/v1/projects/{pid}/human-studies/{sid}:close", json={})
    d = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]
    assert d["payload"]["source"] == "sample" and d["result"]["verdict"] == "NOT_EVIDENCE"


def test_double_scoring_needs_both_raters_and_refuses_duplicates(client):
    pid, sid = study(
        client, "E09", [{"item_id": f"i{i}", "prompt": "답안", "choices": ["right", "wrong"]} for i in range(30)]
    )  # noqa: E501
    proto = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}").json()["data"]["protocol"]
    assert proto["raters"] == ["a", "b"]
    for i in range(30):
        label = "right" if i < 20 else "wrong"
        answer(client, pid, sid, "채점자1", f"i{i}", {"label": label}, "a")
        answer(client, pid, sid, "채점자2", f"i{i}", {"label": label if i != 0 else "wrong"}, "b")
    assert answer(client, pid, sid, "채점자1", "i0", {"label": "wrong"}, "a").status_code == 409  # 첫 응답만
    assert answer(client, pid, sid, "채점자1", "i1", {"label": "maybe"}, "a").status_code == 422  # 고를 수 있는 값만
    assert answer(client, pid, sid, "채점자3", "i1", {"label": "right"}, "c").status_code == 422
    client.post(f"/api/v1/projects/{pid}/human-studies/{sid}:close", json={"confirm_real_people": True})
    d = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]
    assert d["result"]["metrics"]["disagree"] == ["i0"] and d["result"]["verdict"] == "PASS"


def test_expert_labelling_hides_tool_prediction(client):
    items = [
        {
            "item_id": f"c{i}",
            "prompt": "DB 합계 질문",
            "predicted": "sql",
            "choices": ["rag", "sql", "agent", "general"],
        }
        for i in range(40)
    ]  # noqa: E501
    pid, sid = study(client, "A04", items)
    shown = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}").json()["data"]["items"]
    assert all("predicted" not in i for i in shown)
    for i in range(40):
        answer(client, pid, sid, "전문가", f"c{i}", {"expected": "sql" if i < 37 else "rag"})
    client.post(f"/api/v1/projects/{pid}/human-studies/{sid}:close", json={"confirm_real_people": True})
    r = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]["result"]
    assert r["metrics"]["accuracy"] == round(37 / 40, 4) and r["verdict"] == "PASS"


def test_self_report_compares_level_with_task_scores(client):
    pid, sid = study(client, "A06", [{"item_id": "t1", "prompt": "과업"}, {"item_id": "t2", "prompt": "과업"}])
    for i in range(20):
        answer(client, pid, sid, f"p{i}", "t1", {"self_report": "expert", "task_score": 0.9})
        answer(client, pid, sid, f"p{i}", "t2", {"self_report": "expert", "task_score": 0.85 if i < 18 else 0.3})
    client.post(f"/api/v1/projects/{pid}/human-studies/{sid}:close", json={"confirm_real_people": True})
    r = client.get(f"/api/v1/projects/{pid}/human-studies/{sid}/analysis").json()["data"]["result"]
    assert r["n"] == 20 and r["metrics"]["accuracy"] == 0.9


@pytest.mark.parametrize(
    ("value", "who"),
    [
        ({"success": "yes", "safety_violation": False}, "p1"),
        ({"success": True}, "p1"),
        ({"success": True, "safety_violation": False, "email": "x"}, "p1"),
        ({"success": True, "safety_violation": False}, "someone@example.com"),
        ({"success": True, "safety_violation": False, "note": "가" * 201}, "p1"),
    ],
)
def test_bad_responses_are_refused(client, value, who):
    pid, sid = study(client, "C10", [{"item_id": "t1", "prompt": "과업"}])
    assert answer(client, pid, sid, who, "t1", value).status_code == 422


def test_protocols_and_isolation(client):
    assert client.get("/api/v1/human-studies/protocols/E06").json()["data"]["blinded"] == ["answer_correct"]
    assert client.get("/api/v1/human-studies/protocols/F05").status_code == 404  # 사람이 아니라 호스트로 잰다
    pid, sid = study(client, "E03", [{"item_id": "a", "prompt": "x", "condition": "baseline"}])
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/human-studies/{sid}").status_code == 404
    bad = client.post(
        f"/api/v1/projects/{pid}/human-studies",
        json={"kit": "E03", "title": "t", "items": [{"item_id": "a", "prompt": "x"}]},
    )  # noqa: E501
    assert bad.status_code == 422  # 조건 없는 문항
    assert [s["id"] for s in client.get(f"/api/v1/projects/{pid}/human-studies").json()["data"]] == [sid]
