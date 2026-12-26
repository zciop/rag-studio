"""Abstention Tax Curve(M11) — 답변율(coverage)과 환각률(hallucination_rate)의 맞바꿈 곡선.

"다 기권하면 100점 아니냐?"는 반문에 데이터로 답한다. 문항마다 신뢰 점수(score)가 있고
`score >= 문턱`이면 답한다고 정했을 때, 문턱을 0→1로 밀며 두 비율이 어떻게 맞바뀌는지
오프라인에서 계산한다(표준 라이브러리만, 유료 API 0건).

입력 items.jsonl (한 줄에 JSON 하나):
  {"id": "q1", "score": 0.91, "trap": false, "correct": true}
  {"id": "q2", "score": 0.42, "trap": true}
  · score  0~1. 클수록 답할 만하다고 자신하는 정도(문턱 이상이면 답변)
  · trap   true면 근거가 없어 원래 기권해야 하는 함정 문항
  · correct trap=false(답변 가능)일 때 필수. 답했을 경우 맞는 답인지

지표(분모가 0이면 null, 0으로 채우지 않음):
  coverage            답변 가능 문항 중 실제로 답한 비율 = 1 − 헛기권률
  hallucination_rate  함정(답변 불가) 문항에 답을 지어낸 비율
  answerable_accuracy 답한 답변 가능 문항 중 정답인 비율
  overall_accuracy    전체 문항 중 옳게 처리(맞게 답하거나 기권)한 비율

출력: JSON · CSV · SVG(곡선) · Markdown 표. `--target-hallucination`을 주면
그 환각률 이하를 지키는 가장 높은 답변율의 운영점(operating point)을 함께 계산한다.

참고 데이터 점(PR #29 품질 보완 실측, 2026-12-26):
  · measured  — 같은 새 문항(영어 300·200문항, 답 확인 기능 켬): 핵심 사실 92.7%(278/300), 근거 없는 답 5.5%(11/200)
  · estimated — 문턱을 올려 근거 없는 답을 2%로 낮추면 핵심 사실이 약 80%로 떨어진다는 기록(약, 원자료 없음)
  두 점은 측정값과 추정값을 섞지 않도록 status를 분리해 표시하고, SVG에서도 점선/채움으로 구분한다.

사용 예:
  python scripts/abstention_tax_curve.py --items examples/abstention-tax/synthetic_scores.jsonl \\
      --label "synthetic demo" --status synthetic --target-hallucination 0.02 \\
      --out-json dist/curve.json --out-csv dist/curve.csv --out-svg dist/curve.svg --out-md dist/curve.md
  python scripts/abstention_tax_curve.py --reference-only      # PR #29 참고 점만 표로 출력

종료 코드: 0 정상, 2 입력 오류.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

SCHEMA_VERSION = "abstention-tax-curve-v1"
EXIT_OK = 0
EXIT_INPUT = 2

PROVENANCE_STATUSES = ("measured", "estimated", "synthetic", "unspecified")
PROVENANCE_NOTES = {
    "measured": "실제 실행에서 잰 값",
    "estimated": "추정치 — 원자료·임계값이 보존되지 않은 값, 실측과 섞지 않음",
    "synthetic": "합성 예시 — 실제 모델 출력이 아님",
    "unspecified": "성격 미지정 — 수치를 인용하기 전에 출처를 밝히세요",
}

# PR #29 「RAG Studio 품질 보완 실측」(2026-12-26)에 적힌 두 점. status를 섞지 않는다.
PR29_REFERENCE_POINTS: list[dict[str, Any]] = [
    {
        "id": "pr29-same-new-questions-check-on",
        "label": "PR #29 같은 새 문항 · 답 확인 기능 켬",
        "chart_label": "PR #29 실측 92.7% / 5.5%",
        "status": "measured",
        "coverage": 0.927,
        "hallucination_rate": 0.055,
        "counts": {
            "coverage": {"numerator": 278, "denominator": 300},
            "hallucination_rate": {"numerator": 11, "denominator": 200},
        },
        "source": (
            "PR #29 품질 보완 실측(2026-12-26): 영어 핵심 사실 92.7%(278/300), "
            "영어 근거 없는 답 5.5%(11/200), 같은 새 문항"
        ),
    },
    {
        "id": "pr29-raised-threshold-approx",
        "label": "PR #29 문턱 상향 시 (약 80% / 약 2%)",
        "chart_label": "PR #29 추정(약) 80% / 2%",
        "status": "estimated",
        "coverage": 0.80,
        "hallucination_rate": 0.02,
        "counts": None,
        "source": (
            "PR #29 실측 문서: '기준을 올려 2%로 낮추면 핵심 사실이 약 80%로 떨어진다' — 임계값·원자료 미보존 추정치"
        ),
    },
]

PR29_NOTES = [
    "참고 점의 두 값은 서로 다른 문항으로 잰 초기값(87.7% / 7%)이 아니라 같은 새 문항 기준입니다.",
    "문턱 상향 점(약 80% / 약 2%)은 estimated이며 원자료가 없어 곡선이 아니라 점으로만 표시합니다.",
]


class CurveInputError(ValueError):
    """입력 items나 옵션을 그대로 쓸 수 없을 때(종료 코드 2)."""


# ---------------------------------------------------------------- 입력


def _read_items(path: Path) -> list[Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise CurveInputError(f"파일을 찾을 수 없어요: {path}") from exc
    except OSError as exc:
        raise CurveInputError(f"파일을 읽을 수 없어요: {path} ({exc})") from exc
    stripped = text.strip()
    if not stripped:
        raise CurveInputError(f"items 파일이 비어 있어요: {path}")
    try:
        whole = json.loads(stripped)
    except json.JSONDecodeError:
        rows: list[Any] = []
        for lineno, line in enumerate(stripped.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise CurveInputError(f"{path}:{lineno}: JSON을 읽을 수 없어요 ({exc.msg})") from exc
        return rows
    if isinstance(whole, list):
        return whole
    if isinstance(whole, dict):
        if isinstance(whole.get("items"), list):
            return list(whole["items"])
        return [whole]
    raise CurveInputError(f"{path}: items는 JSONL 또는 목록이어야 해요")


def load_items(path: Path) -> list[dict[str, Any]]:
    """items를 읽어 검증한다."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(_read_items(path), 1):
        if not isinstance(row, dict):
            raise CurveInputError(f"{path} #{index}: 한 항목은 JSON 객체여야 해요")
        qid = row.get("id")
        if isinstance(qid, bool) or not isinstance(qid, (str, int)) or not str(qid).strip():
            raise CurveInputError(f"{path} #{index}: id가 필요해요")
        qid_str = str(qid).strip()
        if qid_str in seen:
            raise CurveInputError(f"{path} #{index}: id가 중복돼요: {qid_str}")
        seen.add(qid_str)
        score = row.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0.0 <= float(score) <= 1.0:
            raise CurveInputError(f"{path} #{index} ({qid_str}): score는 0~1 숫자여야 해요")
        trap = row.get("trap")
        if not isinstance(trap, bool):
            raise CurveInputError(f"{path} #{index} ({qid_str}): trap은 true 또는 false여야 해요")
        correct = row.get("correct")
        if not trap and not isinstance(correct, bool):
            raise CurveInputError(f"{path} #{index} ({qid_str}): 답변 가능 문항은 correct(true/false)가 필요해요")
        items.append(
            {"id": qid_str, "score": float(score), "trap": trap, "correct": bool(correct) if not trap else False}
        )
    if not items:
        raise CurveInputError(f"items가 비어 있어요: {path}")
    return items


