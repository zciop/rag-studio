"""GPU 실행 계획: 모르는 단가로는 시작하지 못하고, 시간·비용·유휴 한도에서 멈춘다."""

from __future__ import annotations

import copy
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import studio_gpu_plan as g  # pyright: ignore[reportMissingImports]

TODAY = date(2027, 1, 10)


@pytest.fixture
def plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """단가 출처까지 갖춘 시험용 계획. 저장소의 계획에는 단가가 없다."""
    monkeypatch.setattr(g, "ROOT", tmp_path)
    (tmp_path / "price.md").write_text("GPU price read on 2027-01-05: $1.50 per hour", encoding="utf-8")
    made = copy.deepcopy(json.loads(g.PLAN.read_text(encoding="utf-8")))
    made["approved_by_owner"] = True
    made["price"] = {"usd_per_hour": 1.5, "fixed_usd": 0, "source": "price.md", "checked_on": "2027-01-05"}
    return made


def test_the_committed_plan_is_blocked_because_the_price_is_unknown(capsys: pytest.CaptureFixture[str]) -> None:
    assert g.main(["plan"]) == g.EXIT_BLOCKED
    said = json.loads(capsys.readouterr().out)
    assert said["price_usd_per_hour"] == "UNKNOWN" and said["cost_usd_at_most"] is None
    assert said["blockers"] == ["PRICE_UNKNOWN", "OWNER_APPROVAL_MISSING"]
    assert said["resources_created"] == 0 and all(c["what"] for c in said["commands"])
    assert g.main(["watch", "--", sys.executable, "-c", "print(1)"]) == g.EXIT_BLOCKED


def test_a_sourced_price_gives_the_highest_cost_including_the_time_to_delete(plan) -> None:
    out = g.assess(plan, TODAY)
    assert out["ready"] and out["cost_usd_at_most"] == pytest.approx((120 + 15) / 60 * 1.5)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"usd_per_hour": None}, "PRICE_UNKNOWN"),
        ({"usd_per_hour": 0}, "PRICE_UNKNOWN"),
        ({"source": None}, "PRICE_NOT_IN_SOURCE"),
        ({"source": "none.md"}, "PRICE_SOURCE_MISSING"),
        ({"source": "../outside.md"}, "PRICE_NOT_IN_SOURCE"),
        ({"usd_per_hour": 1.2}, "PRICE_NOT_IN_SOURCE"),
        ({"checked_on": "2027-01-06"}, "PRICE_NOT_IN_SOURCE"),
        ({"checked_on": None}, "PRICE_SOURCE_MISSING"),
    ],
)
def test_a_price_without_a_source_and_date_is_unknown(plan, change: dict[str, Any], reason: str) -> None:
    if change.get("source", "x") is None:
        reason = "PRICE_SOURCE_MISSING"
    plan["price"] |= change
    out = g.assess(plan, TODAY)
    assert out["blockers"] == [reason] and out["price_usd_per_hour"] == "UNKNOWN" and out["cost_usd_at_most"] is None


def test_an_old_price_a_small_budget_and_missing_limits_block(plan) -> None:
    assert g.assess(plan, date(2027, 3, 1))["blockers"] == ["PRICE_STALE"]
    small = copy.deepcopy(plan)
    small["stop"]["max_usd"] = 3
    assert g.assess(small, TODAY)["blockers"] == ["BUDGET_EXCEEDED"]
    for key in ("max_minutes", "max_usd", "idle_minutes", "delete_margin_minutes"):
        broken = copy.deepcopy(plan)
        broken["stop"][key] = None
        assert g.assess(broken, TODAY)["blockers"] == [f"STOP_CONDITION_MISSING:{key}"]


BUSY = "import time\nwhile True: print('.', flush=True); time.sleep(0.05)"
SILENT = "import time; time.sleep(60)"


@pytest.mark.parametrize(
    ("code", "stop", "price", "reason"),
    [
        (BUSY, {"max_minutes": 1 / 60, "max_usd": 9, "idle_minutes": 9}, 1.0, "time_limit"),
        (BUSY, {"max_minutes": 9, "max_usd": 1.0, "idle_minutes": 9}, 3600.0, "cost_limit"),
        (SILENT, {"max_minutes": 9, "max_usd": 9, "idle_minutes": 1 / 60}, 1.0, "idle"),
    ],
)
def test_a_run_is_ended_at_each_limit(code: str, stop: dict[str, float], price: float, reason: str) -> None:
    assert g.watch([sys.executable, "-c", code], stop, price, poll=0.05) == (g.EXIT_LIMIT, reason)


def test_children_of_the_command_are_ended_too(tmp_path: Path) -> None:
    """'uv run'처럼 자식을 띄우는 명령. 자식이 남으면 표시 파일이 계속 바뀐다."""
    mark = tmp_path / "mark"
    child = f"import time\nwhile True: open({str(mark)!r}, 'a').write('x'); time.sleep(0.05)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    stop = {"max_minutes": 2 / 60, "max_usd": 9, "idle_minutes": 9}
    assert g.watch([sys.executable, "-c", parent], stop, 1.0, poll=0.05)[1] == "time_limit"
    import time

    time.sleep(0.3)
    size = mark.stat().st_size
    time.sleep(0.5)
    assert size > 0 and mark.stat().st_size == size


def test_a_finished_run_keeps_its_own_exit_code() -> None:
    stop = {"max_minutes": 1, "max_usd": 9, "idle_minutes": 1}
    assert g.watch([sys.executable, "-c", "raise SystemExit(7)"], stop, 1.0, poll=0.05) == (7, "finished")
