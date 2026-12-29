"""원문 판별·파싱(PLAN PART 09 Data Engine).

- 판별: 확장자 + 내용(시그니처·디코딩)을 함께 본다. 둘이 어긋나면 '확장자 위장'.
- 파싱 결과는 블록 목록과 '정규화 텍스트'. 블록 텍스트를 빈 줄 2개(\\n\\n)로 이어 붙인 것이 정규화 텍스트이고,
  모든 블록의 locator(char_start, char_end)는 이 정규화 텍스트 기준이다 → 역추적: text[start:end] == block.text
- 파서는 순수 함수(입력 bytes → 결과)라 rag_runtime에서도 쓸 수 있다.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

SEP = "\n\n"
MAX_BYTES = 200 * 1024 * 1024
IMAGE_KINDS = {"png", "jpg", "jpeg"}
KINDS = {"pdf", "docx", "txt", "md", "csv", "json", "xlsx"} | IMAGE_KINDS
OCR_MIN_CHARS_PER_PAGE = 20


class ParseError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass
class ParsedBlock:
    text: str
    kind: str = "text"  # text | heading | table_row | page_text
    page: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    char_start: int = 0
    char_end: int = 0


@dataclass
class ParseResult:
    blocks: list[ParsedBlock]
    text: str
    parser: str
    page_count: int | None = None
    needs_ocr_pages: list[int] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)


LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def assemble(blocks: list[ParsedBlock], parser: str, **kw: Any) -> ParseResult:
    """빈 블록을 버리고 정규화 텍스트·오프셋을 계산한다.

    일부 PDF 글꼴(예: KSCpc-EUC-H)은 짝 없는 대리 문자를 내보내 UTF-8로 저장할 수 없다. 한 글자를 U+FFFD 한 글자로
    바꿔 오프셋을 그대로 두고, 바꾼 글자 수를 경고로 남긴다(전에는 수집 작업이 멈춰 자료가 '처리 중'으로 남았다).
    """
    kept: list[ParsedBlock] = []
    parts: list[str] = []
    pos = 0
    replaced = 0
    for b in blocks:
        clean, n = LONE_SURROGATE.subn("\ufffd", b.text)
        replaced += n
        t = clean.strip()
        if not t:
            continue
        if parts:
            pos += len(SEP)
        b.text = t
        b.char_start, b.char_end = pos, pos + len(t)
        pos = b.char_end
        parts.append(t)
        kept.append(b)
    if replaced:
        kw["warnings"] = [*kw.get("warnings", []), {"code": "TEXT_INVALID_CHARS", "replaced": replaced}]
    return ParseResult(blocks=kept, text=SEP.join(parts), parser=parser, **kw)


# ---------------------------------------------------------------- 판별


def detect_kind(filename: str, data: bytes) -> str:
    """확장자와 내용을 함께 확인한다. 어긋나면 ParseError(FILE_DISGUISED)."""
    if len(data) == 0:
        raise ParseError("FILE_EMPTY", "빈 파일이에요 — 내용이 있는 파일을 올려 주세요")
    if len(data) > MAX_BYTES:
        raise ParseError("FILE_TOO_LARGE", "200 MB를 넘는 파일은 올릴 수 없어요")
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in KINDS:
        raise ParseError(
            "FILE_UNSUPPORTED",
            f"지원하지 않는 형식이에요(.{ext or '없음'}) — PDF·DOCX·TXT·MD·CSV·JSON·XLSX·PNG·JPG를 올려 주세요",
        )
    if ext in IMAGE_KINDS:
        if len(data) > 15 * 1024 * 1024:
            raise ParseError("FILE_TOO_LARGE", "이미지는 15 MB까지 지원해요")
        signature = data.startswith(b"\x89PNG\r\n\x1a\n") if ext == "png" else data.startswith(b"\xff\xd8\xff")
        if not signature:
            raise ParseError("FILE_DISGUISED", "확장자와 이미지 형식이 일치하지 않아요")
    is_pdf = data[:5] == b"%PDF-"
    is_zip = data[:4] == b"PK\x03\x04"
    if ext == "pdf" and not is_pdf:
        raise ParseError(
            "FILE_DISGUISED", "확장자는 PDF인데 내용은 PDF가 아니에요 — 원래 형식으로 저장해 다시 올려 주세요"
        )
    if ext == "docx":
        if not is_zip:
            raise ParseError("FILE_DISGUISED", "확장자는 DOCX인데 내용은 Word 문서가 아니에요")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" not in z.namelist():
                    raise ParseError("FILE_DISGUISED", "ZIP 파일이지만 Word 문서(word/document.xml)가 없어요")
        except zipfile.BadZipFile as e:
            raise ParseError("FILE_CORRUPT", "DOCX 파일이 손상됐어요") from e
    if ext == "xlsx":
        if not is_zip:
            raise ParseError("FILE_DISGUISED", "확장자는 XLSX인데 Excel 통합 문서가 아니에요")
        from .xlsx_parser import validate_archive

        validate_archive(data)
    if ext in {"txt", "md", "csv", "json"}:
        if is_pdf or is_zip or b"\x00" in data[:4096]:
            raise ParseError("FILE_DISGUISED", f"확장자는 .{ext}인데 내용은 텍스트가 아니에요")
        decode_text(data)
    return ext


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ParseError("TEXT_ENCODING", "글자 인코딩을 알 수 없어요 — UTF-8로 저장해 다시 올려 주세요")


# ---------------------------------------------------------------- 텍스트 계열

HEADING = re.compile(r"^#{1,6}\s+")


def _paragraphs(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def parse_txt(data: bytes) -> ParseResult:
    return assemble([ParsedBlock(p) for p in _paragraphs(decode_text(data))], "txt.paragraph")


def parse_md(data: bytes) -> ParseResult:
    blocks = []
    for p in _paragraphs(decode_text(data)):
        lines = p.split("\n")
        # 제목 줄은 따로 블록으로
        buf: list[str] = []
        for ln in lines:
            if HEADING.match(ln):
                if buf:
                    blocks.append(ParsedBlock("\n".join(buf)))
                    buf = []
                blocks.append(
                    ParsedBlock(HEADING.sub("", ln), kind="heading", meta={"level": len(ln) - len(ln.lstrip("#"))})
                )
            else:
                buf.append(ln)
        if buf:
            blocks.append(ParsedBlock("\n".join(buf)))
    return assemble(blocks, "md.paragraph")


def parse_csv(data: bytes, header: bool = True) -> ParseResult:
    text = decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        raise ParseError("FILE_EMPTY", "CSV에 데이터 행이 없어요")
    cols = rows[0] if header else [f"열{i + 1}" for i in range(len(rows[0]))]
    body = rows[1:] if header else rows
    blocks = []
    for i, r in enumerate(body, start=2 if header else 1):
        cells = [f"{cols[j] if j < len(cols) else f'열{j + 1}'}: {v.strip()}" for j, v in enumerate(r) if v.strip()]
        blocks.append(ParsedBlock(" | ".join(cells), kind="table_row", meta={"row": i}))
    return assemble(
        blocks,
        "csv.row",
        warnings=[] if header else [{"code": "CSV_NO_HEADER", "message": "1행을 머리글로 쓰지 않았어요"}],
    )


def parse_json(data: bytes) -> ParseResult:
    try:
        obj = json.loads(decode_text(data))
    except json.JSONDecodeError as e:
        raise ParseError("JSON_INVALID", f"JSON 형식이 올바르지 않아요({e.lineno}행 {e.colno}열)") from e
    items: list[tuple[str, Any]]
    if isinstance(obj, list):
        items = [(f"[{i}]", v) for i, v in enumerate(obj)]
    elif isinstance(obj, dict):
        items = list(obj.items())
    else:
        items = [("value", obj)]
    blocks = []
    for key, v in items:
        txt = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)
        blocks.append(ParsedBlock(txt, kind="record", meta={"key": key}))
    return assemble(blocks, "json.record")


# ---------------------------------------------------------------- PDF (pypdf)


def open_pdf(data: bytes) -> list[Any]:
    """PDF 쪽 목록. 암호·손상은 형식별 오류 코드로 알린다."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ParseError("PDF_ENCRYPTED", "암호가 걸린 PDF예요 — 암호를 푼 파일을 올려 주세요")
        pages = list(reader.pages)
    except ParseError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
        raise ParseError("PDF_CORRUPT", "PDF가 손상돼 읽을 수 없어요 — 원본을 다시 저장해 올려 주세요") from e
    if not pages:
        raise ParseError("PDF_CORRUPT", "PDF에 쪽이 없어요")
    return pages


