// API 클라이언트. 응답 계약: 성공 { data } · 오류 { error: { code, message, stage, retryable, request_id, details } }

import type { Spec } from "../features/builder/types";
import { errorText, tx } from "../i18n/tx";

export interface ApiErrorBody {
  code: string;
  message: string;
  stage?: string | null;
  retryable: boolean;
  request_id: string;
  details?: Record<string, unknown> | null;
}

export class ApiError extends Error {
  readonly body: ApiErrorBody;
  readonly status: number;
  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.body = body;
  }
}

const NETWORK_MESSAGE = "백엔드에 연결하지 못했어요. rag-studio가 실행 중인지 확인하세요.";

export function csrfHeaders(): Record<string, string> {
  const token = document.cookie.split("; ").find((v) => v.startsWith("__Host-rs-csrf="))?.split("=")[1];
  const narrow = typeof window.matchMedia === "function" && window.matchMedia("(max-width: 767px)").matches;
  return { ...(token ? { "X-CSRF-Token": token } : {}), ...(narrow ? { "X-Rag-Read-Only": "1" } : {}) };
}

async function request<T>(method: string, path: string, body?: unknown, headers?: Record<string, string>): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, {
      method,
      headers: { ...csrfHeaders(), Accept: "application/json", ...(body !== undefined ? { "Content-Type": "application/json" } : {}), ...headers },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, { code: "NETWORK", message: NETWORK_MESSAGE, retryable: true, request_id: "-" });
  }
  const json = await res.json().catch(() => null);
  if (!res.ok) {
    const err = (json?.error as ApiErrorBody | undefined) ?? {
      code: "HTTP_ERROR",
      message: tx("요청이 실패했어요 ({0})", res.status),
      retryable: res.status >= 500,
      request_id: res.headers.get("X-Request-ID") ?? "-",
    };
    if (res.status === 401 && err.code === "AUTH_REQUIRED") window.dispatchEvent(new Event("rs-auth-required"));
    throw new ApiError(res.status, err);
  }
  return json.data as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown, headers?: Record<string, string>) => request<T>("POST", path, body ?? {}, headers),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  put: <T>(path: string, body: unknown, etag?: number) => request<T>("PUT", path, body, etag !== undefined ? { "If-Match": String(etag) } : undefined),
  del: <T>(path: string) => request<T>("DELETE", path),
};

/** 하위 호환: STEP 01 셸에서 쓰던 이름 */
export const apiGet = api.get;

export function errorMessage(e: unknown): string {
  return e instanceof ApiError ? errorText(e.body) : tx(NETWORK_MESSAGE);
}

// ---------------------------------------------------------------- 타입 (backend domain 모델과 같은 모양)

export interface Health {
  ok: boolean;
  mode: "local" | "vercel";
  db: string;
}

export interface SystemInfo {
  app_version: string;
  schema_version: number;
  mode: "local" | "vercel";
  python: string;
  os: string;
  db_dialect: string;
}

export type ProjectMode = "build" | "evaluate" | "template";
export type ProjectLanguage = "ko" | "en" | "mixed";

export interface Project {
  id: string;
  name: string;
  modes: ProjectMode[];
  language: ProjectLanguage;
  budget_limit: number;
  settings: Record<string, unknown>;
  is_sample: boolean;
  status: "active" | "archived" | "deleted";
  created_at: string;
  updated_at: string;
  archived_at: string | null;
  deleted_at: string | null;
}

export interface NameCheck {
  valid: boolean;
  duplicate: boolean;
  message: string | null;
}

export interface NextAction {
  kind: string;
  label: string;
  reason: string;
  href: string;
}

export interface StageStatus {
  key: "sources" | "pipeline" | "dataset" | "evaluation" | "export";
  label: string;
  status: "done" | "todo" | "unavailable";
  detail: string;
}

export interface ChangeSummary {
  comparable: boolean;
  sentence: string;
  metric: string | null;
  before: number | null;
  after: number | null;
  eligible_before: number | null;
  eligible_after: number | null;
  evaluation_ids: string[];
  conditions: Record<string, unknown> | null;
}

export interface Overview {
  project: Project;
  next_action: NextAction;
  change_summary: string;
  change: ChangeSummary;
  stages: StageStatus[];
  readiness: { key: string; label: string; status: "done" | "todo" | "unavailable"; detail: string; href: string }[];
  source_count: number;
  active_version: { id: string; seq: number; note: string | null; config_hash: string } | null;
  recent_jobs: { id: string; kind: string; status: JobStatus; created_at: string }[];
}

export interface GeneralSettings {
  ui_language: "ko" | "en";
  theme: "light" | "dark" | "system";
  term_order: "plain_first" | "term_first";
  default_project_language: ProjectLanguage;
  start_page: "continue" | "projects";
}

export interface BudgetSettings {
  app_limit: number;
  currency: "KRW";
  on_limit: "stop_save_partial";
  warn_ratio: number;
  krw_per_usd: number;
}

export interface SecuritySettings {
  external_transfer: "block" | "ask";
  log_scope: "codes_only" | "with_inputs";
  url_allowlist: string[];
  usage_stats: boolean;
  folder_roots: string[];
  local_programs: "block" | "ask";
  bind: string;
  bind_editable: boolean;
  mode: "local" | "vercel";
}

export interface Usage {
  month: string;
  total_cost_est: number;
  reserved_cost_est: number;
  unknown_reservations: number;
  is_estimate: boolean;
  calls: number;
  unpriced_calls: number;
  app_limit: number;
  warn_ratio: number;
  by_project: { project_id: string; name: string; calls: number; cost_est: number; unpriced_calls: number }[];
}

/** 추가 유료 호출을 막고 있는, 금액이 확인되지 않은 호출 */
export interface UnresolvedCall {
  id: string;
  project_id: string;
  provider: string;
  model: string;
  state: "unknown" | "reserved";
  estimate: number | null;
  created_at: string;
  error: string | null;
  request_id: string | null;
}

export async function apiUpload<T>(path: string, form: FormData): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, { method: "POST", body: form, headers: { Accept: "application/json" } });
  } catch {
    throw new ApiError(0, { code: "NETWORK", message: NETWORK_MESSAGE, retryable: true, request_id: "-" });
  }
  const json = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, json?.error ?? { code: "HTTP_ERROR", message: tx("업로드 실패 ({0})", res.status), retryable: true, request_id: "-" });
  return json.data as T;
}

// ---------------------------------------------------------------- STEP 03 자료·Job

export type ParseStatus = "pending" | "parsed" | "needs_ocr" | "error";

