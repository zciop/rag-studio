import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "./App";
import { ToastProvider } from "./components/Toast";

type Handler = (url: string, init?: RequestInit) => { status?: number; data?: unknown; error?: unknown } | undefined;

function stubApi(handler: Handler) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const r = handler(url, init) ?? { status: 404, error: { code: "NOT_FOUND", message: "없음", retryable: false, request_id: "r" } };
      const body = r.error ? { error: r.error } : { data: r.data };
      return new Response(JSON.stringify(body), { status: r.status ?? 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  return calls;
}

function renderAt(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(routes(), { initialEntries: [path] });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return router;
}

const base: Handler = (url) => {
  if (url.endsWith("/auth/status")) return { data: { mode: "local", authenticated: true, configured: true, read_only: false } };
  if (url.endsWith("/health")) return { data: { ok: true, mode: "local", db: "sqlite" } };
  if (url.endsWith("/system/info")) return { data: { app_version: "0.0.1", schema_version: 1, mode: "local", python: "3.12", os: "Windows", db_dialect: "sqlite" } };
  if (url.endsWith("/settings/general")) return { data: { theme: "light" } };
  if (url.endsWith("/settings/budget")) return { data: { app_limit: 0, currency: "KRW", on_limit: "stop_save_partial", warn_ratio: 0.7 } };
  return undefined;
};

const project = { id: "prj_a", name: "규정 RAG", modes: ["build"], language: "ko", budget_limit: 0, settings: {}, is_sample: false, status: "active", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", archived_at: null, deleted_at: null };

afterEach(() => vi.unstubAllGlobals());

describe("G01-E 첫 실행", () => {
  it("프로젝트가 없으면 시작 방식 3가지와 환경 줄을 보여 준다", async () => {
    stubApi((u) => (u.includes("/projects") ? { data: [] } : base(u)));
    renderAt("/");
    expect(await screen.findByText("무엇을 만들거나 점검할지부터 고르세요")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "자료로 시작하기" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "샘플 프로젝트 열기" })).toBeEnabled();
    await waitFor(() => expect(screen.getByLabelText("이 PC 상태")).toHaveTextContent("로컬 모드 · DB sqlite"));
  });

  it("엔진에 연결하지 못하면 카드를 비활성화하고 이유를 알린다", async () => {
    stubApi((u) => (u.includes("/projects") ? { data: [] } : u.endsWith("/health") ? { status: 503, error: { code: "DOWN", message: "x", retryable: true, request_id: "r" } } : base(u)));
    renderAt("/");
    expect(await screen.findByText(/엔진을 시작하지 못했어요/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "자료로 시작하기" })).toBeDisabled();
  });
});

describe("G01 모든 프로젝트", () => {
  it("다음 할 일 버튼이 해당 화면 주소로 간다", async () => {
    stubApi((u) => {
      if (u.endsWith("/overview")) return { data: { project, next_action: { kind: "add_sources", label: "자료 추가하기", reason: "아직 자료가 없어요", href: "/projects/prj_a/sources" }, change_summary: "", stages: [], source_count: 0 } };
      if (/\/projects(?:\?|$)/.test(u)) return { data: [project] };
      if (u.endsWith("/projects/prj_a")) return { data: project };
      if (/\/(sources|quality-issues|snapshots)$/.test(u)) return { data: [] };
      return base(u);
    });
    const router = renderAt("/");
    await userEvent.click(await screen.findByRole("button", { name: "자료 추가하기" }));
    expect(router.state.location.pathname).toBe("/projects/prj_a/sources");
    expect(await screen.findByRole("heading", { name: /^자료$/ })).toBeVisible();
  });
});

describe("G02 새 프로젝트", () => {
  it("이름 검증 오류를 보여 주고 다음 버튼을 막는다", async () => {
    stubApi((u) => {
      if (u.includes("check-name")) return { data: { valid: false, duplicate: false, message: "이름에 쓸 수 없는 문자가 있어요: /" } };
      if (u.includes("/projects")) return { data: [] };
      return base(u);
    });
    renderAt("/");
    await userEvent.click(await screen.findByRole("button", { name: "자료로 시작하기" }));
    const dialog = await screen.findByRole("dialog");
    const name = within(dialog).getByLabelText("이름");
    expect(name).toHaveValue("새 RAG 1"); // 이름을 고민하지 않아도 바로 시작할 수 있다
    await userEvent.clear(name);
    await userEvent.type(name, "a/b");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("쓸 수 없는 문자");
    expect(within(dialog).getByRole("button", { name: "다음: 자료 추가" })).toBeDisabled();
  });

  it("두 번 눌러도 같은 Idempotency-Key로 한 번만 만든다", async () => {
    const calls = stubApi((u, init) => {
      if (u.includes("check-name")) return { data: { valid: true, duplicate: false, message: null } };
      if (u.endsWith("/projects") && init?.method === "POST") return { status: 201, data: project };
      if (u.includes("/projects")) return { data: [] };
      return base(u);
    });
    renderAt("/");
    await userEvent.click(await screen.findByRole("button", { name: "자료로 시작하기" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("이름"), "규정 RAG");
    const next = within(dialog).getByRole("button", { name: "다음: 자료 추가" });
    await waitFor(() => expect(next).toBeEnabled());
    await userEvent.dblClick(next);
    await screen.findByRole("button", { name: "자료 추가하기" });
    const posts = calls.filter((c) => c.url.endsWith("/projects") && c.init?.method === "POST");
    expect(posts).toHaveLength(1);
    const keys = new Set(posts.map((c) => (c.init?.headers as Record<string, string>)["Idempotency-Key"]));
    expect(keys.size).toBe(1);
  });
});
