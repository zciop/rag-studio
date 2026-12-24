"""통합 벤치마크 도구의 채점 규칙: 표기가 달라도 같은 값은 맞고, 다른 값은 틀려야 한다."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if sys.platform == "win32":
    pytest.skip("측정 도구는 Linux와 macOS에서만 돈다", allow_module_level=True)
sys.path.insert(0, str(ROOT / "scripts"))
import studio_benchmark as bench  # noqa: E402  # pyright: ignore[reportMissingImports]
import studio_sbom as sbom  # noqa: E402  # pyright: ignore[reportMissingImports]

TABLE = [["", "2019", "2018"], ["Total sales", "$1,496.5", "$ 1,202.9"], ["Loss", "(32)", "-14 ( 14 )"]]


def test_numbers_and_formulas_are_read_from_tables():
    assert [bench.number(x) for x in ("$ 1,452.4", "(32)", "-14 ( 14 )", "12.5%", "—", "2019 sales")] == [
        *map(Decimal, ("1452.4", "-32", "-14", "12.5")),
        None,
        None,
    ]
    assert float(bench.exact(bench.tatqa_formula("(1,496.5-1,202.9)/1,202.9")) or 0) == pytest.approx(
        0.244077, abs=1e-6
    )
    assert bench.tatqa_formula("1,496.5>1,202.9") is None
    formula = bench.finqa_formula("subtract(1496.5, 1202.9), divide(#0, 1202.9)", TABLE)
    assert formula and float(bench.exact(formula) or 0) == pytest.approx(0.244077, abs=1e-6)
    assert bench.exact(bench.finqa_formula("table_sum(loss, none)", TABLE) or "0") == -46
    sql, used = bench.to_sql(bench.finqa_formula("add(32, const_100)", TABLE) or "", TABLE)
    assert used == 1 and '"행" = 3 AND "열" = 2' in sql and "-SUM" in sql  # 표에는 -32로 적혀 있다


def test_answers_must_contain_every_gold_value():
    assert bench.says("Total sales were $1,496.5 million in 2019.", ["1496.5"], False)
    assert not bench.says("Total sales were $1,496.5 million.", ["1496.5", "1202.9"], False)
    assert not bench.says("Total sales were $1,49.65 million.", ["1496.5"], False)
    assert bench.says("It grew 24.41%.", ["0.24408"], False) and not bench.says("It grew 2.44%.", ["0.24408"], False)
    assert bench.chart_match("0.57", "0.58") == (True, True) and bench.chart_match("0.5", "0.58") == (False, False)
    assert bench.chart_match("The answer is Korea.", "Korea") == (False, True)


def test_ranking_scores_count_documents_once():
    scores = bench.ranking_scores([[1], [3], []], [1, 1, 1])
    assert scores == {"recall@5": 0.6667, "mrr@10": 0.4444, "ndcg@10": 0.5}
    assert bench.ranking_scores([[1, 2]], [2])["ndcg@10"] == 1.0


def test_summary_never_declares_success_when_a_goal_is_missed(tmp_path: Path):
    def ratio(hit: int, total: int) -> dict[str, object]:
        return bench.ratio(hit, total)

    common = {"external_connections_tried": 0, "paid_api_calls": 0, "questions": ["a", "b"]}
    common |= {k: "" for k in ("command", "commit", "environment", "denominators", "seconds", "peak_rss_mib")}
    good = {"citation_valid": ratio(10, 10), "key_fact": ratio(9, 10), "unsupported": ratio(0, 10)}
    qa = {**common, "track": "qa", "language": "ko", "systems": {"후보": good}}
    done = dict.fromkeys(bench.FAILURES, {"status": "성공"})
    improve = {**common, "track": "improve", "systems": {}, "cases": done}

    def run(**changes: object) -> dict[str, object]:
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        folder.mkdir()
        rows = [qa | {"systems": {"후보": good | changes}}, improve | {"cases": changes.get("cases", done)}]
        for i, r in enumerate(rows):
            (folder / f"{i}.json").write_text(json.dumps(r), encoding="utf-8")
        out = folder / "out" / "summary.json"
        out.parent.mkdir()
        bench.summary(argparse.Namespace(file=folder, out=out))
        return json.loads(out.read_text(encoding="utf-8"))

    fine = run()
    assert fine["declared_success"] is True and fine["questions"] == {"total": 4, "unique": 2}
    assert run(key_fact=ratio(89, 100))["declared_success"] is False
    assert run(unsupported=ratio(3, 100))["declared_success"] is False
    assert run(unsupported=ratio(0, 0))["declared_success"] is False  # 재지 않은 것은 통과가 아니다
    partly = {k: {"status": "성공" if i < 6 else "실패"} for i, k in enumerate(bench.FAILURES)}
    assert run(cases=partly)["declared_success"] is False
    blocked = {k: {"status": "성공" if i < 9 else "BLOCKED"} for i, k in enumerate(bench.FAILURES)}
    assert run(cases=blocked)["goals"][-1][-1] == "BLOCKED"  # type: ignore[index]


def test_public_data_list_is_pinned_and_licensed():
    data = json.loads((ROOT / "benchmarks/public-data-v1.json").read_text(encoding="utf-8"))
    for name, item in data["sets"].items():
        assert item["license"] and item["files"], name
        assert all(f["url"].startswith("https://") and len(f["sha256"]) == 64 for f in item["files"].values())
    assert {"FinanceBench", "DocVQA", "SpreadsheetBench", "MIRACL"} <= data["not_used"].keys()


def test_sbom_marks_blocked_licenses():
    names = ("AGPL-3.0", "GNU General Public License v3 (GPLv3)", "GPL-2.0-only", "SSPL-1.0")
    assert all(sbom.BLOCKED.search(x) for x in names)
    allowed = ("MIT", "GNU Lesser General Public License v3 (LGPLv3)", "LGPL-2.1", "Apache-2.0")
    assert not any(sbom.BLOCKED.search(x) for x in allowed)
    bom = sbom.cyclonedx([{"ecosystem": "npm", "name": "@a/b", "version": "1", "license": "MIT"}])
    assert bom["components"][0]["purl"] == "pkg:npm/%40a/b@1"
