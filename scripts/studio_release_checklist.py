"""출시 전 회귀를 항목마다 통과·실패·미실행으로 나눠 확인한다. 유료 API와 외부 모델을 부르지 않는다.

실행하지 않은 항목은 통과로 세지 않고, 이유와 다시 실행할 명령을 남긴다. 묶음(backend, frontend, e2e, static)을
이 도구로 직접 돌리거나, 앞서 돌린 결과 폴더를 읽는다. 결과가 지금 코드의 것이 아니면 미실행으로 본다.

사용: uv run python scripts/studio_release_regression.py --checklist --out <폴더> --run static backend frontend e2e
      uv run python scripts/studio_release_regression.py --checklist --out <폴더>          # 있는 결과만 읽는다
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import studio_readme_check as readme

ROOT = Path(__file__).resolve().parents[1]
APP = "frontend/src/App.tsx"
ROUTES = "rag-v5/routes.md"
SUITES = ("static", "backend", "frontend", "e2e")
RUN = "uv run python scripts/studio_release_regression.py --checklist --out {out} --run "
LABEL = {"passed": "통과", "failed": "실패", "not_run": "미실행"}

STATIC: dict[str, tuple[str, list[str], str]] = {
    "ruff": ("백엔드 정적 검사", ["uv", "run", "--no-sync", "ruff", "check", "."], "."),
    "ruff-format": ("백엔드 서식", ["uv", "run", "--no-sync", "ruff", "format", "--check", "."], "."),
    "pyright": ("백엔드 타입 검사", ["uv", "run", "--no-sync", "pyright"], "."),
    "secrets": ("저장소 비밀 검사", ["uv", "run", "--no-sync", "python", "scripts/check_secrets.py"], "."),
    "lint": ("화면 정적 검사와 디자인 토큰", ["pnpm", "lint"], "frontend"),
    "typecheck": ("화면 타입 검사", ["pnpm", "typecheck"], "frontend"),
    "build": ("화면 빌드", ["pnpm", "build"], "frontend"),
}
# 항목마다 실제로 그것을 확인하는 시험. 이름이 바뀌면 tests/backend/unit/test_release_checklist.py가 실패한다.
ITEMS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "routes-both-languages",
        "모든 경로를 한국어와 영어로 바로 열고 360·768·1440폭과 접근성을 확인",
        (
            "step115-language-switch.spec.ts::모든 경로: 전환 즉시 새로 연 영어 화면과 같아지고, "
            "두 언어 모두 세 폭에서 넘치거나 잘리지 않는다",
        ),
    ),
    (
        "upload-partial-failure",
        "여러 파일 가운데 일부만 실패해도 나머지를 처리하고 실패를 알림",
        (
            "test_sources_jobs.py::test_scan_and_corrupt_give_status_and_partial_job",
            "step03.spec.ts::P18·P18-E: 실행 이력과 부분 성공 상세, 새 실행으로 다시",
        ),
    ),
    (
        "interrupt-resume",
        "중단한 작업을 끝낸 부분은 두고 이어서 실행",
        (
            "test_sources_jobs.py::test_force_kill_marks_interrupted_on_restart",
            "test_optimize.py::test_interrupted_optimization_resumes_with_same_result",
            "test_research.py::test_interrupted_step_resumes_without_repeating_finished_steps",
            "step114-workspace.spec.ts::목적을 묻고, 새로고침·멈춤·재개 뒤에도 이어지며, 모르는 것은 모름으로 둔다",
        ),
    ),
    (
        "empty-sources",
        "빈 파일과 자료가 없는 프로젝트를 이유와 함께 거절",
        (
            "test_sources_jobs.py::test_rejections_and_path_names",
            "test_auto_design.py::test_nothing_readable_is_refused_with_a_reason",
        ),
    ),
    (
        "language-switch",
        "답변과 작업 도중 언어를 바꿔도 입력과 실행이 그대로",
        (
            "step115-language-switch.spec.ts::답변을 기다리는 중에 전환해도 질문·실행 ID가 그대로이고 "
            "모델을 다시 부르지 않는다",
            "step115-language-switch.spec.ts::작업이 도는 중에 전환해도 작업 하나가 같은 ID로 끝난다",
            "step115-language-switch.spec.ts::쓰던 입력·펼침·초점·스크롤이 전환 뒤에도 그대로다",
        ),
    ),
    (
        "translations",
        "번역 누락, 값 자리, 서버 오류의 영어",
        (
            "tx.test.ts::화면의 모든 tx 문구에 영어가 있고 값 자리도 같다",
            "tx.test.ts::번역 함수 밖에 한국어 문구를 바로 적지 않는다",
            "test_english_errors.py::test_every_backend_error_has_its_own_english",
        ),
    ),
    (
        "unconfirmed-cells",
        "확인하지 못한 표의 칸을 답에 쓰지 않고 보류",
        (
            "test_evidence_receipt.py::test_answer_evidence_collect_hides_review_cells_from_answer_evidence",
            "step110-held-cells.spec.ts::확인하지 못한 칸은 보류하고 원본 위치로 연결한다",
        ),
    ),
    (
        "budget-stop",
        "예산을 넘거나 비용을 모르면 유료 호출을 멈춤(모의 제공자)",
        (
            "test_budget_reservations.py::test_two_projects_cannot_reserve_same_app_budget",
            "test_budget_reservations.py::test_unknown_usage_holds_reservation_and_blocks_new_paid_call",
            "test_research.py::test_external_contract_reserves_settles_and_stops_at_budget",
        ),
    ),
    (
        "no-external-requests",
        "허락하지 않으면 자료를 밖으로 보내지 않음",
        (
            "test_region_recovery.py::test_external_reader_is_blocked_without_settings_and_sends_nothing",
            "test_nemotron_vl_adapter.py::test_gates_block_before_any_network_call",
            "test_research.py::test_external_planner_is_blocked_by_default",
        ),
    ),
    (
        "independent-export",
        "새 폴더와 새 가상환경에서 패키지가 Studio와 같은 결과를 냄",
        (
            "test_exports.py::test_independent_run_in_new_folder_and_new_venv",
            "test_export_release.py::test_sample_run_comes_from_the_new_environment",
            "test_export_standalone.py::test_every_entrance_gives_the_same_ranks_places_and_answers",
        ),
    ),
    (
        "export-private",
        "패키지에 비밀값·개인 경로·내부 기록·원문이 섞이지 않음",
        (
            "test_export_release.py::test_a_key_written_in_a_source_never_leaves_in_a_package",
            "test_export_release.py::test_personal_paths_are_caught",
            "test_export_release.py::test_package_holds_no_keys_env_database_paths_or_internal_records",
        ),
    ),
    (
        "adoption-gate",
        "나빠진 구성을 모든 경로에서 적용하지 않음",
        ("test_adoption.py::test_worse_candidate_is_blocked_on_every_path",),
    ),
)
# 이 도구가 대신할 수 없는 것. 통과로 세지 않는다.
MANUAL = (
    ("clean-install", "빈 폴더에 설치본을 설치하고 두 자료로 평가·내보내기", "시간이 걸려 따로 실행한다", "smoke"),
    ("paid-model", "유료 모델의 실제 답", "비용이 들고 소유자 승인이 필요하다", "승인 뒤 docs/P2_02_REAL_CALL_PREP.md"),
    ("gpu", "GPU에서의 속도와 메모리", "이 도구는 CPU만 쓴다", "GPU가 있는 PC에서 studio_benchmark.py"),
    ("people", "실제 사용자의 과업 완주와 만족도", "사람이 해야 한다", "docs/LOCAL_PILOT_FEEDBACK.md"),
    ("devices", "실제 휴대폰·화면 낭독기·깨끗한 실제 PC", "기기가 필요하다", "docs/RELEASE_GATE.md의 소유자 확인"),
)
SMOKE = "uv run python scripts/build_local_release.py --out dist/local-release && uv run python scripts/release_smoke.py --bundle dist/local-release --report dist/release-smoke.json"  # noqa: E501
_ISO, _BENCH, _GATE = (
    "rag-v5/results/p4-rule-isolation.json",
    "docs/en/P2_01_BENCHMARK.md",
    "docs/en/P2_01B_READER_GATE.md",
)
# 공개해 둔 품질 목표와 저장된 측정값. 기능 회귀와 섞지 않는다.
GOALS: tuple[tuple[str, str, str, bool, dict[str, Any]], ...] = (
    ("facts-en", "영어 핵심 사실 90% 이상", "92.7%", True, {"file": _BENCH, "text": "278/300 (92.7%) | PASS |"}),
    (
        "facts-ko",
        "한국어 핵심 사실 90% 이상",
        "93.3%",
        True,
        {"file": _GATE, "text": "| Correct facts ≥ 90% | 93.3%, **met**"},
    ),
    (
        "unsupported-en",
        "영어 근거 없는 답 2% 이하(Reader Gate 켬)",
        "5.5%",
        False,
        {"file": _BENCH, "text": "11/200 (5.5%) | **FAIL** |"},
    ),
    (
        "unsupported-default",
        "근거 없는 답 2% 이하(기본 설정, 문서 하나)",
        "46.5%",
        False,
        {"file": _ISO, "path": "independent/single/summary/rules_9/unsupported_rate", "value": 0.465},
    ),
    ("tables", "표 질문 90% 이상", "43.0%", False, {"file": _BENCH, "text": "86/200 (43.0%) | **FAIL** |"}),
    ("improve", "자동 개선 10개 중 7개 이상", "7/10", True, {"file": _BENCH, "text": "| 6/10 | 7/10 | 7/10 | PASS |"}),
)


@dataclass
class Row:
    id: str
    label: str
    status: str  # passed | failed | not_run
    detail: str = ""
    resume: str = ""


def app_routes(source: str) -> set[str]:
    return set(re.findall(r'\bpath: "([^"]+)"', source))


def listed_routes(source: str) -> set[str]:
    cells = re.findall(r"^\|\s*`?([^|`\s]+)`?\s*\|", source, re.M)
    return {c for c in cells if c == "*" or c.startswith("/")}


def route_rows(app: Path, routes: Path) -> list[Row]:
    label = "앱의 경로와 경로 회귀 목록이 같음"
    if not routes.is_file():
        why = f"경로 회귀 목록을 찾지 못함: {routes}"
        return [Row("routes-list", label, "not_run", why, "목록이 있는 PC에서 --routes <routes.md 경로>를 붙인다")]
    have, listed = app_routes(app.read_text(encoding="utf-8")), listed_routes(routes.read_text(encoding="utf-8"))
    missing = [f"목록에 없음: {r}" for r in sorted(have - listed)] + [f"앱에 없음: {r}" for r in sorted(listed - have)]
    if not have or not listed:
        missing.append("경로를 하나도 읽지 못했다")
    return [Row("routes-list", label, "failed" if missing else "passed", " / ".join(missing) or f"경로 {len(have)}개")]


def _merge(into: dict[str, str], key: str, status: str) -> None:
    """매개변수 시험은 하나로 모은다. 하나라도 실패하면 실패, 모두 건너뛰었을 때만 건너뜀이다."""
    rank = {"failed": 2, "passed": 1, "skipped": 0}
    if rank[status] >= rank.get(into.get(key, "skipped"), 0):
        into[key] = status


def read_junit(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        tags = {child.tag for child in case}
        status = "failed" if tags & {"failure", "error"} else "skipped" if "skipped" in tags else "passed"
        module = case.get("classname", "").split(".")[-1]
        _merge(out, f"{module}.py::{case.get('name', '').split('[')[0]}", status)
    return out


def read_vitest(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for file in json.loads(path.read_text(encoding="utf-8"))["testResults"]:
        name = file["name"].replace("\\", "/").rsplit("/", 1)[-1]
        for t in file["assertionResults"]:
            status = {"passed": "passed", "failed": "failed"}.get(t["status"], "skipped")
            _merge(out, f"{name}::{t['title']}", status)
        if file.get("status") == "failed" and not file["assertionResults"]:
            _merge(out, f"{name}::(파일을 열지 못함)", "failed")
    return out


def read_playwright(path: Path) -> tuple[dict[str, str], list[str]]:
    """(시험별 상태, 시험이 '검사 못 함'으로 남긴 경로들)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    skipped: list[str] = []

    def walk(suite: dict[str, Any]) -> None:
        for spec in suite.get("specs", []):
            name = spec["file"].replace("\\", "/").rsplit("/", 1)[-1]
            states = {t["status"] for t in spec["tests"]}
            # 다시 해서 통과한 것(flaky)도 실패로 본다
            status = "skipped" if states <= {"skipped"} else "passed" if states <= {"expected", "skipped"} else "failed"
            _merge(out, f"{name}::{spec['title']}", status)
            for t in spec["tests"]:
                skipped.extend(a.get("description", "") for a in t.get("annotations", []) if a["type"] == "검사 못 함")
        for child in suite.get("suites", []):
            walk(child)

    for suite in data["suites"]:
        walk(suite)
    if data.get("errors"):
        out["playwright::(실행 오류)"] = "failed"
    return out, list(dict.fromkeys(skipped))


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace")


