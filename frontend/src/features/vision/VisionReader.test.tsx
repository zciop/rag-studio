import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VisionReader, visionOptions, type VisionPreview } from "./VisionReader";

const BASE: VisionPreview = {
  model: "nvidia/Nemotron-3.5-Super-VL", endpoint: "api.tokenfactory.nebius.com", pages: [1, 2], saved_pages: [], remaining: 0,
  tokens_out_max: 8192, cost_max: 21.5, price_updated_at: "2026-12-23", blocker: null,
};

function show(preview: VisionPreview, onRun = vi.fn()) {
  vi.stubGlobal("fetch", vi.fn((url: RequestInfo | URL) => Promise.resolve(new Response(JSON.stringify({ data: String(url).endsWith("/settings/budget") ? { krw_per_usd: 1400 } : preview }), { status: 200, headers: { "Content-Type": "application/json" } }))));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter><VisionReader pid="p" docId="d" kind="pdf" disabled={false} onRun={onRun} /></MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Nemotron VL로 스캔 쪽 읽기 (유료)" }));
  return onRun;
}

afterEach(() => vi.unstubAllGlobals());

describe("VisionReader", () => {
  it("비용을 확인하기 전에는 실행할 수 없다", async () => {
    const onRun = show(BASE);
    expect(await screen.findByText("2쪽 (1, 2)")).toBeInTheDocument();
    expect(await screen.findByText("21.5원 (약 $0.0154)", { exact: false })).toBeInTheDocument();
    const run = screen.getByRole("button", { name: "확인하고 읽기" });
    expect(run).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(run);
    expect(onRun).toHaveBeenCalledWith(visionOptions("pdf"));
    expect(visionOptions("png")).toMatchObject({ image_engine: "nebius-nemotron-vl", confirm_cost: true });
  });

  it("막힌 이유와 고칠 화면을 알려 준다", async () => {
    show({ ...BASE, cost_max: null, blocker: { code: "EXTERNAL_BLOCKED", message: "외부 전송이 차단돼 있어요" } });
    expect(await screen.findByRole("link", { name: "설정에서 고치기" })).toHaveAttribute("href", "/settings/security");
    expect(screen.getByRole("button", { name: "확인하고 읽기" })).toBeDisabled();
  });

  it("모두 읽은 문서는 확인 없이 저장한 결과를 다시 쓴다", async () => {
    show({ ...BASE, pages: [], saved_pages: [1, 2] });
    expect(await screen.findByRole("button", { name: "저장한 결과로 다시 만들기" })).toBeEnabled();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});
