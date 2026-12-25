"""Failure Graph 경량판: 4태그 분류 경계·우선순위, 원클릭 프리셋 diff, Before/After 영수증 (외부 호출 0)."""

from __future__ import annotations

import ast
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from rag_studio.runtime import failure_diagnose as F
from rag_studio.runtime import reader_gate

TAGS = ("retrieval_miss", "table_parse_broken", "unsupported_trap", "threshold_too_strict")


def obs(case_id: str = "c1", **kw: Any) -> F.CaseObservation:
    base: dict[str, Any] = {
        "case_id": case_id,
        "question": "질문",
        "answerable": True,
        "gold_ids": ("d1#c1",),
        "retrieved_ids": ("d1#c1", "d2#c1"),
        "top_k": 5,
    }
    base.update(kw)
    return F.CaseObservation(**base)


def tag_of(case: F.CaseObservation) -> str | None:
    return F.classify_case(case).tag


# ---------------------------------------------------------------- 4태그 분류


def test_four_tags_are_distinguished():
    cases = [
        obs("m", gold_ids=("d1#c1",), retrieved_ids=("x1", "x2"), answer_status="abstained"),
        obs("t", is_table=True, table_parse="damaged", answer_status="answered", passed=False),
        obs("u", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="answered"),
        obs("g", answer_status="abstained", gate_score=0.4, gate_threshold=1.026),
    ]
    diagnoses = F.classify_cases(cases)
    assert [d.tag for d in diagnoses] == list(TAGS)
    assert all(d.failed for d in diagnoses)
    assert [d.label for d in diagnoses] == [F.TAG_LABEL[t] for t in TAGS]
    assert F.tag_counts(diagnoses) == {t: 1 for t in TAGS}

    ok = F.classify_case(obs("ok", answer_status="answered"))
    assert ok.failed is False and ok.tag is None and ok.reason == "실패 아님"


def test_retrieval_miss_top_k_boundary():
    # k=2: 2번째(인덱스 1)까지는 top-k 안 → 검색 누락이 아니다.
    inside = obs("in", retrieved_ids=("x1", "d1#c1", "d2#c1"), top_k=2, answer_status="answered")
    assert F.classify_case(inside).failed is False
    # k=2: 3번째(인덱스 2)는 top-k 밖 → 검색 누락.
    outside = obs("out", retrieved_ids=("x1", "x2", "d1#c1"), top_k=2, answer_status="abstained")
    d = F.classify_case(outside)
    assert d.tag == "retrieval_miss"
    assert d.evidence["gold_ranks"] == {}
    assert d.evidence["missing_gold_ids"] == ["d1#c1"]
    assert "top-2" in d.reason

    # 기대 근거 여러 개 중 하나만 빠져도 위쪽 손실인 검색 누락으로 본다.
    partial = obs("p", gold_ids=("d1#c1", "d2#c1"), retrieved_ids=("d1#c1", "x1"), top_k=5, answer_status="abstained")
    dp = F.classify_case(partial)
    assert dp.tag == "retrieval_miss"
    assert dp.evidence["gold_ranks"] == {"d1#c1": 1}
    assert dp.evidence["missing_gold_ids"] == ["d2#c1"]
    assert "2개 중 1개" in dp.reason


def test_retrieval_only_evaluation_uses_gold_missing_as_failure():
    missing = obs("r1", gold_ids=("d1#c1",), retrieved_ids=("x1", "x2"), answer_status=None)
    assert F.classify_case(missing).tag == "retrieval_miss"
    found = obs("r2", gold_ids=("d1#c1",), retrieved_ids=("d1#c1",), answer_status=None)
    assert F.classify_case(found).failed is False
    no_gold = obs("r3", gold_ids=(), retrieved_ids=("x1",), answer_status=None)
    assert F.classify_case(no_gold).failed is False


def test_unsupported_trap_boundary():
    assert tag_of(obs("a", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="answered")) == (
        "unsupported_trap"
    )
    # 답변 불가 문항을 제대로 보류하면 성공이다.
    abstained = F.classify_case(obs("b", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="abstained"))
    assert abstained.failed is False and abstained.tag is None
    # 실행 오류는 함정이 아니다.
    error = F.classify_case(obs("c", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="error"))
    assert error.failed is True and error.tag is None


