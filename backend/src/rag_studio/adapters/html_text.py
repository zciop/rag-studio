"""웹 페이지에서 본문만 Markdown으로 꺼낸다. 스크립트를 실행하지 않고 메뉴·꼬리말을 뺀다."""

from __future__ import annotations

import codecs
import re
from html.parser import HTMLParser

CODE = {"script", "style", "noscript", "template", "svg", "iframe", "select"}  # 글이 아닌 것
MENU = {"nav", "footer", "button"}
VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr", "col", "area", "base", "embed", "track", "param"}
BLOCK = {"p", "div", "section", "article", "main", "header", "aside", "blockquote", "pre", "figure", "dl", "dt", "dd"}
HEAD = {f"h{i}": i for i in range(1, 7)}
# HTML에서 닫는 태그를 생략할 수 있는 것과, 새로 열리면 앞의 것이 닫힌 것으로 보는 태그
OPTIONAL = {
    "li": {"li"},
    "p": BLOCK | set(HEAD) | {"ul", "ol", "table"},
    "td": {"td", "th", "tr"},
    "th": {"td", "th", "tr"},
    "tr": {"tr"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "option": {"option"},
}


class _Table:
    def __init__(self) -> None:
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None

    def close_row(self) -> None:
        if self.row and any(self.row):
            self.rows.append(self.row)
        self.row = None


class _Reader(HTMLParser):
    def __init__(self, skipped: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self.skipped = skipped
        self.title = ""
        self.blocks: list[str] = []
        self.line: list[str] = []
        self.prefix = ""
        self.skip: list[str] = []  # 건너뛰는 요소와 그 안에 열린 요소들
        self.in_title = False
        self.tables: list[_Table] = []

    def flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.line)).strip()
        self.line = []
        table = self.tables[-1] if self.tables else None
        if table is not None and table.row is not None:
            if text:
                table.row = table.row or [""]
                table.row[-1] = f"{table.row[-1]} {text}".strip()
            return
        if text:
            if len(self.tables) > 1:  # 안쪽 표의 제목 같은 글. 바깥 칸에 잇는다
                self.tables[-2].row = self.tables[-2].row or [""]
                self.tables[-2].row[-1] = f"{self.tables[-2].row[-1]} {text}".strip()
            else:
                self.blocks.append(self.prefix + text)
            self.prefix = ""

    def close_table(self) -> None:
        self.flush()
        table = self.tables[-1]
        table.close_row()
        self.tables.pop()
        if not table.rows:
            return
        if self.tables:  # 표 안의 표는 바깥 칸의 글로 남긴다
            self.line.append(" " + "; ".join(" ".join(c for c in r if c) for r in table.rows) + " ")
            self.flush()
            return
        width = max(len(r) for r in table.rows)
        cells = [[c.replace("|", "\\|") for c in r] + [""] * (width - len(r)) for r in table.rows]
        lines = ["| " + " | ".join(r) + " |" for r in cells]
        self.blocks.append("\n".join([lines[0], "|" + " --- |" * width, *lines[1:]]))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip:
            while self.skip and tag in OPTIONAL.get(self.skip[-1], ()):
                self.skip.pop()
            if self.skip:
                if tag not in VOID:
                    self.skip.append(tag)
                return
        hidden = any(k == "hidden" or (k == "aria-hidden" and v == "true") for k, v in attrs)
        if (tag in self.skipped or hidden) and tag not in VOID:
            if tag in BLOCK or tag in HEAD or tag in ("li", "ul", "ol", "table", "nav", "footer"):
                self.flush()  # 문장 안의 단추나 아이콘은 문장을 나누지 않는다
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
            self.tables.append(_Table())
        elif tag == "tr" and self.tables:
            self.flush()
            self.tables[-1].close_row()
            self.tables[-1].row = []
        elif tag in ("td", "th") and self.tables:
            self.flush()
            table = self.tables[-1]
            table.row = [*(table.row or []), ""]
        elif tag in BLOCK or tag in ("ul", "ol"):
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag in self.skip:
                del self.skip[len(self.skip) - 1 - self.skip[::-1].index(tag) :]
                return
            if not all(t in OPTIONAL for t in self.skip):
                return
            self.skip.clear()  # 닫지 않은 숨김 항목은 바깥 요소가 닫힐 때 함께 끝난다
        if tag == "title":
            self.in_title = False
        elif tag == "tr" and self.tables:
            self.flush()
            self.tables[-1].close_row()
        elif tag == "table" and self.tables:
            self.close_table()
        elif tag in HEAD or tag in BLOCK or tag in ("li", "ul", "ol", "td", "th"):
            self.flush()
            if tag in HEAD or tag in ("li", "ul", "ol"):
                self.prefix = ""

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.line.append(data)

    def finish(self) -> bool:
        """끝까지 읽었는지. 닫지 않은 메뉴가 뒤의 본문까지 삼켰으면 False."""
        self.close()
        whole = not self.skip or all(t in OPTIONAL for t in self.skip)
        while self.tables:
            self.close_table()
        self.flush()
        return whole


NOT_PAGE = {"idna", "punycode", "undefined", "unicode-escape", "raw-unicode-escape", "utf-7", "mbcs", "oem"}


def charset(content_type: str, data: bytes) -> str:
    found = re.search(r"charset=[\"']?([\w-]+)", content_type, re.I)
    if not found:
        found = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:2048], re.I)
    name = found.group(1) if found else "utf-8"
    name = name.decode("ascii", "replace") if isinstance(name, bytes) else name
    try:
        if not codecs.lookup(name)._is_text_encoding or codecs.lookup(name).name in NOT_PAGE:
            return "utf-8"
    except LookupError:
        return "utf-8"
    return "cp949" if name.lower() in ("euc-kr", "ks_c_5601-1987") else name


def to_markdown(content_type: str, data: bytes) -> tuple[str, str]:
    """(제목, 본문). 텍스트와 Markdown은 그대로 쓴다."""
    text = data.decode(charset(content_type, data), errors="replace").replace("\r\n", "\n")
    if "html" not in content_type.lower():
        return "", text.strip() + "\n"
    reader = _Reader(CODE | MENU)
    reader.feed(text)
    if not reader.finish():
        reader = _Reader(CODE)  # 메뉴 태그를 닫지 않은 페이지. 메뉴가 섞이더라도 본문을 잃지 않게 한다
        reader.feed(text)
        reader.finish()
    title = re.sub(r"\s+", " ", reader.title).strip()
    return title, "\n\n".join(reader.blocks) + "\n"
