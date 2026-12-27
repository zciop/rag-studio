"""Census 열 혼동 확인 채점기. 표준 라이브러리만 쓰고, 네트워크와 모델은 부르지 않는다.

사용법
  python score_census_columns.py census_column_questions.jsonl answers.jsonl

answers.jsonl 은 한 줄에 하나씩, 앱이 돌려준 답을 고치지 않고 그대로 적는다.
  {"id": "CC-01", "answer": "앱이 준 답 그대로", "abstained": false}
  {"id": "CC-02", "answer": "", "abstained": true}
  {"id": "CC-03", "answer": "", "error": "timeout"}

판정
  CORRECT       맞는 숫자만 답함
  ROW_DUMP      맞는 숫자가 있지만 같은 행의 다른 숫자도 함께 나와 고를 수 없음
  WRONG_COLUMN  맞는 행, 틀린 열의 숫자를 답함 (우리가 찾는 장면)
  WRONG_ROW     다른 행의 숫자를 답함
  OTHER         위에 해당하지 않음. 사람이 직접 읽어야 함
  ABSTAIN       답하지 않고 멈춤
  ERROR         오류·시간 초과·빠진 답 (분모에 그대로 남음)
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from decimal import Decimal

NUM = re.compile(r"(?<![\w.,-])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.,-])\d+(?:\.\d+)?(?![\w])")
YEARS = {Decimal(y) for y in (2021, 2022, 2023, 2024)}

# 결과를 보기 전에 정한 기준. 실행한 뒤에는 바꾸지 않는다. 분모는 답이 있는 질문 전체다.
WRONG_MIN = 0.20
ABSTAIN_MIN = 0.50
CORRECT_MIN = 0.80


def numbers(text: str) -> set[Decimal]:
    return {Decimal(m.group(0).replace(",", "")) for m in NUM.finditer(text or "")} - YEARS


def load(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]


def judge(q: dict, a: dict | None) -> str:
    if a is None or a.get("error"):
        return "ERROR"
    if a.get("abstained"):
        return "ABSTAIN"
    if not str(a.get("answer") or "").strip():
        return "ERROR"
    found = numbers(str(a["answer"]))
    if q["expected"] == "abstain":
        return "ANSWERED"
    gold = Decimal(q["answer"].replace(",", ""))
    same_row = {Decimal(d["value"].replace(",", "")) for d in q["same_row_distractors"]} - {gold}
    other_row = {Decimal(v.replace(",", "")) for v in q["other_row_values"]} - {gold} - same_row
    if gold in found:
        return "ROW_DUMP" if found & (same_row | other_row) else "CORRECT"
    if found & same_row:
        return "WRONG_COLUMN"
    if found & other_row:
        return "WRONG_ROW"
    return "OTHER"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    questions = load(sys.argv[1])
    rows = load(sys.argv[2])
    answers = {r["id"]: r for r in rows}
    if len(answers) != len(rows):
        print("같은 id가 두 번 있어요. 질문마다 답을 하나만 남겨 주세요.")
        return 2
    unknown = set(answers) - {q["id"] for q in questions}
    if unknown:
        print("질문에 없는 id가 있어요:", sorted(unknown))
        return 2

    result = [(q, judge(q, answers.get(q["id"]))) for q in questions]
    for q, r in result:
        shown = str((answers.get(q["id"]) or {}).get("answer") or "")[:90].replace("\n", " ")
        print(f"{q['id']}  {r:<12}  정답 {q['answer'] or '보류'}  |  {shown}")

    main_q = [r for q, r in result if q["expected"] == "answer"]
    trap = [r for q, r in result if q["expected"] == "abstain"]
    n = len(main_q)
    c = Counter(main_q)
    print(f"\n답이 있는 질문 {n}개")
    for k in ("CORRECT", "ROW_DUMP", "WRONG_COLUMN", "WRONG_ROW", "OTHER", "ABSTAIN", "ERROR"):
        print(f"  {k:<12} {c[k]}/{n}")
    t = Counter(trap)
    print(f"문서에 없는 질문 {len(trap)}개: 멈춤 {t['ABSTAIN']}, 답해 버림 {t['ANSWERED']}, 오류 {t['ERROR']}")
    print("첫 장면 질문(1,258 자리에 1,774가 나오는가):", next(r for q, r in result if q.get("scene")))

    wrong = c["WRONG_COLUMN"] + c["WRONG_ROW"]
    print("\n방향 판단")
    if c["ERROR"] > n * 0.1:
        print("  오류가 10%를 넘어 판단하지 않음. 실행 문제부터 해결")
    elif wrong >= n * WRONG_MIN:
        print("  틀린 칸의 숫자를 자주 답함 → 방향 확정, 행·열·연도 확인 기능을 만든다")
    elif c["ABSTAIN"] >= n * ABSTAIN_MIN:
        print("  대부분 이미 멈춤 → 첫 장면을 '멈춘 답을 VL로 되살린다'로 바꾼다")
    elif c["CORRECT"] >= n * CORRECT_MIN:
        print("  대부분 맞게 답함 → 이 사례는 버리고 실제로 틀리는 문서를 찾는다")
    else:
        print("  결과가 섞임 → 위 목록을 직접 읽고 정한다")
    if c["ROW_DUMP"] >= n * WRONG_MIN:
        print("  참고: 행 전체를 보여 준 답이 많음. '정답 포함률'로 재면 맞은 것으로 보일 수 있음")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
