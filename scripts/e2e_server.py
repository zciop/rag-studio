"""E2E용 서버: 빈 데이터 폴더(.e2e-data)를 새로 만들고 rag-studio를 띄운다."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".e2e-data"


def fake_english_reader() -> None:
    """영어 Reader Gate만 고정 점수 판독기로 바꾼다. 모델 없이 '기준이 너무 엄격' 화면을 시험하기 위한 가짜다.

    점수는 늘 5.0이다: 기본 문턱(6.33)에는 못 미치고 한 단계 낮춘 문턱(4.3)은 넘는다.
    한국어는 모델이 없는 상태 그대로다."""
    from rag_studio.application import pipelines
    from rag_studio.runtime import reader_gate
    from rag_studio.runtime.reader_onnx import PolicyReader, ReaderScore

    policy = reader_gate.policy_for("en")

    class Fixed:
        def __init__(self, kind: str, score: float) -> None:
            self.kind, self.value = kind, score

        def score(self, question: str, passage: str) -> ReaderScore:
            return ReaderScore(self.value, (0, len(passage)) if self.kind == "margin" else None)

    fake = PolicyReader(policy, Fixed("margin", 5.0 - policy.support_offset), None, Fixed("logit", 0.0))  # type: ignore[arg-type]
    ready, factory = pipelines.reader_ready, pipelines.reader_factory
    pipelines.reader_ready = lambda language: True if language == "en" else ready(language)
    pipelines.reader_factory = lambda language: fake if language == "en" else factory(language)


def region_fixtures() -> Path:
    """그림 영역 판독기의 시험용 응답(MOCK)과 그 문서. 모델과 네트워크 없이 읽기 점검 화면을 시험한다."""
    import hashlib
    import json

    from studio_recovery_docs import document

    from rag_studio.adapters import page_regions

    folder = DATA / "regions"
    folder.mkdir()
    replies = {}
    for kind in ("ruled", "chart", "text"):
        doc = document(kind, "e2e")
        (folder / f"{kind}.pdf").write_bytes(doc["data"])
        found = [r for p in page_regions.analyze(doc["data"])["pages"] for r in p["regions"] if r["need"] == "image"]
        pairs = zip(found, doc["regions"], strict=False)
        replies[hashlib.sha256(doc["data"]).hexdigest()] = {r["id"]: made["output"] for r, made in pairs}
        (folder / f"{kind}.json").write_text(json.dumps(doc["questions"], ensure_ascii=False), encoding="utf-8")
    path = folder / "replies.json"
    path.write_text(json.dumps(replies, ensure_ascii=False), encoding="utf-8")
    return path


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else "8790"
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True)
    import os

    os.environ["RAG_STUDIO_DATA_DIR"] = str(DATA)
    os.environ.pop("DATABASE_URL", None)
    from rag_studio.cli import main as cli

    fake_english_reader()
    os.environ["RAG_STUDIO_REGION_FIXTURES"] = str(region_fixtures())
    cli(["--local", "--no-browser", "--port", port])


if __name__ == "__main__":
    main()
