"""오프라인 셀 단위 검증 영수증 체커(M4) — 네트워크 0, LLM 0, 유료 API 0건, 표준 라이브러리만 쓴다.

문서 전체 해시만 보는 것이 아니라 "이 셀의 글자가 이 PDF의 이 쪽에 정말 있었는가"를
PDF 바이트 해시 + 셀 텍스트 해시로 다시 계산해 검증한다.

영수증 JSON(cell-receipt-v1):
  {
    "schema_version": "cell-receipt-v1",
    "pdf_sha256": "<원본 PDF 바이트의 SHA-256>",
    "page": 3,                          # 1부터 시작하는 쪽 번호
    "cell_text": "1,234",               # 셀에서 읽은 글자 그대로
    "cell_sha256": "<cell_text의 SHA-256>",
    "source": "local" | "vl_estimated"  # local: 로컬 파서가 읽은 글자 · vl_estimated: VL 모델 추정
  }
  · cell_sha256은 cell_text를 NFKC 정규화하고 연속 공백을 한 칸으로 접은 뒤 UTF-8로 해시한다(cell_digest).
  · bbox·quote 같은 추가 필드는 있어도 되고 검증에 쓰지 않는다.

판정(3가지):
  VALID           PDF 해시와 셀 해시가 모두 맞다. pypdf가 있으면 쪽 번호 범위와 본문에 그 글자가 있는지도 본다.
  TAMPERED        PDF 바이트·셀 텍스트·쪽 번호 중 하나라도 영수증과 어긋난다.
  MISSING_SOURCE  원본 PDF 파일이 없거나 읽을 수 없어 대조할 수 없다.

정직 표기:
  · source가 vl_estimated인 셀은 해시가 맞아도 "원문 글자 그대로"가 아니라 모델 추정이다(text_guarantee=estimated).
    스캔 PDF라 글자 층이 없으면 본문 대조를 건너뛰고 그 사실을 결과에 적는다.
  · pypdf가 설치돼 있지 않으면 쪽 본문 대조만 건너뛰고 해시 검증 결과를 그대로 낸다(설치 강제 없음).

사용 예:
  python scripts/verify_receipt.py --receipt receipt.json --pdf doc.pdf
  python scripts/verify_receipt.py --receipt receipts.jsonl --pdf doc.pdf --out-json dist/receipt-check.json

종료 코드: 0 VALID, 1 TAMPERED, 2 MISSING_SOURCE, 3 입력 오류.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "cell-receipt-verification-v1"
RECEIPT_SCHEMA_VERSION = "cell-receipt-v1"
HASH_SCHEME = "sha256(nfkc-collapse-ws(cell_text))-v1"

VALID = "VALID"
TAMPERED = "TAMPERED"
MISSING_SOURCE = "MISSING_SOURCE"

EXIT_CODES = {VALID: 0, TAMPERED: 1, MISSING_SOURCE: 2}
EXIT_INPUT = 3

REQUIRED_FIELDS = ("pdf_sha256", "page", "cell_text", "cell_sha256", "source")
SOURCES = ("local", "vl_estimated")

HONESTY_NOTES = {
    "local": "원본 PDF 해시와 셀 텍스트 해시가 모두 맞습니다. 로컬 파서가 읽은 글자입니다.",
    "vl_estimated": (
        "해시는 맞지만 이 셀은 VL 모델이 이미지에서 추정한 값(vl_estimated)입니다. "
        "원문 글자를 그대로 옮겼다는 보증이 아니므로 근거로 쓰기 전에 원본 쪽 이미지를 함께 확인하세요."
    ),
}


class ReceiptInputError(ValueError):
    """영수증 JSON을 해석할 수 없을 때(종료 코드 3)."""


# ---------------------------------------------------------------- 해시 규칙


def normalize_cell_text(text: str) -> str:
    """셀 텍스트 해시 규칙: NFKC 정규화 후 연속 공백을 한 칸으로 접고 앞뒤 공백을 지운다."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def cell_digest(text: str) -> str:
    """cell_text → cell_sha256. 영수증을 만드는 쪽과 검증하는 쪽이 같은 함수를 쓴다."""
    return hashlib.sha256(normalize_cell_text(text).encode("utf-8")).hexdigest()


def pdf_digest(pdf_path: Path) -> str:
    """PDF 파일 바이트 전체의 SHA-256."""
    return hashlib.sha256(pdf_path.read_bytes()).hexdigest()


def _is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower())


