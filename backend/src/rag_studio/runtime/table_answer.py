"""표 질문 계산(rag_runtime): 질문이 가리키는 칸을 찾아 차이·증감률·합계·평균·비율을 정확히 계산한다.

원칙
- 모델을 쓰지 않는다. 질문의 말과 행·열 이름이 맞는 칸만 쓰고, 맞는 칸을 고를 근거가 약하면 답하지 않는다(None).
- 숫자는 Decimal로 계산하고, 쓴 칸의 주소와 그 칸이 들어 있던 청크를 함께 돌려준다.
- 표는 검색된 청크가 속한 문서에서 행을 모아 다시 만든다. 검색되지 않은 문서의 표는 읽지 않는다.
"""

from __future__ import annotations

import math
import operator
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation, localcontext
from functools import cache, lru_cache
from itertools import zip_longest
from typing import Any

from .cell_evidence import REVIEW_PLACEHOLDER
from .generate import INJECTION, QUESTION_FORM
from .tokenize import get_tokenizer, stem_english

MAX_TABLES = 16
SEARCH_K = 150
RANK_COST = 0.02  # 검색 순위가 한 칸 뒤인 문서의 표가 받는 감점
TITLE_GAIN = 0.03  # 질문에 나온 제목 낱말 하나마다 그 표가 받는 가점
MAX_ROWS = 2000
MIN_SCORE = 0.7
MIN_LOOKUP = 0.95  # 값 하나를 찾는 질문은 문장 고르기도 잘하므로 이름이 거의 같을 때만 맡는다

_ROW = re.compile(r"^시트 (?P<sheet>[^\n]+?) / 행 (?P<row>\d+) \| ", re.M)
_CELL_SPLIT = re.compile(r" \| (?=[A-Z]{1,3}\d+ \()")
_CELL = re.compile(r"(?P<col>[A-Z]{1,3})(?P<row>\d+) \((?P<head>.*?)\): ?(?P<value>.*)", re.S)
_STORED = re.compile(r" \((?:저장된|직접 계산한) 수식 결과\)$")

# ---------------------------------------------------------------- 표


@dataclass(frozen=True)
class Period:
    year: int | None = None
    quarter: int | None = None
    month: int | None = None

    def covers(self, asked: Period) -> bool:
        """이 칸의 기간이 질문의 기간에 맞는지. 질문이 말하지 않은 것은 따지지 않는다."""
        return all(
            want is None or have == want
            for have, want in (
                (self.year, asked.year),
                (self.quarter, asked.quarter),
                (self.month, asked.month if self.month is not None else None),
            )
        )

    @property
    def key(self) -> tuple[int, int, int]:
        return (self.year or 0, self.quarter or 0, self.month or 0)


@dataclass(frozen=True)
class Cell:
    table: int
    row: int
    col: int
    address: str
    text: str
    value: Decimal
    chunk_id: str
    label: str
    head: str
    section: str
    period: Period | None
    row_terms: frozenset[str]
    col_terms: frozenset[str]
    section_terms: frozenset[str]
    series: tuple[Any, ...] = ()
    names: tuple[str, ...] = ()  # 행 이름과 열 머리글을 줄마다 나눈 것


@dataclass
class Table:
    rank: int
    document: str
    sheet: str
    cells: list[Cell] = field(default_factory=list)
    unit: str | None = None
    weight: dict[str, float] = field(default_factory=dict)
    words: frozenset[str] | None = None
    title: frozenset[str] | None = None  # 시트나 표 제목에만 나온 말
    held: set[tuple[int, int]] = field(default_factory=set)  # 사람 검토 보류 칸(행, 열)
    corner: str = ""  # 행 이름 위의 머리글: 'Contractual obligations'


_MONTH_NAMES = (
    "jan january|feb february|mar march|apr april|may|jun june|jul july|aug august|"
    "sep sept september|oct october|nov november|dec december"
)
_MONTHS = {
    m: i
    for i, names in enumerate(
        _MONTH_NAMES.split("|"),
        1,
    )
    for m in names.split()
}
_YEAR = re.compile(
    r"(?<![\d.,])(?:(?:19|20)\d\d\s?/\s?(?P<long>(?:19|20)\d\d)|(?:19"
    r"|20)\d\d\s?[/–-]\s?(?P<short>\d\d)(?!\d)|(?P<year>(?:19|20)\d\d))(?![\d,]*\d)"
)
_FY = re.compile(r"\b(?:fy|f)\s?['’]?(?P<yy>\d\d)\b(?!\d)", re.I)
_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_QUARTER = re.compile(
    r"\b(first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:fiscal\s+)?quarter\b|\bq([1-4])\b|([1-4])\s?분기", re.I
)
_MONTH = re.compile(rf"\b({'|'.join(sorted(_MONTHS, key=len, reverse=True))})\b\.?(?=\s*\d)", re.I)
_KO_MONTH = re.compile(r"(?<!\d)(1[0-2]|[1-9])\s?월")


_PRICE_BASE = re.compile(
    r"\s*(?:년\s*)?(?:constant\s+|real\s+)?(?:u\.?s\.?\s+)?(?:dollars?\b|prices?\b|달러|불변\s?가격|가격\s?기준|물가\s?기준)",
    re.I,
)


def _years(text: str) -> list[tuple[int, int, int]]:
    """(위치, 끝, 연도). 2018/19는 끝나는 해 2019로 읽는다. '2023 dollars'의 2023은 물가 기준이라 기간이 아니다."""
    out = []
    for m in _YEAR.finditer(text):
        if m["year"] and _PRICE_BASE.match(text, m.end()):
            continue
        year = int(m["year"] or m["long"] or m.group()[:2] + m["short"])
        out.append((m.start(), m.end(), year))
    out += [(m.start(), m.end(), 2000 + int(m["yy"])) for m in _FY.finditer(text)]
    return sorted(out)


def _quarters(text: str) -> list[int]:
    return [_QUARTERS[m[1].lower()] if m[1] else int(m[2] or m[3]) for m in _QUARTER.finditer(text)]


def _months(text: str) -> list[int]:
    return [_MONTHS[m[1].lower()] for m in _MONTH.finditer(text)] + [int(m[1]) for m in _KO_MONTH.finditer(text)]


@lru_cache(maxsize=20000)
def _period(text: str) -> Period | None:
    years, quarters, months = _years(text), _quarters(text), _months(text)
    if not years and not quarters:
        return None
    return Period(years[-1][2] if years else None, quarters[0] if quarters else None, months[-1] if months else None)


_NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+")
_NUMBER_ONLY = re.compile(
    r"[-−–+(△▲$€£¥₩\s]*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)[\s%)원]*(?:mn?|bn|million"
    r"|billion|x|times|years?|days|months)?"
)


@lru_cache(maxsize=50000)
def cell_number(text: str) -> Decimal | None:
    """칸 전체가 수일 때만 읽는다. (32)와 △32는 음수다."""
    t = unicodedata.normalize("NFKC", text).replace("−", "-").strip()
    t = re.sub(r"\((\d{1,2}|[a-z])\)$", "", t).strip() if re.search(r"\d\s*\((?:\d{1,2}|[a-z])\)$", t) else t
    if not _NUMBER_ONLY.fullmatch(t):
        return None
    m = _NUM.search(t)
    if m is None:
        return None
    try:
        value = Decimal(m.group().replace(",", ""))
    except InvalidOperation:
        return None
    negative = t.lstrip("$€£¥₩ ").startswith(("-", "(", "△", "▲"))
    return -value if negative else value


_NOTE = re.compile(r"<[^>]+>|\((?:\d{1,2}|[a-z])\)|\((?:see\s+)?notes?\s[^()]*(?:\([^()]*\)[^()]*)?\)", re.I)
_GLUED = re.compile(r"(?<=[a-z])(?=[A-Z][a-z])")  # 줄바꿈이 사라져 붙은 머리글: OperatingLeases
_PLAIN = re.compile(
    r"[(\[]?\s*(?:in|amounts? in|dollars in)\s+(?:u\.?s\.?\s+)?[^()]*?\b(thousands?|millions?|billions?)[^()]*[)\]]?",
    re.I,
)
_UNIT_ONLY = re.compile(
    r"\(.*\)|[$€£¥₩]?\s*['’]?0{0,3}\s*[$€£¥₩]?|[€£$¥₩]\s?(?:m|bn|million|billion|thousands?)|(?:HKD"
    r"|USD|EUR|RMB|KRW|원|천원|백만원|억원)",
    re.I | re.S,
)
_UNIT_KO = re.compile(r"단위\s*[:：]?\s*([^\s)\]]+)")


@lru_cache(maxsize=1)
def _tok():  # type: ignore[no-untyped-def]
    return get_tokenizer("multilingual")


_DROP = QUESTION_FORM | {stem_english(w) for w in QUESTION_FORM}


@lru_cache(maxsize=20000)
def terms(text: str) -> frozenset[str]:
    """기간과 형식 단어를 뺀 내용어."""
    text = _GLUED.sub(" ", _NOTE.sub(" ", text))
    for pattern in (_QUARTER, _YEAR, _FY):
        text = pattern.sub(" ", text)
    text = _MONTH.sub(" ", text)
    return frozenset(t for t in _tok()(text) if t not in _DROP and not re.fullmatch(r"\d{1,2}", t))


