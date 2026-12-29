"""P2 PDF 표 → 표 계산: 선으로 그린 PDF 표를 엑셀 표와 같은 행 글로 읽어, 칸 주소로 정확히 계산한다.

- 표·좌표 보존 읽기(pdf_layout)로 읽은 칸은 글자 층의 글자 그대로라 literal·verified로 판정한다.
- 행 글의 모든 칸 글은 원문 정규화 텍스트에 그대로 있고, 쪽·좌표는 블록 meta에 남는다.
- 병합된 칸은 처음 칸의 주소를 쓴다. 없는 주소를 만들지 않는다.
- 외부 호출 0, 해시 임베더. 합성 표라 성능 근거로 쓰지 않는다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

from rag_studio.adapters.parsers import parse
from rag_studio.app import create_app
from rag_studio.application import jobs, pipelines
from rag_studio.runtime import table_answer as ta
from rag_studio.runtime.engine import ChunkRecord
from rag_studio.settings import Settings

ROWS = (("Region", "2023", "2024"), ("Seoul", "1,200", "1,500"), ("Busan", "800", "900"))


def sales_pdf(rows: tuple[tuple[str, ...], ...] = ROWS, *, before: str = "Regional sales report") -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 10, before, new_x="LMARGIN", new_y="NEXT")
    with pdf.table(width=120) as table:
        for row in rows:
            line = table.row()
            for cell in row:
                line.cell(cell)
    pdf.cell(0, 10, "Figures are in million KRW.", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def corpus_of(raw: bytes, name: str = "sales.pdf") -> dict[str, ChunkRecord]:
    """블록 하나를 청크 하나로. 제품 색인처럼 주소가 있는 칸만 청크 meta로 옮긴다."""
    result = parse("pdf", raw, {"pdf_layout": True})
    return {
        f"{name}#{i}": ChunkRecord(
            f"{name}#{i}",
            b.text,
            {
                "document_id": name,
                "document": name,
                "page": b.page,
                "char_start": b.char_start,
                "cells": [c for c in b.meta.get("cells") or [] if c.get("address")],
            },
        )
        for i, b in enumerate(result.blocks)
    }


def test_pdf_table_rows_use_the_spreadsheet_row_form_with_literal_cells():
    result = parse("pdf", sales_pdf(), {"pdf_layout": True})
    rows = [b for b in result.blocks if b.kind == "table_row"]
    assert [b.text for b in rows] == [
        "시트 1쪽 표1 / 행 1 | A1 (Region): Region | B1 (2023): 2023 | C1 (2024): 2024",
        "시트 1쪽 표1 / 행 2 | A2 (Region): Seoul | B2 (2023): 1,200 | C2 (2024): 1,500",
        "시트 1쪽 표1 / 행 3 | A3 (Region): Busan | B3 (2023): 800 | C3 (2024): 900",
    ]
    assert all(result.text[b.char_start : b.char_end] == b.text for b in result.blocks)
    for b in rows:
        assert b.page == 1 and b.meta["sheet"] == "1쪽 표1"
        for cell in b.meta["cells"]:
            assert cell["part"] in b.text and cell["address"] == f"{'ABC'[cell['col'] - 1]}{cell['row']}"
            assert cell["verified"] is True and cell["needs_human_review"] is False
            assert cell["value_basis"] == "literal" and cell["cell_ref"]["sheet"] == "1쪽 표1"
            assert len(cell["bbox"]) == 4  # 좌표는 그대로 남는다


def test_table_answer_computes_on_a_pdf_table_and_cites_its_cells():
    c = corpus_of(sales_pdf())
    diff = ta.answer("Seoul 2024 minus 2023 sales difference?", list(c), c)
    assert diff is not None and diff.text == "300"
    assert {x.address for x in diff.cells} == {"B2", "C2"}
    assert all(c[x.chunk_id].meta["page"] == 1 for x in diff.cells)
    total = ta.answer("What is the total of Seoul and Busan in 2024?", list(c), c)
    assert total is not None and total.text == "2,400" and {x.address for x in total.cells} == {"C2", "C3"}


def test_question_without_a_matching_cell_is_not_answered_from_a_pdf_table():
    c = corpus_of(sales_pdf())
    assert ta.answer("What is the 2024 sales of Daegu?", list(c), c) is None


def test_row_spanned_label_keeps_its_first_address():
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    with pdf.table(width=150) as table:
        head = table.row()
        for x in ("Region", "Branch", "Sales"):
            head.cell(x)
        first = table.row()
        first.cell("Seoul", rowspan=2)
        first.cell("North")
        first.cell("100")
        second = table.row()
        second.cell("South")
        second.cell("120")
    rows = [b for b in parse("pdf", bytes(pdf.output()), {"pdf_layout": True}).blocks if b.kind == "table_row"]
    last = rows[-1]
    labels = [(c["address"], c["text"]) for c in last.meta["cells"]]
    assert labels[0] == ("A2", "Seoul")  # 병합된 칸은 처음 칸의 주소
    assert "A3" not in last.text and "B3 (Branch): South" in last.text and "C3 (Sales): 120" in last.text


# ---------------------------------------------------------------- 제품 경로(업로드 → 표·좌표 보존 읽기 → 색인 → 질문)


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


def drain(app: Any) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def test_uploaded_pdf_table_is_answered_by_calculation_with_page_citation(app: Any):
    client = TestClient(app)
    spec = pipelines.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {"tables": True}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", ("sales.pdf", sales_pdf()))])
    drain(app)
    doc = client.get(f"/api/v1/projects/{pid}/sources").json()["data"][0]["id"]
    assert client.post(f"/api/v1/projects/{pid}/sources/{doc}:reparse", json={"pdf_layout": True}).status_code == 202
    drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 200}})
    drain(app)
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    drain(app)
    r = client.post(f"/api/v1/projects/{pid}/query", json={"question": "Seoul 2024 minus 2023 sales difference?"})
    run = r.json()["data"]["run"]
    assert run["answer_status"] == "answered"
    assert run["answer"].splitlines()[0] == "300"
    assert run["citations"] and all(c["locator"]["page"] == 1 for c in run["citations"])
    shown = r.json()["data"]["evidence_dna"]["cells"]
    assert shown["review_in_answer"] == 0 and shown["used_in_answer"] >= 2
