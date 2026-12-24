"""선택한 시트에 읽기 전용 SQL 한 문장을 실행한다.

DuckDB를 메모리에서만 쓴다. 사용자가 쓴 글을 그대로 실행하지 않고, 파서가 만든 구문 트리에서 허용한 구문·함수·표만
통과시킨 뒤 그 트리를 다시 SQL로 바꿔 실행한다. 파일·네트워크·확장 기능 접근은 엔진 설정에서도 꺼 둔다.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import structured_csv
from .structured_xlsx import used_cells
from .xlsx_table import Table, TableOptions, read_table

MAX_RESULT = 1000
MAX_EVIDENCE = 2000
TIMEOUT = 5.0
ROW = "_row"
MIXED = "MIXED_CURRENCY"

AGGREGATES = frozenset(
    ("sum", "avg", "mean", "min", "max", "count", "count_star", "median", "stddev", "stddev_samp", "stddev_pop")
    + ("variance", "var_samp", "var_pop", "first", "last", "any_value", "arg_max", "arg_min", "string_agg")
)
FUNCTIONS = AGGREGATES | frozenset(
    ("+", "-", "*", "/", "//", "%", "||", "~~", "!~~", "~~*", "!~~*", "like_escape", "ilike_escape")
    + ("abs", "round", "floor", "ceil", "ceiling", "greatest", "least", "mod", "sign")
    + ("lower", "upper", "trim", "ltrim", "rtrim", "length", "substring", "substr", "left", "right", "replace")
    + ("contains", "starts_with", "ends_with", "prefix", "suffix", "concat", "split_part", "strpos")
    + ("year", "month", "day", "quarter", "date_part", "date_trunc", "date_diff", "strftime", "last_day", "make_date")
    + ("row_number", "rank", "dense_rank", "lag", "lead", "first_value", "last_value", "ntile")
)
INEXACT = frozenset(
    ("/", "avg", "mean", "median", "stddev", "stddev_samp", "stddev_pop", "variance", "var_samp", "var_pop")
)
CLASSES = frozenset(
    ("COLUMN_REF", "CONSTANT", "FUNCTION", "COMPARISON", "CONJUNCTION", "OPERATOR", "BETWEEN", "CASE", "CAST", "STAR")
    + ("SUBQUERY", "WINDOW", "COLLATE")
)
NODES = frozenset(
    ("SELECT_NODE", "SET_OPERATION_NODE", "CTE_NODE", "BASE_TABLE", "JOIN", "SUBQUERY", "EMPTY", "ORDER_MODIFIER")
    + ("LIMIT_MODIFIER", "DISTINCT_MODIFIER")
)
_FROM = ("BASE_TABLE", "SUBQUERY")
CASTS = frozenset(("DECIMAL", "DOUBLE", "INTEGER", "BIGINT", "VARCHAR", "DATE", "TIMESTAMP", "BOOLEAN"))


class SqlUnavailable(RuntimeError):
    """이 실행 환경에는 SQL 엔진이 없다."""


class SqlSheet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet: str = Field(min_length=1, max_length=128)
    alias: str | None = Field(default=None, min_length=1, max_length=64)
    options: TableOptions = Field(default_factory=lambda: TableOptions())


class SqlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheets: list[SqlSheet] = Field(min_length=1, max_length=4)
    sql: str = Field(min_length=1, max_length=4000)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def available() -> bool:
    try:
        import duckdb  # noqa: F401
    except ImportError:
        return False
    return True


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _tree(conn: Any, sql: str) -> dict[str, Any]:
    tree = json.loads(conn.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchone()[0])
    if tree.get("error"):
        if tree.get("error_type") == "not implemented":
            raise ValueError("조회(SELECT) 문만 실행할 수 있어요")
        raise ValueError(f"SQL 문법을 확인하세요 — {str(tree.get('error_message', ''))[:200]}")
    if len(tree["statements"]) != 1:
        raise ValueError("SQL은 한 문장만 실행할 수 있어요")
    return tree


def _sheet_refs(nodes: list[dict[str, Any]]) -> set[str]:
    return {str(n["alias"]).casefold() for n in nodes if n.get("type") == "BASE_TABLE" and n["alias"]}


def _sorted_by_alias(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """ORDER BY에 홀로 적혀 SELECT의 별칭을 가리키는 이름."""
    aliases = {str(item["alias"]).casefold() for item in node.get("select_list", []) if item.get("alias")}
    for modifier in node.get("modifiers", []) if aliases else []:
        for order in modifier.get("orders", []):
            ref = order["expression"]
            if ref.get("class") == "COLUMN_REF" and str(ref["column_names"][-1]).casefold() in aliases:
                yield ref


def _validate(tree: dict[str, Any], tables: dict[str, Table]) -> tuple[set[str], set[str], bool]:
    """허용한 구문만 있는지 본다. (쓰인 표, 쓰인 열, 별표 사용 여부)를 돌려준다."""
    ctes: set[str] = set()
    names: set[str] = set()
    columns: set[str] = set()
    star = False
    nodes = list(_walk(tree["statements"][0]["node"]))
    if len(nodes) > 3000:
        raise ValueError("SQL이 너무 길어요")
    for node in nodes:
        if isinstance(entries := (node.get("cte_map") or {}), dict):
            for entry in entries.get("map", []):
                ctes.add(str(entry["key"]).casefold())
                if entry["value"].get("aliases"):
                    raise ValueError("WITH에서 열 이름을 바꿀 수 없어요 — SELECT에서 AS를 쓰세요")
    for node in nodes:
        kind = node.get("type")
        cls = node.get("class")
        if cls is not None:
            if cls not in CLASSES:
                raise ValueError(f"지원하지 않는 SQL 구문이에요: {str(cls)[:40]}")
            if cls == "STAR":
                star = True
                if node.get("columns") or node.get("expr") or node.get("rename_list"):
                    raise ValueError("COLUMNS·RENAME 식은 지원하지 않아요")
            elif cls == "COLUMN_REF":
                columns.update(str(part).casefold() for part in node["column_names"])
            elif cls in ("FUNCTION", "WINDOW"):
                name = str(node.get("function_name", "")).casefold()
                if name not in FUNCTIONS or node.get("schema") or node.get("catalog"):
                    raise ValueError(f"허용하지 않는 함수예요: {name[:40]}")
            elif cls == "OPERATOR" and any(word in str(kind) for word in ("EXTRACT", "ARRAY", "ARROW", "SLICE")):
                raise ValueError("행 전체에서 값을 꺼내는 식은 지원하지 않아요 — 열 이름을 적어 주세요")
            elif cls == "CAST" and node["cast_type"]["id"] not in CASTS:
                raise ValueError("허용하지 않는 형 변환이에요")
        elif (
            isinstance(kind, str)
            and any(key in node for key in ("query_location", "modifiers", "from_table"))
            and kind not in NODES
        ):
            raise ValueError(f"지원하지 않는 SQL 구문이에요: {kind[:40]}")
        if node.get("sample"):
            raise ValueError("표본 추출은 결과가 달라질 수 있어 지원하지 않아요")
        if kind == "BASE_TABLE":
            name = str(node["table_name"]).casefold()
            if node.get("schema_name") or node.get("catalog_name") or (name not in tables and name not in ctes):
                raise ValueError(f"선택한 시트만 조회할 수 있어요: {name[:60]}")
            if name in ctes and name in tables:
                raise ValueError("WITH 이름은 시트 이름과 달라야 해요")
            if name in tables:
                names.add(name)
        if node.get("column_name_alias"):
            raise ValueError("FROM에서 열 이름을 바꿀 수 없어요")
        if node.get("ref_type") not in (None, "REGULAR", "CROSS", "DEPENDENT"):
            raise ValueError("NATURAL·ASOF 같은 조인은 지원하지 않아요 — ON에 열을 적어 주세요")
        if entries := node.get("using_columns"):
            columns.update(str(entry).casefold() for entry in entries)
    # 표 이름을 값처럼 쓰면 행 전체가 되어 열마다 하는 확인을 비켜 간다.
    refs = {str(n["alias"] or n.get("table_name", "")).casefold() for n in nodes if n.get("type") in _FROM} - {""}
    known = {c.casefold() for name in names for c in tables[name].columns}
    # 하위 조회가 만든 열 이름은 그 조회의 이름과 같아도 된다. 시트 이름은 정렬에서 결과 열을 가리킬 때만 된다.
    known |= (
        {str(n["alias"]).casefold() for n in nodes if n.get("class") and n.get("alias")} - names - _sheet_refs(nodes)
    )
    sorting = {id(ref) for node in nodes for ref in _sorted_by_alias(node)}
    for node in nodes:
        if node.get("class") == "COLUMN_REF" and len(node["column_names"]) == 1:
            name = str(node["column_names"][0]).casefold()
            if name in refs | ctes and name not in known and id(node) not in sorting:
                raise ValueError("표 이름은 값으로 쓸 수 없어요 — 열 이름을 적어 주세요")
    if star and any(node.get("type") == "SET_OPERATION_NODE" for node in nodes):
        raise ValueError("UNION에서는 *대신 열 이름을 적어 주세요")
    if not names:
        raise ValueError("선택한 시트를 FROM에 적어 주세요")
    return names, columns, star


def _column_type(values: list[str]) -> tuple[str, list[Any]]:
    """열의 모든 값이 같은 뜻일 때만 수·날짜로 읽는다. 하나라도 다르면 글자로 둔다."""
    present = [v for v in values if v]
    if present and all(structured_csv.is_day(v) for v in present):
        whole = all(len(v) == 10 for v in present)
        return (
            ("DATE", [date.fromisoformat(v) if v else None for v in values])
            if whole
            else (
                "TIMESTAMP",
                [datetime.fromisoformat(v) if v else None for v in values],
            )
        )
    if present:
        try:
            numbers = [structured_csv._numeric(v) if v else None for v in values]
        except ValueError:
            numbers = []
        if numbers and not any(re.fullmatch(r"[+-]?0\d+.*", v) for v in present):
            scale = whole = 0
            for number in numbers:
                if number is not None:
                    exponent = int(number.as_tuple().exponent)
                    scale = max(scale, -exponent)
                    whole = max(whole, number.adjusted() + 1)
            if scale + whole <= 38:
                return f"DECIMAL({max(scale + whole, 1)},{scale})", numbers
    return "VARCHAR", [v or None for v in values]


def _load(conn: Any, name: str, table: Table) -> dict[str, str]:
    lowered = [c.casefold() for c in table.columns]
    if len(set(lowered)) != len(lowered) or ROW in lowered:
        raise ValueError("대소문자만 다른 열 이름이나 '_row' 열이 있어 SQL로 조회할 수 없어요")
    data: list[list[Any]] = [[row for row, _ in table.rows]]
    kinds: list[str] = ["INTEGER"]
    extra: list[tuple[str, str, list[Any]]] = []
    for i, column in enumerate(table.columns):
        letter = table.letters[column]
        kind, values = _column_type([v[i] for _, v in table.rows])
        codes = sorted({table.currencies[row, letter] for row, _ in table.rows if (row, letter) in table.currencies})
        if kind.startswith("DECIMAL") and len(codes) > 1:
            # 통화가 섞인 열은 '1200 USD' 같은 글로만 보여 주고, 계산에는 통화별로 나눈 열을 쓰게 한다.
            for code in codes:
                extra.append((f"{column}.{code}", kind, _only(values, table, letter, code)))
            kind = MIXED
            values = [
                f"{v} {table.currencies.get((row, letter), '?')}" if v is not None else None
                for v, (row, _) in zip(values, table.rows, strict=True)
            ]
        kinds.append(kind)
        data.append(values)
    names = [ROW, *table.columns]
    for column, kind, values in extra:
        if column.casefold() in lowered:
            raise ValueError(f"'{column}' 열 이름이 통화별 열과 겹쳐 SQL로 조회할 수 없어요")
        names.append(column)
        kinds.append(kind)
        data.append(values)
    types = ["VARCHAR" if k == MIXED else k for k in kinds]
    conn.execute(
        f"CREATE TABLE {_quote(name)} ({', '.join(f'{_quote(c)} {k}' for c, k in zip(names, types, strict=True))})"
    )
    if table.rows:
        conn.execute(
            f"INSERT INTO {_quote(name)} SELECT {', '.join(f'unnest(?::{k}[])' for k in types)}",
            data,
        )
    return dict(zip(names[1:], kinds[1:], strict=True))


def _only(values: list[Any], table: Table, letter: str, code: str) -> list[Any]:
    rows = (row for row, _ in table.rows)
    return [v if table.currencies.get((row, letter)) == code else None for v, row in zip(values, rows, strict=True)]


def _check_cells(name: str, table: Table, columns: set[str], star: bool, kinds: dict[str, str]) -> None:
    for column in table.columns:
        named = column.casefold() in columns
        if not star and not named:
            continue
        letter = table.letters[column]
        for (row, at), reason in table.problems.items():
            if at == letter:
                raise ValueError(f"{name}!{letter}{row} 셀을 조회에 쓸 수 없어요 — {reason}")
        if kinds[column] == MIXED and named:
            split = ", ".join(f'"{c}"' for c in kinds if c.startswith(f"{column}.") and c not in table.columns)
            raise ValueError(f"'{column}' 열에 서로 다른 통화가 섞여 있어요 — {split} 열을 쓰세요")
        if kinds[column].startswith("DECIMAL") and any(at == letter for _, at in table.filled):
            raise ValueError(f"'{column}' 열에 병합된 수치가 있어요 — 되풀이해 더하지 않도록 직접 계산을 쓰세요")


def _sources(tree: dict[str, Any]) -> list[tuple[str, str]] | None:
    """FROM에 쓰인 (별칭, 시트 이름). 하위 조회·집합 연산·외부 조인이 있으면 추측하지 않고 None."""
    node = tree["statements"][0]["node"]
    if node["type"] != "SELECT_NODE" or node["cte_map"]["map"]:
        return None
    if any(n.get("class") == "SUBQUERY" or n.get("type") == "SUBQUERY" for n in _walk(node)):
        return None
    if any(n.get("join_type") not in (None, "INNER") for n in _walk(node["from_table"])):
        return None
    bases = [n for n in _walk(node["from_table"]) if n.get("type") == "BASE_TABLE"]
    return [(str(b["alias"] or b["table_name"]), str(b["table_name"]).casefold()) for b in bases]


def _aggregated(node: dict[str, Any]) -> bool:
    """결과 한 줄이 원본 여러 줄에서 나오는지. 창 함수도 자기 줄 밖의 값을 쓴다."""
    if node["group_expressions"] or node["group_sets"] or node["aggregate_handling"] != "STANDARD_HANDLING":
        return True
    if any(n.get("class") == "WINDOW" for n in _walk(node)):
        return True
    calls = (n for n in _walk(node) if n.get("class") == "FUNCTION")
    return any(str(n["function_name"]).casefold() in AGGREGATES for n in calls)


def _row_refs(refs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    blank = {"class": "COLUMN_REF", "type": "COLUMN_REF", "query_location": 0}
    return [{**blank, "alias": f"__row_{i}", "column_names": [ref, ROW]} for i, (ref, _) in enumerate(refs)]


def _used_rows(conn: Any, tree: dict[str, Any], refs: list[tuple[str, str]]) -> list[list[int]] | None:
    """집계나 DISTINCT에 들어간 원본 행: FROM·WHERE만 남겨 다시 조회한다.

    HAVING·QUALIFY·LIMIT은 결과 일부만 남기므로 어느 행이 남은 결과를 만들었는지 이 방법으로는 알 수 없다.
    """
    node = json.loads(json.dumps(tree["statements"][0]["node"]))
    if node.get("having") or node.get("qualify") or any(m["type"] == "LIMIT_MODIFIER" for m in node["modifiers"]):
        return None
    node.update(group_expressions=[], group_sets=[], aggregate_handling="STANDARD_HANDLING")
    # 조인이 만든 쌍을 모두 꺼내지 않도록 중복은 엔진 안에서 없앤다.
    node["modifiers"] = [{"type": "DISTINCT_MODIFIER", "distinct_on_targets": []}]
    found: list[list[int]] = []
    for ref in _row_refs(refs):
        node["select_list"] = [ref]
        sql = _render(conn, {"error": False, "statements": [{"node": node, "named_param_map": []}]})
        found.append(sorted(row[0] for row in conn.execute(sql).fetchall()))
    return found


def _render(conn: Any, tree: dict[str, Any]) -> str:
    return str(conn.execute("SELECT json_deserialize_sql(?::JSON)", [json.dumps(tree)]).fetchone()[0])


def _notes(table: Table, columns: set[str], star: bool, rows: list[int]) -> dict[str, Any]:
    letters = {table.letters[c] for c in table.columns if star or c.casefold() in columns}
    return {"sheet": table.sheet, **used_cells(table, rows, letters)}


def _shown(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return str(value)


def execute(data: bytes, request: SqlRequest, timeout: float = TIMEOUT) -> dict[str, Any]:
    try:
        import duckdb
    except ImportError as exc:
        raise SqlUnavailable("이 실행 환경에는 SQL 엔진이 없어요 — 로컬 실행에서 쓸 수 있어요") from exc
    tables: dict[str, Table] = {}
    titles: dict[str, str] = {}
    for item in request.sheets:
        name = item.alias or item.sheet
        if name.casefold() in tables:
            raise ValueError("시트마다 다른 이름을 쓰세요")
        tables[name.casefold()] = read_table(data, item.sheet, item.options)
        titles[name.casefold()] = name
    config: dict[str, Any] = {
        "threads": 1,
        "memory_limit": "512MB",
        "max_temp_directory_size": "0GB",
        "autoload_known_extensions": "false",
        "autoinstall_known_extensions": "false",
        "allow_community_extensions": "false",
    }
    with closing(duckdb.connect(":memory:", config=config)) as conn:
        timer: threading.Timer | None = None
        started = time.perf_counter()
        try:
            tree = _tree(conn, request.sql)
            names, columns, star = _validate(tree, tables)
            kinds: dict[str, dict[str, str]] = {}
            for name in names:
                kinds[name] = _load(conn, titles[name], tables[name])
                _check_cells(titles[name], tables[name], columns, star, kinds[name])
            conn.execute("SET enable_external_access = false")
            conn.execute("SET lock_configuration = true")
            timer = threading.Timer(timeout, conn.interrupt)
            timer.start()
            sql = _render(conn, tree)
            refs = _sources(tree)
            node = tree["statements"][0]["node"]
            # 결과 한 줄이 원본 한 줄(조인이면 한 쌍)이면 행 번호를 같은 조회에서 함께 받는다. LIMIT·정렬에도 정확하다.
            direct = (
                bool(refs)
                and not _aggregated(node)
                and all(m["type"] != "DISTINCT_MODIFIER" for m in node["modifiers"])
            )
            run = json.loads(json.dumps(tree))
            if refs and direct:
                run["statements"][0]["node"]["select_list"] += _row_refs(refs)
            cursor = conn.execute(_render(conn, run))
            head = [(str(d[0]), str(d[1])) for d in cursor.description or []]
            rows = cursor.fetchmany(MAX_RESULT + 1)
            used: list[list[int]] | None = None
            if refs and direct:
                width = len(head) - len(refs)
                used = [sorted({row[width + i] for row in rows[:MAX_RESULT]}) for i in range(len(refs))]
                head, rows = head[:width], [row[:width] for row in rows]
            elif refs:
                try:
                    used = _used_rows(conn, tree, refs)
                except (duckdb.BinderException, duckdb.InterruptException):
                    # WHERE가 SELECT 별칭을 쓰거나 시간이 모자라면, 이미 구한 답만 보이고 근거 행은 비운다.
                    used = None
        except duckdb.InterruptException as exc:
            raise ValueError(f"조회가 {timeout:g}초를 넘어 멈췄어요 — 조건을 좁혀 주세요") from exc
        except duckdb.Error as exc:
            raise ValueError(f"SQL을 실행하지 못했어요 — {str(exc).splitlines()[0][:200]}") from exc
        finally:
            if timer:
                timer.cancel()
    functions = {str(n.get("function_name", "")).casefold() for n in _walk(tree) if n.get("class") == "FUNCTION"}
    evidence = None
    if refs and used is not None:
        evidence = {
            ref: {"sheet": tables[name].sheet, "rows": found[:MAX_EVIDENCE], "total": len(found)}
            for (ref, name), found in zip(refs, used, strict=True)
        }
    return {
        "sql": sql,
        "columns": [{"name": name, "type": kind} for name, kind in head],
        "rows": [[_shown(v) for v in row] for row in rows[:MAX_RESULT]],
        "truncated": len(rows) > MAX_RESULT,
        "approximate": bool(functions & INEXACT) or any(kind in ("DOUBLE", "FLOAT") for _, kind in head),
        "source_rows": evidence,
        "tables": [
            {
                "name": titles[name],
                "sheet": tables[name].sheet,
                "rows": len(tables[name].rows),
                "columns": kinds[name],
            }
            for name in sorted(names)
        ],
        "layouts": [
            _notes(
                tables[name],
                columns,
                star,
                [r for (_, n), rows in zip(refs, used, strict=True) if n == name for r in rows],
            )
            if refs and used is not None
            else _notes(tables[name], columns, star, [row for row, _ in tables[name].rows])
            for name in sorted(names)
        ],
        "arithmetic": "decimal(38); division and averages are double precision",
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }
