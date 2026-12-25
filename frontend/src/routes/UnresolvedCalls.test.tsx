import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { UnresolvedCalls } from "./AppSettings";

const ITEM = { id: "r1", project_id: "p", provider_id: "nebius", model: "nvidia/Nemotron-3.5-Super-VL", state: "unknown", estimate: 12.5, error: "LLM_TIMEOUT", request_id: null, created_at: "2026-12-26T00:00:00Z" };
const json = (data: unknown) => new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });

afterEach(() => vi.unstubAllGlobals());

describe("UnresolvedCalls", () => {
  it("실제 청구 금액을 적어야 정리할 수 있고, 정리하면 목록에서 사라진다", async () => {
    const fetcher = vi.fn((_url: RequestInfo | URL, init?: RequestInit) => Promise.resolve(json(init?.method === "POST" ? [] : [ITEM])));
    vi.stubGlobal("fetch", fetcher);
    render(<QueryClientProvider client={new QueryClient()}><UnresolvedCalls /></QueryClientProvider>);
    const save = await screen.findByRole("button", { name: "정리하기" });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "-1" } });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "0" } });
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByRole("button", { name: "정리하기" })).toBeNull());
    const post = fetcher.mock.calls.find(([, init]) => init?.method === "POST");
    expect(String(post?.[0])).toContain("/usage/unresolved/r1:resolve");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ cost: 0, confirmed: true });
  });
});
