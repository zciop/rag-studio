"""P4-03 자동 평가 설계: 자료에 맞는 초안, 다른 길로 확인, 유사 문서 묶음 단위 분할, 점수 확정 조건."""

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from rag_studio.app import create_app
from rag_studio.application import auto_evaluation, datasets, jobs
from rag_studio.runtime import question_design as qd
from rag_studio.settings import Settings
from rag_studio.storage.db import Project
from rag_studio.storage.models_data import Dataset


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "실적"
    for row in (["지점", "방문객", "예약"], ["강릉", 320, 140], ["속초", 510, 260], ["양양", 95, 41]):
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


TOPICS = [
    ("자전거", "대여 기간", 3),
    ("도서", "연체료", 200),
    ("회의실", "사용 시간", 4),
    ("캠핑", "정원", 12),
    ("강좌", "수강료", 900),
]
UNITS = {"대여 기간": "일", "연체료": "원", "사용 시간": "시간", "정원": "명", "수강료": "원"}


def project(client: TestClient, app, extra: list[tuple[str, bytes]] | None = None) -> str:
    pid = client.post("/api/v1/projects", json={"name": "평가"}).json()["data"]["id"]
    files = [
        (
            f"{a} 안내.md",
            f"# {a} 안내\n{a} {b}은 {n}{UNITS[b]}입니다.\n{a} 담당자는 매주 {n + 1}회 점검합니다.\n".encode(),
        )
        for a, b, n in TOPICS
    ]
    files += [("지점 실적.xlsx", workbook()), *(extra or [])]
    r = client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files])
    assert r.is_success, r.text
    drain(app)
    assert client.post(f"/api/v1/projects/{pid}/snapshots", json={}).is_success
    drain(app)
    return pid


def generate(client: TestClient, app, pid: str, count: int = 30) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/auto-evaluation", json={"count": count})
    assert r.status_code == 202, r.text
    drain(app)
    job = client.get(f"/api/v1/jobs/{r.json()['data']['job_id']}").json()["data"]
    assert job["status"] == "succeeded", job
    return client.get(f"/api/v1/projects/{pid}/datasets").json()["data"][0]


def cases_of(client: TestClient, pid: str, did: str) -> list[dict]:
    return client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]


def test_drafts_fit_the_material(client: TestClient, app):
    pid = project(client, app)
    d = generate(client, app, pid)
    assert d["split_policy"] == "documents" and not d["frozen"]
    record = d["generation_history"][0]
    plan = {x["type"]: x for x in record["design"]}
    assert plan["fact"]["made"] and plan["table"]["made"] and plan["numerical"]["made"] and plan["unanswerable"]["made"]
    assert plan["cross_language"] == {
        "type": "cross_language",
        "difficulty": "medium",
        "available": 0,
        "made": 0,
        "reason": "ONE_LANGUAGE",
    }
    cases = cases_of(client, pid, d["id"])
    by_question = {c["question"]: c for c in cases}
    assert by_question["'도서 안내'에서 도서 연체료은 얼마인가요?"]["reference_answer"] == "200원"
    diff = next(c for c in cases if c["qtype"] == "numerical")
    assert "방문객" in diff["question"] and diff["reference_answer"] in {"180", "250", "54"}
    assert all(c["review_status"] == "draft" and c["split"] is None for c in cases)
    assert all(bool(c["gold_locators"]) == c["answerable"] for c in cases)
    assert sum(not c["answerable"] for c in cases) <= 0.25 * 30 + 1
    assert set(record["difficulty"]) == {c["id"] for c in cases}
    # 같은 seed, 같은 자료를 다시 만들면 이미 있는 질문은 되풀이하지 않는다
    generate(client, app, pid)
    again = [c["question"] for c in cases_of(client, pid, d["id"])]
    assert len(again) == len(set(again))


def test_second_request_joins_the_running_job(client: TestClient, app):
    pid = project(client, app)
    a = client.post(f"/api/v1/projects/{pid}/auto-evaluation", json={}).json()["data"]["job_id"]
    b = client.post(f"/api/v1/projects/{pid}/auto-evaluation", json={}).json()["data"]["job_id"]
    assert a == b
    drain(app)


def test_conflicting_documents_are_sent_to_review(client: TestClient, app):
    extra = [
        ("도서 이용 공지.md", "# 도서 이용 공지\n도서 연체료은 500원입니다.\n기타 문의는 창구에서 받습니다.\n".encode())
    ]
    pid = project(client, app, extra)
    d = generate(client, app, pid, 40)
    flags = d["generation_history"][0]["quality_flags"]
    asked = {c["question"]: flags.get(c["id"], []) for c in cases_of(client, pid, d["id"])}
    assert "conflicting_sources" in asked["'도서 안내'에서 도서 연체료은 얼마인가요?"]


