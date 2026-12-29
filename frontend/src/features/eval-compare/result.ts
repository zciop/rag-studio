// 화면 18·19의 응답 타입과 공통 문구 — backend application/eval_result.py와 같은 모양.
import type { Tone } from "../../components/ui";
import { tx } from "../../i18n/tx";

export type Outcome = "right" | "mixed" | "wrong" | "answered" | "held" | "refused" | "unsupported" | "failed";
export type Counts = Record<Outcome, number>;

interface Side { id: string; outcome: Outcome | null; score: number | null }
export interface CaseChange { case_id: string; seq: number; before: Side; after: Side }

export interface PairedResult {
  primary_metric: string;
  total: number;
  counts: { before: Counts; after: Counts } | null;
  scores: { n: number; before: number; after: number; diff: number };
  ci95: [number, number] | null;
  p95_ms: { before: number | null; after: number | null };
  cost: { before: number | null; after: number | null };
  decision: string;
  reasons: { code: string; count: number }[];
  small_sample: boolean;
  changes: CaseChange[];
}

export interface EasyResultData {
  evaluation_id: string;
  status: "measured" | "partial" | "unmeasured";
  total: number;
  graded: number;
  counts: Counts | null;
  correct: number | null;
  small_sample: boolean;
  needed: number;
  wrong: { id: string; seq: number; outcome: Outcome; new: boolean | null }[];
  new_wrong: number | null;
  previous: { evaluation_id: string; same_setup: boolean; paired: PairedResult } | null;
}

export const OUTCOMES: { key: Outcome; tone: Tone; label: () => string }[] = [
  { key: "right", tone: "ok", label: () => tx("맞음") },
  { key: "refused", tone: "ok", label: () => tx("답이 없는 질문을 맞게 보류") },
  { key: "wrong", tone: "err", label: () => tx("틀림") },
  { key: "mixed", tone: "err", label: () => tx("다른 값이 섞임") },
  { key: "unsupported", tone: "err", label: () => tx("근거 없이 답함") },
  { key: "held", tone: "warn", label: () => tx("답할 수 있는데 보류") },
  { key: "failed", tone: "err", label: () => tx("실행 실패") },
  { key: "answered", tone: "neutral", label: () => tx("채점하지 못함") },
];
export const outcome = (key: Outcome | null) => OUTCOMES.find((x) => x.key === key);
export const caseNo = (seq: number) => `Q-${String(seq).padStart(3, "0")}`;
const signed = (n: number) => `${n > 0 ? "+" : ""}${n.toFixed(3)}`;

/** 개선 폭과 95% 구간. 표본이 적거나 구간이 0을 포함하면 나아졌다고 말하지 않는다. */
export function changeText(p: PairedResult): string {
  if (!p.scores.n || !p.ci95) return tx("채점된 문항이 없어 차이를 알 수 없어요.");
  const range = tx("{0} (95% 구간 {1} ~ {2}, {3}문항)", signed(p.scores.diff), signed(p.ci95[0]), signed(p.ci95[1]), p.scores.n);
  if (p.small_sample) return tx("{0} — 표본이 적어 나아졌는지 말할 수 없어요.", range);
  if (p.ci95[0] > 0) return tx("{0} — 점수가 올랐어요.", range);
  if (p.ci95[1] < 0) return tx("{0} — 점수가 내렸어요.", range);
  return tx("{0} — 차이가 우연일 수 있어요.", range);
}