export interface Revision {
  id: string;
  seq: number;
  sha256: string;
  size: number;
  kind: "pdf" | "docx" | "txt" | "md" | "csv" | "json" | "xlsx" | "png" | "jpg" | "jpeg";
  parse_status: ParseStatus;
  parse_error: { code: string; message: string; pages?: number[] } | null;
  parser: string | null;
  page_count: number | null;
  char_count: number | null;
  block_count: number | null;
  parse_options: Record<string, unknown>;
  created_at: string;
}

export interface SourceDoc {
  id: string;
  name: string;
  revision_count: number;
  current_revision: Revision | null;
  origin?: { feed_id: string; provider: FeedProvider; origin: string; state: FeedItemState; fetched_at: string | null } | null;
  status: ParseStatus;
  created_at: string;
  updated_at: string;
}

export interface UploadResult {
  results: {
    name: string;
    status: "accepted" | "duplicate" | "rejected";
    document_id?: string;
    revision_id?: string;
    message?: string;
    error?: { code: string; message: string };
  }[];
  job_id: string | null;
}

export interface Locator {
  document_id: string;
  revision_id: string;
  page: number | null;
  char_start: number;
  char_end: number;
}

export interface Block {
  text: string;
  kind: string;
  page: number | null;
  meta: Record<string, unknown>;
  locator: Locator;
}

export interface ChunkItem {
  id: string;
  document_id: string;
  revision_id: string;
  seq: number;
  page: number | null;
  text: string;
  content_hash: string;
  locator: Locator;
}

export interface SnapshotInfo {
  id: string;
  seq: number;
  revision_ids: string[];
  chunk_config: { method: string; max_chars: number; overlap_chars: number; respect_pages: boolean };
  chunk_config_hash: string;
  content_hash: string;
  provenance_hash?: string | null;
  chunk_count: number;
  excluded: { revision_id: string; document_id?: string; reason: string }[];
  created_at: string;
}

export interface QualityIssueItem {
  id: string;
  document_id: string;
  document_name: string;
  revision_id: string;
  kind: string;
  severity: "warn" | "error";
  message: string;
  data: Record<string, unknown> | null;
  resolution: string | null;
}

export type JobStatus = "queued" | "running" | "succeeded" | "partial" | "failed" | "cancelled" | "interrupted";

export interface JobInfo {
  id: string;
  project_id: string;
  kind: string;
  status: JobStatus;
  params: Record<string, unknown>;
  progress_done: number;
  progress_total: number;
  failed_items: number;
  cancel_requested: boolean;
  error: { code: string; message: string; stage?: string; retryable?: boolean } | null;
  retry_of: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  heartbeat_at: string | null;
}

export interface JobEventItem {
  id: number;
  type: "progress" | "log" | "status" | "stage" | "result";
  message: string;
  data: Record<string, unknown> | null;
  created_at: string;
}

// ---------------------------------------------------------------- STEP 05 질의·실행 기록

export interface RunCitation {
  id: string;
  chunk_id: string;
  locator: Locator;
  /** 답 본문 [번호]와 같은 근거 번호. 이전 실행 기록에는 없다. */
  evidence_no?: number | null;
  /** 답을 뒷받침하는 원문 위치. 이전 실행 기록에는 없다. */
  support?: Locator[];
}

export interface RunStage {
  name: string;
  latency_ms: number;
  candidates: { chunk_id: string; rank: number; score: number; score_type: string }[];
}

export interface RunRecord {
  run_id: string;
  project_id: string;
  kind: string;
  target: string;
  config_hash: string;
  status: "succeeded" | "failed" | "timeout" | "partial" | "cancelled";
  question: string;
  answer: string | null;
  answer_status: "answered" | "abstained" | "error" | null;
  citations: RunCitation[];
  stages: RunStage[];
  latency_ms: number | null;
  tokens: { tokens_in: number; tokens_out: number } | null;
  cost: number | null;
  cost_is_estimate: boolean;
  error: ApiErrorBody | null;
}

export interface QueryResult {
  run: RunRecord;
  snapshot_id: string;
  index_id: string;
  mode: "answer" | "retrieve";
  notes: Record<string, unknown>[];
  generation: Record<string, unknown>;
  texts: Record<string, string>;
  /** 앞뒤 청크를 함께 읽은 근거의 전체 원문(대표 청크 ID 기준) */
  evidence_context?: Record<string, string>;
  group_id?: string | null;
  /** v6.1: 검색·재순위·게이트·검증·정리 5단계 실측 ms 타임라인. 측정하지 않은 단계는 null */
  stage_timings?: StageTiming[];
  quote_verification?: QuoteVerification;
  quote_verified?: boolean | null;
  evidence_dna?: EvidenceDna;
}

// ---------------------------------------------------------------- v6.1 Evidence DNA 영수증

export type TimelineKey = "retrieve" | "rerank" | "gate" | "verify" | "format";

export interface StageTiming {
  key: TimelineKey | string;
  duration_ms: number | null;
  measured: boolean;
  source: string;
  steps: number | null;
}

export interface QuoteMatchSpan {
  chunk_id: string;
  start: number;
  end: number;
  page?: number | null;
}

export interface QuoteCitationCheck {
  citation_id: string;
  chunk_id: string;
  evidence_no: number | null;
  checked_sentences: number;
  matched_sentences: number;
  quote: string | null;
  match_span: QuoteMatchSpan | null;
  quote_verified: boolean | null;
  machine_read?: boolean;
}

/** exact: 글자 일치 · paraphrased: 바꿔 씀(뜻은 확인 안 함) · numbers_missing: 근거에 없는 숫자 · mismatch: 원문에 없음 */
export type QuoteState = "exact" | "paraphrased" | "numbers_missing" | "mismatch" | "calculated";

export interface QuoteVerification {
  quote_verified: boolean | null;
  quote_state?: QuoteState | null;
  machine_read?: boolean;
  missing_numbers?: string[];
  checked: number;
  verified: number;
  checked_sentences: number;
  matched_sentences: number;
  unmatched_sentences?: string[];
  citations: QuoteCitationCheck[];
}

export interface CellReviewItem {
  address: string | null;
  sheet: string | null;
  field: string | null;
  reason: "unverified" | "low_confidence" | "no_confidence" | string | null;
  confidence: number | null;
}

export interface CellEvidenceSummary {
  total: number;
  verified: number;
  needs_human_review: number;
  usable: number;
  used_in_answer: number;
  unverified_used_in_answer: number;
  /** 다시 계산해 확인하지 않고 답에 쓴, Excel이 저장한 수식 결과 */
  stored_formula_used?: number;
  filled_formula_used?: number;
  /** 사람이 원본과 비교해 승인한 셀. 자동 확인(verified)과 따로 센다 */
  human_approved_used?: number;
  /** 답에 필요했지만 가렸거나, 그 때문에 답을 보류하게 한 셀 */
  review_in_answer?: number;
  review_items: CellReviewItem[];
}

export interface GateInfo {
  enabled: boolean;
  open: boolean | null;
  score: number | null;
  threshold: number | null;
  language: string | null;
  scored: boolean;
  best_index: number | null;
  reason: string | null;
  reader_sentence?: boolean;
  score_kind?: string;
  policy_model?: string;
}

export interface EvidenceDna {
  version: number;
  status: "verified" | "review_required" | "abstained" | "error" | "retrieve_only" | "no_answer" | "unverified" | string;
  gate: GateInfo;
  quote_verified: boolean | null;
  quote: QuoteVerification;
  cells: CellEvidenceSummary;
  abstain_reason: string | null;
  human_review: { required: boolean; reasons: string[] };
  notices?: string[];
  tokens: { input: number | null; output: number | null; measured: boolean; llm_called?: boolean };
  cost: { amount: number | null; measured: boolean; paid_call?: boolean };
  stage_total_ms: number | null;
}

export interface EvaluationEvidenceReceipt {
  cases: number;
  status: Record<string, number>;
  quote: { verified: number; unverified: number; not_checked: number };
  gate: { enabled: number; open: number; closed: number };
  human_review: { required: number; low_confidence_cells: number };
  unverified_cells_used_in_answer: number;
  traps: { total: number; abstained: number };
  tokens: { input: number; output: number };
  cost: { amount: number };
}

export interface CompareResult {
  group_id: string;
  same_snapshot: boolean;
  warning: string | null;
  results: ({ ok: true } & QueryResult | { ok: false; version_id: string; error: { code: string; message: string } })[];
}

export interface ProviderItem {
  id: string;
  kind: "ollama" | "openai_compat" | "anthropic";
  base_url: string;
  api_key_env: string | null;
  enabled: boolean;
}

export interface PriceItem {
  provider_kind: "openai_compat" | "anthropic";
  model: string;
  input_per_1k: number;
  output_per_1k: number;
  updated_at: string;
}

// ---------------------------------------------------------------- 평가셋 (STEP 06)

export type ReviewStatus = "draft" | "reviewed" | "excluded";
export type SplitName = "train" | "dev" | "test";

export interface DatasetInfo {
  id: string;
  name: string;
  version: number;
  frozen: boolean;
  parent_id: string | null;
  split_seed: number;
  split_policy?: "internal" | "official" | "documents";
  active_ai_jobs?: string[];
  generation_totals?: {requested:Record<string,number>;generated:Record<string,number>;missing:Record<string,number>};
  generation_history?: { audit_stale?: boolean; difficulty?: Record<string, "easy" | "medium" | "hard">; quality_flags?: Record<string,string[]>; bulk_reviewed?: string[]; quality_reviews?: Record<string,{support:string;context:string;reason:string}>; status?: string; error?: string; mode: string; model: string; sampled_chunks?: number; sample_ids: string[]; cost: number | null; created_at: string; by_type: Record<string, number> }[];
  created_at: string;
  frozen_at: string | null;
  case_count: number;
  review: Record<ReviewStatus, number>;
  splits: Record<SplitName, number>;
  final_test: { state: "none" | "unfrozen" | "ready" | "used" | "exposed"; evaluation_id: string | null; reserved_at: string | null };
  generated: number;
  no_gold: number;
}

export interface EvalCaseItem {
  id: string;
  dataset_id: string;
  seq: number;
  question: string;
  external_id?: string | null;
  source_split?: SplitName | null;
  answer_only?: boolean;
  answerable: boolean;
  gold_locators: Locator[];
  reference_answer: string | null;
  qtype: string | null;
  group_id: string | null;
  split: SplitName | null;
  origin: "human" | "generated" | "imported";
  review_status: ReviewStatus;
  exclude_reason: string | null;
  reviewed_at: string | null;
}

export interface LeakReport {
  group_leaks: Record<string, string[]>;
  similar_across_splits: { a: string; b: string; splits: string[] }[];
  leaks: number;
}

export interface ImportResult {
  added: number;
  missing_question_rows: number;
  unresolved_quotes: { row: number; doc: string; quote: string }[];
}

export interface GoldMapping {
  gold: Locator;
  status: "ok" | "remap_needed";
  chunks: { id: string; seq: number }[];
}

// ---------------------------------------------------------------- 평가 실행 (STEP 06)

export interface MetricResultInfo {
  metric_id: string;
  metric_def_version: string;
  k: number | null;
  value: number | null;
  n: number;
  eligible: number;
  scored: number;
  failed: number;
  unsupported: number;
  excluded: number;
  is_estimate?: boolean;
}

export interface MetricCatalogItem {
  id: string;
  family: "retrieval" | "answer" | "judge";
  available: boolean;
  reason?: string;
  is_estimate?: boolean;
}

export interface PreflightInfo {
  conditions: Record<string, unknown>;
  eligible_counts: {
    total: number;
    retrieval_eligible: number;
    retrieval_excluded: number;
    unanswerable: number;
    no_gold: number;
    answer_eligible: number;
    gold_remap_needed: number;
  };
  est_time_s: number;
  est_cost: number | null;
  blockers: { code: string; message: string }[];
}

export interface EvaluationListItem {
  id: string;
  dataset_id: string;
  split: string | null;
  target: string;
  mode: "retrieve" | "answer";
  k: number;
  job_id: string | null;
  executed: number;
  total: number;
  created_at: string;
  ended_at: string | null;
}

export interface TypeBreakdown {
  type: string;
  n: number;
  metrics: Record<string, MetricResultInfo>;
}

/** 질문 언어 → 정답 근거 언어 방향별 지표(GET …/breakdown?by=language). 언어는 자동 감지값이다. */
export interface LanguageGroup {
  query_language: string;
  evidence_language: string;
  direction: "same" | "cross" | "undetermined";
  n: number;
  metrics: Record<string, MetricResultInfo>;
}

export interface LanguageBreakdownInfo {
  groups: LanguageGroup[];
  n: number;
  labels: "DETECTED";
  language_rules_version: string;
  translation: boolean;
  external_calls: number;
  independent: boolean;
}

