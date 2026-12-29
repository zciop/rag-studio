"""v2 사전등록 초안의 자료 목록: 실제 자료와 맞고, 소유자 확정 없이는 등록됨이 될 수 없다."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import studio_vl_manifest as m  # pyright: ignore[reportMissingImports]


@pytest.fixture
def manifest() -> dict[str, Any]:
    return copy.deepcopy(m.load())


def test_the_committed_list_matches_the_material_and_is_a_draft(manifest) -> None:
    assert m.problems(manifest) == []
    assert manifest["status"] == "DRAFT" and manifest["owner_confirmation"] is None
    assert {k: v for k, v in m.build().items() if k != "rehearsal"} == {
        k: v for k, v in manifest.items() if k != "rehearsal"
    }


def test_synthetic_pages_are_never_counted_as_public(manifest) -> None:
    have = manifest["secured"]
    assert have["main_result"]["pages"] == 0
    made = have["synthetic_rehearsal_only"]
    assert (made["pages"], made["normal"], made["damaged"], made["scanned"]) == (80, 50, 10, 20)
    assert manifest["shortfall"]["pages_80"] == {"pages": 80, "normal": 50, "damaged": 10, "scanned": 20}
    assert manifest["shortfall"]["draft_100"]["pages"] == 100
    for d in manifest["documents"]:
        assert d["sha256"] and d["pages"] and d["license"] and d["source"] and d["excluded_because"]
        assert d["held"] is not d["source"].startswith("https://")  # 파일이 없는 문서를 있다고 적지 않는다
    scan = next(d for d in manifest["documents"] if d["id"] == "scan-tables-v1")
    scan |= {"counts_in_main_result": True, "excluded_because": []}
    assert any("본 결과에 넣을 수 없는" in x for x in m.problems(manifest, regenerate=False))


@pytest.mark.parametrize(
    "confirmation",
    [
        None,
        {"confirmed_on": "2027-01-05", "reference": "PR", "content_sha256": "0" * 64, "proposal": "pages_80"},
        "current",
    ],
)
def test_registered_is_refused_without_owner_and_material(manifest, confirmation) -> None:
    if confirmation == "current":  # 확정 기록이 맞아도 자료가 모자라면 등록할 수 없다
        confirmation = {
            "confirmed_on": "2027-01-05",
            "reference": "PR",
            "content_sha256": m.digest(manifest),
            "proposal": "pages_80",
        }
    manifest |= {"status": "REGISTERED", "owner_confirmation": confirmation}
    assert "MATERIAL_SHORT" in m.registration_blockers(manifest)
    assert any("등록됨으로 바꿀 수 없어요" in x for x in m.problems(manifest, regenerate=False))


def test_a_confirmation_does_not_survive_a_change(manifest) -> None:
    said = {"confirmed_on": "2027-01-05", "reference": "PR", "content_sha256": m.digest(manifest)}
    manifest["owner_confirmation"] = said
    assert "OWNER_CONFIRMATION_STALE" not in m.registration_blockers(manifest)
    manifest["budget"]["hard_cap_usd"] = 50
    assert "OWNER_CONFIRMATION_STALE" in m.registration_blockers(manifest)


@pytest.mark.parametrize("key", ["arms", "contrasts", "measures", "denominators", "targets", "proposals"])
def test_fixed_rules_cannot_drift(manifest, key: str) -> None:
    manifest[key] = {} if isinstance(manifest[key], dict) else []
    assert any(x.endswith(key) for x in m.problems(manifest, regenerate=False))


def test_changed_material_and_first_round_are_noticed(manifest) -> None:
    manifest["rehearsal"]["documents"][0]["content_sha256"] = "0" * 64
    manifest["previous_round"]["sha256"] = "0" * 64
    found = m.problems(manifest)
    assert any("1차 사전등록" in x for x in found) and any("다시 만든 결과" in x for x in found)
    manifest["secured"]["main_result"]["pages"] = 80
    assert any("확보량" in x for x in m.problems(manifest, regenerate=False))


def test_the_rehearsal_seed_shares_no_document_with_earlier_splits() -> None:
    kinds = {"text": 1, "scan": 1}
    ours = {m.content_sha(d["data"]) for d in m.rehearsal_book(kinds)}
    theirs = {m.content_sha(d["data"]) for n in ("dev", "val", "sealed") for d in m.docs.split(n, 1)}
    assert len(ours) == 2 and not ours & theirs
