import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { Opportunities, PurposeView } from "../../api/client";
import { I18nProvider } from "../../i18n";
import { PurposePage } from "./PurposePage";

afterEach(() => vi.unstubAllGlobals());

const ids = ["target", "purpose", "role", "goals", "personal", "external", "budget", "expertise"];
const found: Opportunities = {
  documents: 2, skipped: 0, basis: "rule", version: 1,
  opportunities: [
    { goal: "numbers", strength: "strong", hits: 3, documents: 1, tools: [], reason: "OPPORTUNITY_NUMBERS",
      evidence: [{ document_id: "d1", document: "매출.pdf", revision_id: "r1", page: 2, char_start: 0, char_end: 30, quote: "시트 2쪽 표1 / 행 2 | A2 (지역): 서울", truncated: false }] },
    { goal: "ask", strength: "some", hits: 1, documents: 1, tools: [], reason: "OPPORTUNITY_ASK",
      evidence: [{ document_id: "d2", document: "규정.md", revision_id: "r2", page: null, char_start: 0, char_end: 5, quote: "휴가 규정", truncated: true }] },
  ],
};
const view = (extra: Partial<PurposeView> = {}): PurposeView => ({
  status: "open", revision: 5, result: null, suggested: { role: [], goals: [] },
  steps: ids.map((id) => ({ id, state: ["target", "purpose", "role"].includes(id) ? "answered" : "open", value: id === "target" ? "current" : id === "purpose" ? "매출 보기" : id === "role" ? "worker" : "UNKNOWN" })),
  next: "goals", unknown: ids.slice(3),
  advice: { documents: 2, keeps_existing: true, architecture: "basic", approach: "rag", reasons: [], before: [], unsupported: [], basis: { kind: "rule", evaluation_id: null, cases: 0 }, tools: [] },
  discovered: found,
  ...extra,
});

function open() {
  const posts: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push(JSON.parse(String(init.body)) as Record<string, unknown>);
    return new Response(JSON.stringify({ data: view() }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={["/projects/p1/purpose"]}><Routes><Route path="/projects/:pid/purpose" element={<PurposePage />} /></Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

it("자료에서 찾은 쓰임새는 근거와 함께 보이고, 고르기 전에는 저장하지 않는다", async () => {
  const posts = open();
  const user = userEvent.setup();
  expect(await screen.findByRole("heading", { name: "자료에서 찾은 쓰임새" })).toBeVisible();
  expect(screen.getByText(/매출.pdf 2쪽: “시트 2쪽 표1/)).toBeVisible();
  expect(screen.getByText(/규정.md: “휴가 규정…”/)).toBeVisible();
  expect(screen.getByText("근거 많음")).toBeVisible();
  expect(screen.getByText("근거 적음")).toBeVisible();
  expect(screen.getByLabelText("표의 숫자 계산하기")).not.toBeChecked();
  expect(posts).toEqual([]);
  const [pick] = screen.getAllByRole("button", { name: "목표로 고르기" });
  await user.click(pick!);
  expect(screen.getByLabelText("표의 숫자 계산하기")).toBeChecked();
  expect(screen.getByRole("button", { name: "고름" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "다음" }));
  expect(posts).toEqual([{ revision: 5, answers: { goals: ["numbers"] } }]);
});

it("찾은 것이 없으면 쓰임새 칸을 보이지 않는다", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ data: view({ discovered: { ...found, opportunities: [] } }) }), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={["/projects/p1/purpose"]}><Routes><Route path="/projects/:pid/purpose" element={<PurposePage />} /></Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  expect(await screen.findByLabelText("표의 숫자 계산하기")).toBeVisible();
  expect(screen.queryByText("자료에서 찾은 쓰임새")).toBeNull();
});
