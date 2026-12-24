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
  const row = () => ({ id: "res_1", kind: "improve", status: running ? "running" : "completed", reason: null, phase: "design", purpose: "규정 찾기", source: "rules", model: null, created_at: "2026-12-24T00:00:00Z", ended_at: null });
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
