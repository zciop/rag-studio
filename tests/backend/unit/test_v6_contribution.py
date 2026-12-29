"""v6 F15 기여 확인: 형식·저장소 안 파일·근거 해시만 보고 '검토 대기'로 둔다. 자동 승인·시험 실행 없음."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load():
    spec = importlib.util.spec_from_file_location("v6_contribution", ROOT / "rag-v6" / "contribution.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = load()
EVIDENCE = "rag-v6/STATE.md"


def record(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "title": "문맥 줄이기 보고",
        "feature": "C05",
        "evidence": EVIDENCE,
        "evidence_sha256": hashlib.sha256((ROOT / EVIDENCE).read_bytes()).hexdigest(),
        "tests": ["tests/backend/unit/test_context_impact.py"],
    }
    return {**base, **kw}


def test_valid_record_stays_pending_review():
    out = C.review(record(title="  문맥 줄이기 보고  "))
    assert out["status"] == "PENDING_REVIEW" and out["accepted"] is False and out["executed"] is False
    assert out["record"]["title"] == "문맥 줄이기 보고"
    assert out["tests"] == ["tests/backend/unit/test_context_impact.py"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"feature": "Z99"}, "FEATURE_UNKNOWN"),
        ({"title": ""}, "TITLE_INVALID"),
        ({"title": "가" * 201}, "TITLE_INVALID"),
        ({"evidence_sha256": "0" * 64}, "DIGEST_MISMATCH"),
        ({"evidence_sha256": "ABC"}, "DIGEST_INVALID"),
        ({"evidence": "../outside.md"}, "PATH_OUTSIDE"),
        ({"evidence": "/etc/passwd"}, "PATH_OUTSIDE"),
        ({"evidence": "rag-v6/없는파일.md"}, "FILE_MISSING"),
        ({"tests": []}, "TESTS_INVALID"),
        ({"tests": ["rag-v6/trace.py"]}, "TESTS_INVALID"),
        ({"tests": ["tests/backend/unit/test_없는.py"]}, "FILE_MISSING"),
        ({"tests": ["..\\..\\x.py"]}, "PATH_OUTSIDE"),
    ],
)
def test_bad_records_are_refused(change, code):
    with pytest.raises(C.ContributionError) as err:
        C.review(record(**change))
    assert err.value.code == code


def test_extra_or_missing_keys_are_refused():
    with pytest.raises(C.ContributionError) as err:
        C.review({**record(), "accepted": True})
    assert err.value.code == "RECORD_INVALID"
    rec = record()
    del rec["tests"]
    with pytest.raises(C.ContributionError):
        C.review(rec)


def test_link_out_of_repository_is_refused(tmp_path: Path, monkeypatch):
    """링크처럼 풀었을 때 저장소 밖이면 거절한다(심볼릭 링크를 못 만드는 Windows에서도 같은 검사)."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("x")
    (root / "evidence.md").write_text("s")
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    real = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        return outside if self.name == "evidence.md" else real(self, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    rec = record(evidence="evidence.md", evidence_sha256=hashlib.sha256(b"s").hexdigest(), tests=["tests/test_a.py"])
    with pytest.raises(C.ContributionError) as err:
        C.review(rec, root)
    assert err.value.code == "PATH_OUTSIDE"


def test_command_line_prints_json(tmp_path: Path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(record(), ensure_ascii=False), encoding="utf-8")
    assert C.main([str(good)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "PENDING_REVIEW"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(record(feature="Z99")), encoding="utf-8")
    assert C.main([str(bad)]) == 1
    assert json.loads(capsys.readouterr().err)["error"] == "FEATURE_UNKNOWN"
    assert C.main([]) == 2