Placed = tuple[str, int, str, int, int]  # 주소, 열 번호, 값, 글에서의 시작과 끝


def rows_of(text: str) -> Iterable[tuple[str, int, list[Placed]]]:
    found = list(_ROW.finditer(text))
    for m, after in zip_longest(found, found[1:]):
        cells: list[Placed] = []
        at, end = m.end(), after.start() if after else len(text)
        cuts = [at, *(x.end() for x in _CELL_SPLIT.finditer(text, at, end))]
        stops = [*(x.start() for x in _CELL_SPLIT.finditer(text, at, end)), end]
        if (gap := text.find("\n\n", cuts[-1], end)) >= 0:
            stops[-1] = gap  # 표 뒤에 이어진 본문을 마지막 칸의 값으로 읽지 않는다
        for a, b in zip(cuts, stops, strict=True):
            part = text[a:b].rstrip()
            if c := _CELL.fullmatch(part):
                value = " ".join(_STORED.sub("", c["value"]).split())
                cells.append((c["col"] + c["row"], _column(c["col"]), value, a, a + len(part)))
        yield m["sheet"], int(m["row"]), cells


def _column(letters: str) -> int:
    n = 0
    for c in letters:
        n = n * 26 + ord(c) - 64
    return n


def _document(parts: Sequence[tuple[str, int | None, str]]) -> list[tuple[str, list[tuple[int, int, str]]]]:
    """겹쳐 자른 청크를 원문 위치로 다시 이은 글과, 글의 각 구간이 어느 청크인지. 위치를 모르면 청크마다 따로 읽는다."""
    placed = [(start, cid, text) for cid, start, text in parts if start is not None]
    if len(placed) < len(parts):
        return [(text, [(0, len(text), cid)]) for cid, _, text in parts]
    text, end = "", 0
    spans: list[tuple[int, int, str]] = []
    for start, cid, piece in sorted(placed, key=lambda x: (x[0], x[1])):
        if not text:
            end = start
        if start > end:
            text += "\n" * (start - end)
            end = start
        base = len(text) - (end - start)  # 이 청크가 시작하는 자리
        text += piece[end - start :] if end - start < len(piece) else ""
        spans.append((base, base + len(piece), cid))
        end = max(end, start + len(piece))
    return [(text, spans)]


def _held(chunks: Sequence[tuple[str, Any]]) -> set[tuple[str | None, str]]:
    """사람 검토로 보류된 칸의 (시트, 주소). 글자가 아니라 색인에 적힌 표시를 따른다."""
    return {
        ((c.get("cell_ref") or {}).get("sheet"), str(c.get("address") or (c.get("cell_ref") or {}).get("address")))
        for _, r in chunks
        for c in r.meta.get("cells") or []
        if isinstance(c, dict) and c.get("needs_human_review")
    }


class _Sheets:
    """문서 하나의 표. 질문과 무관하게 정해지므로 한 번 만든 표를 다음 질문에도 쓴다."""

    def __init__(self, grids: dict[str, dict[int, list[tuple[str, int, str, str]]]]) -> None:
        self.grids = grids
        self.built: dict[tuple[int, int, str, str], Table] = {}

    def table(self, index: int, rank: int, doc: str, sheet: str) -> Table:
        key = (index, rank, doc, sheet)
        if (table := self.built.get(key)) is None:
            table = _build(index, rank, doc, sheet, self.grids[sheet])
            if len(self.built) < 256:
                self.built[key] = table
        return table


@lru_cache(maxsize=64)
def _sheets(parts: tuple[tuple[str, int | None, str], ...], held: frozenset[tuple[str | None, str]]) -> _Sheets:
    """청크 글과 보류 표시가 같을 때만 다시 쓴다. 칸을 승인하거나 자료를 바꾸면 새로 만든다."""
    grids: dict[str, dict[int, list[tuple[str, int, str, str]]]] = {}
    for text, spans in _document(parts):
        for sheet, row, cells in rows_of(text):
            known = grids.setdefault(sheet, {})
            if len(known) >= MAX_ROWS or len(cells) <= len(known.get(row, [])):
                continue
            known[row] = []
            for address, col, value, start, end in cells:
                owner = next((cid for a, b, cid in spans if a <= start and end <= b), None)
                # 청크 경계에서 잘린 칸은 인용할 자리가 없다. 보류한 칸과 같이 계산에 쓰지 않는다.
                hidden = owner is None or (sheet, address) in held or (None, address) in held
                known[row].append((address, col, REVIEW_PLACEHOLDER if hidden else value, owner or ""))
    return _Sheets(grids)


def read_tables(chunk_ids: Sequence[str], corpus: Mapping[str, Any]) -> list[Table]:
    """검색된 청크가 속한 문서의 표. 앞 순위 문서부터 MAX_TABLES개까지 읽는다."""
    wanted: dict[str, int] = {}
    for cid in chunk_ids:
        if cid in corpus and (doc := corpus[cid].meta.get("document_id")) is not None:
            wanted.setdefault(str(doc), len(wanted))
    chunks: dict[str, list[tuple[str, Any]]] = {}
    for cid, record in corpus.items():
        doc = str(record.meta.get("document_id"))
        if doc in wanted:
            chunks.setdefault(doc, []).append((cid, record))
    out: list[Table] = []
    for doc, rank in wanted.items():
        if len(out) >= MAX_TABLES:
            break
        mine = chunks.get(doc, [])
        sheets = _sheets(tuple((cid, r.meta.get("char_start"), r.text) for cid, r in mine), frozenset(_held(mine)))
        # 쪽마다 표가 있는 PDF는 한 문서에 표가 많다. 검색된 청크의 표부터 읽는다.
        first = {
            m["sheet"]: i
            for i, cid in reversed(list(enumerate(chunk_ids)))
            if cid in corpus and str(corpus[cid].meta.get("document_id")) == doc
            for m in _ROW.finditer(corpus[cid].text)
        }
        for sheet in sorted(sheets.grids, key=lambda x: first.get(x, len(chunk_ids))):
            if len(out) < MAX_TABLES and (table := sheets.table(len(out), rank, doc, sheet)).cells:
                out.append(table)
    return out


def table_chunks(question: str, evidence: Sequence[str], index: Any, corpus: Mapping[str, Any]) -> list[str]:
    """표를 찾을 청크. 근거로 뽑힌 것을 앞에 두고, 글에 밀린 표는 같은 단어 색인에서 표 청크만 다시 찾는다."""
    near = [c for c in evidence if c in corpus and _ROW.search(corpus[c].text)]
    if index is None:
        return near
    found = [c for c, _ in index.search(question, SEARCH_K) if c in corpus and _ROW.search(corpus[c].text)]
    return list(dict.fromkeys([*near, *found]))


def _is_year_cell(text: str) -> bool:
    return re.fullmatch(r"(?:FY\s?)?(?:19|20)\d\d(?:\s?[(*].*)?", text.strip(), re.I) is not None