# ---------------------------------------------------------------- 영수증 만들기·읽기


def build_receipt(
    pdf_path: Path,
    *,
    page: int,
    cell_text: str,
    source: str = "local",
    **extra: Any,
) -> dict[str, Any]:
    """PDF와 셀 글자로 영수증 딕셔너리를 만든다(해시는 여기서 계산)."""
    if source not in SOURCES:
        raise ReceiptInputError(f"source는 {' 또는 '.join(SOURCES)}여야 해요: {source!r}")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ReceiptInputError(f"page는 1 이상의 정수여야 해요: {page!r}")
    if not isinstance(cell_text, str) or not normalize_cell_text(cell_text):
        raise ReceiptInputError("cell_text가 비어 있어요")
    receipt: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "pdf_sha256": pdf_digest(pdf_path),
        "page": page,
        "cell_text": cell_text,
        "cell_sha256": cell_digest(cell_text),
        "source": source,
    }
    receipt.update(extra)
    return receipt


def validate_receipt(receipt: Any, where: str = "receipt") -> dict[str, Any]:
    """영수증 필수 항목과 형식을 확인한다. 고칠 수 없는 형식 오류는 ReceiptInputError."""
    if not isinstance(receipt, dict):
        raise ReceiptInputError(f"{where}: 영수증은 JSON 객체여야 해요")
    missing = [name for name in REQUIRED_FIELDS if name not in receipt]
    if missing:
        raise ReceiptInputError(f"{where}: 필수 항목이 없어요: {', '.join(missing)}")
    if not _is_sha256_hex(receipt["pdf_sha256"]):
        raise ReceiptInputError(f"{where}: pdf_sha256은 64자리 16진수 SHA-256이어야 해요")
    if not _is_sha256_hex(receipt["cell_sha256"]):
        raise ReceiptInputError(f"{where}: cell_sha256은 64자리 16진수 SHA-256이어야 해요")
    if isinstance(receipt["page"], bool) or not isinstance(receipt["page"], int) or receipt["page"] < 1:
        raise ReceiptInputError(f"{where}: page는 1 이상의 정수여야 해요")
    if not isinstance(receipt["cell_text"], str):
        raise ReceiptInputError(f"{where}: cell_text는 문자열이어야 해요")
    if receipt["source"] not in SOURCES:
        raise ReceiptInputError(f"{where}: source는 {' 또는 '.join(SOURCES)}여야 해요: {receipt['source']!r}")
    return receipt