export interface EvaluationSummary {
  id: string;
  conditions: {
    dataset_id: string;
    dataset_version: number;
    split: string | null;
    target: string;
    config_hash: string;
    snapshot_id: string;
    mode: "retrieve" | "answer";
    k: number;
    metrics: string[];
    metric_def_version: string;
    revision_label?: string;
    repeat_of?: string | null;
    candidate_level?: "document";
  } | null;
  preflight_counts: PreflightInfo["eligible_counts"] | null;
  job_id: string | null;
  executed: number;
  total: number;
  partial: boolean;
  execution?: {
    remaining: number;
    eta_s: number | null;
    observed_cases: number;
    eta_is_estimate: boolean;
    cache_enabled: boolean;
    persistent_cache?: boolean;
    cache: { hits: number; misses: number; evictions: number };
  };
  final: boolean;
  external: boolean;
  cost: { settled_est: number; reserved_est: number; tracked_calls: number; max_cost: number | null; tracked: boolean };
  metrics: Record<string, MetricResultInfo>;
  failures: Record<string, { count: number; confirmed: number; label: string }>;
  latency_ms: { p50: number | null; p95: number | null };
  resources?: { peak_rss_mib: number | null; tokens_in: number | null; tokens_out: number | null; token_cases: number };
  human?: { rated: number; total: number; mean: number | null };
  crowd?: CrowdScores;
  by_type: TypeBreakdown[];
  by_turn?: { turn: number; n: number; metrics: Record<string, MetricResultInfo> }[];
  interpretation: { sentences: string[]; next_actions: string[] };
  generation_evidence?: { measured: number; retrieval_incomplete: number; generation_input_incomplete: number; complete: number };
  evidence_receipt?: EvaluationEvidenceReceipt;
  diagnostic_priorities?:{ cause: string; label: string; count: number; confirmed: number; case_result_ids: string[]; stages: string[]; strategy: string; action: string }[];
  comparable_with: string[];
  created_at: string;
  ended_at: string | null;
}

export interface Hypothesis {
  cause: string;
  label: string;
  strength: "strong" | "medium" | "weak";
  evidence: string;
}

export interface GoldVerdict {
  gold_index: number;
  ranks: Record<string, number | null>;
  lost_at: string | null;
  verdict: string;
  final_rank: number | null;
}

export interface CaseResultInfo {
  id: string;
  case_id: string;
  seq: number;
  run_id: string | null;
  failed: boolean;
  failure_reason: string | null;
  answer_status: string | null;
  candidates: { chunk_id: string; rank: number; locator: Locator }[];
  values: Record<string, { status: string; value: number | null; reason?: string | null }>;
  cause: string | null;
  cause_label: string | null;
  confirmed_cause: string | null;
  diagnosis: { human?: { score: number; note: string | null; at: string } | null; verdicts: GoldVerdict[]; hypotheses: Hypothesis[]; generation_evidence?: { gold: number; retrieved: number; supplied: number; missing_input_indices: number[]; status: "retrieval_incomplete" | "generation_input_incomplete" | "complete" } | null; evaluated_input?: { question?: string | null; answerable?: boolean | null } | null; evidence_dna?: EvidenceDna | null; stage_timings?: StageTiming[] | null; quote_verification?: QuoteVerification | null };
  note: string | null;
  latency_ms: number | null;
}

export interface CaseResultDetail extends CaseResultInfo {
  question: string | null;
  answerable: boolean | null;
  gold_locators: Locator[];
  reference_answer: string | null;
  answer: string | null;
  trace: { name: string; latency_ms: number; candidates: { chunk_id: string; rank: number }[] }[];
  prev_failure: string | null;
  next_failure: string | null;
}

// ---------------------------------------------------------------- v5 근거 비교·실패 분석

export interface RecoveredCell {
  char_start: number;
  address: string;
  part: string | null;
  page: number | null;
  sheet: string | null;
  row: string | null;
  field: string | null;
  value: string | null;
  unit: string | null;
  evidence_state: string;
  check: string | null;
  conflict: { kind?: string; read?: string | null; source?: string | null } | null;
  review: { decision: "approve" | "reject"; at: string; base_revision_id: string; base_seq: number } | null;
  group: "verified" | "approved" | "open" | "conflict" | "rejected";
  can_decide: boolean;
  locator: Locator;
}

export interface RegionItem {
  id: string;
  page: number;
  kind: string;
  bbox: number[];
  strength: string;
  reasons: string[];
  need: "layout" | "image";
  recovered: { reader: string; mode: string; verified: number; approved: number; held: number } | null;
}

export interface RecoveryReader {
  id: string;
  mode: string;
  model: string | null;
  external: boolean;
  blocker: { code: string; message: string } | null;
}

export interface RegionData {
  page_count: number;
  checked_pages: number;
  pages: { page: number; risk: "none" | "low" | "high" | "unknown"; regions: RegionItem[] }[];
  revision_id: string;
  current: boolean;
  readers: RecoveryReader[];
  run_mode: string | null;
  max_regions: number;
}

export interface RecoveryPreview {
  regions: string[];
  pages: number[];
  saved: number;
  calls: number;
  cost_max: number | null;
  external: boolean;
  personal: Record<string, number>;
  unreadable: number;
  blocker: { code: string; message: string } | null;
}

export interface RouteReason { code: string; values: Record<string, unknown> }

export interface RouteNeed { needed: boolean; instead: "chat" | "calculator" | "sheet" | "read" | null; result: string | null; reasons: RouteReason[] }

export interface RoutePlan {
  version: string;
  rag: RouteNeed;
  recommended: string;
  reasons: RouteReason[];
  architectures: { id: string; status: "ready" | "setup" | "not_needed" | "unsupported"; experimental: boolean; reasons: RouteReason[]; spec: Spec | null }[];
  model: {
    tier: "none" | "local";
    model: string | null;
    reasons: RouteReason[];
    upgrade: { suggested: boolean; model: string | null; status: "available" | "blocked"; blockers: string[]; reasons: RouteReason[] };
  };
  before: RouteReason[];
}

export interface CellReviewData {
  revision: Revision;
  current: boolean;
  base_revision_id: string | null;
  before: { revision_id: string; seq: number; parser: string | null; pages: Record<string, string> } | null;
  counts: { total: number; verified: number; open: number; conflict: number; rejected: number; approved: number };
  items: RecoveredCell[];
}

export type EvidenceChainItem = { chunk_id: string; missing: true } | {
  chunk_id: string;
  missing: false;
  source: { document_id: string; name: string; revision_id: string; revision_seq: number; current: boolean; deleted: boolean; sha256: string; page: number | null };
  parse: { parser: string | null; status: string; warnings: number; reviewed: boolean; recovery?: { region: string; kind: string | null; reader: string; mode: string }[] };
  structure: { blocks: Record<string, number>; cells: number; verified: number; approved: number; held: number };
  retrieval: Record<string, number | null>;
  context: number | null;
  locator: Locator;
};

export interface EvidenceChainData {
  run_id: string;
  question: string;
  config_hash: string | null;
  snapshot_id: string | null;
  focus: "cited" | "held" | "top" | "none";
  items: EvidenceChainItem[];
  claims: { text: string | null; kind: "calculated" | "quoted"; formula: string | null; support: { address?: string | null; locator?: Locator | null }[] }[];
  held: Record<string, unknown> | null;
  case: { evaluation_id: string; case_result_id: string } | null;
}