def _build(index: int, rank: int, doc: str, sheet: str, grid: dict[int, list[tuple[str, int, str, str]]]) -> Table:
    table = Table(rank, doc, sheet)
    heads: dict[int, list[str]] = {}
    spans: list[dict[int, str]] = []
    section = ""
    open_head = True  # 머리글 행이 이어지는 중인지
    texts: Counter[str] = Counter()
    raw: list[dict[str, Any]] = []
    for row in sorted(grid):
        cells = [c for c in grid[row] if c[2]]
        if not cells or any(INJECTION.search(c[2]) for c in cells):
            continue
        for _, col, value, _ in cells:
            if REVIEW_PLACEHOLDER in value:
                table.held.add((row, col))
            if table.unit is None and (m := _PLAIN.search(value) or _UNIT_KO.search(value)):
                table.unit = m[1]
        # 보류한 칸도 자리는 남긴다. 이 칸을 고른 계산은 _touches_held가 막는다(1은 뜻이 없는 자리표시 값).
        numbers = [
            (c, v)
            for c in cells
            if not _is_year_cell(c[2])
            and (v := Decimal(1) if REVIEW_PLACEHOLDER in c[2] else cell_number(c[2])) is not None
        ]
        words = [c for c in cells if c[1] == min(x[1] for x in cells) and cell_number(c[2]) is None]
        label = words[0] if words and words[0][1] <= 2 else None
        body = [(c, v) for c, v in numbers if label is None or c[1] != label[1]]
        first_year = _is_year_cell(cells[0][2]) and cells[0][1] == 1
        blanks = [c for c in cells if re.fullmatch(r"[$€£¥₩\s]*[—–-]+\s*%?|n/?a|nm", c[2], re.I)]
        if not body and not (blanks and label):
            others = [c for c in cells if c[1] > 1]
            if others and all(_UNIT_ONLY.fullmatch(c[2].strip()) for c in others) and not (open_head and not spans):
                continue  # 단위나 '재작성' 표시만 있는 줄은 열 이름이 아니다
            if others:  # 머리글
                if not open_head:
                    heads, spans, section = {}, [], ""
                if cells[0][1] == 1:
                    table.corner = cells[0][2]
                line: dict[int, str] = {}
                for _, col, value, _ in cells:
                    line[col] = value
                spans.append(line)
                heads = _heads(spans)
                open_head = True
            else:
                section = cells[0][2]
            continue
        open_head = False
        name = label[2] if label else (cells[0][2] if first_year else "")
        if first_year:
            body = [(c, v) for c, v in body if c[1] != 1]
        for (address, col, text, cid), value in body:
            above = [h for h in heads.get(col, []) if h]
            head = " ".join(dict.fromkeys(above))
            raw.append(
                {
                    "row": row,
                    "col": col,
                    "address": address,
                    "text": text,
                    "value": value,
                    "chunk_id": cid,
                    "label": name,
                    "head": head,
                    "section": section,
                    "names": (*name.split(" > "), *above),
                }
            )
        texts.update(terms(name))
    for c in raw:
        by_col, by_row, by_section = _period(c["head"]), _period(c["label"]), _period(c["section"])
        period = by_col
        if by_row is not None and (by_col is None or by_col.year is None):
            period = Period(by_row.year, by_row.quarter or (by_col.quarter if by_col else None), by_row.month)
            if by_row.year is None and by_col is None and by_section is not None:
                period = Period(by_section.year, by_row.quarter, by_row.month)
        elif by_row is not None and by_row.quarter and by_col is not None and by_col.quarter is None:
            period = Period(by_col.year, by_row.quarter, by_row.month or by_col.month)
        elif period is None and by_section is not None:
            period = by_section
        row_terms, col_terms = terms(c["label"]), terms(c["head"])
        # 같은 줄에서 기간만 다른 칸을 한 묶음으로 본다. 기간이 행에 적힌 표는 같은 열이 한 묶음이다.
        dated_row = by_row is not None and (by_col is None or by_col.year is None)
        key = (
            ("열", c["col"], tuple(sorted(row_terms)))
            if dated_row
            else ("행", c["row"], tuple(sorted(col_terms - _OP_WORDS)), "" if by_col else c["col"])
        )
        table.cells.append(
            Cell(
                index,
                c["row"],
                c["col"],
                c["address"],
                c["text"],
                c["value"],
                c["chunk_id"],
                c["label"],
                c["head"],
                c["section"],
                period,
                row_terms,
                col_terms,
                terms(c["section"]),
                key,
                tuple(dict.fromkeys(n for x in c["names"] if (n := _plain(x)))),
            )
        )
    # 한 줄에 기간마다 칸이 하나뿐이면 열 이름이 조금 달라도 같은 줄의 다른 기간이다.
    lines: dict[int, list[int]] = {}
    for i, c in enumerate(table.cells):
        if c.series[0] == "행" and c.period is not None:
            lines.setdefault(c.row, []).append(i)
    for number, same in lines.items():
        if len({table.cells[i].period for i in same}) == len(same):
            for i in same:
                table.cells[i] = replace(table.cells[i], series=("행", number))
    labels = {(c.row, c.row_terms) for c in table.cells}
    seen = Counter(t for _, words in labels for t in words)
    table.weight = {t: 1 + math.log((1 + len(labels)) / (1 + n)) for t, n in seen.items()}
    return table


def _heads(lines: list[dict[int, str]]) -> dict[int, list[str]]:
    """열마다 위에서 아래로 읽은 머리글. 위 줄에서 비어 있는 칸은 왼쪽 묶음 제목이 이어진 것으로 본다."""
    width = max(c for line in lines for c in line)
    out: dict[int, list[str]] = {c: [] for c in range(1, width + 40)}
    for i, line in enumerate(lines):
        below = lines[i + 1 :]
        for col in out:
            text = line.get(col)
            if text is None and below and any(col in x for x in below):
                left = [c for c in line if 1 < c < col]
                # 제목이 하나뿐인 줄은 표 전체의 제목이다.
                text = (
                    line[max(left)] if left else next(iter(line.values())) if len(line) == 1 and 1 not in line else None
                )
            if text:
                out[col].append(text)
    return out


# ---------------------------------------------------------------- 질문


@dataclass(frozen=True)
class Plan:
    op: str  # lookup | difference | percent_change | average | sum | ratio | percent_of | count | which
    parts: tuple[str, ...]  # 찾을 대상. 하나면 기간끼리, 둘 이상이면 대상끼리 계산한다
    periods: tuple[Period, ...]
    ordered: bool = False  # 'from A to B'처럼 순서를 말했는지
    compare: tuple[str, Decimal] | None = None
    scale: str | None = None  # 기준값에 붙은 단위(million, 억 등)
    exact: bool = False  # 이름이 거의 같은 한 행에서만 답한다
    span: int = 0  # 기간을 말하지 않고 'N년 동안'이라고만 했을 때의 N


_CHANGE = r"(?:change|increase|decrease|growth|decline|reduction|variance|drop|rise)"
_PCT_CHANGE = re.compile(
    rf"\b(?:percent(?:age)?|percentual|%)\s+(?:\w+\s+|of (?:the )?)?{_CHANGE}"
    r"|\bgrowth rate|\brate of (?:growth|change|increase|decrease|decline)"
    rf"|\brate of return\b(?!.*\b{_CHANGE})"
    rf"|\b{_CHANGE}\b[^?]*\b(?:in|as a|by what) percent(?:age)?\b|\bby what percent|\broi\b"
    rf"|\bpercent(?:age)? (?:did|was) .*\b"
    rf"(?:increas|decreas|grow|declin)\w*|증감률|증가율|감소율|변동률|성장률|몇\s?(?:%|퍼센트|프로)\S*\s*(?:늘|줄|증가|감소|변)",
    re.I,
)
_DIFF = re.compile(
    rf"\bdifference\b|\b(?:net )?{_CHANGE}\b|\bhow much (?:more|less|higher|lower|did .* (?:increas|decreas|chang))"
    r"|\brange\b|차이|증감|변동|변화|얼마나\s*(?:늘|줄|증가|감소|변)",
    re.I,
)
_AVERAGE = re.compile(r"\b(?:average|mean)\b|평균", re.I)
_RATIO = re.compile(r"\bratio\b|비율", re.I)
_PCT_OF = re.compile(
    r"\bas an? (?:percent(?:age)?|proportion|share|%) (?:of|to)\b|\b(?:what"
    r"|the) (?:\w+ )?(?:percent(?:age)?|portion|proportion|fraction|share)\b[^?]*\b(?:of|to|over)\b"
    r"|\bpercent(?:age)? of\b|비중|차지하는",
    re.I,
)
_SUM = re.compile(
    r"\b(?:sum|total|combined|aggregate|cumulative|altogether)\b|합계|합산|총합|총액|모두 더|합은|합이", re.I
)
_COUNT = re.compile(r"\bhow many (?:years|quarters|periods|months)\b|몇\s?(?:해|년|개 연도|분기)(?:나|가|이)?\s", re.I)
_WHICH = re.compile(r"\b(?:which|what) (?:fiscal )?(?:year|quarter|period)s?\b|어느\s?(?:해|연도|분기)|몇\s?년도", re.I)
_COMPARE = re.compile(
    r"\b(exceed(?:s|ed)?|(?:more|greater|higher|larger) than|above|over|(?:less|lower|smaller"
    r"|fewer) than|below|under)\s+"
    r"\$?\s*([-−]?\$?[\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*\S{0,6}?(?:을|를|보다)?\s*(초과|이상|넘|많|크|미만|이하|적|작)",
    re.I,
)
_SCALE = re.compile(r"\s*(thousand|million|billion|천|만|백만|천만|억|조)", re.I)
_SAME_SCALE = {"thousand": ("thousand", "천"), "million": ("million", "백만"), "billion": ("billion", "십억")}
_SUPER = re.compile(
    r"\b(highest|largest|greatest|most|maximum|lowest|smallest|least"
    r"|minimum(?!\s+(?:\w+\s+){0,2}(?:payments?|rentals?|commitments?|obligations?|pension|funding)\b))\b|(가장\s*(?:높|많|크|큰)|최대"
    r"|최고)|(가장\s*(?:낮|적|작)|최소|최저)",
    re.I,
)
_MORE = re.compile(r"\b(larger|higher|greater|bigger|lower|smaller|less|more)\b(?!\s+than)", re.I)
_SIGN = re.compile(r"\b(negative|positive)\b|(음수|적자|마이너스)|(양수|흑자|플러스)", re.I)
_NOT_NUMERIC = re.compile(
    r"^\s*(?:why|who|when|where|describe|explain|how (?:does|do|is|are|did|has|have|was|were)\b)"
    r"|\b(?:what (?:does|do|factors?|are the (?:components|types|reasons|main|different))|reasons?"
    r"|rationale|purpose|definition|led to|caused?|drove|driven|represent)\b"
    r"|왜|이유|누구|설명|무엇을 뜻|의미",
    re.I,
)
_ENGLISH_OPS = (
    "percentage percent change increase decrease growth decline reduction difference average "
    "mean ratio sum total combined aggregate proportion portion share fraction year years "
    "quarter fiscal ended ending end respectively respective amount value number between "
    "compared comparing versus million millions thousand thousands billion billions dollar "
    "dollars usd based table annual expressed calculated calculate mathematical range rate "
    "company during period exceed greater less higher lower highest lowest negative positive "
    "since net observed considering december january march june september"
)
_OP_WORDS = frozenset(stem_english(w) for w in _ENGLISH_OPS.split()) | frozenset(
    [
        "차이",
        "증감",
        "증감률",
        "증가율",
        "감소율",
        "변동률",
        "성장률",
        "증가",
        "감소",
        "변동",
        "변화",
        "평균",
        "합계",
        "합",
        "총액",
        "비율",
        "비중",
        "얼마",
        "금액",
        "값",
        "대비",
        "연도",
    ]
)


