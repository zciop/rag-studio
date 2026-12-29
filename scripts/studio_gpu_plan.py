"""GPU 실행 계획을 검사하고, 정한 시간·비용·유휴 한도에서 스스로 멈추게 한다. 클라우드 자원을 만들지 않는다.

- plan : 재현 명령과 종료 조건, 최대 비용을 보여 준다. 비용을 확인할 수 없으면 종료 코드 3
- watch: 이미 빌린 컴퓨터 안에서 명령을 돌리고 한도에 닿으면 끝낸다. 프로세스만 끝내며 자원은 사람이 지운다

단가는 저장소 안의 문서에 금액과 확인 날짜가 적혀 있을 때만 쓴다. 없으면 UNKNOWN이고 예산 검사를 통과하지 못한다.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "benchmarks" / "gpu-run-plan.draft.json"
MAX_PRICE_AGE_DAYS = 30
EXIT_BLOCKED, EXIT_LIMIT = 3, 4


def _positive(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def price_problem(price: dict[str, Any], today: date) -> str | None:
    """단가를 쓸 수 없는 이유. 출처 문서에 그 금액과 날짜가 실제로 적혀 있는지까지 본다."""
    if not _positive(price.get("usd_per_hour")):
        return "PRICE_UNKNOWN"
    try:
        checked = date.fromisoformat(price.get("checked_on") or "")
        path = (ROOT / str(price.get("source") or "")).resolve()
        text = path.read_text(encoding="utf-8") if path.is_relative_to(ROOT) else ""
    except (OSError, ValueError):
        return "PRICE_SOURCE_MISSING"
    amount = re.escape(f"{price['usd_per_hour']:g}")
    if checked.isoformat() not in text or not re.search(rf"\$\s?{amount}0*(?![\d.])", text):
        return "PRICE_NOT_IN_SOURCE"
    if not 0 <= (today - checked).days <= MAX_PRICE_AGE_DAYS:
        return "PRICE_STALE"
    return None


def assess(plan: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """시작해도 되는지와 최대 비용. 확인하지 못한 값은 추측하지 않고 null로 둔다."""
    stop, price, blockers = plan["stop"], plan["price"], []
    for key in ("max_minutes", "max_usd", "idle_minutes", "delete_margin_minutes"):
        if not _positive(stop.get(key)):
            blockers.append(f"STOP_CONDITION_MISSING:{key}")
    if not plan.get("commands"):
        blockers.append("COMMANDS_MISSING")
    problem = price_problem(price, today or date.today())
    cost = None
    if problem:
        blockers.append(problem)
    elif not blockers:
        # 정지한 뒤 사람이 자원을 지우기까지의 시간도 과금된다.
        minutes = stop["max_minutes"] + stop["delete_margin_minutes"]
        cost = math.ceil(minutes) / 60 * price["usd_per_hour"] + (price.get("fixed_usd") or 0)
        if cost > stop["max_usd"]:
            blockers.append("BUDGET_EXCEEDED")
    if plan.get("approved_by_owner") is not True:
        blockers.append("OWNER_APPROVAL_MISSING")
    return {
        "resources_created": 0,
        "price_usd_per_hour": "UNKNOWN" if problem else price["usd_per_hour"],
        "cost_usd_at_most": None if cost is None else round(cost, 4),
        "stop": stop,
        "commands": plan.get("commands") or [],
        "blockers": blockers,
        "ready": not blockers,
    }


def _end_tree(proc: subprocess.Popen[bytes]) -> None:
    """명령이 띄운 자식까지 끝낸다. 'uv run'만 죽고 모델 실행이 남으면 계속 과금된다."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        proc.wait()
        return
    os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=20)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def watch(command: Sequence[str], stop: dict[str, Any], usd_per_hour: float, *, poll: float = 1.0) -> tuple[int, str]:
    """명령의 출력이 끊기거나 시간·비용 한도에 닿으면 끝낸다. (종료 코드, 멈춘 이유)."""
    started = last = time.monotonic()
    proc = subprocess.Popen(list(command), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    assert proc.stdout

    def pump() -> None:
        nonlocal last
        for line in iter(proc.stdout.readline, b""):  # type: ignore[union-attr]
            last = time.monotonic()
            sys.stdout.buffer.write(line)
            sys.stdout.flush()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    reason = "finished"
    while proc.poll() is None:
        now = time.monotonic()
        spent = (now - started) / 3600 * usd_per_hour
        if now - started >= stop["max_minutes"] * 60:
            reason = "time_limit"
        elif spent >= stop["max_usd"]:
            reason = "cost_limit"
        elif now - last >= stop["idle_minutes"] * 60:
            reason = "idle"
        if reason != "finished":
            _end_tree(proc)
            break
        time.sleep(poll)
    reader.join(timeout=5)
    return (proc.returncode if reason == "finished" else EXIT_LIMIT), reason


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "watch"))
    ap.add_argument("--plan", type=Path, default=PLAN)
    ap.add_argument("run", nargs=argparse.REMAINDER, help="watch: -- 뒤에 돌릴 명령")
    a = ap.parse_args(argv)
    plan = json.loads(a.plan.read_text(encoding="utf-8"))
    result = assess(plan)
    if a.command == "plan":
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result["ready"] else EXIT_BLOCKED
    command = a.run[1:] if a.run[:1] == ["--"] else a.run
    if not result["ready"] or not command:
        print("시작하지 않았어요: " + (", ".join(result["blockers"]) or "COMMAND_MISSING"))
        return EXIT_BLOCKED
    code, reason = watch(command, plan["stop"], plan["price"]["usd_per_hour"])
    print(f"끝났어요({reason}). 과금은 자원을 지워야 멈춰요. 지금 결과를 옮기고 자원을 지우세요.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
