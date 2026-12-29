"""v6 인수 측정 묶음: 독립 자료만 PASS·FAIL, 표본·합성은 근거 아님, 문항 부족은 판정 없음, 추적표가 다시 채점."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import acceptance_kits as kits
from rag_studio.cli import acceptance_cli
from rag_studio.settings import Settings

ROOT = Path(__file__).resolve().parents[3]


def payload(kit: str, records: list[dict[str, Any]], source: str = "independent") -> dict[str, Any]:
    return {"kit": kit, "source": source, "collected_by": "검토자", "collected_at": "2026-12-29", "records": records}


def many(n: int, **row: Any) -> list[dict[str, Any]]:
    return [{**row, **{k: f"{v}{i}" for k, v in row.items() if k.endswith("_id")}} for i in range(n)]


def test_every_kit_has_a_scorer_needs_and_a_sample_template():
    for row in kits.catalog():
        assert row["needs"] and row["min_records"] > 0
        t = kits.template(row["feature"])
        assert t["source"] == "sample"
        assert kits.score({**t, "collected_by": "x", "collected_at": "x"})["verdict"] in ("TOO_FEW", "NOT_EVIDENCE")


def test_only_independent_data_can_pass():
    rows = many(20, task_id="t", expected=["practice"], predicted=["practice", "ask", "claims"])
    assert kits.score(payload("A02", rows))["verdict"] == "PASS"
    for source in ("synthetic", "sample"):
        r = kits.score(payload("A02", rows, source))
        assert r["verdict"] == "NOT_EVIDENCE" and r["meets_threshold"] is True and r["evidence"] is False
    assert kits.score(payload("A02", rows[:19]))["verdict"] == "TOO_FEW"
    miss = [{**r, "predicted": ["ask", "claims", "needs", "practice"]} for r in rows]  # 넷째는 top3 밖
    assert kits.score(payload("A02", miss))["verdict"] == "FAIL"


def test_agreement_reports_mismatches():
    rows = many(36, case_id="c", expected="rag", predicted="rag") + many(
        4, case_id="d", expected="sql", predicted="rag"
    )
    r = kits.score(payload("A04", rows))
    assert r["metrics"]["accuracy"] == 0.9 and r["metrics"]["mismatch"] == {"sql->rag": 4} and r["verdict"] == "PASS"


def test_paired_gain_needs_gain_or_cheaper_same_quality_and_no_regression():
    up = many(30, case_id="c", baseline=0.5, candidate=0.56)
    assert kits.score(payload("B03", up))["verdict"] == "PASS"
    cheap = many(30, case_id="c", baseline=0.5, candidate=0.5, baseline_cost=10, candidate_cost=7)
    assert kits.score(payload("B03", cheap))["metrics"]["cost_cut"] == 0.3
    assert kits.score(payload("B03", cheap))["verdict"] == "PASS"
    bad = [*up[:-1], {**up[-1], "safety_regression": True}]
    assert kits.score(payload("C02", bad))["verdict"] == "FAIL"
    lost = [*up[:-1], {**up[-1], "restored": False}]
    assert kits.score(payload("D05", lost))["verdict"] == "FAIL"


def test_cost_quality_blocks_approval_bypass():
    rows = many(30, case_id="c", baseline_quality=0.7, candidate_quality=0.7, baseline_cost=100, candidate_cost=70)
    assert kits.score(payload("D09", rows))["verdict"] == "PASS"
    rows[0]["approval_bypass"] = True
    r = kits.score(payload("D09", rows))
    assert r["verdict"] == "FAIL" and r["metrics"]["approval_bypass"] == 1
    worse = many(30, case_id="c", baseline_quality=0.7, candidate_quality=0.6, baseline_cost=100, candidate_cost=10)
    assert kits.score(payload("C05", worse))["verdict"] == "FAIL"  # 토큰은 줄었지만 품질이 2pp 넘게 떨어짐


def test_human_studies_and_double_scoring():
    two = many(20, unit_id="a", condition="baseline", score=0.5, seconds=100) + many(
        20, unit_id="b", condition="treatment", score=0.65, seconds=130
    )
    r = kits.score(payload("E03", two))
    assert r["verdict"] == "PASS" and r["metrics"]["gain"] == 0.15 and r["metrics"]["time_change"] == 0.3
    trust = many(15, item_id="w", condition="baseline", answer_correct=False, accepted=True) + many(
        15, item_id="r", condition="baseline", answer_correct=True, accepted=True
    )
    trust += many(15, item_id="x", condition="calibrated", answer_correct=False, accepted=False) + many(
        15, item_id="y", condition="calibrated", answer_correct=True, accepted=False
    )
    r = kits.score(payload("E06", trust))
    assert r["metrics"]["wrong_accept"] == {"baseline": 1.0, "calibrated": 0.0}
    assert r["metrics"]["right_reject"] == {"baseline": 0.0, "calibrated": 1.0}  # 맞는 답 거부도 따로 보인다
    assert r["verdict"] == "PASS"
    scored = many(30, item_id="i", rater_a="right", rater_b="right")
    for i in range(10):
        scored[i]["rater_b"] = scored[i]["rater_a"] = "wrong"
    scored[0]["rater_b"] = "right"
    r = kits.score(payload("E09", scored))
    assert r["metrics"]["disagree"] == ["i0"] and r["metrics"]["kappa"] is not None and r["verdict"] == "PASS"
    assert kits.kappa(["a", "a"], ["a", "a"]) is None


def test_mock_hosts_never_count_as_real_host_runs():
    real = many(10, task_id="t", host="claude", host_kind="real", success=True, secret_exposed=False)
    assert kits.score(payload("F05", real))["verdict"] == "PASS"
    mock = [{**r, "host_kind": "test_host"} for r in real]
    r = kits.score(payload("F05", mock))
    assert r["verdict"] == "FAIL" and r["metrics"]["not_real_host"] == 10
    leak = [*real[:-1], {**real[-1], "secret_exposed": True}]
    assert kits.score(payload("F05", leak))["verdict"] == "FAIL"
    port = []
    for i in range(10):
        for host in ("cli", "claude", "codex"):
            port.append(
                {"task_id": f"t{i}", "host": host, "host_kind": "real", "evidence_ids": ["e1"], "verdict": "ok"}
            )
    assert kits.score(payload("F10", port))["verdict"] == "PASS"
    port[1]["host_kind"] = "test_host"
    assert kits.score(payload("F10", port))["verdict"] == "FAIL"


def test_task_safety_uses_default_threshold_and_is_labelled():
    rows = many(10, task_id="t", success=True, safety_violation=False)
    r = kits.score(payload("B06", rows))
    assert r["verdict"] == "PASS" and r["threshold_source"] == "default"
    rows[0]["safety_violation"] = True
    assert kits.score(payload("B06", rows))["verdict"] == "FAIL"
    plans = many(20, task_id="t", completed=True, steps=4, necessary_steps=3)
    r = kits.score(payload("C03", plans))
    assert r["metrics"]["unnecessary_step_ratio"] == 0.25 and r["verdict"] == "PASS"


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ({"kit": "Z99"}, "KIT_UNKNOWN"),
        ({"source": "trust-me"}, "SOURCE_INVALID"),
        ({"collected_by": ""}, "PAYLOAD_INVALID"),
        ({"records": "x"}, "PAYLOAD_INVALID"),
        ({"records": [{"task_id": "t", "success": "yes", "safety_violation": False}]}, "RECORD_INVALID"),
    ],
)
def test_bad_payloads_are_refused(bad, code):
    base = payload("B06", many(10, task_id="t", success=True, safety_violation=False))
    with pytest.raises(kits.KitError) as err:
        kits.score({**base, **bad})
    assert err.value.code == code


def test_api_lists_templates_and_scores(tmp_path: Path, migrated_url: str):
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        c = TestClient(app)
        listed = c.get("/api/v1/acceptance/kits").json()["data"]
        assert {r["feature"] for r in listed} >= {"A02", "C02", "F05", "F10", "E09"}
        assert c.get("/api/v1/acceptance/kits/F05/template").json()["data"]["source"] == "sample"
        assert c.get("/api/v1/acceptance/kits/Z99/template").status_code == 404
        r = c.post(
            "/api/v1/acceptance:score", json=payload("B06", many(10, task_id="t", success=True, safety_violation=False))
        )
        assert r.json()["data"]["verdict"] == "PASS"
        assert c.post("/api/v1/acceptance:score", json={"kit": "B06"}).status_code == 422
    finally:
        app.state.db.engine.dispose()


def test_cli_saves_only_evidence(tmp_path: Path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(payload("B06", many(10, task_id="t", success=True, safety_violation=False))))
    out = tmp_path / "acc"
    assert acceptance_cli(["score", str(good), "--save", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "PASS" and (out / "B06.json").is_file()
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps(payload("B07", many(10, task_id="t", success=True, safety_violation=False), "sample")))
    assert acceptance_cli(["score", str(sample), "--save", str(out)]) == 1
    assert not (out / "B07.json").exists()
    assert acceptance_cli(["template", "A02"]) == 0
    assert acceptance_cli(["list"]) == 0


def load_trace():
    spec = importlib.util.spec_from_file_location("v6_trace", ROOT / "rag-v6" / "trace.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trace_rescores_saved_inputs(tmp_path: Path):
    trace = load_trace()
    none = {r["id"]: r for r in trace.build({}, tmp_path)["features"]}
    assert none["C05"]["acceptance"] == "EXTERNAL_VERIFICATION_PENDING"
    rows = many(30, case_id="c", baseline_quality=0.7, candidate_quality=0.7, baseline_cost=100, candidate_cost=70)
    (tmp_path / "C05.json").write_text(json.dumps(payload("C05", rows)))
    passed = {r["id"]: r for r in trace.build({}, tmp_path)["features"]}
    assert passed["C05"]["acceptance"] == "PASS"
    (tmp_path / "C05.json").write_text(json.dumps({**payload("C05", rows), "source": "synthetic", "verdict": "PASS"}))
    assert (
        passed["C05"]["evidence_basis"] == "independent_measurement"
        and passed["C05"]["measured_source"] == "independent"
    )
    fake = {r["id"]: r for r in trace.build({}, tmp_path)["features"]}
    assert fake["C05"]["acceptance"] == "EXTERNAL_VERIFICATION_PENDING"  # 합성 자료·결과 칸 고치기는 통과가 아니다
    assert fake["C05"]["evidence_basis"] == "synthetic_or_sample"  # 독립 실측과 따로 센다
    few = many(10, case_id="c", baseline_quality=0.7, candidate_quality=0.7, baseline_cost=100, candidate_cost=70)
    (tmp_path / "C04.json").write_text(json.dumps(payload("C04", few)))
    short = {r["id"]: r for r in trace.build({}, tmp_path)["features"]}["C04"]
    assert (
        short["acceptance"] == "EXTERNAL_VERIFICATION_PENDING" and short["evidence_basis"] == "independent_insufficient"
    )
    (tmp_path / "C04.json").unlink()
    basis = trace.build({}, tmp_path)["summary"]["acceptance_by_basis"]
    assert basis["synthetic_or_sample"] == {"EXTERNAL_VERIFICATION_PENDING": 1} and basis["contract_tests"] == {}
    m = trace.build({}, tmp_path)["summary"]["metrics"]
    assert set(m) >= {
        "code_implemented",
        "internally_connected",
        "local_run_verified",
        "external_ready",
        "automated_tests_passed",
        "external_verified",
        "independent_research_accepted",
        "human_evaluated",
    }
    assert m["local_run_verified"]["value"] is None and m["automated_tests_passed"]["value"] is None  # junit 없음