def review_all(client: TestClient, app, pid: str, did: str) -> None:
    preview = client.post(f"/api/v1/projects/{pid}/datasets/{did}:bulk-review-preview", json={}).json()["data"]
    assert preview["eligible"]
    body = {"token": preview["token"], "confirmed": True}
    assert client.post(f"/api/v1/projects/{pid}/datasets/{did}:bulk-review", json=body).is_success


def test_only_reviewed_cases_split_by_document_group(client: TestClient, app):
    copy = "# 자전거 안내\n자전거 대여 기간은 3일입니다.\n자전거 담당자는 매주 4회 점검합니다. \n".encode()
    pid = project(client, app, [("자전거 사본.md", copy)])
    d = generate(client, app, pid)
    assert d["generation_history"][0]["similar_left_out"] == 1  # 거의 같은 문서는 하나만 쓴다
    did = d["id"]
    before = client.get(f"/api/v1/projects/{pid}/datasets/{did}/readiness").json()["data"]
    assert not before["can_confirm"] and [b["code"] for b in before["blockers"]] == ["NO_REVIEWED"]
    review_all(client, app, pid, did)
    ready = client.get(f"/api/v1/projects/{pid}/datasets/{did}/readiness").json()["data"]
    assert not ready["can_confirm"] and "TEST_SMALL" in [b["code"] for b in ready["blockers"]]
    assert all(ready["splits"].values())
    frozen = client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze")
    assert frozen.is_success, frozen.text
    assert frozen.json()["data"]["next"]["split_policy"] == "documents"
    rows = cases_of(client, pid, did)
    assert all((c["split"] is not None) == (c["review_status"] == "reviewed") for c in rows)
    where: dict[str, set[str]] = {}
    for c in rows:
        if c["split"]:
            for g in c["gold_locators"]:
                where.setdefault(g["document_id"], set()).add(c["split"])
    assert where and all(len(v) == 1 for v in where.values())


def test_near_duplicate_documents_share_a_split_in_older_datasets(client: TestClient, app):
    """사람이 만든 평가셋도 거의 같은 두 문서의 문항이 dev와 test로 갈리지 않는다."""
    body = "".join(f"제{i}조 이용자는 시설 {i}번 구역을 신청한 뒤 사용할 수 있습니다.\n" for i in range(1, 60))
    extra = [(f"규정 {x}.md", f"# 이용 규정 {x}\n{body}".encode()) for x in "가나"]
    pid = project(client, app, extra)
    docs = {d["name"]: d for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "직접"}).json()["data"]["id"]
    topics = [
        "보증금 반환",
        "야간 조명",
        "예약 취소",
        "주말 근무",
        "소방 점검",
        "승강기 수리",
        "급식 단가",
        "난방 온도",
    ]
    for i, topic in enumerate(topics):
        doc = docs[f"규정 {'가나'[i % 2]}.md"]
        gold = {
            "document_id": doc["id"],
            "revision_id": doc["current_revision"]["id"],
            "page": None,
            "char_start": 0,
            "char_end": 5,
        }
        r = client.post(
            f"/api/v1/projects/{pid}/datasets/{did}/cases",
            json={"question": f"{topic}은 어떻게 정하나요?", "gold_locators": [gold]},
        )
        cid = r.json()["data"]["id"]
        assert client.patch(f"/api/v1/projects/{pid}/cases/{cid}", json={"review_status": "reviewed"}).is_success
    with app.state.db.session() as s:
        d = s.get(Dataset, did)
        assert d.split_policy == "internal"
        assert len(set(datasets.plan_splits(s, d, datasets.cases_of(s, did)).values())) == 1


def test_other_project_cannot_read_readiness(client: TestClient, app):
    pid = project(client, app)
    d = generate(client, app, pid)
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    assert client.get(f"/api/v1/projects/{other}/datasets/{d['id']}/readiness").status_code == 404
    assert client.post(f"/api/v1/projects/{pid}/auto-evaluation", json={"count": 0}).status_code == 422


def source(doc: str, title: str, text: str) -> qd.Source:
    return qd.Source(f"c-{doc}", doc, f"r-{doc}", title, None, 0, text, doc)


def test_checker_catches_a_wrong_answer_and_an_ambiguous_blank():
    text = "The pump ran for 40 hours. Then it was cleaned."
    made = qd.design([source("a", "Pump log", text)], {}, 10).drafts
    draft = next(d for d in made if d.kind == "cloze")
    assert qd.check(draft, {"r-a": text}, "r-a", set(), lambda _: None) == []
    wrong = qd.Draft(draft.question, "41 hours", draft.kind, draft.golds, draft.group, draft.quotes)
    assert qd.check(wrong, {"r-a": text}, "r-a", set(), lambda _: None) == ["evaluator_disagrees"]
    twice = text + " The pump ran for 55 hours."
    assert "evaluator_disagrees" in qd.check(draft, {"r-a": twice}, "r-a", set(), lambda _: None)
    moved = {"r-a": "x" + text}
    assert "source_mismatch" in qd.check(draft, moved, "r-a", set(), lambda _: None)


