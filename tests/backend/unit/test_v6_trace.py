"""v6 추적표가 저장소와 맞는지 검사한다: 63개 기능·14개 연구, 근거 파일 존재, 미측정을 통과로 세지 않음."""

from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def load():
    spec = importlib.util.spec_from_file_location("v6_trace", ROOT / "rag-v6" / "trace.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trace_covers_every_feature_and_research_with_real_files(tmp_path: Path):
    trace = load()
    # 저장된 독립 실측이 없을 때: junit 없이는 어떤 인수도 통과로 세지 않는다.
    empty = trace.build({}, tmp_path)["summary"]
    assert empty["acceptance_pass"] == 0 and "PASS" not in empty["acceptance"]
    result = trace.build({})
    s = result["summary"]
    assert s["features"] == 63 and sum(s["scope_counts"].values()) == 63
    assert len(result["research"]) == 14 and s["research_pass"] == 0
    # 저장소의 측정 입력을 다시 채점한 통과만 있을 수 있다: 독립 자료 실측(잠근 test 문항)이고 계약 시험 통과는 0
    for row in result["features"]:
        if row["acceptance"] == "PASS":
            assert row["evidence_basis"] == "independent_measurement" and row["measured_source"] == "independent"
    assert "PASS" not in s["acceptance_by_basis"]["contract_tests"]
    for row in result["features"]:
        if row["status"] == "IMPLEMENTED":
            assert row["v5_modules"] and row["tests"], row["id"]
        if row["status"] in ("NOT_STARTED", "BLOCKED"):
            assert row["acceptance"] in ("NOT_MET", "BLOCKED"), row["id"]


def test_acceptance_needs_passing_tests_in_junit(tmp_path: Path):
    trace = load()
    suite = ET.Element("testsuite")
    ET.SubElement(suite, "testcase", classname="tests.backend.unit.test_sdk", name="a")
    bad = ET.SubElement(suite, "testcase", classname="tests.backend.unit.test_research", name="b")
    ET.SubElement(bad, "failure")
    path = tmp_path / "j.xml"
    ET.ElementTree(suite).write(path)
    rows = {r["id"]: r for r in trace.build(trace.junit_files(path))["features"]}
    assert rows["F11"]["acceptance"] == "PASS"  # test_sdk만 연결, 통과
    assert rows["C07"]["acceptance"] == "FAIL"  # 연결한 시험 실패
    assert rows["A03"]["acceptance"] == "FAIL"  # 시험이 junit에 없으면 통과가 아니다
    assert rows["A01"]["acceptance"] == "NOT_MET"  # 전문가 판정 기준은 저장소 안에서 확인 불가


def test_test_pass_rate_counts_each_test_once_and_local_model_pass_is_not_external(tmp_path: Path):
    trace = load()
    suite = ET.Element("testsuite")
    # test_human_studies는 여러 기능(B06·B07·C01·…)이 함께 쓰는 시험 파일이다. 한 번만 세야 한다.
    for i in range(3):
        ET.SubElement(suite, "testcase", classname="tests.backend.unit.test_human_studies", name=f"h{i}")
    ET.SubElement(suite, "testcase", classname="tests.backend.unit.test_unlinked_example", name="u")
    skipped = ET.SubElement(suite, "testcase", classname="tests.backend.unit.test_sdk", name="s")
    ET.SubElement(skipped, "skipped")
    path = tmp_path / "j.xml"
    ET.ElementTree(suite).write(path)
    m = trace.build(trace.junit_files(path))["summary"]["metrics"]
    assert m["automated_tests_passed"]["num"] == 4 and m["automated_tests_passed"]["den"] == 4
    assert m["automated_tests_passed"]["skipped"] == 1
    assert m["_note"]["linked_tests"]["passed"] == 3  # 연결한 시험 파일 기준(연결 안 된 파일 제외), 중복 없음
    # C05는 외부 모델 키가 필요한 묶음이지만 저장된 입력은 로컬 모델로 잰 것이라 실제 외부 연동 검증으로 세지 않는다
    rows = {r["id"]: r for r in trace.build({})["features"]}
    assert rows["C05"]["acceptance"] == "PASS" and rows["C05"]["external"] and not rows["C05"]["external_exercised"]
    full = trace.build(trace.junit_files(path))["summary"]["metrics"]
    assert full["external_verified"]["num"] == 0 and "C05" in full["_note"]["external_pass_local_model"]


def test_local_model_input_only_matches_the_frozen_file(tmp_path: Path):
    trace = load()
    src = ROOT / "rag-v6" / "results" / "acceptance" / "C05.json"
    (tmp_path / "C05.json").write_bytes(src.read_bytes())
    assert trace.local_model_input("C05", tmp_path)
    (tmp_path / "C05.json").write_bytes(src.read_bytes() + b"\n")  # 다시 잰 입력은 해시가 달라 빠진다
    assert not trace.local_model_input("C05", tmp_path)
    assert not trace.local_model_input("B03", tmp_path)