export type CaseOutcome = "right" | "mixed" | "wrong" | "held" | "error" | "unknown";
export interface CaseObservation { code: string; stage: string; ok: boolean | null; args: unknown[] }
type SettingChange = { node: string; path: string; from: unknown; to: unknown };

export interface CaseHypothesis {
  cause: string;
  label: string;
  strength: "strong" | "medium" | "weak";
  supports: string[];
  state: "confirmed" | "supported" | "running" | "refuted" | "inconclusive" | "untested";
  experiments: { id: string; changes: SettingChange[]; blocked: string | null }[];
}

export interface CaseMeasures {
  total: number;
  judged: number;
  right: number;
  wrong: number;
  held: number;
  error: number;
  unknown: number;
  accuracy: number | null;
  wrong_rate: number | null;
  held_rate: number | null;
  latency_ms: { p50: number | null; p95: number | null };
  peak_rss_mib: number | null;
  cost: number | null;
}

export interface CaseVerification {
  evaluation_id: string;
  cause: string | null;
  experiment: string | null;
  changes: SettingChange[];
  status: string;
  verdict: "supported" | "refuted" | "inconclusive" | "running";
  before?: CaseMeasures;
  after?: CaseMeasures;
  improved?: number;
  regressed?: number;
}

export interface FailureBreakdownData {
  outcomes: Record<CaseOutcome, number>;
  causes: Record<string, { count: number; confirmed: number }>;
  items: { id: string; seq: number; question: string; outcome: CaseOutcome; cause: string | null; confirmed_cause: string | null }[];
}

export interface CaseAnalysis {
  run_id: string | null;
  split: string;
  outcome: CaseOutcome;
  observations: CaseObservation[];
  hypotheses: CaseHypothesis[];
  verifications: CaseVerification[];
  reproductions: { run_id: string; at: string; same_answer: boolean | null; same_evidence: boolean | null; latency_ms: number | null; rules_changed: boolean | null }[];
}

export interface PipelineVersionInfo {
  id: string;
  seq: number;
  config_hash: string;
  note: string | null;
  created_at: string;
  active: boolean;
}

// ---------------------------------------------------------------- 실험 (STEP 07)

export interface ExperimentListItem {
  id: string;
  name: string;
  dataset_id: string;
  split: string | null;
  created_at: string;
  candidates: number;
}

export interface ExperimentAcceptance {
  min_quality: number;
  max_regression_ratio: number;
  max_p95_ms: number;
}

export interface AdoptionReason { code: string; count: number; cases?: string[]; values?: unknown }
/** 구성을 적용해도 되는지. 판정은 서버가 하고 화면은 보여 주기만 한다. */
export interface AdoptionVerdict {
  decision: "adopt" | "review" | "blocked" | "not_comparable" | "stale" | "unmeasured";
  improved: boolean;
  rejected: boolean;
  was_active: boolean;
  must_accept: string[];
  reasons: AdoptionReason[];
  stale: string[];
}
export interface AdoptionEvent {
  id: string;
  action: string;
  source: string;
  version_seq: number | null;
  previous_seq: number | null;
  detail: { verdict?: { decision: string; reasons?: (AdoptionReason | string)[] }; note?: string };
  created_at: string;
}

export interface ExperimentCandidate {
  changes?: SpecChange[];
  adoption?: AdoptionVerdict | null;
  reproduction?: { code_sha256: string; environment: { app: string; python: string; system: string }; [key: string]: unknown } | null;
  snapshot_id?: string;
  id: string;
  label: string;
  version_id: string;
  version_seq: number | null;
  evaluation_id: string;
  job_id: string | null;
  status: JobStatus | "unknown";
  error: { code: string; message: string } | null;
  executed: number;
  total: number;
  metrics: Record<string, MetricResultInfo>;
  latency_ms: { p50: number | null; p95: number | null };
  failures: number;
  runs: number;
  acceptance?: { passed: boolean; reasons: string[]; baseline_id: string | null; paired?: number; worsened?: number; improved?: number; regression_ratio?: number | null; quality?: number | null; p95_ms?: number | null };
}

export interface ExperimentSummary {
  acceptance?: ExperimentAcceptance | null;
  approval_locked?: boolean;
  approval?: { max_total: number; settled_est: number; reserved_est: number } | null;
  id: string;
  name: string;
  fixed: {
    dataset_id: string;
    dataset_version: number;
    split: string | null;
    snapshot_id: string;
    chunking_snapshots?: string[];
    mode: "retrieve" | "answer";
    k: number;
    metrics: string[];
    metric_def_version: string;
    limits: { timeout_s: number };
    seed: number;
  };
  primary_metric: string;
  candidates: ExperimentCandidate[];
  pareto: string[];
  /** 답변 규칙이 섞여 우수 후보를 표시하지 않을 때 후보별 규칙. 섞이지 않았으면 null. */
  mixed_answer_rules?: { label: string; version: string | null }[] | null;
  active_version_id: string | null;
  created_at: string;
}

/** 반사실 보고(v6 D04, counterfactual.v1). backend application/counterfactual.py와 같은 모양. */
export type CounterfactualTransition = "pass_pass" | "pass_fail" | "fail_pass" | "fail_fail";

export interface CounterfactualArm {
  candidate_id: string;
  label: string;
  version_id: string;
  evaluation_id: string;
  config_hash: string | null;
  rerun_of: string | null;
}

export interface CounterfactualField {
  field: string;
  role: "intervention" | "derived" | "fixed";
  status: "same" | "differs" | "unknown";
  baseline: unknown;
  candidate: unknown;
  confounder: boolean;
}

export interface CounterfactualConfounders {
  fields: CounterfactualField[];
  intervention: { config_same: boolean; spec_changes: SpecChange[] | null; variables: string[] };
  confounders: string[];
  unknown: string[];
}

export interface CounterfactualReport {
  schema_version: "counterfactual.v1";
  experiment_id: string;
  metric: string;
  baseline: CounterfactualArm;
  candidate: CounterfactualArm;
  paired: {
    n: number;
    transitions: Record<CounterfactualTransition, number>;
    flipped: number;
    pass_rate: { baseline: number | null; candidate: number | null; delta: number | null };
    metric: {
      name: string;
      n: number;
      baseline: number | null;
      candidate: number | null;
      delta: number | null;
      changed_cases: number;
      ci95: [number, number] | null;
      p_value: number | null;
      significant: boolean;
      small_sample: boolean;
      seed: number;
    };
    cases: {
      case_id: string;
      seq: number | null;
      transition: CounterfactualTransition;
      baseline: { passed: boolean; score: number | null };
      candidate: { passed: boolean; score: number | null };
      score_delta: number | null;
    }[];
  };
  negative_control: {
    run: boolean;
    status: "missing" | "incomplete" | "unpaired" | "passed" | "failed";
    arm: (CounterfactualArm & { kind: "rerun" | "same_config_version" }) | null;
    reasons?: string[];
    transitions?: Record<CounterfactualTransition, number>;
    flipped?: number;
    pass_rate_delta?: number | null;
    metric_delta?: number | null;
    changed_cases?: number;
    confounders?: CounterfactualConfounders;
  };
  confounders: CounterfactualConfounders;
  verdict: { controlled: boolean; evidence: boolean; adoptable: boolean; reasons: string[]; warnings: string[]; note: string };
}