def parse_pdf(data: bytes) -> ParseResult:
    pages = open_pdf(data)
    blocks: list[ParsedBlock] = []
    needs_ocr: list[int] = []
    for n, page in enumerate(pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 — 쪽 단위 실패는 그 쪽만 OCR 필요로 표시
            text = ""
        if len(text.strip()) < OCR_MIN_CHARS_PER_PAGE:
            needs_ocr.append(n)
        for p in _paragraphs(text):
            blocks.append(ParsedBlock(re.sub(r"[ \t]+\n", "\n", p), kind="text", page=n))
    return assemble(blocks, "pdf.pypdf", page_count=len(pages), needs_ocr_pages=needs_ocr)


def parse(kind: str, data: bytes, options: dict[str, Any] | None = None) -> ParseResult:
    options = options or {}
    from .nemotron_vl import PROFILE as NEMOTRON_VL_PROFILE

    if options.get("ocr_profile") == NEMOTRON_VL_PROFILE or options.get("image_engine") == NEMOTRON_VL_PROFILE:
        # 유료 외부 비전 호출은 순수 함수인 여기서 직접 하지 않는다.
        # application.vision_parse(예산·외부 전송 게이트)만 호출한다.
        raise ParseError(
            "VISION_GATE_REQUIRED",
            "Nebius Nemotron VL 파싱은 예산·외부 전송 게이트를 거치는"
            " application.vision_parse 경로에서만 실행할 수 있어요",
        )
    match kind:
        case "pdf":
            if options.get("ocr"):
                from .docling_parser import parse_pdf_docling

                profile = options.get("ocr_profile", "default")
                if profile == "ko-paddle":
                    from .paddle_ocr import parse_pdf_paddle

                    return parse_pdf_paddle(data)
                if not isinstance(profile, str) or profile not in ("default", "ko-tesseract"):
                    raise ParseError("OCR_PROFILE_INVALID", "지원하지 않는 OCR 설정이에요")
                return parse_pdf_docling(data, profile=profile)
            if options.get("pdf_layout"):
                from .pdf_layout import parse_pdf_layout

                return parse_pdf_layout(data)
            return parse_pdf(data)
        case "docx":
            from .docx_parser import parse_docx

            return parse_docx(data)
        case "txt":
            return parse_txt(data)
        case "md":
            return parse_md(data)
        case "csv":
            return parse_csv(data, header=bool(options.get("csv_header", True)))
        case "json":
            return parse_json(data)
        case "png" | "jpg" | "jpeg":
            from .image_ocr import parse_image

            engine = options.get("image_engine", "tesseract")
            if engine in ("paddle", "paddle-contrast"):
                from .paddle_ocr import parse_image_paddle

                return parse_image_paddle(kind, data, contrast=engine == "paddle-contrast")
            if engine != "tesseract":
                raise ParseError("OCR_PROFILE_INVALID", "지원하지 않는 이미지 OCR 엔진이에요")
            return parse_image(kind, data, psm=options.get("image_psm", 11))
        case "xlsx":
            from .xlsx_parser import parse_xlsx

            return parse_xlsx(data, fill_formulas=bool(options.get("xlsx_fill_formulas")))
    raise ParseError("FILE_UNSUPPORTED", f"지원하지 않는 형식: {kind}")
