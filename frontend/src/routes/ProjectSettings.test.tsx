import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { I18nProvider } from "../i18n";
import { ProjectSettings } from "./ProjectSettings";

afterEach(() => vi.unstubAllGlobals());

const project = { id: "p1", name: "처음 이름", modes: ["rag"], language: "ko", budget_limit: 0, settings: {}, is_sample: false, status: "active", created_at: "2026-12-29T00:00:00Z", updated_at: "2026-12-29T00:00:00Z", archived_at: null, deleted_at: null };

it("저장에 성공하면 다시 불러오기 전에 나가도 저장하지 않은 변경으로 묻지 않는다", async () => {
  let gets = 0;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const json = (data: unknown) => new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });
    if (url.endsWith("/settings/budget")) return json({ app_limit: 100000 });
    if (init?.method === "PATCH") return json({ ...project, ...JSON.parse(String(init.body)), updated_at: "2026-12-29T00:00:01Z" });
    gets += 1;
    // 저장 뒤 다시 불러오기는 끝나지 않게 둔다(느린 서버). 그동안에도 나가기를 막지 않아야 한다.
    return gets === 1 ? json(project) : new Promise<Response>(() => {});
  }));
  const router = createMemoryRouter([
    { path: "/projects/:pid/settings", element: <><ProjectSettings /><Link to="/elsewhere">다른 곳</Link></> },
    { path: "/elsewhere", element: <p>다른 화면</p> },
  ], { initialEntries: ["/projects/p1/settings"] });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><ToastProvider><RouterProvider router={router} /></ToastProvider></I18nProvider>
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  const name = await screen.findByLabelText("이름");
  await user.clear(name);
  await user.type(name, "저장한 이름");
  await user.click(screen.getByRole("button", { name: "변경 저장" }));
  expect(await screen.findByText("설정을 저장했어요 — 이 프로젝트에만 적용돼요.")).toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "다른 곳" }));
  expect(await screen.findByText("다른 화면")).toBeInTheDocument();
  expect(screen.queryByRole("dialog", { name: "저장하지 않은 변경이 있어요" })).toBeNull();
});