def _asked_periods(question: str) -> tuple[tuple[Period, ...], bool]:
    years = _years(question)
    quarters, months = _quarters(question), _months(question)
    values = list(dict.fromkeys(y for _, _, y in years))
    ordered = bool(re.search(r"\bfrom\b[^?]*?\bto\b|에서|부터", question, re.I)) and len(values) >= 2
    if len(values) == 2 and len(years) >= 2:
        between = question[years[0][1] : years[1][0]]
        listed = re.search(r"\brespective", question, re.I)
        wide = _AVERAGE.search(question) or _SUM.search(question) or listed
        through = re.fullmatch(r"\s*(?:-|–|~|to|through|부터|에서|\s)+\s*", between)
        both = re.fullmatch(r"\s*and\s*", between, re.I) and re.search(
            r"\bbetween\s+(?:\w+\s+){0,2}$", question[: years[0][0]], re.I
        )
        if wide and (through or (both and not listed)):
            step = 1 if values[0] < values[1] else -1
            values = list(range(values[0], values[1] + step, step))
    if len(quarters) > 1 and len(values) <= 1:
        return tuple(Period(values[0] if values else None, q) for q in dict.fromkeys(quarters)), ordered
    quarter = quarters[0] if quarters else None
    if len(set(months)) > 1 and len(values) == 1:
        return tuple(Period(values[0], None, m) for m in dict.fromkeys(months)), ordered
    month = months[0] if len(set(months)) == 1 else None
    if re.search(r"\bfrom\b[^?]*\b(19|20)\d\d\b", question, re.I) and len(values) == 2:
        # 'in 2019 from 2018'은 2018에서 2019로 바뀐 양이다.
        m = re.search(r"\bfrom\b(?:\s+\w+){0,4}?[\s,]+((?:19|20)\d\d)", question, re.I)
        if m and int(m[1]) == values[1] and not re.search(r"\bto\b", question[m.end() :], re.I):
            values, ordered = [values[1], values[0]], True
    return tuple(Period(y, quarter, month) for y in values) or ((Period(None, quarter),) if quarter else ()), ordered


_RELATIVE = re.compile(
    r"\b(?:previous|prior|preceding|before|after|since|until|latest|following|next|last)\b|전년|직전|이전|이후|다음|최근",
    re.I,
)


def asked_years(question: str) -> frozenset[int]:
    """질문이 값을 물은 연도. 두 해를 말하면 그 사이도 넣는다. '2022년 이후'처럼 다른 해가 답일 수 있으면 빈 집합."""
    q = unicodedata.normalize("NFKC", question)
    years = [y for _, _, y in _years(q)]
    if not years or _SPAN.search(q) or _RELATIVE.search(q) or _WHICH.search(q):
        return frozenset()
    return frozenset(range(min(years), max(years) + 1))


_JOIN = r"\s*(?:,\s*|\band\b|(?<=\s)&(?=\s)|와|과|하고|및)\s*"


_SPAN_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_SPAN = re.compile(
    rf"\b(\d{{1,2}}|{'|'.join(_SPAN_WORDS)})[- ]years?(?:[- ]period)?\s+(?:ended|ending|to|through)\b", re.I
)


def _spanned(question: str, periods: tuple[Period, ...]) -> tuple[Period, ...]:
    """'2018년에 끝나는 5년 동안'의 변화는 2013년과 2018년을 견준다."""
    m = _SPAN.search(question)
    if m is None or len(periods) != 1 or periods[0].year is None:
        return periods
    count = _SPAN_WORDS.get(m[1].lower()) or int(m[1])
    return (Period(periods[0].year - count), Period(periods[0].year))


_DUE = re.compile(
    r"\b(?:due|payable|matur\w+|expir\w+)\s+(?:in|during)\s+(?:fiscal\s+)?(?:year\s+)?((?:19|20)\d\d)\b", re.I
)
_YEARS_LONG = re.compile(rf"\b(\d{{1,2}}|{'|'.join(_SPAN_WORDS)})[- ]years?\b", re.I)
_RETURN = re.compile(r"\b(?:total|cumulative|shareholder)\s+(?:\w+\s+){0,2}returns?\b", re.I)
_NAME = re.compile(
    r"^\s*(?:(?:in|for|from|at|on|by)\s+)?(?:which|what)\s+(?!is\b|was\b|are\b|were\b|the\b|did\b|does\b|do\b|has\b|had\b)"
    r"(?P<noun>[a-z-]+(?:\s+[a-z-]+){0,3}?)\s+(?:is|was|are|were|has|have|had|did|does|contribut\w+|account\w+|generat\w+"
    r"|show\w+|report\w+|record\w+)\b|(?:어느|어떤)\s?(?P<ko>[가-힣]+?)(?:의|이|가|에서|은|는|에)\s",
    re.I,
)
_NOT_NAME = re.compile(
    r"\b(?:years?|quarters?|periods?|months?|dates?|percent\w*|amounts?|portion|proportion|rate|ratio|change|value|total|share"
    r"|number|average|increase|decrease)\b|해|연도|분기|기간|달|날",
    re.I,
)
_LISTED_YEARS = re.compile(
    r"\b(?:which|what)\s+(?:fiscal\s+)?(?:years?|periods?)\s+(?:is|are|was|were|has|have)\s+(?P<what>.+?)\s+"
    r"(?:been\s+)?(?:calculated|provided|presented|reported|recorded|disclosed|shown|given|available)\b",
    re.I,
)


def asked_name(question: str) -> str | None:
    """'어느 사업 부문이 가장 큰가'처럼 숫자가 아니라 이름을 묻는 질문이면 그 이름의 종류."""
    m = _NAME.search(unicodedata.normalize("NFKC", question))
    noun = (m["noun"] or m["ko"]) if m else None
    return None if noun is None or _NOT_NAME.search(noun) else noun


def _split(text: str) -> list[str]:
    parts = [p.strip(" ,.?") for p in re.split(_JOIN, text) if p and p.strip(" ,.?")]
    return [p for p in parts if terms(p) - _OP_WORDS]


_KO_THAN = re.compile(r"(?P<a>.+?)(?:은|는)\s+(?P<b>.+?)보다\s+얼마나\s+(?:더\s+)?(?P<way>많|적|크|큰|작|높|낮)")


