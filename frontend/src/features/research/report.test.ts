import { expect, it } from "vitest";
import type { ResearchRun } from "../../api/client";
import { txLang } from "../../i18n/tx";
import { buildReport } from "./report";
import { comparable, metricValue } from "./shared";
import type { Measured, MeasuredMetric, Replay, Review } from "./types";

const metric = (m: Partial<MeasuredMetric>): MeasuredMetric => ({ value: null, eligible: null, scored: null, failed: null, unsupported: null, excluded: null, ...m });
const measured = (role: string, id: string, over: Partial<Measured> = {}): Measured => ({
  evaluation_id: id, role, label: null, missing: false, version_seq: 1, split: "dev", mode: "answer", k: 5, total: 12, executed: 12, snapshot_id: "snap", case_sha256: "c1",
  metrics: { ndcg: metric({ value: 0.5, eligible: 10, scored: 9, failed: 1, unsupported: 0, excluded: 2 }), judge: metric({ eligible: 0, scored: 0, unsupported: 12 }) },
  matches_record: true, result_sha256: `result-${id}`, reproduction: null, ...over,
});
const replay = (over: Partial<Replay> = {}): Replay => ({
  id: "res_1", kind: "improve", status: "completed", reason: null, purpose: "[클릭](http://x) | <b>", source: "rules", created_at: "2026-12-24T00:00:00Z", ended_at: null,
  sources: { snapshot_id: "snap", seq: 2, missing: false, total: 1, deleted: 1, documents: [{ document_id: "d", name: "휴가.md", revision_id: "r", seq: 1, sha256: null, deleted: true }] },
  dataset: null, pair: { baseline: "a", candidate: "b" }, primary_metric: "ndcg", evaluations: [measured("baseline", "a"), measured("candidate", "b"), { evaluation_id: "gone", role: "other", label: null, missing: true }],
  regressions: { compared: 9, worsened: 1, improved: 2, invalid: 3, cases: [{ case_id: "c", seq: 1, question: "휴가는 며칠?", metrics: [{ metric: "ndcg", before: 1, after: 0 }] }] },
  cost: { planner: { model_calls: 0, external_calls: 0, cost: 0 }, evaluations: null, evaluations_counted: 0 }, limits: null, caveats: ["SMALL_SAMPLE"],
  reproduce: { possible: false, blockers: [{ code: "SOURCES_DELETED" }], notes: ["CODE_CHANGED"], command: "실행하면 안 되는 명령" }, reruns: [], ...over,
});
const run = { id: "res_1", model: null, hypotheses: null, steps: [] } as unknown as ResearchRun;
const side = { created_at: null, forms: [], raters: 0, planned_raters: 0, absent_raters: 0, tasks: 0, responses: 0, missing: 0, single_rated: 0, unrated: 0, agreement: { tasks: 0, exact: null, alpha: null }, systems: [] };
const review: Review = { available: true, reason: null, study: side, rehearsal: { ...side, raters: 2, responses: 7 } };

it("기록에 없는 값은 만들지 않고 두 언어 모두 '기록 없음'으로 적는다", () => {
  const before = txLang();
  const ko = buildReport(run, replay(), review, "ko");
  const en = buildReport(run, replay(), review, "en");
  expect(txLang()).toBe(before); // 내려받아도 화면 언어는 그대로다
  expect(ko).toContain("| 평가셋 | 기록 없음 |");
  expect(ko).toContain("평가 기록 없음 · 분석 모델 0원");
  expect(en).toContain("| Evaluation set | Not recorded |");
  expect(ko).toContain("시드: 기록 없음");
  expect(ko).toContain("평가 기록이 지워져 다시 셀 수 없어요");
  for (const text of [ko, en]) expect(text).not.toMatch(/undefined|NaN|replay\.|research\./);
});

it("분모·실패·미지원을 나눠 적고, 재현할 수 없으면 명령 대신 이유를 적는다", () => {
  const ko = buildReport(run, replay(), review, "ko");
  expect(ko).toContain("0.500 (n=10) | 제외 2 · N/A 0 · 실패 1");
  expect(ko).toContain("judge | N/A (n=0)");
  expect(ko).toContain("같은 9문항에서 나아짐 2 · 나빠짐 1 · 견줄 수 없음 3");
  expect(ko).toContain("평가에 쓴 자료가 삭제됐어요.");
  expect(ko).not.toContain("실행하면 안 되는 명령");
  expect(buildReport(run, replay({ reproduce: { possible: true, blockers: [], notes: [], command: "uv run x" } }), review, "en")).toContain("```\nuv run x\n```");
});

it("예행 응답은 실제 참여자로 적지 않고, 사용자가 쓴 글은 표나 링크가 되지 않는다", () => {
  const ko = buildReport(run, replay(), review, "ko");
  expect(ko).toContain("실제 참여자 0명. 점수는 미측정이에요.");
  expect(ko).toContain("예행 응답 7개는 실제 결과에 넣지 않았어요.");
  expect(ko).toContain("\\[클릭\\](http://x) \\| \\<b\\>");
});

it("문항·자료·방식이 같을 때만 두 기록을 바로 견준다", () => {
  expect(comparable(replay(), replay())).toBe(true);
  expect(comparable(replay(), replay({ evaluations: [measured("baseline", "a", { case_sha256: "c2" })] }))).toBe(false);
  expect(comparable(replay({ evaluations: [] }), replay({ evaluations: [] }))).toBe(false);
  expect([metricValue(undefined), metricValue(metric({ value: 0 })), metricValue(metric({ unsupported: 1, scored: 0 }))]).toEqual(["—", "0.000", "N/A"]);
});
