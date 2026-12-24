"""A/B 설정 비교 리포트 카드·Markdown 내보내기·CI 회귀 게이트 테스트 (오프라인, 0원)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.runtime import eval_compare as ec
from rag_studio.settings import Settings

ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "benchmarks" / "bilingual-retrieval-v1.json"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cli = load("studio_eval_ab_compare")


def _row(card: dict[str, Any], section_key: str, row_key: str) -> dict[str, Any]:
    section = next(s for s in card["sections"] if s["key"] == section_key)
    return next(r for r in section["rows"] if r["key"] == row_key)


# ---------------------------------------------------------------- 카드 계산


def test_manifest_baseline_card_and_markdown():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    run_a = ec.run_from_bilingual_manifest(manifest, "bm25_char_bigram")
    run_b = ec.run_from_bilingual_manifest(manifest, "dense_hybrid_rrf")
    card = ec.compare_runs(run_a, run_b)
    assert card["schema_version"] == "eval-ab-compare-card-v1"
    hit1 = _row(card, "accuracy", "hit_at_1")
    assert hit1["a"] == pytest.approx(0.9583333333333334)
    assert hit1["b"] == pytest.approx(0.9166666666666666)
    assert hit1["delta"] == pytest.approx(-1 / 24)
    assert hit1["winner"] == "A"
    assert _row(card, "accuracy", "hit_at_3")["winner"] == "tie"
    # 생성 지표는 retrieval_only라 측정되지 않음 → N/A(0이 아니다)
    answered = _row(card, "citation_precision", "citation_precision_answered")
    assert answered["a"] is None and answered["b"] is None and answered["delta"] is None and answered["winner"] is None
    assert _row(card, "citation_precision", "citation_accuracy_all")["a"] is None
    # 속도는 낮을수록 우세: bm25_char_bigram(0.13ms)이 dense_hybrid_rrf(8.16ms)보다 빠르다
    latency = _row(card, "speed", "latency_ms")
    assert latency["better"] == "lower" and latency["winner"] == "A" and latency["delta"] > 0
    cost = _row(card, "cost", "cost")
    assert cost["a"] is None and cost["b"] is None and cost["winner"] is None
    assert card["summary"]["overall"] == "A"
    verdicts = {s["key"]: s["verdict"] for s in card["summary"]["sections"]}
    assert verdicts["citation_precision"] == "측정 안 됨" and verdicts["cost"] == "측정 안 됨"

    md = ec.to_markdown(card)
    assert "### A/B 평가 비교 카드 — bm25_char_bigram vs dense_hybrid_rrf" in md
    assert "| 구분 | 지표 | Run A | Run B | Δ (B−A) | 우세 |" in md
    assert "| 정확도 | Hit@1 | 95.83% | 91.67% | -4.17pp | A |" in md
    assert "| 속도 | 지연 시간 (p95) | 0.13 ms | 8.16 ms | +8.03 ms | A |" in md
    assert "| 출처 정밀도 | 인용 정밀도 (답변 기준) | N/A | N/A | — | — |" in md
    assert "| 예상 비용 | 추정 비용 | N/A | N/A | — | — |" in md
    assert "N/A는 측정되지 않은 값이며 0으로 채우지 않습니다" in md
    assert "Retrieval-only" not in md and "0.00%" not in md.split("| 속도 |")[0].split("인용 정밀도")[-1]


def test_missing_metrics_are_na_not_zero():
    run_a = ec.run_from_generic({"label": "A", "metrics": {"hit_at_1": 0.9, "em": 0.4}})
    run_b = ec.run_from_generic({"label": "B", "metrics": {"em": 0.5, "char_f1": 0.7}})
    card = ec.compare_runs(run_a, run_b)
    hit1 = _row(card, "accuracy", "hit_at_1")
    assert hit1["b"] is None and hit1["delta"] is None and hit1["winner"] is None
    f1 = _row(card, "accuracy", "char_f1")
    assert f1["a"] is None and f1["delta"] is None and f1["winner"] is None
    em = _row(card, "accuracy", "em")
    assert em["delta"] == pytest.approx(0.1) and em["winner"] == "B"
    # 토큰·단가가 없는 비용은 0이 아니라 N/A
    cost = _row(card, "cost", "cost")
    assert cost["a"] is None and cost["b"] is None
    assert run_a["cost"]["basis"] == "토큰 사용량 미기록"
    assert run_a["cost"]["value"] is None and run_a["cost"]["currency"] is None
    md = ec.to_markdown(card)
    assert "| 정확도 | Hit@1 | 90.00% | N/A | — | — |" in md
    assert "| 정확도 | F1 | N/A | 70.00% | — | — |" in md


def test_cost_estimate_requires_tokens_and_pricing():
    tokens = {"input": 100_000, "output": 20_000}
    pricing = {"input_per_1m_usd": 0.2, "output_per_1m_usd": 0.6}
    run_a = ec.run_from_generic(
        {"label": "Parser A", "metrics": {"em": 0.6}, "tokens": tokens, "pricing": pricing, "latency": {"p95_ms": 900}}
    )
    run_b = ec.run_from_generic(
        {
            "label": "Nemotron 3.5 Super VL",
            "metrics": {"em": 0.7},
            "tokens": {"input": 200_000, "output": 40_000},
            "pricing": {"input_per_1m_usd": 0.2, "output_per_1m_usd": 0.6},
            "latency": {"p95_ms": 400},
        }
    )
    # 100k*0.2/1M + 20k*0.6/1M = 0.02 + 0.012 = 0.032$
    assert run_a["cost"]["value"] == pytest.approx(0.032)
    assert run_a["cost"]["currency"] == "USD" and run_a["cost"]["is_estimate"] is True
    assert "입력 100,000tok" in run_a["cost"]["basis"]
    card = ec.compare_runs(run_a, run_b)
    cost = _row(card, "cost", "cost")
    assert cost["a"] == pytest.approx(0.032) and cost["b"] == pytest.approx(0.064)
    assert cost["delta"] == pytest.approx(0.032) and cost["winner"] == "A"  # 낮을수록 우세
    latency = _row(card, "speed", "latency_ms")
    assert latency["winner"] == "B" and latency["delta"] == pytest.approx(-500)
    md = ec.to_markdown(card)
    assert "| 예상 비용 | 추정 비용 | $0.0320 | $0.0640 | +0.0320 USD | A |" in md
    # 토큰만 있고 단가가 없으면 N/A(추정 불가)
    no_price = ec.run_from_generic({"label": "X", "metrics": {"em": 0.5}, "tokens": tokens})
    assert no_price["cost"]["value"] is None and no_price["cost"]["basis"] == "단가표 없음"
    # 단가만 있고 토큰이 없으면 N/A
    no_tokens = ec.run_from_generic({"label": "Y", "metrics": {"em": 0.5}, "pricing": pricing})
    assert no_tokens["cost"]["value"] is None and no_tokens["cost"]["basis"] == "토큰 사용량 미기록"


def test_delta_winner_direction_and_tie():
    run_a = ec.run_from_generic({"label": "A", "metrics": {"hit_at_1": 0.5, "ndcg_at_5": 0.8}, "latency_ms": 100.0})
    run_b = ec.run_from_generic({"label": "B", "metrics": {"hit_at_1": 0.7, "ndcg_at_5": 0.8}, "latency_ms": 100.0})
    card = ec.compare_runs(run_a, run_b)
    assert _row(card, "accuracy", "hit_at_1")["winner"] == "B"
    assert _row(card, "accuracy", "ndcg_at_5")["winner"] == "tie"
    assert _row(card, "speed", "latency_ms")["winner"] == "tie"
    assert _row(card, "speed", "latency_ms")["delta"] == 0.0
    # 우세 항목이 없는 섹션과 전체 판정
    empty = ec.compare_runs(
        ec.run_from_generic({"label": "A", "metrics": {"hit_at_1": 0.5}}),
        ec.run_from_generic({"label": "B", "metrics": {"hit_at_1": 0.5}}),
    )
    assert empty["summary"]["overall"] == "tie"
    assert _row(empty, "citation_precision", "citation_precision_answered")["winner"] is None
    assert empty["sections"][1]["verdict"] == "측정 안 됨"


def test_markdown_escapes_pipes_and_includes_gate_and_warnings():
    run_a = ec.run_from_generic({"label": "Parser | A", "metrics": {"em": 0.8}, "latency_ms": 50})
    run_b = ec.run_from_generic({"label": "B", "metrics": {"em": 0.6}, "latency_ms": 20})
    card = ec.compare_runs(run_a, run_b)
    card["warnings"].append("평가 조건이 달라요: k 1 ≠ 5")
    card["gate"] = ec.evaluate_gate(run_a, run_b, baseline="a")
    md = ec.to_markdown(card)
    assert "Parser \\| A" in md
    assert "⚠️ 평가 조건이 달라요: k 1 ≠ 5" in md
    assert "#### 회귀 게이트" in md
    assert "- 결과: **실패**" in md
    assert "`em`: 80.00% → 60.00% (-20.00pp, 하락 20.00%)" in md


def test_studio_summary_conversion():
    summary = {
        "id": "eval_abc",
        "conditions": {"mode": "answer", "split": "dev", "k": 5, "revision_label": "v2"},
        "total": 20,
        "executed": 20,
        "partial": False,
        "metrics": {
            "recall": {"value": 0.9, "k": 5, "scored": 18},
            "hit": {"value": 1.0, "k": 5, "scored": 18},
            "ndcg": {"value": 0.85, "k": 5, "scored": 18},
            "mrr": {"value": 0.8, "k": None, "scored": 18},
            "answer_exact_match": {"value": 0.5, "k": None, "scored": 20},
            "answer_char_f1": {"value": 0.6, "k": None, "scored": 20},
            "abstention_accuracy": {"value": 0.9, "k": None, "scored": 20},
            "citation_validity": {"value": 1.0, "k": None, "scored": 20},
            "unsupported_metric": {"value": 0.7, "k": None, "scored": 0},
        },
        "latency_ms": {"p50": 12.0, "p95": 30.5},
        "cost": {"settled_est": 0.0, "reserved_est": 0.0, "tracked_calls": 0, "tracked": True},
    }
    run = ec.run_from_studio_summary(summary)
    acc = {item["key"]: item["value"] for item in run["accuracy"]}
    assert acc["em"] == 0.5 and acc["char_f1"] == 0.6
    assert acc["hit_at_5"] == 1.0 and acc["ndcg_at_5"] == 0.85 and acc["mrr"] == 0.8
    assert "unsupported_metric" not in acc and "abstention_accuracy" not in acc and "citation_validity" not in acc
    assert run["citation_precision_answered"] is None and run["citation_accuracy_all"] is None
    assert run["latency_ms"] == 30.5 and run["n"] == 20 and run["label"] == "v2 · eval_abc"
    assert run["cost"]["value"] == 0.0 and run["cost"]["currency"] == "KRW"
    # 원장 추적이 없는 이전 평가는 0원이 아니라 N/A
    summary["cost"] = {"settled_est": 0.0, "reserved_est": 0.0, "tracked_calls": 0, "tracked": False}
    untracked = ec.run_from_studio_summary(summary)
    assert untracked["cost"]["value"] is None and untracked["cost"]["currency"] is None


# ---------------------------------------------------------------- CLI·회귀 게이트


def test_cli_regression_gate_exit_codes(capsys: pytest.CaptureFixture[str]):
    base = ["--manifest", str(MANIFEST), "--a", "bm25_char_bigram", "--b", "dense_hybrid_rrf"]
    # 기준 A 대비 후보 B의 Hit@1이 0.9583 → 0.9167로 하락 → 종료 코드 1
    assert cli.main([*base, "--fail-on-regression", "--quiet"]) == 1
    assert "회귀 게이트 실패" in capsys.readouterr().err
    # 반대 방향(기준 dense_hybrid_rrf → 후보 bm25_char_bigram)은 상승이므로 통과
    reverse = ["--manifest", str(MANIFEST), "--a", "dense_hybrid_rrf", "--b", "bm25_char_bigram"]
    assert cli.main([*reverse, "--fail-on-regression", "--quiet"]) == 0
    # 허용 하락 0.05가 하락 0.0417보다 크면 통과
    assert cli.main([*base, "--fail-on-regression", "--quiet", "--gate-tolerance", "0.05"]) == 0
    # --baseline b: 기준 B → 후보 A는 상승이므로 통과
    assert cli.main([*base, "--fail-on-regression", "--quiet", "--baseline", "b"]) == 0
    # 측정할 수 없는 지표를 게이트에 넣으면 fail-closed로 실패
    assert cli.main([*base, "--fail-on-regression", "--quiet", "--gate-metric", "em"]) == 1
    assert "측정할 수 없어" in capsys.readouterr().err


def test_cli_empty_candidates_do_not_crash(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    empty_a = tmp_path / "empty-a.json"
    empty_b = tmp_path / "empty-b.json"
    empty_a.write_text(json.dumps({"label": "Empty", "metrics": {}}), encoding="utf-8")
    empty_b.write_text(json.dumps({"label": "Empty2", "metrics": {}}), encoding="utf-8")
    code = cli.main(["--a-run", str(empty_a), "--b-run", str(empty_b), "--fail-on-regression", "--quiet"])
    assert code == 1  # 측정된 지표가 없으면 fail-closed
    assert "측정할 수 없어" in capsys.readouterr().err


def test_cli_writes_outputs_and_reads_cost_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    run_a = tmp_path / "a.json"
    run_b = tmp_path / "b.json"
    pricing = tmp_path / "prices.json"
    pricing.write_text(json.dumps({"input_per_1m_usd": 0.2, "output_per_1m_usd": 0.6}), encoding="utf-8")
    run_a.write_text(
        json.dumps(
            {
                "label": "Parser A",
                "metrics": {"em": 0.60, "char_f1": 0.70, "hit_at_1": 0.80},
                "citation_precision_answered": 0.95,
                "citation_accuracy_all": 0.90,
                "latency": {"p95_ms": 820},
                "tokens": {"input": 100_000, "output": 20_000},
            }
        ),
        encoding="utf-8",
    )
    run_b.write_text(
        json.dumps(
            {
                "label": "Nemotron 3.5 Super VL",
                "metrics": {"em": 0.72, "char_f1": 0.78, "hit_at_1": 0.88},
                "citation_precision_answered": 0.97,
                "citation_accuracy_all": 0.93,
                "latency": {"p95_ms": 640},
                "tokens": {"input": 100_000, "output": 20_000},
                "notes": ["슬롯 Mock 측정"],
            }
        ),
        encoding="utf-8",
    )
    out_json = tmp_path / "out" / "card.json"
    out_md = tmp_path / "out" / "card.md"
    code = cli.main(
        [
            "--a-run",
            str(run_a),
            "--b-run",
            str(run_b),
            "--a-label",
            "Parser A",
            "--a-pricing",
            str(pricing),
            "--b-pricing",
            str(pricing),
            "--out",
            str(out_json),
            "--markdown-out",
            str(out_md),
            "--fail-on-regression",
            "--gate-metric",
            "em",
            "--gate-metric",
            "hit_at_1",
            "--quiet",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    card = json.loads(out_json.read_text(encoding="utf-8"))
    assert card["gate"]["passed"] is True
    assert {m["metric"] for m in card["gate"]["checked"]} == {"em", "hit_at_1"}
    md = out_md.read_text(encoding="utf-8")
    assert "| 정확도 | EM | 60.00% | 72.00% | +12.00pp | B |" in md
    assert "| 출처 정밀도 | 인용 정밀도 (답변 기준) | 95.00% | 97.00% | +2.00pp | B |" in md
    assert "| 예상 비용 | 추정 비용 | $0.0320 | $0.0320 | 0.0000 USD | 동률 |" in md
    assert "Run B: 슬롯 Mock 측정" in md
    assert "결과: **통과**" in md


def test_cli_input_errors_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # 모드 미지정
    assert cli.main(["--quiet"]) == 2
    # 없는 후보
    assert cli.main(["--manifest", str(MANIFEST), "--a", "nope", "--b", "dense_hybrid_rrf", "--quiet"]) == 2
    assert "사용 가능" in capsys.readouterr().err
    # 없는 파일
    assert cli.main(["--a-run", str(tmp_path / "missing.json"), "--b-run", str(tmp_path / "x.json")]) == 2
    # 잘못된 단가 파일
    bad = tmp_path / "prices.json"
    bad.write_text(json.dumps({"input_per_1m_usd": -1}), encoding="utf-8")
    assert (
        cli.main(["--manifest", str(MANIFEST), "--a", "bm25_kiwi", "--b", "bm25_char_bigram", "--a-pricing", str(bad)])
        == 2
    )


def test_cli_report_mode_reads_bilingual_audit_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    report = {
        "benchmark": "korean-korquad-retrieval-e2e",
        "candidates": {
            "dense_hybrid_rrf": {
                "status": "measured",
                "retrieval": {
                    "aggregate": {"n": 24, "hit_at_1": 0.9167, "hit_at_3": 1.0, "ndcg_at_5": 0.9638, "p95_ms": 8.1}
                },
                "generation": {
                    "mode": "ollama",
                    "em": 0.58,
                    "char_f1": 0.62,
                    "citation_precision_answered": 1.0,
                    "citation_accuracy_all": 0.708,
                    "llm": {"rows": [{"tokens": [1200, 200]}, {"tokens": [1300, 180]}]},
                },
            },
            "bm25_kiwi": {
                "status": "measured",
                "retrieval": {
                    "aggregate": {"n": 24, "hit_at_1": 0.875, "hit_at_3": 1.0, "ndcg_at_5": 0.9539, "p95_ms": 0.53}
                },
                "generation": {"mode": "retrieval_only", "em": None, "char_f1": None},
            },
            "dense_e5_small_q8": {"status": "skipped", "reason": "models_dir_not_supplied"},
        },
    }
    path = tmp_path / "korean.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    pricing = tmp_path / "p.json"
    pricing.write_text(json.dumps({"input_per_1m_usd": 1.0, "output_per_1m_usd": 2.0}), encoding="utf-8")
    assert (
        cli.main(
            [
                "--a-report",
                str(path),
                "--a-candidate",
                "bm25_kiwi",
                "--b-report",
                str(path),
                "--b-candidate",
                "dense_hybrid_rrf",
                "--b-pricing",
                str(pricing),
                "--quiet",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    # 스킵된 후보는 비교 입력으로 거부(exit 2)
    assert (
        cli.main(
            [
                "--a-report",
                str(path),
                "--a-candidate",
                "dense_e5_small_q8",
                "--b-report",
                str(path),
                "--b-candidate",
                "bm25_kiwi",
            ]
        )
        == 2
    )
    assert "측정되지 않았어요" in capsys.readouterr().err
    assert out == ""
    assert (
        cli.main(
            [
                "--a-report",
                str(path),
                "--a-candidate",
                "bm25_kiwi",
                "--b-report",
                str(path),
                "--b-candidate",
                "dense_hybrid_rrf",
                "--b-pricing",
                str(pricing),
            ]
        )
        == 0
    )
    md = capsys.readouterr().out
    # 토큰 2500 in / 380 out × $1/1M, $2/1M = 0.0025 + 0.00076 = 0.00326
    assert "$0.0033" in md
    assert "| 출처 정밀도 | 인용 정밀도 (답변 기준) | N/A | 100.00% | — | — |" in md


# ---------------------------------------------------------------- API 엔드포인트


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def _drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def _setup_project(client: TestClient, app) -> tuple[str, str]:
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    _drain(app)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={})
    _drain(app)
    spec = plsvc.guided_template(embedder="hash")
    spec["nodes"].append({"id": "ans", "type": "answer.extractive", "params": {}})
    spec["edges"] += [["q", "ans"], ["fuse", "ans"]]
    spec["lanes"]["online"].append("ans")
    client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec)
    client.post(f"/api/v1/projects/{pid}/indexes", json={})
    _drain(app)
    vid = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"/api/v1/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/datasets/{did}:import-sample")
    for case in client.get(f"/api/v1/projects/{pid}/datasets/{did}/cases").json()["data"]:
        client.patch(f"/api/v1/projects/{pid}/cases/{case['id']}", json={"review_status": "reviewed"})
    return pid, did


def _run_eval(client: TestClient, app, pid: str, **body: Any) -> dict[str, Any]:
    r = client.post(f"/api/v1/projects/{pid}/evaluations", json=body)
    assert r.status_code == 202, r.json()
    _drain(app)
    eid = r.json()["data"]["evaluation_id"]
    return client.get(f"/api/v1/projects/{pid}/evaluations/{eid}").json()["data"]


def test_compare_endpoint_json_markdown_and_warnings(client: TestClient, app):
    pid, did = _setup_project(client, app)
    first = _run_eval(client, app, pid, dataset_id=did, mode="answer", k=5)
    second = _run_eval(client, app, pid, dataset_id=did, mode="answer", k=5)
    # 같은 조건의 두 평가 → 조건 경고 없음
    r = client.get(f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": second["id"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    card, md = data["card"], data["markdown"]
    assert card["schema_version"] == "eval-ab-compare-card-v1"
    assert card["left"]["label"] == first["id"] and card["right"]["label"] == second["id"]
    assert card["warnings"] == []
    keys = [row["key"] for sec in card["sections"] for row in sec["rows"]]
    assert "hit_at_5" in keys and "recall_at_5" in keys and "ndcg_at_5" in keys and "mrr" in keys
    assert "latency_ms" in keys
    # 샘플 문항에는 참조 정답이 없어 EM·F1은 측정되지 않아 행 자체가 N/A로 만들어진다
    assert "em" not in keys and "char_f1" not in keys
    # 원장에 유료 호출이 없으므로 추적된 0원으로 표기된다(미추적 이전 평가는 N/A)
    cost_row = next(row for sec in card["sections"] for row in sec["rows"] if row["key"] == "cost")
    assert cost_row["unit"] == "krw" and cost_row["a"] == 0.0
    citation = next(
        row for sec in card["sections"] for row in sec["rows"] if row["key"] == "citation_precision_answered"
    )
    assert citation["a"] is None and citation["b"] is None  # Studio 요약에는 없음 → N/A
    assert "### A/B 평가 비교 카드" in md and "N/A" in md
    md_resp = client.get(
        f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": second["id"], "format": "md"}
    )
    assert md_resp.status_code == 200 and md_resp.headers["content-type"].startswith("text/markdown")
    assert md_resp.text == md
    # 같은 평가끼리는 422, 잘못된 format은 422, 없는 평가는 404
    assert (
        client.get(
            f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": first["id"]}
        ).status_code
        == 422
    )
    assert (
        client.get(
            f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": second["id"], "format": "xml"}
        ).status_code
        == 422
    )
    assert (
        client.get(
            f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": "eval_nope"}
        ).status_code
        == 404
    )
    # k가 다른 평가와 비교하면 조건 차이 경고가 붙는다
    other = _run_eval(client, app, pid, dataset_id=did, mode="answer", k=1)
    mixed = client.get(
        f"/api/v1/projects/{pid}/evaluations:compare", params={"a": first["id"], "b": other["id"]}
    ).json()["data"]
    assert any("평가 조건이 달라요" in w and "k 5 ≠ 1" in w for w in mixed["card"]["warnings"])
    assert "⚠️ 평가 조건이 달라요" in mixed["markdown"]


def test_unlisted_k_metrics_get_readable_labels():
    assert ec.accuracy_label("recall_at_8") == "Recall@8"
    assert ec.accuracy_label("ndcg_at_20") == "nDCG@20"
    assert ec.accuracy_label("hit_at_x") == "hit_at_x"


def test_partial_token_records_do_not_understate_cost():
    def report(rows):
        generation = {"mode": "local_llm", "em": 0.5, "llm": {"rows": rows}}
        entry = {"status": "measured", "retrieval": {"aggregate": {"n": 2}}, "generation": generation}
        return {"candidates": {"x": entry}}

    pricing = {"input_per_1m_usd": 1.0, "output_per_1m_usd": 1.0}
    whole = ec.run_from_bilingual_report(report([{"tokens": [10, 5]}, {"tokens": [20, 5]}]), "x", pricing=pricing)
    assert whole["cost"]["value"] == pytest.approx(40 / 1_000_000)
    part = ec.run_from_bilingual_report(report([{"tokens": [10, 5]}, {"tokens": None}]), "x", pricing=pricing)
    assert part["cost"]["value"] is None
    assert any("1/2문항" in note for note in part["notes"])