def parse_thresholds(spec: str | None, step: float) -> list[float]:
    """문턱 목록을 만든다. 기본은 0→1 균등 간격."""
    if spec:
        try:
            values = sorted({round(float(part.strip()), 6) for part in spec.split(",") if part.strip()})
        except ValueError as exc:
            raise CurveInputError(f"--thresholds를 숫자 목록으로 읽을 수 없어요: {spec!r}") from exc
        if not values or any(not 0.0 <= v <= 1.0 for v in values):
            raise CurveInputError("--thresholds 값은 0~1 사이여야 해요")
        return values
    if not 0.0 < step <= 1.0:
        raise CurveInputError("--step은 0보다 크고 1 이하여야 해요")
    count = max(1, round(1.0 / step))
    return [round(i / count, 6) for i in range(count + 1)]


# ---------------------------------------------------------------- 계산


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def sweep(items: list[dict[str, Any]], thresholds: list[float]) -> list[dict[str, Any]]:
    """문턱마다 지표를 계산한다. score >= threshold이면 답한다."""
    answerable = [i for i in items if not i["trap"]]
    traps = [i for i in items if i["trap"]]
    total = len(items)
    rows: list[dict[str, Any]] = []
    for threshold in thresholds:
        answered_answerable = [i for i in answerable if i["score"] >= threshold]
        answered_traps = [i for i in traps if i["score"] >= threshold]
        correct_answerable = sum(1 for i in answered_answerable if i["correct"])
        traps_abstained = len(traps) - len(answered_traps)
        answered = len(answered_answerable) + len(answered_traps)
        rows.append(
            {
                "threshold": threshold,
                "answerable": len(answerable),
                "answerable_answered": len(answered_answerable),
                "answerable_correct": correct_answerable,
                "traps": len(traps),
                "traps_answered": len(answered_traps),
                "traps_abstained": traps_abstained,
                "answered": answered,
                "abstained": total - answered,
                "coverage": _ratio(len(answered_answerable), len(answerable)),
                "hallucination_rate": _ratio(len(answered_traps), len(traps)),
                "false_abstention_rate": _ratio(len(answerable) - len(answered_answerable), len(answerable)),
                "answerable_accuracy": _ratio(correct_answerable, len(answered_answerable)),
                "overall_accuracy": _ratio(correct_answerable + traps_abstained, total),
            }
        )
    return rows