def test_table_parse_boundary():
    damaged = obs("t1", is_table=True, table_parse="low_confidence", answer_status="answered", passed=False)
    assert tag_of(damaged) == "table_parse_broken"
    # 파싱이 정상이거나 미측정이면 표 깨짐이 아니다.
    for status in ("ok", None):
        d = F.classify_case(obs("t2", is_table=True, table_parse=status, answer_status="answered", passed=False))
        assert d.failed is True and d.tag is None
    # 표 질문이 아니면 파싱 상태가 손상이어도 표 깨짐 태그를 달지 않는다.
    assert tag_of(obs("t3", is_table=False, table_parse="damaged", answer_status="answered", passed=False)) is None
    # 표 질문이어도 평가를 통과했으면 태그하지 않는다.
    passed = F.classify_case(obs("t4", is_table=True, table_parse="damaged", answer_status="answered"))
    assert passed.failed is False and passed.tag is None
    # 답변 불가 함정은 표 상태보다 함정이 먼저다.
    trap = obs(
        "t5",
        answerable=False,
        gold_ids=(),
        retrieved_ids=(),
        is_table=True,
        table_parse="damaged",
        answer_status="answered",
    )
    assert tag_of(trap) == "unsupported_trap"


def test_threshold_too_strict_boundary():
    # 점수 < 문턱 → 게이트가 막았다.
    below = obs("g1", answer_status="abstained", gate_score=0.4, gate_threshold=1.026)
    assert tag_of(below) == "threshold_too_strict"
    # 같은 점수면 reader_gate.decide처럼 연다(>=).
    equal = obs("g2", answer_status="abstained", gate_score=1.026, gate_threshold=1.026)
    d_equal = F.classify_case(equal)
    assert d_equal.tag is None and "게이트도 열려" in d_equal.reason
    # gate_open이 있으면 점수·문턱보다 그 판정을 먼저 믿는다.
    opened = obs("g3", answer_status="abstained", gate_open=True, gate_score=0.1, gate_threshold=1.026)
    assert tag_of(opened) is None
    closed = obs("g4", answer_status="abstained", gate_open=False)
    d_closed = F.classify_case(closed)
    assert d_closed.tag == "threshold_too_strict" and "게이트 판정 닫힘" in d_closed.reason
    # 게이트 기록이 없으면 문턱 과민으로 단정하지 않는다.
    no_evidence = F.classify_case(obs("g5", answer_status="abstained"))
    assert no_evidence.failed is True and no_evidence.tag is None
    assert "게이트 판정 기록이 없어" in no_evidence.reason
    # 기대 근거가 top-k 밖이면 게이트가 닫혀도 검색 누락이 먼저다.
    miss = obs("g6", gold_ids=("d1#c1",), retrieved_ids=("x1",), answer_status="abstained", gate_open=False)
    assert tag_of(miss) == "retrieval_miss"
    # 게이트가 닫혔어도 답을 했다면 문턱 과민(오보류)이 아니다.
    answered = obs("g7", answer_status="answered", passed=False, gate_open=False)
    assert tag_of(answered) is None
    # 기대 근거가 없으면 문턱 과민이 아니다.
    no_gold = obs("g8", gold_ids=(), answer_status="abstained", gate_open=False)
    assert tag_of(no_gold) is None


def test_gate_blocked_helper():
    assert F.gate_blocked(obs(gate_open=False)) is True
    assert F.gate_blocked(obs(gate_open=True)) is False
    assert F.gate_blocked(obs(gate_score=0.4, gate_threshold=1.026)) is True
    assert F.gate_blocked(obs(gate_score=1.026, gate_threshold=1.026)) is False
    assert F.gate_blocked(obs(gate_score=0.4)) is None
    assert F.gate_blocked(obs()) is None


def test_priority_order():
    assert F.TAG_PRIORITY == ("unsupported_trap", "table_parse_broken", "retrieval_miss", "threshold_too_strict")
    assert set(F.TAGS) == set(TAGS) and len(F.TAGS) == 4

    # 함정 > 표 깨짐
    trap_table = obs(
        "p1",
        answerable=False,
        gold_ids=(),
        retrieved_ids=(),
        is_table=True,
        table_parse="damaged",
        answer_status="answered",
    )
    assert tag_of(trap_table) == "unsupported_trap"
    # 표 깨짐 > 검색 누락 (파싱 손상이 먼저 고칠 원인)
    table_miss = obs("p2", is_table=True, table_parse="damaged", retrieved_ids=("x1",), answer_status="abstained")
    assert tag_of(table_miss) == "table_parse_broken"
    # 표 깨짐 > 문턱 과민
    table_gate = obs("p3", is_table=True, table_parse="low_confidence", answer_status="abstained", gate_open=False)
    assert tag_of(table_gate) == "table_parse_broken"
    # 검색 누락 > 문턱 과민
    miss_gate = obs(
        "p4",
        gold_ids=("d1#c1",),
        retrieved_ids=("x1",),
        answer_status="abstained",
        gate_score=0.1,
        gate_threshold=1.026,
    )
    assert tag_of(miss_gate) == "retrieval_miss"


