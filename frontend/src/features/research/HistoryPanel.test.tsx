import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { I18nProvider } from "../../i18n";
import { HistoryPanel } from "./HistoryPanel";
import type { HistoryItem } from "./types";

afterEach(() => vi.unstubAllGlobals());

const row = (id: string, over: Partial<HistoryItem> = {}): HistoryItem => ({
  id, kind: "improve", status: "completed", reason: null, phase: null, purpose: `목적 ${id}`, source: "rules", model: null, created_at: "2026-12-24T00:00:00Z", ended_at: null,
  sources: { snapshot_id: "snap", seq: 2, missing: false, total: 3, deleted: 0, deleted_names: [] }, dataset: null, failures: { total: 8, failed: 3, causes: { retrieval_miss: 3 } }, blockers: [], ...over,
});
const tone = { running: "progress", interrupted: "warn", failed: "err", cancelled: "neutral", completed: "ok", awaiting_approval: "warn", approved: "ok", rolled_back: "neutral" } as const;
const Where = () => <output data-testid="where">{useLocation().search}</output>;

function open(all: HistoryItem[], answer: HistoryItem[] = [], at = "") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => { asked.push(url); return new Response(JSON.stringify({ data: answer }), { status: 200 }); }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider initialLang="ko"><MemoryRouter initialEntries={[`/projects/p1/research${at}`]}><HistoryPanel pid="p1" all={all} tone={tone} title={(r) => r.purpose} /><Where /></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return asked;
}

it("삭제된 자료와 재현할 수 없는 이유를 기록에 그대로 남긴다", () => {
  const asked = open([row("a", { sources: { snapshot_id: "snap", seq: 2, missing: false, total: 3, deleted: 2, deleted_names: ["휴가.md", null] }, blockers: ["SOURCES_DELETED"] })]);
  const item = screen.getByText("목적 a").closest("li")!;
  expect(within(item).getByText("삭제된 자료 2개")).toBeVisible();
  expect(within(item).getByText("삭제된 자료: 휴가.md, 이름 기록 없음")).toBeVisible();
  expect(within(item).getByText("재현할 수 없음: 평가에 쓴 자료가 삭제됐어요.")).toBeVisible();
  expect(within(item).getByRole("link", { name: /^기록 열기: 목적 a/ })).toHaveAttribute("href", "/projects/p1/research/a");
  expect(asked).toEqual([]); // 조건이 없으면 이미 받은 목록을 쓴다
});

it("조건을 주소에 남기고, 맞는 기록이 없다고 지워졌다고 하지 않는다", async () => {
  const asked = open([row("a"), row("b")]);
  const user = userEvent.setup();
  await user.selectOptions(screen.getByLabelText("실패 원인"), "retrieval_miss");
  await user.type(screen.getByLabelText("시작일"), "2026-12-01");
  await user.type(screen.getByLabelText("실패·질문으로 찾기"), "연차");
  await waitFor(() => expect(screen.getByTestId("where").textContent).toContain("q="));
  expect(await screen.findByText(/기록은 지워지지 않았어요/)).toBeVisible();
  const last = new URL(asked.at(-1)!, "http://x").searchParams;
  expect([last.get("cause"), last.get("q"), last.get("since")]).toEqual(["retrieval_miss", "연차", new Date("2026-12-01T00:00:00").toISOString()]);
  await user.click(screen.getByRole("button", { name: "조건 지우기" }));
  expect(await screen.findByText("목적 b")).toBeVisible();
  expect(screen.getByTestId("where").textContent).toBe("");
});
