"""STEP 03 파서: 판별(빈·미지원·위장·크기), 형식별 파싱, locator 역추적 100%, 손상·암호·2단·스캔 PDF."""

from __future__ import annotations

import json

import pytest

from rag_studio.adapters import parsers
from rag_studio.adapters.parsers import ParseError, ParseResult, detect_kind, parse
from tests.backend import fixtures_gen as fx


def roundtrip(res: ParseResult) -> None:
    """모든 블록의 locator 범위로 정규화 텍스트에서 블록 원문을 정확히 꺼낼 수 있어야 한다."""
    assert res.blocks, "블록이 없음"
    for b in res.blocks:
        assert res.text[b.char_start : b.char_end] == b.text
        assert b.text.strip() == b.text and b.text
    starts = [b.char_start for b in res.blocks]
    assert starts == sorted(starts)


# ---------------------------------------------------------------- 판별


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("empty.txt", b"", "FILE_EMPTY"),
        ("a.exe", b"MZ...", "FILE_UNSUPPORTED"),
        ("noext", b"hello", "FILE_UNSUPPORTED"),
        ("fake.pdf", "그냥 텍스트예요".encode(), "FILE_DISGUISED"),
        ("fake.docx", b"%PDF-1.7 not docx", "FILE_DISGUISED"),
        ("fake.txt", b"%PDF-1.7\n...", "FILE_DISGUISED"),
        ("bin.csv", b"a,b\x00\x01\x02", "FILE_DISGUISED"),
    ],
)
def test_detect_rejects(name: str, data: bytes, code: str):
    with pytest.raises(ParseError) as e:
        detect_kind(name, data)
    assert e.value.code == code


def test_detect_too_large(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(parsers, "MAX_BYTES", 10)
    with pytest.raises(ParseError, match="200 MB"):
        detect_kind("a.txt", b"x" * 11)


def test_detect_zip_without_word_is_disguised():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "x")
    with pytest.raises(ParseError) as e:
        detect_kind("a.docx", buf.getvalue())
    assert e.value.code == "FILE_DISGUISED"


@pytest.mark.parametrize(("name", "kind"), [("a.PDF", "pdf"), ("규정.md", "md"), ("x.json", "json")])
def test_detect_ok(name: str, kind: str):
    data = {"pdf": fx.pdf_two_pages(), "md": "# 제목".encode(), "json": b"{}"}[kind]
    assert detect_kind(name, data) == kind


# ---------------------------------------------------------------- 텍스트 계열


def test_txt_paragraphs_and_cp949():
    res = parse("txt", "첫 문단입니다.\r\n둘째 줄.\r\n\r\n\r\n두 번째 문단.".encode("cp949"))
    assert [b.text for b in res.blocks] == ["첫 문단입니다.\n둘째 줄.", "두 번째 문단."]
    roundtrip(res)


def test_md_headings_split():
    res = parse("md", "# 휴가 규정\n제1조 목적.\n\n## 연차\n15일을 받는다.".encode())
    assert [(b.kind, b.text) for b in res.blocks] == [
        ("heading", "휴가 규정"),
        ("text", "제1조 목적."),
        ("heading", "연차"),
        ("text", "15일을 받는다."),
    ]
    roundtrip(res)


def test_csv_header_and_no_header():
    data = "구분,한도\n숙박,120000\n일비,20000\n".encode()
    res = parse("csv", data)
    assert [b.text for b in res.blocks] == ["구분: 숙박 | 한도: 120000", "구분: 일비 | 한도: 20000"]
    assert res.blocks[0].meta["row"] == 2
    roundtrip(res)
    raw = parse("csv", data, {"csv_header": False})
    assert raw.blocks[0].text == "열1: 구분 | 열2: 한도" and len(raw.blocks) == 3


def test_json_records_and_invalid():
    res = parse("json", json.dumps([{"q": "연차는?", "a": "15일"}, "두 번째"], ensure_ascii=False).encode())
    assert len(res.blocks) == 2 and "15일" in res.blocks[0].text
    roundtrip(res)
    with pytest.raises(ParseError) as e:
        parse("json", b"{bad json")
    assert e.value.code == "JSON_INVALID"


def test_docx_paragraphs_headings_tables():
    res = parse("docx", fx.docx_simple())
    kinds = [(b.kind, b.text) for b in res.blocks]
    assert kinds[0] == ("heading", "출장비 정산 지침")
    assert ("text", "숙박비는 1박 12만 원 한도에서 실비로 정산한다.") in kinds
    assert ("table_row", "숙박 | 120,000원") in kinds
    roundtrip(res)


# ---------------------------------------------------------------- PDF


def test_pdf_pages_start_at_one():
    res = parse("pdf", fx.pdf_two_pages())
    assert res.page_count == 2 and res.needs_ocr_pages == []
    assert {b.page for b in res.blocks} == {1, 2}
    assert any("15 days" in b.text and b.page == 1 for b in res.blocks)
    roundtrip(res)


def test_pdf_two_columns_keeps_both_columns():
    """2단 편집: 두 단의 텍스트가 모두 남고 역추적 가능해야 한다. 읽는 순서 보정은 Docling 어댑터 몫."""
    res = parse("pdf", fx.pdf_two_columns())
    flat = " ".join(res.text.split())
    assert "Left column." in flat and "Right column." in flat
    assert "fifteen days" in flat and "seven days" in flat
    roundtrip(res)


def test_pdf_scanned_needs_ocr():
    res = parse("pdf", fx.pdf_scanned())
    assert res.page_count == 2 and res.needs_ocr_pages == [1, 2] and res.blocks == []


def test_pdf_corrupt_and_encrypted():
    with pytest.raises(ParseError) as e:
        parse("pdf", fx.pdf_corrupt())
    assert e.value.code == "PDF_CORRUPT"
    with pytest.raises(ParseError) as e2:
        parse("pdf", fx.pdf_encrypted())
    assert e2.value.code == "PDF_ENCRYPTED"


def test_lone_surrogates_become_replacement_chars_and_text_stays_storable():
    """일부 PDF 글꼴이 내는 짝 없는 대리 문자는 U+FFFD로 바꾼다. 글자 수가 같아 오프셋이 그대로이고 UTF-8로 저장된다."""
    blocks = [
        parsers.ParsedBlock(text="가\ud92e나", kind="paragraph", page=1),
        parsers.ParsedBlock(text="다", kind="paragraph", page=2),
    ]
    res = parsers.assemble(blocks, "pdf.text", page_count=2)
    assert res.text == "가\ufffd나\n\n다"
    res.text.encode("utf-8")  # 예외 없이 저장할 수 있어야 한다
    first = res.blocks[0]
    assert res.text[first.char_start : first.char_end] == "가\ufffd나"
    assert {"code": "TEXT_INVALID_CHARS", "replaced": 1} in res.warnings
    clean = parsers.assemble([parsers.ParsedBlock(text="정상", kind="paragraph", page=1)], "pdf.text")
    assert clean.warnings == []
