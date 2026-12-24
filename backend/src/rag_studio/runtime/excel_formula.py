"""Bounded same-sheet numeric formulas with explicit dependency provenance; never executes Excel code."""

from __future__ import annotations

import io
import re
from decimal import Decimal, DecimalException, localcontext
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field

from ..adapters.xlsx_layout import read_layout
from ..adapters.xlsx_parser import MAX_ROWS, MAX_SHEETS, validate_archive
from . import structured_csv, structured_xlsx

CELL = re.compile(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,5})")
TOKEN = re.compile(r"\s*(\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,5}|[A-Za-z]+|[0-9]+(?:\.[0-9]+)?|[+*/(),:-])")
MAX_DEPS = 2000


class FormulaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet: str = Field(min_length=1, max_length=128)
    cell: str = Field(min_length=2, max_length=12)


def address(raw: str) -> str:
    match = CELL.fullmatch(raw)
    if match is None:
        raise ValueError("유효한 셀 주소를 입력하세요")
    col, row = match.groups()
    col = col.upper()
    if col not in {get_column_letter(i) for i in range(1, structured_xlsx.MAX_COLUMNS + 1)} or int(row) > MAX_ROWS:
        raise ValueError("셀 주소 한도를 넘었어요")
    return col + row


class Calculator:
    def __init__(self, values: dict[str, Any], formulas: set[str]) -> None:
        self.values = values
        self.formulas = formulas
        self.calls = 0
        self.cache: dict[str, Decimal] = {}
        self.active: set[str] = set()
        self.dependencies: dict[str, dict[str, str]] = {}

    def cell(self, raw: str) -> Decimal:
        self.calls += 1
        if self.calls > 20_000:
            raise ValueError("누적 참조 연산 한도 초과")
        name = address(raw)
        if name in self.active or len(self.active) >= 32:
            raise ValueError("순환 참조 또는 수식 깊이 한도")
        if name in self.cache:
            return self.cache[name]
        if len(self.dependencies) + len(self.active) >= MAX_DEPS:
            raise ValueError("참조 셀 한도 초과")
        value = self.values.get(name)
        self.active.add(name)
        try:
            if name in self.formulas and isinstance(value, str) and value.startswith("="):
                number = Parser(value[1:], self).parse()
                source = value
            elif type(value) in (int, float, Decimal):
                number = structured_csv._numeric(str(value))
                source = str(value)
            else:
                raise ValueError("빈 셀·문자·날짜·논리·오류값은 수식 참조에서 지원하지 않아요")
            number = structured_csv._numeric(str(number.normalize()))
            self.cache[name] = number
            self.dependencies[name] = {"cell": name, "source": source, "value": str(number)}
            return number
        finally:
            self.active.remove(name)

    def span(self, left: str, right: str) -> list[Decimal]:
        from openpyxl.utils.cell import range_boundaries

        c1, r1, c2, r2 = range_boundaries(f"{address(left)}:{address(right)}")
        if c1 is None or r1 is None or c2 is None or r2 is None:
            raise ValueError("유효한 셀 범위가 아니에요")
        if c1 > c2 or r1 > r2 or (c2 - c1 + 1) * (r2 - r1 + 1) > MAX_DEPS:
            raise ValueError("범위 참조 한도 초과")
        return [self.cell(f"{get_column_letter(c)}{r}") for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


class Parser:
    def __init__(self, expression: str, calculator: Calculator) -> None:
        if not 1 <= len(expression) <= 500:
            raise ValueError("수식 길이 한도")
        self.tokens: list[str] = []
        self.calculator = calculator
        i = 0
        expression = expression.strip()
        while i < len(expression):
            match = TOKEN.match(expression, i)
            if match is None:
                raise ValueError("지원하지 않는 수식 문법")
            self.tokens.append(match.group(1).upper())
            i = match.end()
        self.i = 0
        if len(self.tokens) > 120:
            raise ValueError("수식 토큰 한도")

    def peek(self) -> str:
        return self.tokens[self.i] if self.i < len(self.tokens) else ""

    def pop(self) -> str:
        token = self.peek()
        if not token:
            raise ValueError("불완전한 수식")
        self.i += 1
        return token

    def expect(self, token: str) -> None:
        if self.pop() != token:
            raise ValueError("잘못된 수식 구문")

    def parse(self) -> Decimal:
        number = self.expression()
        if self.peek():
            raise ValueError("지원하지 않는 수식 문법")
        return number

    def expression(self) -> Decimal:
        result = self.term()
        while self.peek() in ("+", "-"):
            op = self.pop()
            value = self.term()
            result = result + value if op == "+" else result - value
        return result

    def term(self) -> Decimal:
        result = self.factor()
        while self.peek() in ("*", "/"):
            op = self.pop()
            value = self.factor()
            result = result * value if op == "*" else result / value
        return result

    def factor(self) -> Decimal:
        token = self.pop()
        if token in ("+", "-"):
            value = self.factor()
            return value if token == "+" else -value
        if token == "(":
            value = self.expression()
            self.expect(")")
            return value
        if CELL.fullmatch(token):
            return self.calculator.cell(token)
        if token in ("SUM", "AVERAGE", "MIN", "MAX"):
            self.expect("(")
            values: list[Decimal] = []
            while True:
                if CELL.fullmatch(self.peek()) and self.i + 1 < len(self.tokens) and self.tokens[self.i + 1] == ":":
                    left = self.pop()
                    self.expect(":")
                    values.extend(self.calculator.span(left, self.pop()))
                else:
                    values.append(self.expression())
                if len(values) > MAX_DEPS:
                    raise ValueError("함수 입력 한도")
                if self.peek() != ",":
                    break
                self.pop()
            self.expect(")")
            if token == "SUM":
                return sum(values, Decimal(0))
            if token == "AVERAGE":
                return sum(values, Decimal(0)) / len(values)
            return min(values) if token == "MIN" else max(values)
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", token):
            return structured_csv._numeric(token)
        raise ValueError("지원하지 않는 함수 또는 참조")


def execute(data: bytes, request: FormulaRequest) -> dict[str, Any]:
    if len(data) > structured_xlsx.MAX_BYTES:
        raise ValueError("Excel 파일 크기 한도")
    validate_archive(data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.sheetnames) > MAX_SHEETS or request.sheet not in [
            s.title for s in book.worksheets if s.sheet_state == "visible"
        ]:
            raise ValueError("표시된 시트를 선택하세요")
        sheet = book[request.sheet]
        path = getattr(sheet, "_worksheet_path", None)
        if not isinstance(path, str):
            raise ValueError("시트 구조 확인 필요")
        if read_layout(data, path).merges:
            raise ValueError("병합 셀이 있는 시트는 직접 계산하지 않아요")
        sheet.reset_dimensions()
        values: dict[str, Any] = {}
        formulas: set[str] = set()
        seen = 0
        for row_no, row in enumerate(sheet.iter_rows(), 1):
            seen += len(row)
            if row_no > MAX_ROWS or len(row) > structured_xlsx.MAX_COLUMNS or seen > structured_xlsx.MAX_CELLS:
                raise ValueError("셀 처리 한도")
            for col, cell in enumerate(row, 1):
                if cell.value is not None:
                    name = f"{get_column_letter(col)}{row_no}"
                    values[name] = cell.value
                    if cell.data_type == "f":
                        formulas.add(name)
        calc = Calculator(values, formulas)
        target = address(request.cell)
        with localcontext() as ctx:
            ctx.prec = 50
            value = calc.cell(target)
        return {
            "sheet": request.sheet,
            "cell": target,
            "value": str(value),
            "dependencies": list(calc.dependencies.values()),
            "arithmetic": "decimal precision 50; bounded numeric subset; not Excel equivalence",
        }
    except (DecimalException, RecursionError) as exc:
        raise ValueError("수식 연산 오류 또는 범위 초과") from exc
    finally:
        book.close()