def test_error_is_never_tagged():
    error = obs(
        "e1",
        answerable=False,
        gold_ids=(),
        retrieved_ids=(),
        is_table=True,
        table_parse="damaged",
        answer_status="error",
        passed=False,
    )
    d = F.classify_case(error)
    assert d.failed is True and d.tag is None and "error" in d.reason


def test_passed_flag_overrides_derived_failure():
    # 보류했지만 평가가 통과라고 기록했으면 실패가 아니다.
    assert F.classify_case(obs("o1", answer_status="abstained", passed=True)).failed is False
    # 답했지만 통과하지 못했다고 기록되면 실패이고, 게이트가 열려 있었어도 문턱 과민은 아니다.
    wrong = F.classify_case(obs("o2", answer_status="answered", passed=False, gate_open=True))
    assert wrong.failed is True and wrong.tag is None
    # 답했지만 오답이면서 기대 근거가 top-k 밖이면 검색 누락이다.
    wrong_miss = F.classify_case(obs("o3", retrieved_ids=("x1",), answer_status="answered", passed=False))
    assert wrong_miss.tag == "retrieval_miss"
    # 기대 근거가 지정되지 않은 문항은 태그하지 않는다.
    no_gold = F.classify_case(obs("o4", gold_ids=(), answer_status="abstained", passed=False))
    assert no_gold.failed is True and no_gold.tag is None and "gold" in no_gold.reason


def test_invalid_observation_is_rejected():
    with pytest.raises(ValueError):
        obs(case_id="")
    with pytest.raises(ValueError):
        obs(top_k=0)
    with pytest.raises(ValueError):
        obs(top_k=True)
    with pytest.raises(ValueError):
        obs(answer_status="skipped")
    with pytest.raises(ValueError):
        obs(table_parse="broken")
    with pytest.raises(ValueError):
        obs(gate_score=float("nan"))
    with pytest.raises(ValueError):
        obs(gate_threshold=float("inf"))
    with pytest.raises(ValueError):
        F.RunSnapshot(run_id="")


# ---------------------------------------------------------------- 원클릭 프리셋(파라미터 diff)


