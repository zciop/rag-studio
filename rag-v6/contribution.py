"""v6 F15 기여 확인: 기능 기여 기록을 검사하고 '검토 대기'로만 둔다(자동 승인 없음).

    uv run python rag-v6/contribution.py contribution.json

기록은 JSON 객체 하나다(다른 키는 받지 않는다).

    {"title": "...", "feature": "C05", "evidence": "docs/....md", "evidence_sha256": "<64자>",
     "tests": ["tests/backend/unit/test_....py"]}

- `feature`는 추적표(trace.py)의 63개 기능 ID 중 하나여야 한다.
- `evidence`·`tests`는 이 저장소 안의 실제 파일이어야 한다. 절대 경로, `..`, 저장소 밖을 가리키는 링크는 거절한다.
- `evidence_sha256`이 파일 내용과 같아야 한다(기록을 쓴 뒤 근거가 바뀌었는지 확인).
- 시험을 돌리지 않는다(`executed: false`). 통과 여부는 CI와 사람 검토가 정한다(`accepted: false`).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
KEYS = {"title", "feature", "evidence", "evidence_sha256", "tests"}
MAX_TESTS = 20


class ContributionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _feature_ids() -> set[str]:
    spec = importlib.util.spec_from_file_location("v6_trace", Path(__file__).with_name("trace.py"))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {row[0] for row in module.FEATURES}


def _inside(root: Path, value: Any, field: str) -> Path:
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ContributionError("PATH_INVALID", f"{field}: 저장소 안 상대 경로를 적어 주세요")
    rel = Path(value)
    if rel.is_absolute() or ".." in rel.parts or "\\" in value:
        raise ContributionError("PATH_OUTSIDE", f"{field}: 저장소 밖을 가리킬 수 없어요")
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ContributionError("PATH_OUTSIDE", f"{field}: 저장소 밖을 가리킬 수 없어요")
    if not path.is_file():
        raise ContributionError("FILE_MISSING", f"{field}: 파일이 없어요 ({value})")
    return path


def review(record: Any, root: Path = ROOT) -> dict[str, Any]:
    if not isinstance(record, dict) or set(record) != KEYS:
        raise ContributionError("RECORD_INVALID", "기록에는 title, feature, evidence, evidence_sha256, tests만 넣어요")
    title = record["title"]
    if not isinstance(title, str) or not 0 < len(title.strip()) <= 200:
        raise ContributionError("TITLE_INVALID", "제목은 1~200자로 적어 주세요")
    feature = record["feature"]
    if not isinstance(feature, str) or feature not in _feature_ids():
        raise ContributionError("FEATURE_UNKNOWN", "추적표에 없는 기능 ID예요")
    evidence = _inside(root, record["evidence"], "evidence")
    digest = record["evidence_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ContributionError("DIGEST_INVALID", "evidence_sha256은 소문자 16진수 64자예요")
    if hashlib.sha256(evidence.read_bytes()).hexdigest() != digest:
        raise ContributionError("DIGEST_MISMATCH", "근거 파일 내용이 기록과 달라요")
    tests = record["tests"]
    if not isinstance(tests, list) or not 0 < len(tests) <= MAX_TESTS:
        raise ContributionError("TESTS_INVALID", f"시험 파일을 1~{MAX_TESTS}개 적어 주세요")
    found = []
    for t in tests:
        path = _inside(root, t, "tests")
        if not path.is_relative_to((root / "tests").resolve()) or not path.name.startswith("test_"):
            raise ContributionError("TESTS_INVALID", f"tests: tests/ 아래 test_ 파일만 적어요 ({t})")
        found.append(path.relative_to(root.resolve()).as_posix())
    return {
        "record": {**record, "title": title.strip()},
        "tests": found,
        "status": "PENDING_REVIEW",
        "accepted": False,
        "executed": False,
        "note": "기록 형식과 파일만 확인했어요. 시험 통과와 채택은 CI와 사람 검토로 정해요.",
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("사용법: python rag-v6/contribution.py <기록.json>", file=sys.stderr)
        return 2
    try:
        record = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        out = review(record)
    except ContributionError as exc:
        print(json.dumps({"error": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": "READ_FAILED", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
