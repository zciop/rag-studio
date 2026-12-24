import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { I18nProvider } from "../i18n";
import { FeedsPage } from "./FeedsPage";
import { SharePanel } from "./SharePanel";

afterEach(() => vi.unstubAllGlobals());

function open(node: React.ReactNode, routes: Record<string, (body: Record<string, unknown>) => unknown>) {
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.replace("/api/v1/projects/p1", "");
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    if (init?.method === "POST") posts.push({ path, body });
    return new Response(JSON.stringify({ data: routes[path](body) }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={["/projects/p1/feeds"]}><Routes><Route path="/projects/:pid/feeds" element={node} /></Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

const web = { id: "f1", provider: "tavily", name: "공지", config: { urls: ["https://a.com/1", "https://a.com/2"] }, status: "active", external: true, uses_credits: true, last_sync: null, items: {}, job_id: null };

it("외부로 나가는 연결은 동의를 모두 해야 동기화되고, 한 번 보내면 동의가 풀린다", async () => {
  const posts = open(<FeedsPage />, { "/feeds": () => [web], "/feeds/f1:sync": () => ({ job_id: "j" }) });
  const user = userEvent.setup();
  const row = within(await screen.findByRole("region", { name: "공지" }));
  const sync = row.getByRole("button", { name: "지금 동기화" });
  await user.click(row.getByLabelText("이 주소로 요청을 보내는 데 동의해요"));
  expect(sync).toBeDisabled();
  await user.click(row.getByLabelText("크레딧이나 사용량이 들 수 있다는 점을 확인했어요"));
  await user.click(sync);
  expect(posts).toEqual([{ path: "/feeds/f1:sync", body: { confirm_external: true, confirm_credits: true } }]);
  await vi.waitFor(() => expect(sync).toBeDisabled());
  expect(row.getByLabelText("이 주소로 요청을 보내는 데 동의해요")).not.toBeChecked();
});

it("폴더 연결은 외부 동의를 묻지 않고, 사라진 자료와 오류를 구분해 보여 준다", async () => {
  const folder = { ...web, provider: "folder", name: "문서함", config: { folder: "/docs" }, external: false, uses_credits: false, last_sync: { ended_at: "2026-12-24T00:00:00Z", counts: { new: 1, error: 1, unchanged: 0 }, error: null } };
  const entry = { id: "i1", origin: "a.md", title: null, sha256: "ab".repeat(32), document_id: "d1", state: "missing", error: null, fetched_at: null };
  open(<FeedsPage />, { "/feeds": () => [folder], "/feeds/f1": () => ({ ...folder, entries: [entry, { ...entry, id: "i2", origin: "b.md", document_id: null, state: "error", error: { code: "X", message: "읽지 못했어요" } }], changes: [{ id: "c", origin: "a.md", kind: "missing", created_at: "2026-12-24T00:00:00Z" }] }) });
  const row = within(await screen.findByRole("region", { name: "문서함" }));
  expect(row.getByRole("button", { name: "지금 동기화" })).toBeEnabled();
  expect(row.queryByRole("checkbox")).toBeNull();
  expect(row.getByRole("status")).toHaveTextContent("새 자료 1 · 실패 1");
  await userEvent.setup().click(row.getByRole("button", { name: "자료 보기" }));
  expect(await row.findByRole("link", { name: "a.md" })).toHaveAttribute("href", "/projects/p1/sources/d1/review");
  expect(row.getByText("읽지 못했어요")).toBeVisible();
  expect(row.getByText(/문서와 기록은 그대로 남겨요/)).toBeVisible();
});

it("질문을 담도록 바꾸면 이전 미리보기와 동의는 쓸 수 없다", async () => {
  const base = "/evaluations/e1";
  const posts = open(<SharePanel pid="p1" eid="e1" crowd={{ rated: 0, total: 3, mean: null, agreement: null, single_rater: 0 }} />, {
    [`${base}/trace:preview`]: (b) => ({ questions: 3, runs: 9, include_text: b.include_text, hidden: b.include_text ? { 이메일: 2 } : {}, sample: [{}], sha256: b.include_text ? "b" : "a" }),
    [`${base}/trace:send`]: () => ({ sent: 3 }),
  });
  const user = userEvent.setup();
  const trace = within(await screen.findByRole("region", { name: "실행 기록" }));
  await user.click(trace.getByRole("button", { name: "내보낼 내용 보기" }));
  await user.click(await trace.findByLabelText("내용을 확인했고 LangSmith로 보내는 데 동의해요"));
  await user.click(trace.getByLabelText("질문과 답도 담기 (개인정보는 가려요)"));
  expect(trace.queryByRole("button", { name: "LangSmith로 보내기" })).toBeNull();
  await user.click(trace.getByRole("button", { name: "내보낼 내용 보기" }));
  expect(await trace.findByText("가린 정보: 이메일 2")).toBeVisible();
  const send = trace.getByRole("button", { name: "LangSmith로 보내기" });
  expect(send).toBeDisabled();
  await user.click(trace.getByLabelText("내용을 확인했고 LangSmith로 보내는 데 동의해요"));
  await user.click(send);
  expect(await trace.findByText("3문항의 기록을 보냈어요.")).toBeVisible();
  expect(posts.at(-1)?.body).toEqual({ include_text: true, preview_sha256: "b", region: "us", confirm_external: true });
});
