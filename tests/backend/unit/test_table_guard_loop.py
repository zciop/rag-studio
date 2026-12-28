"""표 안전 흐름을 앱 API로 끝까지: 깨진 쪽 고르기 → Nemotron VL(모의) → 셀 확인 → 표 계산 → 틀린 연도 보류.

VL 자리에는 정답 표를 돌려주는 MockTransport를 둔다. 유료 호출은 0회이고, 여기서 나온 수는 표를 완벽하게 읽었을 때의
값이지 Nebius 측정값이 아니다. 표와 질문은 benchmarks/public_tables의 Census Table A-1을 쓴다.
"""

from __future__ import annotations

import json
from itertools import groupby
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

from rag_studio.adapters import nemotron_vl, parsers
from rag_studio.app import create_app
from rag_studio.application import jobs, vision_parse
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV
from rag_studio.runtime import period_guard, table_answer, vl_table
from rag_studio.runtime.engine import ChunkRecord
from rag_studio.settings import Settings

from .test_nemotron_vl_adapter import OPTIONS_PDF, PRICE, TEST_KEY, Recorder, enabled_provider

BENCH = Path(__file__).parents[3] / "benchmarks" / "public_tables"
PROSE = "Of all family households, married couples had the highest median income ($119,400) in 2023."
GOLD = [json.loads(x) for x in (BENCH / "gold_cells_sample.jsonl").read_text(encoding="utf-8").splitlines()]
GOLD = [x for x in GOLD if x["doc_id"] == "EN-1"]
QUESTIONS = [
    json.loads(x)
    for x in (BENCH / "census_columns" / "census_column_questions.jsonl").read_text(encoding="utf-8").splitlines()
]
LINES = list(dict.fromkeys(x["text_layer_line"] for x in GOLD))
#: 저장소에는 머리글 줄의 원문이 없다. 표의 연도 순서를 옮긴 합성 줄이며 실제 쪽의 글자 층이 아니다.
YEARS = "2022 2023"
PAGE_TEXT = "\n".join([YEARS, *LINES])


def census_table() -> dict[str, Any]:
    columns = list(dict.fromkeys(x["column"] for x in GOLD))
    paths = [c.split(" · ") for c in columns]
    depth = max(map(len, paths))
    header = [["Characteristic", *(p[i] if i < len(p) else "" for p in paths)] for i in range(depth)]
    rows: dict[str, list[str]] = {}
    for x in GOLD:
        name = x["row_label"]
        if name not in ("All households", "Family households"):  # 원문에서 Family households 아래 들여쓴 행
            name = f"Family households > {name}"
        rows.setdefault(name, [name]).append(x["printed"].replace("*", ""))
    return {
        "title": GOLD[0]["table"],
        "unit": "",
        "label_columns": 1,
        "header_rows": header,
        "rows": list(rows.values()),
    }


