"""A/B 설정 비교 리포트 카드 + Markdown 내보내기 + CI 회귀 게이트 (0원, 순수 계산).

두 실행 결과(Run A vs Run B)를 비교해 정확도·출처 정밀도·속도·예상 비용($)·델타(Δ = B − A)를
담은 ``eval-ab-compare-card-v1`` JSON과 GitHub PR 코멘트·README용 Markdown 표를 만든다.
측정되지 않은 값은 0으로 채우지 않고 ``N/A``로 표기한다. 유료 API 호출은 없다.

입력 모드(하나만 선택):
  1) 매니페스트 초기 기준선:
     --manifest benchmarks/bilingual-retrieval-v1.json --a bm25_char_bigram --b dense_hybrid_rrf
  2) 감사 보고서 JSON:
     --a-report korean.json --a-candidate bm25_char_bigram
     --b-report korean.json --b-candidate dense_hybrid_rrf
  3) 일반 실행 JSON:
     --a-run run-a.json --b-run run-b.json [--a-pricing prices-a.json --b-pricing prices-b.json]

회귀 게이트(선택):
  --fail-on-regression [--baseline a|b] [--gate-metric hit_at_1 --gate-metric em] [--gate-tolerance 0.0]
  기준 대비 지표가 하락하면 종료 코드 1. 기본 게이트 지표는 hit_at_1·em 중 측정된 지표이며,
  측정할 수 없는 지표는 fail-closed로 실패 처리한다. 입력 오류는 종료 코드 2.

예시:
  uv run --no-sync python scripts/studio_eval_ab_compare.py \
    --manifest benchmarks/bilingual-retrieval-v1.json --a bm25_char_bigram --b dense_hybrid_rrf
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from rag_studio.runtime import eval_compare as ec

EXIT_OK = 0
EXIT_REGRESSION = 1
EXIT_INPUT = 2


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ec.CompareInputError(f"파일을 찾을 수 없어요: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ec.CompareInputError(f"JSON을 읽을 수 없어요: {path} ({exc.msg})") from exc


def _read_pricing(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    raw = _read_json(path)
    if ec.normalize_pricing(raw) is None:
        raise ec.CompareInputError(f"단가 파일은 input_per_1m_usd·output_per_1m_usd(0 이상의 수)가 있어야 해요: {path}")
    return raw


def _pick_candidate(payload: dict[str, Any], candidate: str | None, side: str) -> str:
    if candidate:
        return candidate
    names = sorted(payload.get("candidates") or {})
    if len(names) == 1:
        return names[0]
    raise ec.CompareInputError(
        f"Run {side} 보고서에 후보가 여럿이에요 — --{side.lower()}-candidate를 지정하세요: {', '.join(names)}"
    )


def _pick_profile(payload: dict[str, Any], candidate: str | None, side: str) -> str:
    summary = payload["summary"]
    if candidate:
        return candidate
    names = [k for k, v in summary.items() if isinstance(v, dict) and "em" in v]
    if len(names) == 1:
        return names[0]
    raise ec.CompareInputError(
        f"Run {side} 생성 요약에 프로파일이 여럿이에요 — --{side.lower()}-candidate를 지정하세요: {', '.join(names)}"
    )


def _run_from_payload(payload: Any, candidate: str | None, side: str, pricing: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("candidates"), dict):
        return ec.run_from_bilingual_report(payload, _pick_candidate(payload, candidate, side), pricing=pricing)
    if isinstance(payload, dict) and isinstance(payload.get("summary"), dict):
        summary = payload["summary"]
        if isinstance(summary, dict) and any(isinstance(v, dict) and "em" in v for v in summary.values()):
            profile = _pick_profile(payload, candidate, side)
            entry = summary.get(profile)
            if not isinstance(entry, dict):
                raise ec.CompareInputError(
                    f"Run {side} 생성 요약에 '{profile}' 프로파일이 없어요 — 사용 가능: {', '.join(sorted(summary))}"
                )
            return ec.run_from_generation_summary(entry, profile)
    return ec.run_from_generic(payload, pricing=pricing)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, help="bilingual-retrieval-v1.json (초기 기준선 측정)")
    parser.add_argument("--a", help="매니페스트 모드 Run A 후보 이름")
    parser.add_argument("--b", help="매니페스트 모드 Run B 후보 이름")
    parser.add_argument("--a-report", type=Path, help="Run A 감사 보고서 JSON")
    parser.add_argument("--a-candidate", help="Run A 보고서 후보/프로파일 이름")
    parser.add_argument("--b-report", type=Path, help="Run B 감사 보고서 JSON")
    parser.add_argument("--b-candidate", help="Run B 보고서 후보/프로파일 이름")
    parser.add_argument("--a-run", type=Path, help="Run A 일반 실행 JSON")
    parser.add_argument("--b-run", type=Path, help="Run B 일반 실행 JSON")
    parser.add_argument("--a-label", help="Run A 표시 이름 덮어쓰기")
    parser.add_argument("--b-label", help="Run B 표시 이름 덮어쓰기")
    parser.add_argument("--a-pricing", type=Path, help="Run A 단가표 JSON {input_per_1m_usd, output_per_1m_usd}")
    parser.add_argument("--b-pricing", type=Path, help="Run B 단가표 JSON")
    parser.add_argument("--out", type=Path, help="비교 카드 JSON 출력 경로")
    parser.add_argument("--markdown-out", type=Path, help="Markdown 비교 표 출력 경로")
    parser.add_argument("--quiet", action="store_true", help="표준 출력에 Markdown을 찍지 않음")
    parser.add_argument("--fail-on-regression", action="store_true", help="기준 대비 하락 시 종료 코드 1")
    parser.add_argument("--baseline", choices=("a", "b"), default="a", help="회귀 기준 Run (기본 a)")
    parser.add_argument(
        "--gate-metric", action="append", dest="gate_metrics", help="게이트 지표(반복 가능, 예: hit_at_1, em)"
    )
    parser.add_argument("--gate-tolerance", type=float, default=0.0, help="허용 하락(비율, 기본 0.0)")
    return parser


def build_card(args: argparse.Namespace) -> dict[str, Any]:
    modes = sum(bool(x) for x in (args.manifest, args.a_report or args.b_report, args.a_run or args.b_run))
    if modes != 1:
        raise ec.CompareInputError("입력 모드는 하나만 고르세요: --manifest / --a-report·--b-report / --a-run·--b-run")
    pricing_a = _read_pricing(args.a_pricing)
    pricing_b = _read_pricing(args.b_pricing)
    if args.manifest:
        if not args.a or not args.b:
            raise ec.CompareInputError("매니페스트 모드에는 --a와 --b 후보 이름이 필요해요")
        manifest = _read_json(args.manifest)
        run_a = ec.run_from_bilingual_manifest(manifest, args.a)
        run_b = ec.run_from_bilingual_manifest(manifest, args.b)
    else:
        if bool(args.a_report) != bool(args.b_report) or bool(args.a_run) != bool(args.b_run):
            raise ec.CompareInputError("Run A와 Run B 입력을 같은 모드로 둘 다 지정하세요")
        if args.a_report and args.b_report:
            run_a = _run_from_payload(_read_json(args.a_report), args.a_candidate, "A", pricing_a)
            run_b = _run_from_payload(_read_json(args.b_report), args.b_candidate, "B", pricing_b)
        else:
            run_a = _run_from_payload(_read_json(args.a_run), args.a_candidate, "A", pricing_a)
            run_b = _run_from_payload(_read_json(args.b_run), args.b_candidate, "B", pricing_b)
    if args.a_label:
        run_a["label"] = args.a_label
    if args.b_label:
        run_b["label"] = args.b_label
    card = ec.compare_runs(run_a, run_b)
    if args.fail_on_regression:
        card["gate"] = ec.evaluate_gate(
            run_a,
            run_b,
            baseline=args.baseline,
            metrics=args.gate_metrics,
            tolerance=args.gate_tolerance,
        )
    return card


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        card = build_card(args)
        markdown = ec.to_markdown(card)
    except ec.CompareInputError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return EXIT_INPUT
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(markdown, encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(markdown)
    gate = card.get("gate")
    if isinstance(gate, dict) and not gate["passed"]:
        print("회귀 게이트 실패:", file=sys.stderr)
        for failure in gate["failures"]:
            if failure["reason"] == "missing":
                print(f"  - {failure['metric']}: 양쪽에서 측정할 수 없어 실패 처리(fail-closed)", file=sys.stderr)
            else:
                print(
                    f"  - {failure['metric']}: {failure['baseline']:.4f} → {failure['candidate']:.4f} "
                    f"(Δ {failure['delta']:+.4f}, 허용 하락 {failure['tolerance']})",
                    file=sys.stderr,
                )
        return EXIT_REGRESSION
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