export interface ExperimentCompare {
  metric: string;
  a: { id: string; label: string };
  b: { id: string; label: string };
  n: number;
  only_in_one: number;
  mean_a: number;
  mean_b: number;
  diff: number;
  ci95: [number, number];
  p_value: number;
  significant: boolean;
  verdict: string;
  small_sample: boolean;
  resamples: number;
  seed: number;
  counts: { improved: number; worsened: number; same: number };
  cases: { case_id: string; seq: number | null; question: string | null; a: number; b: number; change: "improved" | "worsened" | "same" }[];
}

// ---------------------------------------------------------------- 버전 비교 (P06)

export interface SpecChange {
  kind: "node_added" | "node_removed" | "type_changed" | "param_changed" | "edge_added" | "edge_removed" | "lane_changed";
  node: string;
  path?: string;
  a: unknown;
  b: unknown;
}

export interface VersionDiff {
  a: { id: string; seq: number; config_hash: string; note: string | null; created_at: string };
  b: { id: string; seq: number; config_hash: string; note: string | null; created_at: string };
  same_config: boolean;
  impact?: { scope: string; affected_nodes: string[]; requires_index: boolean; recommendation: string };
  changes: SpecChange[];
  results: {
    condition: { dataset_id: string; split: string | null; snapshot_id: string; k: number; metric_def_version: string; mode: string };
    a: { evaluation_id: string; metrics: Record<string, MetricResultInfo> };
    b: { evaluation_id: string; metrics: Record<string, MetricResultInfo> };
  }[];
  experiments: { id: string; name: string }[];
}

// ---------------------------------------------------------------- 내보내기 (STEP 08)

export interface ExportCheck {
  key: string;
  status: "ok" | "warn" | "fail" | "block";
  message: string;
}

export interface ExportPreview {
  conditions: { version_id: string; version_seq: number; config_hash: string; snapshot_id: string | null; index_id: string | null; data_policy: "index_only" | "include_text" };
  name: string;
  checks: ExportCheck[];
  blockers: { code: string; message: string }[];
  models: { node: string; embedder: string; license: string; download: boolean }[];
  dependencies: { name: string; version: string; license: string }[];
  files: string[];
  runtime?: ExportRuntime;
  contents?: ExportContents | null;
}

export interface ExportRuntime {
  package_format: string;
  studio_version: string;
  answer_rules_version: string;
  python: string;
  built_with_python: string;
}

export interface ExportContents {
  chunk_text: boolean;
  source_files: boolean;
  document_names: number;
  test_questions: number;
  api_keys: boolean;
  models: boolean;
}

export interface ExportSample {
  command: string;
  question: string;
  kind: "answer" | "search";
  result: string | null;
  count: number;
  documents: string[];
  python: string;
}

export interface ExportStep {
  key: string;
  label: string;
  status: "ok" | "warn" | "fail" | "pending" | "not_run" | "skipped";
  message?: string;
  detail?: string;
  seconds?: number;
  sample?: ExportSample;
  diffs?: { question: string; first_diff_rank: number; studio: string[]; export: string[] }[];
}

export interface ExportInfo {
  id: string;
  name: string;
  version_id: string;
  snapshot_id: string;
  index_id: string;
  options: { data_policy: "index_only" | "include_text"; consented: boolean };
  status: "queued" | "built" | "failed" | "verified" | "verify_failed";
  checks: ExportCheck[];
  manifest: { files: Record<string, string>; dependencies: { name: string; version: string; license: string }[]; fixture_questions: number; runtime?: ExportRuntime; contents?: ExportContents } | null;
  verification: { status: "not_run" | "running" | "passed" | "failed"; steps: ExportStep[]; failed_step?: string; verified_dir?: string };
  job_id: string | null;
  created_at: string;
}

export type ContractSplit = "train" | "dev" | "test";
export interface ContractCriterion {
  metric: string;
  op: ">=" | "<=";
  target: number;
  note: string;
}

export interface ProductContract {
  id: string;
  seq: number;
  content_hash: string;
  created_at: string;
  content: {
    purpose: string;
    users: string;
    materials: string;
    criteria: ContractCriterion[];
    snapshot: { snapshot_id: string; seq: number; content_hash: string; documents: number; chunks: number } | null;
    evaluation: {
      split: ContractSplit | null;
      mode: "retrieve" | "answer";
      k: number;
      metric_def_version: string;
      dataset: { dataset_id: string; name: string; version: number; digest: string; cases: number; official_ids: number; split_policy: string; splits: Record<ContractSplit, number> };
    } | null;
  };
}

export interface ProductContractDetail extends ProductContract {
  pins: { valid: boolean; problems: ("contract" | "snapshot" | "dataset" | "metric_definition")[] };
  judgement: {
    evaluation_id: string | null;
    version_id: string | null;
    is_active_version: boolean;
    criteria: (ContractCriterion & { value: number | null; n: number | null; is_estimate: boolean; status: "met" | "unmet" | "unmeasured" })[];
    counts: Record<"met" | "unmet" | "unmeasured", number>;
  };
}

export type SupportLevel = "supported" | "optional" | "experimental" | "unverified" | "unsupported";
interface CapabilityFacts {
  id: string;
  support: SupportLevel;
  source: { title: string | null; url: string | null };
  license: string | null;
  limits: { ko: string; en: string };
}
export interface Technique extends CapabilityFacts {
  label: string;
  fidelity: "standard" | "simplified" | "own";
  resources: ("cpu" | "model_download" | "local_llm" | "or_paid_api")[];
}
export interface ModelFacts extends CapabilityFacts {
  name: string;
  license_source: string | null;
  commercial_use: boolean | null;
  paid: boolean;
  resources: { download_mb?: number | null } & Record<string, unknown>;
  state: { installed: boolean | null; configured?: boolean; enabled?: boolean };
}
export interface Capabilities {
  checked_on: string;
  techniques: Technique[];
  not_supported: (CapabilityFacts & { name: string })[];
  models: ModelFacts[];
}

