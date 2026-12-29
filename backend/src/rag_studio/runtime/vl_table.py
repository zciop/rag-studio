"""Nemotron VL이 읽은 표를 셀로 나누고, 답에 쓰기 전에 모델 없이 확인한다.

셀마다 근거 상태가 하나 붙는다. VERIFIED만 답에 쓴다.
- VERIFIED 값이 같은 쪽 글자 층의 같은 줄에 같은 순서로 있거나 표 안의 계산과 맞고, 연도·단위도 어긋나지 않는다.
- REVIEW   값은 맞지만 연도나 단위를 확인할 글자가 없다. 사람이 본다.
- CONFLICT 값·연도·열 이름·단위가 글자 층이나 계산과 다르다. 양쪽 값을 남긴다.
- REJECTED 줄의 칸 수가 머리글과 달라 어느 열인지 알 수 없다.
- UNKNOWN  견줄 글자 층도 계산도 없다(스캔 쪽).

글자 층에서 찾지 못한 행·열 이름은 어긋났다고 하지 않는다. 연도만은 확인되지 않으면 쓰지 않는다.
모델·네트워크를 부르지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import groupby
from typing import Any, Literal

from .cell_evidence import column_letter, judge_cell
from .number_meaning import Unit, parse_unit
from .table_answer import _years
from .table_audit import audit_table

Status = Literal["confirmed", "held", "unconfirmed"]
EvidenceState = Literal["VERIFIED", "REVIEW", "CONFLICT", "REJECTED", "UNKNOWN"]
BASIS = "vision_unconfirmed"
MAX_TITLE = 80
UNIT_REACH = 6  # 표 바로 위로 볼 단위 줄의 거리
_HELD_STATE: dict[str, EvidenceState] = {
    "row_width": "REJECTED",
    "header_unconfirmed": "REVIEW",
    "owner_unconfirmed": "REVIEW",
    "unit_unconfirmed": "REVIEW",
}

_NUM = re.compile(r"(?P<sign>(?<![\w)])(?:[-−]|[△▲]\s?|\()[$€£¥₩]?\s?)?(?P<n>\d[\d,]*(?:\.\d+)?)(?P<close>\s?%?\s?\))?")
_MONEY = re.compile(r"[$€£¥₩]")
_PERCENT = re.compile(r"\s?(%\s?(?:p(?![a-z])|포인트)|%)", re.I)
_SAYS_PERCENT = re.compile(r"%|percent|퍼센트|[률율](?![가-힣])|비중|\brates?\b|\bmargins?\b|\bshares?\b", re.I)


def evidence_state(status: Status, why: str) -> EvidenceState:
    if status == "confirmed":
        return "VERIFIED"
    return "UNKNOWN" if status == "unconfirmed" else _HELD_STATE.get(why, "CONFLICT")


def clean(text: Any) -> str:
    """행 형식의 구분 기호를 깨지 않는 한 줄 글."""
    t = " ".join(unicodedata.normalize("NFC", str(text or "")).split())
    return t.replace("|", "¦")


def _numbers(text: str) -> list[str]:
    """글에 나온 수. 음수 표시(-, △, 괄호)는 값의 일부다."""
    out = []
    for m in _NUM.finditer(unicodedata.normalize("NFKC", text)):
        sign = m["sign"] or ""
        minus = bool(sign) and (not sign.startswith("(") or bool(m["close"]))
        out.append(("-" if minus else "") + m["n"].replace(",", "").rstrip("."))
    return out


def _value(cell: str) -> str | None:
    """칸 하나의 수. 수가 없거나 둘 이상이면 None."""
    got = _numbers(cell)
    return got[0] if len(got) == 1 else None


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W\d_]{2,}", unicodedata.normalize("NFKC", text).casefold())}


def _loose(text: str) -> str:
    """띄어쓰기가 달라도 같은 이름을 찾는 정규식."""
    return r"\s*".join(re.escape(ch) for ch in "".join(text.split()))


def _percents(text: str) -> list[str]:
    """수마다 뒤에 붙은 퍼센트 표시: '', '%', '%p'. _numbers와 순서가 같다."""
    t = unicodedata.normalize("NFKC", text)
    out = []
    for m in _NUM.finditer(t):
        found = _PERCENT.match(t, m.end("n"))
        out.append("" if found is None else "%" if found[1] == "%" else "%p")
    return out


@dataclass(frozen=True)
class _Line:
    text: str
    numbers: list[str]
    words: set[str]
    percents: list[str]


def _label(row: Sequence[str]) -> str:
    return unicodedata.normalize("NFKC", row[0]).casefold().strip()


def _named(label: str, line: _Line) -> bool:
    """줄이 정확히 이 행 이름으로 시작하고 바로 값이 이어지는지. '매출'은 '매출 총이익 50'에 맞지 않는다.

    '간선 > 101'의 상위 이름은 글자 층의 줄에 있을 수도 없을 수도 있다."""
    *parents, leaf = [x.strip() for x in label.split(" > ")]
    end = r"(?![\d.,]*\d)" if leaf[-1:].isdigit() else ""
    above = "".join(rf"(?:{_loose(p)}\W+)?" for p in parents if p)
    pattern = rf"\W*(?:\d{{1,2}}\s+)?{above}{_loose(leaf)}{end}(?=[\W_]*(?:\d|$))"
    return bool(leaf) and re.match(pattern, line.text) is not None


def _line_checks(
    row: Sequence[str],
    lines: Sequence[_Line],
    owned: Mapping[int, set[str]],
    heads: Sequence[str] = (),
    turn: tuple[int, int] = (0, 1),
) -> tuple[dict[int, bool], int | None]:
    """글자 층에서 이 줄을 찾아 칸마다 같은 순서로 있는지 본다. (칸별 결과, 줄 번호). 줄을 찾지 못하면 빈 dict.

    heads는 열 이름, turn은 이름이 같은 행 가운데 몇 번째인지와 모두 몇인지다."""
    cells = [(c, v) for c, cell in enumerate(row) if c and (v := _value(cell)) is not None]
    if not cells:
        return {}, None
    label = _label(row)
    words = _words(label.split(" > ")[-1])  # 글자 층의 줄에는 상위 행 이름이 없을 수 있다
    want = [v for _, v in cells]
    near = [i for i, names in owned.items() if label in names]
    if turn[1] > 1 and len(near) == turn[1]:
        near = [near[turn[0]]]  # '소계'가 두 번 나오면 위에서부터 차례로 짝짓는다
    exact = bool(near)
    if not exact and label and not words:
        return {}, None  # '남'이나 '101'처럼 짧은 이름은 정확히 그 이름의 줄이 있어야 한다
    if not exact:  # 다른 행의 이름과 정확히 맞는 줄은 빌리지 않는다
        near = [i for i, x in enumerate(lines) if words <= x.words and i not in owned]
    best: tuple[int, dict[int, int], int] | None = None
    for i in near:
        blocks = SequenceMatcher(None, want, lines[i].numbers, autojunk=False).get_matching_blocks()
        hit = {b.a + k: b.b + k for b in blocks for k in range(b.size)}
        if best is None or len(hit) > best[0]:
            best = (len(hit), hit, i)
    if best is None:
        return {}, None
    # 절반도 겹치지 않으면 다른 줄이거나 글자 층이 통째로 깨진 줄이다. 어긋났다고 말할 근거가 없다.
    # 다만 이름이 정확히 같은 줄이 하나뿐이고 칸 수도 같으면 값이 다른 것이다.
    if best[0] * 2 < len(want) and not (exact and len(near) == 1 and len(lines[best[2]].numbers) == len(want)):
        return {}, None
    line = lines[best[2]]
    money = set(_MONEY.findall(line.text))

    def same_mark(c: int, at: int) -> bool:
        """퍼센트 표시도 값의 일부다. 한쪽에만 있으면 행이나 열 이름이 비율이라고 말할 때만 같은 값으로 본다."""
        own, real = _percents(row[c])[0], line.percents[at]
        if not own and c + 1 < len(row) and row[c + 1].lstrip().startswith("%"):
            own = "%"  # 표시만 옆 칸에 따로 있는 표
        if own == real:
            return True
        return not (own and real) and bool(_SAYS_PERCENT.search(f"{row[0]} {heads[c] if c < len(heads) else ''}"))

    return {
        c: i in best[1]
        and not (money and (own := set(_MONEY.findall(row[c]))) and not own & money)
        and same_mark(c, best[1][i])
        for i, (c, _) in enumerate(cells)
    }, best[2]


# ---------------------------------------------------------------- 머리글과 단위

_YEAR_WORD = re.compile(
    r"(?:fy\s?['’]?)?(?:19|20)\d\d(?:\s?[/–-]\s?\d\d(?:\d\d)?)?\s?(?:년도|년)?(?![^\W\d_])|fy\s?['’]?\d\d", re.I
)
_HEADER_WORDS = {"구분", "단위", "항목", "년도", "연도"}


def _in_order(values: Iterable[int]) -> list[int]:
    return [k for k, _ in groupby(values)]


def _header_runs(header: Sequence[Sequence[str]], unit: str, lines: Sequence[_Line]) -> list[tuple[int, int]]:
    """표 머리글의 말만 있는 줄이 이어진 구간. '2024 and 2025 results' 같은 제목 문장은 열 순서의 근거가 아니다."""
    said = unicodedata.normalize("NFKC", " ".join(x for r in header for x in r) + " " + unit).casefold()
    known, numbers = _words(_YEAR_WORD.sub(" ", said)) | _HEADER_WORDS, set(_numbers(_YEAR_WORD.sub(" ", said)))
    out: list[tuple[int, int]] = []
    for i, line in enumerate(lines):
        rest = _YEAR_WORD.sub(" ", line.text)
        said_something = re.search(r"[^\W\d_]", rest) is not None or bool(_years(line.text))
        if not said_something or not _words(rest) <= known or not set(_numbers(rest)) <= numbers:
            continue
        if out and out[-1][1] == i:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return out


Problem = tuple[str, str, str | None]  # 이유, 읽은 값, 원문 값


def _year_problems(header: Sequence[Sequence[str]], width: int, seen: list[int], below: bool) -> dict[int, Problem]:
    """연도가 적힌 열마다 글자 층의 연도와 순서가 같은지 본다. seen은 표에 가장 가까운 머리글의 연도다."""
    read: dict[int, int] = {}
    for c in range(1, width):
        found = _years(unicodedata.normalize("NFKC", " ".join(r[c] for r in header if c < len(r))))
        if found:
            read[c] = found[-1][2]
    if not read:
        return {}
    place: dict[int, int] = {}
    order: list[int] = []
    for c, year in read.items():
        if not order or order[-1] != year:
            order.append(year)
        place[c] = len(order) - 1
    if order == seen:
        return {}
    out: dict[int, Problem] = {}
    for c, year in read.items():
        if seen and not below and len(order) == len(seen):
            if seen[place[c]] != year:
                out[c] = ("header_conflict", str(year), str(seen[place[c]]))
        elif seen and not below and year not in seen:
            out[c] = ("header_conflict", str(year), ", ".join(map(str, seen)))
        else:
            out[c] = ("header_unconfirmed", str(year), ", ".join(map(str, seen)) or None)
    return out


def _name_problems(header: Sequence[Sequence[str]], lines: Sequence[_Line]) -> dict[int, Problem]:
    """한 줄에 함께 있는 열 이름의 순서가 읽은 순서와 다르면 어긋난 열. 찾지 못한 이름은 판단하지 않는다.

    여러 열을 묶은 이름('상류 상류 하류 하류')은 글자 층에 한 번만 나오므로 이어진 것을 하나로 본다."""
    out: dict[int, Problem] = {}
    for row in header:
        groups: list[tuple[str, list[int]]] = []
        for c, name in enumerate(row):
            if c == 0 or not name or _years(name):
                continue
            if groups and groups[-1][0] == name and groups[-1][1][-1] == c - 1:
                groups[-1][1].append(c)
            else:
                groups.append((name, [c]))
        times = Counter(name for name, _ in groups)
        for line in lines:
            at: list[tuple[int, str]] = []
            for name in times:
                key = _loose(unicodedata.normalize("NFKC", name).casefold())
                hits = [m.start() for m in re.finditer(rf"(?<!\w){key}(?!\w)", line.text)]
                if len(hits) == times[name]:  # 줄에 나온 횟수가 다르면 어느 자리인지 알 수 없다
                    at.extend((x, name) for x in hits)
            there = {name for _, name in at}
            read = [(name, columns) for name, columns in groups if name in there]
            for (name, columns), (_, real) in zip(read, sorted(at), strict=True):
                if name != real:
                    out.update({c: ("header_conflict", name, real) for c in columns})
    return out


def _owner_problems(
    rows: Sequence[tuple[int, Sequence[str]]], at_line: Mapping[int, int], lines: Sequence[_Line]
) -> dict[int, Problem]:
    """'영남 > 부산'처럼 합쳐진 칸에서 온 상위 이름이 원문과 맞는지. (행 → 어긋난 점)

    원문의 묶음 이름은 대개 첫 줄에 한 번만 적힌다. 같은 줄이나 위로 가장 가까운 묶음 이름이 읽은 이름이면 맞다.
    같은 줄에 다른 이름이 있으면 어긋난 것이고, 위쪽에만 있으면 어디까지 덮는지 알 수 없어 사람에게 넘긴다.
    원문에 없는 이름은 판단하지 않는다."""
    paths = {r: _label(row).split(" > ") for r, row in rows if r in at_line}
    if not any(len(p) > 1 for p in paths.values()):
        return {}
    first, last = min(at_line.values()), max(at_line.values())
    leaves = {p[-1] for p in paths.values()}
    out: dict[int, Problem] = {}
    for level in range(max(map(len, paths.values())) - 1):
        names = {p[level] for p in paths.values() if len(p) > level + 1 and p[level]}
        if names & leaves:
            continue  # 묶음 이름과 행 이름이 같으면 글자만으로 가릴 수 없다
        there: dict[int, set[str]] = {}
        for i in range(max(0, first - 1), last + 1):
            lead = re.split(r"(?<![^\W\d_])\d", lines[i].text, maxsplit=1)[0]
            hit = {n for n in names if re.search(rf"(?<!\w){_loose(n)}(?!\w)", lead)}
            if hit:
                there[i] = hit
        known = set().union(*there.values()) if there else set()
        for r, path in paths.items():
            if r in out or len(path) <= level + 1 or path[level] not in known:
                continue
            own = there.get(at_line[r])
            above = next((there[i] for i in range(at_line[r], -1, -1) if len(there.get(i, ())) == 1), None)
            if own and path[level] not in own:
                out[r] = ("header_conflict", path[level], ", ".join(sorted(own)))
            elif not own and (above is None or path[level] not in above):
                out[r] = ("owner_unconfirmed", path[level], None)
    return out


def _repeated_columns(header: Sequence[Sequence[str]], width: int) -> dict[int, Problem]:
    """여러 줄 머리글을 모두 읽은 이름이 같은 열. 합쳐진 위 칸의 너비를 잘못 읽었을 때 생긴다."""
    if len(header) < 2:
        return {}
    names = {c: tuple(r[c] if c < len(r) else "" for r in header) for c in range(1, width)}
    times = Counter(n for n in names.values() if all(n) and len(set(n)) > 1)
    return {c: ("header_unconfirmed", " ".join(n), None) for c, n in names.items() if times[n] > 1}


_UNIT_LINE = re.compile(
    r"단위\s*[:：]?\s*([^)\]\n]+)|[(\[]\s*((?:in\s+)?[^()\[\]]*(?:thousands?|millions?|billions?)[^()\[\]]*)[)\]]"
)


def unit_line(text: str) -> tuple[str, bool]:
    """줄에 적힌 표 단위와, 그 줄에 단위만 있는지. 단위가 없으면 ('', False). '매출 (단위: 억원)'은 ('억원', False)."""
    t = unicodedata.normalize("NFKC", text).strip()
    low = t.lower()
    found = _UNIT_LINE.search(low)
    if found is None or len(low) != len(t):
        return "", False
    at = 1 if found[1] else 2
    core = re.sub(r"^units?\s*:?\s*", "", t[found.start(at) : found.end(at)].strip(), flags=re.I)
    if parse_unit(core) is None:
        return "", False
    return core, not re.sub(r"[\s()\[\]]", "", t[: found.start()] + t[found.end() :])


def _same_unit(a: Unit, b: Unit) -> bool:
    return (a.dim is None or b.dim is None or a.dim == b.dim) and (a.scale or 1) == (b.scale or 1)


def _unit_problem(unit: str, header: Sequence[Sequence[str]], lines: Sequence[_Line], start: int) -> Problem | None:
    """읽은 표 단위를 표 바로 위의 단위 줄과 견준다."""
    text = unicodedata.normalize("NFKC", unit).casefold()
    core = (m[1] or m[2]).strip() if (m := _UNIT_LINE.search(text)) else text.strip(" ()[]")
    said = [(i, (m[1] or m[2]).strip()) for i, x in enumerate(lines[:start]) for m in _UNIT_LINE.finditer(x.text)]
    if not core:
        heads = "".join("".join(r) for r in header).casefold()
        if said and start - said[-1][0] <= UNIT_REACH and "".join(said[-1][1].split()) not in "".join(heads.split()):
            return ("unit_unconfirmed", "", said[-1][1])
        return None
    mine = parse_unit(core)
    if said:
        real = parse_unit(said[-1][1])
        if mine and real and not _same_unit(mine, real):
            return ("unit_conflict", core, said[-1][1])
        if (mine and real) or "".join(core.split()) in "".join(said[-1][1].split()):
            return None
    elif "".join(core.split()) in "".join("".join(x.text.split()) for x in lines):
        return None
    return ("unit_unconfirmed", core, said[-1][1] if said else None)


def _addresses(node: Any) -> Iterable[str]:
    if isinstance(node, Mapping):
        if isinstance(node.get("address"), str):
            yield node["address"]
        for v in node.values():
            yield from _addresses(v)
    elif isinstance(node, list):
        for v in node:
            yield from _addresses(v)


def examine(
    header: Sequence[Sequence[str]], rows: Sequence[Sequence[str]], page_text: str, unit: str | None = None
) -> dict[tuple[int, int], tuple[Status, str, dict[str, Any] | None]]:
    """(행, 열)마다 (상태, 이유, 어긋난 양쪽 값). 행·열은 머리글을 포함한 격자에서 0부터 센다. 수가 든 칸만 판정한다.

    unit이 None이면 단위를 보지 않는다."""
    grid = [list(r) for r in (*header, *rows)]
    start, width = len(header), max((len(r) for r in header), default=0)
    lines = [
        _Line(t, _numbers(t), _words(t), _percents(t))
        for x in page_text.splitlines()
        if (t := unicodedata.normalize("NFKC", x).casefold().strip())
    ]
    labels = {_label(r) for r in grid[start:] if r and r[0]}
    owned = {i: names for i, x in enumerate(lines) if x.numbers and (names := {n for n in labels if _named(n, x)})}
    out: dict[tuple[int, int], tuple[Status, str]] = {}
    notes: dict[tuple[int, int], dict[str, Any]] = {}
    anchors: list[int] = []
    printed: dict[int, int] = {}  # 글자 층에서 줄을 찾은 행과 그 줄
    heads = [" ".join(r[c] for r in header if c < len(r)) for c in range(width)]
    names = Counter(_label(r) for r in grid[start:] if r)
    turns: Counter[str] = Counter()
    for r, row in enumerate(grid[start:], start):
        label = _label(row)
        found, at_line = _line_checks(row, lines, owned, heads, (turns[label], names[label]))
        turns[label] += 1
        if at_line is not None:
            anchors.append(at_line)
            printed[r] = at_line
        for c, cell in enumerate(row):
            if c == 0 or not _numbers(cell):
                continue
            if width and len(row) != width:
                out[(r, c)] = ("held", "row_width")
            elif c in found:
                out[(r, c)] = ("confirmed", "text_layer") if found[c] else ("held", "text_layer_conflict")
                if not found[c] and at_line is not None:
                    notes[(r, c)] = {"kind": "text_layer_conflict", "read": cell, "source": lines[at_line].text[:200]}
            else:
                out[(r, c)] = ("unconfirmed", "no_text_layer")
    at = {f"{column_letter(c + 1)}{r + 1}": (r, c) for r, c in out}
    checks = audit_table(grid)["checks"]
    for wanted, status in (("PASS", "confirmed"), ("MISMATCH", "held")):  # 맞지 않는 계산이 이긴다
        for one in checks:
            if one["status"] != wanted:
                continue
            for address in _addresses(one["evidence"]):
                key = at.get(address)
                if key is None or (status == "confirmed" and out[key][0] == "held"):
                    continue
                if out[key][1] == "text_layer":
                    continue  # 원문 글자와 같은 값이다. 원문 표 자체가 안 맞는 것이라 모델 탓이 아니다
                out[key] = (status, "arithmetic")  # type: ignore[assignment]

    first = min(anchors, default=0)
    runs = _header_runs(header, unit or "", lines) if anchors else []
    above = [x for x in runs if x[0] < first]
    dated = [x for x in runs if any(_years(line.text) for line in lines[x[0] : x[1]])]
    near = next((x for x in reversed(dated) if x[0] < first), None) or next(iter(dated), None)
    seen = _in_order(y for x in lines[slice(*near)] for _, _, y in _years(x.text)) if near else []
    columns = _year_problems(header, width, seen, below=near is not None and near[0] >= first)
    if above:
        columns = _name_problems(header, lines[slice(*above[-1])]) | columns
    columns = _repeated_columns(header, width) | columns
    owners = _owner_problems(list(enumerate(grid[start:], start)), printed, lines)
    whole = _unit_problem(unit, header, lines, first) if anchors and unit is not None else None
    for key, (status, why) in out.items():
        r, c = key
        found_problems = [x for x in (columns.get(c), owners.get(r), whole) if x]
        if r not in printed and _years(unicodedata.normalize("NFKC", grid[r][0])):
            found_problems.append(("header_unconfirmed", grid[r][0], None))  # 행에 적힌 연도도 견줄 글자가 없다
        for kind, read, source in sorted(found_problems, key=lambda x: not x[0].endswith("_conflict")):
            if why == "row_width" or (status == "held" and _HELD_STATE.get(why) != "REVIEW"):
                break
            if kind.endswith("_conflict") or status == "confirmed":
                status, why = "held", kind
                out[key] = (status, why)
                if kind != "owner_unconfirmed":  # 원문과 다르다는 증거가 없으므로 사람이 원본을 보고 정할 수 있다
                    notes[key] = {"kind": kind, "read": read, "source": source}
                break
    return {key: (*got, notes.get(key)) for key, got in out.items()}


def check(header: Sequence[Sequence[str]], rows: Sequence[Sequence[str]], page_text: str) -> dict[tuple[int, int], Any]:
    """(행, 열)마다 (상태, 이유)."""
    return {key: got[:2] for key, got in examine(header, rows, page_text).items()}


def _join_labels(grid: Sequence[Sequence[str]], n: int) -> list[list[str]]:
    return [[" > ".join(dict.fromkeys(x for x in row[:n] if x)), *row[n:]] for row in grid]


def row_blocks(
    *,
    page: int,
    number: int,
    title: str,
    unit: str,
    header: Sequence[Sequence[str]],
    rows: Sequence[Sequence[str]],
    page_text: str = "",
    label_columns: int = 1,
) -> list[tuple[str, dict[str, Any]]]:
    """표 하나를 엑셀 표와 같은 행 글과 셀 근거로 바꾼다. 표 계산(table_answer)이 그대로 읽는다."""
    header = [[clean(c) for c in r] for r in header if any(clean(c) for c in r)]
    rows = [[clean(c) for c in r] for r in rows if any(clean(c) for c in r)]
    if label_columns > 1:  # 행 이름이 여러 열이면 '간선 > 101'처럼 한 칸으로 모은다
        header, rows = _join_labels(header, label_columns), _join_labels(rows, label_columns)
    status = examine(header, rows, page_text, unit)
    name = clean(title).replace(" / 행 ", " ")[:MAX_TITLE].strip()
    sheet = f"{page}쪽 표{number}" + (f" {name}" if name else "")
    width = max((len(r) for r in (*header, *rows)), default=0)
    heads = [
        " ".join(dict.fromkeys(r[c] for r in header if c < len(r) and r[c])).replace("): ", ") ") for c in range(width)
    ]
    out: list[tuple[str, dict[str, Any]]] = []
    if clean(unit):  # 표 전체의 단위. 엑셀 표의 '(단위: 백만원)' 줄과 같은 자리다
        text = unit if "단위" in unit else f"(단위: {clean(unit)})"
        out.append((f"시트 {sheet} / 행 1 | A1 (단위): {clean(text)}", {"sheet": sheet, "row": 1, "cells": []}))
    shift = 2  # 단위가 없어도 자리를 비워 두어 주소가 단위 유무에 따라 바뀌지 않게 한다
    for r, row in enumerate([*header, *rows]):
        row_no, parts, cells = r + shift, [], []
        for c, value in enumerate(row):
            if not value:
                continue
            address = f"{column_letter(c + 1)}{row_no}"
            field = heads[c] or column_letter(c + 1)
            part = f"{address} ({field}): {value}"
            parts.append(part)
            if (r, c) not in status:
                continue
            state, why, conflict = status[(r, c)]
            ok = state == "confirmed"
            ev = judge_cell(
                row=row_no,
                col=c + 1,
                sheet=sheet,
                address=address,
                field=field[:200],
                value=value,
                confidence=1.0 if ok else None,
                verified=ok,
                value_basis=BASIS if state == "unconfirmed" else "literal",
            )
            extra = {"check": why, "evidence_state": evidence_state(state, why)}
            cells.append(
                {**ev, "address": address, "part": part, **extra, **({"conflict": conflict} if conflict else {})}
            )
        if parts:
            out.append(
                (f"시트 {sheet} / 행 {row_no} | " + " | ".join(parts), {"sheet": sheet, "row": row_no, "cells": cells})
            )
    return out