def understand(question: str) -> list[Plan]:
    """가능한 해석을 앞선 것부터. 어느 것도 표와 맞지 않으면 답하지 않는다."""
    q = unicodedata.normalize("NFKC", question).replace("\\n", " ").strip()
    if _NOT_NUMERIC.search(q):
        return []
    periods, ordered = _asked_periods(q)
    out: list[Plan] = []
    bare = _bare(q)
    if len(periods) > 1 and _PCT_OF.search(q) and (due := _DUE.search(q)):
        periods = (Period(int(due[1])),)  # '2008년 9월 기준 … 2009년에 갚을 몫': 찾을 칸은 갚는 해에 있다
    if (noun := asked_name(q)) and (m := _SUPER.search(q)):
        low = bool(m[3]) or (m[1] or "").lower() in ("lowest", "smallest", "least", "minimum")
        text = re.sub(re.escape(noun), " ", _SUPER.sub(" ", q), count=1, flags=re.I)
        return [Plan("top", (_bare(text), noun), periods, compare=("min" if low else "max", Decimal(0)))]
    if (m := _LISTED_YEARS.search(q)) and not (_COMPARE.search(q) or _SUPER.search(q) or _SIGN.search(q)):
        return [Plan("years", (m["what"],), ())]
    if _WHICH.search(q) or _COUNT.search(q):
        op = "count" if _COUNT.search(q) else "which"
        if m := _COMPARE.search(q):
            word = (m[1] or m[4]).lower()
            up = word.startswith(
                ("exceed", "more", "greater", "higher", "larger", "above", "over", "초과", "이상", "넘", "많", "크")
            )
            sign = (">" if up else "<") + ("=" if word in ("이상", "이하") else "")
            scale = _SCALE.match(q[m.end(2) if m[2] else m.end(3) :])
            number = Decimal(re.sub(r"[$,]", "", m[2] or m[3]).replace("−", "-").rstrip(".") or "0")
            return [
                Plan(
                    op,
                    (_bare(q[: m.start()] + " " + q[m.end() :]),),
                    periods,
                    compare=(sign, number),
                    scale=scale and scale[1].lower(),
                )
            ]
        if m := _SIGN.search(q):
            low = (m[1] or "").lower() == "negative" or bool(m[2])
            return [Plan(op, (bare,), periods, compare=("<" if low else ">", Decimal(0)))]
        if m := _SUPER.search(q):
            low = bool(m[3]) or (m[1] or "").lower() in ("lowest", "smallest", "least", "minimum")
            return [Plan(op, (_bare(_SUPER.sub(" ", q)),), periods, compare=("min" if low else "max", Decimal(0)))]
        if (m := _MORE.search(q)) and op == "which":  # '어느 해가 더 컸나'
            low = m[1].lower() in ("lower", "smaller", "less")
            compare = ("min" if low else "max", Decimal(0))
            return [Plan(op, (_bare(_MORE.sub(" ", q)),), periods, compare=compare, exact=True)]
        return []

    if (m := _SUPER.search(q)) and not (_PCT_CHANGE.search(q) and len(periods) == 2):
        text = _bare(_SUPER.sub(" ", q))
        if _DIFF.search(q) and len(_SUPER.findall(q)) > 1:
            return [Plan("range", (text,), periods)]
        low = bool(m[3]) or (m[1] or "").lower() in ("lowest", "smallest", "least", "minimum")
        return [Plan("extreme", (text,), periods, compare=("min" if low else "max", Decimal(0)))]
    if re.search(r"\brange\b", q, re.I):
        return [Plan("range", (bare,), periods)]
    if m := re.search(
        r"\b(?:how much|how many) (?:more|less|higher|lower|larger|greater|fewer)\b(.+?)\bthan\b(.+)", q, re.I
    ):
        a, b = _bare(m[1]), _bare(m[2])
        if len(periods) <= 1 and terms(a) - _OP_WORDS and terms(b) - _OP_WORDS:
            return [Plan("difference", (a, b), periods)]
    if m := _KO_THAN.search(q):  # '대구의 1분기는 2분기보다 얼마나 많은가'
        a, b = m["a"], m["b"]
        owner = a.rfind("의 ")
        if owner >= 0 and "의 " not in b:
            b = f"{a[: owner + 1]} {b}"
        if m["way"] in ("적", "작", "낮"):
            a, b = b, a
        own = (_asked_periods(a)[0], _asked_periods(b)[0])
        if not (terms(a) and terms(b)) or max(map(len, own)) > 1 or len(own[0]) != len(own[1]):
            return []
        return [Plan("difference", (_bare(a), _bare(b)), own[0] + own[1])]
    if (
        (long := _YEARS_LONG.search(q))
        and not _AVERAGE.search(q)
        and (_RETURN.search(q) or (_DIFF.search(q) and not periods))
    ):
        count = _SPAN_WORDS.get(long[1].lower()) or int(long[1])
        text = _bare(_YEARS_LONG.sub(" ", q))
        op = "difference" if not _RETURN.search(q) and not _PCT_CHANGE.search(q) else "percent_change"
        spanned = _spanned(q, periods)
        if not periods or len(spanned) == 2:
            if not re.search(
                r"\bdifference\b|\bversus\b|\bvs\b", q, re.I
            ):  # 두 항목의 수익률 차이는 한 줄로 답할 수 없다
                return [Plan(op, (text,), spanned, len(spanned) == 2, span=0 if spanned else count)]
            return []
    if _PCT_CHANGE.search(q):
        spanned = _spanned(q, periods)
        out.append(Plan("percent_change", (bare,), spanned, ordered or len(spanned) > len(periods)))
        return out
    if (
        re.search(r"\bratio of\b", q, re.I)
        and len(periods) == 2
        and re.search(r"\d{4}\s+(?:to|over)\s+(?:\w+\s+){0,2}\d{4}", q)
    ):
        return [Plan("ratio", (bare,), periods, True)]  # 같은 항목의 두 기간 비율
    if (part := _of_total(q)) is not None:
        whole = _TOTAL_OF.search(q)
        out.append(Plan("share", (part, whole[1]) if whole else (part,), periods))
    pair = _pair(q)
    if pair and pair[0] in ("ratio", "percent_of"):
        out.append(Plan(pair[0], tuple(_bare(x) for x in pair[1:]), periods))
        if pair[0] == "percent_of":
            out.append(Plan("share", (_bare(pair[1]),), periods))  # 전체가 표 제목에만 있고 합계 행으로 적힌 표
        return out
    average, change = _AVERAGE.search(q), _DIFF.search(q)
    if average and change and average.start() < change.start():
        out.append(Plan("average", (bare,), periods))
    if change:
        two = re.search(rf"\bbetween\b(.+?){_JOIN}(.+)", q, re.I)
        if two and len(periods) <= 1:
            a, b = _bare(two[1]), _bare(two[2])
            if terms(a) - _OP_WORDS and terms(b) - _OP_WORDS:
                out.append(Plan("difference", (a, b), periods))
        out.append(Plan("difference", (bare,), periods, ordered))
        return out
    if _AVERAGE.search(q):
        out.append(Plan("average", (bare,), periods))
        many = _split(_bare(q))
        if len(many) > 1 and len(periods) <= 1:
            out.append(Plan("average", tuple(many), periods))
        out.append(Plan("lookup", (bare,), periods))
        return out
    many = _split(bare)
    if _SUM.search(q) and len(periods) > 1 and "respective" not in q.lower():
        out.append(Plan("sum", (bare,), periods))
    if _SUM.search(q) and len(many) > 1 and len(periods) <= 1:
        out.append(Plan("sum", tuple(many), periods))
    out.append(Plan("lookup", (bare,), periods))
    return out


_LEAD = re.compile(
    r"^\s*(?:(?:as (?:of|at)|in|for|during|considering|at)\s[^,?]*?,\s*)?(?:what|how|which)\s*(?:much"
    r"|many)?\s*(?:is|was|were|are|did|do|does|has|have)?\s*(?:the|there)?\s*",
    re.I,
)
_TAIL = re.compile(
    r"\b(?:for|in|during|as of|as at|at|of)\s+(?:the\s+)?(?:fiscal\s+)?(?:years?|quarters?"
    r"|periods?)?\s*(?:ended|ending)?\s*$",
    re.I,
)


def _bare(text: str) -> str:
    """질문에서 기간과 묻는 말을 뺀, 행·열 이름을 찾을 말."""
    return re.sub(r"\s+", " ", _LEAD.sub("", text)).strip(" ,.?")


_TOTAL_OF = re.compile(
    r"\btotals?\s+(.+?)(?=\s+(?:is|are|was|were|that|which|due|relat\w+|for|in|from|consist\w*|came|comes)\b|[?,]|$)",
    re.I,
)


def _of_total(q: str) -> str | None:
    """'10월에 산 주식은 전체의 몇 %'처럼 합계 행에 견주는 질문이면, 찾을 말."""
    if not _PCT_OF.search(q) and not re.search(r"\bpercent(?:age)?\b|%", q, re.I):
        return None
    return _bare(re.sub(r"\b(?:the )?totals?\b", " ", q, flags=re.I)) if re.search(r"\btotal\b", q, re.I) else None


def _pair(q: str) -> tuple[str, str, str] | None:
    """(종류, 분자, 분모)."""
    for pattern, op, flip in (
        (r"(?P<a>.+?)\s+as an? (?:percent(?:age)?|proportion|share|%) (?:of|to)\s+(?P<b>.+)", "percent_of", False),
        (r"\bratio of\s+(?P<a>.+?)\s+(?:to|over|and)\s+(?P<b>.+)", "ratio", False),
        (
            r"\b(?:percent(?:age)?|portion|proportion|fraction|share)\s+of\s+(?:the\s+)?"
            r"(?P<a>.+?)\s+(?:\w+\s+)?located in\s+(?P<b>.+)",
            "percent_of",
            True,
        ),
        (
            r"\b(?:percent(?:age)?|portion|proportion|fraction"
            r"|share)\s+of\s+(?:the\s+)?(?P<a>.+?)\s+(?:that (?:is|are|was|were) )?(?:is|are|was|were"
            r"|(?:is |are |was |were )?relate[sd]? to|came from|comes from|consist\w* of|represent\w*"
            r"|due to|associated with)\s+(?:(?:made up|comprised|composed) (?:of|by)\s+|due to\s+|attributable to\s+"
            r"|located in\s+|from\s+)?(?P<b>.+)",
            "percent_of",
            True,
        ),
        (r"(?P<a>[\w' ]+?)[- ]to[- ](?P<b>[\w' ]+?) ratio\b", "ratio", False),
        (
            r"\b(?:percent(?:age)?|portion|proportion|fraction|share)\s+of\s+(?P<a>.+?)\s+(?:over|to"
            r"|out of|against)\s+(?P<b>.+)",
            "percent_of",
            False,
        ),
        (
            r"(?P<b>.+?)(?:에서|중에서|중|대비)\s*(?P<a>.+?)(?:이|가|의)?\s*(?:차지하는\s*)?(?:비중|비율)",
            "percent_of",
            False,
        ),
        (
            r"\b(?:what|the)\s+(?:is |was "
            r"|were )?(?:the )?(?:percent(?:age)?)\s+(?P<a>.+?)\s+of\s+(?:the\s+)?(?P<b>.+)",
            "percent_of",
            False,
        ),
    ):
        if m := re.search(pattern, q, re.I):
            a, b = m["a"], m["b"]
            if terms(a) - _OP_WORDS and (terms(b) - _OP_WORDS or "total" in b.lower()):
                return (op, b, a) if flip else (op, a, b)
    return None


# ---------------------------------------------------------------- 맞추기


def title_words(table: Table) -> frozenset[str]:
    """표 제목에만 있고 행·열 이름에는 없는 말. 어느 표인지를 말할 뿐 어느 칸인지는 말하지 않는다."""
    if table.title is None:
        table.title = terms(table.sheet) - table_words(table)
    return table.title


