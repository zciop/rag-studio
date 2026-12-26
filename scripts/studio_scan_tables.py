"""스캔 한국어 표 20쪽과 정답을 만들고, 읽은 결과를 채점한다(docs/P2_02_REAL_CALL_PREP.md 7장의 자료).

모두 이 스크립트가 지어낸 가상의 값이다. 실제 회사나 사람의 자료가 아니다.
- make: benchmarks/scan-tables-v1.pdf(그림만 든 PDF)와 scan-tables-v1.json(정답·질문·해시)을 만든다
- check: 저장된 PDF와 정답이 고정한 해시와 같은지 본다. 모델을 부르기 전에 먼저 돌린다
- score: 읽은 표를 정답과 견준다. 입력은 {"pages": [{"page": 1, "rows": [["구분", "1월"], ["서울", "120"]]}]}

정답은 그림을 그린 값 그대로라서 옮겨 적다 틀릴 일이 없다. 외부 호출은 하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import re
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PDF = ROOT / "benchmarks" / "scan-tables-v1.pdf"
GOLD = ROOT / "benchmarks" / "scan-tables-v1.json"
SEED = "scan-tables-v1"
WIDTH, HEIGHT = 1240, 1754  # A4 150dpi

# (제목, 단위, 열 묶음 → 열, 행 묶음 → 행). 묶음 이름이 비면 묶지 않은 표다.
Heads = list[tuple[str, list[str]]]
TOPICS: list[tuple[str, str, Heads, Heads]] = [
    ("지점별 분기 매출", "백만원", [("", ["1분기", "2분기", "3분기", "4분기"])], [("", ["서울", "부산", "대구"])]),
    ("부서별 인원 현황", "명", [("2024년", ["남", "여"]), ("2025년", ["남", "여"])], [("", ["개발", "영업", "지원"])]),
    ("제품별 불량률", "%", [("", ["4월", "5월", "6월"])], [("A동", ["조립", "도장"]), ("B동", ["조립", "포장"])]),
    ("월별 에너지 사용량", "MWh", [("", ["전기", "가스", "증기"])], [("", ["1월", "2월", "3월", "4월"])]),
    (
        "시설 보수 예산",
        "천원",
        [("예산", ["당초", "변경"]), ("집행", ["누계"])],
        [("", ["지붕", "배관", "도로", "조명"])],
    ),
    ("도서관 이용 통계", "명", [("", ["평일", "주말", "공휴일"])], [("", ["중앙", "북부", "남부", "어린이"])]),
    ("재고 조사표", "개", [("창고", ["1창고", "2창고"]), ("매장", ["본점", "분점"])], [("", ["볼트", "너트", "와셔"])]),
    (
        "노선별 승객 수",
        "천명",
        [("", ["2023", "2024", "2025"])],
        [("간선", ["101", "102"]), ("지선", ["7711", "7712"])],
    ),
    ("급식 식재료 단가", "원", [("", ["3월", "6월", "9월", "12월"])], [("", ["쌀", "두부", "계란"])]),
    (
        "수질 검사 결과",
        "mg/L",
        [("상류", ["오전", "오후"]), ("하류", ["오전", "오후"])],
        [("", ["질소", "인", "염소"])],
    ),
]
# 앞 10쪽은 앞의 조건, 뒤 10쪽은 같은 주제를 다른 값과 조건으로 다시 낸다. 재기 전에 정했고 결과를 보고 바꾸지 않는다.
CONDITIONS = [
    "깨끗함", "기울어짐", "흐린 인쇄", "잡음", "낮은 해상도",
    "세로선 없음", "도장 겹침", "그림자", "번짐", "선 없음",
    "기울어짐+잡음", "흐린 인쇄+세로선 없음", "낮은 해상도+번짐", "도장 겹침+기울어짐", "그림자+잡음",
    "선 없음+기울어짐", "번짐+흐린 인쇄", "잡음+세로선 없음", "낮은 해상도+기울어짐", "도장 겹침+번짐",
]  # fmt: skip
UNRULED = ("선 없음", "세로선 없음")


def _value(rng: random.Random, unit: str) -> str:
    if unit == "%":
        return f"{rng.uniform(0.1, 9.9):.2f}"
    if unit == "mg/L":
        return f"{rng.uniform(0.01, 4.9):.3f}"
    if unit in ("명", "개"):
        return f"{rng.randint(12, 980):,}"
    if rng.random() < 0.12:
        return f"△{rng.randint(10, 999):,}" if unit in ("백만원", "천원") else f"{rng.randint(1000, 99999):,}"
    return f"{rng.randint(1000, 98765):,}"


def number(text: str) -> float | None:
    """'△1,234'와 '(1,234)'는 음수다."""
    t = unicodedata.normalize("NFKC", text).replace(",", "").replace(" ", "")
    minus = t.startswith(("△", "▲", "-", "−", "("))
    m = re.search(r"\d+(?:\.\d+)?", t)
    return None if m is None else float(m[0]) * (-1 if minus else 1)


def pages() -> list[dict[str, Any]]:
    out = []
    for i, condition in enumerate(CONDITIONS):
        title, unit, cols, rows = TOPICS[i % len(TOPICS)]
        rng = random.Random(f"{SEED}:{i}")
        names = [(g, c) for g, members in cols for c in members]
        cells = [
            {"row": [x for x in (g, r) if x], "column": [x for x in name if x], "value": _value(rng, unit)}
            for g, members in rows
            for r in members
            for name in names
        ]
        asked = cells[rng.randrange(len(cells))]
        same = [c for c in cells if c["row"] == asked["row"] and c is not asked]
        other = same[rng.randrange(len(same))]
        a, b = number(asked["value"]), number(other["value"])
        assert a is not None and b is not None
        digits = max(len(x.partition(".")[2]) for x in (asked["value"], other["value"]))
        where = " ".join(asked["row"])
        out.append(
            {
                "page": i + 1,
                "title": f"{title} ({'가' if i < len(TOPICS) else '나'})",
                "unit": unit,
                "condition": condition,
                "header_rows": 2 if any(g for g, _ in cols) else 1,
                "label_columns": 2 if any(g for g, _ in rows) else 1,
                "cells": cells,
                "questions": [
                    {
                        "question": f"{title}에서 {where}의 {' '.join(asked['column'])} 값은?",
                        "answer": asked["value"],
                        "kind": "lookup",
                    },
                    {
                        "question": f"{title}에서 {where}의 {' '.join(asked['column'])}은 "
                        f"{' '.join(other['column'])}보다 얼마나 많은가?",
                        "answer": f"{a - b:.{digits}f}",
                        "kind": "difference",
                    },
                ],
            }
        )
    return out


def draw(page: dict[str, Any], font_file: Path) -> Any:
    """한 쪽을 그린다. 상태(기울어짐, 잡음 등)는 쪽 번호로 정한 난수라 다시 그려도 같다."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

    title, unit, cols, rows = TOPICS[(page["page"] - 1) % len(TOPICS)]
    condition, rng = page["condition"], random.Random(f"{SEED}:draw:{page['page']}")
    ink = 150 if "흐린 인쇄" in condition else 25
    image = Image.new("L", (WIDTH, HEIGHT), 252)
    d = ImageDraw.Draw(image)
    big, mid = ImageFont.truetype(str(font_file), 40), ImageFont.truetype(str(font_file), 26)
    d.text((120, 130), page["title"], font=big, fill=ink)
    d.text((WIDTH - 120, 200), f"(단위: {unit})", font=mid, fill=ink, anchor="ra")
    left, top, right, high = 120, 250, WIDTH - 120, 62
    labels, heads = page["label_columns"], page["header_rows"]
    names = [c for _, members in cols for c in members]
    label_width = 170
    step = (right - left - label_width * labels) // len(names)
    x_of = [left + label_width * i for i in range(labels)]
    x_of += [left + label_width * labels + step * i for i in range(len(names) + 1)]
    count = sum(len(members) for _, members in rows)
    bottom = top + high * (heads + count)
    ruled, columns_ruled = (
        "선 없음" not in condition.replace("세로선 없음", ""),
        not any(u in condition for u in UNRULED),
    )

    def text(x0: int, x1: int, y0: int, y1: int, value: str, right_side: bool = False) -> None:
        at = (x1 - 14, (y0 + y1) // 2) if right_side else ((x0 + x1) // 2, (y0 + y1) // 2)
        d.text(at, value, font=mid, fill=ink, anchor="rm" if right_side else "mm")

    def line(*xy: int) -> None:
        d.line(xy, fill=ink, width=2)

    if ruled:
        for y in (top, top + high * heads, bottom):
            line(left, y, x_of[-1], y)
    if columns_ruled:
        for x in (left, x_of[labels], x_of[-1]):
            line(x, top, x, bottom)
    text(left, x_of[labels], top, top + high * heads, "구분")
    at = labels
    for group, members in cols:
        if heads == 2:
            text(x_of[at], x_of[at + len(members)], top, top + high, group)
            if ruled:
                line(x_of[at], top + high, x_of[at + len(members)], top + high)
        for k, name in enumerate(members):
            text(x_of[at + k], x_of[at + k + 1], top + high * (heads - 1), top + high * heads, name)
            if columns_ruled:
                line(x_of[at + k], top + (high if k and heads == 2 else 0), x_of[at + k], bottom)
        at += len(members)
    values = iter(page["cells"])
    y = top + high * heads
    for group, members in rows:
        if labels == 2:
            text(x_of[0], x_of[1], y, y + high * len(members), group)
            if columns_ruled:
                line(x_of[1], y, x_of[1], y + high * len(members))
        for k, name in enumerate(members):
            text(x_of[labels - 1], x_of[labels], y, y + high, name)
            for c in range(len(names)):
                text(x_of[labels + c], x_of[labels + c + 1], y, y + high, next(values)["value"], True)
            y += high
            if ruled:
                line(left if k == len(members) - 1 else x_of[labels - 1], y, x_of[-1], y)
    d.text((120, bottom + 40), "※ 시험용으로 지어낸 값입니다.", font=mid, fill=ink)
    if "도장 겹침" in condition:
        cx, cy = rng.randint(x_of[labels], right - 100), rng.randint(top + high * heads, bottom)
        d.ellipse((cx - 85, cy - 85, cx + 85, cy + 85), outline=130, width=7)
        d.text((cx, cy), "확인", font=big, fill=130, anchor="mm")
    if "그림자" in condition:
        shade = Image.linear_gradient("L").rotate(90).resize((WIDTH, HEIGHT)).point(lambda v: 130 + v * 125 // 255)
        image = ImageChops.multiply(image, shade)
    if "기울어짐" in condition:
        angle = rng.choice((-1, 1)) * rng.uniform(1.0, 2.2)
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=252)
    if "번짐" in condition:
        image = image.filter(ImageFilter.GaussianBlur(1.6))
    if "낮은 해상도" in condition:
        image = image.resize((WIDTH * 45 // 100, HEIGHT * 45 // 100), Image.Resampling.BILINEAR)
        image = image.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
    if "잡음" in condition:
        dots = Image.frombytes("L", (WIDTH // 2, HEIGHT // 2), rng.randbytes((WIDTH // 2) * (HEIGHT // 2)))
        specks = dots.point(lambda v: 90 if v < 5 else 255).resize((WIDTH, HEIGHT), Image.Resampling.NEAREST)
        image = ImageChops.multiply(image, specks)
    return image


def make(font_file: Path) -> dict[str, Any]:
    book = pages()
    images = [draw(p, font_file) for p in book]
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=150.0, quality=70)
    # 만든 시각이 파일에 들어가면 해시가 매번 달라진다.
    raw = re.sub(rb"/(CreationDate|ModDate) \(D:\d{14}Z?\)", rb"/\1 (D:20261226000000Z)", out.getvalue())
    PDF.write_bytes(raw)
    gold = {
        "version": SEED,
        "note": "모든 값은 시험용으로 지어냈다. 정답은 그림을 그린 값 그대로다. 결과를 본 뒤 바꾸지 않는다.",
        "font": "Pretendard Regular (SIL OFL 1.1)",
        "file": PDF.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "gold_sha256": digest(book),
        "cells": sum(len(p["cells"]) for p in book),
        "pages": book,
    }
    GOLD.write_text(json.dumps(gold, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return gold


def digest(book: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(book, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def check() -> dict[str, Any]:
    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    if hashlib.sha256(PDF.read_bytes()).hexdigest() != gold["sha256"]:
        raise SystemExit("스캔 PDF가 고정한 해시와 달라요")
    if digest(gold["pages"]) != gold["gold_sha256"] or gold["pages"] != pages():
        raise SystemExit("정답이 고정한 값과 달라요")
    return gold


def _norm(text: Any) -> str:
    return re.sub(r"[\s·.,:]", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


def score(gold: dict[str, Any], read: dict[str, Any]) -> dict[str, Any]:
    """행 이름이 같은 줄에서, 이름 칸 뒤의 같은 순서 칸을 견준다. 부호까지 같은 수면 맞다.

    읽지 못한 쪽의 칸은 모두 틀림으로 센다."""
    got = {p.get("page"): [[str(c or "") for c in row] for row in p.get("rows") or []] for p in read.get("pages") or []}
    per = []
    for page in gold["pages"]:
        rows = got.get(page["page"], [])
        width = len({tuple(c["column"]) for c in page["cells"]})
        height = len(page["cells"]) // width
        right, used = 0, set()
        for r in range(height):
            wanted = page["cells"][r * width : (r + 1) * width]
            name = _norm(wanted[0]["row"][-1])
            at = next((i for i, row in enumerate(rows) if i not in used and name in [_norm(c) for c in row]), None)
            if at is None:
                continue
            used.add(at)
            start = [_norm(c) for c in rows[at]].index(name) + 1
            for c, cell in enumerate(wanted):
                said = rows[at][start + c] if start + c < len(rows[at]) else ""
                right += number(said) is not None and number(said) == number(cell["value"])
        shape = len(rows) == height + page["header_rows"] and all(
            len(row) == width + page["label_columns"] for row in rows
        )
        per.append(
            {
                "page": page["page"],
                "condition": page["condition"],
                "right": right,
                "cells": len(page["cells"]),
                "shape": bool(rows) and shape,
            }
        )
    total = sum(p["cells"] for p in per)
    return {
        "cell_accuracy": round(sum(p["right"] for p in per) / total, 4),
        "right": sum(p["right"] for p in per),
        "cells": total,
        "shape_match": sum(p["shape"] for p in per),
        "pages": per,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("make", "check", "score"))
    ap.add_argument("--font", type=Path, help="make: Pretendard-Regular.otf 경로")
    ap.add_argument("--read", type=Path, help="score: 읽은 결과 JSON")
    a = ap.parse_args()
    if a.command == "make":
        if a.font is None:
            ap.error("--font가 필요해요")
        gold = make(a.font)
        print(f"{len(gold['pages'])}쪽, 셀 {gold['cells']}개, {PDF.stat().st_size:,}바이트, {gold['sha256'][:12]}")
    elif a.command == "check":
        gold = check()
        print(f"고정한 자료와 같아요: {len(gold['pages'])}쪽, 셀 {gold['cells']}개")
    else:
        if a.read is None:
            ap.error("--read가 필요해요")
        print(json.dumps(score(check(), json.loads(a.read.read_text(encoding="utf-8"))), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
