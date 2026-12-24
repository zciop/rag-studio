"""PDF·DOCX·Excel 문서의 구조(순서·표·좌표·병합)가 파싱 뒤에도 남는지 확인한다."""

import io
import zipfile
from datetime import date

import pytest
from fpdf import FPDF
from openpyxl import Workbook

from rag_studio.adapters.parsers import ParseError, parse

from ..fixtures_gen import LEFT, RIGHT, pdf_encrypted, pdf_scanned, pdf_two_columns

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'


def p(text: str, style: str = "", extra: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r>{extra}</w:p>"


def tc(text: str, props: str = "") -> str:
    return f"<w:tc><w:tcPr>{props}</w:tcPr>{p(text)}</w:tc>"


def docx(body: str, **parts: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", f"<w:document {W} {MC}><w:body>{body}</w:body></w:document>")
        for name, xml in parts.items():
            archive.writestr(f"word/{name}.xml", xml)
    return buffer.getvalue()


def test_docx_table_keeps_rows_columns_and_merged_labels():
    raw = docx(
        p("앞 문단")
        + "<w:tbl><w:tr>"
        + tc("지역")
        + tc("매출", '<w:gridSpan w:val="2"/>')
        + "</w:tr><w:tr>"
        + tc("서울", '<w:vMerge w:val="restart"/>')
        + tc("1월")
        + tc("10")
        + "</w:tr><w:tr>"
        + tc("", "<w:vMerge/>")
        + tc("2월")
        + tc("20")
        + "</w:tr></w:tbl>"
        + p("뒤 문단")
    )
    result = parse("docx", raw)
    assert [b.kind for b in result.blocks] == ["text", "table_row", "table_row", "table_row", "text"]
    header, _, last = [b for b in result.blocks if b.kind == "table_row"]
    assert header.meta["header"] and header.meta["cells"][1]["col_span"] == 2
    # 2월 행만 검색돼도 서울 자료임을 알 수 있고, 원래 칸은 2행에 있었다는 사실도 남는다.
    assert last.text == "서울 | 2월 | 20"
    assert last.meta["cells"][0] == {"row": 3, "col": 1, "col_span": 1, "anchor_row": 2, "text": "서울"}
    assert [c["col"] for c in last.meta["cells"]] == [1, 2, 3]
    assert all(result.text[b.char_start : b.char_end] == b.text for b in result.blocks)


def test_docx_localized_headings_notes_and_tracked_changes():
    raw = docx(
        p("개요", "1")
        + "<w:sdt><w:sdtContent>"
        + p("컨트롤 안 문단", extra='<w:r><w:footnoteReference w:id="2"/></w:r>')
        + "</w:sdtContent></w:sdt>"
        + "<w:p><w:del><w:r><w:t>지운 글</w:t></w:r></w:del><w:ins><w:r><w:t>넣은 글</w:t></w:r></w:ins></w:p>"
        + "<w:p><mc:AlternateContent><mc:Fallback><w:r><w:t>중복</w:t></w:r></mc:Fallback></mc:AlternateContent>"
        + "<w:r><w:t>본문</w:t><w:tab/><w:t>뒤</w:t></w:r></w:p>",
        styles=f'<w:styles {W}><w:style w:styleId="1"><w:name w:val="heading 1"/></w:style></w:styles>',
        footnotes=f'<w:footnotes {W}><w:footnote w:id="1">{p("안 쓰인 각주")}</w:footnote>'
        f'<w:footnote w:id="2">{p("각주 내용")}</w:footnote></w:footnotes>',
    )
    result = parse("docx", raw)
    assert [(b.kind, b.text) for b in result.blocks] == [
        ("heading", "개요"),
        ("text", "컨트롤 안 문단"),
        ("text", "넣은 글"),
        ("text", "본문\t뒤"),
        ("text", "각주 내용"),
    ]
    assert result.blocks[-1].meta == {"note": "footnote", "note_id": "2"}


def test_docx_broken_archive_is_reported():
    with pytest.raises(ParseError, match="손상"):
        parse("docx", b"PK\x03\x04broken")


def ruled_pdf() -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 10, "Before the table there is a sentence.", new_x="LMARGIN", new_y="NEXT")
    with pdf.table(width=120) as table:
        for row in (("Region", "Sales"), ("Seoul", "1,200"), ("Busan", "800")):
            line = table.row()
            for cell in row:
                line.cell(cell)
    pdf.cell(0, 10, "After the table there is another sentence.", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def test_pdf_layout_keeps_table_cells_coordinates_and_order():
    result = parse("pdf", ruled_pdf(), {"pdf_layout": True})
    assert result.parser == "pdf.layout"
    kinds = [b.kind for b in result.blocks]
    assert kinds[1:4] == ["table_row"] * 3 and "Before" in result.blocks[0].text and "After" in result.blocks[-1].text
    seoul = result.blocks[2]
    assert [c["text"] for c in seoul.meta["cells"]] == ["Seoul", "1,200"]
    first, second = (c["bbox"] for c in seoul.meta["cells"])
    assert first[2] <= second[0] + 1 and first[1] == second[1]
    width, height = seoul.meta["page_size"]
    assert all(0 <= b.meta["bbox"][0] < b.meta["bbox"][2] <= width for b in result.blocks)
    assert all(0 <= b.meta["bbox"][1] < b.meta["bbox"][3] <= height for b in result.blocks)
    assert [b.meta["order"] for b in result.blocks] == list(range(1, len(result.blocks) + 1))


def test_pdf_layout_reads_columns_one_after_another():
    result = parse("pdf", pdf_two_columns(), {"pdf_layout": True})
    flat = " ".join(result.text.split())
    assert flat.index(LEFT) < flat.index(RIGHT)


def test_pdf_layout_reports_scans_and_encryption_like_the_default_parser():
    assert parse("pdf", pdf_scanned(), {"pdf_layout": True}).needs_ocr_pages == [1, 2]
    with pytest.raises(ParseError) as error:
        parse("pdf", pdf_encrypted(), {"pdf_layout": True})
    with pytest.raises(ParseError) as default:
        parse("pdf", pdf_encrypted())
    assert error.value.code == default.value.code


def test_excel_search_text_uses_joined_headers_and_merged_labels():
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "실적"
    for row in (
        ["2025년 실적", None, None],
        ["지역", "매출", None],
        [None, "상반기", "하반기"],
        ["서울", 10, 20],
        [None, 30, 40],
    ):
        sheet.append(row)
    for ref in ("A1:C1", "A2:A3", "B2:C2", "A4:A5"):
        sheet.merge_cells(ref)
    sheet.row_dimensions[5].hidden = True
    sheet["D2"] = "기준일"
    sheet.merge_cells("D2:D3")
    sheet["D4"] = date(2025, 6, 30)
    output = io.BytesIO()
    book.save(output)
    result = parse("xlsx", output.getvalue())
    last = result.blocks[-1]
    assert (
        "A4 (지역): 서울" in last.text
        and "B5 (매출 / 상반기): 30" in last.text
        and "C5 (매출 / 하반기): 40" in last.text
    )
    assert last.meta["hidden"] is True
    assert "D4 (기준일): 2025-06-30" in result.text
    assert "XLSX_HIDDEN_ROWS" in {w["code"] for w in result.warnings}
    assert all(result.text[b.char_start : b.char_end] == b.text for b in result.blocks)


def test_pdf_layout_keeps_text_beside_a_partly_drawn_table():
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for x in range(4):
        pdf.set_xy(20 + x * 40, 20)
        pdf.cell(40, 10, f"H{x}", border=1)
    for y in range(2):
        for x in range(2):
            pdf.set_xy(20 + x * 40, 30 + y * 10)
            pdf.cell(40, 10, f"v{y}{x}", border=1)
    pdf.set_xy(105, 35)
    pdf.cell(60, 10, "Important note beside")
    text = parse("pdf", bytes(pdf.output()), {"pdf_layout": True}).text
    assert "Important note beside" in text and text.count("v11") == 1


def test_pdf_layout_failure_is_a_source_error():
    raw = pdf_two_columns().replace(b"/MediaBox", b"/MediaBax")
    assert LEFT[:11] in parse("pdf", raw).text
    with pytest.raises(ParseError) as error:
        parse("pdf", raw, {"pdf_layout": True})
    assert error.value.code == "PDF_LAYOUT_FAILED"
