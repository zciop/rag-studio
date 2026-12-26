"""`rag-studio table-check <pdf>` CLI 와 오프라인 리포트(위험 페이지·산술 감사·절단 알람)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fpdf import FPDF

from rag_studio.adapters.parsers import ParseError
from rag_studio.cli import main as cli_main
from rag_studio.runtime import table_check as tc

TABLE_ROWS = [
    ("Item", "2023", "2022", "Change (%)"),
    ("Sales", "1,200", "1,000", "20%"),
    ("Cost", "700", "650", "7.7%"),
    ("Total", "1,900", "1,650", "15.2%"),
]


def build_pdf(pages: list[tuple[str, object]]) -> bytes:
    """pages: ('table', rows) | ('text', str) | ('blank', None)"""
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for kind, payload in pages:
        pdf.add_page()
        if kind == "table":
            with pdf.table(width=180) as table:
                for row in payload:  # type: ignore[union-attr]
                    line = table.row()
                    for cell in row:
                        line.cell(str(cell))
        elif kind == "text":
            pdf.multi_cell(0, 10, str(payload))
    return bytes(pdf.output())


def test_run_table_check_reports_risk_audit_and_truncation() -> None:
    data = build_pdf([("table", TABLE_ROWS), ("blank", None)])
    report = tc.run_table_check(data, filename="sample.pdf")
    assert report["tool"] == "rag-studio table-check"
    assert report["offline"] is True and report["paid_calls"] == 0
    assert report["file"]["name"] == "sample.pdf"
    assert report["file"]["page_count"] == 2 and report["file"]["pages_scanned"] == 2
    assert len(report["file"]["sha256"]) == 64
    assert report["risk_page_numbers"] == [2]
    risk_two = report["risk_pages"][1]
    assert risk_two["risk"] is True and risk_two["signals"][0]["code"] == "EMPTY_TEXT_LAYER"
    audit = report["arithmetic_audit"]
    assert audit["available"] is True and audit["failed"] is False
    assert audit["summary"] == {"status": "PASS", "tables": 1, "pass": 5, "mismatch": 0, "skipped": 1, "checks": 6}
    first_table = audit["tables"][0]
    assert first_table["name"] == "p1.t1" and first_table["page"] == 1
    assert report["truncation_alarm"]["status"] == "CLEAR"
    assert report["summary"]["status"] == "REVIEW"


def test_cli_table_check_prints_json_and_saves_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(build_pdf([("table", TABLE_ROWS)]))
    out_file = tmp_path / "report.json"

    cli_main(["table-check", str(pdf), "--json", str(out_file), "--quiet"])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["summary"]["status"] == "PASS"
    assert report["risk_page_numbers"] == []
    assert json.loads(out_file.read_text(encoding="utf-8")) == report
    assert captured.err == ""

    cli_main(["table-check", str(pdf)])
    captured = capsys.readouterr()
    assert "상태 PASS" in captured.err and "산술 PASS 5" in captured.err


def test_cli_strict_exits_one_only_when_review(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = tmp_path / "clean.pdf"
    clean.write_bytes(build_pdf([("table", TABLE_ROWS)]))
    cli_main(["table-check", str(clean), "--strict", "--quiet"])  # PASS → 정상 반환
    capsys.readouterr()

    blank_page = tmp_path / "blank.pdf"
    blank_page.write_bytes(build_pdf([("text", "A plain page with prose only."), ("blank", None)]))
    with pytest.raises(SystemExit) as exc:
        cli_main(["table-check", str(blank_page), "--strict", "--quiet"])
    assert exc.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["risk_page_numbers"] == [2] and report["summary"]["status"] == "REVIEW"


def test_run_table_check_catches_arithmetic_mismatch(tmp_path: Path) -> None:
    rows = [
        ("Item", "2023", "2022", "Change (%)"),
        ("Sales", "1,520", "1,000", "52%"),  # 1,520 − 1,000 = 520 → 52% (맞음)
        ("Cost", "700", "650", "7.7%"),
        ("Total", "2,320", "1,650", "40.6%"),  # 1,520 + 700 = 2,220 ≠ 2,320 (틀림)
    ]
    data = build_pdf([("table", rows)])
    report = tc.run_table_check(data, filename="broken.pdf")
    audit = report["arithmetic_audit"]
    assert audit["summary"]["mismatch"] == 1 and audit["summary"]["status"] == "MISMATCH"
    mismatch = [c for t in audit["tables"] for c in t["checks"] if c["status"] == "MISMATCH"][0]
    assert mismatch["check"] == "total_sum"
    assert mismatch["expected"] == "2220" and mismatch["actual"] == "2320" and mismatch["difference"] == "100"
    assert report["summary"]["status"] == "REVIEW"

    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(data)
    with pytest.raises(SystemExit) as exc:
        cli_main(["table-check", str(pdf), "--strict", "--quiet"])
    assert exc.value.code == 1


def test_cli_reports_pdf_errors_and_bad_options(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    not_pdf = tmp_path / "not.pdf"
    not_pdf.write_bytes(b"this is not a pdf")
    with pytest.raises(ParseError):
        tc.run_table_check(b"this is not a pdf")
    with pytest.raises(SystemExit) as exc:
        cli_main(["table-check", str(not_pdf)])
    assert exc.value.code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "PDF_CORRUPT"

    assert tc.cli([str(tmp_path / "missing.pdf"), "--quiet"]) == 2
    capsys.readouterr()
    pdf = tmp_path / "ok.pdf"
    pdf.write_bytes(build_pdf([("table", TABLE_ROWS)]))
    assert tc.cli([str(pdf), "--tolerance", "abc", "--quiet"]) == 2
    capsys.readouterr()
    assert tc.cli([str(pdf), "--max-pages", "0", "--quiet"]) == 2
    capsys.readouterr()


def test_cli_help_keeps_default_entry_and_mentions_table_check(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main(["--help"])
    assert exc.value.code == 0
    assert "table-check" in capsys.readouterr().out