def _score(asked: frozenset[str], cell: Cell, table: Table) -> float:
    """질문의 말을 칸의 이름이 얼마나 담고(재현), 칸의 행 이름을 질문이 얼마나 말했는지(정밀)."""
    asked = asked - title_words(table)
    if not asked:
        return 0.0
    have = cell.row_terms | cell.col_terms | cell.section_terms
    known = table.weight

    def w(t: str) -> float:
        return known.get(t, 1.0)

    told = sum(w(t) for t in asked if t in have)
    if not told:
        return 0.0
    every = sum(w(t) if t in table_words(table) else 0.6 for t in asked)
    recall = told / every
    row = sum(w(t) for t in cell.row_terms)
    precision = (
        sum(w(t) for t in cell.row_terms if t in asked) / row if row else (0.75 if cell.col_terms & asked else 0.0)
    )
    col = len(cell.col_terms - asked - _OP_WORDS)
    return 0.5 * recall + 0.5 * precision - 0.03 * min(col, 3)


def table_words(table: Table) -> frozenset[str]:
    """표의 행·열·구역 이름에 나온 모든 내용어."""
    if table.words is None:
        table.words = frozenset().union(*(c.row_terms | c.col_terms | c.section_terms for c in table.cells))
    return table.words


def _wanted(text: str, table: Table) -> frozenset[str]:
    """찾을 말. 묻는 방식의 말(합계·변화 등)은 표의 이름에 그 말이 실제로 있을 때만 남긴다."""
    words = terms(text)
    core = words - _OP_WORDS
    labels = table_words(table)
    return core | {t for t in words & _OP_WORDS if t in labels and t in _LABEL_OPS} or core


_LABEL_WORDS = "total net average change increase decrease rate share annual end ending value amount number"
_LABEL_OPS = frozenset(stem_english(w) for w in _LABEL_WORDS.split()) | {"합계", "평균", "금액"}


@dataclass
class Found:
    score: float
    cells: list[Cell]


def _fits(cell: Cell, asked: Period, dated: bool) -> bool:
    if cell.period is None:
        return not dated
    return cell.period.covers(asked)


def _only(cells: Sequence[Cell], asked: Period) -> Cell | None:
    """그 기간의 칸 하나. 연도만 물었는데 분기나 월 칸이 여럿이면 어느 것인지 알 수 없으므로 고르지 않는다."""
    fits = [c for c in cells if c.period and c.period.covers(asked)]
    if len(fits) < 2:
        return fits[0] if fits else None
    whole = [c for c in fits if c.period and c.period.quarter == asked.quarter and c.period.month == asked.month]
    if whole:
        return whole[0]
    return fits[0] if len({c.period for c in fits}) == 1 else None


def _series(table: Table, text: str, periods: Sequence[Period]) -> Found | None:
    """기간마다 한 칸씩, 이름이 같은 한 줄에서 고른다."""
    asked = _wanted(text, table)
    groups: dict[tuple[Any, ...], list[Cell]] = {}
    for c in table.cells:
        if c.period is not None:
            groups.setdefault(c.series, []).append(c)
    best: Found | None = None
    for cells in groups.values():
        score = _score(asked, cells[0], table)
        if not score or (best is not None and score <= best.score + 1e-9):
            continue
        picked = [_only(cells, p) for p in periods]
        if all(picked) and len({c.address for c in picked if c}) == len(picked):
            best = Found(score, [c for c in picked if c])
    return best


_JOSA = r"(?:의|은|는|이|가|을|를|에서|에|과|와|도|만|보다|부터|까지|로)(?![^\W\d_a-z])"
_PARTICLE = rf"(?=$|[^\w]|{_JOSA})"


def _plain(text: str) -> str:
    """이름 견주기용: 괄호 주석과 단위를 뺀 소문자 한 줄 글."""
    return " ".join(re.sub(r"[(\[][^()\[\]]*[)\]]", " ", unicodedata.normalize("NFKC", text)).casefold().split())


def _literal(table: Table, text: str, period: Period | None) -> Found | None:
    """행 이름과 열 머리글이 모두 질문에 글자 그대로 있는 칸. 그런 칸이 하나뿐일 때만 고른다.

    한 글자 이름(남·여), 숫자가 든 이름(101, 2창고, A동)처럼 낱말로 나누면 사라지는 이름을 맡는다.
    그 칸의 이름이 설명하지 못하는 말이 질문에 남거나 물은 기간이 아니면 고르지 않는다."""
    said = _plain(text)

    def place(name: str) -> str:
        return rf"(?<!\w){re.escape(name)}{_PARTICLE}"

    @cache
    def there(name: str) -> bool:
        return re.search(place(name), said) is not None

    hits = [c for c in table.cells if len(c.names) > 1 and all(there(n) for n in c.names)]
    if len(hits) != 1:
        return None
    cell = hits[0]
    if period is not None and cell.period is not None and not cell.period.covers(period):
        return None
    # 이름과 조사를 지운 뒤 남은 말만 본다. 낱말로 나눈 결과는 앞뒤 글에 따라 달라 이름끼리 견줄 수 없다.
    rest = said
    for name in sorted(cell.names, key=len, reverse=True):
        rest = re.sub(rf"{place(name)}(?:{_JOSA})?", " ", rest)
    known = cell.row_terms | cell.col_terms | cell.section_terms | terms(table.sheet)
    return None if _wanted(rest, table) - _OP_WORDS - known else Found(1.0, hits)


def _single(table: Table, text: str, period: Period | None, near: Cell | None = None) -> Found | None:
    if (exact := _literal(table, text, period)) is not None:
        return exact
    asked = _wanted(text, table)
    dated = any(c.period is not None and c.period.year is not None for c in table.cells)
    best: Found | None = None
    latest: tuple[int, int, int] = (0, 0, 0)
    tied: set[str] = set()  # 가장 높은 점수를 똑같이 받은 칸의 값
    for c in table.cells:
        if period is not None and not _fits(c, period, dated):
            continue
        score = _score(asked, c, table)
        if near is not None:  # 견주는 두 칸은 같은 열이나 같은 행에 있는 것이 자연스럽다
            score += 0.06 * (c.col == near.col) + 0.04 * (c.row == near.row)
        if not score:
            continue
        key = c.period.key if c.period else (0, 0, 0)
        if period is None and _TOTAL.search(c.head):
            key = (9999, 0, 0)  # 기간을 말하지 않았고 기간별 열과 합계 열이 함께 있으면 합계를 묻는 것이다
        if (
            best is None
            or score > best.score + 1e-9
            or (period is None and abs(score - best.score) < 1e-9 and key > latest)
        ):
            best, latest, tied = Found(score, [c]), key, {c.text}
        elif abs(score - best.score) < 1e-9 and key == latest:
            tied.add(c.text)
    if len(tied) > 1:
        return None  # 질문만으로는 어느 칸인지 가릴 수 없다. 앞에 있는 칸을 찍지 않는다
    if best is not None and period is not None:
        line = [c for c in table.cells if c.series == best.cells[0].series]
        if _only(line, period) is None and best.cells[0].period is not None:
            return None
    return best


def _recent(table: Table, text: str, one: Period | None, count: int = 2) -> Found | None:
    """기간을 하나만 말했거나 말하지 않은 변화 질문: 그 기간과 바로 앞 기간."""
    asked = _wanted(text, table)
    groups: dict[tuple[Any, ...], list[Cell]] = {}
    for c in table.cells:
        if c.period is not None and c.period.year is not None:
            groups.setdefault(c.series, []).append(c)
    best: Found | None = None
    for cells in groups.values():
        line = sorted({c.period.key: c for c in reversed(cells) if c.period}.items())
        if one is not None:
            at = _only([c for _, c in line], one)
            last = next((i for i, (_, c) in enumerate(line) if c is at), None)
        else:
            last = len(line) - 1
        size = count or len(line)
        if last is None or last < size - 1 or size < 2:
            continue
        score = _score(asked, cells[0], table)
        if score and (best is None or score > best.score + 1e-9):
            best = Found(score, [c for _, c in line[last - size + 1 : last + 1]])
    return best


# ---------------------------------------------------------------- 계산


@dataclass
class Answer:
    text: str
    op: str
    formula: str
    cells: list[Cell]
    score: float
    unit: str | None
    others: list[str] = field(default_factory=list)  # 같은 정도로 맞는 표가 있는 다른 문서


def _show(v: Decimal, places: int = 2) -> str:
    with localcontext() as ctx:
        ctx.prec = 40
        if v == v.to_integral_value():
            return f"{int(v):,}"
        while places < 6 and abs(v) < Decimal(10) ** (1 - places):
            places += 1
        return f"{v.quantize(Decimal(1).scaleb(-places)):,}".rstrip("0").rstrip(".")


_NO_MONEY = re.compile(
    r"%|percent|\brate\b|ratio|per share|shares?\b|employees|headcount|비율|비중|률|주당|주식|인원|명\b", re.I
)


def _places(cells: Sequence[Cell]) -> int:
    """차이는 표에 적힌 소수 자리까지 보인다. 3.868 - 1.555를 2.31로 줄이지 않는다."""
    return max(2, *(-int(c.value.as_tuple().exponent) for c in cells))


