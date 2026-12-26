"""숫자 잠금(M29)의 의미 검증 — 숫자가 문장이 말하는 행·열·연도·단위의 칸에서 왔는지 본다.

값이 같은 것만으로는 통과시키지 않는다. 결론은 세 가지다.
- OK        문장이 말하는 행·열·연도·단위가 그 칸과 맞고, 같은 문장에 맞는 다른 값의 칸이 없다.
- MISMATCH  문장이 다른 행·열·연도·단위를 말한다.
- REVIEW    판단할 근거가 모자란다(모르는 낱말, 여러 칸이 맞음 등).
            칸의 행·열·연도·단위 이름 중 하나라도 비어 있으면 문장이 맞아 보여도 REVIEW 다.

모르는 낱말은 넘기지 않고 REVIEW 로 둔다("국내 매출", "약 100", "not 100"). 문장의 증감 방향이나
앞 문장이 단 조건은 확인하지 않는다. 같은 입력이면 같은 출력이고, 모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product
from typing import Any, Literal

from .table_audit import _data_start, _grid, _is_dash, _label_means_percent, _year_like, parse_number

Verdict = Literal["OK", "MISMATCH", "REVIEW"]

# ---------------------------------------------------------------- 단위

_DIMS: dict[str, tuple[str, ...]] = {
    "KRW": ("원", "won", "krw", "₩", "￦"),
    "USD": ("달러", "불", "dollars", "dollar", "usd", "us$", "$"),
    "EUR": ("유로", "euros", "euro", "eur", "€"),
    "JPY": ("엔", "yen", "jpy", "¥"),
    "GBP": ("파운드", "pounds", "pound", "gbp", "£"),
    "CNY": ("위안", "yuan", "cny", "rmb"),
    "%p": ("%포인트", "퍼센트포인트", "퍼센트 포인트", "%p", "percentage points", "percentage point", "pp"),
    "%": ("%", "퍼센트", "percent", "pct"),
    "people": ("명", "people", "persons"),
    "개": ("개", "units"),
    "건": ("건", "cases"),
    "회": ("회", "times"),
    "배": ("배",),
    "대": ("대",),
    "점": ("점", "points"),
    "톤": ("톤", "tons", "tonnes"),
    "kg": ("kg",),
    "시간": ("시간", "hours"),
    "일": ("일", "days"),
    "개월": ("개월", "months"),
}
_SCALES: dict[int, tuple[str, ...]] = {
    10**3: ("천", "thousands", "thousand"),
    10**4: ("만",),
    10**6: ("백만", "millions", "million", "mn"),
    10**7: ("천만",),
    10**8: ("억",),
    10**9: ("십억", "billions", "billion", "bn"),
    10**12: ("조", "trillions", "trillion"),
}
_CURRENCY = frozenset({"KRW", "USD", "EUR", "JPY", "GBP", "CNY"})
_DIM_OF = {w: d for d, words in _DIMS.items() for w in words}
_SCALE_OF = {w: s for s, words in _SCALES.items() for w in words}


def _words(items: Iterable[str]) -> str:
    """긴 낱말부터 맞춘다. 영문 낱말은 뒤에 글자가 이어지면 단위로 보지 않는다."""
    out = []
    for w in sorted(items, key=lambda x: (-len(x), x)):
        out.append(re.escape(w) + (r"(?![a-z])" if w[-1].isascii() and w[-1].isalpha() else ""))
    return "|".join(out)


_SYMBOL = re.compile(r"(?P<other>[a-z]{1,2}(?=\$))?(?P<sym>us\$|\$|₩|￦|€|£|¥|usd|krw|eur)\s*$", re.I)
_AFTER = re.compile(rf"\s*(?P<scale>{_words(_SCALE_OF)})?\s*(?:of\s+)?(?P<dim>{_words(_DIM_OF)})?", re.I)
_UNIT_FULL = re.compile(
    rf"(?:단위\s*[:：]?\s*)?(?P<d1>{_words(_DIM_OF)})?\s*(?:in\s+)?(?P<scale>{_words(_SCALE_OF)})?"
    rf"\s*(?:of\s+)?(?P<d2>{_words(_DIM_OF)})?",
    re.I,
)
_PAREN = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
_FOOTNOTE = re.compile(r"\d{1,2}|[a-z]|[ivx]{1,4}|주\s?\d{1,2}|\*+", re.I)
_PER_SHARE = re.compile(r"주당|per[\s-]share|\beps\b", re.I)


@dataclass(frozen=True)
class Unit:
    """dim 은 종류(KRW, USD, %, people ...), scale 은 배수. 표가 말하지 않은 쪽은 None."""

    dim: str | None = None
    scale: int | None = None

    def name(self) -> str:
        scale = _SCALES[self.scale][0] if self.scale in _SCALES else ""
        return " ".join(x for x in (scale, self.dim) if x)

    def to_dict(self) -> dict[str, Any]:
        return {"dim": self.dim, "scale": self.scale}


def parse_unit(text: str) -> Unit | None:
    """단위만 적힌 글('백만원', '단위: 천 달러', '$ in millions', '%')을 읽는다. 다른 말이 섞이면 None."""
    t = " ".join(_nfkc(text).split()).lower()
    m = _UNIT_FULL.fullmatch(t)
    if not t or not m:
        return None
    dims = {_DIM_OF[d] for d in (m["d1"], m["d2"]) if d}
    if len(dims) > 1 or not (dims or m["scale"]):
        return None
    return Unit(next(iter(dims), None), _SCALE_OF[m["scale"]] if m["scale"] else None)


def _value_unit(value: str) -> Unit | None:
    """칸에 값과 함께 적힌 단위('$684.29', '25%', '1,576백만원')."""
    v = _nfkc(value).strip().lower()
    nums = list(re.finditer(r"\d[\d,]*(?:\.\d+)?", v))
    if len(nums) != 1:
        return None
    before, after = v[: nums[0].start()], v[nums[0].end() :].strip(" )")
    sym = _SYMBOL.search(before.rstrip("-−△▲( "))
    tail = parse_unit(after) if after else None
    if sym and not sym["other"]:
        return Unit(_DIM_OF[sym["sym"].lower()], tail.scale if tail else None)
    return tail


# ---------------------------------------------------------------- 칸의 행·열·연도·단위


@dataclass(frozen=True)
class CellAxes:
    """칸의 행·열·연도·단위 이름. 하나라도 비어 있으면 그 칸을 쓴 문장은 REVIEW 가 된다.

    rows·cols 는 연도와 단위를 뺀 이름표다. '2023'처럼 이름표가 연도뿐이면 year_axis 가 그 축을 가리키고,
    그 축은 비어 있지 않은 것으로 본다. notes 는 표에서 읽지 못한 점이다.
    """

    role: Literal["value", "label"] = "value"
    rows: tuple[str, ...] = ()
    cols: tuple[str, ...] = ()
    section: str = ""
    title: str = ""
    year: int | None = None
    year_axis: Literal["", "row", "column"] = ""
    unit: Unit | None = None
    unit_scope: Literal["cell", "table"] = "cell"
    notes: tuple[str, ...] = ()

    def names(self) -> dict[str, str]:
        """사람이 읽는 네 이름. 모르면 빈 글자다."""
        year = str(self.year) if self.year else ""
        return {
            "row": " / ".join(self.rows) or (year if self.year_axis == "row" else ""),
            "column": " / ".join(self.cols) or (year if self.year_axis == "column" else ""),
            "year": year,
            "unit": self.unit.name() if self.unit else "",
        }

    def blanks(self) -> list[str]:
        return [k for k, v in self.names().items() if not v]

    def to_dict(self) -> dict[str, Any]:
        return {
            "names": self.names(),
            "role": self.role,
            "rows": list(self.rows),
            "cols": list(self.cols),
            "section": self.section,
            "title": self.title,
            "year": self.year,
            "year_axis": self.year_axis,
            "unit": self.unit.to_dict() if self.unit else None,
            "unit_scope": self.unit_scope,
            "notes": list(self.notes),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> CellAxes:
        """to_dict 의 반대. 손으로 적을 때는 rows·cols 에 이름표를, unit 에 '백만원' 같은 글을 적으면 된다."""
        unit = raw.get("unit")
        rows = [_read_label(x) for x in _as_labels(raw.get("rows"))]
        cols = [_read_label(x) for x in _as_labels(raw.get("cols"))]
        years = {int(y) for y in [raw.get("year"), *(p.year for p in (*rows, *cols))] if y}
        year_axis = raw.get("year_axis") or _year_axis(rows, cols)
        parsed = unit if isinstance(unit, Unit) else None
        if isinstance(unit, str):
            parsed = parse_unit(unit)
        elif isinstance(unit, Mapping):
            parsed = Unit(unit.get("dim"), unit.get("scale"))
        notes = tuple(str(n) for n in raw.get("notes") or ())
        if unit and parsed is None:
            notes += ("unit_unclear",)
        if len(years) > 1:
            notes += ("year_conflict",)
        return cls(
            role="label" if raw.get("role") == "label" else "value",
            rows=tuple(p.name for p in rows if p.name),
            cols=tuple(p.name for p in cols if p.name),
            section=str(raw.get("section") or ""),
            title=str(raw.get("title") or ""),
            year=next(iter(years)) if len(years) == 1 else None,
            year_axis=year_axis if year_axis in ("row", "column") else "",
            unit=parsed,
            unit_scope="table" if raw.get("unit_scope") == "table" else "cell",
            notes=notes,
        )


def _year_axis(rows: Sequence[_Label], cols: Sequence[_Label]) -> Literal["", "row", "column"]:
    if any(p.year for p in cols):
        return "column"
    return "row" if any(p.year for p in rows) else ""


def _as_labels(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    return (raw,) if isinstance(raw, str) else tuple(str(x) for x in raw)


@dataclass(frozen=True)
class _Label:
    """이름표 하나를 이름·연도·단위로 나눈 것."""

    name: str = ""
    year: int | None = None
    unit: Unit | None = None
    notes: tuple[str, ...] = ()


_YEAR_TEXT = re.compile(
    r"(?<![\d.,])(?:(?P<fy>fy|fiscal(?:\s+year)?)\s*)?(?P<y>(?:19|20)\d{2})(?![.,]?\d)(?P<ko>\s*(?:회계연도|년도|년))?"
    r"|\bfy\s*['’]?(?P<y2>\d{2})\b|(?<!\w)['’](?P<y3>\d{2})\b",
    re.I,
)
_EXCEPT_SHARE = re.compile(r",?\s*except\s+(?:for\s+)?(?:per[\s-]share|share and per[\s-]share)(?:\s+\w+)*$", re.I)
_UNIT_HINT = re.compile(r"단위|\bin\s+(?:thousands|millions|billions)\b", re.I)


def _nfkc(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def _year_value(m: re.Match[str]) -> int:
    return int(m["y"]) if m["y"] else 2000 + int(m["y2"] or m["y3"])


def _read_label(text: str) -> _Label:
    t = " ".join(_nfkc(text).split())
    unit: Unit | None = None
    notes: list[str] = []

    def paren(m: re.Match[str]) -> str:
        nonlocal unit
        inner = m.group(1).strip()
        got = parse_unit(_EXCEPT_SHARE.sub("", inner))  # 주당 행은 _PER_SHARE 로 따로 거른다
        if got:
            unit = got
            return " "
        if _UNIT_HINT.search(inner):  # '단위: 백만원, %', 'in millions, except per share'
            notes.append("unit_unclear")
            return " "
        return " " if not inner or _FOOTNOTE.fullmatch(inner) else m.group(0)

    t = _PAREN.sub(paren, t).strip()
    whole = parse_unit(t)
    if whole:
        return _Label(unit=whole)
    if _UNIT_HINT.search(t):
        m = re.search(r"(?:단위\s*[:：]?\s*|\bin\s+(?=thousands|millions|billions)).*$", t, re.I)
        got = parse_unit(m.group(0)) if m else None
        if m and got:
            unit = got
        else:
            notes.append("unit_unclear")
        t = t[: m.start()] if m else t
    years = list(_YEAR_TEXT.finditer(t))
    values = {_year_value(m) for m in years}
    if len(values) > 1:
        return _Label(t, None, unit, (*notes, "year_range"))
    if years:
        t = _YEAR_TEXT.sub(" ", t)
    name = " ".join(t.split()).strip(" :：,-–")
    return _Label(name, next(iter(values), None), unit, tuple(notes))


def _merge_units(
    own: Unit | None, labels: Sequence[Unit | None], table: Unit | None, table_unclear: bool
) -> tuple[Unit | None, str, bool]:
    """(단위, 어디서 왔는지, 애매한지). 칸 → 행·열 이름표 → 표 전체 순서로 가까운 것이 이긴다."""
    near = [u for u in labels if u]
    dims = {u.dim for u in near if u.dim}
    scales = {u.scale for u in near if u.scale}
    if own:
        if own.dim not in _CURRENCY or own.scale:
            return own, "cell", False
        broader = [u for u in (*near, table) if u and u.scale]  # '$1,576'은 배수를 표가 정한다
        if not broader:
            return Unit(own.dim, 1), "cell", table_unclear
        clash = broader[0].dim not in (None, own.dim)
        return Unit(own.dim, broader[0].scale), "cell", clash
    if near:
        if len(dims) > 1 or len(scales) > 1:
            return None, "cell", True
        dim, scale = next(iter(dims), None), next(iter(scales), None)
        if dim is None and table:
            dim = table.dim
        if scale is None and table and table.scale and table.dim is None:
            return None, "cell", True  # '(USD)' 열에 표 전체가 'in millions'면 배수가 확실하지 않다
        return Unit(dim, scale or 1), "cell", False
    if table:
        return Unit(table.dim, table.scale or 1), "table", False
    return None, "cell", False


def grid_axes(
    rows: Sequence[Sequence[Any]], *, title: str | None = None, unit: str | None = None
) -> dict[tuple[int, int], CellAxes]:
    """표 격자의 칸(0부터 세는 행, 열)마다 행·열 이름표, 구역, 연도, 단위를 읽는다."""
    grid, width = _grid(rows)
    start = _data_start(grid)
    body = grid[start:]

    def is_number(cell: str) -> bool:
        n = parse_number(cell)
        return n is not None and not _year_like(n)

    n_label = 0
    for c in range(width):
        cells = [r[c] for r in body if r[c] and not _is_dash(r[c])]
        if not cells or any(is_number(x) for x in cells):
            break
        n_label = c + 1

    title_label = _read_label(title or "")
    titles = [title_label.name]
    table_unit = parse_unit(unit) if unit else title_label.unit
    table_notes = ["unit_unclear"] if (unit and not table_unit) or "unit_unclear" in title_label.notes else []
    heads: list[list[str]] = []
    section = _Label()
    last_head = max(
        (i for i, row in enumerate(grid[:start]) if [c for c in range(width) if row[c]] not in ([], [0])), default=-1
    )
    table_year = title_label.year
    for i, row in enumerate(grid[:start]):
        filled = [c for c in range(width) if row[c]]
        for c in filled:
            got = _read_label(row[c])
            if c < max(n_label, 1) or "단위" in row[c]:
                table_unit = table_unit or got.unit
                table_notes += [n for n in got.notes if n == "unit_unclear" and not unit]
        if width > 1 and filled == [0]:  # 표 제목이나 단위만 적힌 줄
            got = _read_label(row[0])
            if last_head >= 0 and i > last_head and got.name:  # 머리글 바로 아래의 구역 제목
                section = got
                continue
            titles.append(got.name)
            table_year = table_year or got.year
            continue
        heads.append(row)
    full_title = " ".join(t for t in titles if t)

    out: dict[tuple[int, int], CellAxes] = {
        (r, c): CellAxes(role="label", title=full_title) for r in range(start) for c in range(width)
    }
    for r, row in enumerate(body, start=start):
        rest = [c for c in range(max(n_label, 1), width) if row[c]]
        if row[0] and not rest and n_label:
            section = _read_label(row[0])
            out.update({(r, c): CellAxes(role="label", title=full_title) for c in range(width)})
            continue
        years = [c for c in rest if (n := parse_number(row[c])) is not None and _year_like(n)]
        if heads and years and len(years) == len(rest):  # 표 가운데에서 다시 나온 연도 머리글
            heads = [row]
            out.update({(r, c): CellAxes(role="label", title=full_title) for c in range(width)})
            continue
        labels = [_read_label(row[c]) for c in range(n_label)]
        base_notes = list(table_notes)
        if any(not row[c] for c in range(n_label)):
            base_notes.append("row_label_blank")
        for c in range(width):
            if c < n_label:
                out[(r, c)] = CellAxes(role="label", title=full_title)
                continue
            notes = list(base_notes)
            cols: list[_Label] = []
            for head in heads:
                if head[c]:
                    cols.append(_read_label(head[c]))
                elif any(head[k] for k in range(n_label, c)):
                    notes.append("header_blank")  # 합쳐진 머리글일 수 있어 왼쪽 이름을 짐작하지 않는다
            parts = [*labels, section, *cols]
            for p in parts:
                notes += p.notes
            found = {p.year for p in parts if p.year}
            if len(found) > 1:
                notes.append("year_conflict")
            names = " ".join(p.name for p in parts)
            per_share = bool(_PER_SHARE.search(names))
            got, scope, unclear = _merge_units(
                _value_unit(row[c]),
                [p.unit for p in labels if p.unit] or [p.unit for p in (section, *cols)],
                None if per_share and _value_unit(row[c]) else table_unit,
                "unit_unclear" in table_notes and not per_share,
            )
            if scope == "table" and (_label_means_percent(names) or per_share):
                got, unclear = None, True
            if unclear:
                notes.append("unit_unclear")
            elif got and got.dim and scope == "cell" and "unit_unclear" in notes:
                notes = [n for n in notes if n != "unit_unclear"]
            out[(r, c)] = CellAxes(
                rows=tuple(p.name for p in labels if p.name),
                cols=tuple(dict.fromkeys(p.name for p in cols if p.name)),
                section=section.name,
                title=full_title,
                year=next(iter(found)) if len(found) == 1 else (None if found else table_year),
                year_axis=_year_axis(labels, cols),
                unit=got,
                unit_scope="table" if scope == "table" else "cell",
                notes=tuple(dict.fromkeys(notes)),
            )
    return out


# ---------------------------------------------------------------- 문장 읽기

_TOKEN = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?\d*|\d[\d,]*(?:\.\d+)?%?|[가-힣]+")
_JOSA = re.compile(
    r"(?:에서는|에서의|으로는|에서|에는|으로|까지|부터|이라는|라는|은|는|이|가|을|를|의|에|도|로|과|와|만)$"
)


def _word_set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_GENERIC = frozenset({"value", "amount", "figure", "estimate", "금액", "값", "수치", "추정치"})
_DROP = frozenset({"the", "a", "an", "of"})
_FILLER = _word_set(
    "the a an of in for at on to as is was were are be been has had have it its our their "
    "this that and reported recorded reached totaled totalled amounted stood came year "
    "fiscal fy value amount figure according table shows showed document company 표 문서 기준 값 "
    "금액 수치 규모 년 년도 연도 회계연도 따르면 의하면 당사 회사 해당 및 그리고"
)
_ENDING = re.compile(
    r"(?:이|으)?(?:고|며|로|다|라고)?|입니다|이다|였다|이었다|였습니다|이었습니다|이에요|예요|였어요|이었어요|이며|이고|였고|였으며"
    r"|(?:을|를)|(?:은|는|이|가)"
    r"|(?:기록|집계|보고|공시|확인|조사)(?:하|되|했|됐|된|한)?(?:습니다|다|고|며|으며|어요|였다|였습니다)?"
    r"|(?:나타났|달했)(?:습니다|다|고|으며|어요)"
)
_RELATIVE = re.compile(r"작년|전년|지난해|\b(?:last|prior|previous) year\b|\bthe year before\b", re.I)
_COMPARED = re.compile(r"\bcompared (?:with|to)\b", re.I)  # 두 값을 따로 적는 말. 값마다 따로 확인한다
_RESPECTIVELY = re.compile(r"각각|\brespectively\b", re.I)
_BREAK = re.compile(
    r"[,;/|(]|\b(?:and|but|while|whereas)\b|그리고|하지만|반면"
    r"|(?:이고|이며|였고|였으며|했고|했으며|됐고|됐으며|고|며)(?=[\s,])",
    re.I,
)
_SENTENCE_END = re.compile(r"(?P<dot>[.!?。])\s+|\n+")
_ABBR = _word_set("inc corp co ltd vs approx est excl incl no st jr sr dept avg")
_COPULA_BEFORE = re.compile(r"(?:\b(?:is|was|were|are|at|to|reached|totaled|recorded)|[은는이가]|[:=])\s*$", re.I)


def _stem(word: str) -> str:
    w = word.lower().replace("’", "'")
    w = re.sub(r"'s$", "", w)
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _forms(token: str) -> tuple[str, ...]:
    """토큰을 이름표와 견줄 때 쓰는 꼴들. 한글은 조사를 뗀 꼴과 '매출액→매출' 꼴을 더한다."""
    if token[0].isdigit():
        return (token.replace(",", ""),)
    if token[0].isascii():
        return (_stem(token),)
    out = [token]
    bare = _JOSA.sub("", token)
    if bare and bare != token:
        out.append(bare)
    out += [t[:-1] for t in list(out) if len(t) > 2 and t.endswith("액")]
    return tuple(dict.fromkeys(out))


def label_key(label: str) -> str:
    """이름표를 띄어쓰기·대소문자·복수형과 상관없이 견주는 열쇠."""
    t = re.sub(r"\((?:손실|감소|loss|decrease)\)", " ", _nfkc(label), flags=re.I)
    toks = [m.group(0) for m in _TOKEN.finditer(t)]
    toks = [x for x in toks if x.lower() not in _DROP]
    if not toks:
        return ""
    last = toks[-1]
    if "가" <= last[0] <= "힣":
        last = last[:-1] if len(last) > 2 and last.endswith("액") else last
    else:
        last = _forms(last)[0]
    return "".join([*(_forms(x)[0] for x in toks[:-1]), last])


@dataclass(frozen=True)
class Mention:
    """글에 나온 숫자(또는 슬롯) 하나와, 값이 같아서 후보가 되는 칸들."""

    start: int
    end: int
    token: str
    cell_ids: tuple[str, ...]  # 비면 이미 UNBOUND_NUMBER 로 잡힌 숫자
    fixed: bool = False  # 슬롯으로 칸을 지정했다
    label_only: bool = False  # 이름표 칸에만 있는 숫자
    sign_differs: bool = False


@dataclass
class _Context:
    """숫자 하나에 걸리는 문장 조각에서 읽은 것."""

    labels: set[str] = field(default_factory=set)
    inherited: set[str] = field(default_factory=set)
    years: set[int] = field(default_factory=set)
    unit: tuple[set[str], int | None] = field(default_factory=lambda: (set(), None))
    previous_unit: tuple[set[str], int | None] = field(default_factory=lambda: (set(), None))
    unknown: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Lexicon:
    """등록된 표들의 이름표. 표마다 축(행1, 열1, 구역 ...)에 어떤 이름이 있는지 안다."""

    keys: frozenset[str]
    axes: Mapping[Any, Mapping[str, frozenset[str]]]
    title_words: frozenset[str]
    longest: int


def _axis_keys(axes: CellAxes) -> dict[str, str]:
    out = {f"row{i}": label_key(x) for i, x in enumerate(axes.rows)}
    out |= {f"col{i}": label_key(x) for i, x in enumerate(axes.cols)}
    if axes.section:
        out["section"] = label_key(axes.section)
    return {k: v for k, v in out.items() if v}


def _lexicon(cells: Mapping[str, tuple[Any, CellAxes]]) -> _Lexicon:
    by_table: dict[Any, dict[str, set[str]]] = {}
    longest = 1
    title_words: set[str] = set()
    for table, axes in cells.values():
        slot = by_table.setdefault(table, {})
        for axis, key in _axis_keys(axes).items():
            slot.setdefault(axis, set()).add(key)
        for label in (*axes.rows, *axes.cols, axes.section):
            longest = max(longest, len(_TOKEN.findall(label)))
        title_words |= {f for t in _TOKEN.findall(axes.title) for f in _forms(t)}
    keys = {k for axes in by_table.values() for ks in axes.values() for k in ks}
    return _Lexicon(
        frozenset(keys),
        {t: {a: frozenset(ks) for a, ks in axes.items()} for t, axes in by_table.items()},
        frozenset(title_words),
        min(longest + 2, 14),
    )


def _sentences(text: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    begin = 0
    for m in _SENTENCE_END.finditer(text):
        if m["dot"] == ".":
            before = re.search(r"([A-Za-z.]+)$", text[begin : m.start()])
            word = before.group(1).lower() if before else ""
            if word and (len(word.split(".")[-1]) == 1 or word in _ABBR):
                continue  # 'U.S. sales', 'approx. 100' 을 두 문장으로 나누지 않는다
        out.append((begin, m.end()))
        begin = m.end()
    out.append((begin, len(text)))
    return [(a, b) for a, b in out if text[a:b].strip()]


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    key: str


def _find_labels(tokens: Sequence[re.Match[str]], lex: _Lexicon, blocked: Callable[[int, int], bool]) -> list[_Span]:
    """이어진 토큰이 이름표와 같은 곳. 긴 이름부터 잡아 '매출원가' 안의 '매출'을 따로 세지 않는다."""
    found: list[_Span] = []
    for i, first in enumerate(tokens):
        if first.group(0).lower() in _DROP:
            continue
        prefixes = [""]
        best: _Span | None = None
        for j in range(i, min(i + lex.longest, len(tokens))):
            if blocked(tokens[i].start(), tokens[j].end()):
                break
            tok = tokens[j].group(0)
            if tok.lower() in _DROP:
                continue
            forms = _forms(tok)
            hit = next((p + f for p, f in product(prefixes, forms) if p + f in lex.keys), None)
            if hit:
                best = _Span(first.start(), tokens[j].end(), hit)
            prefixes = [
                q
                for q in dict.fromkeys(p + f for p, f in product(prefixes, forms))
                if any(k.startswith(q) for k in lex.keys)
            ]
            if not prefixes:
                break
        if best:
            found.append(best)
    out: list[_Span] = []
    for s in sorted(found, key=lambda s: (s.start - s.end, s.start)):
        if all(s.end <= o.start or s.start >= o.end for o in out):
            out.append(s)
    return sorted(out, key=lambda s: s.start)


def _text_unit(text: str, m: Mention) -> tuple[int, int, set[str], int | None]:
    """숫자 앞뒤에 적힌 단위와, 단위까지 넣은 구간."""
    start, end = m.start, m.end
    dims: set[str] = set()
    scale: int | None = None
    inner = _value_unit(text[start:end])
    if inner:
        dims |= {inner.dim} if inner.dim else set()
        scale = inner.scale
    before = _SYMBOL.search(text[:start])
    if before:
        dims.add(before["other"].upper() + "$" if before["other"] else _DIM_OF[before["sym"].lower()])
        start = before.start()
    if text[end - 1 : end] == "%":
        p = re.match(r"\s?(?:p(?![a-z])|포인트|\s?points?\b)", text[end:], re.I)
        if p:
            return start, end + p.end(), {"%p"}, scale
    after = _AFTER.match(text, end)
    if after and (after["scale"] or after["dim"]):
        if after["dim"]:
            dims.add(_DIM_OF[after["dim"].lower()])
            end = after.end("dim")
        else:
            end = after.end("scale")
        if after["scale"]:
            scale = _SCALE_OF[after["scale"].lower()] * (scale or 1)
    return start, end, dims, scale


def _qualified(text: str, start: int, end: int) -> bool:
    """숫자의 뜻을 바꾸는 부호('~100', '>100', '100+', '-$100', 'were ($100)')가 붙어 있나."""
    before, after = text[:start].rstrip(), text[end:]
    if before[-1:] in set("~∼〜≈<>≥≤±+-−") or re.match(r"\s*[+~∼〜±]", after):
        return not re.search(r"(?:^|\n)\s*[-+]$", before)  # 줄 머리의 '- '는 목록 표시다
    return before[-1:] == "(" and after[:1] == ")" and bool(_COPULA_BEFORE.search(before[:-1]))


def _explained(token: str, lex: _Lexicon) -> bool:
    if token[0].isdigit():
        return True  # 숫자는 숫자 검사가 따로 본다
    if token.lower() in _FILLER or _ENDING.fullmatch(token):
        return True
    return any(f in _FILLER or f in lex.title_words for f in _forms(token))


def _contexts(
    text: str, mentions: Sequence[Mention], lex: _Lexicon
) -> tuple[dict[int, _Context], list[Mention], set[int]]:
    """숫자마다 걸리는 문장 조각을 읽는다.

    돌려주는 값: 맥락, 연도인지 값인지 모를 숫자, 연도·이름표로 쓰인 숫자 위치.
    """
    contexts: dict[int, _Context] = {}
    unsure: list[Mention] = []
    used: set[int] = set()
    fixed = [(m.start, m.end) for m in mentions if m.fixed]
    for a, b in _sentences(text):
        inside = [m for m in mentions if a <= m.start < b]
        if not inside:
            continue
        in_slot = lambda s, e: any(s < y and e > x for x, y in fixed)  # noqa: E731
        tokens = [t for t in _TOKEN.finditer(text, a, b) if not in_slot(t.start(), t.end())]
        labels = _find_labels(tokens, lex, in_slot)
        years: list[tuple[int, int, int]] = []
        values: list[Mention] = []
        year_at = {
            m.start("y") if m["y"] else m.start(): m
            for m in _YEAR_TEXT.finditer(text, a, b)
            if not in_slot(m.start(), m.end())
        }
        year_spans = [(m.start(), m.end()) for m in year_at.values()]
        for m in inside:
            if not m.fixed and any(s.start <= m.start and m.end <= s.end for s in labels):
                used.add(m.start)  # 'Under 65 years' 같은 이름표 안의 숫자
                continue
            hit = next((y for s, y in year_at.items() if y.start() <= m.start and m.end <= y.end()), None)
            if m.fixed or hit is None or (m.cell_ids and not m.label_only and not (hit["fy"] or hit["ko"])):
                values.append(m)
                if hit is not None:
                    year_spans.remove((hit.start(), hit.end()))
                continue
            years.append((hit.start(), hit.end(), _year_value(hit)))
            used.add(m.start)
            alone = not re.match(r"\s*[A-Za-z가-힣(:]", text[hit.end() : b]) and len(inside) == 1
            if not (hit["fy"] or hit["ko"]) and (_COPULA_BEFORE.search(text[a : hit.start()]) or alone):
                unsure.append(m)  # '매출은 2023' 은 연도인지 값인지 알 수 없다
        for m in year_at.values():  # FY23 처럼 숫자 토큰이 아닌 연도, 허용 리터럴로 넘어온 연도
            if (m.start(), m.end()) in year_spans and all(m.start() != s for s, _, _ in years):
                years.append((m.start(), m.end(), _year_value(m)))
        if not values:
            continue
        units = {m.start: _text_unit(text, m) for m in values}
        bounds: list[int] = [a]
        no_break: set[int] = set()
        for left, right in zip(values, values[1:], strict=False):
            lo, hi = units[left.start][1], units[right.start][0]
            cut = next(
                (
                    k
                    for k in _BREAK.finditer(text, lo, max(lo, hi))
                    if all(k.end() <= s.start or k.start() >= s.end for s in labels)
                ),
                None,
            )
            if cut is None:
                no_break |= {left.start, right.start}
            bounds.append(cut.end() if cut else hi)
        bounds.append(b)
        previous: _Context | None = None
        anchor: int | None = None
        for i, m in enumerate(values):
            lo, hi = bounds[i], bounds[i + 1]
            _, _, dims, scale = units[m.start]
            ctx = _Context(unit=(dims, scale))
            ctx.labels = {s.key for s in labels if lo <= s.start < hi}
            here = {y for s, _, y in years if lo <= s < hi}
            relative = list(_RELATIVE.finditer(text, lo, hi))
            if relative:
                if here or anchor is None:
                    ctx.problems.append("year_relative")
                else:
                    here = {anchor - 1}
            ctx.years = here
            if len(here) > 1:
                ctx.problems.append("year_many")
            elif here and not relative:
                anchor = next(iter(here))
            if m.start in no_break:
                ctx.problems.append("numbers_joined")
            if _RESPECTIVELY.search(text, a, b):
                ctx.problems.append("respectively")
            if text[a:b].rstrip(" )\"'").endswith("?"):
                ctx.problems.append("question")
            if _qualified(text, *units[m.start][:2]):
                ctx.problems.append("qualified")
            if m.sign_differs:
                ctx.problems.append("sign_unclear")
            covered = [(s.start, s.end) for s in labels] + [(s, e) for s, e, _ in years]
            covered += [(r.start(), r.end()) for r in relative] + [(u[0], u[1]) for u in units.values()]
            covered += year_spans + [(r.start(), r.end()) for r in _COMPARED.finditer(text, lo, hi)]
            for t in tokens:
                if (
                    lo <= t.start() < hi
                    and not any(s <= t.start() < e for s, e in covered)
                    and not _explained(t.group(0), lex)
                ):
                    ctx.unknown.append(t.group(0))
            tail = re.match(r"[A-Za-z가-힣]+", text[units[m.start][1] : hi])
            if tail and tail.group(0) in ctx.unknown and _ENDING.fullmatch(tail.group(0)):
                ctx.unknown.remove(tail.group(0))
            if previous:
                rivals = {
                    k for axes in lex.axes.values() for ks in axes.values() if ks & ctx.labels for k in ks - ctx.labels
                }
                ctx.inherited = (previous.labels | previous.inherited) - rivals - ctx.labels
                ctx.years = ctx.years or previous.years
                ctx.previous_unit = previous.unit if previous.unit[0] or previous.unit[1] else previous.previous_unit
            contexts[m.start] = ctx
            previous = ctx
    return contexts, unsure, used


# ---------------------------------------------------------------- 판정


def _judge(axes: CellAxes, table: Any, ctx: _Context, lex: _Lexicon) -> tuple[list[str], list[str]]:
    """(틀린 축, 판단하지 못한 이유)."""
    wrong: list[str] = []
    review: list[str] = []
    mine = _axis_keys(axes)
    own = set(mine.values())
    names = lex.axes.get(table, {})
    in_table = {k for ks in names.values() for k in ks}

    required = {a: k for a, k in mine.items() if k not in {label_key(g) for g in _GENERIC}}
    unclear = "unit_unclear" in axes.notes
    review += [f"{b}_blank" for b in axes.blanks() if not (b == "unit" and unclear)]
    for axis, key in mine.items():
        kind = "section" if axis == "section" else ("row" if axis.startswith("row") else "column")
        rivals = names.get(axis, frozenset()) - own
        if key in ctx.labels:
            if rivals & ctx.labels:
                review.append(f"{kind}_many")
        elif rivals & ctx.labels:
            wrong.append(kind)
        elif key in ctx.inherited:
            continue
        elif rivals & ctx.inherited:
            wrong.append(kind)
        elif axis in required:
            review.append(f"{kind}_omitted")
    foreign = ctx.labels - in_table
    if foreign:
        (review if own & ctx.labels else wrong).append("other_table" if own & ctx.labels else "row")

    if len(ctx.years) == 1 and axes.year and axes.year not in ctx.years:
        wrong.append("year")

    dims, scale = ctx.unit
    unit = axes.unit
    if dims or scale:
        if unit and not unclear:
            if dims and unit.dim is None:
                review.append("unit_unknown")
            elif dims - {unit.dim}:
                both_money = unit.dim in _CURRENCY and all(d in _CURRENCY or d.endswith("$") for d in dims)
                if axes.unit_scope == "table" and not both_money:
                    review.append("unit_unknown")  # 표 전체 단위는 사람 수나 비율 행에는 맞지 않을 수 있다
                else:
                    wrong.append("unit")
            if (scale or 1) != (unit.scale or 1) and "unit" not in wrong and "unit_unknown" not in review:
                wrong.append("unit")
            if not dims and unit.dim in _CURRENCY | {"%", "%p"}:
                review.append("unit_omitted")
    elif unit and (unit.dim in _CURRENCY | {"%", "%p"} or (unit.scale or 1) != 1):
        p_dims, p_scale = ctx.previous_unit
        if p_dims != ({unit.dim} if unit.dim else set()) or (p_scale or 1) != (unit.scale or 1):
            review.append("unit_omitted")

    review += axes.notes
    review += ctx.problems
    if ctx.unknown:
        review.append("unknown_words")
    return list(dict.fromkeys(wrong)), list(dict.fromkeys(review))


def _could_fit(wrong: Sequence[str], review: Sequence[str]) -> bool:
    """이 칸도 문장에 맞을 수 있나. 이름이 비어 있을 뿐인 칸은 아니라고 말할 수 없다."""
    return not wrong and all(r.endswith("_blank") or r == "unit_unclear" for r in review)


_WHY = {
    "row": "문장이 말하는 항목이 이 칸의 행과 달라요",
    "column": "문장이 말하는 열이 이 칸의 열과 달라요",
    "section": "문장이 말하는 구역이 이 칸의 구역과 달라요",
    "year": "문장이 말하는 연도가 이 칸의 연도와 달라요",
    "unit": "문장에 적힌 단위가 이 칸의 단위와 달라요",
    "row_blank": "칸의 행 이름이 비어 있어요",
    "column_blank": "칸의 열 이름이 비어 있어요",
    "year_blank": "칸의 연도가 비어 있어요",
    "unit_blank": "칸의 단위가 비어 있어요",
    "row_omitted": "문장에 항목 이름이 없어요",
    "column_omitted": "문장에 열 이름이 없어요",
    "section_omitted": "문장에 구역 이름이 없어요",
    "row_many": "한 숫자에 항목이 여러 개 걸려요",
    "column_many": "한 숫자에 열이 여러 개 걸려요",
    "section_many": "한 숫자에 구역이 여러 개 걸려요",
    "other_table": "다른 표의 이름표가 함께 나와요",
    "year_many": "한 숫자에 연도가 여러 개 걸려요",
    "year_relative": "작년·전년이 어느 해인지 알 수 없어요",
    "year_range": "머리글에 연도가 여러 개예요",
    "year_conflict": "행과 열의 연도가 서로 달라요",
    "year_or_value": "연도인지 값인지 알 수 없는 숫자예요",
    "unit_unknown": "이 칸의 단위가 문장의 단위와 같은지 표만으로는 알 수 없어요",
    "unit_unclear": "표에 단위가 여러 가지로 적혀 있어요",
    "unit_omitted": "문장에 단위가 없어요",
    "row_label_blank": "행 이름 칸이 비어 있어요",
    "header_blank": "머리글 칸이 비어 있어요",
    "numbers_joined": "여러 숫자가 나뉘지 않아 어느 말이 어느 숫자에 걸리는지 알 수 없어요",
    "respectively": "'각각'으로 묶인 숫자는 짝을 확인하지 못해요",
    "sign_unclear": "칸의 값은 음수인데 문장에는 부호가 없어요",
    "unknown_words": "표에 없는 말이 있어요",
    "qualified": "숫자 앞뒤에 뜻을 바꾸는 부호가 있어요",
    "question": "묻는 문장이에요",
    "several_cells": "같은 문장에 맞는 다른 값의 칸이 있어요",
    "label_number": "값이 아니라 이름표에만 있는 숫자예요",
}


def check_meaning(
    text: str,
    mentions: Sequence[Mention],
    cells: Mapping[str, tuple[Any, CellAxes, frozenset[str]]],
) -> list[dict[str, Any]]:
    """숫자마다 판정 하나. cells 는 값 칸의 ID → (표, 축, 그 칸의 숫자들)."""
    lex = _lexicon({cid: (table, axes) for cid, (table, axes, _) in cells.items()})
    contexts, unsure, used = _contexts(text, mentions, lex)
    out: list[dict[str, Any]] = []

    def add(m: Mention, verdict: Verdict, cell_id: str | None, reasons: list[str], unknown: Sequence[str] = ()) -> None:
        detail = ", ".join(_WHY[r] + (f"({', '.join(unknown)})" if r == "unknown_words" else "") for r in reasons)
        out.append(
            {
                "verdict": verdict,
                "token": m.token,
                "position": m.start,
                "cell_id": cell_id,
                "reasons": reasons,
                "detail": detail,
            }
        )

    for m in unsure:
        add(m, "REVIEW", None, ["year_or_value"])
    for m in mentions:
        if m.start in used:
            continue
        if m.label_only:
            add(m, "REVIEW", None, ["label_number"])
            continue
        ctx = contexts.get(m.start)
        if not m.cell_ids or ctx is None:
            continue
        judged = [(cid, *_judge(cells[cid][1], cells[cid][0], ctx, lex)) for cid in m.cell_ids]
        clean = next((cid for cid, wrong, review in judged if not wrong and not review), None)
        if clean is not None:
            numbers = cells[clean][2]
            rival = any(
                nums != numbers and _could_fit(*_judge(axes, table, ctx, lex)) for table, axes, nums in cells.values()
            )
            add(m, "REVIEW" if rival else "OK", clean, ["several_cells"] if rival else [])
            continue
        open_ = [(cid, review) for cid, wrong, review in judged if not wrong]
        if open_:
            cid, review = min(open_, key=lambda x: len(x[1]))
            add(m, "REVIEW", cid, review, ctx.unknown)
        else:
            cid, wrong, _ = min(judged, key=lambda x: len(x[1]))
            add(m, "MISMATCH", cid, wrong)
    return sorted(out, key=lambda x: x["position"])


def is_negative(value: str) -> bool:
    n = parse_number(value)
    return n is not None and n.value < Decimal(0)
