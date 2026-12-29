"""P4-02 문서 읽기 방법 비교: 같은 PDF·문항으로 재고, 한쪽에 치우치지 않으며, 자료는 바꾸지 않는다."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.adapters import parsers
from rag_studio.app import create_app
from rag_studio.application import auto_design, budget, jobs, reader_compare
from rag_studio.runtime import generate, local_runner, question_design
from rag_studio.runtime.chunking import ChunkConfig
from rag_studio.settings import Settings

_spec = importlib.util.spec_from_file_location(
    "studio_recovery_docs", Path(__file__).parents[3] / "scripts" / "studio_recovery_docs.py"
)
assert _spec and _spec.loader
docs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = docs
_spec.loader.exec_module(docs)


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


def targets(*kinds: str, parser: str = "pdf.pypdf") -> list[reader_compare.Target]:
    out = []
    for i, kind in enumerate(kinds):
        d = docs.document(kind, f"rc{i}")
        out.append(reader_compare.Target(f"rev{i}", f"doc{i}", d["name"], d["title"], f"doc{i}", parser, d["data"]))
    return out


def run(corpus: Any, drafts: Any, spans: Any) -> dict[str, Any]:
    from rag_studio.application import pipelines

    spec = pipelines.parse_spec(local_runner.bm25_spec("multilingual"))
    return auto_design.measure(local_runner.Runner(spec, local_runner.build(spec, list(corpus))), drafts, spans)


def test_every_reader_gets_the_same_questions_at_its_own_location():
    items = targets("ruled", "borderless", "text")
    readings = {n: reader_compare.read(items, n, ChunkConfig(), lambda: None) for n in reader_compare.READERS}
    drafts, origin = reader_compare.shared_questions(readings, {})
    asked = {n: [d.question for d in ds] for n, ds in drafts.items()}
    assert len({tuple(q) for q in asked.values()}) == 1 and asked["pdf.pypdf"]
    assert origin["pdf.recovered"] > 0
    for name, ds in drafts.items():
        for d in ds:
            for g in d.golds:
                here = readings[name].texts[g.revision_id][g.start : g.end]
                assert here.strip()
                if d.kind == "table":  # 표의 칸은 읽기마다 글 모양이 달라도 같은 값을 가리킨다
                    assert d.answer and d.answer in here


def test_design_grades_a_table_answer_by_its_result_not_by_the_cells_it_used():
    """평가·실패 분석과 같은 기준: 계산에 쓴 재료는 섞인 다른 값이 아니고, 재료에만 있는 정답은 맞음이 아니다."""

    class Fake:
        def ask(self, _q: str) -> Any:
            told = "75\n계산: 30 + 45"
            result = generate.GenResult(told, [], "answered", notes={"table": {"result": "75"}})
            return local_runner.Outcome(result, (), ())

    def graded(answer: str) -> dict[str, Any]:
        d = question_design.Draft("합계는?", answer, "numerical", (), "g")
        return auto_design.measure(Fake(), [d], {})  # type: ignore[arg-type]

    assert graded("75")["right"] == 1
    assert graded("30")["wrong"] == 1


def test_a_value_seen_twice_on_the_page_has_no_single_place():
    text = "A 100\nB 100\nC 300"
    r = reader_compare.Reading({"r": text}, [], {}, [], {"r": [(0, len(text), 1)]}, 0)
    assert reader_compare.place(r, "r", 1, "없는 줄", ["100"]) is None
    assert reader_compare.place(r, "r", 1, "없는 줄", ["300"]) == (14, 17)
    assert reader_compare.place(r, "r", 1, "B | 100", []) == (6, 11)
    assert reader_compare.place(r, "r", 2, "없는 줄", ["300"]) is None  # 다른 쪽에서 찾지 않는다


def test_table_documents_prefer_the_reader_that_rebuilds_tables():
    items = targets("ruled", "borderless", "ruled", "borderless", "text")
    got = reader_compare.compare(items, ChunkConfig(), [], {}, run)
    rows = {r["id"]: r for r in got["rows"]}
    assert got["current"] == "pdf.pypdf" and set(rows) == set(reader_compare.READERS)
    assert len({r["measured"]["answerable"] for r in rows.values()}) == 1 and got["answerable"] >= 8
    assert auto_design.pick(got["rows"], got["current"]) == ("pdf.recovered", "MEASURED_BETTER")


def test_more_right_answers_do_not_excuse_one_more_unsupported_answer():
    # 선 없는 표: 표를 다시 세우는 읽기가 하나(pdf.recovered)뿐인 자료. 선 그린 표는 v6-05부터 pdf.layout도
    # 표 계산으로 맞혀 두 읽기가 같아지므로, '하나뿐인 더 나은 후보'라는 전제를 지키려고 이 자료를 쓴다.
    got = reader_compare.compare(targets(*["borderless"] * 5), ChunkConfig(), [], {}, run)
    rows = {r["id"]: r["measured"] for r in got["rows"]}
    assert auto_design.pick(got["rows"], got["current"])[0] == "pdf.recovered"
    rows["pdf.recovered"]["unsupported"] += 1
    assert auto_design.pick(got["rows"], got["current"]) == ("pdf.pypdf", "RECOMMENDED_HELD")


def test_ruled_tables_read_by_the_layout_reader_are_calculated_like_spreadsheet_tables():
    """v6-05: 표·좌표 보존 읽기의 선 그린 표 행이 엑셀 표와 같은 행 글이라 표 계산이 맞힌다(합성 자료, 성능 근거 아님)."""
    got = reader_compare.compare(targets(*["ruled"] * 5), ChunkConfig(), [], {}, run)
    rows = {r["id"]: r["measured"] for r in got["rows"]}
    assert rows["pdf.layout"]["right"] == rows["pdf.recovered"]["right"] == rows["pdf.layout"]["answerable"]
    assert rows["pdf.layout"]["wrong"] == rows["pdf.layout"]["unsupported"] == 0
    assert rows["pdf.pypdf"]["right"] == 0  # 기본 읽기는 칸을 몰라 계산하지 않는다


def test_plain_text_documents_are_not_said_to_be_better_either_way():
    got = reader_compare.compare(targets(*["text"] * 5), ChunkConfig(), [], {}, run)
    picked, why = auto_design.pick(got["rows"], got["current"])
    assert picked == "pdf.pypdf" and why in ("NOT_SEPARATED", "RECOMMENDED_HELD", "TOO_FEW_QUESTIONS")


def test_a_reader_that_fails_is_reported_and_never_picked(monkeypatch: pytest.MonkeyPatch):
    def broken(_: bytes) -> parsers.ParseResult:
        raise parsers.ParseError("PDF_LAYOUT_FAILED", "읽지 못함")

    monkeypatch.setitem(reader_compare.READERS, "pdf.layout", broken)
    got = reader_compare.compare(targets("ruled", "text"), ChunkConfig(), [], {}, run)
    assert {"id": "pdf.layout", "error": "PDF_LAYOUT_FAILED"} in got["rows"]
    assert auto_design.pick(got["rows"], got["current"])[0] != "pdf.layout"


def project(client: TestClient, app, files: list[tuple[str, bytes]]) -> str:
    pid = client.post("/api/v1/projects", json={"name": "읽기"}).json()["data"]["id"]
    assert client.post(f"/api/v1/projects/{pid}/sources", files=[("files", f) for f in files]).is_success
    jobs.run_pending(app.state.db, app.state.files)
    return pid


def design(client: TestClient, app, pid: str) -> dict[str, Any]:
    assert client.post(f"/api/v1/projects/{pid}/auto-design", json={}).status_code == 202
    jobs.run_pending(app.state.db, app.state.files)
    data = client.get(f"/api/v1/projects/{pid}/auto-design").json()["data"]["run"]
    assert data["status"] == "succeeded", data["error"]
    return data


def revisions(client: TestClient, pid: str) -> dict[str, tuple[str, str]]:
    rows = client.get(f"/api/v1/projects/{pid}/sources").json()["data"]
    return {d["name"]: (d["current_revision"]["id"], d["current_revision"]["parser"]) for d in rows}


def test_design_compares_readers_and_leaves_the_files_as_they_are(client: TestClient, app):
    files = [
        (d["name"], d["data"]) for i in range(5) for k in ("ruled", "borderless") if (d := docs.document(k, f"p{i}"))
    ]
    pid = project(client, app, files)
    before = revisions(client, pid)
    data = design(client, app, pid)
    stage = next(x for x in data["stages"] if x["stage"] == "reading")
    dim = next(d for d in data["result"]["dimensions"] if d["name"] == "parsing")
    assert dim["compared"] and dim["reason"] == "SAME_QUESTIONS" and dim["count"] == stage["documents"]
    rows = {r["id"]: r["measured"] for r in stage["rows"]}
    base, rebuilt = rows["pdf.pypdf"], rows["pdf.recovered"]
    assert base["right"] == 0 and rebuilt["right"] >= 8

    # 뽑히는 문항은 문서 ID에 따라 다르다. 비교하는 읽기 방법은 모두(표·좌표 보존 포함) 같은 규칙으로 본다:
    # 정답(같으면 정답 근거)이 늘고, 기준이 맞힌 문항을 놓치지 않고, 오답·보류·근거 없는 답이 하나도 늘지 않을 때만 바꾼다.
    def gain(m):
        return m["right"], m["gold_found"]

    def lost(m):
        a, b = base.get("marks") or "", m.get("marks") or ""
        return len(a) == len(b) and any(x == "r" != y for x, y in zip(a, b, strict=True))

    safe = {
        rid: m
        for rid, m in rows.items()
        if rid != "pdf.pypdf"
        and m
        and gain(m) > gain(base)
        and not lost(m)
        and m["answerable"] + m["unanswerable"] == base["answerable"] + base["unanswerable"]
        and m["wrong"] + m["mixed"] <= base["wrong"] + base["mixed"]
        and m["held"] <= base["held"]
        and m["unsupported"] <= base["unsupported"]
    }
    if safe:
        top = max(gain(m) for m in safe.values())
        assert stage["decision"] == "MEASURED_BETTER"
        assert stage["picked"] in {rid for rid, m in safe.items() if gain(m) == top}
    else:
        assert (stage["picked"], stage["decision"]) == ("pdf.pypdf", "RECOMMENDED_HELD")
    assert data["result"]["external_calls"] == 0
    assert revisions(client, pid) == before  # 제안만 한다
    # 최종 시험 몫으로 남긴 문서는 비교에 쓰지 않고, 쓴 문서는 구성에 쓴 자료로 적는다
    used = set(client.get(f"/api/v1/projects/{pid}").json()["data"]["settings"]["design_documents"])
    ids = {d["name"]: d["id"] for d in client.get(f"/api/v1/projects/{pid}/sources").json()["data"]}
    assert {ids[n] for n in stage["names"]} <= used and len(used) < len(files)


def test_without_a_pdf_there_is_nothing_to_compare(client: TestClient, app):
    pid = project(client, app, [("a.md", "# 캠핑\n캠핑 정원은 12명입니다.\n".encode())])
    data = design(client, app, pid)
    dim = next(d for d in data["result"]["dimensions"] if d["name"] == "parsing")
    assert (dim["compared"], dim["reason"]) == (False, "ONE_READER")
    # 문항이 모자라 점수로 고르지 않았으면 검색도 '비교함'이라고 하지 않는다
    assert data["result"]["decision"] == "TOO_FEW_QUESTIONS"
    assert not any(d["compared"] for d in data["result"]["dimensions"])


def test_a_reader_chosen_by_a_person_is_kept(client: TestClient, app):
    d = docs.document("ruled", "k0")
    pid = project(client, app, [(d["name"], d["data"])])
    with app.state.db.session() as s:
        from sqlalchemy import select

        from rag_studio.storage.models_data import DocumentRevision

        rev = s.scalars(select(DocumentRevision).where(DocumentRevision.project_id == pid)).one()
        rev.parse_options = {"ocr": True}
    dim = next(x for x in design(client, app, pid)["result"]["dimensions"] if x["name"] == "parsing")
    assert (dim["compared"], dim["reason"]) == (False, "MANUAL_READER")
