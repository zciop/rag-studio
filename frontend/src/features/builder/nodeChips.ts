// 노드 카드 하단의 미니 파라미터 칩 — 실제 node.params(+스키마 기본값) 값만 표시한다.
// 표시용으로 키 이름만 짧게 줄이고(예: dense_weight → w), 값은 자르거나 바꾸지 않는다(긴 문자열은 말줄임만).
import type { JsonSchemaProp } from "./types";

const KEY_ALIAS: Record<string, string> = {
  dense_weight: "w",
  evidence_k: "ev_k",
  max_sentences: "sent",
  min_overlap: "ov",
  deduplicate: "dedup",
  rare_terms: "rare",
  other_topic: "topic",
  asked_quantity: "qty",
  asked_formula: "formula",
  embedder: "emb",
  tokenizer: "tok",
  snapshot_id: "snap",
  max_queries: "q",
  max_turns: "turns",
  max_tokens: "tok_max",
  reference_date: "date",
  seed_k: "seed",
  max_depth: "depth",
  additions: "add",
  max_hops: "hops",
  quality_k: "q_k",
  min_hits: "min_hits",
  focus_codes: "focus",
  lexical_weight: "lex_w",
  max_chars: "chars",
  max_parents: "parents",
};

const MAX_TEXT = 12;

function formatValue(raw: unknown): string | null {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === "boolean") return null;
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) return null;
    return Number.isInteger(raw) ? String(raw) : String(Number(raw.toFixed(3)));
  }
  if (typeof raw === "string") {
    if (raw.trim() === "") return null;
    // 모델·임베더 ID("onnx.e5_small_q8")는 마지막 조각만 보여 준다.
    const short = raw.includes(".") && !raw.startsWith("/") ? raw.slice(raw.lastIndexOf(".") + 1) : raw;
    return short.length > MAX_TEXT ? `${short.slice(0, MAX_TEXT - 1)}…` : short;
  }
  return null;
}

/** 스키마 순서대로 실제 값을 칩으로 만든다. 불리언은 뒤로 미루고 최대 max개. */
export function nodeParamChips(params: Record<string, unknown>, schema: Record<string, JsonSchemaProp> = {}, max = 2): string[] {
  const entries: [string, unknown][] = [];
  const seen = new Set<string>();
  for (const [key, prop] of Object.entries(schema)) {
    seen.add(key);
    entries.push([key, params[key] ?? prop.default]);
  }
  for (const [key, raw] of Object.entries(params)) {
    if (!seen.has(key)) entries.push([key, raw]);
  }
  const values: string[] = [];
  const flags: string[] = [];
  for (const [key, raw] of entries) {
    const alias = KEY_ALIAS[key] ?? key;
    if (typeof raw === "boolean") {
      flags.push(`${alias}=${raw ? "on" : "off"}`);
      continue;
    }
    const text = formatValue(raw);
    if (text === null) continue;
    values.push(`${alias}=${text}`);
  }
  return [...values, ...flags].slice(0, max);
}
