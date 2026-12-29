"""화면 18·19의 계산: 조건이 다르면 우세를 말하지 않고, 재지 못한 것은 0점으로 적지 않는다."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.application import evaluations, rubric_scoring
from rag_studio.runtime.diagnose import CAUSE_LABEL
from rag_studio.storage.models_data import CaseResultRow, EvaluationRow

from .test_eval_compare import _run_eval, _setup_project, app, client  # noqa: F401


@pytest.fixture
def world(client: TestClient, app) -> dict[str, Any]:  # noqa: F811
    pid, did = _setup_project(client, app)
    runs = [_run_eval(client, app, pid, dataset_id=did, mode="answer", k=5)["id"] for _ in range(2)]
    return {"pid": pid, "did": did, "runs": runs, "api": f"/api/v1/projects/{pid}"}


def grade(app, eid: str, marks: str) -> list[str]:  # noqa: F811
    """문항 순서대로 결과를 정한다. R 맞음 W 틀림 M 섞임 H 보류 U 근거 없는 답 N 맞게 보류 F 실패 ? 채점 못 함"""
    with app.state.db.session() as s:
        rows = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == eid)))
        rows.sort(key=lambda r: r.seq)
        assert len(marks) <= len(rows)
        for r, m in zip(rows, marks + "R" * (len(rows) - len(marks)), strict=True):
            given = {**(r.diagnosis.get("evaluated_input") or {}), "answerable": m not in "UN"}
            word = {"R": "right", "W": "wrong", "M": "mixed"}.get(m)
            r.diagnosis = {**r.diagnosis, "evaluated_input": given, "answer_grade": word}
            r.answer_status, r.failed = "abstained" if m in "HN" else "answered", m == "F"
        return [r.id for r in rows]


def get(client: TestClient, url: str, **params: Any) -> Any:  # noqa: F811
    r = client.get(url, params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_same_conditions_give_a_paired_result_with_links(client, app, world):  # noqa: F811
    a, b = world["runs"]
    old, new = grade(app, a, "WRRH"), grade(app, b, "RWRH")
    out = get(client, f"{world['api']}/evaluations:compare", a=a, b=b)
    assert out["comparable"] is True and all(c["same"] for c in out["conditions"])
    assert {"snapshot_id", "metric_def_version", "dataset_version"} <= {c["key"] for c in out["conditions"]}
    pair = out["paired"]
    assert pair["counts"]["before"]["wrong"] == pair["counts"]["after"]["wrong"] == 1
    assert pair["small_sample"] and "SMALL_SAMPLE" in {r["code"] for r in pair["reasons"]}
    moved = {c["seq"]: c for c in pair["changes"] if c["before"]["outcome"] != c["after"]["outcome"]}
    assert len(moved) == 2
    first = moved[min(moved)]
    assert (first["before"]["id"], first["after"]["id"]) == (old[0], new[0])
    assert (first["before"]["outcome"], first["after"]["outcome"]) == ("wrong", "right")


@pytest.mark.parametrize("change", ["k", "snapshot", "metric", "code", "partial"])
def test_different_conditions_never_name_a_winner(client, app, world, change: str):  # noqa: F811
    a, b = world["runs"]
    if change == "k":
        b = _run_eval(client, app, world["pid"], dataset_id=world["did"], mode="answer", k=1)["id"]
    with app.state.db.session() as s:
        ev = s.get(EvaluationRow, b)
        rows = list(s.scalars(select(CaseResultRow).where(CaseResultRow.evaluation_id == b)))
        for r in rows:
            r.latency_ms = 9_999.0  # 우세를 말할 만큼 큰 차이를 만든다
        flight = {**ev.preflight, "conditions": {**ev.preflight["conditions"]}}
        if change == "snapshot":
            ev.snapshot_id = flight["conditions"]["snapshot_id"] = "snp_other"
        elif change == "metric":
            ev.metric_def_version = flight["conditions"]["metric_def_version"] = "9.9"
        elif change == "code":
            flight["reproduction"] = {**(flight.get("reproduction") or {}), "code_sha256": "0" * 64}
        elif change == "partial":
            s.delete(rows[0])
        ev.preflight = flight
    out = get(client, f"{world['api']}/evaluations:compare", a=a, b=b)
    card = out["card"]
    assert out["comparable"] is False and out["paired"] is None and card["warnings"]
    assert card["summary"]["overall"] is None and "우세를 판정하지 않았어요" in out["markdown"]
    assert {x["winner"] for x in [*card["sections"], *card["summary"]["sections"]]} == {None}
    assert {r["winner"] for sec in card["sections"] for r in sec["rows"]} == {None}
    assert any(r["delta"] is not None for sec in card["sections"] for r in sec["rows"])  # 값은 숨기지 않는다
    differing = {c["key"] for c in out["conditions"] if not c["same"]}
    assert differing == {"k": {"k"}, "snapshot": {"snapshot_id"}, "metric": {"metric_def_version"}}.get(change, set())


def test_easy_result_counts_right_wrong_and_new_wrong(client, app, world):  # noqa: F811
    a, b = world["runs"]
    grade(app, a, "WRRR")
    ids = grade(app, b, "WWMH")
    out = get(client, f"{world['api']}/evaluations/{b}/easy-result")
    assert out["status"] == "measured" and out["graded"] == out["total"] == len(ids)
    assert out["correct"] == out["total"] - 4 and out["counts"]["held"] == 1
    assert [(w["id"], w["outcome"], w["new"]) for w in out["wrong"]] == [
        (ids[0], "wrong", False),
        (ids[1], "wrong", True),
        (ids[2], "mixed", True),
    ]
    assert out["new_wrong"] == 2 and out["small_sample"] and out["needed"] == 30
    assert out["previous"]["evaluation_id"] == a and out["previous"]["same_setup"] is True


def test_correct_refusals_count_and_unsupported_answers_are_wrong(client, app, world):  # noqa: F811
    ids = grade(app, world["runs"][0], "NUF")
    out = get(client, f"{world['api']}/evaluations/{world['runs'][0]}/easy-result")
    assert out["correct"] == len(ids) - 2 and out["counts"]["failed"] == 1
    assert [w["outcome"] for w in out["wrong"]] == ["unsupported"]
    assert out["previous"] is None and out["new_wrong"] is None and out["wrong"][0]["new"] is None


def test_zero_correct_differs_from_not_measured(client, app, world):  # noqa: F811
    a, b = world["runs"]
    n = len(grade(app, a, ""))
    grade(app, a, "W" * n)
    grade(app, b, "?" * n)
    zero, unknown = (get(client, f"{world['api']}/evaluations/{x}/easy-result") for x in (a, b))
    assert (zero["status"], zero["correct"], zero["graded"]) == ("measured", 0, n)
    assert (unknown["status"], unknown["correct"], unknown["graded"]) == ("unmeasured", None, 0)
    search = _run_eval(client, app, world["pid"], dataset_id=world["did"], mode="retrieve", k=5)["id"]
    only = get(client, f"{world['api']}/evaluations/{search}/easy-result")
    assert (only["status"], only["correct"], only["counts"], only["wrong"]) == ("unmeasured", None, None, [])


def test_easy_result_ignores_an_earlier_run_under_other_conditions(client, app, world):  # noqa: F811
    other = _run_eval(client, app, world["pid"], dataset_id=world["did"], mode="answer", k=1)["id"]
    grade(app, other, "R")
    assert get(client, f"{world['api']}/evaluations/{other}/easy-result")["previous"] is None


def test_results_stay_inside_the_project(client, app, world):  # noqa: F811
    other = client.post("/api/v1/projects", json={"name": "다른"}).json()["data"]["id"]
    a, b = world["runs"]
    assert client.get(f"/api/v1/projects/{other}/evaluations/{a}/easy-result").status_code == 404
    assert client.get(f"/api/v1/projects/{other}/evaluations:compare", params={"a": a, "b": b}).status_code == 404


def report_lines() -> list[str]:
    """평가 보고서와 결과 화면에 서버가 쓸 수 있는 문장. 영어 화면의 번역 시험이 이 목록을 쓴다."""
    recall = {"value": 0.5, "k": 5, "eligible": 4, "failed": 1, "unsupported": 0}
    kinds = [{"type": t, "metrics": {"recall": {"value": v}}} for t, v in (("미지정", 0.1), ("fact", 0.9))]
    given: list[tuple[dict[str, Any], dict[str, Any]]] = [
        ({"recall": recall, "answer_exact_match": {"value": 0.2}}, {c: {"count": 3}}) for c in CAUSE_LABEL
    ]
    given += [({"recall": {"value": None, "unsupported": 2}}, {}), ({}, {})]
    out: list[str] = []
    for metrics, causes in given:
        made = evaluations.interpret(metrics, kinds, causes, 3, 5)
        out += made["sentences"] + made["next_actions"]
    out += [f"- {label}: 2건(확정 1)" for label in CAUSE_LABEL.values()]
    out += ["- 미지정: — (n=2)", "- 미지정: 0.500 (n=2)"]
    out += [label for _, label in evaluations.COMPARE_CONDITION_FIELDS]
    for block in re.findall(r'"notes": \[(.*?)\]', inspect.getsource(rubric_scoring), re.S):
        out += re.findall(r'"([^"]+)"', block)
    return list(dict.fromkeys(out))


def test_the_english_report_test_covers_every_line_the_server_can_write():
    path = Path(__file__).resolve().parents[3] / "frontend" / "src" / "test" / "report-lines.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report_lines()
