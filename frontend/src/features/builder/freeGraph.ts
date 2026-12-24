import type { NodeTypeInfo, Spec, SpecNode } from "./types";
import { tx } from "../../i18n/tx";

export type SpecHistory = { past: Spec[]; current: Spec; future: Spec[] };
export function historyChange(h: SpecHistory, spec: Spec): SpecHistory {
  if (JSON.stringify(h.current) === JSON.stringify(spec)) return h;
  return { past: [...h.past.slice(-99), h.current], current: spec, future: [] };
}
export function historyUndo(h: SpecHistory): SpecHistory {
  return h.past.length ? { past: h.past.slice(0, -1), current: h.past.at(-1)!, future: [h.current, ...h.future] } : h;
}
export function historyRedo(h: SpecHistory): SpecHistory {
  return h.future.length ? { past: [...h.past, h.current], current: h.future[0], future: h.future.slice(1) } : h;
}

export type GraphTranslator = (key: string) => string;
function message(t: GraphTranslator | undefined, key: string, fallback: string): string {
  if (!t) return fallback;
  const text = t(key);
  return text === key ? fallback : text;
}

export function connectionError(spec: Spec, types: NodeTypeInfo[], a: string, b: string, port?: string | null, t?: GraphTranslator): string | null {
  if (a === b) return message(t, "builder.graph.cycle", tx("순환 연결은 만들 수 없어요."));
  const source = spec.nodes.find((n) => n.id === a);
  const target = spec.nodes.find((n) => n.id === b);
  const from = types.find((x) => x.type === source?.type);
  const to = types.find((x) => x.type === target?.type);
  if (!from || !to) return message(t, "builder.graph.selectNodes", tx("연결할 노드를 선택하세요."));
  const input = to.inputs.find((p) => p.replace(/\*$/, "") === from.output && (!port || p === port));
  if (!input || (from.lane === "online" && to.lane === "offline")) return message(t, "builder.graph.portMismatch", tx("입출력 포트 타입이 맞지 않아요."));
  if (spec.edges.some(([x, y]) => x === a && y === b)) return message(t, "builder.graph.alreadyConnected", tx("이미 연결되어 있어요."));
  const stack = [b], seen = new Set<string>();
  while (stack.length) {
    const x = stack.pop()!;
    if (x === a) return message(t, "builder.graph.cycle", tx("순환 연결은 만들 수 없어요."));
    if (seen.has(x)) continue;
    seen.add(x);
    stack.push(...spec.edges.filter(([s]) => s === x).map(([, t2]) => t2));
  }
  if (!input.endsWith("*") && spec.edges.some(([s2, t2]) => t2 === b && types.find((x) => x.type === spec.nodes.find((n) => n.id === s2)?.type)?.output === input)) return message(t, "builder.graph.singleInput", tx("이 입력 포트에는 하나만 연결할 수 있어요."));
  return null;
}

function freshId(spec: Spec, base: string): string {
  let i = 1;
  let id = base.slice(0, 50) + "_" + i;
  while (spec.nodes.some((n) => n.id === id)) id = base.slice(0, 50) + "_" + ++i;
  return id;
}
function append(spec: Spec, node: SpecNode, lane: "offline" | "online") {
  return { spec: { ...spec, nodes: [...spec.nodes, node], lanes: { ...spec.lanes, [lane]: [...spec.lanes[lane], node.id] } }, id: node.id };
}
export function addNode(spec: Spec, type: NodeTypeInfo) {
  const id = freshId(spec, type.type.replaceAll(".", "_"));
  const params = Object.fromEntries(Object.entries(type.params_schema.properties ?? {}).filter(([, p]) => p.default !== undefined).map(([k, p]) => [k, p.default]));
  return append(spec, { id, type: type.type, params }, type.lane);
}
export function duplicateNode(spec: Spec, selected: string) {
  const node = spec.nodes.find((n) => n.id === selected);
  if (!node) return null;
  return append(spec, { ...node, id: freshId(spec, node.id), params: structuredClone(node.params) }, spec.lanes.offline.includes(selected) ? "offline" : "online");
}
export function deleteNode(spec: Spec, id: string): Spec {
  return { ...spec, nodes: spec.nodes.filter((n) => n.id !== id), edges: spec.edges.filter(([a, b]) => a !== id && b !== id),
    lanes: { offline: spec.lanes.offline.filter((n) => n !== id), online: spec.lanes.online.filter((n) => n !== id) } };
}