def code_state() -> str:
    """지금 코드의 지문: 커밋과, 커밋하지 않은 변경. 결과가 이 코드의 것인지 가린다."""
    digest = hashlib.sha256(_git("diff", "HEAD", "--", ".", ":!docs/screenshots").encode())
    for name in _git("ls-files", "--others", "--exclude-standard").splitlines():
        if name.startswith(("docs/screenshots/", "frontend/e2e-results/")):
            continue
        path = ROOT / name
        if path.is_file():
            digest.update(name.encode() + path.read_bytes())
    return f"{_git('rev-parse', 'HEAD').strip()}+{digest.hexdigest()[:12]}"


def _exe(command: list[str]) -> list[str]:
    return [shutil.which(command[0]) or command[0], *command[1:]]


def run_static(out: Path) -> None:
    results = {}
    for key, (_label, command, folder) in STATIC.items():
        done = subprocess.run(_exe(command), cwd=ROOT / folder, capture_output=True, text=True, encoding="utf-8")
        results[key] = done.returncode
        (out / f"static-{key}.log").write_text(done.stdout + done.stderr, encoding="utf-8")
    (out / "static.json").write_text(json.dumps(results), encoding="utf-8")


def run_backend(out: Path, workers: int = 5) -> None:
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests" / "backend").rglob("test_*.py"))
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": "scripts", "OMP_NUM_THREADS": "2"}
    running = []
    for i in range(workers):
        command = [sys.executable, "-m", "pytest", "-q", f"--junitxml={out / f'backend-{i}.xml'}"]
        command += [f"--basetemp={out / f'tmp-{i}'}", *files[i::workers]]
        log = (out / f"backend-{i}.log").open("w", encoding="utf-8")
        running.append((subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=log), log))
    codes = []
    for process, log in running:
        codes.append(process.wait())
        log.close()
    (out / "backend.json").write_text(json.dumps(codes), encoding="utf-8")


