"""DOCX 파서(표준 라이브러리). 본문 순서, 제목 단계, 표의 행·열·병합, 각주를 보존한다.

- 세로로 병합된 칸은 이어지는 행에도 같은 글을 넣는다. 행 하나만 검색돼도 무엇에 대한 값인지 알 수 있어야 한다.
  meta.cells에는 실제 칸이 어디서 시작했는지(anchor_row)를 남겨 원문과 구분한다.
- 변경 추적에서 지운 글, 숨은 대체 표현(mc:Fallback)은 넣지 않는다.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from typing import Any
from xml.etree import ElementTree as ET

from .parsers import ParsedBlock, ParseError, ParseResult, assemble

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
MAX_XML = 64 * 1024 * 1024
# 글이 아니라 상태를 담는 요소. 안의 글을 읽지 않는다.
_SKIP = {f"{W}del", f"{W}moveFrom", f"{W}instrText", FALLBACK}
_HEADING_NAME = re.compile(r"(?:heading|제목)\s*(\d)|(title|제목)$", re.I)


def _read(archive: zipfile.ZipFile, name: str) -> ET.Element | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML:
        raise ParseError("DOCX_LIMIT", "Word 문서 본문이 처리 한도(64 MB)를 넘었어요")
    return ET.fromstring(archive.read(info))


def _text(el: ET.Element, notes: list[str] | None = None) -> str:
    """문단 안의 글. 탭·줄바꿈을 살리고, 표·글상자 같은 안쪽 문단은 줄을 나눈다."""
    out: list[str] = []

    def walk(node: ET.Element) -> None:
        for child in node:
            if child.tag in _SKIP:
                continue
            if child.tag == f"{W}t":
                out.append(child.text or "")
            elif child.tag == f"{W}tab":
                out.append("\t")
            elif child.tag in (f"{W}br", f"{W}cr"):
                out.append("\n")
            elif child.tag == f"{W}noBreakHyphen":
                out.append("-")
            elif child.tag in (f"{W}footnoteReference", f"{W}endnoteReference"):
                if notes is not None:
                    notes.append(f"{child.tag.removeprefix(W).removesuffix('Reference')}:{child.get(f'{W}id')}")
            elif child.tag in (f"{W}pPr", f"{W}rPr", f"{W}tabs"):
                continue
            else:
                nested = child.tag == f"{W}p"
                if nested and out and not out[-1].endswith("\n"):
                    out.append("\n")
                walk(child)

    walk(el)
    return "".join(out).strip()


def _heading_levels(styles: ET.Element | None) -> dict[str, int]:
    """스타일 ID → 제목 단계. 한글 Word는 제목 스타일의 ID가 숫자라서 이름과 개요 수준으로 찾는다."""
    levels: dict[str, int] = {}
    if styles is None:
        return levels
    for style in styles.iter(f"{W}style"):
        sid = style.get(f"{W}styleId", "")
        name = style.find(f"{W}name")
        outline = style.find(f"{W}pPr/{W}outlineLvl")
        match = _HEADING_NAME.match((name.get(f"{W}val", "") if name is not None else "").strip())
        if match:
            levels[sid] = int(match.group(1) or 1)
        elif outline is not None and (value := outline.get(f"{W}val", "9")).isdigit() and int(value) < 9:
            levels[sid] = int(value) + 1
    return levels


def _content(el: ET.Element, wanted: str) -> Iterator[ET.Element]:
    """바로 아래의 요소. 콘텐츠 컨트롤(sdt)과 추적된 삽입으로 감싼 것은 풀어서 준다."""
    for child in el:
        if child.tag == wanted or wanted == "*" and child.tag in (f"{W}p", f"{W}tbl"):
            yield child
        elif child.tag in (f"{W}sdt", f"{W}sdtContent", f"{W}ins", f"{W}customXml", f"{W}smartTag"):
            yield from _content(child, wanted)


def _number(el: ET.Element | None, default: int = 1) -> int:
    raw = el.get(f"{W}val", "") if el is not None else ""
    return max(1, min(int(raw), 1000)) if raw.isdigit() else default


def _table(tbl: ET.Element, number: int, notes: list[str]) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    open_cells: dict[int, dict[str, Any]] = {}  # 세로 병합이 이어지는 열 → 시작 칸
    for row_no, tr in enumerate(_content(tbl, f"{W}tr"), start=1):
        col = 1
        before = tr.find(f"{W}trPr/{W}gridBefore")
        if before is not None:
            col += _number(before, 0)
        cells: list[dict[str, Any]] = []
        for tc in _content(tr, f"{W}tc"):
            span = _number(tc.find(f"{W}tcPr/{W}gridSpan"))
            merge = tc.find(f"{W}tcPr/{W}vMerge")
            continued = merge is not None and merge.get(f"{W}val") != "restart"
            anchor = open_cells.get(col) if continued else None
            if anchor is not None:
                cell = {**anchor, "row": row_no}
            else:
                text = re.sub(r"\s*\n\s*", " / ", _text(tc, notes))
                cell = {"row": row_no, "col": col, "col_span": span, "anchor_row": row_no, "text": text}
                if merge is not None and not continued:
                    open_cells[col] = cell
                else:
                    open_cells.pop(col, None)
            cells.append(cell)
            col += span
        header = tr.find(f"{W}trPr/{W}tblHeader")
        meta: dict[str, Any] = {"table": number, "row": row_no, "cells": cells}
        if row_no == 1 or header is not None and header.get(f"{W}val", "1") not in ("0", "false"):
            meta["header"] = True
        blocks.append(ParsedBlock(" | ".join(c["text"] for c in cells if c["text"]), kind="table_row", meta=meta))
    return blocks


def parse_docx(data: bytes) -> ParseResult:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = _read(archive, "word/document.xml")
            if root is None:
                raise ParseError("FILE_CORRUPT", "DOCX 파일이 손상됐어요")
            levels = _heading_levels(_read(archive, "word/styles.xml"))
            note_parts = {k: _read(archive, f"word/{k}s.xml") for k in ("footnote", "endnote")}
    except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, NotImplementedError) as e:
        raise ParseError("FILE_CORRUPT", "DOCX 파일이 손상됐어요") from e
    body = root.find(f"{W}body")
    blocks: list[ParsedBlock] = []
    notes: list[str] = []
    tables = 0
    for el in _content(body, "*") if body is not None else ():
        if el.tag == f"{W}p":
            style = el.find(f"{W}pPr/{W}pStyle")
            sval = style.get(f"{W}val", "") if style is not None else ""
            level = levels.get(sval) or (1 if sval.lower().startswith(("heading", "title")) else None)
            blocks.append(
                ParsedBlock(
                    _text(el, notes), kind="heading" if level else "text", meta={"level": level} if level else {}
                )
            )
        else:
            tables += 1
            blocks += _table(el, tables, notes)
    for ref in dict.fromkeys(notes):
        kind, _, number = ref.partition(":")
        part = note_parts[kind]
        for note in part.iter(f"{W}{kind}") if part is not None else ():
            if note.get(f"{W}id") == number:
                blocks.append(ParsedBlock(_text(note), meta={"note": kind, "note_id": number}))
    return assemble(blocks, "docx.xml")
