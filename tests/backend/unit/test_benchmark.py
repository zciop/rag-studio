"""통합 벤치마크 도구의 채점 규칙: 표기가 달라도 같은 값은 맞고, 다른 값은 틀려야 한다."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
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


def test_words_do_not_match_inside_other_words():
    assert bench.chart_match("No, it fell.", "No") == (False, True)
    assert bench.chart_match("I don't know.", "No") == (False, False)
    assert bench.chart_match("Not enough information", "No") == (False, False)
    assert bench.chart_match("2012 and 2014", "[2012, 2014]") == (True, True)
    assert bench.chart_match("[2012, 2030]", "[2012, 2300]") == (False, False)
    assert bench.chart_match("anything", "[2014]") == (False, False)
    assert bench.chart_match("2003, 2009", "[2003,2009]") == (True, True)
    assert bench.chart_match("Yes and No", "[Yes, No]") == (True, True)
    for wrong in ("2012 and 2013", "2010, 1000", "2012"):  # 연도는 비슷해도 틀리고, 항목마다 답이 따로 있어야 한다
        assert bench.chart_match(wrong, "[2010, 2015]") == (False, False)
    assert not bench.says("In November it rose.", ["no"], False)
    assert not bench.says("The change was 0.", ["0.00412"], False) and bench.says("It was 0.41%.", ["0.00412"], False)


def report(**more: object) -> dict[str, object]:
    common = {"external_connections_tried": 0, "paid_api_calls": 0, "questions": ["a", "b"], "commit": "c1"}
    common |= dict.fromkeys(("environment", "seconds", "peak_rss_mib"), "") | {"denominators": {}}
    return common | {"command": "studio_benchmark.py x", "systems": {}} | more


def full(**changes: object) -> list[dict[str, object]]:
    r = bench.ratio
    good = {"citation_valid": r(10, 10), "key_fact": r(9, 10), "unsupported": r(0, 10)}
    out = [
        report(track="qa", language=x, systems={"후보": good | changes} | dict.fromkeys("abc", good))
        for x in ("ko", "en")
    ]
    ran = {"systems": {"구성": {"errors": {}}}, "denominators": {"cases": 25}}
    table = {"systems": {"후보(v4 권장, 추출형)": {"key_fact": r(9, 10)}}, "denominators": {"cases": 10}}
    out += [report(track="cross", pair=x, **ran) for x in ("ko-en", "en-ko")] + [report(track="conversation", **ran)]
    out += [report(track="table", **table)]
    out += [report(track="image", data={"shard": f"{i}/4"}, **ran) for i in range(1, 5)]
    return [*out, report(track="improve", cases=dict.fromkeys(bench.FAILURES, {"status": "성공"}))]


def summarize(tmp_path: Path, rows: list[dict[str, object]]) -> dict[str, object]:
    folder = tmp_path / str(len(list(tmp_path.iterdir())))
    folder.mkdir()
    for i, r in enumerate(rows):
        (folder / f"{i}.json").write_text(json.dumps(r), encoding="utf-8")
    out = folder / "없던 폴더" / "summary.json"
    bench.summary(argparse.Namespace(file=folder, out=out))
    return json.loads(out.read_text(encoding="utf-8"))


def test_summary_never_declares_success_when_a_goal_is_missed(tmp_path: Path):
    def success(rows: list[dict[str, object]]) -> object:
        return summarize(tmp_path, rows)["declared_success"]

    r = bench.ratio
    fine = summarize(tmp_path, full())
    assert fine["declared_success"] is True and fine["questions"] == {"total": 22, "unique": 2}
    for miss in ({"key_fact": r(89, 100)}, {"unsupported": r(3, 100)}, {"unsupported": r(0, 0)}):
        assert success(full(**miss)) is False
    partly = {k: {"status": "성공" if i < 6 else "실패"} for i, k in enumerate(bench.FAILURES)}
    assert success([*full()[:-1], report(track="improve", cases=partly)]) is False


def test_summary_reports_what_was_not_measured(tmp_path: Path):
    for gone in range(len(full())):  # 어느 묶음이 빠져도 드러난다
        out = summarize(tmp_path, [x for i, x in enumerate(full()) if i != gone])
        assert out["declared_success"] is False and "BLOCKED" in [g[-1] for g in out["goals"]]  # type: ignore[union-attr]
    for i, x in enumerate(full()):  # 파일은 있지만 돌지 않았거나 오류가 난 묶음
        if x["track"] in ("cross", "conversation", "image"):
            for bad in ({"systems": {}}, {"systems": {"구성": {"errors": {"LLM_TIMEOUT": 1}}}}, {"denominators": {}}):
                rows = [*full()[:i], x | bad, *full()[i + 1 :]]
                assert summarize(tmp_path, rows)["declared_success"] is False
    r = bench.ratio
    assert bench.judge(r(1, 1) | {"not_measured": 59}, "citation_valid") == "BLOCKED"
    assert bench.judge(r(8, 10) | {"not_measured": 59}, "citation_valid") == "FAIL"
    assert bench.judge(r(0, 10) | {"errors_counted_wrong": 10}, "key_fact") == "BLOCKED"
    assert bench.judge(r(5, 10) | {"errors_counted_wrong": 1}, "key_fact") == "FAIL"
    assert bench.judge(r(0, 40) | {"not_measured": 10}, "unsupported") == "BLOCKED"
    assert bench.judge(r(20, 40) | {"not_measured": 10}, "unsupported") == "FAIL"
    assert bench.judge(r(0, 990) | {"not_measured": 10}, "unsupported") == "PASS"
    with pytest.raises(SystemExit, match="커밋"):
        summarize(tmp_path, [*full(), report(track="table", commit="c2")])
    for twice in (0, -1):
        with pytest.raises(SystemExit, match="둘"):
            summarize(tmp_path, [*full(), full()[twice]])


def test_model_errors_are_not_counted_as_declining():
    class Down:
        errors = Counter({"LLM_TIMEOUT": 2, "CITATION_MISSING": 2})

        def ask(self, question: str) -> dict[str, object]:
            return {"error": {"code": question}, "answer_status": None}

        def ranked(self, run: object) -> list[str]:
            return []

    rows = [{"id": "1", "question": "LLM_TIMEOUT"}, {"id": "2", "question": "CITATION_MISSING"}]
    data = {"answerable": [r | {"context": 0, "answers": ["x"]} for r in rows], "absent": rows, "trap": []}
    out = bench.measure_qa(Down(), data, 2, 2, False)  # type: ignore[arg-type]
    assert out["unsupported"] == {"value": 0.0, "hit": 0, "total": 1, "not_measured": 1}
    assert out["key_fact"] == {"value": 0.0, "hit": 0, "total": 2, "errors_counted_wrong": 1}
    assert out["citation_valid"]["not_measured"] == 2 and bench.judge(out["key_fact"], "key_fact") == "FAIL"
    assert out["errors"] == {"LLM_TIMEOUT": 2, "CITATION_MISSING": 2} and out["latency_ms"]["p50"] is None


def test_public_data_list_is_pinned_and_licensed():
    data = json.loads((ROOT / "benchmarks/public-data-v1.json").read_text(encoding="utf-8"))
    for name, item in data["sets"].items():
        assert item["license"] and item["files"], name
        assert all(f["url"].startswith("https://") and len(f["sha256"]) == 64 for f in item["files"].values())
    assert {"FinanceBench", "DocVQA", "SpreadsheetBench", "MIRACL"} <= data["not_used"].keys()


def test_sbom_marks_blocked_licenses():
    names = (
        "AGPL-3.0",
        "GNU General Public License v3 (GPLv3)",
        "GPL-2.0-only",
        "SSPL-1.0",
        "GNU Affero General Public License v3",
    )
    names += ("GNU AFFERO GENERAL PUBLIC LICENSE", "GNU General Public License", "Server Side Public License")
    assert all(sbom.BLOCKED.search(x) for x in names)
    allowed = (
        "MIT",
        "GNU Lesser General Public License v3 (LGPLv3)",
        "LGPL-2.1",
        "Apache-2.0",
        "GNU Library General Public License",
    )
    assert not any(sbom.BLOCKED.search(x) for x in allowed)
    assert all(sbom.UNKNOWN.match(x) for x in ("Unknown", "UNLICENSED", "")) and not sbom.UNKNOWN.match("Unlicense")
    bom = sbom.cyclonedx([{"ecosystem": "npm", "name": "@a/b", "version": "1", "license": "MIT"}])
    assert bom["components"][0]["purl"] == "pkg:npm/%40a/b@1"


def test_reader_track_changes_only_the_gate_and_adds_shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from rag_studio.application import pipelines
    from rag_studio.runtime import reader_gate, reader_onnx

    class Reader:
        kind: reader_gate.ScoreKind = "logit"

        def score(self, question: str, passage: str) -> reader_onnx.ReaderScore:
            asked = question.split("number ")[1].split()[0]
            return reader_onnx.ReaderScore(5.0 if f"Number {asked} " in passage else -5.0)

    policy = reader_onnx.PolicyReader(reader_gate.policy_for("ko"), Reader())
    monkeypatch.setattr(pipelines, "_reader", lru_cache(lambda root, language: policy))
    monkeypatch.setattr(pipelines, "reader_ready", lambda language: True)
    paragraphs = [
        {
            "context": f"Number {i} warehouse stores exactly {i * 111} blue boxes in the north hall.",
            "qas": [
                {
                    "id": f"q{i}",
                    "question": f"How many blue boxes does warehouse number {i} store?",
                    "answers": [{"text": str(i * 111)}],
                }
            ],
        }
        for i in range(1, 11)
    ]
    path = tmp_path / "en.json"
    path.write_text(json.dumps({"data": [{"title": f"t{i}", "paragraphs": [p]} for i, p in enumerate(paragraphs)]}))
    results = tmp_path / "results"
    results.mkdir()
    for shard in (1, 2):
        a = argparse.Namespace(
            file=path, docs=10, cases=8, unanswerable=2, shard=f"{shard}/2", language="en", models=None, set="bench"
        )
        body = bench.track_reader(a)
        assert body["denominators"]["answerable"] == 4
        off, on = (body["systems"][name] for name in bench.READER_PLANS)
        assert off["recall@5"] == on["recall@5"]  # 검색은 그대로다
        assert on["answered"]["hit"] <= off["answered"]["hit"]
        row = report(track="reader", **body)
        (results / f"{shard}.json").write_text(json.dumps(row), encoding="utf-8")
    out = tmp_path / "sum.json"
    bench.reader_summary(argparse.Namespace(file=results, out=out))
    total = json.loads(out.read_text(encoding="utf-8"))["languages"]["en"]
    assert total[bench.READER_PLANS[0]]["key_fact"]["total"] == 8
    assert total[bench.READER_PLANS[0]]["unsupported"]["hit"] > 0  # 게이트가 없으면 답해 버린다
    assert total[bench.READER_PLANS[1]]["unsupported"] == {"value": 0.0, "hit": 0, "total": 2}
    (results / "2.json").unlink()
    with pytest.raises(SystemExit, match="조각"):
        bench.reader_summary(argparse.Namespace(file=results, out=out))


def test_new_questions_never_reuse_earlier_ones(tmp_path: Path):
    data = [
        {
            "title": f"t{t}",
            "paragraphs": [
                {
                    "context": f"Paragraph {t}-{p}.",
                    "qas": [
                        {"id": f"{t}-{p}-{q}", "question": f"Question {t} {p} {q}?", "answers": [{"text": "x"}]}
                        for q in range(6)
                    ],
                }
                for p in range(12)
            ],
        }
        for t in range(20)
    ]
    path = tmp_path / "qa.json"
    path.write_text(json.dumps({"data": data}), encoding="utf-8")
    used = [bench.load_qa(path, 400, 300, 100), bench.load_qa(path, 400, 300, 150, bench.TUNE_SEED)]
    before = {i for d in used for ids in bench.question_ids(d).values() for i in ids}
    new = bench.load_new_questions(path, 400, 300, 100)
    got = {i for ids in bench.question_ids(new).values() for i in ids}
    assert len(got) > 300 and not got & before
    fixed = json.loads(bench.NEW_QUESTIONS.read_text(encoding="utf-8"))
    assert [len(fixed["questions"][x][k]) for x in ("ko", "en") for k in ("answerable", "absent", "trap")] == [
        *(300, 100, 0),
        *(300, 100, 100),
    ]
    assert fixed["thresholds"] == {"ko": 1.026, "en": 6.33}
