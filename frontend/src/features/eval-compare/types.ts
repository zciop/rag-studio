// A/B 비교 카드(eval-ab-compare-card-v1) 응답 타입 — backend rag_studio.runtime.eval_compare와 같은 모양.

import type { Condition } from "./PairedCard";
import type { PairedResult } from "./result";

export type Winner = "A" | "B" | "tie" | null;

export interface CompareRow {
  key: string;
  label: string;
  /** ratio | ms | usd | krw | mixed */
  unit: string;
  better: "higher" | "lower";
  a: number | null;
  b: number | null;
  delta: number | null;
  winner: Winner;
  a_currency?: string | null;
  b_currency?: string | null;
}

export interface CompareSection {
  key: string;
  title: string;
  rows: CompareRow[];
  winner: Winner;
  verdict: string;
}

export interface CompareRunMeta {
  label: string | null;
  id: string | null;
  n: number | null;
  mode: string | null;
  source: string | null;
  cost_basis: string | null;
}

export interface CompareCardData {
  schema_version: string;
  title: string;
  left: CompareRunMeta;
  right: CompareRunMeta;
  sections: CompareSection[];
  summary: {
    overall: Winner;
    line: string;
    sections: { key: string; title: string; winner: Winner; verdict: string }[];
  };
  warnings: string[];
  notes: string[];
}

export interface ComparePayload {
  card: CompareCardData;
  markdown: string;
}

/** 비교 API의 전체 응답. */
export interface CompareResult extends ComparePayload {
  comparable: boolean;
  conditions: Condition[];
  /** 조건이 다르거나 외부 대상이면 null */
  paired: PairedResult | null;
}
