"""비전 모델 복구 실험 2차(v2) 사전등록 초안의 자료 목록을 만들고 검사한다.

- build: benchmarks/vl-recovery-v2.draft.json을 다시 만든다. 저장소에 있거나 다시 만들 수 있는 자료만 해시로 적는다
- check: 자료 해시, 확보량 계산, 고정한 조건, 등록 상태를 확인한다. 하나라도 어긋나면 종료 코드 1
- status: 확보량과 모자란 양, 등록을 막는 이유를 보여 준다

상태는 DRAFT다. 이 도구에는 등록하는 명령이 없다. 소유자 확정 기록이 지금 내용의 지문과 맞고 자료가 모자라지 않을 때만
REGISTERED가 검사를 통과한다. 지어낸 문서는 예행에만 쓰고 공개 문서로 세지 않는다. 외부 호출과 내려받기는 없다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

import studio_recovery_docs as docs

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "benchmarks" / "vl-recovery-v2.draft.json"
V1 = "docs/en/P2_02_PREREGISTRATION.md"
V2 = "docs/en/P2_03_PREREGISTRATION_V2_DRAFT.md"
CLASSES = ("normal", "damaged", "scanned")
SEED = "v2-rehearsal-"
# 예행 문서의 종류별 개수. 80쪽 제안(정상 50, 손상 10, 스캔 20)과 같은 구성이다. continued만 두 쪽짜리다.
REHEARSAL = {
    "text": 10,
    "ruled": 10,
    "borderless": 10,
    "continued": 5,
    "columns": 10,
    "formula": 4,
    "chart": 3,
    "image": 3,
    "scan": 20,
}
DEFECT = {
    "formula": "GLYPHS_LOST",  # 기호 글꼴이라 글자층의 수식이 깨진다
    "chart": "VALUES_ONLY_IN_CHART",
    "image": "TABLE_ONLY_IN_PICTURE",
}
PROPOSALS = {
    "pages_80": {"pages": 80, "normal": 50, "damaged": 10, "scanned": 20},
    "draft_100": {"pages": 100, "min_documents": 5, "min_questions": 200, "min_unanswerable": 50},
}
ARMS = {
    "A": {"reads": "local parser and layout recovery, no model", "cell_check": None, "model": False},
    "B": {"reads": "every page", "cell_check": False, "model": True},
    "C": {"reads": "only regions the local step cannot read", "cell_check": False, "model": True},
    "D": {"reads": "only regions the local step cannot read", "cell_check": True, "model": True},
    "E": {"reads": "every page", "cell_check": True, "model": True},
    "F": {
        "reads": "same as D",
        "cell_check": True,
        "model": True,
        "human_review": "a real person decides every held cell. Not measured without one; a "
        "simulated reviewer never counts",
    },
}
CONTRASTS = [
    {"id": "selection", "from": "B", "to": "C", "isolates": "reading selected regions instead of every page"},
    {"id": "check_selected", "from": "C", "to": "D", "isolates": "the cell check on selected regions"},
    {"id": "check_all", "from": "B", "to": "E", "isolates": "the cell check on every page"},
    {"id": "human", "from": "D", "to": "F", "isolates": "review by a real person"},
]
MEASURES = {
    "primary": {
        "id": "wrong_per_question",
        "numerator": "answers to answerable questions that do not contain the gold value",
        "denominator": "all questions",
        "better": "lower",
    },
    "secondary": {
        "accuracy": "correct / answerable questions",
        "over_abstention": "stopped / answerable questions",
        "wrong_among_answered": "wrong / answered answerable questions",
        "unsupported_answers": "answered / unanswerable questions",
        "new_wrong": "questions that were not wrong in the first arm of a contrast and are wrong in the second",
        "model_calls": "calls, tokens, cost and cost per correct answer, simulated and actually sent kept apart",
        "latency": "question p50 and p95; model p50 and p95 only from real calls",
    },
    "interval": "95% percentile bootstrap that resamples whole documents, 2000 resamples, seed 7. "
    "[0, 0] means that none was observed, not that the risk is zero",
    "zero_denominator": "N/A",
}
DENOMINATORS = [
    "Every question of every included document counts. A page that could not be read stays in the denominator.",
    "Failed, retried and timed-out calls stay in the call count and in the cost.",
    "Arms are compared only when documents, questions, scoring, "
    "answer rules and reader settings have the same fingerprint.",
]
EXCLUSIONS = {
    "SYNTHETIC": "Made by our generator. Used for the offline rehearsal, never counted as a public document.",
    "USED_IN_DEVELOPMENT": "Seen while building the page selector, the cell check or the answer step.",
    "NOT_HELD": "The file is not in the repository. Only its URL and SHA-256 are recorded; "
    "it was not downloaded for this draft.",
    "NO_FROZEN_QUESTIONS": "No frozen question set with gold answers covers the unused pages.",
    "PAGE_CLASS_UNVERIFIED": "Nobody has labelled each page as normal, damaged or scanned yet.",
}
TARGETS = [
    {"id": "V1", "rule": "wrong_per_question of E is at most 1/5 of B", "arms": ["E", "B"]},
    {"id": "V2", "rule": "accuracy of E is at least 0.85", "arms": ["E"]},
    {"id": "V3", "rule": "unsupported_answers of E is at most 0.02", "arms": ["E"]},
    {"id": "V4", "rule": "accuracy of D is within 0.05 of E", "arms": ["D", "E"]},
]
OPEN_DECISIONS = [
    "80 pages (50 normal, 10 damaged, 20 scanned) or about 100 pages with at least 200 questions.",
    "Which public documents to use, and who writes and checks their questions.",
    "Whether an answered unanswerable question also counts in the primary numerator. The draft keeps it apart.",
    "Who reviews held cells for arm F.",
]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_sha(path: Path) -> str:
    """줄바꿈 설정이 다른 컴퓨터에서도 같은 값."""
    return sha(path.read_bytes().replace(b"\r\n", b"\n"))


def digest_of(value: Any) -> str:
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())


def content_sha(pdf: bytes) -> str:
    """압축을 푼 내용의 지문. zlib 버전이 달라 파일 해시가 바뀌어도 그린 내용이 같으면 같다."""
    out, at = hashlib.sha256(), 0
    for m in re.finditer(rb"/Length (\d+) >>\nstream\n", pdf):
        if m.start() < at:  # 압축한 자료 안에서 우연히 맞은 글
            continue
        end = m.end() + int(m[1])
        out.update(pdf[at : m.start()])
        out.update(zlib.decompress(pdf[m.end() : end]))
        at = end
    out.update(pdf[at : pdf.rindex(b"xref\n0 ")])
    return out.hexdigest()


def rehearsal_book(per_kind: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """예행 문서. 이 씨앗은 앞선 개발·검증·봉인 자료에 쓴 적이 없다."""
    return [docs.document(kind, f"{SEED}{i}") for kind, n in (per_kind or REHEARSAL).items() for i in range(n)]


def _class(kind: str) -> str:
    return "scanned" if kind == "scan" else "damaged" if kind in DEFECT else "normal"


def _generated(d: dict[str, Any]) -> dict[str, Any]:
    kind = d["kind"]
    return {
        "id": d["name"].removesuffix(".pdf"),
        "kind": kind,
        "class": _class(kind),
        **({"defect": DEFECT[kind]} if kind in DEFECT else {}),
        "pages": len(d["pages"]),
        "sha256": sha(d["data"]),
        "content_sha256": content_sha(d["data"]),
        "questions": len(d["questions"]),
        "unanswerable": sum(q["answer"] is None for q in d["questions"]),
        "questions_sha256": digest_of(d["questions"]),
    }


def _public() -> list[dict[str, Any]]:
    """URL과 해시만 적어 둔 공개 문서. 파일은 저장소에 없어 확보량에 넣지 않는다."""
    lines = (ROOT / "benchmarks/public_tables/gold_cells_sample.jsonl").read_text(encoding="utf-8").splitlines()
    gold = [json.loads(x) for x in lines if x]
    traps = (ROOT / "benchmarks/public_tables/trap_questions.jsonl").read_text(encoding="utf-8").splitlines()
    asked = Counter(json.loads(x)["doc_id"] for x in traps if x)
    known = {
        "EN-1": (59, [16, 21], "Text PDF. Five pages extract figure labels as glyph names."),
        "EN-2": (159, [89, 93, 143], "Every page is a scan with an OCR text layer."),
    }
    out = []
    for doc, (pages, used, note) in known.items():
        cells = [g for g in gold if g["doc_id"] == doc]
        out.append(
            {
                "id": doc,
                "title": cells[0]["doc"],
                "origin": "public",
                "source": cells[0]["doc_url"],
                "license": "U.S. federal public domain",
                "sha256": cells[0]["doc_sha256"],
                "pages": pages,
                "class": None,
                "note": note,
                "held": False,
                "pages_used_in_development": used,
                "gold_cells": len(cells),
                "questions": asked[doc],
                "counts_in_main_result": False,
                "excluded_because": ["NOT_HELD", "PAGE_CLASS_UNVERIFIED", "NO_FROZEN_QUESTIONS", "USED_IN_DEVELOPMENT"],
            }
        )
    return out


def _scan_set() -> dict[str, Any]:
    gold = json.loads((ROOT / "benchmarks/scan-tables-v1.json").read_text(encoding="utf-8"))
    return {
        "id": "scan-tables-v1",
        "title": "20 Korean table pages drawn as images",
        "origin": "synthetic",
        "source": "benchmarks/scan-tables-v1.pdf",
        "license": "MIT (this repository)",
        "sha256": gold["sha256"],
        "gold_sha256": gold["gold_sha256"],
        "pages": len(gold["pages"]),
        "class": "scanned",
        "held": True,
        "gold_cells": gold["cells"],
        "questions": sum(len(p["questions"]) for p in gold["pages"]),
        "counts_in_main_result": False,
        "excluded_because": ["SYNTHETIC", "USED_IN_DEVELOPMENT"],
    }


def secured(manifest: dict[str, Any]) -> dict[str, Any]:
    """본 결과에 넣을 수 있는 자료와, 예행에만 쓰는 자료. 둘을 더하지 않는다."""
    main = [d for d in manifest["documents"] if d["counts_in_main_result"]]
    made = manifest["rehearsal"]["documents"]

    def tally(rows: list[dict[str, Any]]) -> dict[str, int]:
        return {
            "documents": len(rows),
            "pages": sum(d["pages"] for d in rows),
            **{c: sum(d["pages"] for d in rows if d["class"] == c) for c in CLASSES},
            "questions": sum(d["questions"] for d in rows),
            "unanswerable": sum(d.get("unanswerable", 0) for d in rows),
        }

    return {"main_result": tally(main), "synthetic_rehearsal_only": tally(made)}


def shortfall(manifest: dict[str, Any]) -> dict[str, dict[str, int]]:
    have = secured(manifest)["main_result"]
    out = {}
    for name, want in PROPOSALS.items():
        out[name] = {k: max(0, n - have[k.removeprefix("min_")]) for k, n in want.items()}
    return out


def build() -> dict[str, Any]:
    pages = REHEARSAL_PAGES
    made: dict[str, Any] = {
        "schema_version": 1,
        "id": "vl-recovery-v2",
        "status": "DRAFT",
        "owner_confirmation": None,
        "document": V2,
        "previous_round": {"document": V1, "sha256": text_sha(ROOT / V1), "note": "Registered 2026-12-26. Unchanged."},
        "proposals": PROPOSALS,
        "documents": [*_public(), _scan_set()],
        "rehearsal": {
            "origin": "synthetic",
            "purpose": "Offline rehearsal of the runner. Not public documents and not model performance.",
            "source": "scripts/studio_recovery_docs.py",
            "license": "MIT (this repository)",
            "seed": SEED,
            "excluded_because": ["SYNTHETIC"],
            "documents": [_generated(d) for d in rehearsal_book()],
        },
        "exclusion_reasons": EXCLUSIONS,
        "denominators": DENOMINATORS,
        "arms": ARMS,
        "contrasts": CONTRASTS,
        "measures": MEASURES,
        "targets": TARGETS,
        "budget": {
            "hard_cap_usd": 5.0,
            "stage_cap_usd": 1.2,
            "source": "docs/P2_02_REAL_CALL_PREP.md, section 3",
            "model": "nvidia/Nemotron-3.5-Super-VL",
            "price_usd_per_million_tokens": {"input": 0.30, "output": 0.90},
            "price_source": "docs/P2_02_REAL_CALL_PREP.md, section 2",
            "price_checked_on": "2026-12-25",
            "paid_calls_so_far": 0,
        },
        "open_decisions": OPEN_DECISIONS,
    }
    made["secured"], made["shortfall"] = secured(made), shortfall(made)
    assert made["secured"]["synthetic_rehearsal_only"]["pages"] == pages
    return made


REHEARSAL_PAGES = sum(n * (2 if kind == "continued" else 1) for kind, n in REHEARSAL.items())


def digest(manifest: dict[str, Any]) -> str:
    """소유자가 확정하는 내용의 지문. 상태와 확정 기록은 뺀다."""
    return digest_of({k: v for k, v in manifest.items() if k not in ("status", "owner_confirmation")})


def registration_blockers(manifest: dict[str, Any]) -> list[str]:
    """등록됨으로 볼 수 없는 이유. 비어 있을 때만 등록 상태를 인정한다."""
    out = []
    said = manifest.get("owner_confirmation")
    if not isinstance(said, dict) or not all(
        isinstance(said.get(k), str) and said[k].strip() for k in ("confirmed_on", "reference")
    ):
        out.append("OWNER_CONFIRMATION_MISSING")
    elif said.get("content_sha256") != digest(manifest):
        out.append("OWNER_CONFIRMATION_STALE")
    chosen = said.get("proposal") if isinstance(said, dict) else None
    lacking = shortfall(manifest)
    if chosen not in lacking:
        out.append("PROPOSAL_NOT_CHOSEN")
    if not manifest["documents"] or any(lacking.get(chosen, {"none": 1}).values()):
        out.append("MATERIAL_SHORT")
    if manifest.get("status") != "REGISTERED":
        out.append("STATUS_DRAFT")
    return out


def problems(manifest: dict[str, Any], *, regenerate: bool = True) -> list[str]:
    """목록이 실제 파일과 고정한 조건에 맞는지."""
    out = []
    if manifest.get("status") not in ("DRAFT", "REGISTERED"):
        out.append(f"모르는 상태예요: {manifest.get('status')}")
    if manifest.get("status") == "REGISTERED" and (why := registration_blockers(manifest)):
        out.append(f"등록됨으로 바꿀 수 없어요: {', '.join(why)}")
    fixed = {
        "proposals": PROPOSALS,
        "exclusion_reasons": EXCLUSIONS,
        "denominators": DENOMINATORS,
        "arms": ARMS,
        "contrasts": CONTRASTS,
        "measures": MEASURES,
        "targets": TARGETS,
    }
    out += [f"고정한 내용과 달라요: {k}" for k, v in fixed.items() if manifest.get(k) != v]
    if manifest["previous_round"]["sha256"] != text_sha(ROOT / V1):
        out.append("1차 사전등록 문서가 바뀌었어요")
    if manifest["secured"] != secured(manifest) or manifest["shortfall"] != shortfall(manifest):
        out.append("확보량이나 모자란 양이 목록과 맞지 않아요")
    for d in manifest["documents"]:
        if d["counts_in_main_result"]:
            if d["origin"] != "public" or not d["held"] or d["excluded_because"] or d["class"] not in CLASSES:
                out.append(f"본 결과에 넣을 수 없는 자료예요: {d['id']}")
        elif not d["excluded_because"]:
            out.append(f"뺀 이유가 없어요: {d['id']}")
        out += [f"모르는 제외 이유예요: {x}" for x in d["excluded_because"] if x not in EXCLUSIONS]
        if d["held"] and d["source"].startswith("benchmarks/"):
            path = ROOT / d["source"]
            if not path.is_file() or sha(path.read_bytes()) != d["sha256"]:
                out.append(f"파일이 적어 둔 해시와 달라요: {d['id']}")
    if regenerate:
        now = [_generated(d) for d in rehearsal_book()]
        loose = ("sha256",)  # 파일 해시는 압축 라이브러리에 따라 다를 수 있어 내용 지문으로 견준다
        strip = lambda rows: [{k: v for k, v in r.items() if k not in loose} for r in rows]  # noqa: E731
        if strip(now) != strip(manifest["rehearsal"]["documents"]):
            out.append("예행 문서를 다시 만든 결과가 목록과 달라요")
    return out


def load(path: Path = MANIFEST) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("build", "check", "status"))
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    a = ap.parse_args()
    if a.command == "build":
        if a.manifest.exists() and load(a.manifest).get("status") != "DRAFT":
            print("초안이 아닌 목록은 다시 만들지 않아요")
            return 1
        a.manifest.write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    manifest = load(a.manifest)
    bad = problems(manifest) if a.command != "status" else []
    for x in bad:
        print(f"문제: {x}")
    main_, made = manifest["secured"]["main_result"], manifest["secured"]["synthetic_rehearsal_only"]
    print(f"상태 {manifest['status']} · 지문 {digest(manifest)[:12]}")
    print(f"본 결과에 쓸 수 있는 공개 자료 {main_['documents']}개 {main_['pages']}쪽 · 문항 {main_['questions']}")
    print(f"예행 전용 합성 자료 {made['documents']}개 {made['pages']}쪽 · 문항 {made['questions']}")
    for name, lack in manifest["shortfall"].items():
        print(f"{name}에 모자란 양: " + ", ".join(f"{k} {n}" for k, n in lack.items()))
    print("등록을 막는 이유: " + (", ".join(registration_blockers(manifest)) or "없음"))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