def load_receipts(path: Path) -> list[dict[str, Any]]:
    """영수증 파일을 읽는다. JSON 객체 1개, JSON 배열, JSONL을 모두 받는다."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ReceiptInputError(f"영수증 파일을 찾을 수 없어요: {path}") from exc
    except OSError as exc:
        raise ReceiptInputError(f"영수증 파일을 읽을 수 없어요: {path} ({exc})") from exc
    stripped = text.strip()
    if not stripped:
        raise ReceiptInputError(f"영수증 파일이 비어 있어요: {path}")
    items: list[Any]
    try:
        whole = json.loads(stripped)
    except json.JSONDecodeError:
        items = []
        for lineno, line in enumerate(stripped.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ReceiptInputError(f"{path}:{lineno}: JSON을 읽을 수 없어요 ({exc.msg})") from exc
    else:
        items = whole if isinstance(whole, list) else [whole]
    if not items:
        raise ReceiptInputError(f"영수증이 하나도 없어요: {path}")
    return [validate_receipt(item, f"{path} #{i}") for i, item in enumerate(items, 1)]


# ---------------------------------------------------------------- 검증


def _read_page_texts(pdf_path: Path) -> tuple[list[str] | None, str]:
    """pypdf가 있으면 쪽별 글자를 뽑는다. 없으면 (None, 이유)를 돌려준다."""
    try:
        import pypdf  # type: ignore[import-not-found]
    except ImportError:
        return None, "pypdf가 없어 쪽 본문 대조를 건너뜀(해시 검증만 수행)"
    try:
        reader = pypdf.PdfReader(str(pdf_path))
        texts: list[str] = []
        for page in reader.pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 — 깨진 글꼴이면 그 쪽만 빈 글로 둔다
                texts.append("")
        return texts, ""
    except Exception as exc:  # noqa: BLE001 — PDF가 깨졌으면 본문 대조 불가로 내린다
        return None, f"PDF 본문을 열지 못해 쪽 본문 대조를 건너뜀 ({type(exc).__name__})"


def _check(name: str, ok: bool, detail: str, *, skipped: bool = False, advisory: bool = False) -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail, "skipped": skipped, "advisory": advisory}


def verify_receipt(receipt: dict[str, Any], pdf_path: Path) -> dict[str, Any]:
    """영수증 하나를 원본 PDF에 대고 검증한다. 네트워크·LLM을 쓰지 않는다."""
    validate_receipt(receipt)
    checks: list[dict[str, Any]] = []
    problems: list[str] = []
    pdf_info: dict[str, Any] = {"path": str(pdf_path), "exists": pdf_path.is_file()}

    pdf_ok = False
    actual_sha: str | None = None
    if pdf_info["exists"]:
        try:
            raw = pdf_path.read_bytes()
        except OSError as exc:
            pdf_info["exists"] = False
            pdf_info["error"] = str(exc)
        else:
            pdf_info["bytes"] = len(raw)
            actual_sha = hashlib.sha256(raw).hexdigest()
            pdf_info["sha256"] = actual_sha
    pdf_ok = pdf_info["exists"]

    # 1) 원본 PDF 바이트 해시
    if not pdf_ok:
        checks.append(_check("pdf_sha256", True, f"원본 PDF가 없어 대조할 수 없어요: {pdf_path}", skipped=True))
        problems.append(f"원본 PDF를 찾을 수 없어요: {pdf_path}")
    else:
        match = actual_sha == receipt["pdf_sha256"].lower()
        checks.append(
            _check(
                "pdf_sha256",
                match,
                "PDF 바이트 해시가 영수증의 pdf_sha256과 같아요"
                if match
                else f"PDF 바이트 해시가 달라요: 영수증 {receipt['pdf_sha256'][:12]}… ≠ 실제 {str(actual_sha)[:12]}…",
            )
        )
        if not match:
            problems.append("pdf_sha256 불일치 — 다른 파일이거나 PDF 바이트가 바뀌었어요")

    # 2) 셀 텍스트 해시
    computed_cell = cell_digest(receipt["cell_text"])
    cell_match = computed_cell == receipt["cell_sha256"].lower()
    checks.append(
        _check(
            "cell_sha256",
            cell_match,
            "cell_text를 규칙대로 해시한 값이 cell_sha256과 같아요"
            if cell_match
            else f"cell_text 해시가 달라요: 영수증 {receipt['cell_sha256'][:12]}… ≠ 계산 {computed_cell[:12]}…",
        )
    )
    if not cell_match:
        problems.append("cell_sha256 불일치 — cell_text가 영수증 서명 이후에 바뀌었어요")

    # 3) 쪽 번호·본문 대조 (pypdf가 있을 때만, 결과에는 건너뜀을 표시)
    page_number = receipt["page"]
    if not pdf_ok:
        checks.append(_check("page_in_range", True, "원본 PDF가 없어 쪽 번호를 확인하지 못했어요", skipped=True))
        checks.append(_check("page_text_contains_cell", True, "원본 PDF가 없어 본문 대조를 건너뛰었어요", skipped=True))
    else:
        page_texts, reason = _read_page_texts(pdf_path)
        if page_texts is None:
            checks.append(_check("page_in_range", True, reason, skipped=True))
            checks.append(_check("page_text_contains_cell", True, reason, skipped=True))
        else:
            pdf_info["page_count"] = len(page_texts)
            in_range = 1 <= page_number <= len(page_texts)
            checks.append(
                _check(
                    "page_in_range",
                    in_range,
                    f"{page_number}쪽 / 전체 {len(page_texts)}쪽"
                    if in_range
                    else f"PDF는 {len(page_texts)}쪽인데 영수증은 {page_number}쪽이에요",
                )
            )
            if not in_range:
                problems.append(f"page 불일치 — PDF는 {len(page_texts)}쪽뿐인데 영수증은 {page_number}쪽")
                checks.append(
                    _check("page_text_contains_cell", True, "쪽 범위를 벗어나 본문 대조를 건너뛰었어요", skipped=True)
                )
            else:
                raw_text = page_texts[page_number - 1]
                folded_page = normalize_cell_text(raw_text)
                if not folded_page:
                    checks.append(
                        _check(
                            "page_text_contains_cell",
                            True,
                            "글자 층이 없는 쪽이라 본문 대조를 건너뜀(스캔 PDF이거나 이미지 쪽)",
                            skipped=True,
                        )
                    )
                else:
                    needle = normalize_cell_text(receipt["cell_text"])
                    found = needle in folded_page
                    if receipt["source"] == "vl_estimated":
                        # VL 추정값은 글자 층과 다를 수 있다 → 참고만 하고 판정에 쓰지 않는다
                        checks.append(
                            _check(
                                "page_text_contains_cell",
                                True,
                                "VL 추정 셀이라 본문 대조는 참고용"
                                + ("" if found else " — 글자 층에서 같은 글자를 찾지 못했어요(추정 차이 가능)"),
                                advisory=True,
                            )
                        )
                    else:
                        checks.append(
                            _check(
                                "page_text_contains_cell",
                                found,
                                f"{page_number}쪽 글자 층에서 cell_text를 찾았어요"
                                if found
                                else f"{page_number}쪽 글자 층에서 cell_text를 찾지 못했어요",
                            )
                        )
                        if not found:
                            problems.append(f"page_text 불일치 — {page_number}쪽 본문에 cell_text가 없어요")

    hard_fail = any(not c["ok"] and not c["skipped"] and not c["advisory"] for c in checks)
    if hard_fail:
        status = TAMPERED
    elif not pdf_ok:
        status = MISSING_SOURCE
    else:
        status = VALID

    source = receipt["source"]
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "exit_code": EXIT_CODES[status],
        "hash_scheme": HASH_SCHEME,
        "source": source,
        "text_guarantee": "verbatim" if source == "local" else "estimated",
        "honesty_note": HONESTY_NOTES[source],
        "pdf": pdf_info,
        "receipt": {name: receipt[name] for name in REQUIRED_FIELDS},
        "checks": checks,
        "problems": problems,
    }


def verify_file(receipt_path: Path, pdf_path: Path) -> dict[str, Any]:
    """영수증 파일(1개 또는 목록)을 모두 검증하고 요약을 붙인다."""
    receipts = load_receipts(receipt_path)
    results = [verify_receipt(r, pdf_path) for r in receipts]
    summary = {VALID: 0, TAMPERED: 0, MISSING_SOURCE: 0}
    for r in results:
        summary[r["status"]] += 1
    if summary[TAMPERED]:
        overall = TAMPERED
    elif summary[MISSING_SOURCE]:
        overall = MISSING_SOURCE
    else:
        overall = VALID
    return {
        "schema_version": SCHEMA_VERSION,
        "status": overall,
        "exit_code": EXIT_CODES[overall],
        "receipt_path": str(receipt_path),
        "pdf_path": str(pdf_path),
        "summary": {"total": len(results), **summary},
        "results": results,
        "network_calls": 0,
        "llm_calls": 0,
    }


def _line_for(result: dict[str, Any], index: int) -> str:
    receipt = result["receipt"]
    base = (
        f"[{result['status']}] #{index} p.{receipt['page']} "
        f"cell={receipt['cell_text']!r} source={result['source']} ({result['text_guarantee']})"
    )
    if result["problems"]:
        base += " — " + " / ".join(result["problems"])
    return base


def format_report(report: dict[str, Any]) -> str:
    """사람이 읽는 요약(표준 출력)."""
    summary = report["summary"]
    lines = [
        f"{report['status']} — 영수증 {summary['total']}건: "
        f"VALID {summary[VALID]} · TAMPERED {summary[TAMPERED]} · MISSING_SOURCE {summary[MISSING_SOURCE]}"
    ]
    for i, result in enumerate(report["results"], 1):
        lines.append(_line_for(result, i))
        if result["source"] == "vl_estimated":
            lines.append(f"  · {result['honesty_note']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_receipt.py",
        description="셀 단위 검증 영수증(JSON)을 원본 PDF 바이트 해시로 오프라인 재검증한다.",
    )
    parser.add_argument("--receipt", required=True, type=Path, help="영수증 JSON/JSONL 경로(객체 1개·배열·JSONL)")
    parser.add_argument("--pdf", required=True, type=Path, help="원본 PDF 경로")
    parser.add_argument(
        "--out-json", "--json", dest="out_json", type=Path, default=None, help="검증 결과 JSON을 쓸 경로"
    )
    parser.add_argument("--quiet", action="store_true", help="표준 출력 요약을 찍지 않는다")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    args = _build_parser().parse_args(argv)
    try:
        report = verify_file(args.receipt, args.pdf)
    except ReceiptInputError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return EXIT_INPUT
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(format_report(report) + "\n")
    if report["status"] != VALID:
        print(f"판정: {report['status']}", file=sys.stderr)
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
