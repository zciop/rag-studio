// Builder 계약 타입(backend runtime/nodes.py · application/pipelines.py와 같은 모양)

export interface JsonSchemaProp {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: string[];
  const?: string;
  additionalProperties?: unknown;
}

export interface NodeTypeInfo {
  type: string;
  lane: "offline" | "online";
  label: string;
  description: string;
  inputs: string[];
  output: string;
  glossary: string | null;
  params_schema: { properties?: Record<string, JsonSchemaProp>; required?: string[] };
}

export interface SpecNode {
  id: string;
  type: string;
  params: Record<string, unknown>;
}

export interface Spec {
  schema_version: 1;
  nodes: SpecNode[];
  edges: [string, string][];
  lanes: { offline: string[]; online: string[] };
}

export interface Issue {
  node: string | null;
  code: string;
  message: string;
  param?: string;
}

export interface Draft {
  pipeline_id: string;
  name: string;
  etag: number;
  spec: Spec;
  config_hash: string;
  offline_hash: string;
  issues: Issue[];
  active_version_id: string | null;
}

export interface DryRunCandidate {
  chunk_id: string;
  rank: number;
  score: number;
  score_type: string;
  text: string;
  meta: Record<string, unknown>;
}

export interface DryRun {
  status: "ok" | "needs_index" | "invalid";
  config_hash: string;
  offline_hash: string;
  issues: Issue[];
  order: string[];
  message?: string;
  snapshot_id?: string;
  index_id?: string;
  stages?: { name: string; latency_ms: number; candidates: DryRunCandidate[] }[];
  candidates?: string[];
  stage_timings?: { key: string; duration_ms: number | null; measured: boolean; source: string; steps: number | null }[];
  queries?: string[];
  filter_dropped?: { id: string; reason: string; stage: string }[];
}

export interface VersionInfo {
  id: string;
  seq: number;
  config_hash: string;
  offline_hash: string;
  note: string | null;
  created_at: string;
  active?: boolean;
}

/** 열거형 스키마: Pydantic Literal은 enum 또는 const로 나온다 */
export function enumOf(p: JsonSchemaProp): string[] | null {
  if (p.enum) return p.enum;
  if (p.const) return [p.const];
  return null;
}

/** 캔버스 레이아웃 상수 — design/tokens.css의 --node-w/--node-h와 같은 값이어야 한다. */
export const NODE_W = 196;
export const NODE_H = 112;
export const COL_GAP = 20;
export const ROW_GAP = 20;
export const LANE_GAP = 24;

/**
 * 위상 깊이로 노드 위치를 정한다(구축 레인은 위, 질문 레인은 아래).
 * - 깊이는 레인 안의 연결만으로 센다: 색인(구축) → 검색(질문)으로 건너가는 연결이
 *   질문 레인 컬럼을 오른쪽으로 밀어 5열이 되지 않게 하고, 그 연결은 윗면 포트로 짧게 내려온다.
 * - 컬럼 간격은 노드 폭 + 20, 행 간격은 노드 높이 + 20.
 * - 한 컬럼에 노드가 하나뿐인 레인은 두 행 사이 세로 중앙에 둔다(참조 시안처럼 흐름이 자연스럽게).
 */
export function layout(spec: Spec): Record<string, { x: number; y: number }> {
  const pos: Record<string, { x: number; y: number }> = {};
  const offlineIds = new Set(spec.lanes.offline);
  let laneTop = 0;
  for (const lane of ["offline", "online"] as const) {
    const laneNodes = spec.nodes.filter((n) => (lane === "offline") === offlineIds.has(n.id));
    if (!laneNodes.length) continue;
    const inLane = new Set(laneNodes.map((n) => n.id));
    const depth: Record<string, number> = {};
    const incoming = (id: string) => spec.edges.filter(([a, b]) => b === id && inLane.has(a)).map(([a]) => a);
    const visiting = new Set<string>();
    const visit = (id: string): number => {
      if (depth[id] !== undefined) return depth[id];
      if (visiting.has(id)) return 0;
      visiting.add(id);
      const ins = incoming(id);
      depth[id] = ins.length ? Math.max(...ins.map(visit)) + 1 : 0;
      visiting.delete(id);
      return depth[id];
    };
    laneNodes.forEach((n) => visit(n.id));
    const columns = new Map<number, SpecNode[]>();
    for (const n of laneNodes) {
      const d = depth[n.id] ?? 0;
      columns.set(d, [...(columns.get(d) ?? []), n]);
    }
    const rows = Math.max(...Array.from(columns.values(), (list) => list.length));
    const laneHeight = rows * NODE_H + (rows - 1) * ROW_GAP;
    for (const [d, list] of columns) {
      const x = d * (NODE_W + COL_GAP);
      if (list.length === 1 && rows > 1) {
        pos[list[0].id] = { x, y: laneTop + (laneHeight - NODE_H) / 2 };
      } else {
        list.forEach((n, row) => {
          pos[n.id] = { x, y: laneTop + row * (NODE_H + ROW_GAP) };
        });
      }
    }
    laneTop += laneHeight + LANE_GAP;
  }
  return pos;
}

