// 연구 기록 되살리기(P5-06)와 사람 검수(P5-05) API의 모양. null은 '기록 없음'이나 '미측정'이고 0이 아니다.
import type { ResearchListItem, ResearchSource, ResearchStatus } from "../../api/client";

export interface Reason { code: string; message?: string; evaluation_id?: string | null }
export interface SourceDocument { document_id: string | null; name: string | null; revision_id: string; seq: number | null; sha256: string | null; deleted: boolean }
export interface HistoryItem extends ResearchListItem {
  sources: { snapshot_id: string | null; seq: number | null; missing: boolean; total: number | null; deleted: number; deleted_names: (string | null)[] };
  dataset: { id: string; name: string; version: number; frozen: boolean } | null;
  failures: { total: number; failed: number; causes: Record<string, number> } | null;
  blockers: string[];
}
export interface MeasuredMetric { value: number | null; eligible: number | null; scored: number | null; failed: number | null; unsupported: number | null; excluded: number | null }
export interface Reproduction {
  code_sha256?: string; environment?: { app: string; python: string; system: string }; environment_sha256?: string; config_hash?: string; dataset_sha256?: string;
  prompt_sha256?: string; seed?: number | null; models?: { kind?: string; model_id?: string; revision?: string }[];
  evaluator?: { metric_def_version?: string | null; answer_rules_version?: number | string | null };
}
export interface Measured {
  evaluation_id: string; role: string; label: string | null; missing: boolean;
  version_seq?: number | null; split?: string | null; mode?: string; k?: number; total?: number; executed?: number;
  metrics?: Record<string, MeasuredMetric>; matches_record?: boolean | null; p95_ms?: number | null; cost?: number | null;
  result_sha256?: string | null; case_sha256?: string | null; snapshot_id?: string; reproduction?: Reproduction | null;
}
export interface RerunPair { role: string; original: string; again: string; status: "running" | "done" | "failed" | "missing"; same: boolean | null; changed_cases: string[] | null; cases?: number; same_code?: boolean | null }
export interface Replay {
  id: string; kind: ResearchListItem["kind"]; status: ResearchStatus; reason: string | null; purpose: string | null; source: ResearchSource;
  created_at: string; ended_at: string | null;
  sources: { snapshot_id: string | null; seq: number | null; missing: boolean; total: number | null; deleted: number; documents: SourceDocument[] };
  dataset: HistoryItem["dataset"];
  pair: { baseline?: string; candidate?: string };
  primary_metric: string | null;
  evaluations: Measured[];
  regressions: { compared: number; worsened: number; improved: number; invalid: number; cases: { case_id: string; seq: number; question: string | null; metrics: { metric: string; before: number | null; after: number | null }[] }[] } | null;
  cost: { planner: { model_calls: number; external_calls: number; cost: number | null }; evaluations: number | null; evaluations_counted: number };
  limits: Record<string, number> | null;
  caveats: string[];
  reproduce: { possible: boolean; blockers: Reason[]; notes: string[]; command: string | null };
  reruns: { at: string; pairs: RerunPair[] }[];
}
export type ReviewKind = "study" | "rehearsal";
export interface ReviewScore {
  created_at: string | null; forms: string[]; raters: number; planned_raters: number; absent_raters: number; tasks: number; responses: number; missing: number;
  single_rated: number; unrated: number; agreement: { tasks: number; exact: number | null; alpha: number | null };
  systems: { system: string; answers: number; rated: number; mean: number | null }[];
}
export interface Review { available: boolean; reason: string | null; preview?: { answers: number; hidden: Record<string, number>; no_answer: Record<string, number> }; study: ReviewScore; rehearsal: ReviewScore }
