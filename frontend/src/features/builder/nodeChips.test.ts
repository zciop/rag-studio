import { describe, expect, it } from "vitest";
import { nodeParamChips } from "./nodeChips";
import type { JsonSchemaProp } from "./types";

const fuseSchema: Record<string, JsonSchemaProp> = {
  k: { type: "integer", default: 60, minimum: 1, maximum: 1000 },
  top: { type: "integer", default: 10, minimum: 1, maximum: 200 },
  dense_weight: { type: "number", default: 0.5, minimum: 0, maximum: 1 },
};

describe("노드 파라미터 칩", () => {
  it("실제 params 값을 스키마 순서로 최대 2개 보여 준다", () => {
    expect(nodeParamChips({ k: 60, top: 10 }, fuseSchema)).toEqual(["k=60", "top=10"]);
  });

  it("params에 없는 값은 스키마 기본값을 쓰고, 빈 문자열은 숨긴다", () => {
    expect(nodeParamChips({ k: 42 }, fuseSchema)).toEqual(["k=42", "top=10"]);
    expect(nodeParamChips({ snapshot_id: "" }, { snapshot_id: { type: "string", default: "" } })).toEqual([]);
    expect(nodeParamChips({}, { evidence_k: { type: "integer", default: 5 }, max_sentences: { type: "integer", default: 3 } })).toEqual(["ev_k=5", "sent=3"]);
  });

  it("임베더 ID는 마지막 조각만, 긴 값은 말줄임만 하고 불리언은 뒤로 미룬다", () => {
    expect(nodeParamChips({ embedder: "onnx.e5_small_q8" }, { embedder: { type: "string", default: "onnx.e5_small_q8" } })).toEqual(["emb=e5_small_q8"]);
    expect(nodeParamChips({ long_value: "abcdefghijklmnop" }, {}, 1)).toEqual(["long_value=abcdefghijk…"]);
    expect(nodeParamChips({ deduplicate: false, k: 60 }, { deduplicate: { type: "boolean", default: false }, k: { type: "integer", default: 60 } })).toEqual(["k=60", "dedup=off"]);
  });
});