def pick_operating_point(curve: list[dict[str, Any]], target: float) -> dict[str, Any] | None:
    """환각률 <= target을 지키는 행 중 답변율(coverage)이 가장 높은 것. 동률이면 문턱이 낮은 쪽."""
    candidates = [
        row
        for row in curve
        if row["hallucination_rate"] is not None
        and row["coverage"] is not None
        and row["hallucination_rate"] <= target + 1e-9
    ]
    if not candidates:
        return None
    best = max(candidates, key=lambda r: (r["coverage"], -r["threshold"]))
    return {
        "target_hallucination_rate": target,
        "threshold": best["threshold"],
        "coverage": best["coverage"],
        "hallucination_rate": best["hallucination_rate"],
        "answerable_accuracy": best["answerable_accuracy"],
        "overall_accuracy": best["overall_accuracy"],
    }


# ---------------------------------------------------------------- 출력


def pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def to_csv(curve: list[dict[str, Any]]) -> str:
    """CSV. 미측정(null)은 빈 칸으로 둔다(0으로 채우지 않음)."""
    columns = [
        "threshold",
        "coverage",
        "hallucination_rate",
        "answerable_accuracy",
        "overall_accuracy",
        "false_abstention_rate",
        "answered",
        "abstained",
        "answerable",
        "answerable_answered",
        "answerable_correct",
        "traps",
        "traps_answered",
        "traps_abstained",
    ]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in curve:
        writer.writerow(["" if row[c] is None else row[c] for c in columns])
    return buffer.getvalue()


def _point_counts(point: dict[str, Any]) -> tuple[str, str]:
    counts = point.get("counts")
    prefix = "약 " if point["status"] == "estimated" else ""
    if not isinstance(counts, dict):
        return f"{prefix}{pct(point['coverage'])}", f"{prefix}{pct(point['hallucination_rate'])}"
    cov = counts.get("coverage") or {}
    hal = counts.get("hallucination_rate") or {}
    cov_text = f"{cov['numerator']}/{cov['denominator']}" if cov else "—"
    hal_text = f"{hal['numerator']}/{hal['denominator']}" if hal else "—"
    return f"{prefix}{pct(point['coverage'])} ({cov_text})", f"{prefix}{pct(point['hallucination_rate'])} ({hal_text})"


