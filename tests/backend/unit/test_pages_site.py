"""공개 체험 페이지: 공개 파일 하나·깨진 링크 없음, 첫 장면이 저장된 측정 자료와 같은지."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from html import unescape
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import build_pages_site as site  # noqa: E402  # pyright: ignore[reportMissingImports]

DATA = ROOT / "benchmarks" / "public_tables" / "census_columns"
HTML = site.PAGE.read_text(encoding="utf-8")


def _rows(name: str) -> dict[str, dict]:
    lines = (DATA / name).read_text(encoding="utf-8").splitlines()
    return {r["id"]: r for r in map(json.loads, filter(None, lines))}


def _block(element_id: str, tag: str) -> str:
    found = re.search(rf'<{tag}[^>]* id="{element_id}"[^>]*>(.*?)</{tag}>', HTML, re.S)
    assert found
    return found.group(1)


def test_site_publishes_only_the_replay_page(tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert site.main([str(out)]) == 0
    assert [p.name for p in out.rglob("*")] == ["index.html"]
    assert (out / "index.html").read_bytes() == site.PAGE.read_bytes()
    assert site.main([str(out)]) == 2  # 비어 있지 않은 폴더에는 쓰지 않는다


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ('<a href="../en/X.md">x</a>', "상대 경로"),
        (f'<a href="{site.BLOB}docs/none.md">x</a>', "없는 파일"),
        ('<a href="#none">x</a>', "없는 자리"),
        ('<img src="https://example.com/a.png">', "바깥 자원"),
        ('<link rel="stylesheet" href="a.css">', "바깥 자원"),
        ("<script>fetch('/x')</script>", "네트워크"),
    ],
)
def test_problems_are_reported(snippet: str, message: str) -> None:
    found = site.problems(snippet)
    assert found
    assert message in found[0]


def test_first_scene_shows_the_recorded_answer() -> None:
    question = _rows("census_column_questions.jsonl")["CC-14"]
    answer = _rows("answers_reader_gate.jsonl")["CC-14"]
    trace = json.loads((DATA / "trace_cc14.json").read_text(encoding="utf-8"))
    shown = unescape(re.sub(r"<[^>]+>", "", _block("sceneAnswer", "pre")))
    assert shown == answer["answer"] == trace["answer"]
    assert question["question"] in HTML
    assert question["answer"] == "115,200"
    assert trace["fused_candidates_containing_115200"] == 0
    assert "684.29" not in HTML  # 재현하지 않은 답은 싣지 않는다


def test_first_scene_counts_match_the_scorer() -> None:
    script = DATA / "score_census_columns.py"
    args = [sys.executable, "-X", "utf8", str(script)]
    args += [str(DATA / "census_column_questions.jsonl"), str(DATA / "answers_reader_gate.jsonl")]
    rescored = subprocess.run(args, capture_output=True, check=True, encoding="utf-8").stdout
    assert rescored == (DATA / "score_reader_gate.txt").read_text(encoding="utf-8")

    cells = [int(n) for n in re.findall(r"<td[^>]*>(\d+)</td>", _block("sceneTable", "table"))]
    keys = ("CORRECT", "WRONG_COLUMN", "WRONG_ROW", "OTHER", "ABSTAIN")
    for text, shown in (((DATA / "score_default.txt").read_text(encoding="utf-8"), cells[:5]), (rescored, cells[5:])):
        counts = []
        for key in keys:
            found = re.search(rf"^  {key} +(\d+)/30$", text, re.M)
            assert found
            counts.append(int(found.group(1)))
        assert counts == shown


def test_every_scene_text_has_korean() -> None:
    used = set(re.findall(r'data-i18n="(\w+)"', HTML))
    korean = set(re.findall(r'^\s+(\w+): "', HTML, re.M))
    assert used - korean == set()