// STEP10: 제한된 가이드 삽입만 지원한다. 자유 연결 편집은 STEP13 범위다.
export type ReasoningKind = "query.context" | "query.decompose" | "filter.temporal";

export function toggleReasoning(spec: Spec, kind: ReasoningKind, types: NodeTypeInfo[]): Spec | null {
  const registered = types.find((t) => t.type === kind);
  if (!registered) return null;
  const output = (id: string) => types.find((t) => t.type === spec.nodes.find((n) => n.id === id)?.type)?.output;
  const incoming = (id: string) => spec.edges.filter(([, b]) => b === id);
  const outgoing = (id: string) => spec.edges.filter(([a]) => a === id);
  const matches = spec.nodes.filter((n) => n.type === kind);
  if (matches.length > 1) return null;
  if (matches.length === 1) {
    const id = matches[0].id;
    const port = kind === "filter.temporal" ? "candidates" : "query";
    const parents = incoming(id).filter(([a]) => output(a) === port);
    if (parents.length !== 1) return null;
    const parent = parents[0][0];
    const edges = spec.edges.filter(([a, b]) => a !== id && b !== id);
    for (const [, target] of outgoing(id)) {
      if (!edges.some(([a, b]) => a === parent && b === target)) edges.push([parent, target]);
    }
    return { ...spec, nodes: spec.nodes.filter((n) => n.id !== id), edges, lanes: { ...spec.lanes, online: spec.lanes.online.filter((n) => n !== id) } };
  }
  const roots = spec.nodes.filter((n) => n.type === "query.input" && spec.lanes.online.includes(n.id));
  if (roots.length !== 1) return null;
  let id = "step10_" + kind.replace(".", "_");
  while (spec.nodes.some((n) => n.id === id)) id += "_";
  const node: SpecNode = { id, type: kind, params: Object.fromEntries(Object.entries(registered.params_schema.properties ?? {}).filter(([, p]) => p.default !== undefined).map(([k, p]) => [k, p.default])) };
  let edges: Spec["edges"];
  if (kind !== "filter.temporal") {
    const contexts = spec.nodes.filter((n) => n.type === "query.context");
    if (contexts.length > 1) return null;
    const parent = kind === "query.decompose" && contexts.length === 1 ? contexts[0].id : roots[0].id;
    if (!outgoing(parent).length) return null;
    edges = spec.edges.map(([a, b]) => [a === parent ? id : a, b]);
    edges.push([parent, id]);
  } else {
    const terminals = spec.nodes.filter((n) => spec.lanes.online.includes(n.id) && outgoing(n.id).length === 0 && ["answer", "candidates"].includes(output(n.id) ?? ""));
    if (terminals.length !== 1) return null;
    const end = terminals[0].id;
    const inputs = incoming(end);
    const candidateParents = output(end) === "answer" ? inputs.filter(([a]) => output(a) === "candidates").map(([a]) => a) : [end];
    const queryEnds = spec.nodes.filter((n) => output(n.id) === "query" && !outgoing(n.id).some(([, b]) => output(b) === "query"));
    const queryParents = output(end) === "answer" ? inputs.filter(([a]) => output(a) === "query").map(([a]) => a) : queryEnds.map((n) => n.id);
    if (candidateParents.length !== 1 || queryParents.length !== 1) return null;
    const parent = candidateParents[0];
    // 다중 후보 경로는 임의로 재연결하지 않는다.
    if (output(end) === "answer" && outgoing(parent).some(([, b]) => b !== end)) return null;
    edges = spec.edges.map(([a, b]) => a === parent && b === end ? [id, b] : [a, b]);
    edges.push([parent, id], [queryParents[0], id]);
  }
  return { ...spec, nodes: [...spec.nodes, node], edges, lanes: { ...spec.lanes, online: [...spec.lanes.online, id] } };
}
