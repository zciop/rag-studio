"""P5-08 출시 전 회귀 도구: 실패와 미실행을 통과로 세지 않고, 경로·README 수치의 어긋남을 잡는다."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import studio_readme_check as readme  # noqa: E402  # pyright: ignore[reportMissingImports]
import studio_release_checklist as tool  # noqa: E402  # pyright: ignore[reportMissingImports]

NOW = "코드"


def junit(path: Path, *cases: tuple[str, str]) -> None:
    child = {"passed": "", "failed": "<failure/>", "skipped": "<skipped/>"}
    body = "".join(f'<testcase classname="a.test_x" name="{n}">{child[s]}</testcase>' for n, s in cases)
    path.write_text(f"<testsuites><testsuite>{body}</testsuite></testsuites>", encoding="utf-8")


def by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in report["items"]}


def test_routes_must_match_in_both_directions(tmp_path: Path):
    app, listed = tmp_path / "App.tsx", tmp_path / "routes.md"
    app.write_text('{ path: "/", x }, { path: "/a/:id", x }, { path: "*", x }', encoding="utf-8")
    listed.write_text("|경로|검사|\n|---|---|\n|/|x|\n|/a/:id|x|\n|*|x|\n", encoding="utf-8")
    assert tool.route_rows(app, listed)[0].status == "passed"
    listed.write_text("|/|x|\n|/old|x|\n|*|x|\n", encoding="utf-8")
    row = tool.route_rows(app, listed)[0]
    assert row.status == "failed" and "목록에 없음: /a/:id" in row.detail and "앱에 없음: /old" in row.detail
    row = tool.route_rows(app, tmp_path / "none.md")[0]
    assert row.status == "not_run" and row.resume
    assert len(tool.app_routes((ROOT / tool.APP).read_text(encoding="utf-8"))) > 25


def test_missing_results_are_not_passes(tmp_path: Path):
    report = tool.collect(tmp_path, tmp_path / "none.md", NOW)
    rows = by_id(report)
    assert {rows[f"suite-{s}"]["status"] for s in tool.SUITES} == {"not_run"}
    assert {rows[k]["status"] for k, _, _ in tool.ITEMS} == {"not_run"}
    assert all(r["detail"] and r["resume"] for r in report["items"] if r["status"] == "not_run")
    assert report["verdict"] != "전체 통과" and report["external_calls"] == 0


def test_results_of_other_code_are_not_used(tmp_path: Path):
    junit(tmp_path / "backend-0.xml", ("test_a", "passed"))
    (tmp_path / "backend.json").write_text("[0]", encoding="utf-8")
    (tmp_path / "states.json").write_text('{"backend": "다른 코드"}', encoding="utf-8")
    row = by_id(tool.collect(tmp_path, tmp_path / "x", NOW))["suite-backend"]
    assert row["status"] == "not_run" and "지금 코드" in row["detail"]


def test_failures_crashes_and_unreadable_results_fail(tmp_path: Path):
    (tmp_path / "states.json").write_text(json.dumps(dict.fromkeys(tool.SUITES, NOW)), encoding="utf-8")
    junit(tmp_path / "backend-0.xml", ("test_a[1]", "passed"), ("test_a[2]", "failed"), ("test_a[3]", "passed"))
    (tmp_path / "backend.json").write_text("[1]", encoding="utf-8")
    (tmp_path / "frontend.json").write_text("{", encoding="utf-8")
    (tmp_path / "static.json").write_text('{"ruff": 0, "pyright": 1}', encoding="utf-8")
    rows = by_id(tool.collect(tmp_path, tmp_path / "x", NOW))
    assert rows["suite-backend"]["status"] == rows["suite-frontend"]["status"] == "failed"
    assert (rows["static-ruff"]["status"], rows["static-pyright"]["status"]) == ("passed", "failed")
    assert rows["static-lint"]["status"] == "not_run"
    # 시험은 모두 통과로 적혔어도 pytest가 실패로 끝났으면 통과가 아니다
    junit(tmp_path / "backend-0.xml", ("test_a", "passed"))
    assert by_id(tool.collect(tmp_path, tmp_path / "x", NOW))["suite-backend"]["status"] == "failed"
    # 결과에 없는 시험은 지워졌거나 이름이 바뀐 것이다
    assert rows["adoption-gate"]["status"] == "failed"


def test_item_states():
    tests = ("test_x.py::test_a", "s.spec.ts::화면")

    def state(found: dict[str, dict[str, str]]) -> str:
        return tool.item_row("k", "l", tests, found, "다시 ").status

    ok = {"backend": {tests[0]: "passed"}, "e2e": {tests[1]: "passed"}}
    assert state(ok) == "passed"
    assert state(ok | {"e2e": {tests[1]: "skipped"}}) == "not_run"
    assert state({"backend": ok["backend"]}) == "not_run"
    assert state(ok | {"e2e": {}}) == "failed"
    assert state({"backend": {tests[0]: "failed"}}) == "failed"  # 다른 묶음이 없어도 실패는 실패다


def test_playwright_retries_and_unchecked_routes_are_reported(tmp_path: Path):
    def spec(title: str, status: str, notes: list[dict[str, str]]) -> dict[str, Any]:
        return {"title": title, "file": "a.spec.ts", "tests": [{"status": status, "annotations": notes}]}

    inner = [
        spec("좋음", "expected", [{"type": "검사 못 함", "description": "/x/:rid"}]),
        spec("다시 해서 통과", "flaky", []),
        spec("건너뜀", "skipped", []),
    ]
    path = tmp_path / "e2e.json"
    path.write_text(json.dumps({"suites": [{"suites": [{"specs": inner}]}], "errors": []}), encoding="utf-8")
    states, unchecked = tool.read_playwright(path)
    assert list(states.values()) == ["passed", "failed", "skipped"] and unchecked == ["/x/:rid"]


def test_every_named_test_exists():
    """목록이 가리키는 시험의 이름이 바뀌거나 지워지면 여기서 먼저 알린다."""
    sources = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "tests" / "backend").rglob("test_*.py")}
    for pattern in ("e2e/*.spec.ts", "src/**/*.test.ts*"):
        sources |= {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "frontend").glob(pattern)}
    for _key, _label, tests in tool.ITEMS:
        for test in tests:
            name, title = test.split("::", 1)
            wanted = f"def {title}(" if name.endswith(".py") else f'test("{title}"'
            assert wanted in sources[name], test


def test_quality_goals_keep_their_misses():
    goals = {g["id"]: g for g in tool.collect(ROOT / "없는 폴더", ROOT / "x", NOW)["quality_goals"]}
    assert {k for k, g in goals.items() if g["status"] == "미달"} == {
        "unsupported-en",
        "unsupported-default",
        "tables",
    }
    assert goals["unsupported-default"]["value"] == "46.5%"
    assert not [g for g in goals.values() if g["status"] == "근거 없음"]


def test_readme_numbers_match_their_evidence():
    """영어 데모는 다른 작업이 고칠 수 있어 출시 도구에서 확인하고, 여기서는 두 README만 본다."""
    assert [r for r in readme.check(replay=False) if r["status"] == "failed"] == []


def test_bad_results_stay_on_the_first_pages():
    en, ko = ((ROOT / name).read_text(encoding="utf-8") for name in readme.READMES.values())
    for text in (en, ko):
        intro = re.split(r"^## ", text, flags=re.M)[0]
        assert "6.0%" in intro and "46.5%" in intro and text.count("**FAIL**") == 2


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "e.json").write_text('{"a": {"right": 3, "all": 4}, "rows": [{"v": "o"}, {"v": "x"}]}', "utf-8")
    (tmp_path / "e.md").write_text("Correct **3/4 (75%)** here", encoding="utf-8")
    (tmp_path / "README.md").write_text("# R\n\n## One\nWe got **3/4** (75%).\n", encoding="utf-8")
    (tmp_path / "README.ko.md").write_text("# R\n\n## 하나\n결과는 3/4 (75%)예요.\n", encoding="utf-8")
    return tmp_path


CLAIM: dict[str, Any] = {
    "id": "c",
    "en": "We got 3/4 (75%)",
    "ko": "결과는 3/4 (75%)",
    "evidence": [
        {"file": "e.json", "path": "a/right", "value": 3},
        {"file": "e.md", "text": "Correct 3/4"},
        {"file": "e.json", "path": "rows", "where": {"v": "o"}, "value": 1},
    ],
    "math": [["3/4", "75%"]],
}


def failed(repo: Path, claim: dict[str, Any]) -> set[str]:
    return {r["id"] for r in readme.check(repo, [claim], replay=False) if r["status"] == "failed"}


def test_readme_check_accepts_only_supported_numbers(repo: Path):
    assert failed(repo, CLAIM) == set()
    assert failed(repo, CLAIM | {"evidence": [{"file": "e.json", "path": "a/right", "value": 4}]}) == {"claim:c"}
    assert failed(repo, CLAIM | {"evidence": [{"file": "none.json", "path": "a", "value": 4}]}) == {"claim:c"}
    assert failed(repo, CLAIM | {"evidence": []}) == {"claim:c"}
    assert failed(repo, CLAIM | {"math": [["3/4", "76%"]]}) == {"claim:c"}
    new = "\nAlso 99% better.\n"
    (repo / "README.md").write_text((repo / "README.md").read_text(encoding="utf-8") + new, encoding="utf-8")
    assert failed(repo, CLAIM) == {"no-unsupported-number:README.md", "readme-languages-match"}


def test_korean_particles_do_not_hide_a_number(repo: Path):
    (repo / "README.ko.md").write_text("# R\n\n## 하나\n결과는 3/4 (75%)예요. 전에는 1/4이었어요.\n", encoding="utf-8")
    assert "no-unsupported-number:README.ko.md" in failed(repo, CLAIM)


def test_checklist_is_reached_from_the_existing_regression_command(tmp_path: Path):
    command = [sys.executable, "scripts/studio_release_regression.py", "--checklist", "--out", str(tmp_path)]
    done = subprocess.run([*command, "--require-all"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 1 and "미실행" in done.stdout, done.stderr[-500:]
    assert json.loads((tmp_path / "checklist.json").read_text(encoding="utf-8"))["counts"]["not_run"] > 0
