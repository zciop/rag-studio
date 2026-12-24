"""문서 구조 보존을 합성 문서로 잰다: 표 칸, 읽는 순서, 좌표, 시간, 메모리.

같은 내용을 (1) fpdf2로 그린 PDF, (2) 직접 쓴 DOCX, (3) 그 DOCX를 LibreOffice가 바꾼 PDF로 만든다. 정답은 만들 때의
내용과 좌표다. 원문은 seed로 만든 가짜 문장이고 외부 호출은 없다. OCR은 쪽을 그림으로 바꿔 로컬 Tesseract로 읽는다.

    python scripts/studio_document_structure.py --out result.json --font /usr/share/fonts/truetype/nanum/NanumGothic.ttf
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import platform
import random
import re
import resource
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from fpdf import FPDF
from fpdf.enums import MethodReturnValue

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
SUBJECTS = ["출장비", "연차 휴가", "보안 점검", "Travel policy", "장비 대여", "Remote work", "교육 지원", "Overtime"]
VERBS = [
    "신청은 전날까지 마쳐야 한다",
    "is approved by the team lead",
    "한도는 분기마다 다시 정한다",
    "requires a receipt",
]


def content(rng: random.Random, number: int) -> dict[str, Any]:
    """문장마다 고유 번호를 넣어 순서를 글자 일치만으로 확인할 수 있게 한다."""
    serial = iter(range(100, 1000))

    def sentence() -> str:
        return f"{rng.choice(SUBJECTS)} {rng.choice(VERBS)} #{number}{next(serial)}."

    regions = rng.sample(["서울", "부산", "Incheon", "대구", "광주"], 3)
    rows = [["지역", "분기", "매출", "비고"]]
    for region in regions:
        for quarter in ("Q1", "Q2"):
            rows.append([region, quarter, f"{rng.randrange(1000, 99999):,}", rng.choice(["확정", "잠정", "estimate"])])
    return {
        "title": f"{rng.choice(SUBJECTS)} 지침 {number}",
        "before": [sentence() for _ in range(2)],
        "table": rows,
        "left": [sentence() for _ in range(4)],
        "right": [sentence() for _ in range(4)],
        "after": [sentence()],
    }


def order_of(doc: dict[str, Any], columns: bool) -> list[str]:
    middle = [*doc["left"], *doc["right"]] if columns else []
    sentences = [*doc["before"], "TABLE", *middle, *doc["after"]]
    return [s if s == "TABLE" else re.findall(r"#\d+", s)[0] for s in sentences]


def fpdf_pdf(doc: dict[str, Any], font: str, by_line: bool = False) -> tuple[bytes, list[list[float]]]:
    pdf = FPDF(unit="pt")
    pdf.add_font("Body", fname=font)
    pdf.add_page()
    pdf.set_font("Body", size=16)
    pdf.cell(0, 24, doc["title"], new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Body", size=10)
    for text in doc["before"]:
        pdf.multi_cell(0, 15, text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(6)
    boxes = []
    for r, row in enumerate(doc["table"]):
        x, y = pdf.get_x(), pdf.get_y()
        for c, cell in enumerate(row):
            # 지역 칸은 두 행을 묶는다. 두 번째 행에는 글도 가로선도 없다.
            joined = c == 0 and r > 0
            if not joined or r % 2:
                height = 40 if joined else 20
                pdf.rect(x + c * 110, y, 110, height)
                boxes.append([x + c * 110, y, x + (c + 1) * 110, y + height])
                pdf.set_xy(x + c * 110, y)
                pdf.cell(110, 20, cell)
        pdf.set_xy(x, y + 20)
    pdf.ln(14)
    top, width = pdf.get_y(), (pdf.epw - 30) / 2
    sides = [
        [
            line
            for text in texts
            for line in pdf.multi_cell(width, 14, text, dry_run=True, output=MethodReturnValue.LINES)
        ]
        for texts in (doc["left"], doc["right"])
    ]
    cells = [(side, n, line) for side, lines in enumerate(sides) for n, line in enumerate(lines)]
    # 많은 편집기가 두 단을 줄 단위로 번갈아 그린다. 그러면 파일 안의 글 순서와 읽는 순서가 다르다.
    for side, n, line in sorted(cells, key=lambda c: (c[1], c[0])) if by_line else cells:
        pdf.set_xy(pdf.l_margin + side * (width + 30), top + n * 14)
        pdf.cell(width, 14, line)
    bottom = top + 14 * max(map(len, sides))
    pdf.set_xy(pdf.l_margin, bottom + 16)
    pdf.multi_cell(0, 15, doc["after"][0])
    return bytes(pdf.output()), boxes


def docx(doc: dict[str, Any]) -> bytes:
    def p(text: str, style: str = "") -> str:
        head = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{head}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"

    line = "".join(
        f'<w:{s} w:val="single" w:sz="4"/>' for s in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    table = f"<w:tbl><w:tblPr><w:tblBorders>{line}</w:tblBorders></w:tblPr><w:tblGrid>"
    table += '<w:gridCol w:w="2200"/>' * 4 + "</w:tblGrid>"
    for r, row in enumerate(doc["table"]):
        table += "<w:tr>"
        for c, cell in enumerate(row):
            joined = c == 0 and r > 0
            merge = ('<w:vMerge w:val="restart"/>' if r % 2 else "<w:vMerge/>") if joined else ""
            text = "" if joined and r % 2 == 0 else cell
            table += f'<w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/>{merge}</w:tcPr>{p(text)}</w:tc>'
        table += "</w:tr>"
    body = p(doc["title"], "1") + "".join(map(p, doc["before"])) + table + "</w:tbl>" + p(doc["after"][0])
    types = "http://schemas.openxmlformats.org/package/2006"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{types}/content-types"><Default Extension="rels" '
        f'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override '
        f'PartName="/word/document.xml" ContentType="{word}.document.main+xml"/><Override '
        f'PartName="/word/styles.xml" ContentType="{word}.styles+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{types}/relationships"><Relationship Id="r1" '
        f'Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": f'<Relationships xmlns="{types}/relationships"><Relationship Id="r1" '
        f'Type="{office}/styles" Target="styles.xml"/></Relationships>',
        "word/styles.xml": f'<w:styles {W}><w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/>'
        '<w:rPr><w:sz w:val="32"/></w:rPr></w:style></w:styles>',
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, xml in parts.items():
            archive.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + xml)
    return buffer.getvalue()


def picture(pdf: bytes) -> bytes:
    import pypdfium2

    image = pypdfium2.PdfDocument(pdf)[0].render(scale=200 / 72).to_pil()
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def squeeze(text: str) -> str:
    return "".join(text.split())


def score(result: Any, doc: dict[str, Any], columns: bool, boxes: list[list[float]] | None) -> dict[str, Any]:
    gold = {(r, c): text for r, row in enumerate(doc["table"], 1) for c, text in enumerate(row, 1)}
    rows = [b for b in result.blocks if b.kind == "table_row" and "cells" in b.meta]
    found = {(b.meta["row"], cell["col"]): squeeze(cell["text"]) for b in rows for cell in b.meta["cells"]}
    flat = squeeze(result.text)
    # 표 자리는 첫 자료 행의 매출 값으로 찾는다. 두 표식의 앞뒤가 맞는 쌍의 비율이 읽는 순서 정확도다.
    marks = order_of(doc, columns)
    places = [flat.find(squeeze(doc["table"][1][2]) if mark == "TABLE" else mark) for mark in marks]
    pairs = [(a, b) for i, a in enumerate(places) for b in places[i + 1 :]]
    title = squeeze(doc["title"])
    out: dict[str, Any] = {
        "cells": [sum(found.get(k) == squeeze(v) for k, v in gold.items()), len(gold)],
        "cell_text": [sum(squeeze(v) in flat for v in gold.values()), len(gold)],
        "order": [sum(0 <= a < b for a, b in pairs), len(pairs)],
        "heading": [
            int(any(b.kind == "heading" and title in squeeze(b.text) for b in result.blocks)),
            1,
        ],
    }
    if boxes is not None:
        have = [cell["bbox"] for b in rows for cell in b.meta["cells"] if cell.get("bbox")]
        out["boxes"] = [sum(any(max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 2 for b in have) for a in boxes)]
        out["boxes"].append(len(boxes))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--font", required=True)
    parser.add_argument("--documents", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261224)
    args = parser.parse_args()
    logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
    from rag_studio.adapters.parsers import parse

    rng = random.Random(args.seed)
    docs = [content(rng, i + 1) for i in range(args.documents)]
    inputs: dict[str, list[tuple[bytes, dict[str, Any], Any]]] = {"fpdf": [], "lines": [], "docx": [], "office": []}
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        for i, doc in enumerate(docs):
            raw, boxes = fpdf_pdf(doc, args.font)
            inputs["fpdf"].append((raw, doc, boxes))
            inputs["lines"].append((fpdf_pdf(doc, args.font, by_line=True)[0], doc, boxes))
            inputs["docx"].append((docx(doc), doc, None))
            (folder / f"{i}.docx").write_bytes(inputs["docx"][-1][0])
        if shutil.which("soffice"):
            command = ["soffice", "--headless", f"-env:UserInstallation=file://{temp}/profile", "--convert-to", "pdf"]
            files = [str(folder / f"{i}.docx") for i in range(len(docs))]
            subprocess.run([*command, "--outdir", temp, *files], check=True, capture_output=True, timeout=300)
            inputs["office"] = [((folder / f"{i}.pdf").read_bytes(), doc, None) for i, doc in enumerate(docs)]
    runs: dict[str, tuple[str, str, dict[str, Any]]] = {
        "PDF(fpdf2) · pypdf": ("fpdf", "pdf", {}),
        "PDF(fpdf2) · 표·좌표 보존": ("fpdf", "pdf", {"pdf_layout": True}),
        "PDF(fpdf2) · Tesseract": ("fpdf", "png", {}),
        "PDF(두 단을 줄 단위로 그림) · pypdf": ("lines", "pdf", {}),
        "PDF(두 단을 줄 단위로 그림) · 표·좌표 보존": ("lines", "pdf", {"pdf_layout": True}),
        "PDF(LibreOffice) · pypdf": ("office", "pdf", {}),
        "PDF(LibreOffice) · 표·좌표 보존": ("office", "pdf", {"pdf_layout": True}),
        "DOCX": ("docx", "docx", {}),
    }
    summary: dict[str, Any] = {}
    failures: list[dict[str, Any]] = []
    for name, (source, kind, options) in runs.items():
        if not inputs[source] or kind == "png" and not shutil.which("tesseract"):
            summary[name] = "BLOCKED"
            continue
        totals: dict[str, list[int]] = {}
        times = []
        for i, (raw, doc, boxes) in enumerate(inputs[source]):
            data = picture(raw) if kind == "png" else raw
            started = time.perf_counter()
            result = parse(kind, data, options)
            times.append((time.perf_counter() - started) * 1000)
            scores = score(result, doc, source in ("fpdf", "lines"), boxes)
            for key, (good, total) in scores.items():
                before = totals.setdefault(key, [0, 0])
                before[0], before[1] = before[0] + good, before[1] + total
            if kind != "png" and any(good != total for good, total in scores.values()):
                failures.append({"run": name, "document": i, **scores})
        times.sort()
        summary[name] = {k: f"{a}/{b}" for k, (a, b) in totals.items()}
        summary[name] |= {"p50_ms": round(times[len(times) // 2], 1), "p95_ms": round(times[int(len(times) * 0.95)], 1)}
    report = {
        "seed": args.seed,
        "documents": args.documents,
        "platform": platform.platform(),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "external_calls": 0,
        "summary": summary,
        "failures": failures,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(
        json.dumps(
            report | {"failures": [f for f in failures if "pypdf" not in f["run"]][:3]}, ensure_ascii=False, indent=1
        )
    )


if __name__ == "__main__":
    main()