// ---------------------------------------------------------------- 연구 에이전트(P0-03)
/** engine: 실제 실행 · rules: 규칙 · mock: 고정 응답 · local/external: 모델 */
export type ResearchSource = "engine" | "rules" | "mock" | "local" | "external";
export type ResearchStage = "retrieval" | "generation" | "system" | "scoring" | "unknown";
export type ResearchStatus = "running" | "interrupted" | "failed" | "cancelled" | "completed" | "awaiting_approval" | "approved" | "rolled_back";
export type ResearchOutcome = "baseline" | "improved" | "rejected" | "unchanged" | "incomplete";

export interface ResearchPlanner {
  kind: "rules" | "mock" | "provider";
  provider_id?: string;
  source: ResearchSource;
  available: boolean;
  reason: "CAPABILITY_UNSUPPORTED" | "PROVIDER_DISABLED" | "EXTERNAL_BLOCKED" | null;
}
export interface ResearchPreflight {
  ready: boolean;
  blocker: { code: string; message: string } | null;
  source?: ResearchSource;
  sends?: string[];
  max_cost_estimate?: number;
  price_version?: string | null;
  dev_cases?: number;
  review_cases?: number;
  max_case_runs?: number;
  baseline?: "active" | "recommended";
}
export interface OptimizePreflight extends ResearchPreflight {
  stages?: { stage: string; candidates: string[] }[];
  warnings?: string[];
}
export interface ResearchPaired {
  metric: string;
  n: number;
  before: number;
  after: number;
  diff: number;
  ci95: [number, number];
  better: number;
  worse: number;
  small_sample: boolean;
}
export interface ResearchChange {
  op: "set" | "add_node" | "replace_node" | "remove_node";
  node: string;
  parameter?: string;
  before?: unknown;
  after?: unknown;
}
export interface ResearchHypothesis {
  id: string;
  round: number;
  source: ResearchSource;
  statement: string;
  stage: ResearchStage;
  basis: "observed" | "unobserved";
  cases: string[];
  changes: ResearchChange[];
  outcome: ResearchOutcome | "pending" | "invalid" | "untested";
  problem: string | null;
  evaluation_id?: string | null;
}
export type ResearchMetrics = Record<string, { value: number | null; eligible: number | null; failed: number | null }>;
export interface ResearchCandidate {
  version_id: string;
  label: string;
  hypothesis: string | null;
  diff: ResearchChange[];
  evaluation_id: string | null;
  outcome: ResearchOutcome;
  reasons: string[];
  metrics?: ResearchMetrics;
  p95_ms?: number | null;
  executed?: number;
  total?: number;
  context_chars?: number | null;
  paired?: ResearchPaired;
}
export interface ResearchRound {
  stage?: string;
  experiment_id: string;
  name: string;
  primary_metric: string;
  accepted_version_id: string | null;
  candidates: ResearchCandidate[];
}
export interface ResearchEvidence {
  external: boolean;
  total: number;
  failed: number;
  by_stage: Partial<Record<ResearchStage, number>>;
  by_cause: Record<string, number>;
  cases: { ref: string; case_id: string; seq: number; question: string; stage: ResearchStage; cause_label: string | null; note: string | null }[];
}
export interface ResearchReview {
  passed: boolean;
  reasons: string[];
  cases: number;
  baseline: { evaluation_id: string; metrics: ResearchMetrics; p95_ms: number | null; peak_rss_mib?: number | null; context_chars?: number | null };
  candidate: { evaluation_id: string; metrics: ResearchMetrics; p95_ms: number | null; peak_rss_mib?: number | null; context_chars?: number | null };
  paired?: ResearchPaired;
  answers?: { before: number; after: number; lost: string[] };
}
export interface ResearchStep {
  seq: number;
  kind: string;
  source: ResearchSource;
  detail: Record<string, unknown>;
  model: { source: ResearchSource; used: boolean; error: { code: string; message: string } | null; calls: { sent: boolean }[] } | null;
  created_at: string;
}
export interface ResearchListItem {
  id: string;
  kind: "improve" | "diagnose" | "optimize";
  status: ResearchStatus;
  reason: string | null;
  phase: string | null;
  purpose: string;
  source: ResearchSource;
  model: string | null;
  created_at: string;
  ended_at: string | null;
}
export interface ResearchRun extends ResearchListItem {
  dev_cases: number | null;
  review_cases: number | null;
  source_version_id: string | null;
  used_evaluations: number | null;
  rounds: ResearchRound[] | null;
  hypotheses: ResearchHypothesis[] | null;
  recommended_version_id: string | null;
  recommended_diff: ResearchChange[] | null;
  review: ResearchReview | null;
  pareto?: string[] | null;
  pins_snapshot?: boolean;
  sources_changed?: boolean;
  adoption: { status: "active" | "rolled_back"; previous_version_id: string | null; active_version_id: string } | null;
  deadline_at: string | null;
  usage: { model_calls: number; external_calls: number; tokens_in: number | null; tokens_out: number | null; cost: number | null };
  steps: ResearchStep[];
}

// ---------------------------------------------------------------- P1-02 외부 자료 · 여러 명의 평가 · 실행 기록

export type FeedProvider = "folder" | "web" | "tavily" | "composio";
export type FeedItemState = "pending" | "current" | "missing" | "removed" | "error";
export type FeedChangeKind = "new" | "changed" | "returned" | "reverted" | "missing" | "error";
export type FeedOutcome = "new" | "changed" | "duplicate" | "returned" | "reverted" | "unchanged" | "missing" | "removed" | "error";

export interface Feed {
  id: string;
  provider: FeedProvider;
  name: string;
  config: { folder?: string; urls?: string[]; connected_account_id?: string };
  status: "active" | "disconnected" | "permission";
  external: boolean;
  uses_credits: boolean;
  last_sync: { ended_at: string; counts: Partial<Record<FeedOutcome, number>>; error: { code: string; message: string } | null } | null;
  items: Partial<Record<FeedItemState, number>>;
  job_id: string | null;
}

export interface FeedDetail extends Feed {
  entries: { id: string; origin: string; title: string | null; sha256: string | null; document_id: string | null; state: FeedItemState; error: { code: string; message: string } | null; fetched_at: string | null }[];
  changes: { id: string; origin: string | null; kind: FeedChangeKind; created_at: string }[];
}

export interface CrowdScores {
  rated: number;
  total: number;
  mean: number | null;
  agreement: number | null;
  single_rater: number;
}

export interface CrowdPreview {
  tasks: number;
  skipped: number;
  hidden: Record<string, number>;
  rows: Record<string, string>[];
  sha256: string;
}

export interface TracePreview {
  questions: number;
  runs: number;
  include_text: boolean;
  hidden: Record<string, number>;
  sample: Record<string, unknown>[];
  sha256: string;
}

