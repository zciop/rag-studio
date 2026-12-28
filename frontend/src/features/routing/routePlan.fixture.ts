import type { RoutePlan } from "../../api/client";

const spec = { schema_version: 1, nodes: [], edges: [], lanes: { offline: [], online: [] } } as unknown as RoutePlan["architectures"][number]["spec"];

export const routePlan: RoutePlan = {
  version: "1.0",
  rag: { needed: true, instead: null, result: null, reasons: [{ code: "SEARCH_NEEDED", values: { documents: 2, chunks: 9 } }] },
  recommended: "hybrid",
  reasons: [{ code: "BALANCED_START", values: {} }],
  architectures: [
    { id: "basic", status: "ready", experimental: false, reasons: [{ code: "LIGHTEST", values: {} }], spec },
    { id: "hybrid", status: "ready", experimental: false, reasons: [{ code: "TWO_KEYWORD_METHODS", values: {} }], spec },
    { id: "agentic", status: "unsupported", experimental: false, reasons: [{ code: "NOT_IMPLEMENTED", values: {} }], spec: null },
  ],
  model: {
    tier: "none", model: null, reasons: [{ code: "SIMPLE_LOOKUP", values: {} }],
    upgrade: { suggested: false, model: "big", status: "blocked", blockers: ["EXTERNAL_BLOCKED", "PERSONAL_DATA"], reasons: [] },
  },
  before: [],
};