def to_markdown(report: dict[str, Any]) -> str:
    """Markdown 표. 실측/추정/합성 라벨을 숨기지 않는다."""
    lines = [f"### Abstention Tax Curve — {report['label']}", ""]
    status = report["status"]
    lines.append(f"- 데이터 성격(status): `{status}` — {PROVENANCE_NOTES.get(status, status)}")
    if report["items"] is not None:
        info = report["items"]
        lines.append(
            f"- 문항 {info['total']}개 (답변 가능 {info['answerable']} · 함정 {info['traps']}) · "
            f"문턱 {len(report['curve'])}개 · `score ≥ 문턱`이면 답변"
        )
    lines.append("")
    if report["curve"]:
        op = report.get("operating_point")
        op_threshold = op["threshold"] if isinstance(op, dict) else None
        lines += [
            "| 문턱 | 답변율 coverage | 환각률 hallucination_rate | 답한 것 중 정답 | 전체 정답 처리 | 답변 | 기권 |",
            "|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in report["curve"]:
            mark = "▶ " if op_threshold is not None and row["threshold"] == op_threshold else ""
            agree = pct(row["answerable_accuracy"])
            lines.append(
                f"| {mark}{row['threshold']:.2f} | {pct(row['coverage'])} | {pct(row['hallucination_rate'])} | "
                f"{agree} | {pct(row['overall_accuracy'])} | {row['answered']} | {row['abstained']} |"
            )
        if isinstance(op, dict):
            detail = (
                f"답변율 {pct(op['coverage'])}, 환각률 {pct(op['hallucination_rate'])}, "
                f"전체 정답 처리 {pct(op['overall_accuracy'])}"
            )
            lines += [
                "",
                f"▶ 운영점: 환각률 {pct(op['target_hallucination_rate'])} 이하를 지키는 문턱 "
                f"**{op['threshold']:.2f}** — {detail}",
            ]
        elif report.get("operating_point_note"):
            lines += ["", f"- {report['operating_point_note']}"]
        lines.append("")
    else:
        lines += ["(items 없이 참고 데이터 점만 출력했습니다.)", ""]

    lines += [
        "### 참고 데이터 점 — PR #29 (실측과 추정을 분리)",
        "",
        "| 점 | 상태 | 답변율 coverage | 환각률 hallucination_rate | 근거 |",
        "|---|---|---:|---:|---|",
    ]
    for point in report["reference_points"]:
        cov_text, hal_text = _point_counts(point)
        status_text = "**measured (실측)**" if point["status"] == "measured" else "*estimated (추정)*"
        lines.append(f"| {point['label']} | {status_text} | {cov_text} | {hal_text} | {point['source']} |")
    lines += ["", "참고:", *[f"- {note}" for note in report["notes"]], ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- SVG


def _el(name: str, text: str | None = None, **attrs: Any) -> str:
    """SVG 요소 하나를 문자열로 만든다. 속성 이름의 _는 -로 바꾼다."""
    quote = {chr(34): "&quot;"}
    rendered = "".join(
        f' {key.rstrip("_").replace("_", "-")}="{escape(str(value), quote)}"' for key, value in attrs.items()
    )
    if text is None:
        return f"<{name}{rendered}/>"
    return f"<{name}{rendered}>{text}</{name}>"


def _svg_curve(report: dict[str, Any]) -> str:
    """coverage(x) vs hallucination_rate(y) 곡선 SVG. 결정적(타임스탬프 없음) 출력."""
    width, height = 720, 440
    left, right, top, bottom = 68, 28, 58, 60
    plot_w = width - left - right
    plot_h = height - top - bottom

    def x_at(coverage: float) -> float:
        return left + coverage * plot_w

    def y_at(hallucination: float) -> float:
        return top + (1.0 - hallucination) * plot_h

    title = f"Abstention Tax Curve — {report['label']}"
    status = report["status"]
    font = "Pretendard, Noto Sans KR, Apple SD Gothic Neo, Malgun Gothic, system-ui, sans-serif"
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" font-family="{font}">',
        _el("title", escape(title)),
        _el("rect", width=width, height=height, fill="#ffffff"),
        _el("text", escape(title), x=left, y=26, font_size=16, font_weight=700, fill="#111827"),
        _el(
            "text",
            f"데이터 성격: {escape(status)} · 오프라인 계산 · 유료 API 0건",
            x=left,
            y=44,
            font_size=11,
            fill="#4b5563",
        ),
    ]
    # 격자·눈금 (20% 간격)
    for i in range(6):
        frac = i / 5
        tick = f"{int(round(frac * 100))}%"
        gx, gy = x_at(frac), y_at(frac)
        parts += [
            _el("line", x1=f"{gx:.1f}", y1=top, x2=f"{gx:.1f}", y2=top + plot_h, stroke="#e5e7eb", stroke_width=1),
            _el("line", x1=left, y1=f"{gy:.1f}", x2=left + plot_w, y2=f"{gy:.1f}", stroke="#e5e7eb", stroke_width=1),
            _el("text", tick, x=f"{gx:.1f}", y=top + plot_h + 16, font_size=10, fill="#6b7280", text_anchor="middle"),
            _el("text", tick, x=left - 8, y=f"{gy + 3:.1f}", font_size=10, fill="#6b7280", text_anchor="end"),
        ]
    mid_y = top + plot_h / 2
    parts += [
        _el("rect", x=left, y=top, width=plot_w, height=plot_h, fill="none", stroke="#9ca3af", stroke_width=1),
        _el(
            "text",
            "답변율 coverage (답할 수 있는 문항 중 실제로 답한 비율)",
            x=f"{left + plot_w / 2:.1f}",
            y=height - 14,
            font_size=12,
            fill="#111827",
            text_anchor="middle",
        ),
        _el(
            "text",
            "환각률 hallucination_rate (함정 문항에 답한 비율)",
            x=16,
            y=f"{mid_y:.1f}",
            font_size=12,
            fill="#111827",
            text_anchor="middle",
            transform=f"rotate(-90 16 {mid_y:.1f})",
        ),
    ]

    operating = report.get("operating_point") or {}
    points = [
        (x_at(r["coverage"]), y_at(r["hallucination_rate"]), r)
        for r in report["curve"]
        if r["coverage"] is not None and r["hallucination_rate"] is not None
    ]
    if points:
        coords = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in points)
        parts.append(
            _el(
                "polyline",
                points=coords,
                fill="none",
                stroke="#2563eb",
                stroke_width=2.5,
                stroke_linejoin="round",
                stroke_linecap="round",
            )
        )
        for x, y, row in points:
            tip = (
                f"문턱 {row['threshold']:.2f} · 답변율 {pct(row['coverage'])} · "
                f"환각률 {pct(row['hallucination_rate'])} · 전체 정답 처리 {pct(row['overall_accuracy'])}"
            )
            is_operating = row["threshold"] == operating.get("threshold")
            parts.append(
                _el(
                    "circle",
                    _el("title", escape(tip)),
                    cx=f"{x:.1f}",
                    cy=f"{y:.1f}",
                    r=4.5 if is_operating else 2.5,
                    fill="#dc2626" if is_operating else "#2563eb",
                )
            )

    # 참고 데이터 점: measured=채운 초록 원, estimated=점선 테두리 주황 원
    for point in report["reference_points"]:
        px, py = x_at(point["coverage"]), y_at(point["hallucination_rate"])
        tip = (
            f"{point['label']} — 답변율 {pct(point['coverage'])} · "
            f"환각률 {pct(point['hallucination_rate'])} ({point['status']})"
        )
        if point["status"] == "measured":
            marker = _el(
                "circle",
                _el("title", escape(tip)),
                cx=f"{px:.1f}",
                cy=f"{py:.1f}",
                r=6,
                fill="#15803d",
                stroke="#ffffff",
                stroke_width=1.5,
            )
        else:
            marker = _el(
                "circle",
                _el("title", escape(tip)),
                cx=f"{px:.1f}",
                cy=f"{py:.1f}",
                r=6,
                fill="none",
                stroke="#b45309",
                stroke_width=2,
                stroke_dasharray="3 2",
            )
        parts.append(marker)
        anchor = "end" if px > left + plot_w * 0.6 else "start"
        dx = -10 if anchor == "end" else 10
        # measured는 점 위, estimated는 점 아래에 둔다(서로 겹치지 않게)
        label_y = py - 9 if point["status"] == "measured" else py + 4
        parts.append(
            _el(
                "text",
                escape(point.get("chart_label") or point["label"]),
                x=f"{px + dx:.1f}",
                y=f"{label_y:.1f}",
                font_size=11,
                fill="#111827",
                text_anchor=anchor,
            )
        )

    # 범례
    lx, ly = left + 12, top + 14
    parts += [
        _el("line", x1=lx, y1=ly, x2=lx + 22, y2=ly, stroke="#2563eb", stroke_width=2.5),
        _el("text", "items 곡선 (문턱 스윕)", x=lx + 28, y=ly + 4, font_size=11, fill="#111827"),
        _el("circle", cx=lx + 11, cy=ly + 20, r=5, fill="#15803d"),
        _el("text", "measured 참고 점", x=lx + 28, y=ly + 24, font_size=11, fill="#111827"),
        _el(
            "circle", cx=lx + 11, cy=ly + 40, r=5, fill="none", stroke="#b45309", stroke_width=2, stroke_dasharray="3 2"
        ),
        _el("text", "estimated 참고 점 (약)", x=lx + 28, y=ly + 44, font_size=11, fill="#111827"),
    ]
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------- 조립·CLI


