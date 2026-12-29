import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { directionLabel, LanguageBreakdown, languageName } from "./LanguageBreakdown";
import { setTxLang } from "../../i18n/tx";
import type { LanguageBreakdownInfo, MetricResultInfo } from "../../api/client";

const metric = (value: number | null, extra: Partial<MetricResultInfo> = {}): MetricResultInfo =>
  ({ metric_id: "recall", metric_def_version: "1.0", value, n: 2, eligible: 2, scored: 2, failed: 0, excluded: 0, unsupported: 0, k: 5, is_estimate: false, ...extra });

const DATA: LanguageBreakdownInfo = {
  groups: [
    { query_language: "en", evidence_language: "ko", direction: "cross", n: 2, metrics: { recall: metric(0.5) } },
    { query_language: "ko", evidence_language: "ko", direction: "same", n: 3, metrics: { recall: metric(1, { n: 3, eligible: 3, scored: 3 }) } },
    { query_language: "ko", evidence_language: "none", direction: "undetermined", n: 1, metrics: { recall: metric(null, { n: 1, eligible: 0, scored: 0, excluded: 1 }) } },
  ],
  n: 6,
  labels: "DETECTED",
  language_rules_version: "1",
  translation: false,
  external_calls: 0,
  independent: false,
};

function show(data: object = DATA, enabled = true) {
  const fetcher = vi.fn((url: RequestInfo | URL) => Promise.resolve(new Response(JSON.stringify({ data, url: String(url) }), { status: 200, headers: { "Content-Type": "application/json" } })));
  vi.stubGlobal("fetch", fetcher);
  const view = render(<QueryClientProvider client={new QueryClient()}><LanguageBreakdown pid="p" eid="e" k={5} enabled={enabled} stamp={6} /></QueryClientProvider>);
  return { fetcher, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  act(() => setTxLang("ko"));
});

describe("LanguageBreakdown", () => {
  it("방향별 행을 보이고, 교차 언어 행에 표시를 붙이고, 값이 없으면 —를 쓴다", async () => {
    const { fetcher, view } = show();
    expect(await screen.findByText("영어 질문 → 한국어 근거", { exact: false })).toBeInTheDocument();
    expect(String(fetcher.mock.calls[0]?.[0])).toContain("/projects/p/evaluations/e/breakdown?by=language");
    const rows = view.container.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(3);
    const cross = view.container.querySelector('tr[data-direction="cross"]')!;
    expect(cross.textContent).toContain("교차 언어");
    expect(cross.textContent).toContain("0.50");
    expect(view.container.querySelector('tr[data-direction="same"]')!.textContent).not.toContain("교차 언어");
    expect(screen.getAllByText("교차 언어")).toHaveLength(1);
    const none = view.container.querySelector('tr[data-direction="undetermined"]')!;
    expect(none.textContent).toContain("한국어 질문 → 정답 근거 없음");
    expect([...none.querySelectorAll("td")].map((td) => td.textContent)).toEqual(expect.arrayContaining(["—"]));
    expect(screen.getByText("번역은 하지 않았어요", { exact: false })).toBeInTheDocument();
  });

  it("평가가 끝나기 전에는 불러오지 않는다", () => {
    const { fetcher, view } = show(DATA, false);
    expect(fetcher).not.toHaveBeenCalled();
    expect(view.container.textContent).toBe("");
  });

  it("결과가 없으면 빈 상태를, 실패하면 오류를 보인다", async () => {
    show({ ...DATA, groups: [] });
    expect(await screen.findByText("아직 결과가 없어요")).toBeInTheDocument();
    vi.unstubAllGlobals();
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ error: { code: "NOT_FOUND", message: "평가를 찾을 수 없어요", retryable: false, request_id: "r" } }), { status: 404, headers: { "Content-Type": "application/json" } }))));
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><LanguageBreakdown pid="p" eid="e2" k={5} enabled stamp={1} /></QueryClientProvider>);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("영어 화면에는 한국어가 남지 않는다", async () => {
    act(() => setTxLang("en"));
    const { view } = show();
    expect(await screen.findByText("English question → Korean evidence", { exact: false })).toBeInTheDocument();
    expect(view.container.textContent).toContain("Cross-language");
    expect(view.container.textContent).toContain("Recall@5 by language direction");
    expect(view.container.textContent).not.toMatch(/[가-힣]/);
  });

  it("근거를 읽지 못하거나 질문 언어를 정하지 못하면 그렇다고 말한다", () => {
    expect(directionLabel({ query_language: "unknown", evidence_language: "unknown" })).toBe("질문 언어 알 수 없음 → 근거 언어 알 수 없음");
    act(() => setTxLang("en"));
    expect(directionLabel({ query_language: "ja", evidence_language: "none" })).toBe("Japanese question → No correct evidence");
  });

  it("모든 언어 코드에 두 언어 이름이 있다", () => {
    const codes = ["ko", "en", "ja", "zh", "latin", "mixed", "unknown", "none"];
    const ko = codes.map(languageName);
    act(() => setTxLang("en"));
    const en = codes.map(languageName);
    expect(ko.every((name) => /[가-힣]/.test(name))).toBe(true);
    expect(en.every((name) => !/[가-힣]/.test(name))).toBe(true);
    expect(new Set(en).size).toBe(codes.length);
  });
});
