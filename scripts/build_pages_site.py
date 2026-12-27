"""GitHub Pages에 올릴 폴더를 만든다 — docs/replay/index.html 하나만 공개한다.

저장소의 다른 파일은 복사하지 않는다. 올리기 전에 페이지가 약속한 것을 확인한다.
- 바깥 자원(이미지·스크립트·글꼴)을 불러오지 않고 네트워크 요청 코드가 없다
- 상대 경로 링크가 없다(공개 페이지에서는 저장소 파일이 옆에 없어 깨진다)
- 이 저장소를 가리키는 링크는 실제로 있는 파일이고, 페이지 안 링크(#)는 있는 자리를 가리킨다
하나라도 어긋나면 폴더를 만들지 않고 종료 코드 1.

사용: python scripts/build_pages_site.py _site
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "replay" / "index.html"
BLOB = "https://github.com/zciop/rag-studio/blob/main/"
LOADERS = {"src", "srcset", "poster", "data", "action", "formaction", "background"}
NETWORK = re.compile(
    r"\bfetch\s*\(|XMLHttpRequest|sendBeacon|WebSocket|EventSource|\bimport\s*\(|@import|url\(\s*[\"']?(?!data:)"
)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.loads: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, raw in attrs:
            value = raw or ""
            if name == "id":
                self.ids.add(value)
            elif name in LOADERS or (tag == "link" and name == "href"):
                self.loads.append(value)
            elif name == "href":
                self.links.append((tag, value))


def problems(html: str, root: Path = ROOT) -> list[str]:
    page = _Page()
    page.feed(html)
    out = [f"바깥 자원: {v[:80]}" for v in page.loads if not v.startswith("data:")]
    out += [f"네트워크 요청 코드: {m.group(0)}" for m in NETWORK.finditer(html)]
    for _, href in page.links:
        if href.startswith("#"):
            if href[1:] not in page.ids:
                out.append(f"없는 자리: {href}")
        elif href.startswith(BLOB):
            if not (root / href.removeprefix(BLOB).split("#")[0]).is_file():
                out.append(f"없는 파일: {href}")
        elif not href.startswith("https://"):
            out.append(f"상대 경로 링크: {href}")
    return out


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if len(argv) != 1:
        print(__doc__)
        return 2
    out = Path(argv[0])
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        print(f"빈 폴더가 아니에요: {out}", file=sys.stderr)
        return 2
    html = PAGE.read_bytes()
    errs = problems(html.decode("utf-8"))
    for e in errs:
        print(e, file=sys.stderr)
    if errs:
        return 1
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_bytes(html)
    print(f"공개할 파일 1개: index.html ({len(html):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
