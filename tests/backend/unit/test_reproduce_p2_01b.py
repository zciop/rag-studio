"""P2-01b 1줄 재현 스크립트: 문서·정책 대조 통과와 문서 수치가 바뀌면 실패하는지 확인한다."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


reproduce = load("reproduce_p2_01b")


def test_reproduce_verifies_with_zero_paid_calls(capsys: pytest.CaptureFixture[str]) -> None:
    assert reproduce.main(["--json"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["verified"] is True
    assert receipt["paid_calls"] == 0 and receipt["cost_usd"] == 0.0
    assert receipt["model_downloads"] == 0 and receipt["network_calls"] == 0
    assert receipt["reproduced_at"].endswith("Z")
    assert {p["threshold"] for p in receipt["policies"].values()} == {1.026, 6.33}
    assert all(c["ok"] for c in receipt["doc_claims"])
    assert all(a["ok"] for a in receipt["arithmetic"])
    closed = next(c for c in receipt["cases"] if c["name"] == "ko_closed_below_threshold")
    assert closed["status"] == "abstained" and closed["extractive_without_gate"] == "answered"
    opened = next(c for c in receipt["cases"] if c["name"] == "ko_open_at_threshold")
    assert opened["status"] == "answered" and opened["reader_sentence"] is True


def test_reproduce_fails_when_doc_number_changes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = (ROOT / "docs" / "P2_01B_READER_GATE.md").read_text(encoding="utf-8")
    tampered = tmp_path / "P2_01B_READER_GATE.md"
    tampered.write_text(text.replace("278/300", "279/300"), encoding="utf-8")
    assert reproduce.main(["--json", "--doc", str(tampered)]) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["verified"] is False
    assert any(not c["ok"] for c in receipt["doc_claims"])
    assert any(not a["ok"] for a in receipt["arithmetic"])