def _unit(table: Table, cells: Sequence[Cell]) -> str | None:
    """표에 적힌 단위. 비율, 주당 금액, 인원처럼 그 단위가 아닐 수 있는 칸에는 붙이지 않는다."""
    odd = any("%" in c.text or _NO_MONEY.search(f"{c.label} {c.head} {c.section}") for c in cells)
    return None if odd else table.unit


def _calc(plan: Plan, table: Table) -> Answer | None:
    found, periods = None, plan.periods
    with localcontext() as ctx:
        ctx.prec = 40
        if plan.op in ("percent_change", "difference") and len(plan.parts) == 1:
            if plan.span:
                found = _recent(table, plan.parts[0], None, 0)
                if found is None or len(found.cells) not in (plan.span, plan.span + 1):
                    return None
                found = Found(found.score, [found.cells[0], found.cells[-1]])
            elif len(periods) >= 2:
                found = _series(table, plan.parts[0], periods[:2])
            else:
                if plan.op == "difference" and (own := _named_change(plan, table)) is not None:
                    return own
                found = _recent(table, plan.parts[0], periods[0] if periods else None)
            if found is None:
                return None
            old, new = found.cells
            if not plan.ordered and len(periods) >= 2 and old.period and new.period and old.period.key > new.period.key:
                old, new = new, old
            change = new.value - old.value
            formula = f"{new.address}({_show(new.value)}) - {old.address}({_show(old.value)})"
            if plan.op == "difference":
                return Answer(
                    _show(change, _places([new, old])),
                    plan.op,
                    formula,
                    [new, old],
                    found.score,
                    _unit(table, found.cells),
                )
            if old.value == 0:
                return None
            text = _show(change / abs(old.value) * 100) + "%"
            return Answer(text, plan.op, f"({formula}) ÷ |{old.address}| × 100", [new, old], found.score, None)
        if plan.op == "ratio" and len(plan.parts) == 1:
            found = _series(table, plan.parts[0], periods[:2])
            if found is None or found.cells[1].value == 0:
                return None
            a, b = found.cells
            formula = f"{a.address}({_show(a.value)}) ÷ {b.address}({_show(b.value)})"
            return Answer(_show(a.value / b.value, 4), plan.op, formula, [a, b], found.score, None)
        if plan.op in ("share", "percent_of"):
            table = _without_rates(table)
        if plan.op == "share":
            return _share(plan, table)
        if plan.op in ("average", "sum") and len(plan.parts) == 1:
            if len(periods) >= 2:
                found = _series(table, plan.parts[0], periods)
            elif plan.op == "average":
                found = _recent(table, plan.parts[0], None, 0) if not periods else None
            if found is None or (_DIFF.search(plan.parts[0]) and not _DIFF.search(found.cells[0].label)):
                return None  # 변화의 평균을 물었는데 값의 평균을 답하지 않는다
            return _fold(plan.op, found, table)
        if plan.op == "top":
            return _top(plan, table)
        if plan.op == "years":
            return _listed_years(plan, table)
        if plan.op in ("average", "sum", "difference", "ratio", "percent_of"):
            period = periods[0] if periods else None
            first = _single(table, plan.parts[0], period)
            if first is None:
                return None
            cells, scores = [first.cells[0]], [first.score]
            for i, part in enumerate(plan.parts[1:], 1):
                asked = periods[i] if len(periods) == len(plan.parts) else period
                nxt = _single(table, part, asked, near=cells[0])
                if nxt is None:
                    return None
                cells.append(nxt.cells[0])
                scores.append(nxt.score)
            if len({c.address for c in cells}) < len(cells):
                return None
            found = Found(min(scores), cells)
            if plan.op in ("average", "sum"):
                return _fold(plan.op, found, table)
            a, b = cells[:2]
            if plan.op == "difference":
                formula = f"{a.address}({_show(a.value)}) - {b.address}({_show(b.value)})"
                return Answer(
                    _show(a.value - b.value, _places([a, b])),
                    plan.op,
                    formula,
                    cells[:2],
                    found.score,
                    _unit(table, found.cells),
                )
            if plan.op == "percent_of" and abs(a.value) > abs(b.value) and re.match(r"total\b", plan.parts[1], re.I):
                return None  # 전체보다 큰 몫은 없다. 전체가 아닌 행을 고른 것이다
            if b.value == 0 or (plan.op == "percent_of" and _RATE.search(b.label)):
                return None  # 이미 비율인 행으로 나누지 않는다
            formula = f"{a.address}({_show(a.value)}) ÷ {b.address}({_show(b.value)})"
            if plan.op == "ratio":
                return Answer(_show(a.value / b.value, 4), plan.op, formula, cells[:2], found.score, None)
            return Answer(
                _show(a.value / b.value * 100) + "%", plan.op, formula + " × 100", cells[:2], found.score, None
            )
        if plan.op == "lookup":
            if len(periods) > 1:
                found = _series(table, plan.parts[0], periods)
            else:
                found = _single(table, plan.parts[0], periods[0] if periods else None)
            if found is None:
                return None
            text = ", ".join(c.text for c in found.cells)
            return Answer(
                text,
                plan.op,
                " · ".join(c.address for c in found.cells),
                found.cells,
                found.score,
                _unit(table, found.cells),
            )
        if plan.op in ("extreme", "range"):
            found = (
                _series(table, plan.parts[0], periods) if len(periods) > 1 else _recent(table, plan.parts[0], None, 0)
            )
            if found is None:
                return None
            high, low = max(found.cells, key=lambda c: c.value), min(found.cells, key=lambda c: c.value)
            if plan.op == "range":
                formula = f"{high.address}({_show(high.value)}) - {low.address}({_show(low.value)})"
                return Answer(
                    _show(high.value - low.value), plan.op, formula, [high, low], found.score, _unit(table, found.cells)
                )
            best = low if plan.compare and plan.compare[0] == "min" else high
            formula = f"{', '.join(c.address for c in found.cells)} 가운데 {best.address}"
            return Answer(best.text, plan.op, formula, found.cells, found.score, _unit(table, found.cells))
        if plan.op in ("count", "which") and plan.compare:
            return _over_years(plan, table)
    return None


_TOTAL = re.compile(r"^\s*(?:grand )?total\b|합계|총계", re.I)
_RATE = re.compile(r"%|\bpercent|\brate\b|비율|비중", re.I)


def _without_rates(table: Table) -> Table:
    """금액 열과 '매출 대비 %' 열이 나란한 표에서는 금액으로 몫을 구한다. 비율 칸끼리 나누지 않는다."""
    money = [c for c in table.cells if "%" not in c.text and not _RATE.search(c.head)]
    return replace(table, cells=money, words=None, title=None) if money and len(money) < len(table.cells) else table


def _share(plan: Plan, table: Table) -> Answer | None:
    """찾은 칸을 같은 열의 합계 행으로 나눈다. 합계 행이 하나로 정해지지 않으면 답하지 않는다."""
    first = _single(table, plan.parts[0], plan.periods[0] if plan.periods else None)
    if first is None or _TOTAL.search(first.cells[0].label):
        return None
    a = first.cells[0]
    if len(plan.parts) > 1 and a.row_terms - _OP_WORDS and a.row_terms - _OP_WORDS <= terms(plan.parts[1]):
        # '2015년 계획 전체에서 시설 폐쇄 비용의 몫'은 같은 행의 합계 열에 견준다.
        across = [c for c in table.cells if c.row == a.row and c.col != a.col and _TOTAL.search(c.head)]
        if len(across) == 1 and across[0].value and abs(a.value) <= abs(across[0].value):
            b = across[0]
            formula = f"{a.address}({_show(a.value)}) ÷ {b.address}({_show(b.value)}) × 100"
            return Answer(_show(a.value / b.value * 100) + "%", "percent_of", formula, [a, b], first.score, None)
    below = [c for c in table.cells if c.col == a.col and c.row > a.row and _TOTAL.search(c.label)]
    if not below or below[0].value == 0 or abs(a.value) > abs(below[0].value) or _RATE.search(a.label + a.head):
        return None
    b = below[0]
    formula = f"{a.address}({_show(a.value)}) ÷ {b.address}({_show(b.value)}) × 100"
    return Answer(_show(a.value / b.value * 100) + "%", "percent_of", formula, [a, b], first.score, None)


def _named_change(plan: Plan, table: Table) -> Answer | None:
    """'현금의 순감소'처럼 변화가 행 이름인 값은 표에 적힌 그대로가 답이다. 두 해를 다시 빼지 않는다."""
    if not plan.periods:
        return None
    found = _single(table, plan.parts[0], plan.periods[0])
    if found is None or found.score < MIN_LOOKUP or not _DIFF.search(found.cells[0].label):
        return None
    cell = found.cells[0]
    return Answer(cell.text, "lookup", cell.address, [cell], found.score, _unit(table, [cell]))


