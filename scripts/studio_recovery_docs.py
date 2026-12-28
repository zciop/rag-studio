"""구조 손실 시험 문서를 만든다: 일반 글, 표, 이어지는 표, 다단, 스캔, 차트, 수식, 그림.

모든 값은 난수로 지어냈다. 실제 회사나 사람의 자료가 아니다. 표준 라이브러리와 PIL만 쓰고 외부 호출은 없다.
정답(gold)은 그린 값 그대로다. '이미지 판독기가 돌려줄 정답'(regions)은 MOCK 판독기가 쓰는 자료이며 모델 출력이 아니다.
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field
from typing import Any

WIDTH, HEIGHT = 595, 842
KINDS = ("text", "ruled", "borderless", "continued", "columns", "scan", "chart", "formula", "image")
NORMAL = ("text",)  # 복구할 것이 없는 문서. 모델 호출이 0회여야 한다
LOCAL = ("ruled", "borderless", "continued", "columns")  # 글자층과 좌표만으로 복구하는 문서


@dataclass
class Page:
    """왼쪽 위가 원점인 좌표로 그리는 PDF 한 쪽."""

    ops: list[str] = field(default_factory=list)
    images: list[tuple[int, int, bytes]] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # 표와 그림 밖에 그린 글. 쪽 전체를 읽는 MOCK 응답에 쓴다

    def text(self, x: float, y: float, value: str, size: float = 11, font: str = "F1", log: bool = True) -> None:
        if log and font != "F3":
            self.said.append(value)
        safe = value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        self.ops.append(f"BT /{font} {size} Tf {x:.1f} {HEIGHT - y:.1f} Td ({safe}) Tj ET")

    def line(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.ops.append(f"0.8 w {x0:.1f} {HEIGHT - y0:.1f} m {x1:.1f} {HEIGHT - y1:.1f} l S")

    def bar(self, x: float, y: float, w: float, h: float) -> None:
        self.ops.append(f"0.3 0.5 0.8 rg {x:.1f} {HEIGHT - y - h:.1f} {w:.1f} {h:.1f} re f 0 g")

    def image(self, x: float, y: float, w: float, h: float, picture: Any) -> None:
        rgb = picture.convert("RGB")
        self.images.append((rgb.width, rgb.height, rgb.tobytes()))
        self.ops.append(f"q {w:.1f} 0 0 {h:.1f} {x:.1f} {HEIGHT - y - h:.1f} cm /I{len(self.images)} Do Q")


def pdf(pages: list[Page]) -> bytes:
    objects: list[bytes] = [b"", b""]

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    def stream(head: str, data: bytes) -> int:
        packed = zlib.compress(data)
        return add(
            f"<< {head} /Filter /FlateDecode /Length {len(packed)} >>\nstream\n".encode() + packed + b"\nendstream"
        )

    names = {"F1": "Helvetica", "F2": "Helvetica-Bold", "F3": "Symbol"}
    fonts = {k: add(f"<< /Type /Font /Subtype /Type1 /BaseFont /{v} >>".encode()) for k, v in names.items()}
    refs = " ".join(f"/{k} {n} 0 R" for k, n in fonts.items())
    kids = []
    for p in pages:
        pics = [
            stream(
                f"/Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB /BitsPerComponent 8", d
            )
            for w, h, d in p.images
        ]
        xobj = " ".join(f"/I{i} {n} 0 R" for i, n in enumerate(pics, 1))
        content = stream("", "\n".join(p.ops).encode("latin-1"))
        kids.append(
            add(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] /Contents {content} 0 R "
                f"/Resources << /Font << {refs} >> /XObject << {xobj} >> >> >>".encode()
            )
        )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(f'{k} 0 R' for k in kids)}] >>".encode()
    out, at = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, 1):
        at.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(at) + 1}\n0000000000 65535 f \n".encode() + b"".join(
        f"{a:010d} 00000 n \n".encode() for a in at
    )
    out += f"trailer << /Size {len(at) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    return bytes(out)


SUBJECTS = ("Retail", "Energy", "Freight", "Clinic", "Library", "Harbor", "Forestry", "Transit")
ITEMS = ("Alpha", "Bravo", "Cedar", "Delta", "Ember", "Fjord", "Grove", "Haven", "Indigo", "Juniper")
FILLER = (
    "The review covers routine work completed by the regional teams during the period.",
    "Staff followed the published procedure and recorded each visit in the shared log.",
    "No change to the schedule is planned, and the next review follows the same steps.",
    "Questions about this note can be sent to the office that prepared the summary.",
)


def _numbers(rng: random.Random, rows: int, cols: int) -> list[list[str]]:
    seen: set[int] = set()
    while len(seen) < rows * cols:
        seen.add(rng.randint(1_100, 98_900))
    flat = rng.sample(sorted(seen), rows * cols)
    return [[f"{v:,}" for v in flat[r * cols : (r + 1) * cols]] for r in range(rows)]


def _grid(p: Page, x: float, y: float, header: list[str] | None, rows: list[list[str]], ruled: bool) -> float:
    """표를 그리고 아래 끝 y를 돌려준다."""
    lines = [*([header] if header else []), *rows]
    high, first, wide = 24, 130, 100
    right = x + first + wide * (len(rows[0]) - 1)
    for i, row in enumerate(lines):
        base = y + high * i + 16
        for c, value in enumerate(row):
            left = x + (6 if c == 0 else first + wide * (c - 1) + 30)
            p.text(left, base, value, font="F2" if header and i == 0 else "F1", log=False)
        if ruled:
            p.line(x, y + high * i, right, y + high * i)
    bottom = y + high * len(lines)
    if ruled:
        p.line(x, bottom, right, bottom)
        for c in range(len(rows[0]) + 1):
            at = x if c == 0 else x + first + wide * (c - 1)
            p.line(at, y, at, bottom)
    return bottom


def _picture(width: int, height: int) -> tuple[Any, Any, Any]:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (width, height), "white")
    return image, ImageDraw.Draw(image), ImageFont.load_default(26)


def _table_picture(header: list[str], rows: list[list[str]], title: str) -> Any:
    image, d, font = _picture(1100, 120 + 56 * (len(rows) + 1))
    d.text((40, 30), title, fill="black", font=font)
    for r, row in enumerate([header, *rows]):
        for c, value in enumerate(row):
            d.text((40 + 270 * c, 100 + 56 * r), value, fill="black", font=font)
        d.line((30, 90 + 56 * r, 1080, 90 + 56 * r), fill="black", width=2)
    return image


def _body(p: Page, y: float, lines: int = 4) -> float:
    for i in range(lines):
        p.text(60, y + 16 * i, FILLER[i % len(FILLER)])
    return y + 16 * lines


def document(kind: str, seed: str) -> dict[str, Any]:
    """{name, kind, data, questions, regions}. questions의 근거는 쪽 번호와 값이다."""
    rng = random.Random(f"{seed}:{kind}")
    subject = f"{rng.choice(SUBJECTS)} {rng.randint(100, 999)}"
    years = [str(y) for y in range(2021, 2024)]
    names = rng.sample(ITEMS, 6)
    values = _numbers(rng, 6, 3)
    header, rows = ["Item", *years], [[n, *v] for n, v in zip(names, values, strict=True)]
    title = f"{subject} volume report"
    first = Page()
    pages, regions = [first], []

    def ask(r: int, c: int, page: int) -> dict[str, Any]:
        return {
            "question": f"What is the {years[c]} value of {names[r]} in the {title}?",
            "answer": values[r][c],
            "page": page,
            "row": names[r],
            "column": years[c],
        }

    table = {"title": title, "unit": "", "label_columns": 1, "header_rows": [header], "rows": rows}
    picks = [(r, rng.randrange(3)) for r in rng.sample(range(6), 2)]
    questions = [ask(r, c, 1) for r, c in picks]
    if kind != "scan":
        first.text(60, 70, title, 16, "F2")
    if kind == "text":
        y = _body(first, 110)
        facts = [(names[i], f"{rng.randint(1_100, 98_900):,}") for i in range(2)]
        for i, (n, v) in enumerate(facts):
            first.text(60, y + 20 + 18 * i, f"The {n} station in the {title} handled {v} parcels in 2023.")
        questions = [
            {"question": f"How many parcels did the {n} station handle in the {title}?", "answer": v, "page": 1}
            for n, v in facts
        ]
    elif kind in ("ruled", "borderless"):
        _body(first, _grid(first, 60, 110, header, rows, kind == "ruled") + 40)
    elif kind == "continued":
        for i in range(34):
            first.text(60, 110 + 16 * i, FILLER[i % len(FILLER)])
        _grid(first, 60, 690, header, rows[:3], True)
        second = Page()
        _body(second, _grid(second, 60, 50, None, rows[3:], True) + 40)
        pages.append(second)
        questions = [ask(1, picks[0][1], 1), ask(4, picks[1][1], 2)]
    elif kind == "columns":
        left = [
            f"The {names[0]} depot in {subject}",
            f"moved {values[0][0]} crates during 2023",
            "and kept the same crew.",
        ]
        right = [
            f"The {names[1]} depot in {subject}",
            f"moved {values[1][0]} crates during 2023",
            "with two extra vehicles.",
        ]
        pad = ["Teams logged each visit on", "paper before the weekly call", "and checked the totals twice."]
        for i, (a, b) in enumerate(zip([*left, *pad, *pad], [*right, *pad, *pad], strict=True)):
            first.text(60, 120 + 16 * i, a)
            first.text(320, 120 + 16 * i, b)
        questions = [
            {
                "question": f"How many crates did the {names[i]} depot in {subject} move during 2023?",
                "answer": values[i][0],
                "page": 1,
            }
            for i in range(2)
        ]
    elif kind == "scan":
        first.image(0, 0, WIDTH, HEIGHT, _scan(header, rows, title))
        regions = [{"page": 1, "kind": "scan", "output": {"blocks": [], "tables": [table]}}]
    elif kind == "image":
        first.image(60, 110, 440, 200, _table_picture(header, rows, title))
        _body(first, 350)
        regions = [{"page": 1, "kind": "image", "output": {"blocks": [], "tables": [table]}}]
    elif kind == "chart":
        c = picks[0][1]
        series = [row[c + 1] for row in rows]
        top = max(int(v.replace(",", "")) for v in series)
        first.line(80, 130, 80, 330)
        first.line(80, 330, 500, 330)
        for i, (n, v) in enumerate(zip(names, series, strict=True)):
            h = 180 * int(v.replace(",", "")) / top
            first.bar(100 + 66 * i, 330 - h, 40, h)
            first.text(98 + 66 * i, 345, n, 9, log=False)
        _body(first, 400)
        small = {
            **table,
            "header_rows": [["Item", years[c]]],
            "rows": [[n, v] for n, v in zip(names, series, strict=True)],
        }
        regions = [{"page": 1, "kind": "chart", "output": {"blocks": [], "tables": [small]}}]
        questions = [ask(r, c, 1) for r, _ in picks]
    elif kind == "formula":
        y = _body(first, 110)
        a, b = rng.randint(2, 9), rng.randint(11, 99)
        first.text(120, y + 30, "S", 13, "F1")
        first.text(135, y + 30, "= \xe5 a", 13, "F3")  # Symbol 글꼴의 합 기호
        first.text(175, y + 24, "2", 8, "F1")
        first.text(190, y + 30, "\xb4 b \xa3 l", 13, "F3")
        _body(first, y + 70)
        said = f"S = \\sum a^2 \\times b \\le \\lambda, with a = {a} and b = {b} for the {title}."
        regions = [
            {
                "page": 1,
                "kind": "formula",
                "output": {"blocks": [{"kind": "text", "text": said, "citation": "S ="}], "tables": []},
            }
        ]
        questions = [{"question": f"Which formula with sum gives S for the {title}?", "answer": "\\sum a^2", "page": 1}]
    else:
        raise ValueError(kind)
    inside = {r["page"]: r["output"] for r in regions}
    if kind in ("ruled", "borderless"):
        inside = {1: {"blocks": [], "tables": [table]}}
    elif kind == "continued":
        inside = {
            1: {"blocks": [], "tables": [{**table, "rows": rows[:3]}]},
            2: {"blocks": [], "tables": [{**table, "rows": rows[3:]}]},
        }
    whole = {}
    for n, page in enumerate(pages, 1):
        got = inside.get(n, {"blocks": [], "tables": []})
        said = [{"kind": "text", "text": "\n".join(page.said), "citation": page.said[0]}] if page.said else []
        whole[n] = {"blocks": [*said, *got["blocks"]], "tables": got["tables"]}
    missing = next(n for n in ITEMS if n not in names)
    absent = {"question": f"What is the 2023 value of {missing} in the {title}?", "answer": None, "page": None}
    return {
        "name": f"{kind}-{seed}.pdf",
        "kind": kind,
        "title": title,
        "data": pdf(pages),
        "questions": [*questions, absent],
        "regions": regions,
        "pages": whole,
    }


def _scan(header: list[str], rows: list[list[str]], title: str) -> Any:
    image, _, _ = _picture(1240, 1754)
    image.paste(_table_picture(header, rows, title), (70, 160))
    return image


def split(name: str, per_kind: int) -> list[dict[str, Any]]:
    """dev·val·sealed는 난수 씨앗이 다른 문서다. 한 문서가 두 묶음에 들어가지 않는다."""
    return [document(kind, f"{name}{i}") for i in range(per_kind) for kind in KINDS]