def run_frontend(out: Path) -> None:
    command = ["pnpm", "exec", "vitest", "run", "--reporter=json", f"--outputFile={out / 'frontend.json'}"]
    subprocess.run(_exe(command), cwd=ROOT / "frontend", check=False)


def run_e2e(out: Path) -> None:
    env = {**os.environ, "PLAYWRIGHT_JSON_OUTPUT_FILE": str(out / "e2e.json")}
    command = ["pnpm", "exec", "playwright", "test", "--reporter=list,json"]
    subprocess.run(_exe(command), cwd=ROOT / "frontend", env=env, check=False)


RUNNERS: dict[str, Callable[[Path], None]] = {
    "static": run_static,
    "backend": run_backend,
    "frontend": run_frontend,
    "e2e": run_e2e,
}


def run_suite(name: str, out: Path) -> None:
    for old in out.glob(f"{name}*"):
        if old.is_file():
            old.unlink()
    before = code_state()
    RUNNERS[name](out)
    states = _states(out)
    # 도는 동안 코드가 바뀌었으면 어느 코드의 결과인지 알 수 없다
    states[name] = before if code_state() == before else "도는 동안 코드가 바뀜"
    (out / "states.json").write_text(json.dumps(states, indent=1), encoding="utf-8")


def _states(out: Path) -> dict[str, str]:
    path = out / "states.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def suite_of(test: str) -> str:
    return "backend" if ".py::" in test else "e2e" if ".spec.ts::" in test else "frontend"