def test_natural_questions_from_plain_sentences():
    text = (
        "지게차는 32대를 보유하고 있다.\n야간 근무 인원은 81명이며 교대로 일한다.\n점검은 약 40분 걸리는 편이다.\n"
        "The parking lot size is 90 units.\n"
    )
    asked = {d.question for d in qd.design([source("a", "보고", text)], {}, 20).drafts if d.answerable}
    assert "'보고'에서 지게차는 몇 대를 보유하고 있나요?" in asked
    assert "'보고'에서 야간 근무 인원은 얼마인가요?" in asked
    assert "According to '보고', what is the parking lot size?" in asked
    assert any("___" in q and "점검은" in q for q in asked)  # 바꿀 수 없는 문장은 빈칸으로 묻는다


def test_repeated_sentence_with_two_values_is_not_asked():
    text = "The pump ran for 40 hours.\nThe pump ran for 55 hours.\n"
    kinds = {d.kind for d in qd.design([source("a", "Pump log", text)], {}, 10).drafts}
    assert kinds == {"unanswerable"}


def test_unanswerable_share_is_capped():
    text = "The pump ran for 40 hours.\n"
    drafts = qd.design([source("a", "Pump log", text)], {}, 20).drafts
    # 요청한 수(20)가 아니라 실제로 만든 문항을 기준으로 센다
    assert drafts and sum(not d.answerable for d in drafts) == 1


def test_default_count_is_within_bounds():
    assert 1 <= auto_evaluation.DEFAULT_COUNT <= auto_evaluation.MAX_COUNT


def readiness(client: TestClient, pid: str, did: str) -> dict[str, int]:
    data = client.get(f"/api/v1/projects/{pid}/datasets/{did}/readiness").json()["data"]
    assert data["can_confirm"] is (not data["blockers"])
    return {b["code"]: b["count"] for b in data["blockers"]}


def test_bulk_approval_alone_does_not_confirm_the_score(client: TestClient, app):
    pid = project(client, app)
    did = generate(client, app, pid)["id"]
    review_all(client, app, pid, did)
    assert client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").is_success
    test = [c for c in cases_of(client, pid, did) if c["split"] == "test"]
    assert test and readiness(client, pid, did)["BULK_APPROVED"] == len(test)
    # 다음 버전도 어떤 문항을 한꺼번에 승인했는지 기억한다. 하나씩 확인하면 빠진다
    nxt = next(d["id"] for d in client.get(f"/api/v1/projects/{pid}/datasets").json()["data"] if d["parent_id"] == did)
    copied = [c for c in cases_of(client, pid, nxt) if c["split"] == "test"]
    assert readiness(client, pid, nxt)["BULK_APPROVED"] == len(copied) == len(test)
    for left, c in zip(range(len(copied) - 1, -1, -1), copied, strict=True):
        r = client.patch(f"/api/v1/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
        assert r.is_success, r.text
        assert readiness(client, pid, nxt).get("BULK_APPROVED", 0) == left


def test_human_dataset_with_design_documents_in_the_final_test_is_not_confirmed(client: TestClient, app):
    """사람이 만든 평가셋도 자동 구성이 이미 본 자료로 최종 시험을 치면 확정하지 않는다."""
    pid = project(client, app)
    docs = {d["name"]: d for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "직접"}).json()["data"]["id"]
    asked = ["대여 절차", "분실 신고", "냉방 온도", "취소 수수료", "강사 소개", "안전 교육", "우천 대비", "보험 가입"]
    for i, topic in enumerate(asked):
        doc = docs[f"{TOPICS[i % len(TOPICS)][0]} 안내.md"]
        gold = {"document_id": doc["id"], "revision_id": doc["current_revision"]["id"], "page": None}
        body = {"question": f"{topic}은 어떻게 되나요?", "gold_locators": [{**gold, "char_start": 0, "char_end": 5}]}
        cid = client.post(f"/api/v1/projects/{pid}/datasets/{did}/cases", json=body).json()["data"]["id"]
        assert client.patch(f"/api/v1/projects/{pid}/cases/{cid}", json={"review_status": "reviewed"}).is_success
    assert client.post(f"/api/v1/projects/{pid}/datasets/{did}:freeze").is_success
    assert "SEEN_IN_DESIGN" not in readiness(client, pid, did)
    test = [c for c in cases_of(client, pid, did) if c["split"] == "test"]
    with app.state.db.session() as s:
        row = s.get(Project, pid)
        row.settings = {**(row.settings or {}), datasets.DESIGNED: [test[0]["gold_locators"][0]["document_id"]]}
    assert readiness(client, pid, did)["SEEN_IN_DESIGN"] >= 1