// ---------------------------------------------------------------- P4-01~03 자동 분석·구성·평가

export interface SourceAnalysis {
  inputs: { total: number; included: number; pending: number; excluded: number; by_state: Record<string, number> };
  excluded: { name: string; document_id: string | null; state: string; retry: boolean; error: { code: string; message: string } | null; same_as?: string }[];
  documents: { document_id: string; name: string; quality: "good" | "check" | "poor"; newer: string | null; domain: string; domain_evidence: { term: string; quote: string }[] }[];
  summary: { documents: number; kinds: Record<string, number>; languages: Record<string, number>; domains: Record<string, number>; with_tables: number; scanned_pages: number; image_regions: number; unchecked_pdfs: number; independent_groups: number };
  conflicts: { documents: string[]; names: string[]; count: number; examples: { a: { quote: string }; b: { quote: string } }[] }[];
  next: "upload" | "wait" | "recover" | "goal";
}

/** 자료 위험(v6 A07). 찾은 값은 가린 미리보기(preview)와 원문 locator로만 온다. */
export interface SourceRiskLocator {
  document_id: string | null; revision_id: string | null; name: string; page: number | null;
  char_start: number | null; char_end: number | null; preview: string | null;
}
export interface SourceRiskItem extends SourceRiskLocator {
  category: "pii" | "conflict" | "missing"; kind: string; severity: "high" | "medium" | "low";
  checked?: boolean; pages?: number[]; page_total?: number; chars_per_page?: number; regions?: number; error_code?: string | null;
  value?: string; count?: number; other?: SourceRiskLocator & { value: string };
}
export interface SourceRisks {
  counts: { pii: number; conflict: number; missing: number; total: number };
  kinds: Record<string, number>; severity: { high: number; medium: number; low: number };
  items: SourceRiskItem[]; truncated: boolean; documents_scanned: number; documents_limited: boolean; conflict_pairs_limited: boolean;
  recall_measured: boolean; external_calls: number;
}

export interface AutoMeasure {
  answerable: number; unanswerable: number; right: number; mixed: number; wrong: number; held: number;
  unsupported: number; gold_found: number; other_document: number; p50_ms: number | null; p95_ms: number | null;
}

/** 읽기 방법 비교. 비교하지 못했으면 reason만 있고, 자동 구성이 예전에 끝났으면 통째로 없다. */
export interface AutoReading {
  reason?: string; current?: string; picked?: string; decision?: string; documents?: number;
  rows?: { id: string; table_rows?: number; measured?: AutoMeasure; error?: string }[];
}

export interface AutoResult {
  active: boolean; version_id: string; picked: string; decision: string; reasons: string[]; chunk_chars: number; measured: AutoMeasure;
  alternatives: { id: string; measured: AutoMeasure }[];
  dimensions: { name: string; compared: boolean; reason: string; count?: number | null; scanned?: number }[];
  reading?: AutoReading;
}

export interface AutoRun {
  job_id: string; status: JobStatus; cancel_requested: boolean; error: { code: string; message: string } | null;
  progress: { done: number; total: number };
  stages: { stage: string; done: boolean; reason?: string; documents?: number; chunks?: number; answerable?: number; unanswerable?: number }[];
  result: AutoResult | null;
}

export interface AutoDesign {
  estimate: { documents: number; seconds: number | null; cost: number; external_calls: number; keeps_existing: boolean; dense_ready: boolean };
  run: AutoRun | null;
}

export interface DatasetReadiness {
  dataset_id: string; can_confirm: boolean; blockers: { code: string; count: number; need?: number }[];
  reviewed: number; drafts: number; flagged: number; flags: Record<string, number>;
  splits: Record<SplitName, number>; document_groups: Record<string, number>;
}

// ---------------------------------------------------------------- 목적 대화·작업 도구 (P4-05·06)

export interface PurposeView {
  status: "new" | "open" | "cancelled" | "completed";
  revision: number;
  steps: { id: string; state: "open" | "answered" | "skipped"; value: string | string[] }[];
  next: string | null;
  unknown: string[];
  suggested: { role: string[]; goals: string[] };
  /** 자료에서 찾은 쓰임새(v6 A01). 답으로 저장하지 않는다. */
  discovered?: Opportunities;
  advice: {
    documents: number;
    keeps_existing: boolean;
    architecture: string;
    approach: string;
    reasons: RouteReason[];
    before: RouteReason[];
    unsupported: { id: string; requested: boolean }[];
    basis: { kind: "rule" | "compared" | "confirmed"; evaluation_id: string | null; cases: number };
    tools: ToolInfo[];
  };
  result: { project_id: string; job_id: string | null; target: string } | null;
}

export interface OpportunityEvidence {
  document_id: string;
  document: string;
  revision_id: string;
  page: number | null;
  char_start: number;
  char_end: number;
  quote: string;
  truncated: boolean;
}

export interface Opportunity {
  goal: "numbers" | "changes" | "compare" | "practice" | "plan" | "ask";
  strength: "strong" | "some";
  hits: number;
  documents: number;
  evidence: OpportunityEvidence[];
  tools: string[];
  reason: string;
}

export interface Opportunities { documents: number; skipped: number; opportunities: Opportunity[]; basis: "rule"; version: number }

export interface ToolInfo { id: string; version: string; roles: string[]; ready: boolean; missing: string[] }

export interface ToolRunSummary {
  id: string;
  tool_id: string;
  status: JobStatus;
  job_id: string | null;
  error: { code: string; message: string } | null;
  external_calls: number;
  cost: number;
  created_at: string;
}

export interface ToolEvidence { document_id: string; revision_id: string; page: number | null; char_start: number; char_end: number; name: string | null; quote: string | null; verified: boolean }

export interface ToolItem {
  id: string;
  question?: string;
  claim?: string;
  kind?: string;
  status?: string;
  evidence?: ToolEvidence[];
  documents?: { document_id: string; name: string; status: string; evidence: ToolEvidence[] }[];
  missing?: string[];
}

export interface ToolRunView extends ToolRunSummary {
  stale: boolean;
  held: { item: string | null; status: string; reason_code: string }[];
  solved?: Record<string, { grade: string; response: string; tries: number; answer: string; evidence: ToolEvidence[] }>;
  wrong?: string[];
  result: {
    items?: ToolItem[];
    auto?: boolean;
    hypotheses?: { id: string; problem: string; requirement: string; status: string }[];
    reproduction?: { original: string; again: string; same: boolean | null; changed_cases: string[]; cases: number; result_sha256: string[] | null };
    measured?: Record<string, number> | null;
    candidates?: { version_id: string; seq: number; decision: string; reasons: AdoptionReason[] }[];
    config?: { seq: number; config_hash: string };
  };
}
