import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { I18nProvider } from "../i18n";
import { ResearchPage } from "./ResearchPage";

afterEach(() => vi.unstubAllGlobals());

const dataset = { id: "ds_1", name: "연구", version: 1, frozen: true, case_count: 4, splits: { train: 0, dev: 4, test: 0 } };
const evaluation = { id: "eval_1", split: "dev", mode: "retrieve", executed: 4, total: 4, created_at: "2026-12-24T00:00:00Z", ended_at: "2026-12-24T00:01:00Z" };

// 기록 목록에 새로 붙은 칸(P5-06)
const kept = { sources: { snapshot_id: null, seq: null, missing: true, total: null, deleted: 0, deleted_names: [] }, dataset: null, failures: null, blockers: [] };

function open(routes: Record<string, () => unknown>) {
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(/^.*\/api\/v1/, "").replace("/projects/p1", "");
    if (init?.method === "POST") posts.push({ path, body: JSON.parse(String(init.body)) });
    return new Response(JSON.stringify({ data: routes[path]() }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={["/projects/p1/research"]}><Routes><Route path="/projects/:pid/research" element={<ResearchPage />} /></Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

it("외부 모델은 비용 승인까지 해야 시작되고, 설정을 바꾸면 승인이 풀린다", async () => {
  const posts = open({
    "/research": () => [], "/datasets": () => [dataset], "/evaluations": () => [],
    "/research-planners": () => [
      { kind: "rules", source: "rules", available: true, reason: null },
      { kind: "provider", provider_id: "nebius", source: "external", available: true, reason: null },
      { kind: "provider", provider_id: "claude", source: "external", available: false, reason: "CAPABILITY_UNSUPPORTED" },
    ],
    "/research:preflight": () => ({ ready: true, blocker: null, source: "external", sends: ["purpose", "dev_questions"], max_cost_estimate: 9, dev_cases: 4, review_cases: 0, max_case_runs: 48, baseline: "active" }),
  });
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("목적"), "규정 찾기");
  expect(screen.getByText(/외부 모델 · claude \(필요한 기능 미지원\)/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("분석 방식"), "nebius");
  await user.type(screen.getByLabelText("모델 이름"), "m");
  await user.click(screen.getByRole("button", { name: "실행 전 점검" }));
  expect(await screen.findByText(/외부 모델로 보내는 내용: 목적, 실패한 dev 질문/)).toBeVisible();
  const start = screen.getByRole("button", { name: "연구 시작" });
  await user.click(screen.getByLabelText("위 한도로 실행하는 데 동의해요"));
  expect(start).toBeDisabled();
  await user.click(screen.getByLabelText("외부 전송과 비용 한도를 승인해요"));
  expect(start).toBeEnabled();
  await user.type(screen.getByLabelText("비용 한도(원)"), "5");
  expect(start).toBeDisabled();
  expect(posts.map((p) => p.path)).toEqual(["/research:preflight"]);
});

it("연구가 끝나면 그 연구가 만든 평가를 바로 진단할 수 있다", async () => {
  let running = true;
  const row = () => ({ id: "res_1", kind: "improve", status: running ? "running" : "completed", reason: null, phase: "design", purpose: "규정 찾기", source: "rules", model: null, created_at: "2026-12-24T00:00:00Z", ended_at: null, ...kept });
  open({
    "/research": () => [row()], "/datasets": () => [dataset],
    "/evaluations": () => (running ? [] : [evaluation]),
    "/research-planners": () => [{ kind: "rules", source: "rules", available: true, reason: null }],
    "/research/res_1": () => ({ ...row(), steps: [], rounds: [], hypotheses: [], review: null, usage: { model_calls: 0, external_calls: 0, tokens_in: null, tokens_out: null, cost: 0 } }),
  });
  expect(await screen.findByRole("button", { name: "연구 취소" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "연구 시작" })).toBeNull();
  running = false;
  const user = userEvent.setup();
  await user.click(await screen.findByRole("radio", { name: "평가 진단만" }, { timeout: 4000 }));
  await waitFor(() => expect(screen.getByRole("button", { name: "진단 시작" })).toBeEnabled());
});

it("단계별 최적화는 점검과 동의 뒤에만 시작되고, 최종 문항이 적으면 알려 준다", async () => {
  const final = { ...dataset, id: "ds_2", name: "최종", splits: { train: 0, dev: 0, test: 12 } };
  const posts = open({
    "/research": () => [], "/datasets": () => [dataset, final], "/evaluations": () => [],
    "/research-planners": () => [{ kind: "rules", source: "rules", available: true, reason: null }],
    "/research:optimize-preflight": () => ({ ready: true, blocker: null, source: "rules", sends: [], max_cost_estimate: 0, dev_cases: 4, review_cases: 12, max_case_runs: 104, baseline: "active", stages: [{ stage: "chunking", candidates: ["청크 최대 400자"] }, { stage: "rerank", candidates: [] }], warnings: ["최종 문항이 12개예요. 30개보다 적으면 승인할 수 없어요"] }),
  });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("radio", { name: "단계별 자동 최적화" }));
  expect(screen.queryByLabelText("답변")).toBeNull(); // 검색만 볼 때는 답변 단계를 고를 수 없다
  await user.selectOptions(screen.getByLabelText("평가 방식"), "answer");
  await user.click(screen.getByLabelText("답변"));
  const start = screen.getByRole("button", { name: "최적화 시작" });
  await user.click(screen.getByRole("button", { name: "실행 전 점검" }));
  expect(await screen.findByText(/30개보다 적으면/)).toBeVisible();
  expect(screen.getByText("청킹: 청크 최대 400자")).toBeVisible();
  expect(screen.getByText("재순위: 시험할 후보 없음")).toBeVisible();
  expect(start).toBeDisabled();
  await user.click(screen.getByLabelText(/최종 test 문항을 한 번 쓰는 데 동의해요/));
  expect(start).toBeEnabled();
  await user.click(screen.getByLabelText("재순위"));
  expect(start).toBeDisabled();
  expect(posts).toHaveLength(1);
  expect(posts[0].body).toMatchObject({ dataset_id: "ds_1", final_dataset_id: "ds_2", mode: "answer", stages: ["chunking", "embedding", "search", "rerank"], cache: true, limits: { max_lost_answers: 0.1 } });
});

it("최종 평가를 통과하지 못하면 구간과 이유를 보여 주고 승인 버튼을 내지 않는다", async () => {
  const paired = { metric: "ndcg", n: 200, before: 0.9727, after: 0.976, diff: 0.0033, ci95: [-0.005, 0.012], better: 4, worse: 3, small_sample: false };
  const measured = { evaluation_id: "e", metrics: { ndcg: { value: 0.97, eligible: 200, failed: 0 } }, p95_ms: 8, peak_rss_mib: 690 };
  const row = { ...kept, id: "res_1", kind: "optimize", status: "completed", reason: "기준 구성을 유지해요", phase: "opt_final", purpose: "", source: "rules", model: null, created_at: "2026-12-24T00:00:00Z", ended_at: "2026-12-24T00:01:00Z" };
  open({
    "/research": () => [row], "/datasets": () => [dataset], "/evaluations": () => [],
    "/research-planners": () => [{ kind: "rules", source: "rules", available: true, reason: null }],
    "/research/res_1": () => ({
      ...row, steps: [], hypotheses: [], pareto: ["v1"], usage: { model_calls: 0, external_calls: 0, tokens_in: null, tokens_out: null, cost: 0 },
      rounds: [{ stage: "rerank", experiment_id: "x1", name: "자동 최적화: 재순위", primary_metric: "ndcg", accepted_version_id: "v2", candidates: [
        { version_id: "v1", label: "지금까지 가장 나은 구성", hypothesis: null, diff: [], evaluation_id: "e1", outcome: "baseline", reasons: [] },
        { version_id: "v2", label: "핵심어 재순위", hypothesis: null, diff: [], evaluation_id: "e2", outcome: "improved", reasons: [], paired: { ...paired, n: 12, small_sample: true } },
      ] }],
      review: { passed: false, reasons: ["나아졌다고 확인하지 못했어요"], cases: 200, paired, baseline: measured, candidate: measured },
    }),
  });
  expect(await screen.findByText(/최종 200문항에서 채택 기준을 넘지 못해/)).toBeVisible();
  expect(screen.getAllByText(/\+0\.003 \[-0\.005, \+0\.012\]/)).toHaveLength(2);
  expect(screen.getByText(/문항이 적어 판단 보류/)).toBeVisible();
  expect(screen.getByText("품질·속도 균형 후보")).toBeVisible();
  expect(screen.getByRole("link", { name: "결과 JSON" })).toHaveAttribute("href", "/api/v1/projects/p1/research/res_1/report");
  expect(screen.queryByRole("button", { name: "승인하고 적용" })).toBeNull();
});