def item_row(key: str, label: str, tests: tuple[str, ...], found: dict[str, dict[str, str]], resume: str) -> Row:
    """시험이 하나라도 실패하거나 결과에 없으면 실패, 하나라도 돌지 않았으면 미실행이다."""
    absent = sorted({suite_of(t) for t in tests} - found.keys())
    states = {t: found[suite_of(t)].get(t, "missing") for t in tests if suite_of(t) in found}
    bad = [t for t, s in states.items() if s in ("failed", "missing")]
    if bad:
        return Row(key, label, "failed", "실패했거나 결과에 없는 시험: " + ", ".join(bad))
    skipped = [t for t, s in states.items() if s == "skipped"]
    if absent or skipped:
        why = [f"{', '.join(absent)} 묶음의 결과가 없음"] if absent else []
        why += ["건너뛴 시험: " + ", ".join(skipped)] if skipped else []
        need = sorted({*absent, *(suite_of(t) for t in skipped)})
        return Row(key, label, "not_run", " / ".join(why), resume + " ".join(need))
    return Row(key, label, "passed", f"시험 {len(tests)}개")


def collect(out: Path, routes: Path, now: str | None = None) -> dict[str, Any]:
    """폴더의 결과와 정적 점검을 모아 항목별 표를 만든다."""
    now = now or code_state()
    resume = RUN.format(out=out.as_posix())
    rows = route_rows(ROOT / APP, routes)
    claims = [r for r in readme.check() if r["status"] == "failed"]
    detail = " / ".join(f"{r['id']}: {r['detail']}" for r in claims)
    label = "README 두 언어와 영어 데모의 수치가 증거 파일과 같음"
    rows.append(Row("readme-numbers", label, "failed" if claims else "passed", detail))

    states = _states(out)
    found: dict[str, dict[str, str]] = {}
    unchecked: list[str] = []
    for suite in SUITES:
        label = f"{suite} 묶음 전체"
        files = sorted(out.glob("backend-*.xml")) if suite == "backend" else [out / f"{suite}.json"]
        files = [f for f in files if f.is_file()]
        if not files or states.get(suite) != now:
            why = "결과가 없음" if not files else "지금 코드의 결과가 아님"
            rows.append(Row(f"suite-{suite}", label, "not_run", why, resume + suite))
            continue
        if suite == "static":
            codes = json.loads(files[0].read_text(encoding="utf-8"))
            for key, (name, command, _folder) in STATIC.items():
                code = codes.get(key)
                state = "not_run" if code is None else "passed" if code == 0 else "failed"
                rows.append(Row(f"static-{key}", name, state, f"{' '.join(command)} → {code}", resume + "static"))
            continue
        cases: dict[str, str] = {}
        try:
            for f in files:
                if suite == "backend":
                    for key, state in read_junit(f).items():
                        _merge(cases, key, state)
                elif suite == "frontend":
                    cases |= read_vitest(f)
                else:
                    cases, unchecked = read_playwright(f)
        except (ET.ParseError, ValueError, KeyError) as e:
            rows.append(Row(f"suite-{suite}", label, "failed", f"결과를 읽지 못함: {type(e).__name__}"))
            continue
        exits = out / "backend.json"
        if suite == "backend" and (not exits.is_file() or any(json.loads(exits.read_text(encoding="utf-8")))):
            cases.setdefault("pytest::(실행 오류나 실패로 끝남)", "failed")
        found[suite] = cases
        count = {s: sum(v == s for v in cases.values()) for s in ("passed", "failed", "skipped")}
        text = f"시험 이름 기준 통과 {count['passed']}, 실패 {count['failed']}, 건너뜀 {count['skipped']}"
        broken = [k for k, v in cases.items() if v == "failed"][:10]
        state = "failed" if broken or not count["passed"] else "passed"
        rows.append(Row(f"suite-{suite}", label, state, text + (": " + ", ".join(broken) if broken else "")))
    rows += [item_row(key, label, tests, found, resume) for key, label, tests in ITEMS]
    for path in unchecked:
        why = "시험 자료에 이 화면이 보여 줄 실행이 없어 언어·폭 검사를 하지 못함"
        rows.append(
            Row(f"route {path}", f"{path} 화면의 언어와 폭", "not_run", why, "시험 자료를 더한 뒤 e2e를 다시 실행")
        )
    for key, label, why, how in MANUAL:
        rows.append(Row(key, label, "not_run", why, SMOKE if how == "smoke" else how))

    goals = []
    for key, label, value, met, evidence in GOALS:
        wrong = readme.evidence_errors(ROOT, [evidence])
        state = "근거 없음" if wrong else "달성" if met else "미달"
        goals.append(
            {"id": key, "label": label, "value": "—" if wrong else value, "status": state, "evidence": evidence}
        )
    count = {s: sum(r.status == s for r in rows) for s in LABEL}
    verdict = "실패" if count["failed"] else "전체 통과 아님(미실행 있음)" if count["not_run"] else "전체 통과"
    return {
        "code": now,
        "verdict": verdict,
        "counts": count,
        "items": [asdict(r) for r in rows],
        "quality_goals": goals,
        "external_calls": 0,
        "note": "품질 목표는 저장된 측정값이고 이번에 다시 재지 않았다. 기능 회귀의 통과와 별개다.",
    }


