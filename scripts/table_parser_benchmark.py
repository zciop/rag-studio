"""표 4-파서 공정 비교 하네스(M3) — 위험 페이지 탐지 + pypdf / pdfplumber / Docling(스텁) / Selective VL(dry-run).

유료 API 호출 0건 · 네트워크 호출 0건. 같은 PDF에서 로컬 파서들이 각각 무엇을 얻고 잃는지
같은 열(쪽·글자·표·행·칸·위험 페이지)로 나란히 놓고 JSON + Markdown 표를 만든다.
- pypdf: 제품의 기본 PDF 파서(본문 글자만, 표 구조 없음)
- pdfplumber: 설치되어 있으면 실제로 실행해 표 격자를 센다
- Docling: 선택 의존성(무거운 로컬 OCR·레이아웃) — 이 하네스에서는 오프라인 스텁으로만 기록한다
- Selective VL: 위험 페이지 탐지기가 고른 쪽에만 VL을 보낼 계획만 세우는 오프라인 dry-run 스텁(실호출 없음)

사용:
    python scripts/table_parser_benchmark.py <pdf>
    python scripts/table_parser_benchmark.py <pdf> --json report.json --markdown report.md
    python scripts/table_parser_benchmark.py <pdf> --format json
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from rag_studio.adapters.parsers import ParseError, parse_pdf  # noqa: E402
from rag_studio.runtime.table_check import extract_page_texts  # noqa: E402
from rag_studio.runtime.table_risk import detect_risk_pages  # noqa: E402

NUM_TOKEN = re.compile(r"^[\(\[\-−–+△▲$€£¥₩]*\d[\d,]*(?:\.\d+)?(?:%|％)?[\)\]]?$")


def _numeric_tokens(line: str) -> int:
    return sum(1 for tok in line.split() if NUM_TOKEN.fullmatch(tok))


def _run_pypdf(pdf_bytes: bytes, risk_numbers: list[int], max_pages: int) -> dict[str, Any]:
    name = "pypdf"
    base: dict[str, Any] = {
        "name": name,
        "status": "executed",
        "offline": True,
        "paid_calls": 0,
        "pages_scanned": 0,
        "pages_with_text": 0,
        "chars_total": 0,
        "tables_found": None,
        "rows_found": None,
        "cells_found": None,
        "risk_pages_with_text": 0,
        "would_call_pages": None,
        "notes": "",
    }
    try:
        res = parse_pdf(pdf_bytes)
    except ParseError as exc:
        return {**base, "status": "failed", "notes": f"PDF를 읽지 못했어요: {exc.code}"}
    per_page: dict[int, int] = {}
    for block in res.blocks:
        if block.page is None:
            continue
        if block.page > max_pages:
            continue
        per_page[block.page] = per_page.get(block.page, 0) + len(block.text)
    page_total = res.page_count or 0
    scanned = min(page_total, max_pages)
    table_rows = 0
    for block in res.blocks:
        if block.page is not None and block.page <= max_pages:
            table_rows += sum(1 for line in block.text.splitlines() if _numeric_tokens(line) >= 2)
    risk_set = set(risk_numbers)
    return {
        **base,
        "pages_scanned": scanned,
        "pages_with_text": sum(1 for v in per_page.values() if v > 0),
        "chars_total": sum(per_page.values()),
        "risk_pages_with_text": sum(1 for p in risk_set if per_page.get(p, 0) > 0),
        "notes": (
            f"본문 글자만 낸다(표 구조 없음). 숫자 2개 이상인 줄 {table_rows}개. "
            f"OCR 필요 쪽: {res.needs_ocr_pages[:20]}"
        ),
    }


def _run_pdfplumber(pdf_bytes: bytes, risk_numbers: list[int], max_pages: int) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "pdfplumber",
        "status": "executed",
        "offline": True,
        "paid_calls": 0,
        "pages_scanned": 0,
        "pages_with_text": 0,
        "chars_total": 0,
        "tables_found": 0,
        "rows_found": 0,
        "cells_found": 0,
        "risk_pages_with_text": 0,
        "would_call_pages": None,
        "notes": "",
    }
    try:
        import pdfplumber
    except ImportError:
        return {**base, "status": "unavailable", "notes": "pdfplumber 미설치"}
    try:
        pdf = pdfplumber.open(io.BytesIO(pdf_bytes))
    except Exception as exc:  # noqa: BLE001 — pdfminer 계열 오류를 한 가지로 알린다
        return {**base, "status": "failed", "notes": f"pdfplumber로 열지 못했어요({type(exc).__name__})"}
    risk_set = set(risk_numbers)
    pages_scanned = pages_with_text = chars_total = 0
    tables_found = rows_found = cells_found = 0
    risk_with_text = 0
    with pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            if page_no > max_pages:
                break
            pages_scanned += 1
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001
                text = ""
            if text.strip():
                pages_with_text += 1
                if page_no in risk_set:
                    risk_with_text += 1
            chars_total += len(text)
            try:
                found = page.find_tables()
            except Exception:  # noqa: BLE001
                found = []
            for t in found:
                try:
                    grid = t.extract()
                except Exception:  # noqa: BLE001
                    continue
                rows = [row for row in grid if row]
                if len(rows) < 2 or max((len(r) for r in rows), default=0) < 2:
                    continue
                filled = sum(bool((cell or "").strip()) for row in rows for cell in row)
                if filled < 3:
                    continue
                tables_found += 1
                rows_found += len(rows)
                cells_found += filled
            page.close()
    return {
        **base,
        "pages_scanned": pages_scanned,
        "pages_with_text": pages_with_text,
        "chars_total": chars_total,
        "tables_found": tables_found,
        "rows_found": rows_found,
        "cells_found": cells_found,
        "risk_pages_with_text": risk_with_text,
        "notes": "선·사각형으로 그린 표를 행·열 격자로 센다. 선 없는 표는 못 찾는다.",
    }


def _run_docling_stub(risk_numbers: list[int]) -> dict[str, Any]:
    installed = importlib.util.find_spec("docling") is not None
    return {
        "name": "Docling",
        "status": "dry_run_stub" if installed else "unavailable",
        "offline": True,
        "paid_calls": 0,
        "pages_scanned": None,
        "pages_with_text": None,
        "chars_total": None,
        "tables_found": None,
        "rows_found": None,
        "cells_found": None,
        "risk_pages_with_text": None,
        "would_call_pages": None,
        "available": installed,
        "notes": (
            "선택 의존성(docling) 설치됨 — 이 하네스 기본 실행은 오프라인 스텁(무거운 OCR·레이아웃 미실행)"
            if installed
            else "선택 의존성(docling) 미설치 — 이 하네스는 오프라인 스텁만 기록한다(실행 안 함)"
        ),
    }


def _run_selective_vl_stub(risk_numbers: list[int], page_total: int) -> dict[str, Any]:
    return {
        "name": "Selective VL (offline dry-run)",
        "status": "dry_run_stub",
        "offline": True,
        "paid_calls": 0,
        "pages_scanned": 0,
        "pages_with_text": None,
        "chars_total": None,
        "tables_found": None,
        "rows_found": None,
        "cells_found": None,
        "risk_pages_with_text": None,
        "would_call_pages": list(risk_numbers),
        "would_call_count": len(risk_numbers),
        "notes": (
            f"오프라인 dry-run: {page_total}쪽 중 위험 페이지 {len(risk_numbers)}쪽만 VL로 보낼 계획. "
            "실제 API 호출 0건·비용 0원(측정값 아님, 계획만)."
        ),
    }


def run_benchmark(pdf_bytes: bytes, *, filename: str | None = None, max_pages: int = 200) -> dict[str, Any]:
    """PDF 바이트 → 4-파서 비교 리포트(dict)."""
    import hashlib

    total_pages, page_texts = extract_page_texts(pdf_bytes, max_pages=max_pages)
    risk_list = detect_risk_pages(page_texts)
    risk_numbers = [r["page"] for r in risk_list if r["risk"]]
    parsers = [
        _run_pypdf(pdf_bytes, risk_numbers, max_pages),
        _run_pdfplumber(pdf_bytes, risk_numbers, max_pages),
        _run_docling_stub(risk_numbers),
        _run_selective_vl_stub(risk_numbers, min(total_pages, max_pages)),
    ]
    return {
        "tool": "rag-studio table_parser_benchmark",
        "offline": True,
        "paid_calls": 0,
        "pdf": {
            "name": filename or "document.pdf",
            "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
            "bytes": len(pdf_bytes),
            "page_count": total_pages,
            "pages_scanned": len(page_texts),
        },
        "risk_pages": risk_list,
        "risk_page_numbers": risk_numbers,
        "parsers": parsers,
    }


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: dict[str, Any]) -> str:
    pdf = report["pdf"]
    risk_numbers = report["risk_page_numbers"]
    lines = [
        "# 표 파서 비교 하네스 (오프라인)",
        "",
        f"- 파일: `{pdf['name']}` · {pdf['bytes']} bytes · {pdf['page_count']}쪽(스캔 {pdf['pages_scanned']}쪽)",
        f"- SHA-256: `{pdf['sha256']}`",
        f"- 위험 페이지: {len(risk_numbers)}쪽 {risk_numbers} · 유료 호출 {report['paid_calls']}건"
        f" · 오프라인 {report['offline']}",
        "",
        "## 파서별 비교",
        "",
        "| 파서 | 상태 | 쪽 | 글자 있는 쪽 | 글자 수 | 표 | 행 | 칸 | 위험 페이지 | 유료 호출 | 비고 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|",
    ]
    for p in report["parsers"]:
        if p["status"] == "executed":
            risk_cell = f"{p['risk_pages_with_text']}/{len(risk_numbers)}쪽 글자 있음"
        elif p.get("would_call_pages") is not None:
            risk_cell = f"{len(p['would_call_pages'])}쪽 호출 예정"
        else:
            risk_cell = "—"
        lines.append(
            "| "
            + " | ".join(
                [
                    _cell(p["name"]),
                    _cell(p["status"]),
                    _cell(p["pages_scanned"]),
                    _cell(p["pages_with_text"]),
                    _cell(p["chars_total"]),
                    _cell(p["tables_found"]),
                    _cell(p["rows_found"]),
                    _cell(p["cells_found"]),
                    _cell(risk_cell),
                    _cell(p["paid_calls"]),
                    _cell(p["notes"]),
                ]
            )
            + " |"
        )
    lines += ["", "## 위험 페이지 판정 (결정론 신호)", ""]
    if report["risk_pages"]:
        lines += ["| 쪽 | 글자 수 | 위험 점수 | 위험 | 신호 |", "|---:|---:|---:|---|---|"]
        for r in report["risk_pages"]:
            signals = ", ".join(f"{s['code']}({s['weight']})" for s in r["signals"]) or "—"
            mark = "예" if r["risk"] else "아니오"
            lines.append(f"| {r['page']} | {r['chars']} | {r['risk_score']} | {mark} | {signals} |")
    else:
        lines.append("(쪽 없음)")
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="table_parser_benchmark.py",
        description="위험 페이지 탐지 + 4-파서(pypdf/pdfplumber/Docling 스텁/Selective VL dry-run) 비교 표",
    )
    ap.add_argument("pdf", help="비교할 PDF 파일 경로")
    ap.add_argument("--json", dest="json_out", metavar="PATH", help="JSON 리포트를 파일로 저장")
    ap.add_argument("--markdown", dest="markdown_out", metavar="PATH", help="Markdown 리포트를 파일로 저장")
    ap.add_argument("--format", choices=("markdown", "json"), default="markdown", help="표준출력 형식(기본 markdown)")
    ap.add_argument("--max-pages", type=int, default=200)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.pdf)
    try:
        data = path.read_bytes()
    except OSError as exc:
        print(f"PDF를 읽지 못했어요: {exc}", file=sys.stderr)
        return 2
    try:
        report = run_benchmark(data, filename=path.name, max_pages=args.max_pages)
    except ParseError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False), file=sys.stderr)
        return 2
    markdown = render_markdown(report)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    try:
        if args.json_out:
            Path(args.json_out).write_text(payload + "\n", encoding="utf-8")
        if args.markdown_out:
            Path(args.markdown_out).write_text(markdown + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"리포트를 저장하지 못했어요: {exc}", file=sys.stderr)
        return 2
    print(payload if args.format == "json" else markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