def changes_by_path(preset: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {change["path"]: change for change in preset["changes"]}


def test_retrieval_miss_preset_diff():
    preset = F.preset_for("retrieval_miss", current_params={"retrieve.k": 20, "answer.evidence_k": 5})
    assert preset["id"] == "failure_fix_retrieval_miss"
    assert preset["tag"] == "retrieval_miss"
    assert preset["label"] == "top_k 상향"
    assert "\n" not in preset["description"]
    changes = changes_by_path(preset)
    assert changes["retrieve.k"] == {"path": "retrieve.k", "from": 20, "from_known": True, "to": 40}
    assert changes["answer.evidence_k"] == {"path": "answer.evidence_k", "from": 5, "from_known": True, "to": 10}

    # 현재 값을 모르면 from을 지어내지 않는다.
    unknown = changes_by_path(F.preset_for("retrieval_miss"))
    assert unknown["retrieve.k"] == {"path": "retrieve.k", "from": None, "from_known": False, "to": 40}
    assert unknown["answer.evidence_k"] == {"path": "answer.evidence_k", "from": None, "from_known": False, "to": 10}

    # 중첩 dict와 둔한 증가(최소 +10/+5) 경계.
    nested = changes_by_path(
        F.preset_for("retrieval_miss", current_params={"retrieve": {"k": 12}, "answer": {"evidence_k": 3}})
    )
    assert nested["retrieve.k"]["from"] == 12 and nested["retrieve.k"]["to"] == 24
    assert nested["answer.evidence_k"]["from"] == 3 and nested["answer.evidence_k"]["to"] == 8


def test_retrieval_miss_preset_validates_current_values():
    with pytest.raises(ValueError):
        F.preset_for("retrieval_miss", current_params={"retrieve.k": 0})
    with pytest.raises(ValueError):
        F.preset_for("retrieval_miss", current_params={"retrieve.k": "20"})
    with pytest.raises(ValueError):
        F.preset_for("retrieval_miss", current_params={"answer.evidence_k": True})


def test_table_parse_broken_preset_diff():
    preset = F.preset_for(
        "table_parse_broken",
        current_params={"table_recovery.enabled": False, "table_recovery.targets": []},
        target_ids=["c2", "c1", "c2"],
    )
    assert preset["label"] == "VL 복구 대상 지정"
    changes = changes_by_path(preset)
    assert changes["table_recovery.enabled"] == {
        "path": "table_recovery.enabled",
        "from": False,
        "from_known": True,
        "to": True,
    }
    assert changes["table_recovery.targets"] == {
        "path": "table_recovery.targets",
        "from": [],
        "from_known": True,
        "to": ["c1", "c2"],
    }
    # 대상 case_id가 없으면 만들 수 없다(대상 없는 '복구 지정'을 만들지 않는다).
    with pytest.raises(ValueError):
        F.preset_for("table_parse_broken")
    with pytest.raises(ValueError):
        F.preset_for("table_parse_broken", target_ids=[])
    unknown = changes_by_path(F.preset_for("table_parse_broken", target_ids=["c9"]))
    assert unknown["table_recovery.enabled"]["from"] is None
    assert unknown["table_recovery.enabled"]["from_known"] is False
    assert unknown["table_recovery.targets"]["from"] is None
    assert unknown["table_recovery.targets"]["to"] == ["c9"]


def test_unsupported_trap_preset_diff():
    preset = F.preset_for("unsupported_trap", current_params={"reader_gate.enabled": False})
    assert preset["label"] == "Reader Gate 활성화"
    assert preset["changes"] == [{"path": "reader_gate.enabled", "from": False, "from_known": True, "to": True}]
    unknown = F.preset_for("unsupported_trap")
    assert unknown["changes"] == [{"path": "reader_gate.enabled", "from": None, "from_known": False, "to": True}]
    already = F.preset_for("unsupported_trap", current_params={"reader_gate": {"enabled": True}})
    assert already["changes"][0]["from"] is True and already["changes"][0]["to"] is True


def test_threshold_preset_matches_measured_policy():
    measured = {"ko": 0.867, "en": 5.24}
    for language, relaxed in measured.items():
        policy = reader_gate.policy_for(language).threshold
        preset = F.preset_for(
            "threshold_too_strict",
            current_params={"reader_gate.language": language, "reader_gate.threshold": policy},
        )
        assert preset["label"] == "문턱 완화"
        change = preset["changes"][0]
        assert change["path"] == "reader_gate.threshold"
        assert change["from"] == policy and change["from_known"] is True
        assert change["to"] == relaxed < policy

    # 언어를 주지 않으면 ko 정책. 현재 문턱을 모르면 정책 문턱을 기준으로 완화값만 제안한다.
    default = F.preset_for("threshold_too_strict")["changes"][0]
    assert default == {
        "path": "reader_gate.threshold",
        "from": None,
        "from_known": False,
        "to": 0.867,
    }
    en = F.preset_for("threshold_too_strict", current_params={"reader_gate.language": "en"})["changes"][0]
    assert en["to"] == 5.24 and en["from"] is None and en["from_known"] is False

    # 실측 정책이 아닌 현재 문턱은 같은 비율로 완화한다.
    custom = F.preset_for(
        "threshold_too_strict", current_params={"reader_gate.language": "ko", "reader_gate.threshold": 1.5}
    )["changes"][0]
    assert custom["from"] == 1.5 and custom["to"] == 1.268


def test_preset_rejects_unknown_tag_language_and_bad_threshold():
    with pytest.raises(ValueError):
        F.preset_for("unknown_tag")
    with pytest.raises(ValueError):
        F.preset_for("threshold_too_strict", current_params={"reader_gate.language": "ja"})
    with pytest.raises(ValueError):
        F.preset_for("threshold_too_strict", current_params={"reader_gate.threshold": "low"})
    with pytest.raises(ValueError):
        F.preset_for("threshold_too_strict", current_params={"reader_gate.threshold": 0})
    with pytest.raises(ValueError):
        F.preset_for("threshold_too_strict", current_params={"reader_gate.language": " "})


def test_presets_never_invent_current_values():
    for tag in TAGS:
        preset = F.preset_for(tag, target_ids=["c1"]) if tag == "table_parse_broken" else F.preset_for(tag)
        for change in preset["changes"]:
            assert change["from"] is None and change["from_known"] is False
            assert change["to"] is not None


# ---------------------------------------------------------------- 진단 묶음 + 수정 계획


def sample_failure_cases() -> list[F.CaseObservation]:
    return [
        obs("ok1", answer_status="answered"),
        obs("m1", retrieved_ids=("x1", "x2"), top_k=2, answer_status="abstained"),
        obs("m2", retrieved_ids=("x1",), top_k=2, answer_status="answered", passed=False),
        obs("t1", is_table=True, table_parse="damaged", answer_status="answered", passed=False),
        obs("u1", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="answered"),
        obs("g1", answer_status="abstained", gate_score=0.4, gate_threshold=1.026),
        obs("e1", answer_status="error"),
    ]


def test_diagnose_run_and_fix_plan_priority():
    run = F.diagnose_run("ev-before", sample_failure_cases(), current_params={"retrieve.k": 5, "answer.evidence_k": 3})
    assert run["schema_version"] == F.DIAGNOSE_SCHEMA_VERSION
    assert run["run_id"] == "ev-before"
    assert run["total"] == 7 and run["failed"] == 6 and run["passed"] == 1
    assert run["counts"] == {
        "retrieval_miss": 2,
        "table_parse_broken": 1,
        "unsupported_trap": 1,
        "threshold_too_strict": 1,
    }
    assert run["untagged_failures"] == 1  # error는 태그 밖
    assert [c["case_id"] for c in run["cases"]] == ["ok1", "m1", "m2", "t1", "u1", "g1", "e1"]

    plan = run["fix_plan"]
    # 우선순위 순으로 실패가 있는 태그만 나온다.
    assert [item["tag"] for item in plan] == [
        "unsupported_trap",
        "table_parse_broken",
        "retrieval_miss",
        "threshold_too_strict",
    ]
    by_tag = {item["tag"]: item for item in plan}
    assert by_tag["retrieval_miss"]["count"] == 2 and by_tag["retrieval_miss"]["case_ids"] == ["m1", "m2"]
    assert changes_by_path(by_tag["retrieval_miss"]["preset"])["retrieve.k"]["from"] == 5
    assert changes_by_path(by_tag["retrieval_miss"]["preset"])["retrieve.k"]["to"] == 15
    assert changes_by_path(by_tag["retrieval_miss"]["preset"])["answer.evidence_k"]["to"] == 8
    # 표 깨짐 프리셋의 VL 복구 대상은 그 태그로 분류된 case_id만.
    assert by_tag["table_parse_broken"]["case_ids"] == ["t1"]
    assert changes_by_path(by_tag["table_parse_broken"]["preset"])["table_recovery.targets"]["to"] == ["t1"]
    assert by_tag["unsupported_trap"]["case_ids"] == ["u1"]
    assert by_tag["threshold_too_strict"]["case_ids"] == ["g1"]


def test_build_fix_plan_with_no_failures():
    diagnoses = F.classify_cases([obs("a", answer_status="answered"), obs("b", answer_status="answered")])
    plan = F.build_fix_plan(diagnoses)
    assert plan == {
        "schema_version": F.PLAN_SCHEMA_VERSION,
        "failed": 0,
        "untagged_failures": 0,
        "items": [],
    }


def test_tag_counts_include_zero_tags():
    assert F.tag_counts([]) == {t: 0 for t in TAGS}
    assert F.tag_counts(F.classify_cases([obs("m", retrieved_ids=("x1",), answer_status="abstained")])) == {
        "retrieval_miss": 1,
        "table_parse_broken": 0,
        "unsupported_trap": 0,
        "threshold_too_strict": 0,
    }


# ---------------------------------------------------------------- Before / After 영수증


def receipt_before() -> list[F.CaseObservation]:
    return [
        obs("c1", retrieved_ids=("x1", "x2"), top_k=2, answer_status="abstained"),  # retrieval_miss
        obs("c2", is_table=True, table_parse="damaged", answer_status="answered", passed=False),  # table
        obs("c3", answer_status="abstained", gate_score=0.4, gate_threshold=1.026),  # threshold
        obs("c4", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="answered"),  # trap
        obs("c5", answer_status="answered"),  # ok
        obs("c6", answer_status="answered"),  # ok
    ]


def receipt_after() -> list[F.CaseObservation]:
    return [
        obs("c1", retrieved_ids=("d1#c1", "x1"), top_k=2, answer_status="answered"),  # 개선
        obs("c2", is_table=True, table_parse="ok", answer_status="answered"),  # 개선
        obs("c3", answer_status="answered", gate_open=True, gate_score=2.0, gate_threshold=1.026),  # 개선
        obs("c4", answerable=False, gold_ids=(), retrieved_ids=(), answer_status="answered"),  # 여전히 함정
        obs("c5", retrieved_ids=("x1", "x2"), top_k=2, answer_status="abstained"),  # 회귀(retrieval_miss)
        obs("c6", answer_status="answered"),  # 그대로 통과
    ]


def test_compare_runs_receipt():
    receipt = F.compare_runs(F.RunSnapshot("ev-before", receipt_before()), F.RunSnapshot("ev-after", receipt_after()))
    assert receipt["schema_version"] == F.RECEIPT_SCHEMA_VERSION
    assert receipt["same_question_set"] is True
    assert receipt["total"] == 6
    assert receipt["before_run"] == "ev-before" and receipt["after_run"] == "ev-after"
    assert receipt["improved"] == 3
    assert receipt["regressed"] == 1
    assert receipt["unchanged"] == 2
    assert receipt["net_delta"] == 2
    assert receipt["improved_case_ids"] == ["c1", "c2", "c3"]
    assert receipt["regressed_case_ids"] == ["c5"]
    assert receipt["before"] == {"run_id": "ev-before", "passed": 2, "failed": 4}
    assert receipt["after"] == {"run_id": "ev-after", "passed": 4, "failed": 2}
    # net_delta는 실제 실패 수 변화와 같아야 한다(가짜 수치 금지).
    assert receipt["net_delta"] == receipt["before"]["failed"] - receipt["after"]["failed"]

    miss = receipt["tags"]["retrieval_miss"]
    assert miss["label"] == "검색 누락"
    assert (miss["before"], miss["after"], miss["delta"]) == (1, 1, 0)
    assert (miss["resolved"], miss["stayed"], miss["moved_out"], miss["moved_in"], miss["new"]) == (1, 0, 0, 0, 1)

    table = receipt["tags"]["table_parse_broken"]
    assert (table["before"], table["after"], table["delta"]) == (1, 0, -1)
    assert (table["resolved"], table["stayed"], table["moved_out"], table["moved_in"], table["new"]) == (
        1,
        0,
        0,
        0,
        0,
    )
    trap = receipt["tags"]["unsupported_trap"]
    assert (trap["before"], trap["after"], trap["delta"]) == (1, 1, 0)
    assert (trap["resolved"], trap["stayed"]) == (0, 1)
    threshold = receipt["tags"]["threshold_too_strict"]
    assert (threshold["before"], threshold["after"], threshold["delta"]) == (1, 0, -1)
    assert threshold["resolved"] == 1
    assert receipt["untagged_failures"] == {"before": 0, "after": 0, "delta": 0}
    # 태그별 건수 합 = 전체 실패 수
    assert sum(t["before"] for t in receipt["tags"].values()) + receipt["untagged_failures"]["before"] == 4
    assert sum(t["after"] for t in receipt["tags"].values()) + receipt["untagged_failures"]["after"] == 2


def test_compare_runs_untagged_and_tag_moves():
    before = [
        obs("b1", answer_status="error"),  # 태그 밖 실패
        obs("b2", answer_status="abstained", gate_score=0.4, gate_threshold=1.026),  # 문턱 과민
        obs("b3", answer_status="answered"),  # 통과
    ]
    after = [
        obs("b1", answer_status="answered"),  # 개선(태그 밖 실패 → 통과)
        obs(
            "b2", retrieved_ids=("x1", "x2"), top_k=2, answer_status="abstained", gate_open=False
        ),  # 검색 누락으로 이동
        obs("b3", answer_status="answered", passed=False),  # 회귀(태그 밖 오답)
    ]
    receipt = F.compare_runs(F.RunSnapshot("a", before), F.RunSnapshot("b", after))
    assert receipt["improved"] == 1 and receipt["improved_case_ids"] == ["b1"]
    assert receipt["regressed"] == 1 and receipt["regressed_case_ids"] == ["b3"]
    assert receipt["unchanged"] == 1
    assert receipt["net_delta"] == 0 == receipt["before"]["failed"] - receipt["after"]["failed"]
    assert receipt["untagged_failures"] == {"before": 1, "after": 1, "delta": 0}
    threshold = receipt["tags"]["threshold_too_strict"]
    assert (threshold["before"], threshold["after"], threshold["delta"]) == (1, 0, -1)
    assert (threshold["resolved"], threshold["stayed"], threshold["moved_out"]) == (0, 0, 1)
    miss = receipt["tags"]["retrieval_miss"]
    assert (miss["before"], miss["after"], miss["delta"]) == (0, 1, 1)
    assert (miss["moved_in"], miss["new"]) == (1, 0)
    # before = resolved + stayed + moved_out, after = stayed + moved_in + new
    for tag in TAGS:
        t = receipt["tags"][tag]
        assert t["before"] == t["resolved"] + t["stayed"] + t["moved_out"]
        assert t["after"] == t["stayed"] + t["moved_in"] + t["new"]


def test_compare_runs_rejects_different_question_sets_and_duplicates():
    one = [obs("c1", answer_status="answered")]
    two = [obs("c1", answer_status="answered"), obs("c2", answer_status="answered")]
    with pytest.raises(ValueError, match="같은 질문셋"):
        F.compare_runs(F.RunSnapshot("a", one), F.RunSnapshot("b", two))
    with pytest.raises(ValueError, match="두 번"):
        F.compare_runs(F.RunSnapshot("a", two + [obs("c2")]), F.RunSnapshot("b", two))

    empty = F.compare_runs(F.RunSnapshot("a", []), F.RunSnapshot("b", []))
    assert empty["total"] == 0 and empty["improved"] == 0 and empty["regressed"] == 0
    assert empty["unchanged"] == 0 and empty["net_delta"] == 0
    assert empty["tags"] == {
        t: {
            "label": F.TAG_LABEL[t],
            "before": 0,
            "after": 0,
            "delta": 0,
            "resolved": 0,
            "stayed": 0,
            "moved_out": 0,
            "moved_in": 0,
            "new": 0,
        }
        for t in TAGS
    }


def test_compare_runs_order_independent_by_case_id():
    before = receipt_before()
    after = list(reversed(receipt_after()))
    receipt = F.compare_runs(F.RunSnapshot("a", before), F.RunSnapshot("b", after))
    assert receipt["improved"] == 3 and receipt["regressed"] == 1 and receipt["unchanged"] == 2
    assert receipt["improved_case_ids"] == ["c1", "c2", "c3"]


# ---------------------------------------------------------------- 순수 함수·계약 직렬화


def test_outputs_are_deterministic_and_json_serializable():
    cases = sample_failure_cases()
    first = F.diagnose_run("ev", cases)
    second = F.diagnose_run("ev", cases)
    assert first == second
    assert F.classify_case(cases[1]) == F.classify_case(cases[1])
    json.dumps(first, ensure_ascii=False)
    json.dumps(F.preset_for("retrieval_miss"), ensure_ascii=False)
    receipt = F.compare_runs(F.RunSnapshot("a", receipt_before()), F.RunSnapshot("b", receipt_after()))
    json.dumps(receipt, ensure_ascii=False)
    # 입력 튜플은 바뀌지 않는다.
    assert cases[1].retrieved_ids == ("x1", "x2")


def test_module_imports_only_stdlib_and_reader_gate():
    """외부 호출 0: 모델·HTTP·DB 라이브러리를 import하지 않는다(순수 함수 모듈)."""
    source = Path(F.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    allowed = {"__future__", "math", "collections", "dataclasses", "typing", "reader_gate"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
            else:  # from . import reader_gate
                imported.update(alias.name for alias in node.names)
    assert imported <= allowed, imported - allowed


def test_runtime_boundary_is_kept():
    """runtime 경계(ADR 0011): Studio 전용 모듈을 import하지 않는다."""
    source = Path(F.__file__).read_text(encoding="utf-8")
    for forbidden in ("fastapi", "sqlalchemy", "alembic", "psycopg", "httpx"):
        assert forbidden not in source


def test_case_observation_accepts_plain_lists_and_sequences():
    cases: Sequence[F.CaseObservation] = [
        obs("a", gold_ids=["d1#c1"], retrieved_ids=["d1#c1"], answer_status="answered")
    ]
    assert F.classify_cases(cases)[0].failed is False