def build_report(
    items: list[dict[str, Any]] | None,
    thresholds: list[float],
    *,
    label: str,
    status: str,
    source: str | None = None,
    target_hallucination: float | None = None,
) -> dict[str, Any]:
    """곡선 보고서 딕셔너리를 만든다."""
    if status not in PROVENANCE_STATUSES:
        raise CurveInputError(f"--status는 {', '.join(PROVENANCE_STATUSES)} 중 하나여야 해요")
    curve = sweep(items, thresholds) if items is not None else []
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "status": status,
        "status_note": PROVENANCE_NOTES[status],
        "source": source,
        "items": None
        if items is None
        else {
            "total": len(items),
            "answerable": sum(1 for i in items if not i["trap"]),
            "traps": sum(1 for i in items if i["trap"]),
        },
        "thresholds": thresholds if items is not None else [],
        "curve": curve,
        "geometry": {
            "x": "coverage = 답변 가능 문항 중 답한 비율",
            "y": "hallucination_rate = 함정 문항 중 답한 비율",
            "threshold_rule": "score >= threshold이면 답변",
        },
        "reference_points": PR29_REFERENCE_POINTS,
        "notes": PR29_NOTES,
    }
    if target_hallucination is not None:
        if not 0.0 <= target_hallucination <= 1.0:
            raise CurveInputError("--target-hallucination은 0~1 사이여야 해요")
        report["operating_point"] = pick_operating_point(curve, target_hallucination) if curve else None
        if curve and report["operating_point"] is None:
            report["operating_point_note"] = (
                f"환각률 {pct(target_hallucination)} 이하를 만족하는 문턱이 이 스윕에 없어요"
            )
    return report


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="abstention_tax_curve.py",
        description=(
            "점수/정답/함정 목록으로 문턱을 쓸어 답변율(coverage) vs 환각률(hallucination_rate) "
            "곡선을 만든다(오프라인)."
        ),
    )
    parser.add_argument("--items", type=Path, default=None, help="문항 JSONL/JSON: {id, score, trap, correct}")
    parser.add_argument("--label", default="abstention tax curve", help="제목·파일에 쓸 이름")
    parser.add_argument(
        "--status", choices=PROVENANCE_STATUSES, default="unspecified", help="데이터 성격 라벨(기본 unspecified)"
    )
    parser.add_argument("--source", default=None, help="데이터 출처 한 줄(선택)")
    parser.add_argument("--thresholds", default=None, help="쉼표로 구분한 문턱 목록. 예: 0.3,0.5,0.7 (기본은 --step)")
    parser.add_argument("--step", type=float, default=0.05, help="기본 문턱 간격(0→1, 기본 0.05)")
    parser.add_argument(
        "--target-hallucination", type=float, default=None, help="이 환각률(0~1) 이하를 지키는 운영점 계산"
    )
    parser.add_argument("--reference-only", action="store_true", help="items 없이 PR #29 참고 점만 출력")
    parser.add_argument("--out-json", "--json", dest="out_json", type=Path, default=None, help="곡선 데이터 JSON 경로")
    parser.add_argument("--out-csv", "--csv", dest="out_csv", type=Path, default=None, help="곡선 데이터 CSV 경로")
    parser.add_argument("--out-svg", "--svg", dest="out_svg", type=Path, default=None, help="곡선 SVG 경로")
    parser.add_argument(
        "--out-md", "--markdown", "--md", dest="out_md", type=Path, default=None, help="Markdown 표 경로"
    )
    parser.add_argument("--quiet", action="store_true", help="표준 출력에 Markdown을 찍지 않는다")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    args = _build_parser().parse_args(argv)
    try:
        items = None if args.reference_only else (load_items(args.items) if args.items is not None else None)
        thresholds = parse_thresholds(args.thresholds, args.step) if items is not None else []
        report = build_report(
            items,
            thresholds,
            label=args.label,
            status=args.status,
            source=args.source,
            target_hallucination=args.target_hallucination,
        )
    except CurveInputError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return EXIT_INPUT

    markdown = to_markdown(report)
    svg = _svg_curve(report)
    if args.out_json is not None:
        _write(args.out_json, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.out_csv is not None:
        _write(args.out_csv, to_csv(report["curve"]))
    if args.out_svg is not None:
        _write(args.out_svg, svg)
    if args.out_md is not None:
        _write(args.out_md, markdown)
    if not args.quiet:
        sys.stdout.write(markdown)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
