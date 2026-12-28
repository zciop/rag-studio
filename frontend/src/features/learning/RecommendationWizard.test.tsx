import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { routePlan } from "../routing/routePlan.fixture";
import { RecommendationWizard } from "./Learning";

const idea = { task: "technical", title: "문제 해결 도우미", purpose: "오류 해결", example_question: "E42?", evidence: [] };
const recommendation = {
  rule_version: "1", profile: "unknown", recommended: "bm25", warnings: [],
  stats: { snapshot_id: "snp_1", documents: 1, chunks: 1, revisions: 1, revised_documents: 0, sampled_chunks: 1, language: "ko", table_signal: false },
  candidates: [{ id: "bm25", label: "키워드 검색", spec: { nodes: [], edges: [] }, reasons: [], tradeoffs: [], cost_est: 0 }],
};

afterEach(() => vi.unstubAllGlobals());

it("추천을 다시 불러오는 동안 입력하던 모델 이름이 사라지지 않는다", async () => {
  let calls = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  const json = (data: unknown) => new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(/^.*\/api\/v1\/projects\/p1/, "").replace(/\?.*$/, "");
    if (path === "/recommendations") {
      calls += 1;
      if (calls > 1) await held;
      return json(recommendation);
    }
    if (path === "/rag-brief") return json(init?.method === "PUT" ? JSON.parse(String(init.body)) : null);
    if (path === "/routing") return json(routePlan);
    if (path === "/pipelines/default/draft") return json({ etag: 1, active_version_id: null });
    if (path === "/source-ideas") return json({ snapshot_id: "snp_1", sampled_chars: 1, total_chars: 1, sampled_revisions: 1, ready_revisions: 1, sampled_documents: 1, ready_documents: 1, unready_documents: 0, table_documents: 0, ideas: [idea] });
    return json({ official_criteria_status: "none", internal_search: { primary_metric: "ndcg", k: 5, scope: "" }, product_checks: [], steps: [] });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><RecommendationWizard pid="p1" open dirty={false} onClose={() => {}} onApply={() => {}} /></MemoryRouter>
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  await user.selectOptions(await screen.findByLabelText("답변 방식"), "ollama");
  const model = screen.getByLabelText("설치된 Ollama 모델 이름");
  await user.type(model, "qwen");
  await user.click(await screen.findByRole("button", { name: "이 목적 사용하기" }));
  await waitFor(() => expect(calls).toBe(2));
  await screen.findByText(/스냅샷 통계 분석 중/);
  // 같은 입력란이 남아 있어야 포커스와 이어 쓰던 글자가 유지된다.
  expect(model).toBeInTheDocument();
  await user.type(model, "2.5:1.5b");
  expect(screen.getByRole("button", { name: "자료 준비하기" })).toBeDisabled();
  release();
  await waitFor(() => expect(screen.getByRole("button", { name: "자료 준비하기" })).toBeEnabled());
  expect(screen.getByLabelText("설치된 Ollama 모델 이름")).toBe(model);
  expect(model).toHaveValue("qwen2.5:1.5b");
});

it("목적을 저장하는 동안에는 준비를 시작하지 않는다", async () => {
  // 저장이 끝나면 목적이 바뀌어, 그 전에 준비한 결과가 버려지고 다음 단계가 나타나지 않았다.
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  const prepared: unknown[] = [];
  const json = (data: unknown) => new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace(/^.*\/api\/v1\/projects\/p1/, "").replace(/\?.*$/, "");
    if (path === "/recommendations") return json(recommendation);
    if (path === "/rag-brief") {
      if (init?.method !== "PUT") return json(null);
      await held;
      return json(JSON.parse(String(init.body)));
    }
    if (path === "/first-build") { prepared.push(JSON.parse(String(init?.body))); return json({ status: "ready", job_id: null }); }
    if (path === "/routing") return json(routePlan);
    if (path === "/pipelines/default/draft") return json({ etag: 1, active_version_id: null });
    if (path === "/source-ideas") return json({ snapshot_id: "snp_1", sampled_chars: 1, total_chars: 1, sampled_revisions: 1, ready_revisions: 1, sampled_documents: 1, ready_documents: 1, unready_documents: 0, table_documents: 0, ideas: [idea] });
    return json({ official_criteria_status: "none", internal_search: { primary_metric: "ndcg", k: 5, scope: "" }, product_checks: [], steps: [] });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><RecommendationWizard pid="p1" open dirty={false} onClose={() => {}} onApply={() => {}} /></MemoryRouter>
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "이 목적 사용하기" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "자료 준비하기" })).toBeDisabled());
  release();
  await waitFor(() => expect(screen.getByRole("button", { name: "자료 준비하기" })).toBeEnabled());
  await user.click(screen.getByRole("button", { name: "자료 준비하기" }));
  expect(await screen.findByRole("button", { name: "첫 구성 적용하고 질문하기" })).toBeEnabled();
  expect(prepared).toMatchObject([{ phase: "prepare", purpose: "오류 해결" }]);
});
