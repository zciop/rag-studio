"""Excel 직접 계산을 독립된 계산기(LibreOffice)의 답과 견준다.

합성 통합 문서를 seed로 만들고, 같은 자료를 병합·서식 없이 펼친 시트에 SUMIFS 같은 Excel 수식을 넣어 LibreOffice로
계산한 값을 정답으로 쓴다. 정답 계산에는 RAG Studio 코드를 쓰지 않는다. 외부 호출은 없다.

    python scripts/studio_excel_engine.py make --dir /tmp/xl          # 자료·정답 만들기(LibreOffice 필요)
    python scripts/studio_excel_engine.py run --dir /tmp/xl --out new.json   # 현재 PYTHONPATH의 엔진 측정
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import random
import resource
import subprocess
import time
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.utils.datetime import MAC_EPOCH

REGIONS = ["서울", "부산", "대구", "Incheon", "광주"]
ITEMS = ["노트북", "Monitor", "키보드", "Mouse"]
OPS = ["sum", "avg", "min", "max", "count"]
CALC = {"sum": "SUMIFS", "avg": "AVERAGEIFS", "min": "_xlfn.MINIFS", "max": "_xlfn.MAXIFS", "count": "COUNTIFS"}
ROWS = 120
KINDS = ["plain", "dates", "merged", "headers", "hidden", "formula", "currency", "fiscal", "epoch1904", "text_numbers"]


def recalculated(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    command = ["soffice", "--headless", f"-env:UserInstallation=file://{target}/profile", "--convert-to", "xlsx"]
    subprocess.run([*command, "--outdir", str(target), str(source)], check=True, capture_output=True, timeout=180)


def build(kind: str, rng: random.Random, folder: Path) -> list[dict[str, Any]]:
    """한 종류의 통합 문서와 문항. 펼친 표(flat)는 정답 계산에만 쓴다."""
    data: list[list[Any]] = []
    for i in range(ROWS):
        region = REGIONS[i // 6 % 5] if kind in ("merged", "headers") else rng.choice(REGIONS)
        day = date(2023, 1, 1) + timedelta(days=rng.randrange(1000))
        qty, price = rng.randrange(1, 60), round(rng.uniform(1, 900), 2)
        data.append([region, rng.choice(ITEMS), day, qty, price, rng.random() < 0.2, rng.choice(["KRW", "USD"])])
    book = Workbook()
    if kind == "epoch1904":
        book.epoch = MAC_EPOCH
    sheet = book.active
    assert sheet is not None
    sheet.title = "자료"
    options: dict[str, Any] = {}
    columns = ["지역", "품목", "날짜", "수량", "단가"]
    first = 2
    if kind == "headers":
        sheet.append(["분기 실적 (단위: 천원)"])
        sheet.append(["지역", "품목", "날짜", "실적", None])
        sheet.append([None, None, None, "수량", "단가"])
        for ref in ("A1:E1", "A2:A3", "B2:B3", "C2:C3", "D2:E2"):
            sheet.merge_cells(ref)
        columns, first = ["지역", "품목", "날짜", "실적 / 수량", "실적 / 단가"], 4
        options = {"header_row": 2, "header_rows": 2, "merged": "fill"}
    else:
        sheet.append(columns + (["금액"] if kind == "formula" else []) + (["통화"] if kind == "currency" else []))
    for i, (region, item, day, qty, price, hide, code) in enumerate(data):
        row = first + i
        shown = f"₩{price:,.2f}" if qty % 2 else f"{price:,.2f}원"
        sheet.append([region, item, day, qty, shown if kind == "text_numbers" else price])
        if kind == "formula":
            sheet[f"F{row}"] = f"=D{row}*E{row}"
        if kind == "currency":
            sheet[f"F{row}"] = code
            sheet[f"E{row}"].number_format = '"₩"#,##0.00' if code == "KRW" else "[$$-409]#,##0.00"
        if kind == "hidden" and hide:
            sheet.row_dimensions[row].hidden = True
    if kind == "merged":
        options = {"merged": "fill"}
        for row in range(first, first + ROWS, 6):
            sheet.merge_cells(f"A{row}:A{row + 5}")
    if kind == "formula":
        options = {"formulas": "cached"}
    if kind == "hidden":
        options = {"hidden_rows": "exclude"}
    if kind == "text_numbers":
        options = {"text_numbers": True}
    if kind == "fiscal":
        options = {"date_column": "날짜", "fiscal_start_month": 4, "fiscal_label": "start"}
    book.save(folder / f"{kind}.xlsx")

    flat = Workbook()
    table = flat.active
    assert table is not None
    table.title = "flat"
    table.append(["지역", "품목", "날짜", "수량", "단가", "금액", "회계", "숨김", "통화"])
    for i, (region, item, day, qty, price, hide, code) in enumerate(data):
        r = i + 2
        fiscal = f'="FY"&YEAR(EDATE(C{r},-3))'
        table.append([region, item, day, qty, price, f"=D{r}*E{r}", fiscal, int(hide), code])
    ask = flat.create_sheet("ask")
    questions: list[dict[str, Any]] = []
    letters = dict(
        zip(["지역", "품목", "날짜", "수량", "단가", "금액", "회계", "숨김", "통화"], "ABCDEFGHI", strict=True)
    )

    def area(name: str) -> str:
        return f"flat.{letters[name]}2:{letters[name]}{ROWS + 1}".replace("flat.", "flat!")

    for number in range(20):
        op = OPS[number % 5]
        measure = (
            "금액" if kind == "formula" else ["단가", "수량"][number // 5 % 2] if kind != "text_numbers" else "단가"
        )
        region = rng.choice(REGIONS)
        filters = [{"column": columns[0], "value": region}]
        tests = [area("지역"), f'"{region}"']
        if number % 3 == 0:
            limit = rng.randrange(5, 30)
            filters.append({"column": columns[3], "op": "gte", "value": str(limit)})
            tests += [area("수량"), f'">={limit}"']
        if kind in ("dates", "epoch1904"):
            start = date(2023, 1, 1) + timedelta(days=rng.randrange(600))
            filters.append({"column": "날짜", "op": "gte", "value": start.isoformat()})
            tests += [area("날짜"), f'">="&DATE({start.year},{start.month},{start.day})']
        if kind == "hidden":
            tests += [area("숨김"), "0"]
        if kind == "currency":
            code = rng.choice(["KRW", "USD"])
            filters.append({"column": "통화", "value": code})
            tests += [area("통화"), f'"{code}"']
        if kind == "fiscal":
            year = rng.choice(["FY2022", "FY2023", "FY2024"])
            filters.append({"column": "날짜.fiscal_year", "value": year})
            tests += [area("회계"), f'"{year}"']
        body = ",".join(tests)
        head = "" if op == "count" else f"{area(measure)},"
        # 해당 행이 없을 때 평균·최솟값의 정답은 '값 없음'이다. 개수를 함께 계산해 구분한다.
        ask.append([f"={CALC[op]}({head}{body})", f"=COUNTIFS({body})"])
        shown = {"수량": columns[3], "단가": columns[4], "금액": "금액"}[measure]
        query = {"operation": op, "column": None if op == "count" else shown, "filters": filters}
        questions.append({"id": f"{kind}-{number:02d}", "kind": kind, "file": f"{kind}.xlsx", "sheet": "자료"})
        questions[-1] |= {"query": query, "options": options}
    flat.save(folder / "truth" / f"{kind}.xlsx")
    return questions


def traps(folder: Path) -> list[dict[str, Any]]:
    """답하면 안 되는 문항. 어떤 값이든 답하면 틀린 것이다."""
    out = []

    def add(name: str, rows: list[list[Any]], query: dict[str, Any], options: dict[str, Any], edit: Any = None) -> None:
        book = Workbook()
        sheet = book.active
        assert sheet is not None
        sheet.title = "자료"
        for row in rows:
            sheet.append(row)
        if edit:
            edit(sheet)
        book.save(folder / f"trap-{name}.xlsx")
        out.append({"id": f"trap-{name}", "kind": "trap", "file": f"trap-{name}.xlsx", "sheet": "자료"})
        out[-1] |= {"query": query, "options": options, "refuse": True}

    def money(sheet: Any) -> None:
        sheet["B2"].number_format, sheet["B3"].number_format = '"₩"#,##0', '"$"#,##0'

    total = {"operation": "sum", "column": "금액"}
    seoul = total | {"filters": [{"column": "지역", "value": "서울"}]}
    rows: list[list[Any]] = [["지역", "금액"], ["서울", 1000], ["서울", 3]]
    add("mixed-currency", rows, seoul, {}, money)
    add("no-cache", [["지역", "금액"], ["서울", "=1+2"]], seoul, {"formulas": "cached"})
    add("error-value", [["지역", "금액"], ["서울", "#DIV/0!"]], seoul, {"formulas": "cached"})
    add("external", [["지역", "금액"], ["서울", "='[1]원본'!A1"]], seoul, {"formulas": "cached"})
    add("unit-text", [["지역", "금액"], ["서울", "약 300"]], seoul, {"text_numbers": True})
    split = [["지역", "금액"], ["부산", 10], ["서울", None]]
    add("split-merge", split, seoul, {"merged": "fill"}, lambda s: s.merge_cells("B2:B3"))
    add("bad-date", [["지역", "금액", "날짜"], ["서울", 1, "작년"]], seoul, {"date_column": "날짜"})
    add("duplicate-header", [["지역", "금액", "금액"], ["서울", 1, 2]], seoul, {})
    return out


def make(folder: Path, seed: int) -> None:
    (folder / "truth").mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    questions = [q for kind in KINDS for q in build(kind, rng, folder)]
    for kind in KINDS:
        recalculated(folder / "truth" / f"{kind}.xlsx", folder / "truth" / "done")
    recalculated(folder / "formula.xlsx", folder / "cached")  # 실제 스프레드시트 앱이 남긴 수식 결과를 쓴다
    (folder / "formula.xlsx").write_bytes((folder / "cached" / "formula.xlsx").read_bytes())
    answers: dict[str, list[tuple[Any, Any]]] = {}
    for kind in KINDS:
        book = load_workbook(folder / "truth" / "done" / f"{kind}.xlsx", data_only=True)
        answers[kind] = [(row[0], row[1]) for row in book["ask"].iter_rows(values_only=True)]
    for q in questions:
        value, matched = answers[q["kind"]][int(q["id"][-2:])]
        q["answer"] = value if q["query"]["operation"] in ("count", "sum") or matched else None
        if q["query"]["operation"] == "sum" and not matched:
            q["answer"] = None
    questions += traps(folder)
    for q in questions:
        q["sha256"] = hashlib.sha256((folder / q["file"]).read_bytes()).hexdigest()
    (folder / "questions.json").write_text(json.dumps({"seed": seed, "questions": questions}, ensure_ascii=False))
    if bad := [q["id"] for q in questions if isinstance(q.get("answer"), str)]:
        raise SystemExit(f"정답 계산 실패: {bad[:5]}")
    print(f"문항 {len(questions)}개")


def same(got: str | None, want: Any) -> bool:
    if got is None or want is None:
        return got is None and want is None
    a, b = Fraction(got), Fraction(str(want))
    return abs(a - b) <= max(abs(b), 1) * Fraction(1, 10**9)


def evidence_ok(folder: Path, q: dict[str, Any], result: dict[str, Any], books: dict[str, Any]) -> bool:
    """근거 셀을 원본에서 직접 읽어 다시 계산해도 같은 답인지 본다."""
    if q["file"] not in books:
        books[q["file"]] = load_workbook(folder / q["file"], data_only=True)[q["sheet"]]
    sheet = books[q["file"]]
    op = q["query"]["operation"]
    if op == "count":
        rows = result["record_numbers"]
        return len(set(rows)) == int(result["value"]) and all(any(c.value is not None for c in sheet[r]) for r in rows)
    raw = [sheet[cell].value for cell in result["value_cells"]]
    numbers = [Fraction(str(v).replace(",", "").strip("₩원")) for v in raw if v is not None]
    if len(numbers) != len(raw):
        return False
    if not numbers:
        return result["value"] is None
    total = sum(numbers, Fraction(0))
    want = {"sum": total, "avg": total / len(numbers), "min": min(numbers), "max": max(numbers)}[op]
    return abs(Fraction(result["value"]) - want) <= max(abs(want), 1) * Fraction(1, 10**9)


def sql_of(q: dict[str, Any]) -> str:
    query = json.loads(json.dumps(q["query"]))
    if q["kind"] == "currency" and query["column"] == "단가":
        query["column"] = f"단가.{query['filters'][-1]['value']}"
    head = "count(*)" if query["operation"] == "count" else f'{query["operation"]}("{query["column"]}")'
    tests = []
    for f in query["filters"]:
        value = f["value"]
        if f.get("op") == "gte":
            tests.append(f'"{f["column"]}" >= ' + (f"DATE '{value}'" if "-" in value else value))
        else:
            tests.append(f"\"{f['column']}\" = '{value}'")
    return f"SELECT {head} FROM 자료 WHERE {' AND '.join(tests)}"


def run(folder: Path, out: Path) -> None:
    from rag_studio.runtime import structured_csv, structured_xlsx

    try:
        from rag_studio.runtime import sheet_sql
        from rag_studio.runtime.xlsx_table import TableOptions
    except ImportError:  # 이전 버전
        sheet_sql = TableOptions = None  # type: ignore[assignment,misc]
    pack = json.loads((folder / "questions.json").read_text())
    rows: list[dict[str, Any]] = []
    books: dict[str, Any] = {}
    for q in pack["questions"]:
        raw = (folder / q["file"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == q["sha256"]
        for engine in ("query", "sql"):
            if engine == "sql" and (sheet_sql is None or q["kind"] == "trap"):
                continue
            started = time.perf_counter()
            result: dict[str, Any] | None = None
            reason = ""
            try:
                if engine == "sql":
                    request = {"sheets": [{"sheet": q["sheet"], "options": q["options"]}], "sql": sql_of(q)}
                    table = sheet_sql.execute(raw, sheet_sql.SqlRequest.model_validate(request))  # type: ignore[union-attr]
                    result = {"value": table["rows"][0][0]}
                else:
                    query = structured_csv.Query.model_validate(q["query"])
                    if TableOptions is None:
                        result = structured_xlsx.execute(raw, q["sheet"], query, q["options"].get("header_row", 1))
                    else:
                        options = TableOptions.model_validate(q["options"])
                        result = structured_xlsx.execute(raw, q["sheet"], query, options=options)
            except ValueError as exc:
                reason = str(exc)[:160]
            elapsed = (time.perf_counter() - started) * 1000
            state = "refused" if result is None else "wrong"
            if q.get("refuse"):
                state = "correct" if result is None else "wrong"
            elif result is not None and same(result["value"], q["answer"]):
                state = "correct"
            row = {"id": q["id"], "kind": q["kind"], "engine": engine, "state": state, "ms": elapsed, "reason": reason}
            row["value"], row["answer"] = result and result["value"], q.get("answer")
            if engine == "query" and result is not None and not q.get("refuse"):
                row["evidence"] = evidence_ok(folder, q, result, books)
            rows.append(row)
    summary: dict[str, Any] = {}
    for engine in ("query", "sql"):
        mine = [r for r in rows if r["engine"] == engine]
        if not mine:
            continue
        times = sorted(r["ms"] for r in mine)
        proof = [r["evidence"] for r in mine if "evidence" in r]
        summary[engine] = {
            "questions": len(mine),
            **{state: sum(r["state"] == state for r in mine) for state in ("correct", "refused", "wrong")},
            "evidence_valid": f"{sum(proof)}/{len(proof)}" if proof else "—",
            "p50_ms": round(times[len(times) // 2], 1),
            "p95_ms": round(times[int(len(times) * 0.95)], 1),
            "by_kind": {
                k: "/".join(
                    str(sum(r["state"] == s for r in mine if r["kind"] == k)) for s in ("correct", "refused", "wrong")
                )
                for k in [*KINDS, "trap"]
            },
        }
    report = {
        "seed": pack["seed"],
        "platform": platform.platform(),
        "python": platform.python_version(),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "external_calls": 0,
        "summary": summary,
        "rows": rows,
    }
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report | {"rows": len(rows)}, ensure_ascii=False, indent=1))
    for r in [r for r in rows if r["state"] == "wrong"][:10]:
        print(r)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["make", "run"])
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--seed", type=int, default=20261224)
    args = parser.parse_args()
    if args.command == "make":
        make(args.dir, args.seed)
    else:
        run(args.dir, args.out or args.dir / "result.json")
