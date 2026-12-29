"""README 두 언어와 영어 데모의 수치를 저장소의 증거 파일과 대조한다. 모델·네트워크·유료 호출을 쓰지 않는다.

주장마다 두 README의 문구, 증거 파일의 자리, 분수와 백분율의 관계를 scripts/readme_claims.json에 적어 둔다.
README의 분수·백분율이 어느 주장에도 들어 있지 않으면 실패한다. 그래서 근거 없는 수치를 새로 적을 수 없다.
측정을 다시 하는 도구가 아니다. 문서와 증거 파일이 서로 같은지만 본다.

사용: uv run python scripts/studio_readme_check.py [--json]
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections import Counter
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLAIMS = Path(__file__).with_name("readme_claims.json")
READMES = {"en": "README.md", "ko": "README.ko.md"}
REPLAY = "docs/replay/index.html"
NUMBER = re.compile(r"(?<![A-Za-z0-9_/.-])(?:\d+/\d+(?![A-Za-z0-9_/-])|\d+(?:\.\d+)?%)")
LINK = re.compile(r"\]\([^)]*\)|https?://\S+|`[^`]*`")


def plain(text: str) -> str:
    """강조 표시와 줄바꿈을 뺀 글. 링크 주소와 코드는 지운다."""
    text = LINK.sub(" ", text).replace("**", "")
    return re.sub(r"\s+", " ", text)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.skip = ""
        self.out: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script"):
            self.skip = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self.skip:
            self.skip = ""

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def page_text(source: str) -> str:
    """화면에 보이는 영어 글."""
    page = _Page()
    page.feed(source)
    return re.sub(r"\s+", " ", html.unescape(" ".join(page.out)))


def _at(data: Any, path: str) -> Any:
    for key in path.split("/"):
        data = data[int(key)] if isinstance(data, list) else data[key]
    return data


def evidence_errors(root: Path, items: list[dict[str, Any]]) -> list[str]:
    bad: list[str] = []
    for e in items:
        path = root / e["file"]
        if not path.is_file():
            bad.append(f"증거 파일 없음: {e['file']}")
        elif "text" in e:
            if plain(e["text"]) not in plain(path.read_text(encoding="utf-8")):
                bad.append(f"{e['file']}에 이 글이 없음: {e['text']}")
        else:
            try:
                found = _at(json.loads(path.read_text(encoding="utf-8")), e["path"])
            except (KeyError, IndexError, ValueError, TypeError):
                bad.append(f"{e['file']}에 이 자리가 없음: {e['path']}")
                continue
            if "where" in e:  # 문항별 판정을 직접 센다
                found = sum(all(row.get(k) == v for k, v in e["where"].items()) for row in found)
            if found != e["value"]:
                bad.append(f"{e['file']} {e['path']} = {found!r}, 주장은 {e['value']!r}")
    return bad


def math_errors(pairs: list[list[str]]) -> list[str]:
    bad = []
    for fraction, percent in pairs:
        top, bottom = map(Decimal, fraction.split("/"))
        shown = Decimal(percent.rstrip("%"))
        exact = top * 100 / bottom
        step = Decimal(1).scaleb(int(shown.as_tuple().exponent))
        if shown not in {exact.quantize(step, r) for r in (ROUND_HALF_UP, ROUND_HALF_EVEN)}:
            bad.append(f"{fraction}은 {exact:.2f}%인데 {percent}로 적음")
    return bad


def uncovered(text: str, snippets: list[str]) -> list[str]:
    """어느 주장에도 들어 있지 않은 수치와 그 앞뒤 글."""
    spans = []
    for snippet in snippets:
        start = text.find(snippet)
        while snippet and start >= 0:
            spans.append((start, start + len(snippet)))
            start = text.find(snippet, start + 1)
    return [
        "…" + text[max(0, m.start() - 40) : m.end() + 20].strip() + "…"
        for m in NUMBER.finditer(text)
        if not any(a <= m.start() and m.end() <= b for a, b in spans)
    ]


def sections(text: str) -> list[tuple[int, Counter[str]]]:
    """제목 단계와, 그 절에 나오는 수치."""
    parts = re.split(r"^(#{2,3}) .*$", text, flags=re.M)
    heads = [2, *(len(x) for x in parts[1::2])]
    return [(h, Counter(NUMBER.findall(plain(body)))) for h, body in zip(heads, parts[::2], strict=True)]


def check(root: Path = ROOT, claims: list[dict[str, Any]] | None = None, replay: bool = True) -> list[dict[str, str]]:
    """확인한 것마다 {id, status, detail}. status는 passed 또는 failed."""
    if claims is None:
        claims = json.loads(CLAIMS.read_text(encoding="utf-8"))["claims"]
    raw = {lang: (root / name).read_text(encoding="utf-8") for lang, name in READMES.items()}
    texts = {lang: plain(text) for lang, text in raw.items()}
    names = dict(READMES)
    if replay:
        texts["replay"] = page_text((root / REPLAY).read_text(encoding="utf-8"))
        names["replay"] = REPLAY
    out: list[dict[str, str]] = []

    def add(key: str, bad: list[str]) -> None:
        out.append({"id": key, "status": "failed" if bad else "passed", "detail": " / ".join(bad)})

    for c in claims:
        used = [lang for lang in texts if lang in c]
        if not used:
            continue
        bad = [f"{names[lang]}에 문구가 없음: {c[lang]}" for lang in used if plain(c[lang]) not in texts[lang]]
        if not c.get("evidence") and not c.get("not_a_result"):
            bad.append("증거도, 결과가 아니라는 설명도 없음")
        add(f"claim:{c['id']}", bad + evidence_errors(root, c.get("evidence", [])) + math_errors(c.get("math", [])))
    for lang, text in texts.items():
        add(f"no-unsupported-number:{names[lang]}", uncovered(text, [plain(c[lang]) for c in claims if lang in c]))
    en, ko = (sections(raw[lang]) for lang in ("en", "ko"))
    differ = [f"절 수 {len(en)}개와 {len(ko)}개"] if len(en) != len(ko) else []
    for i, (a, b) in enumerate(zip(en, ko, strict=False)):
        if a != b:
            differ.append(f"{i}번째 절의 수치가 다름: {dict((a[1] - b[1]) + (b[1] - a[1])) or '제목 단계'}")
    add("readme-languages-match", differ)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="README와 영어 데모의 수치를 증거 파일과 대조한다")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows = check()
    failed = [r for r in rows if r["status"] == "failed"]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in failed:
            print(f"실패 {r['id']}: {r['detail']}")
        print(f"확인 {len(rows)}개, 실패 {len(failed)}개. 저장된 증거와 같은지만 봤고 다시 재지 않았다.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
