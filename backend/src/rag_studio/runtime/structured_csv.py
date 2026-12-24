"""Bounded read-only CSV query. SQL identifiers and operators are not user-provided."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections.abc import Set
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..adapters.parsers import decode_text

MAX_ROWS = 20000
MAX_COLUMNS = 100
MAX_BYTES = 5_000_000


class Where(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    value: str = Field("", max_length=2000)
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "empty", "not_empty"] = "eq"


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["count", "sum", "avg", "min", "max"] = "count"
    column: str | None = None
    group_by: str | None = None
    filters: list[Where] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def valid(self) -> Query:
        if self.operation != "count" and not self.column:
            raise ValueError("수치 열을 선택하세요")
        return self


def read(data: bytes, header: bool) -> tuple[list[str], list[tuple[int, list[str]]]]:
    if len(data) > MAX_BYTES:
        raise ValueError("구조화 조회는 5MB까지 지원해요")
    text = decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(v.strip() for v in r)]
    if not rows:
        raise ValueError("빈 CSV")
    columns = [v.strip() for v in rows[0]] if header else [f"열{i + 1}" for i in range(len(rows[0]))]
    if len(columns) > MAX_COLUMNS or not all(columns) or len(set(columns)) != len(columns):
        raise ValueError("비어 있거나 중복된 열 이름 또는 열 수 초과")
    body = rows[1:] if header else rows
    if len(body) > MAX_ROWS or any(len(row) != len(columns) for row in body):
        raise ValueError("행 수 초과 또는 열 개수 불일치")
    # Same nonempty-record numbering as the existing CSV parser, not physical line numbers.
    return columns, [(i, [v.strip() for v in row]) for i, row in enumerate(body, 2 if header else 1)]


def _numeric(raw: str) -> Decimal:
    try:
        num = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("선택한 열에 유효한 수치가 있어야 해요") from exc
    if not num.is_finite() or abs(num.adjusted()) > 50 or len(num.as_tuple().digits) > 50:
        raise ValueError("지원하지 않는 수치 범위")
    return num


_ISO_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")


def is_day(raw: str) -> bool:
    match = _ISO_DAY.fullmatch(raw)
    if match is None:
        return False
    try:
        date.fromisoformat(match[1])
    except ValueError:
        return False
    return True


def _ordered(raw: str) -> tuple[str, Decimal | datetime]:
    """크기를 견줄 수 있는 값: ISO 날짜는 날짜끼리, 나머지는 수끼리 비교한다."""
    return ("day", datetime.fromisoformat(raw)) if is_day(raw) else ("number", _numeric(raw))


def _match(raw: str, rule: Where, threshold: tuple[str, Decimal | datetime] | None) -> bool:
    if rule.op == "empty":
        return not raw
    if rule.op == "not_empty":
        return bool(raw)
    if rule.op == "eq":
        return raw == rule.value.strip()
    if rule.op == "ne":
        return raw != rule.value.strip()
    # Blank values are not numeric. Invalid nonempty values fail rather than silently coerce.
    if not raw:
        return False
    assert threshold is not None
    kind, limit = threshold
    found, value = _ordered(raw)
    if found != kind:
        raise ValueError("날짜와 수를 서로 비교할 수 없어요")
    # 날짜만 적은 기준은 그날 하루 전체를 뜻한다.
    if isinstance(value, datetime) and isinstance(limit, datetime):
        if len(rule.value.strip()) == 10:
            value = datetime.combine(value.date(), limit.time())
        return {"gt": value > limit, "gte": value >= limit, "lt": value < limit, "lte": value <= limit}[rule.op]
    assert isinstance(value, Decimal) and isinstance(limit, Decimal)
    return {"gt": value > limit, "gte": value >= limit, "lt": value < limit, "lte": value <= limit}[rule.op]


def _aggregate(records: list[tuple[int, str]], operation: str) -> str | None:
    if operation == "count":
        return str(len(records))
    if not records:
        return None
    if operation in ("min", "max") and all(is_day(raw) for _, raw in records):
        days = [raw for _, raw in records]
        return (min if operation == "min" else max)(days, key=datetime.fromisoformat)
    nums = [_numeric(raw) for _, raw in records]
    with localcontext() as ctx:
        ctx.prec = 160
        if operation == "sum":
            number = sum(nums, Decimal(0))
        elif operation == "avg":
            total = sum(nums, Decimal(0))
            ctx.prec = 120
            number = total / len(nums)
        elif operation == "min":
            number = min(nums)
        else:
            number = max(nums)
    return str(number)


def execute(
    columns: list[str], rows: list[tuple[int, list[str]]], query: Query, repeated: Set[int] = frozenset()
) -> dict[str, Any]:
    """`repeated`는 병합 값을 되풀이한 행 번호다. 행 수에는 들어가지만 수치는 한 번만 센다."""
    mapping = {name: f"c{i}" for i, name in enumerate(columns)}
    if (
        any(f.column not in mapping for f in query.filters)
        or (query.column and query.column not in mapping)
        or (query.group_by is not None and query.group_by not in mapping)
    ):
        raise ValueError("존재하지 않는 열")
    exact = [f for f in query.filters if f.op == "eq"]
    other = [f for f in query.filters if f.op != "eq"]
    thresholds = [_ordered(f.value.strip()) if f.op in ("gt", "gte", "lt", "lte") else None for f in other]
    condition = " AND ".join(f"{mapping[f.column]} = ?" for f in exact)
    suffix = f" WHERE {condition}" if condition else ""
    selected = mapping[query.column] if query.column else "row_no"
    with closing(sqlite3.connect(":memory:")) as conn:
        definitions = ", ".join(f"{name} TEXT NOT NULL" for name in mapping.values())
        conn.execute(f"CREATE TABLE records (row_no INTEGER PRIMARY KEY, {definitions})")
        placeholders = ",".join("?" for _ in range(len(columns) + 1))
        conn.executemany(f"INSERT INTO records VALUES ({placeholders})", [(i, *v) for i, v in rows])
        conn.execute("PRAGMA query_only = ON")
        group_col = mapping[query.group_by] if query.group_by is not None else "row_no"
        projection = ", ".join([selected, group_col, *(mapping[f.column] for f in other)])
        candidates = conn.execute(
            f"SELECT row_no, {projection} FROM records{suffix} ORDER BY row_no",
            [f.value.strip() for f in exact],
        ).fetchall()
        matched = [
            row
            for row in candidates
            if all(
                _match(raw, rule, threshold) for raw, rule, threshold in zip(row[3:], other, thresholds, strict=True)
            )
        ]
    records = [(row[0], row[1]) for row in matched]

    def total(items: list[tuple[int, str]]) -> str | None:
        kept = items if query.operation == "count" else [item for item in items if item[0] not in repeated]
        return _aggregate(kept, query.operation)

    value = total(records)
    groups: list[dict[str, Any]] = []
    if query.group_by is not None:
        buckets: dict[str, list[tuple[int, str]]] = {}
        for row_no, raw, group, *_ in matched:
            buckets.setdefault(group, []).append((row_no, raw))
            if len(buckets) > 200:
                raise ValueError("그룹이 200개를 넘어가요 — 조건을 좁혀 주세요")
        groups = [
            {
                "key": key,
                "value": total(bucket),
                "matched_rows": len(bucket),
                "record_numbers": [row for row, _ in bucket],
            }
            for key, bucket in sorted(buckets.items())
        ]
    return {
        "operation": query.operation,
        "value": value,
        "matched_rows": len(records),
        "record_numbers": [row for row, _ in records],
        "arithmetic": "decimal; avg precision 120",
        **({"group_by": query.group_by, "groups": groups} if query.group_by is not None else {}),
    }
