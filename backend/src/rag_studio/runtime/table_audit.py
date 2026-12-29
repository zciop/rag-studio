"""표 내부 산술 항등식 감사(M26)와 잘린 표 알람(M28) — 오프라인·결정론.

정답지(gold cell)가 없는 새 표에서도 표가 스스로 말하는 산술 관계로 파서·VL 오독을 잡는다.
- total_sum:   합계 행 = 세부 행 합
- growth_rate: 증감률 = (올해 − 작년) / 작년
- share_sum:   비중 합 = 100% (비율 스케일 표는 1)

각 검사는 PASS / MISMATCH / SKIPPED 와 근거 행·수식·차이값을 돌려준다. 모델·네트워크를 부르지 않는다.
허용 오차 기본값은 표에 적힌 소수 자리에서 오는 반올림 오차의 최대치다(옵션 tolerance 로 덮어쓴다).

truncation_alarm 은 continued/계속 경계 표시, 행 번호 시퀀스 누락, 표 조각 사이의 열 수 변화를 알린다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from .cell_evidence import column_letter

CheckStatus = Literal["PASS", "MISMATCH", "SKIPPED"]
AuditStatus = Literal["PASS", "MISMATCH", "SKIPPED"]
SummaryStatus = Literal["PASS", "MISMATCH", "SKIPPED"]

# ---------------------------------------------------------------- 숫자 읽기

_DASH_CELLS = frozenset({"-", "–", "—", "−", "―", "…", "...", "·"})
_FOOTNOTE_TAIL = re.compile(r"(?:\s*[*†‡§¶]+\s*|\s*\([A-Za-z]{1,2}\)\s*|\s*\((?:[ivx]{1,4}|\d{1,2})\)\s*)$")
_PERCENT_TAIL = re.compile(r"\s*(?:%|％|percent|퍼센트)\s*$", re.I)
_CURRENCY_HEAD = re.compile(r"^(?:US\$|USD|KRW|EUR|￦|₩|\$|€|£|¥)\s*", re.I)
_CORE_UNIT = re.compile(
    r"^(?P<num>(?:\d{1,3}(?:[,\u00a0 ]\d{3})+|\d+)(?:\.\d+)?|\.\d+)\s*(?P<unit>[A-Za-z가-힣%％]+)?$"
)
_UNIT_WORDS = frozenset(
    {
        "원",
        "천원",
        "백만원",
        "억원",
        "조원",
        "명",
        "개",
        "건",
        "개소",
        "회",
        "배",
        "달러",
        "불",
        "점",
        "pt",
        "bp",
        "mwh",
        "gwh",
        "kwh",
        "usd",
        "krw",
        "eur",
        "million",
        "billion",
        "thousand",
        "mn",
        "bn",
        "m",
        "k",
        "x",
        "t",
        "kg",
        "g",
        "l",
        "km",
        "m2",
        "㎡",
        "톤",
        "시간",
        "분",
        "초",
        "percent",
        "퍼센트",
    }
)


@dataclass(frozen=True)
class Number:
    """표 칸에서 읽은 수 하나. percent 는 % 표시 여부, decimals 는 적힌 소수 자리."""

    value: Decimal
    percent: bool
    decimals: int
    text: str
    dash_zero: bool = False


def _norm(text: Any) -> str:
    if text is None:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(text)).split())


def parse_number(text: Any) -> Number | None:
    """칸 전체가 수일 때만 읽는다. (1,234)·△1,234·-1,234 는 음수, 25% 는 percent=True."""
    if text is None:
        return None
    raw = unicodedata.normalize("NFKC", str(text)).strip()
    if not raw:
        return None
    t = raw.replace("−", "-").replace("–", "-").replace("—", "-").replace("―", "-")
    percent = False
    neg = False
    inner_neg = False
    if t.startswith("(") and t.endswith(")") and len(t) > 2:
        t = t[1:-1].strip()
        inner_neg = True
    for _ in range(2):
        t = _FOOTNOTE_TAIL.sub("", t).strip()
    if _PERCENT_TAIL.search(t):
        percent = True
        t = _PERCENT_TAIL.sub("", t, count=1).strip()
        for _ in range(2):
            t = _FOOTNOTE_TAIL.sub("", t).strip()
    if t[:1] in ("△", "▲"):
        neg = True
        t = t[1:].strip()
    # 통화 기호와 부호는 어느 순서로 와도 된다(-$1,234, $-1,234).
    while t:
        if t[0] in "-+":
            if t[0] == "-":
                neg = True
            t = t[1:].strip()
            continue
        mcur = _CURRENCY_HEAD.match(t)
        if mcur and mcur.group():
            t = t[mcur.end() :].strip()
            continue
        break
    m = _CORE_UNIT.fullmatch(t)
    if not m:
        return None
    unit = (m["unit"] or "").strip()
    if unit:
        low = unit.lower()
        if unit in ("%", "％") or low in ("percent", "퍼센트"):
            percent = True
        elif low not in _UNIT_WORDS:
            return None
    core = m["num"].replace(",", "").replace("\u00a0", "").replace(" ", "")
    try:
        value = Decimal(core)
    except InvalidOperation:
        return None
    if inner_neg or neg:
        value = -value
    decimals = len(core.split(".", 1)[1]) if "." in core else 0
    return Number(value=value, percent=percent, decimals=decimals, text=raw)


def _is_dash(text: str) -> bool:
    return _norm(text) in _DASH_CELLS


def _cell_number(text: str, *, dash_as_zero: bool) -> Number | None:
    if not _norm(text):
        return None
    if _is_dash(text):
        return Number(Decimal(0), False, 0, _norm(text), dash_zero=True) if dash_as_zero else None
    return parse_number(text)


def _half_unit(n: Number) -> Decimal:
    """적힌 소수 자리에서 오는 최대 반올림 오차."""
    if n.dash_zero:
        return Decimal(0)
    return Decimal(5) * (Decimal(10) ** -(n.decimals + 1))


def _fmt(value: Decimal) -> str:
    if value == 0:
        return "0"
    s = format(value, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _fmt_round(value: Decimal, places: int = 4) -> str:
    quant = Decimal(1).scaleb(-places)
    return _fmt(value.quantize(quant))


# ---------------------------------------------------------------- 표 읽기 도우미

_YEAR4 = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_FY_YEAR = re.compile(r"(?i)\bFY\s?['’]?(\d{2}|\d{4})\b|\b['’](\d{2})\b")
_TOTAL_GENERIC = re.compile(
    r"^(?:grand\s+)?totals?$|^(?:sub[\s\-]?)?total$|^(?:합\s*계|총\s*계|소\s*계|계|총\s*합|합계액|소계액|총계액|합)$",
    re.I,
)
_TOTAL_NAMED = re.compile(
    r"^(?:(?:grand|sub[\s\-]?)?total)\s+(?P<en>.+)$|^(?P<ko>.+?)\s*(?:합\s*계|총\s*계|소\s*계)(?:액)?$",
    re.I,
)
_STOPWORDS = frozenset({"and", "of", "the", "for", "및", "의", "와", "과"})

_RATE_KO = (
    "증감률",
    "증감율",
    "증가율",
    "성장률",
    "변동률",
    "변화율",
    "증감비",
    "증감 비",
    "전년비",
    "전년동기비",
    "전년 동기비",
)
_RATE_EN = re.compile(
    r"\b(?:yoy|percent(?:age)?\s+change|%\s*change|change\s*\(%\)|growth\s+rate|growth\s*\(%\)"
    r"|rate\s+of\s+change|increase\s+rate|decrease\s+rate|annual\s+growth)\b"
)
_SHARE_KO = ("비중", "구성비", "점유율", "구성율")
_SHARE_EN = re.compile(
    r"\b(?:shares?|proportion|composition|mix|weights?|percent(?:age)?\s+of\s+total|%\s+of\s+total)\b",
)


def _grid(rows: Sequence[Sequence[Any]] | None) -> tuple[list[list[str]], int]:
    out: list[list[str]] = []
    for row in rows or []:
        if isinstance(row, (str, bytes)):
            out.append([_norm(row)])
        else:
            out.append([_norm(cell) for cell in row])
    width = max((len(r) for r in out), default=0)
    return [r + [""] * (width - len(r)) for r in out], width


def _year_like(n: Number) -> bool:
    """연도처럼 보이는 수(네 자리, 쉼표·소수·% 없음). '1,900' 같은 금액은 연도가 아니다."""
    if n.percent or n.decimals != 0:
        return False
    raw = n.text.strip()
    if "," in raw or " " in raw or "\u00a0" in raw:
        return False
    return bool(re.fullmatch(r"(?:19|20)\d{2}", raw))


def _year_of(text: str) -> int | None:
    t = _norm(text)
    years = {int(m.group(1)) for m in _YEAR4.finditer(t)}
    if len(years) == 1:
        return next(iter(years))
    if len(years) > 1:
        return None  # "2023-2024" 같은 기간 범위는 연도 열 이름으로 쓰지 않는다
    m = _FY_YEAR.search(t)
    if m:
        raw = m.group(1) or m.group(2)
        year = int(raw)
        return 2000 + year if year < 100 else year
    return None


def _row_is_data(row: Sequence[str]) -> bool:
    """연도가 아닌 수(값)나 '-' 자리표시가 하나라도 있는 행. 머리글·구역 제목 행과 가른다."""
    for cell in row:
        if _is_dash(cell):
            return True
        n = parse_number(cell)
        if n is not None and not _year_like(n):
            return True
    return False


def _row_label(row: Sequence[str]) -> str:
    for cell in row:
        if not cell:
            continue
        n = parse_number(cell)
        if n is None or _year_like(n):
            return cell
    return ""


def _data_start(rows: Sequence[Sequence[str]]) -> int:
    for i, row in enumerate(rows):
        if _row_is_data(row):
            return i
    return len(rows)


def _clean_label(label: str) -> str:
    t = _norm(label).rstrip(":：").strip()
    t = re.sub(r"\s*\([^()]*\)\s*$", "", t).strip()
    return t


def _total_noun(label: str) -> str | None:
    """합계 행이면 '' (일반 합계) 또는 대상 이름(예: 'Total assets'→'assets'), 아니면 None."""
    t = _clean_label(label)
    if not t:
        return None
    if _TOTAL_GENERIC.fullmatch(t):
        return ""
    m = _TOTAL_NAMED.fullmatch(t)
    if m:
        noun = (m.group("en") or m.group("ko") or "").strip()
        if noun:
            return noun
    return None


def _is_rate_label(label: str) -> bool:
    t = _norm(label).lower()
    if any(k in t for k in _RATE_KO):
        return True
    if _RATE_EN.search(t):
        return True
    return ("%" in t or "％" in t) and any(w in t for w in ("변화", "증감", "증가", "growth", "change", "yoy"))


def _label_means_percent(label: str) -> bool:
    t = _norm(label).lower()
    return "%" in t or "％" in t or "percent" in t or "률" in t or "율" in t or "rate" in t or "yoy" in t


def _is_share_label(label: str) -> bool:
    t = _norm(label).lower()
    if any(k in t for k in _SHARE_KO):
        return True
    return bool(_SHARE_EN.search(t))


def _cell_info(rows: Sequence[Sequence[str]], r: int, c: int, n: Number | None = None) -> dict[str, Any]:
    return {
        "address": f"{column_letter(c + 1)}{r + 1}",
        "row": r + 1,
        "col": c + 1,
        "label": _row_label(rows[r]),
        "text": rows[r][c],
        "value": _fmt(n.value) if n is not None else None,
    }


def _check(
    check: str,
    status: CheckStatus,
    *,
    formula: str = "",
    expected: Decimal | None = None,
    actual: Decimal | None = None,
    difference: Decimal | None = None,
    tolerance: Decimal | None = None,
    evidence: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "check": check,
        "status": status,
        "formula": formula,
        "expected": _fmt_round(expected) if expected is not None else None,
        "actual": _fmt(actual) if actual is not None else None,
        "difference": _fmt_round(difference) if difference is not None else None,
        "tolerance": _fmt_round(tolerance) if tolerance is not None else None,
        "evidence": evidence or {},
    }
    if reason is not None:
        out["reason"] = reason
    return out


def _skipped(check: str, reason: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return _check(check, "SKIPPED", evidence=evidence, reason=reason)


# ---------------------------------------------------------------- ① 합계 행 = 세부 행 합


def _summed_rows(
    rows: Sequence[Sequence[str]],
    data_start: int,
    totals: Sequence[int],
    default: list[int],
    total_cells: Mapping[int, Number],
    tolerance: Decimal | None,
    dash_as_zero: bool,
) -> list[int]:
    """이 합계 행이 더한 행. 소계가 여럿인 표는 앞 소계를 다시 더하지 않는다.

    보통은 앞 합계 행부터 바로 윗줄까지다. 합계가 둘 이상이면 (1) 앞 합계 뒤의 줄, (2) 소계들과 어디에도 들지 않은 줄,
    (3) 소계를 뺀 모든 세부 줄도 본다. 줄 전체에서 더 많은 열이 맞을 때만 바꾸고, 같으면 처음 것을 그대로 쓴다."""
    r, before = totals[-1], list(totals[:-1])
    if not before:
        return default
    data = [i for i in range(data_start, r) if _row_is_data(rows[i])]
    details = [i for i in data if i not in before]
    choices = [
        default,
        [i for i in details if i > before[-1]],
        [i for i in data if i in before or i > before[-1]],
        details,
    ]

    def matched(terms: list[int]) -> int:
        count = 0
        for c, total in total_cells.items():
            found = [_cell_number(rows[i][c], dash_as_zero=dash_as_zero) for i in terms]
            numbers = [n for n in found if n is not None and not _year_like(n)]
            if not terms or len(numbers) < len(terms):
                continue
            slack = tolerance if tolerance is not None else sum(map(_half_unit, [*numbers, total]), Decimal(0))
            count += abs(total.value - sum((n.value for n in numbers), Decimal(0))) <= slack
        return count

    return max(choices, key=matched)  # 같으면 앞의 것이 이긴다


def _checks_total_sum(
    rows: Sequence[Sequence[str]],
    width: int,
    data_start: int,
    col_labels: Sequence[str],
    *,
    tolerance: Decimal | None,
    dash_as_zero: bool,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    prev_total: int | None = None
    found_total = False
    totals: list[int] = []  # 지금까지 나온 합계 행
    # 비율·증감률 열은 더하는 열이 아니다(총계 행의 비율은 가중평균이지 합이 아니다). 비중 열만 예외로 더한다.
    additive = [not _label_means_percent(col_labels[c]) or _is_share_label(col_labels[c]) for c in range(width)]
    for r in range(data_start, len(rows)):
        label = _row_label(rows[r])
        noun = _total_noun(label)
        if noun is None:
            continue
        found_total = True
        totals.append(r)
        block_start = prev_total if prev_total is not None else data_start
        term_rows = [i for i in range(block_start, r) if _row_is_data(rows[i])]
        total_cells: dict[int, Number] = {}
        non_additive = 0
        for c in range(width):
            n = _cell_number(rows[r][c], dash_as_zero=dash_as_zero)
            if n is None or _year_like(n):
                continue
            if not additive[c]:
                non_additive += 1
                continue
            total_cells[c] = n
        if not total_cells:
            reason = (
                f"합계 행 '{label}'의 숫자 칸이 비율·증감률 열뿐이라 더하지 않았어요"
                if non_additive
                else f"합계 행 '{label}'에 숫자 칸이 없어요"
            )
            checks.append(
                _skipped(
                    "total_sum",
                    reason,
                    {"total_row": r + 1, "label": label, "non_additive_cells": non_additive},
                )
            )
            prev_total = r
            continue
        if noun:
            detail_labels = [_row_label(rows[i]).lower() for i in range(block_start, r)]
            tokens = [t for t in re.findall(r"[0-9a-z가-힣]+", noun.lower()) if len(t) >= 2 and t not in _STOPWORDS]
            if not any(tok in dl for tok in tokens for dl in detail_labels):
                checks.append(
                    _skipped(
                        "total_sum",
                        f"'{label}' 합계의 대상 이름이 세부 행 이름과 맞지 않아 합으로 보지 않았어요",
                        {
                            "total_row": r + 1,
                            "label": label,
                            "noun": noun,
                            "candidate_rows": [i + 1 for i in term_rows],
                        },
                    )
                )
                prev_total = r
                continue
        term_rows = _summed_rows(rows, data_start, totals, term_rows, total_cells, tolerance, dash_as_zero)
        for c in sorted(total_cells):
            total_num = total_cells[c]
            terms: list[tuple[int, Number]] = []
            missing: list[str] = []
            for i in term_rows:
                cell = rows[i][c]
                if not cell:
                    missing.append(f"{column_letter(c + 1)}{i + 1} (빈 칸)")
                    continue
                n = _cell_number(cell, dash_as_zero=dash_as_zero)
                if n is None or _year_like(n):
                    missing.append(f"{column_letter(c + 1)}{i + 1} ('{cell}')")
                    continue
                terms.append((i, n))
            evidence: dict[str, Any] = {
                "total_cell": _cell_info(rows, r, c, total_num),
                "terms": [_cell_info(rows, i, c, n) for i, n in terms],
                "total_row": r + 1,
                "column": c + 1,
                "column_letter": column_letter(c + 1),
            }
            if missing:
                evidence["non_numeric_cells"] = missing[:20]
                checks.append(
                    _check(
                        "total_sum",
                        "SKIPPED",
                        evidence=evidence,
                        reason=f"세부 칸에 숫자로 읽을 수 없는 칸이 있어({len(missing)}개) 합을 확인하지 못했어요",
                    )
                )
                continue
            if not terms:
                checks.append(_check("total_sum", "SKIPPED", evidence=evidence, reason="합계 위에 세부 행이 없어요"))
                continue
            expected = sum((n.value for _, n in terms), Decimal(0))
            actual = total_num.value
            diff = actual - expected
            tol = (
                tolerance
                if tolerance is not None
                else sum((_half_unit(n) for _, n in terms), Decimal(0)) + _half_unit(total_num)
            )
            status: CheckStatus = "PASS" if abs(diff) <= tol else "MISMATCH"
            addrs = [column_letter(c + 1) + str(i + 1) for i, _ in terms]
            joined = " + ".join(addrs) if len(addrs) <= 6 else f"{addrs[0]} … {addrs[-1]} ({len(addrs)}개)"
            total_addr = column_letter(c + 1) + str(r + 1)
            formula = f"{joined} = {_fmt_round(expected)}; {total_addr} = {_fmt(actual)}; 차이 {_fmt_round(diff)}"
            checks.append(
                _check(
                    "total_sum",
                    status,
                    formula=formula,
                    expected=expected,
                    actual=actual,
                    difference=diff,
                    tolerance=tol,
                    evidence=evidence,
                )
            )
        prev_total = r
    if not found_total:
        return [_skipped("total_sum", "합계 행(합계·총계·계·소계·Total 등)을 찾지 못했어요")]
    return checks


# ---------------------------------------------------------------- ② 증감률 = (올해 − 작년) / 작년


@dataclass(frozen=True)
class _HeaderInfo:
    header_rows: list[int]
    data_start: int
    col_labels: list[str]
    year_cols: dict[int, int]  # year -> col (첫 번째 열)


def _header_info(rows: Sequence[Sequence[str]], width: int, data_start: int) -> _HeaderInfo:
    header_rows = list(range(data_start))
    by_row: dict[int, dict[int, int]] = {}
    for hr in header_rows:
        years: dict[int, int] = {}
        for c in range(width):
            y = _year_of(rows[hr][c])
            if y is not None and y not in years:
                years[y] = c
        if len(years) >= 2:
            by_row[hr] = years
    best = max(by_row, key=lambda r: (len(by_row[r]), -r), default=None)
    year_cols = dict(by_row[best]) if best is not None else {}
    col_labels = [" ".join(rows[hr][c] for hr in header_rows if rows[hr][c]).strip() for c in range(width)]
    return _HeaderInfo(header_rows=header_rows, data_start=data_start, col_labels=col_labels, year_cols=year_cols)


def _growth_check(
    rows: Sequence[Sequence[str]],
    *,
    r_rate: int,
    c_rate: int,
    rate_num: Number,
    r_cur: int,
    c_cur: int,
    cur_num: Number,
    cur_year: int | None,
    r_prev: int,
    c_prev: int,
    prev_num: Number,
    prev_year: int | None,
    percent_scale: bool,
    tolerance: Decimal | None,
    orientation: str,
) -> dict[str, Any]:
    rate_addr = f"{column_letter(c_rate + 1)}{r_rate + 1}"
    cur_addr = f"{column_letter(c_cur + 1)}{r_cur + 1}"
    prev_addr = f"{column_letter(c_prev + 1)}{r_prev + 1}"
    evidence: dict[str, Any] = {
        "orientation": orientation,
        "current": {**_cell_info(rows, r_cur, c_cur, cur_num), "year": cur_year},
        "prior": {**_cell_info(rows, r_prev, c_prev, prev_num), "year": prev_year},
        "rate": {**_cell_info(rows, r_rate, c_rate, rate_num), "row_label": _row_label(rows[r_rate])},
    }
    if prev_num.value == 0:
        return _check("growth_rate", "SKIPPED", evidence=evidence, reason="작년 값이 0이라 증감률을 계산할 수 없어요")
    factor = Decimal(100) if percent_scale else Decimal(1)
    expected = (cur_num.value - prev_num.value) / prev_num.value * factor
    tol = (
        tolerance
        if tolerance is not None
        else (_half_unit(cur_num) + _half_unit(prev_num)) / abs(prev_num.value) * factor + _half_unit(rate_num)
    )
    actual = rate_num.value
    diff = actual - expected
    status: CheckStatus = "PASS" if abs(diff) <= tol else "MISMATCH"
    if percent_scale:
        formula = (
            f"({cur_addr} − {prev_addr}) ÷ {prev_addr} × 100 = {_fmt_round(expected)}%; "
            f"{rate_addr} = {_fmt(actual)}%; 차이 {_fmt_round(diff)}"
        )
        numeral = "%"
    else:
        formula = (
            f"({cur_addr} − {prev_addr}) ÷ {prev_addr} = {_fmt_round(expected)}; "
            f"{rate_addr} = {_fmt(actual)}; 차이 {_fmt_round(diff)}"
        )
        numeral = ""
    out = _check(
        "growth_rate",
        status,
        formula=formula,
        expected=expected,
        actual=actual,
        difference=diff,
        tolerance=tol,
        evidence=evidence,
    )
    out["unit"] = numeral or "ratio"
    return out


def _year_series(
    rows: Sequence[Sequence[str]],
    r: int,
    year_cols: Mapping[int, int],
    *,
    skip_col: int | None = None,
) -> list[tuple[int, int, Number]]:
    out: list[tuple[int, int, Number]] = []
    for year, c in year_cols.items():
        if skip_col is not None and c == skip_col:
            continue
        n = _cell_number(rows[r][c], dash_as_zero=False)
        if n is not None and not _year_like(n):
            out.append((year, c, n))
    return sorted(out)


def _checks_growth_columns(
    rows: Sequence[Sequence[str]],
    hdr: _HeaderInfo,
    rate_cols: Sequence[int],
    *,
    tolerance: Decimal | None,
) -> list[dict[str, Any]]:
    """P1: 연도가 열 머리글, 증감률이 별도 열."""
    checks: list[dict[str, Any]] = []
    for c_rate in rate_cols:
        percent_scale = _label_means_percent(hdr.col_labels[c_rate])
        for r in range(hdr.data_start, len(rows)):
            rate_num = _cell_number(rows[r][c_rate], dash_as_zero=False)
            if rate_num is None:
                continue
            series = _year_series(rows, r, hdr.year_cols, skip_col=c_rate)
            if len(series) < 2:
                continue
            cur_year, c_cur, cur_num = series[-1]
            prev_year, c_prev, prev_num = series[-2]
            scale = percent_scale or rate_num.percent
            checks.append(
                _growth_check(
                    rows,
                    r_rate=r,
                    c_rate=c_rate,
                    rate_num=rate_num,
                    r_cur=r,
                    c_cur=c_cur,
                    cur_num=cur_num,
                    cur_year=cur_year,
                    r_prev=r,
                    c_prev=c_prev,
                    prev_num=prev_num,
                    prev_year=prev_year,
                    percent_scale=scale,
                    tolerance=tolerance,
                    orientation="columns",
                )
            )
    if not checks:
        return [_skipped("growth_rate", "증감률 열에서 연도 두 개와 견줄 수 있는 행을 찾지 못했어요")]
    return checks


def _checks_growth_rate_rows(
    rows: Sequence[Sequence[str]],
    hdr: _HeaderInfo,
    *,
    tolerance: Decimal | None,
) -> list[dict[str, Any]]:
    """P2: 연도는 열 머리글, 증감률이 별도 행 (예: '증감률 | 25% | —')."""
    checks: list[dict[str, Any]] = []
    years_sorted = sorted(hdr.year_cols.items())
    for r in range(hdr.data_start, len(rows)):
        label = _row_label(rows[r])
        if not _is_rate_label(label):
            continue
        base: int | None = None
        for i in range(r - 1, hdr.data_start - 1, -1):
            if len(_year_series(rows, i, hdr.year_cols)) >= 2:
                base = i
                break
        if base is None:
            continue
        row_percent = _label_means_percent(label) or any(
            (n := _cell_number(rows[r][c], dash_as_zero=False)) is not None and n.percent for _, c in years_sorted
        )
        for idx, (year, c) in enumerate(years_sorted):
            rate_num = _cell_number(rows[r][c], dash_as_zero=False)
            if rate_num is None:
                continue
            if idx == 0:
                continue  # 첫 연도 열은 견줄 작년 열이 없다
            cur_num = _cell_number(rows[base][c], dash_as_zero=False)
            prev_year, c_prev = years_sorted[idx - 1]
            prev_num = _cell_number(rows[base][c_prev], dash_as_zero=False)
            if cur_num is None or prev_num is None:
                continue
            checks.append(
                _growth_check(
                    rows,
                    r_rate=r,
                    c_rate=c,
                    rate_num=rate_num,
                    r_cur=base,
                    c_cur=c,
                    cur_num=cur_num,
                    cur_year=year,
                    r_prev=base,
                    c_prev=c_prev,
                    prev_num=prev_num,
                    prev_year=prev_year,
                    percent_scale=row_percent or rate_num.percent,
                    tolerance=tolerance,
                    orientation="rate_row",
                )
            )
    if not checks:
        return [_skipped("growth_rate", "증감률 행에서 견줄 수 있는 연도 열을 찾지 못했어요")]
    return checks


def _checks_growth_year_rows(
    rows: Sequence[Sequence[str]],
    hdr: _HeaderInfo,
    rate_cols: Sequence[int],
    *,
    tolerance: Decimal | None,
) -> list[dict[str, Any]]:
    """P3: 연도가 첫 열의 행, 증감률이 별도 열."""
    year_rows: list[tuple[int, int]] = []
    for r in range(hdr.data_start, len(rows)):
        y = _year_of(rows[r][0])
        if y is not None:
            year_rows.append((r, y))
    year_rows.sort(key=lambda item: item[1])
    checks: list[dict[str, Any]] = []
    for c_rate in rate_cols:
        percent_scale = _label_means_percent(hdr.col_labels[c_rate])
        for idx, (r, year) in enumerate(year_rows):
            if idx == 0:
                continue
            rate_num = _cell_number(rows[r][c_rate], dash_as_zero=False)
            if rate_num is None:
                continue
            prev_r, prev_year = year_rows[idx - 1]
            value_cols = [c for c in range(1, len(rows[r])) if c != c_rate]
            for c_val in value_cols:
                cur_num = _cell_number(rows[r][c_val], dash_as_zero=False)
                prev_num = _cell_number(rows[prev_r][c_val], dash_as_zero=False)
                if cur_num is None or prev_num is None or _year_like(cur_num):
                    continue
                checks.append(
                    _growth_check(
                        rows,
                        r_rate=r,
                        c_rate=c_rate,
                        rate_num=rate_num,
                        r_cur=r,
                        c_cur=c_val,
                        cur_num=cur_num,
                        cur_year=year,
                        r_prev=prev_r,
                        c_prev=c_val,
                        prev_num=prev_num,
                        prev_year=prev_year,
                        percent_scale=percent_scale or rate_num.percent,
                        tolerance=tolerance,
                        orientation="years_as_rows",
                    )
                )
                break
    if not checks:
        return [_skipped("growth_rate", "연도 행에서 견줄 수 있는 증감률 칸을 찾지 못했어요")]
    return checks


def _checks_growth(
    rows: Sequence[Sequence[str]],
    width: int,
    hdr: _HeaderInfo,
    *,
    tolerance: Decimal | None,
) -> list[dict[str, Any]]:
    year_col_set = set(hdr.year_cols.values())
    rate_cols = [c for c in range(width) if c not in year_col_set and _is_rate_label(hdr.col_labels[c])]
    if hdr.year_cols and rate_cols:
        return _checks_growth_columns(rows, hdr, rate_cols, tolerance=tolerance)
    if hdr.year_cols:
        return _checks_growth_rate_rows(rows, hdr, tolerance=tolerance)
    if rate_cols:
        return _checks_growth_year_rows(rows, hdr, rate_cols, tolerance=tolerance)
    has_year_rows = any(_year_of(rows[r][0]) is not None for r in range(hdr.data_start, len(rows)))
    if has_year_rows:
        return [_skipped("growth_rate", "증감률 열(증감률·Change (%)·YoY 등)을 찾지 못했어요")]
    return [_skipped("growth_rate", "연도 열/행을 찾지 못해 증감률을 확인할 수 없어요")]


# ---------------------------------------------------------------- ③ 비중 합 = 100%


def _checks_share_sum(
    rows: Sequence[Sequence[str]],
    width: int,
    hdr: _HeaderInfo,
    *,
    tolerance: Decimal | None,
    dash_as_zero: bool,
) -> list[dict[str, Any]]:
    share_cols = [c for c in range(width) if _is_share_label(hdr.col_labels[c])]
    if not share_cols:
        return [_skipped("share_sum", "비중 열(비중·구성비·share 등)을 찾지 못했어요")]
    checks: list[dict[str, Any]] = []
    for c in share_cols:
        terms: list[tuple[int, Number]] = []
        excluded: list[dict[str, Any]] = []
        for r in range(hdr.data_start, len(rows)):
            cell = rows[r][c]
            if not cell:
                continue
            n = _cell_number(cell, dash_as_zero=dash_as_zero)
            if n is None:
                continue
            label = _row_label(rows[r])
            if _total_noun(label) is not None:
                excluded.append(_cell_info(rows, r, c, n))
                continue
            terms.append((r, n))
        evidence: dict[str, Any] = {
            "column": c + 1,
            "column_letter": column_letter(c + 1),
            "header": hdr.col_labels[c],
            "terms": [_cell_info(rows, i, c, n) for i, n in terms],
            "excluded_total_rows": excluded,
        }
        if len(terms) < 2:
            checks.append(
                _check(
                    "share_sum",
                    "SKIPPED",
                    evidence=evidence,
                    reason="비중 값이 2개 미만이라 합을 확인하지 못했어요",
                )
            )
            continue
        total = sum((n.value for _, n in terms), Decimal(0))
        header = hdr.col_labels[c]
        ratio_scale = (
            not any(n.percent for _, n in terms)
            and "%" not in header
            and "％" not in header
            and not any(k in header for k in ("비중", "구성", "점유"))
            and all(abs(n.value) <= 1 for _, n in terms)
        )
        target = Decimal(1) if ratio_scale else Decimal(100)
        diff = total - target
        tol = tolerance if tolerance is not None else sum((_half_unit(n) for _, n in terms), Decimal(0))
        status: CheckStatus = "PASS" if abs(diff) <= tol else "MISMATCH"
        addrs = [column_letter(c + 1) + str(i + 1) for i, _ in terms]
        joined = " + ".join(addrs) if len(addrs) <= 6 else f"{addrs[0]} … {addrs[-1]} ({len(addrs)}개)"
        formula = f"{joined} = {_fmt_round(total)}; 기준 {_fmt(target)}; 차이 {_fmt_round(diff)}"
        evidence["scale"] = "ratio" if ratio_scale else "percent"
        checks.append(
            _check(
                "share_sum",
                status,
                formula=formula,
                expected=target,
                actual=total,
                difference=diff,
                tolerance=tol,
                evidence=evidence,
            )
        )
    return checks


# ---------------------------------------------------------------- 공개 API: 산술 감사


def _summary(checks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n_pass = sum(1 for c in checks if c["status"] == "PASS")
    n_mismatch = sum(1 for c in checks if c["status"] == "MISMATCH")
    n_skipped = sum(1 for c in checks if c["status"] == "SKIPPED")
    status: SummaryStatus = "MISMATCH" if n_mismatch else ("PASS" if n_pass else "SKIPPED")
    return {"status": status, "pass": n_pass, "mismatch": n_mismatch, "skipped": n_skipped, "checks": len(checks)}


def audit_table(
    rows: Sequence[Sequence[Any]] | None,
    *,
    name: str = "table",
    page: int | None = None,
    tolerance: Decimal | None = None,
    dash_as_zero: bool = True,
) -> dict[str, Any]:
    """표 하나의 산술 항등식(합계·증감률·비중)을 검사한다. 반환은 JSON 직렬화 가능한 dict."""
    grid, width = _grid(rows)
    if not grid or width < 2:
        checks = [
            _skipped("total_sum", "표로 볼 수 있는 행·열이 없어요"),
            _skipped("growth_rate", "표로 볼 수 있는 행·열이 없어요"),
            _skipped("share_sum", "표로 볼 수 있는 행·열이 없어요"),
        ]
    else:
        data_start = _data_start(grid)
        hdr = _header_info(grid, width, data_start)
        checks = [
            *_checks_total_sum(grid, width, data_start, hdr.col_labels, tolerance=tolerance, dash_as_zero=dash_as_zero),
            *_checks_growth(grid, width, hdr, tolerance=tolerance),
            *_checks_share_sum(grid, width, hdr, tolerance=tolerance, dash_as_zero=dash_as_zero),
        ]
    return {
        "name": name,
        "page": page,
        "rows": len(grid),
        "cols": width,
        "checks": checks,
        "summary": _summary(checks),
    }


def audit_tables(
    tables: Sequence[Mapping[str, Any]],
    *,
    tolerance: Decimal | None = None,
    dash_as_zero: bool = True,
) -> dict[str, Any]:
    """표 목록(name·page·rows)을 순서대로 감사하고 합계 요약을 돌려준다."""
    results: list[dict[str, Any]] = []
    all_checks: list[dict[str, Any]] = []
    for i, t in enumerate(tables):
        res = audit_table(
            t.get("rows"),
            name=str(t.get("name") or f"table {i + 1}"),
            page=t.get("page") if isinstance(t.get("page"), int) else None,
            tolerance=tolerance,
            dash_as_zero=dash_as_zero,
        )
        results.append(res)
        all_checks.extend(res["checks"])
    summary = _summary(all_checks)
    summary["tables"] = len(results)
    return {"tables": results, "summary": summary}


# ---------------------------------------------------------------- ④ 잘린 표 알람 (M28)

_CONTINUED_EN_FULL = re.compile(
    r"(?:table\s+\d+\s*[:\-]?\s*)?[\(\[\-\s]*(?:continued|cont(?:'d|’d|\.)?)"
    r"(?:\s+(?:from\s+(?:the\s+)?(?:previous|prior)\s+page|on\s+(?:the\s+)?(?:next|following)\s+page))?"
    r"[\)\]\-\s]*",
    re.I,
)
_CONTINUED_EN_ANY = re.compile(r"\bcontinued\s+on\s+(?:the\s+)?(?:next|following)\s+page\b", re.I)
_CONTINUED_KO_FULL = re.compile(r"[\(\[\-\s]*(?:계속|계속됨|이어서|이어짐)[\)\]\-\s]*")
_CONTINUED_KO_PAGE = re.compile(r"(?:다음\s*(?:쪽|페이지|면)에?|이어서)\s*계속(?:됨)?[\s\)\]]*$")
_CONTINUED_KO_PAREN = re.compile(r"\(\s*계속\s*\)\s*$")
_SEQ_CELL = re.compile(r"^\(?(\d{1,3})\)?[.)]?$")
_ROW_NUMBER_HEADER = re.compile(r"^(?:no\.?|#|번호|순번|연번|번\s*호|항목\s*번호)$", re.I)


def is_continued_marker(line: str) -> bool:
    """'continued on next page' / '(계속)' / '다음 페이지에 계속' 같은 잘림 경계 표시인가."""
    s = _norm(line)
    if not s or len(s) > 60:
        return False
    low = s.lower()
    if _CONTINUED_EN_ANY.search(low):
        return True
    if _CONTINUED_EN_FULL.fullmatch(low):
        return True
    if _CONTINUED_KO_FULL.fullmatch(s):
        return True
    return bool(_CONTINUED_KO_PAGE.search(s) or _CONTINUED_KO_PAREN.search(s))


def _page_continued_markers(page_text: str, tables: Sequence[Sequence[Sequence[str]]]) -> list[dict[str, Any]]:
    lines = [ln for ln in (page_text or "").splitlines() if ln.strip()]
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
    for pos, idx in enumerate(nonempty):
        ln = lines[idx]
        if is_continued_marker(ln):
            key = _norm(ln)
            if key in seen:
                continue
            seen.add(key)
            if pos < 3:
                where = "top"
            elif pos >= len(nonempty) - 3:
                where = "bottom"
            else:
                where = "inline"
            found.append({"code": "CONTINUED_MARKER", "text": _norm(ln), "position": where})
    for rows in tables:
        for row in rows:
            for cell in row:
                if is_continued_marker(cell):
                    key = _norm(cell)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append({"code": "CONTINUED_MARKER", "text": key, "position": "table_cell"})
    return found


def _row_number_gaps(rows: Sequence[Sequence[str]]) -> list[dict[str, Any]]:
    width = max((len(r) for r in rows), default=0)
    gaps: list[dict[str, Any]] = []
    for c in range(width):
        seq: list[int] = []
        first_row: int | None = None
        for r, row in enumerate(rows):
            cell = _norm(row[c]) if c < len(row) else ""
            if not cell:
                continue
            m = _SEQ_CELL.fullmatch(cell)
            if not m:
                continue
            if first_row is None:
                first_row = r
            seq.append(int(m.group(1)))
        if len(seq) < 3 or first_row is None:
            continue
        if any(b <= a for a, b in zip(seq, seq[1:], strict=False)):
            continue
        header = ""
        if first_row > 0 and c < len(rows[first_row - 1]):
            header = _norm(rows[first_row - 1][c])
        first_hint = header if _ROW_NUMBER_HEADER.fullmatch(header) else ""
        if seq[0] != 1 and not first_hint:
            continue
        diffs = [b - a for a, b in zip(seq, seq[1:], strict=False)]
        if sum(d == 1 for d in diffs) < max(1, -(-len(diffs) * 3 // 5)):  # ceil(0.6 * n)
            continue
        present = set(seq)
        missing = [i for i in range(seq[0], seq[-1] + 1) if i not in present]
        if not missing:
            continue
        gaps.append(
            {
                "column": c + 1,
                "column_letter": column_letter(c + 1),
                "header": header or None,
                "values": seq[:60],
                "missing": missing[:60],
            }
        )
    return gaps


def _header_tokens(rows: Sequence[Sequence[str]]) -> set[str]:
    tokens: set[str] = set()
    for row in rows[:2]:
        for cell in row:
            for tok in re.findall(r"[0-9A-Za-z가-힣]+", _norm(cell).lower()):
                tokens.add(tok)
    return tokens


def truncation_alarm(pages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """쪽별 글(text)과 표 조각(tables)에서 잘림 신호를 찾는다.

    pages: [{"page": 1, "text": "...", "tables": [ [[cell,...], ...], ... ]}, ...]
    """
    alarms: list[dict[str, Any]] = []
    flat: list[dict[str, Any]] = []
    marker_pages: dict[int, list[dict[str, Any]]] = {}
    for i, page in enumerate(pages):
        raw_page = page.get("page")
        page_no = raw_page if isinstance(raw_page, int) else i + 1
        text = str(page.get("text") or "")
        tables_raw = page.get("tables") or []
        tables: list[list[list[str]]] = []
        for t in tables_raw:
            grid, width = _grid(t)
            if grid and width:
                tables.append(grid)
        markers = _page_continued_markers(text, tables)
        if markers:
            marker_pages[page_no] = markers
            for m in markers:
                alarms.append(
                    {
                        "code": "CONTINUED_MARKER",
                        "page": page_no,
                        "detail": f"이어짐 표시 '{m['text']}' — 다음 쪽 표 조각과 이어지는지 확인하세요",
                        "evidence": {"text": m["text"], "position": m["position"]},
                    }
                )
        for ti, rows in enumerate(tables, start=1):
            for gap in _row_number_gaps(rows):
                alarms.append(
                    {
                        "code": "ROW_NUMBER_GAP",
                        "page": page_no,
                        "detail": f"행 번호 {gap['values'][0]}..{gap['values'][-1]} 중 {gap['missing']}가 빠졌어요",
                        "evidence": {"table": ti, **gap},
                    }
                )
            width = max(len(r) for r in rows)
            flat.append(
                {
                    "page": page_no,
                    "table": ti,
                    "rows": rows,
                    "width": width,
                    "tokens": _header_tokens(rows),
                    "first_cell": _norm(rows[0][0]).lower() if rows and rows[0] else "",
                    "last_on_page": ti == len(tables),
                }
            )
    for prev, cur in zip(flat, flat[1:], strict=False):
        same_page = prev["page"] == cur["page"]
        next_page = cur["page"] == prev["page"] + 1 and prev["last_on_page"] and cur["table"] == 1
        if not (same_page or next_page):
            continue
        marker_boundary = any(m["code"] == "CONTINUED_MARKER" for m in marker_pages.get(prev["page"], [])) or any(
            m["code"] == "CONTINUED_MARKER" for m in marker_pages.get(cur["page"], [])
        )
        overlap = len(prev["tokens"] & cur["tokens"])
        same_first = bool(prev["first_cell"]) and prev["first_cell"] == cur["first_cell"]
        linked = (same_page and (overlap >= 2 or same_first)) or (
            next_page and (marker_boundary or overlap >= 2 or same_first)
        )
        if linked and prev["width"] != cur["width"]:
            alarms.append(
                {
                    "code": "COLUMN_COUNT_CHANGE",
                    "page": cur["page"],
                    "detail": f"이어지는 표의 열 수가 {prev['width']} → {cur['width']}(으)로 바뀌었어요",
                    "evidence": {
                        "previous_page": prev["page"],
                        "previous_table": prev["table"],
                        "previous_cols": prev["width"],
                        "page": cur["page"],
                        "table": cur["table"],
                        "cols": cur["width"],
                        "continued_marker_at_boundary": marker_boundary,
                    },
                }
            )
    return {
        "status": "ALARM" if alarms else "CLEAR",
        "alarms": alarms,
        "pages_checked": len(pages),
        "tables_checked": len(flat),
    }
