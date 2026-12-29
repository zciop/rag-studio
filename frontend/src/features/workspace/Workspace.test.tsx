import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError, type PurposeView, type ToolRunView } from "../../api/client";
import { I18nProvider } from "../../i18n";
import { AdoptionProblem } from "../adoption/Adoption";
import { PurposePage } from "./PurposePage";
import { ToolRunPage } from "./ToolRunPage";

afterEach(() => vi.unstubAllGlobals());

function open(path: string, route: string, node: React.ReactNode, routes: Record<string, (body: Record<string, unknown>) => unknown>) {
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const at = url.replace("/api/v1/projects/p1", "");
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (init?.method === "POST") posts.push({ path: at, body });
    return new Response(JSON.stringify({ data: routes[`${init?.method ?? "GET"} ${at}`]!(body) }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={[path]}><Routes><Route path={route} element={node} /></Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

const ids = ["target", "purpose", "role", "goals", "personal", "external", "budget", "expertise"];
const purpose = (answers: Record<string, string>, skipped: string[] = [], extra: Partial<PurposeView> = {}): PurposeView => ({
  status: "open", revision: 3, result: null, suggested: { role: ["student"], goals: [] },
  steps: ids.map((id) => ({ id, state: id in answers ? "answered" : skipped.includes(id) ? "skipped" : "open", value: answers[id] ?? "UNKNOWN" })),
  next: ids.find((id) => !(id in answers) && !skipped.includes(id)) ?? null,
  unknown: ids.filter((id) => !(id in answers)),
  advice: { documents: 2, keeps_existing: true, architecture: "basic", approach: "rag", reasons: [], before: [], unsupported: [{ id: "SEND", requested: true }], basis: { kind: "rule", evaluation_id: null, cases: 0 }, tools: [] },
  ...extra,
});

it("짐작한 역할은 제안으로만 보이고, 건너뛴 답은 모름으로 남는다", async () => {
  const posts = open("/projects/p1/purpose", "/projects/:pid/purpose", <PurposePage />, {
    "GET /purpose": () => purpose({ target: "current", purpose: "시험 공부" }),
    "POST /purpose": () => purpose({ target: "current", purpose: "시험 공부" }, ["role"], { revision: 4 }),
  });
  const user = userEvent.setup();
  expect(await screen.findByText(/이쪽 같아요: 학생/)).toBeVisible();
  expect(screen.getByRole("button", { name: "학생" })).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText(/메일이나 메시지를 대신 보내지 않아요/)).toBeVisible();
  expect(screen.getByText(/아직 평가하지 않았어요/)).toBeVisible();
  expect(screen.getByText(/지금 구성은 바꾸지 않아요/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "모르겠어요 · 건너뛰기" }));
  expect(posts).toEqual([{ path: "/purpose", body: { revision: 3, skip: ["role"] } }]);
  const row = within((await screen.findByText("건너뜀")).closest("li")!);
  expect(row.getByText("역할")).toBeVisible();
  expect(row.getByText("모름")).toBeVisible();
});

const run: ToolRunView = {
  id: "r1", tool_id: "practice", status: "partial", job_id: "j", error: null, external_calls: 0, cost: 0, created_at: "2026-12-28T00:00:00Z", stale: true,
  held: [{ item: null, status: "UNKNOWN", reason_code: "NOT_ENOUGH_MATERIAL" }], solved: {}, wrong: [],
  result: { items: [{ id: "q1", question: "캠핑 정원은?" }, { id: "q2", question: "대출 기간은?" }] },
};
const evidence = { document_id: "d", revision_id: "v", page: 2, char_start: 0, char_end: 5, name: "안내.md", quote: "캠핑 정원은 12명입니다.", verified: true };

it("정답은 답한 뒤에만 보이고, 틀린 문제만 다시 풀 수 있다", async () => {
  const posts = open("/projects/p1/tools/r1", "/projects/:pid/tools/:rid", <ToolRunPage />, {
    "GET /tool-runs/r1": () => run,
    "POST /tool-runs/r1/attempts": () => ({ ...run, wrong: ["q1"], solved: { q1: { grade: "wrong", response: "9명", tries: 1, answer: "12명", evidence: [evidence] } } }),
  });
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("1번 답"), "9명");
  expect(screen.queryByText("12명")).toBeNull();
  expect(screen.getByText(/자료가 바뀌었어요/)).toBeVisible();
  expect(screen.getByText(/요청한 수보다 적어요/)).toBeVisible();
  await user.click(screen.getAllByRole("button", { name: "채점하기" })[0]!);
  expect(posts[0]!.body).toEqual({ item: "q1", response: "9명" });
  expect(await screen.findByText("12명")).toBeVisible();
  expect(screen.getByText("캠핑 정원은 12명입니다.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "틀린 문제만 다시 풀기" }));
  expect(screen.queryByLabelText("2번 답")).toBeNull();
  expect(screen.getByText("12명")).not.toBeVisible(); // 다시 풀 때는 정답을 접어 둔다
});

const refused = (code: string, decision: string, must: string[]) => new ApiError(409, { code, message: "x", retryable: false, request_id: "r", details: { decision, must_accept: must, reasons: must.map((c) => ({ code: c, count: 2 })) } });

it("잃는 것은 하나씩 모두 받아들여야 적용하고, 막힌 후보에는 적용 버튼이 없다", async () => {
  const accept = vi.fn();
  const user = userEvent.setup();
  const { rerender } = render(<AdoptionProblem error={refused("ADOPTION_REVIEW_REQUIRED", "review", ["LOST_CORRECT", "SLOWER"])} onAccept={accept} />);
  const apply = screen.getByRole("button", { name: "받아들이고 적용" });
  await user.click(screen.getByLabelText(/전에 맞힌 문항 2개를 놓쳐요/));
  expect(apply).toBeDisabled();
  await user.click(screen.getByLabelText(/답이 느려졌어요/));
  await user.click(apply);
  expect(accept).toHaveBeenCalledWith(["LOST_CORRECT", "SLOWER"]);
  rerender(<AdoptionProblem error={refused("ADOPTION_BLOCKED", "blocked", ["LOST_CORRECT"])} onAccept={accept} />);
  expect(screen.getByText("적용 차단")).toBeVisible();
  expect(screen.queryByRole("button")).toBeNull();
});