def print_report(report: dict[str, Any]) -> None:
    print(f"코드 {report['code']}")
    for r in report["items"]:
        print(f"[{LABEL[r['status']]}] {r['label']}" + (f" — {r['detail']}" if r["detail"] else ""))
        if r["status"] == "not_run":
            print(f"        다시 실행: {r['resume']}")
    print("품질 목표(저장된 측정값)")
    for g in report["quality_goals"]:
        print(f"[{g['status']}] {g['label']}: {g['value']}")
    c = report["counts"]
    print(f"{report['verdict']}: 통과 {c['passed']}, 실패 {c['failed']}, 미실행 {c['not_run']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="출시 전 회귀를 항목마다 통과·실패·미실행으로 확인한다")
    parser.add_argument(
        "--out", type=Path, required=True, help="결과를 쓰고 읽을 폴더. 저장소 밖이나 dist/ 아래를 권한다"
    )
    parser.add_argument("--run", nargs="*", choices=SUITES, default=[], help="지금 실행할 묶음")
    parser.add_argument("--routes", type=Path, default=ROOT / ROUTES, help="경로 회귀 목록")
    parser.add_argument("--require-all", action="store_true", help="미실행이 하나라도 있으면 실패로 끝낸다")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for suite in args.run:
        run_suite(suite, out)
    report = collect(out, args.routes)
    (out / "checklist.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print_report(report)
    return 1 if report["counts"]["failed"] or (args.require_all and report["counts"]["not_run"]) else 0


if __name__ == "__main__":
    sys.exit(main())
