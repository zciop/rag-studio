"""`rag-studio table-check <pdf>` — 오프라인 표 안전 검사(위험 페이지·산술 감사·절단 알람).

유료 API·네트워크 호출 0건. pypdf 글자 층으로 위험 페이지·절단 신호를 보고, pdfplumber(설치 시)가
찾은 표 격자로 내부 산술 항등식(합계·증감률·비중)을 검사해 JSON 리포트 하나로 돌려준다.
PDF 원문·전체 경로는 리포트에 넣지 않는다(파일 이름·SHA-256·바이트 수만).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..adapters.parsers import ParseError, open_pdf
from .table_audit import audit_table, truncation_alarm
from .table_risk import assess_page

MAX_CHECK_PAGES = 200


def extract_page_texts(pdf_bytes: bytes, *, max_pages: int | None = None) -> tuple[int, list[dict[str, Any]]]:
    """pypdf 로 쪽별 글을 뽑는다(암호·손상은 ParseError). (전체 쪽 수, [{page, text}])."""
    pages = open_pdf(pdf_bytes)
    total = len(pages)
    out: list[dict[str, Any]] = []
    for n, page in enumerate(pages, start=1):
        if max_pages is not None and n > max_pages:
            break
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 — 쪽 하나의 실패는 그 쪽 글 없음으로 둔다
            text = ""
        out.append({"page": n, "text": re.sub(r"[ \t]+\n", "\n", text)})
    return total, out


def extract_tables_pdfplumber(pdf_bytes: bytes, *, max_pages: int | None = None) -> dict[str, Any]:
    """pdfplumber 표 격자 추출. 미설치·열기 실패는 available/failed 로 정직하게 알린다."""
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover — 개발 의존성에 pdfplumber가 있어 보통 설치되어 있다
        return {"available": False, "failed": False, "reason": "pdfplumber가 설치되어 있지 않아요", "tables": []}
    tables_out: list[dict[str, Any]] = []
    try:
        pdf = pdfplumber.open(io.BytesIO(pdf_bytes))
    except Exception as exc:  # noqa: BLE001 — pdfminer 계열 오류를 한 가지로 알린다
        return {
            "available": True,
            "failed": True,
            "reason": f"pdfplumber로 열지 못했어요({type(exc).__name__})",
            "tables": [],
        }
    with pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            if max_pages is not None and page_no > max_pages:
                break
            try:
                found = page.find_tables()
            except Exception:  # noqa: BLE001 — 쪽 하나 실패는 그 쪽 표 없음으로 둔다
                found = []
            table_no = 0
            for t in found:
                try:
                    grid = t.extract()
                except Exception:  # noqa: BLE001
                    continue
                rows = [[" ".join((cell or "").split()) for cell in row] for row in grid]
                if len(rows) < 2:
                    continue
                width = max(len(r) for r in rows)
                if width < 2:
                    continue
                if sum(bool(cell) for row in rows for cell in row) < 3:
                    continue
                table_no += 1
                tables_out.append({"page": page_no, "table": table_no, "rows": rows})
            page.close()
    return {"available": True, "failed": False, "reason": None, "tables": tables_out}


def run_table_check(
    pdf_bytes: bytes,
    *,
    filename: str | None = None,
    tolerance: Decimal | None = None,
    dash_as_zero: bool = True,
    max_pages: int = MAX_CHECK_PAGES,
) -> dict[str, Any]:
    """PDF 바이트 → 오프라인 표 안전 검사 리포트(dict)."""
    total_pages, pages = extract_page_texts(pdf_bytes, max_pages=max_pages)
    risk_list = [assess_page(p["page"], p["text"]) for p in pages]
    risk_numbers = [r["page"] for r in risk_list if r["risk"]]

    extracted = extract_tables_pdfplumber(pdf_bytes, max_pages=max_pages)
    tables_by_page: dict[int, list[list[list[str]]]] = {}
    audit_results: list[dict[str, Any]] = []
    all_checks: list[dict[str, Any]] = []
    for t in extracted["tables"]:
        page_no = int(t["page"])
        tables_by_page.setdefault(page_no, []).append(t["rows"])
        res = audit_table(
            t["rows"],
            name=f"p{page_no}.t{t['table']}",
            page=page_no,
            tolerance=tolerance,
            dash_as_zero=dash_as_zero,
        )
        audit_results.append(res)
        all_checks.extend(res["checks"])

    n_pass = sum(1 for c in all_checks if c["status"] == "PASS")
    n_mismatch = sum(1 for c in all_checks if c["status"] == "MISMATCH")
    n_skipped = sum(1 for c in all_checks if c["status"] == "SKIPPED")
    audit_status = "MISMATCH" if n_mismatch else ("PASS" if n_pass else "SKIPPED")

    pages_for_trunc = [
        {"page": p["page"], "text": p["text"], "tables": tables_by_page.get(p["page"], [])} for p in pages
    ]
    trunc = truncation_alarm(pages_for_trunc)

    status = "PASS" if (not risk_numbers and n_mismatch == 0 and trunc["status"] == "CLEAR") else "REVIEW"
    return {
        "tool": "rag-studio table-check",
        "offline": True,
        "paid_calls": 0,
        "file": {
            "name": filename or "document.pdf",
            "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
            "bytes": len(pdf_bytes),
            "page_count": total_pages,
            "pages_scanned": len(pages),
        },
        "risk_pages": risk_list,
        "risk_page_numbers": risk_numbers,
        "arithmetic_audit": {
            "available": extracted["available"],
            "failed": extracted["failed"],
            "reason": extracted["reason"],
            "tables": audit_results,
            "summary": {
                "status": audit_status,
                "tables": len(audit_results),
                "pass": n_pass,
                "mismatch": n_mismatch,
                "skipped": n_skipped,
                "checks": len(all_checks),
            },
        },
        "truncation_alarm": trunc,
        "summary": {
            "status": status,
            "risk_pages": len(risk_numbers),
            "tables_checked": len(audit_results),
            "arithmetic_pass": n_pass,
            "arithmetic_mismatch": n_mismatch,
            "arithmetic_skipped": n_skipped,
            "truncation_alarms": len(trunc["alarms"]),
        },
    }


def _human_summary(report: dict[str, Any]) -> str:
    s = report["summary"]
    risks = report["risk_page_numbers"]
    lines = [
        f"상태 {s['status']} · 쪽 {report['file']['pages_scanned']}/{report['file']['page_count']}"
        f" · 위험 페이지 {s['risk_pages']}쪽{(' ' + str(risks)) if risks else ''}"
        f" · 표 {s['tables_checked']}개"
        f" · 산술 PASS {s['arithmetic_pass']}/MISMATCH {s['arithmetic_mismatch']}/SKIPPED {s['arithmetic_skipped']}"
        f" · 절단 알람 {s['truncation_alarms']}"
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="rag-studio table-check",
        description="PDF 표 안전 검사(오프라인): 위험 페이지·산술 감사·절단 알람을 JSON 리포트로 출력합니다.",
    )
    ap.add_argument("pdf", help="검사할 PDF 파일 경로")
    ap.add_argument("--json", dest="json_out", metavar="PATH", help="리포트 JSON을 파일로도 저장")
    ap.add_argument("--tolerance", default=None, help="산술 감사 허용 오차(기본: 표 소수 자리에서 나온 반올림 오차)")
    ap.add_argument("--no-dash-zero", action="store_true", help="'-' 칸을 0으로 보지 않음")
    ap.add_argument("--strict", action="store_true", help="위험 페이지·불일치·알람이 있으면 종료 코드 1")
    ap.add_argument("--max-pages", type=int, default=MAX_CHECK_PAGES, help=f"검사할 최대 쪽 수(기본 {MAX_CHECK_PAGES})")
    ap.add_argument("--quiet", action="store_true", help="사람용 요약(stderr)을 쓰지 않음")
    return ap


def cli(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    path = Path(args.pdf)
    try:
        data = path.read_bytes()
    except OSError as exc:
        print(f"PDF를 읽지 못했어요: {exc}", file=sys.stderr)
        return 2
    tolerance: Decimal | None = None
    if args.tolerance is not None:
        try:
            tolerance = Decimal(str(args.tolerance))
        except InvalidOperation:
            print("--tolerance 값이 숫자가 아니에요", file=sys.stderr)
            return 2
    if args.max_pages < 1:
        print("--max-pages는 1 이상이어야 해요", file=sys.stderr)
        return 2
    try:
        report = run_table_check(
            data,
            filename=path.name,
            tolerance=tolerance,
            dash_as_zero=not args.no_dash_zero,
            max_pages=args.max_pages,
        )
    except ParseError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False), file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        try:
            Path(args.json_out).write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"리포트를 저장하지 못했어요: {exc}", file=sys.stderr)
            return 2
    print(text)
    if not args.quiet:
        print(_human_summary(report), file=sys.stderr)
    if args.strict and report["summary"]["status"] != "PASS":
        return 1
    return 0
