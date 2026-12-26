"""위험 페이지 탐지(M3)와 4-파서 비교 하네스(scripts/table_parser_benchmark.py) — 오프라인."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fpdf import FPDF

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import table_parser_benchmark as bench  # noqa: E402  # pyright: ignore[reportMissingImports]

from rag_studio.runtime import table_risk as risk  # noqa: E402

TABLE_ROWS = [
    ("Item", "2023", "2022", "Change (%)"),
    ("Sales", "1,200", "1,000", "20%"),
    ("Cost", "700", "650", "7.7%"),
    ("Total", "1,900", "1,650", "15.2%"),
]


def build_pdf() -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    pdf.add_page()
    with pdf.table(width=180) as table:
        for row in TABLE_ROWS:
            line = table.row()
            for cell in row:
                line.cell(cell)
    pdf.add_page()  # 글자 층이 없는 스캔 쪽
    return bytes(pdf.output())


# ---------------------------------------------------------------- 위험 페이지 신호


def test_empty_text_layer_is_risk() -> None:
    page = risk.assess_page(2, "")
    assert page["risk"] is True and page["risk_score"] == 3
    assert [s["code"] for s in page["signals"]] == ["EMPTY_TEXT_LAYER"]
    assert risk.assess_page_text("   ")[0]["evidence"]["chars"] == 0


def test_clean_prose_page_is_not_risk() -> None:
    text = "This report describes the survey results. In 2023 the total amount was 1,200 and 3,400 in 2024."
    assert risk.assess_page_text(text) == []
    assert risk.assess_page(1, text)["risk"] is False


def test_ocr_digit_confusion_patterns_are_detected() -> None:
    text = "Total assets 684,29 lr 5O0 1 234 and the rest of the line has enough words to be a real page."
    signals = risk.assess_page_text(text)
    ocr = next(s for s in signals if s["code"] == "OCR_DIGIT_CONFUSION")
    tokens = {m["token"] for m in ocr["evidence"]["matches"]}
    assert {"684,29 lr", "5O0", "1 234"} <= tokens
    assert ocr["weight"] == 3
    assert risk.assess_page(1, text)["risk"] is True


def test_weak_space_signal_alone_is_not_risk() -> None:
    text = "Total assets 684, 29 and more prose about the table layout and whatever else to fill the line."
    signals = risk.assess_page_text(text)
    ocr = next(s for s in signals if s["code"] == "OCR_DIGIT_CONFUSION")
    assert ocr["weight"] == 1
    assert risk.assess_page(1, text)["risk"] is False


def test_header_value_split_pairs_are_detected() -> None:
    text = "Item\n1,576 1,400\nCost\n700 650\nTotal\n2,276 2,050"
    signals = risk.assess_page_text(text)
    split = next(s for s in signals if s["code"] == "HEADER_VALUE_SPLIT")
    assert split["evidence"]["pair_count"] == 3
    assert split["evidence"]["pairs"][0] == {"label": "Item", "values": "1,576 1,400"}
    assert risk.assess_page(1, text)["risk"] is True


def test_whitespace_aligned_table_is_a_weak_signal() -> None:
    text = "Item 2023 2022\nSales   1,200   1,000\nCost   700   650\nTotal   1,900   1,650"
    signals = risk.assess_page_text(text)
    ws = next(s for s in signals if s["code"] == "WHITESPACE_ALIGNED_TABLE")
    assert ws["weight"] == 1 and ws["count"] == 3
    page = risk.assess_page(1, text)
    assert page["risk_score"] == 1 and page["risk"] is False


def test_detect_risk_pages_keeps_page_numbers() -> None:
    pages = [
        {"page": 1, "text": "A normal page with enough text to pass the minimum length easily."},
        {"page": 3, "text": ""},
    ]
    result = risk.detect_risk_pages(pages)
    assert [r["page"] for r in result] == [1, 3]
    assert [r["risk"] for r in result] == [False, True]


# ---------------------------------------------------------------- 4-파서 비교 하네스


def test_run_benchmark_compares_four_parsers_offline() -> None:
    report = bench.run_benchmark(build_pdf(), filename="sample.pdf")
    assert report["offline"] is True and report["paid_calls"] == 0
    assert report["pdf"]["name"] == "sample.pdf" and report["pdf"]["page_count"] == 2
    assert report["risk_page_numbers"] == [2]
    parsers = {p["name"]: p for p in report["parsers"]}
    assert list(parsers) == ["pypdf", "pdfplumber", "Docling", "Selective VL (offline dry-run)"]

    pypdf = parsers["pypdf"]
    assert pypdf["status"] == "executed" and pypdf["pages_scanned"] == 2 and pypdf["pages_with_text"] == 1
    assert pypdf["chars_total"] > 0 and pypdf["tables_found"] is None and pypdf["rows_found"] is None
    assert pypdf["risk_pages_with_text"] == 0 and pypdf["paid_calls"] == 0

    plumber = parsers["pdfplumber"]
    assert plumber["status"] == "executed"
    assert (plumber["tables_found"], plumber["rows_found"], plumber["cells_found"]) == (1, 4, 16)
    assert plumber["risk_pages_with_text"] == 0

    docling = parsers["Docling"]
    assert docling["status"] in ("unavailable", "dry_run_stub")
    assert docling["paid_calls"] == 0 and docling["tables_found"] is None

    vl = parsers["Selective VL (offline dry-run)"]
    assert vl["status"] == "dry_run_stub" and vl["paid_calls"] == 0
    assert vl["would_call_pages"] == [2] and vl["would_call_count"] == 1
    assert "실제 API 호출 0건" in vl["notes"]


def test_render_markdown_has_comparison_table_and_risk_rows() -> None:
    report = bench.run_benchmark(build_pdf(), filename="sample.pdf")
    md = bench.render_markdown(report)
    assert "| 파서 | 상태 | 쪽 |" in md
    assert "| pypdf | executed | 2 | 1 |" in md
    assert "| pdfplumber | executed | 2 | 1 |" in md
    assert "Selective VL (offline dry-run)" in md and "1쪽 호출 예정" in md
    assert "EMPTY_TEXT_LAYER(3)" in md and "유료 호출 0건" in md


def test_benchmark_cli_writes_json_and_markdown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(build_pdf())
    json_out = tmp_path / "report.json"
    md_out = tmp_path / "report.md"

    assert bench.main([str(pdf), "--json", str(json_out), "--markdown", str(md_out)]) == 0
    stdout = capsys.readouterr().out
    assert stdout.startswith("# 표 파서 비교 하네스")
    saved = json.loads(json_out.read_text(encoding="utf-8"))
    assert saved["risk_page_numbers"] == [2]
    assert md_out.read_text(encoding="utf-8").startswith("# 표 파서 비교 하네스")

    assert bench.main([str(pdf), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["tool"] == "rag-studio table_parser_benchmark"


def test_benchmark_cli_reports_bad_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bench.main([str(tmp_path / "missing.pdf")]) == 2
    assert "PDF를 읽지 못했어요" in capsys.readouterr().err
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert bench.main([str(bad)]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "PDF_CORRUPT"
