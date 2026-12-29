"""v6 A01 활용 목적 찾기: 자료에서 할 수 있는 일을 근거(원문 위치)와 함께 제안하고, 근거 없는 제안은 하지 않는다.

외부 호출 0. 자료는 시험 안에서 만든 합성 자료라 recall 같은 성능 근거로 쓰지 않는다.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs, opportunities, sources
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Document


@pytest.fixture
def app(tmp_path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def ok(r) -> Any:
    assert r.status_code < 300, r.text
    return r.json()["data"]


def upload(client: TestClient, app, files: dict[str, bytes]) -> str:
    pid = ok(client.post("/api/v1/projects", json={"name": "목적"}))["id"]
    if files:
        ok(client.post(f"/api/v1/projects/{pid}/sources", files=[("files", (n, b)) for n, b in files.items()]))
        jobs.run_pending(app.state.db, app.state.files)
    return pid


def workbook() -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    for row in (("지역", "2023년", "2024년"), ("서울", 1200, 1500), ("부산", 800, 900)):
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


POLICY = "# 휴가 규정\n\n제3조 연차는 1년에 15일이다.\n\n제4조 신청은 3일 전까지 해야 합니다.\n".encode()
LESSON = "# 1단원 광합성\n\n학습 목표: 광합성의 뜻을 말할 수 있다.\n\n확인 문제 1. 광합성에 필요한 것은?\n".encode()
NOTES = "# 회의 메모\n\n점심 메뉴를 정했다.\n".encode()


def found(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {o["goal"]: o for o in view["opportunities"]}


def assert_evidence_is_the_source(app, pid: str, items: list[dict[str, Any]]) -> None:
    """모든 근거 글은 그 리비전 정규화 텍스트의 그 범위와 글자까지 같다."""
    for e in items:
        text = sources.read_text(app.state.files, pid, e["revision_id"])
        assert e["quote"] and text[e["char_start"] : e["char_end"]] == e["quote"]
        assert len(e["quote"]) <= opportunities.QUOTE


def test_each_suggestion_comes_from_the_materials_with_its_location(client: TestClient, app):
    pid = upload(client, app, {"매출.xlsx": workbook(), "휴가 규정.md": POLICY, "광합성.md": LESSON})
    view = ok(client.get(f"/api/v1/projects/{pid}/opportunities"))
    got = found(view)
    assert view["documents"] == 3 and view["basis"] == "rule"
    assert {"numbers", "ask", "practice"} <= set(got)
    assert [e["document"] for e in got["numbers"]["evidence"]] == ["매출.xlsx"]
    assert {e["document"] for e in got["practice"]["evidence"]} == {"광합성.md"}
    assert "휴가 규정.md" in {e["document"] for e in got["ask"]["evidence"]}
    assert got["practice"]["tools"] == ["practice"]
    for o in view["opportunities"]:
        assert o["evidence"] and o["hits"] >= len(o["evidence"]) and o["strength"] in ("strong", "some")
        assert_evidence_is_the_source(app, pid, o["evidence"])


def test_nothing_is_suggested_without_evidence(client: TestClient, app):
    assert ok(client.get(f"/api/v1/projects/{upload(client, app, {})}/opportunities"))["opportunities"] == []
    pid = upload(client, app, {"메모.md": NOTES})
    got = found(ok(client.get(f"/api/v1/projects/{pid}/opportunities")))
    # 읽은 글이 있으니 묻고 답하기만 된다. 표·학습·요구사항·판 비교는 근거가 없어 제안하지 않는다.
    assert set(got) == {"ask"} and got["ask"]["strength"] == "some"
    assert_evidence_is_the_source(app, pid, got["ask"]["evidence"])


def test_two_versions_of_one_document_suggest_comparing_changes(client: TestClient, app):
    old = "# 요금 안내\n\n" + "".join(f"{i}번 항목의 요금은 {i * 100}원입니다.\n\n" for i in range(1, 30))
    new = old.replace("29번 항목의 요금은 2900원", "29번 항목의 요금은 3100원")
    pid = upload(client, app, {"요금 2023.md": old.encode(), "요금 2024.md": new.encode()})
    got = found(ok(client.get(f"/api/v1/projects/{pid}/opportunities")))
    assert got["compare"]["documents"] == 2 and got["compare"]["strength"] == "strong"
    assert {e["document"] for e in got["compare"]["evidence"]} == {"요금 2023.md", "요금 2024.md"}
    # 글자까지 같은 사본은 비교할 것이 없다
    same = upload(client, app, {"a.md": old.encode(), "b.md": old.encode()})
    assert "compare" not in found(ok(client.get(f"/api/v1/projects/{same}/opportunities")))


def test_purpose_dialogue_shows_but_never_saves_the_suggestions(client: TestClient, app):
    pid = upload(client, app, {"매출.xlsx": workbook()})
    view = ok(client.get(f"/api/v1/projects/{pid}/purpose"))
    assert "numbers" in found(view["discovered"])
    goals = next(x for x in view["steps"] if x["id"] == "goals")
    assert goals["state"] == "open" and goals["value"] == "UNKNOWN"


def test_other_projects_and_deleted_documents_are_not_read(client: TestClient, app):
    pid = upload(client, app, {"광합성.md": LESSON})
    assert client.get("/api/v1/projects/prj_missing/opportunities").status_code == 404
    doc = ok(client.get(f"/api/v1/projects/{pid}/sources"))[0]["id"]
    assert "practice" in found(ok(client.get(f"/api/v1/projects/{pid}/opportunities")))
    with app.state.db.session() as s:
        s.get(Document, doc).deleted_at = datetime.now(UTC)
        s.commit()
    view = ok(client.get(f"/api/v1/projects/{pid}/opportunities"))
    assert view["documents"] == 0 and view["opportunities"] == []


def test_table_header_words_do_not_make_a_lesson_or_policy():
    rows = [{"kind": "table_row", "text": "시트 S / 행 1 | A1 (규정): 학습 목표 | B1 (금액): 1,200"}]
    got = opportunities._signals(rows)
    assert set(got) == {"numbers"}
    assert opportunities._signals([{"kind": "table_row", "text": "시트 S / 행 1 | A1 (구분): 서울"}]) == {}