def _top(plan: Plan, table: Table) -> Answer | None:
    """값이 가장 큰(작은) 칸의 이름. 한 행에서 열 이름을 고르거나, 한 열에서 행 이름을 고른다."""
    text, noun = plan.parts
    asked, kind = _wanted(text, table), terms(noun) - _OP_WORDS
    period = plan.periods[0] if plan.periods else None
    dated = any(c.period is not None and c.period.year is not None for c in table.cells)
    best: tuple[float, list[Cell], bool] | None = None
    rivals: list[list[Cell]] = []  # 같은 정도로 맞는 열
    lines: dict[tuple[bool, int, str], list[Cell]] = {}
    for c in table.cells:
        if (period is not None and not _fits(c, period, dated)) or _TOTAL.search(c.label):
            continue
        if not _TOTAL.search(c.head):
            lines.setdefault((True, c.row, ""), []).append(c)
        lines.setdefault((False, c.col, c.section), []).append(c)
    for (across, _, _), cells in lines.items():
        names = [terms(c.head if across else c.label) for c in cells]
        if len(cells) < 2 or not all(names) or len(set(names)) < len(names):
            continue
        shared = frozenset.intersection(*names)
        if across:
            score = _score(asked, replace(cells[0], col_terms=shared), table)
        else:  # 행 이름은 고를 후보다. 물은 말은 열·구역·표 제목이 모두 설명해야 한다
            told = cells[0].col_terms | cells[0].section_terms | terms(table.sheet) | terms(table.corner)
            left = asked - _OP_WORDS - told
            score = 0.9 if not left and (asked & told or kind & told) else 0.0
            if score and best is not None and not best[2] and score == best[0]:
                rivals.append(cells)
        if score and (best is None or score > best[0] + 1e-9):
            best, rivals = (score, cells, across), [cells]
    if best is None or not plan.compare:
        return None
    score, cells, across = best
    if not across and len(rivals) > 1:
        whole = [line for line in rivals if _TOTAL.search(line[0].head)]
        if len(whole) != 1:
            return None  # 어느 열로 견줄지 질문이 말하지 않았다
        cells = whole[0]
    edge = (max if plan.compare[0] == "max" else min)(c.value for c in cells)
    hit = [c for c in cells if c.value == edge]
    if len(hit) != 1:
        return None
    name = hit[0].head if across else hit[0].label
    rule = "가장 큰 값" if plan.compare[0] == "max" else "가장 작은 값"
    formula = f"{', '.join(c.address for c in cells)} 가운데 {rule} {hit[0].address}({hit[0].text})"
    return Answer(name, "top", formula, [hit[0], *(c for c in cells if c is not hit[0])], score, None)


def _listed_years(plan: Plan, table: Table) -> Answer | None:
    """그 항목의 값이 적힌 기간 모두."""
    asked = _wanted(plan.parts[0], table)
    groups: dict[tuple[Any, ...], list[Cell]] = {}
    for c in table.cells:
        if c.period is not None and c.period.year is not None:
            groups.setdefault(c.series, []).append(c)
    scored = [(_score(asked, cells[0], table), -i, cells) for i, cells in enumerate(groups.values())]
    if not scored:
        return None
    score, _, cells = max(scored, key=lambda x: x[:2])
    if score < MIN_LOOKUP:
        return None
    names = dict.fromkeys(_name(c.period) for c in cells if c.period)
    return Answer(", ".join(names), "years", ", ".join(c.address for c in cells), cells, score, None)


def _fold(op: str, found: Found, table: Table) -> Answer:
    total = sum((c.value for c in found.cells), Decimal(0))
    formula = " + ".join(f"{c.address}({_show(c.value)})" for c in found.cells)
    if op == "average":
        return Answer(
            _show(total / len(found.cells)),
            op,
            f"({formula}) ÷ {len(found.cells)}",
            found.cells,
            found.score,
            _unit(table, found.cells),
        )
    return Answer(_show(total), op, formula, found.cells, found.score, _unit(table, found.cells))


def _over_years(plan: Plan, table: Table) -> Answer | None:
    asked = _wanted(plan.parts[0], table)
    groups: dict[tuple[Any, ...], list[Cell]] = {}
    for c in table.cells:
        if c.period is not None:
            groups.setdefault(c.series, []).append(c)
    lines = [(_score(asked, cells[0], table), -i, cells) for i, cells in enumerate(groups.values()) if len(cells) > 1]
    if not lines or not plan.compare:
        return None
    score, _, cells = max(lines, key=lambda x: x[:2])
    if plan.exact and (score < MIN_LOOKUP or cells[0].series[0] != "행"):
        return None
    if len({c.period.year for c in cells if c.period}) < len(cells) and not any(p.quarter for p in plan.periods):
        return None  # 분기나 월 칸이 섞인 줄에서는 해를 셀 수 없다
    sign, limit = plan.compare
    if sign in ("max", "min"):
        edge = (max if sign == "max" else min)(c.value for c in cells)
        hit = [c for c in cells if c.value == edge]
    else:
        if plan.scale and not any(
            plan.scale in pair and any(x in (table.unit or "").lower() for x in pair) for pair in _SAME_SCALE.values()
        ):
            return None  # 표의 단위와 다르면 기준값을 그대로 견줄 수 없다
        test = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}[sign]
        hit = [c for c in cells if test(c.value, limit)]
    names = [_name(c.period) for c in hit if c.period]
    if plan.op == "which" and not names:
        return None
    text = str(len(hit)) if plan.op == "count" else ", ".join(dict.fromkeys(names))
    rule = {"max": "가장 큰 값", "min": "가장 작은 값"}.get(sign, f"{sign} {_show(limit)}")
    formula = f"{', '.join(c.address for c in cells)} 가운데 {rule}"
    return Answer(text, plan.op, formula, cells, score, None)


def _name(p: Period) -> str:
    return " ".join(x for x in (str(p.year) if p.year else "", f"Q{p.quarter}" if p.quarter else "") if x)


def _touches_held(got: Answer, table: Table) -> bool:
    """쓴 칸과 같은 행이나 열에 사람 검토 보류 칸이 있으면, 빠진 값을 모르고 계산한 것일 수 있다."""
    rows, cols = {c.row for c in got.cells}, {c.col for c in got.cells}
    return any(row in rows or col in cols for row, col in table.held)


def answer(
    question: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any], min_score: float = MIN_SCORE
) -> Answer | None:
    """검색된 문서의 표에서 답을 계산한다. 맞는 칸을 확신할 수 없으면 None."""
    return resolve(question, chunk_ids, corpus, min_score)[0]


@dataclass(frozen=True)
class Withheld:
    """질문에 맞는 칸을 찾았지만 확인되지 않은 칸이 걸려 답하지 않은 것."""

    cells: list[tuple[str, str]]  # 보류한 칸의 (청크, 주소). 쓴 칸을 앞에 둔다
    document: str


def _withheld(got: Answer, table: Table) -> Withheld:
    used = {(c.row, c.col) for c in got.cells}
    rows, cols = {c.row for c in got.cells}, {c.col for c in got.cells}
    held = [c for c in table.cells if (c.row, c.col) in table.held and (c.row in rows or c.col in cols)]
    held.sort(key=lambda c: (c.row, c.col) not in used)
    return Withheld([(c.chunk_id, c.address) for c in held if c.chunk_id], table.document)


def resolve(
    question: str, chunk_ids: Sequence[str], corpus: Mapping[str, Any], min_score: float = MIN_SCORE
) -> tuple[Answer | None, Withheld | None]:
    """(답, 보류). 답할 만큼 잘 맞는 칸이 확인되지 않은 것이면 답 대신 그 칸을 돌려준다."""
    plans = understand(question)
    if not plans:
        return None, None
    tables: list[Table] = []
    found: list[tuple[float, int, Answer, str]] = []
    said = terms(unicodedata.normalize("NFKC", question))
    blocked = float("-inf")  # 보류한 칸 때문에 답하지 못한 표 가운데 가장 잘 맞은 정도
    withheld: tuple[float, Withheld] | None = None
    for i, plan in enumerate(plans):
        for t in read_tables(chunk_ids, corpus) if not i else tables:
            if not i:
                tables.append(t)
            got = _calc(plan, t)
            named = TITLE_GAIN * len(said & title_words(t))  # 질문이 부른 제목의 표를 앞세운다
            if got is not None and _touches_held(got, t) and got.score >= min_score:
                value = got.score + named - RANK_COST * t.rank - 0.05 * i
                blocked = max(blocked, value)
                sure = got.op != "lookup" or got.score >= MIN_LOOKUP
                if sure and (withheld is None or value > withheld[0]) and (w := _withheld(got, t)).cells:
                    withheld = (value, w)
                continue
            if got is None or got.score < (max(min_score, MIN_LOOKUP) if got.op == "lookup" else min_score):
                continue
            found.append((got.score + named - RANK_COST * t.rank - 0.05 * i, -len(found), got, t.document))
    stopped = withheld[1] if withheld else None
    if not found:
        return None, stopped
    value, _, best, document = max(found, key=lambda x: x[:2])
    if blocked >= value:
        return None, stopped  # 더 잘 맞는 표의 값이 보류됐는데 다른 문서의 값으로 답하지 않는다
    # 회사마다 같은 이름의 표가 있으면 어느 문서의 값인지 사용자가 알아야 한다.
    names = {
        str(corpus[g.cells[0].chunk_id].meta.get("document") or d)
        for _, _, g, d in found
        if d != document and g.op == best.op and g.score >= best.score - 0.02 and g.text != best.text
    }
    return replace(best, others=sorted(names)[:5]), None