def pdf(pages: list[list[str]]) -> bytes:
    doc = FPDF()
    for lines in pages:
        doc.add_page()
        doc.set_font("Helvetica", size=9)
        for line in lines:
            doc.cell(0, 6, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(doc.output())


#: 실제 A-1 쪽처럼 머리글이 여러 줄로 흩어지고 값 줄에는 열 이름이 없다.
CENSUS_PDF = pdf(
    [
        ["Income in the United States.", PROSE],
        ["Characteristic", YEARS, "Median income", "Margin of error", "Percent change", *LINES],
    ]
)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def project(client: TestClient, app, monkeypatch: pytest.MonkeyPatch, *, vl: bool) -> tuple[str, Recorder]:
    monkeypatch.setenv(NEBIUS_API_KEY_ENV, TEST_KEY)
    rec = Recorder({"blocks": [], "tables": [census_table()]})
    monkeypatch.setattr(vision_parse, "TRANSPORT", httpx.MockTransport(rec))
    pid = client.post("/api/v1/projects", json={"name": "Census"}).json()["data"]["id"]
    base = f"/api/v1/projects/{pid}"
    client.patch("/api/v1/settings/budget", json={"app_limit": 50000})
    client.patch(base, json={"budget_limit": 30000})
    client.patch("/api/v1/settings/providers", json={"items": [enabled_provider()]})
    client.patch("/api/v1/settings/pricing", json={"items": [PRICE]})
    client.patch("/api/v1/settings/security", json={"external_transfer": "ask"})
    client.post(f"{base}/sources", files={"files": ("census.pdf", CENSUS_PDF, "application/pdf")})
    jobs.run_pending(app.state.db, app.state.files)
    doc = client.get(f"{base}/sources").json()["data"][0]["id"]
    if vl:
        preview = client.post(f"{base}/sources/{doc}:vision-preview", json=OPTIONS_PDF).json()["data"]
        assert preview["pages"] == [2], "글자 층이 있어도 표가 깨진 쪽만 보낸다"
        assert client.post(f"{base}/sources/{doc}:reparse", json=OPTIONS_PDF).status_code == 202
        jobs.run_pending(app.state.db, app.state.files)
        got = client.get(f"{base}/sources").json()["data"][0]["current_revision"]
        assert got["parse_status"] == "parsed", got
    client.post(f"{base}/snapshots", json={"chunk_config": {"max_chars": 1000}})
    jobs.run_pending(app.state.db, app.state.files)
    spec = {
        "schema_version": 1,
        "nodes": [
            {"id": "src", "type": "source.snapshot", "params": {"snapshot_id": ""}},
            {"id": "idx", "type": "index.bm25", "params": {}},
            {"id": "q", "type": "query.input", "params": {}},
            {"id": "bm25", "type": "retrieve.bm25", "params": {"k": 20}},
            {"id": "ans", "type": "answer.extractive", "params": {"tables": True}},
        ],
        "edges": [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
        "lanes": {"offline": ["src", "idx"], "online": ["q", "bm25", "ans"]},
    }
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    assert client.post(f"{base}/indexes", json={}).is_success
    jobs.run_pending(app.state.db, app.state.files)
    return pid, rec


def ask(client: TestClient, pid: str, question: str) -> dict[str, Any]:
    r = client.post(f"/api/v1/projects/{pid}/query", json={"question": question})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    return data["run"] | {"generation": data["generation"]}


def test_census_questions_through_the_app(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    pid, rec = project(client, app, monkeypatch, vl=True)
    right, wrong, stopped, trapped = [], [], [], []
    for q in QUESTIONS:
        got = ask(client, pid, q["question"])
        first = (got["answer"] or "").split("\n")[0]
        if q["expected"] != "answer":
            (trapped if got["answer"] else stopped).append(q["id"])
        elif got["answer"] is None:
            stopped.append(q["id"])
        else:
            (right if q["answer"] in first else wrong).append((q["id"], first))

    assert len(rec.requests) == 1
    assert wrong == [] and trapped == []
    assert len(right) == 30


def test_every_single_digit_misread_is_held():
    """글자 층이 멀쩡한 쪽에서 모델이 숫자 하나를 틀리게 읽으면 그 칸은 답에 쓰이지 않는다."""
    table = census_table()
    header, rows, text = table["header_rows"], table["rows"], PAGE_TEXT
    clean = vl_table.check(header, rows, text)
    assert {s for s, _ in clean.values()} == {"confirmed"} and len(clean) == 40
    for r, row in enumerate(rows):
        for c in range(1, len(row)):
            bad = [list(x) for x in rows]
            last = bad[r][c][-1]
            bad[r][c] = bad[r][c][:-1] + str((int(last) + 1) % 10)
            assert vl_table.check(header, bad, text)[(len(header) + r, c)][0] == "held"


def test_two_swapped_values_do_not_both_pass():
    table = census_table()
    rows = [list(x) for x in table["rows"]]
    rows[2][2], rows[2][5] = rows[2][5], rows[2][2]  # 2022년과 2023년 중위소득을 바꿔 읽음
    got = vl_table.check(table["header_rows"], rows, PAGE_TEXT)
    r = len(table["header_rows"]) + 2
    assert "held" in {got[(r, 2)][0], got[(r, 5)][0]}


def test_broken_text_layer_digit_goes_to_a_person():
    """Federal Reserve Bulletin 1995년 10월호 143쪽: 글자 층은 684,29 lr, 인쇄된 값은 684,291."""
    line = "2 Claims on nonrelated parties 684,29 lr 186,164' 515,903 150,021 72,710 17,511 63,900 13,090"
    printed = ["684,291", "186,164", "515,903", "150,021", "72,710", "17,511", "63,900", "13,090"]
    header = [["Item", *(f"col {c}" for c in "abcdefgh")]]
    got = vl_table.check(header, [["Claims on nonrelated parties", *printed]], line)
    assert got[(1, 1)] == ("held", "text_layer_conflict")
    assert all(got[(1, c)][0] == "confirmed" for c in range(2, 9))


def test_page_without_text_layer_is_not_used_in_answers():
    """P3-01: 견줄 글자도 계산도 없는 스캔 숫자는 UNKNOWN이다. 확정 수치로 답하지 않는다."""
    blocks = vl_table.row_blocks(
        page=1, number=1, title="매출", unit="백만원", header=[["구분", "2022", "2023"]], rows=[["서울", "100", "250"]]
    )
    cells = blocks[-1][1]["cells"]
    assert [c["verified"] for c in cells] == [False, False]
    assert [c["usable_as_evidence"] for c in cells] == [False, False]
    assert [c["evidence_state"] for c in cells] == ["UNKNOWN", "UNKNOWN"]


def test_total_that_does_not_add_up_is_held():
    rows = [["서울", "100", "250"], ["부산", "50", "70"], ["합계", "150", "330"]]
    got = vl_table.check([["구분", "온라인", "매장"]], rows, "")
    assert got[(3, 1)] == ("confirmed", "arithmetic") and got[(3, 2)] == ("held", "arithmetic")
    dated = vl_table.check([["구분", "2022", "2023"]], rows, "")  # 합계는 연도를 증명하지 않는다
    assert dated[(3, 1)] == ("held", "header_unconfirmed") and dated[(3, 2)] == ("held", "arithmetic")


def test_row_with_missing_cell_is_held():
    got = vl_table.check([["구분", "2022", "2023"]], [["서울", "250"]], "")
    assert got[(1, 1)] == ("held", "row_width")


def corpus() -> dict[str, ChunkRecord]:
    t = census_table()
    blocks = vl_table.row_blocks(
        page=21,
        number=1,
        title=t["title"],
        unit="",
        header=t["header_rows"],
        rows=t["rows"],
        page_text=PAGE_TEXT,
    )
    out = {
        f"c{i}": ChunkRecord(f"c{i}", x, {"document_id": "d", "document": "census.pdf"})
        for i, (x, _) in enumerate(blocks)
    }
    return out


def test_right_quote_wrong_year_is_stopped():
    """대표 실패 CC-14: 인용은 원문에 있지만 2022년을 물었는데 2023년 값이다."""
    c = corpus()
    asked = "In Table A-1, what was the median income of married-couple family households in 2022, in 2023 dollars?"
    found = period_guard.wrong_period(asked, PROSE, list(c), c)
    assert found is not None and found["token"] == "119,400" and found["asked_years"] == [2022]
    assert period_guard.wrong_period(asked.replace("in 2022", "in 2023"), PROSE, list(c), c) is None
    assert period_guard.wrong_period("What was the highest median income?", PROSE, list(c), c) is None


@pytest.mark.parametrize(
    ("question", "years"),
    [
        ("median income in 2022, in 2023 dollars", {2022}),
        ("2022년 중위소득은? (2023년 달러 기준)", {2022}),
        ("change from 2020 to 2022", {2020, 2021, 2022}),
        ("the year after 2022", set()),
        ("서울 매출은?", set()),
    ],
)
def test_asked_years(question: str, years: set[int]):
    assert table_answer.asked_years(question) == years


def test_ordinary_text_page_is_not_sent():
    assert nemotron_vl.risky_pages(parsers.parse_pdf(CENSUS_PDF)) == [2]


@pytest.mark.parametrize("printed", [True, False])
def test_scan_table_questions_with_a_perfect_reader(printed: bool):
    """합성 표 20쪽 · 40문항, 표를 완벽하게 읽었을 때(실측 아님).

    같은 내용의 글자 층이 있으면 모두 확인되어 40문항을 맞힌다. 글자 층도 합계도 없는 스캔이면 모두 보류한다."""
    gold = json.loads((BENCH.parent / "scan-tables-v1.json").read_text(encoding="utf-8"))
    chunks: dict[str, ChunkRecord] = {}
    for p in gold["pages"]:
        n = p["label_columns"]
        columns = list(dict.fromkeys(tuple(c["column"]) for c in p["cells"]))
        header = [[*["구분"] * n, *(c[i] if i < len(c) else "" for c in columns)] for i in range(p["header_rows"])]
        rows: dict[tuple[str, ...], list[str]] = {}
        for c in p["cells"]:
            rows.setdefault(tuple(c["row"]), list(c["row"])).append(c["value"])
        page_text = [f"(단위: {p['unit']})", *(" ".join(k for k, _ in groupby(x for x in r if x)) for r in header)]
        page_text += [" ".join(r) for r in rows.values()]
        for text, meta in vl_table.row_blocks(
            page_text="\n".join(page_text) if printed else "",
            page=p["page"],
            number=1,
            title=p["title"],
            unit=p["unit"],
            header=header,
            rows=list(rows.values()),
            label_columns=n,
        ):
            cid = f"p{p['page']}-{len(chunks)}"
            chunks[cid] = ChunkRecord(cid, text, {"document_id": "d", "document": "scan.pdf", "cells": meta["cells"]})
    for p in gold["pages"]:
        near = sorted(chunks, key=lambda c: not c.startswith(f"p{p['page']}-"))
        for q in p["questions"]:
            got, withheld = table_answer.resolve(q["question"], near, chunks)
            if not printed:
                assert got is None and withheld is not None, q
                continue
            assert got is not None, q
            assert got.text.replace(",", "").replace("△", "-") == q["answer"].replace(",", "").replace("△", "-"), q


def test_question_that_fits_two_cells_is_not_guessed():
    rows = [["서울", "100", "250"]]
    blocks = vl_table.row_blocks(
        page=1, number=1, title="", unit="", header=[["구분", "매출 상반기", "매출 하반기"]], rows=rows
    )
    chunks = {f"c{i}": ChunkRecord(f"c{i}", t, {"document_id": "d"}) for i, (t, _) in enumerate(blocks)}
    assert table_answer.answer("서울의 매출은?", list(chunks), chunks) is None


def test_swapped_year_headers_are_a_conflict():
    """머리글의 2022와 2023을 바꿔 읽으면 연도가 적힌 열은 모두 보류한다. 연도가 없는 증감률 열은 그대로다."""
    table = census_table()
    swap: dict[str, str] = {"2022": "2023", "2023": "2022"}
    header: list[list[str]] = [[swap.get(str(c), str(c)) for c in row] for row in table["header_rows"]]
    got = vl_table.check(header, table["rows"], PAGE_TEXT)
    assert {v for (_, c), v in got.items() if c <= 6} == {("held", "header_conflict")}
    assert {v for (_, c), v in got.items() if c > 6} == {("confirmed", "text_layer")}
