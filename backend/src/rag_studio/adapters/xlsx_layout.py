"""워크시트의 배치 정보: 병합, 숨김 행·열, 통화·백분율 표시 형식, 단위 표기, 머리글 위치 제안.

openpyxl 읽기 전용 모드는 병합과 숨김 정보를 주지 않아 검증된 ZIP 안의 시트 XML을 한 번 훑는다.
수식·매크로는 실행하지 않는다.
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from xml.etree import ElementTree as ET

from openpyxl.utils import get_column_letter, range_boundaries

MAX_MERGES = 20000
MAX_FILLED = 500000


@dataclass
class SheetLayout:
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)  # (첫 행, 첫 열, 끝 행, 끝 열)
    hidden_rows: set[int] = field(default_factory=set)
    hidden_columns: set[int] = field(default_factory=set)

    def anchors(self, rows: int, columns: int) -> dict[tuple[int, int], tuple[int, int]]:
        """병합 범위 안의 빈 칸 → 값이 있는 첫 칸. 자료가 있는 범위(rows×columns)만 본다."""
        out: dict[tuple[int, int], tuple[int, int]] = {}
        for r1, c1, last_row, last_column in self.merges:
            r2, c2 = min(last_row, rows), min(last_column, columns)
            if r2 < r1 or c2 < c1:
                continue
            if len(out) + (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_FILLED:
                raise ValueError("병합 셀 처리 한도를 넘었어요")
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    if (r, c) != (r1, c1):
                        out[r, c] = (r1, c1)
        return out


def _on(value: str | None) -> bool:
    return value in ("1", "true")


def read_layout(data: bytes, worksheet_path: str) -> SheetLayout:
    layout = SheetLayout()
    row_no = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open(worksheet_path) as stream:
            for _, el in ET.iterparse(stream, events=("end",)):
                tag = el.tag.rsplit("}", 1)[-1]
                if tag == "row":
                    row_no = int(el.get("r") or row_no + 1)
                    if _on(el.get("hidden")) or el.get("ht") == "0":
                        layout.hidden_rows.add(row_no)
                    el.clear()
                elif tag == "col" and (_on(el.get("hidden")) or el.get("width") == "0"):
                    first, last = int(el.get("min", "1")), int(el.get("max", "1"))
                    layout.hidden_columns.update(range(first, min(last, 16384) + 1))
                elif tag == "mergeCell":
                    c1, r1, c2, r2 = range_boundaries(el.get("ref", ""))
                    if None in (c1, r1, c2, r2) or len(layout.merges) >= MAX_MERGES:
                        raise ValueError("병합 범위를 확인하지 못했어요")
                    layout.merges.append((int(r1 or 0), int(c1 or 0), int(r2 or 0), int(c2 or 0)))
    except (KeyError, ET.ParseError, zipfile.BadZipFile, TypeError) as exc:
        raise ValueError("시트 구조를 검증하지 못했어요") from exc
    return layout


# ---------------------------------------------------------------- 값·표시 형식


def cell_text(value: Any) -> str:
    """셀 값의 글. 시각이 없는 날짜는 날짜만 쓴다."""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time() else value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    return str(value).strip()


_SYMBOLS = {
    "₩": "KRW",
    "￦": "KRW",
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "円": "JPY",
    "元": "CNY",
}
_CODES = ("KRW", "USD", "EUR", "GBP", "JPY", "CNY")
_BRACKET = re.compile(r"\[\$([^\]-]*)(?:-([0-9A-Fa-f]+))?\]")


def currency_of(number_format: str | None) -> str | None:
    """표시 형식의 통화 코드. 형식에 통화가 적혀 있을 때만 답한다."""
    if not number_format or number_format == "General":
        return None
    shown = number_format.split(";", 1)[0]
    for symbol, locale in _BRACKET.findall(shown):
        if symbol in ("¥", "￥") and locale.lower().endswith("804"):
            return "CNY"
        if code := _currency_text(symbol):
            return code
    plain = _BRACKET.sub("", shown)
    # 색·조건을 뜻하는 대괄호와 줄 맞춤용 문자(_x, *x)를 빼고 본다.
    return _currency_text(re.sub(r"\[[^\]]*\]|[_*].", "", plain))


# '회원'·'인원'의 원이나 'Neurology'의 EUR은 통화가 아니다. 따로 떨어진 표기만 읽는다.
_CODE = re.compile(rf"(?<![A-Z])({'|'.join(_CODES)})(?![A-Z])")
_EURO = re.compile(r"(?<![A-Z])EUROS?(?![A-Z])")
_WON = re.compile(r"(?<![가-힣])(?:[십백천만억조]*원화?|[십백천만억조]+원정)(?![가-힣])")


def _currency_text(text: str) -> str | None:
    upper = unicodedata.normalize("NFKC", text).upper()
    if match := _CODE.search(upper):
        return match[1]
    if _EURO.search(upper):
        return "EUR"
    if _WON.search(text):
        return "KRW"
    return next((c for s, c in _SYMBOLS.items() if s in text), None)


def is_percent(number_format: str | None) -> bool:
    return bool(number_format) and "%" in re.sub(r'"[^"]*"', "", str(number_format))


_SCALES = {
    "원": ("KRW", 1),
    "천원": ("KRW", 1_000),
    "만원": ("KRW", 10_000),
    "십만원": ("KRW", 100_000),
    "백만원": ("KRW", 1_000_000),
    "천만원": ("KRW", 10_000_000),
    "억원": ("KRW", 100_000_000),
    "십억원": ("KRW", 1_000_000_000),
    "조원": ("KRW", 1_000_000_000_000),
    "달러": ("USD", 1),
    "천달러": ("USD", 1_000),
    "만달러": ("USD", 10_000),
    "백만달러": ("USD", 1_000_000),
    "억달러": ("USD", 100_000_000),
    "천": (None, 1_000),
    "백만": (None, 1_000_000),
    "억": (None, 100_000_000),
    "thousands": (None, 1_000),
    "thousand": (None, 1_000),
    "millions": (None, 1_000_000),
    "million": (None, 1_000_000),
    "billions": (None, 1_000_000_000),
    "billion": (None, 1_000_000_000),
}
_COUNTERS = frozenset(
    [
        "명",
        "개",
        "건",
        "회",
        "대",
        "톤",
        "kg",
        "g",
        "km",
        "m",
        "cm",
        "mm",
        "시간",
        "분",
        "초",
        "일",
        "%",
        "%p",
        "개월",
        "년",
        "매",
        "권",
        "식",
        "set",
        "ea",
        "pcs",
    ]
)
_PAREN = re.compile(r"[(（\[]\s*(?:단위\s*[:：]?\s*|unit\s*[:：]?\s*|in\s+)?([^()（）\[\]]{1,24}?)\s*[)）\]]", re.I)
_NOTE = re.compile(
    r"(?:단위|unit)\s*[:：]\s*([^\s,()（）\[\]]+(?:\s(?:thousand|million|billion)s?|\s?원|\s?달러)?)", re.I
)
_IN_WORDS = re.compile(
    r"\bin\s+((?:[a-z]{3}\s+|us\s*\$\s*|\$\s*)?(?:thousand|million|billion)s?(?:\s+of\s+\w+)?)", re.I
)


@dataclass(frozen=True)
class Unit:
    text: str
    currency: str | None
    scale: int
    source: str  # header | sheet


def parse_unit(raw: str, source: str) -> Unit | None:
    """단위 표기를 읽는다. 아는 단위가 아니면 None(추측하지 않는다)."""
    text = " ".join(unicodedata.normalize("NFKC", raw).split())
    plain = text.replace(" ", "")
    if plain in _SCALES:
        currency, scale = _SCALES[plain]
        return Unit(text, currency, scale, source)
    if text.casefold() in _COUNTERS:
        return Unit(text, None, 1, source)
    words = text.casefold().replace("$", " $ ").split()
    scale = next((_SCALES[w][1] for w in words if w in _SCALES), None)
    currency = _currency_text(text)
    if currency and all(w in _SCALES or _currency_text(w) or w in ("of", "us", "won", "dollars") for w in words):
        return Unit(text, currency, scale or 1, source)
    if scale and len(words) == 1:
        return Unit(text, None, scale, source)
    return None


def header_unit(name: str) -> Unit | None:
    for match in reversed(_PAREN.findall(name)):
        if unit := parse_unit(match, "header"):
            return unit
    return None


def sheet_unit(texts: Iterable[str]) -> Unit | None:
    """머리글 위쪽에 적힌 '단위: 백만원' 같은 표기. 어느 열에 해당하는지는 알 수 없어 안내로만 쓴다."""
    for text in texts:
        for pattern in (_NOTE, _IN_WORDS):
            match = pattern.search(text)
            if match and (unit := parse_unit(match.group(1), "sheet")):
                return unit
    return None


# ---------------------------------------------------------------- 머리글 제안

Grid = Sequence[Sequence[Any]]


def suggest_header(rows: Grid, layout: SheetLayout) -> tuple[int, int]:
    """앞부분 행을 보고 (머리글 시작 행, 머리글 줄 수)를 제안한다. 확정이 아니며 사용자가 바꿀 수 있다."""
    full = len(rows)
    anchors = layout.anchors(full, max((len(r) for r in rows), default=0))

    def value(r: int, c: int) -> Any:
        r, c = anchors.get((r, c), (r, c))
        return rows[r - 1][c - 1] if r <= full and c <= len(rows[r - 1]) else None

    width = max((len(r) for r in rows), default=0)
    filled = [[value(r, c) for c in range(1, width + 1)] for r in range(1, full + 1)]
    # 폭 전체를 병합한 제목 줄은 여러 칸이 차 있어도 값이 하나다.
    distinct = [
        len({anchors.get((r, c), (r, c)) for c in range(1, width + 1) if filled[r - 1][c - 1] is not None})
        for r in range(1, full + 1)
    ]
    count = [sum(v is not None for v in row) for row in filled]
    need = max(2, 0.6 * max(count, default=0))
    for r in range(1, full + 1):
        row = filled[r - 1]
        if distinct[r - 1] < 2 or count[r - 1] < need:
            continue
        if not all(isinstance(v, str) for v in row if v is not None):
            return r, 1  # '2024'처럼 수로 된 머리글일 수 있다. 더 아래에서 억지로 찾지 않는다.
        lines = 1
        while r + lines <= min(full, r + 4):
            last = r + lines - 1
            # 옆으로 묶인 머리글 아래에는 세부 머리글이 있고, 아래로 묶인 머리글은 다음 줄까지 머리글이다.
            open_group = any(
                r1 <= last <= r2 and (c2 > c1 and r2 == last or r2 > last) for r1, c1, r2, c2 in layout.merges
            )
            below = [v for v in filled[last] if v is not None]
            if not open_group or not below or not all(isinstance(v, str) for v in below):
                break
            lines += 1
        return r, lines
    return 1, 1


def header_names(levels: Sequence[Sequence[str]]) -> list[str]:
    """여러 줄 머리글을 열마다 '2025 / 매출'처럼 위에서 아래로 잇는다. 같은 글이 이어지면 한 번만 쓴다."""
    names = []
    for col in range(max((len(level) for level in levels), default=0)):
        parts: list[str] = []
        for level in levels:
            part = " ".join(level[col].split()) if col < len(level) else ""
            if part and part not in parts[-1:]:
                parts.append(part)
        names.append(" / ".join(parts))
    return names


def address(row: int, col: int) -> str:
    return f"{get_column_letter(col)}{row}"
