"""웹 페이지에서 본문만 Markdown으로 꺼낸다. 스크립트를 실행하지 않고 메뉴·꼬리말을 뺀다."""

from __future__ import annotations

import re
from html.parser import HTMLParser

SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "nav", "footer", "form", "button", "select"}
VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr", "col", "area", "base", "embed", "track", "param"}
BLOCK = {"p", "div", "section", "article", "main", "header", "aside", "blockquote", "pre", "figure", "dl", "dt", "dd"}
HEAD = {f"h{i}": i for i in range(1, 7)}


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.blocks: list[str] = []
        self.line: list[str] = []
        self.prefix = ""
        self.skip: list[str] = []
        self.in_title = False
        self.row: list[str] | None = None
        self.rows: list[list[str]] = []

    def flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.line)).strip()
        self.line = []
        if self.row is not None:
            if text and self.row:
                self.row[-1] = f"{self.row[-1]} {text}".strip()
            return
        if text:
            self.blocks.append(self.prefix + text)
        self.prefix = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip:
            if tag not in VOID and tag == self.skip[-1]:
                self.skip.append(tag)
            return
        hidden = any(k == "hidden" or (k == "aria-hidden" and v == "true") for k, v in attrs)
        if (tag in SKIP or hidden) and tag not in VOID:
            self.flush()
            self.skip.append(tag)
        elif tag == "title":
            self.in_title = True
        elif tag == "br":
            self.line.append(" ")
        elif tag in HEAD:
            self.flush()
            self.prefix = "#" * HEAD[tag] + " "
        elif tag == "li":
            self.flush()
            self.prefix = "- "
        elif tag == "table":
            self.flush()
            self.rows = []
        elif tag == "tr":
            self.flush()
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.flush()
            self.row.append("")
        elif tag in BLOCK or tag in ("ul", "ol"):
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == "title":
            self.in_title = False
        elif tag == "tr" and self.row is not None:
            self.flush()
            if any(self.row):
                self.rows.append(self.row)
            self.row = None
        elif tag == "table":
            self.flush()
            if self.rows:
                width = max(len(r) for r in self.rows)
                cells = [[c.replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in self.rows]
                lines = ["| " + " | ".join(r) + " |" for r in cells]
                self.blocks.append("\n".join([lines[0], "|" + " --- |" * width, *lines[1:]]))
            self.rows = []
        elif tag in HEAD or tag in BLOCK or tag in ("li", "ul", "ol", "td", "th"):
            self.flush()

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.line.append(data)


def charset(content_type: str, data: bytes) -> str:
    found = re.search(r"charset=[\"']?([\w-]+)", content_type, re.I)
    if not found:
        found = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:2048], re.I)
    name = found.group(1) if found else "utf-8"
    name = name.decode("ascii", "replace") if isinstance(name, bytes) else name
    try:
        "".encode(name)
    except LookupError:
        return "utf-8"
    return "cp949" if name.lower() in ("euc-kr", "ks_c_5601-1987") else name


def to_markdown(content_type: str, data: bytes) -> tuple[str, str]:
    """(제목, 본문). 텍스트와 Markdown은 그대로 쓴다."""
    text = data.decode(charset(content_type, data), errors="replace").replace("\r\n", "\n")
    if "html" not in content_type.lower():
        return "", text.strip() + "\n"
    reader = _Reader()
    reader.feed(text)
    reader.close()
    reader.flush()
    title = re.sub(r"\s+", " ", reader.title).strip()
    return title, "\n\n".join(reader.blocks) + "\n"
