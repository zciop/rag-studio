import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { SourceRiskItem, SourceRisks } from "../../api/client";
import { setTxLang } from "../../i18n/tx";
import { SourceRiskCard } from "./SourceRiskCard";

afterEach(() => {
  vi.unstubAllGlobals();
  setTxLang("ko");
});

function show(data: SourceRisks) {
  const urls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    urls.push(url);
    return new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/projects/p1/x"]}><Routes><Route path="/projects/:pid/x" element={<SourceRiskCard pid="p1" stamp="1" />} /></Routes></MemoryRouter>
    </QueryClientProvider>,
  );
  return urls;
}

const at = { revision_id: "r1", char_start: 10, char_end: 23 };
const items: SourceRiskItem[] = [
  { category: "missing", kind: "ocr_pages", severity: "high", document_id: "d2", revision_id: "r2", name: "스캔.pdf", page: 2, char_start: null, char_end: null, preview: null, pages: [2, 3], page_total: 2 },
  { category: "missing", kind: "file_rejected", severity: "high", document_id: null, revision_id: null, name: "program.exe", page: null, char_start: null, char_end: null, preview: null, error_code: "FILE_UNSUPPORTED" },
  { category: "pii", kind: "rrn", severity: "high", document_id: "d1", name: "신청서.md", page: null, preview: "******-*******", checked: true, ...at },
  { category: "pii", kind: "phone", severity: "medium", document_id: "d1", name: "신청서.md", page: 1, preview: "010-****-6789", checked: true, ...at },
  { category: "conflict", kind: "value_conflict", severity: "medium", document_id: "d3", name: "a.md", page: null, preview: "운영 기간은 30일입니다.", value: "30일", count: 1, ...at,
    other: { document_id: "d4", revision_id: "r4", name: "b.md", page: null, char_start: 0, char_end: 12, preview: "운영 기간은 45일입니다.", value: "45일" } },
  { category: "pii", kind: "bank_account", severity: "high", document_id: "d1", name: "신청서.md", page: null, preview: "***-***-**6789", checked: false, ...at },
];
const risks: SourceRisks = {
  counts: { pii: 3, conflict: 1, missing: 2, total: 6 },
  kinds: { bank_account: 1, file_rejected: 1, ocr_pages: 1, phone: 1, rrn: 1, value_conflict: 1 },
  severity: { high: 4, medium: 2, low: 0 }, items, truncated: false, documents_scanned: 3, documents_limited: false, conflict_pairs_limited: false,
  recall_measured: false, external_calls: 0,
};

it("위험을 종류별로 세고 가린 값과 문서·쪽만 보여 준다", async () => {
  const urls = show(risks);
  expect(await screen.findByText("확인할 위험 6건")).toBeInTheDocument();
  expect(urls[0]).toContain("/api/v1/projects/p1/sources:risks");
  expect(screen.getByText("개인정보 3")).toBeInTheDocument();
  expect(screen.getByText("값 상충 1")).toBeInTheDocument();
  expect(screen.getByText("빠진 자료 2")).toBeInTheDocument();
  expect(screen.getByText("010-****-6789")).toBeInTheDocument();
  expect(screen.getByText("******-*******")).toBeInTheDocument();
  expect(screen.getByText("2, 3쪽 등 2개 쪽")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "신청서.md" })[0]).toHaveAttribute("href", "/projects/p1/sources/d1/review");
  expect(screen.getByText("30일 ↔ 45일 · b.md")).toBeInTheDocument();
  // 다섯 건 뒤는 접어 둔다
  expect(screen.queryByText("***-***-**6789 · 앞뒤 낱말로 찾았어요")).not.toBeVisible();
  await userEvent.click(screen.getByText("나머지 1건 보기"));
  expect(screen.getByText("***-***-**6789 · 앞뒤 낱말로 찾았어요")).toBeVisible();
  expect(screen.getByText(/외부 호출 0회/)).toBeInTheDocument();
  expect(screen.getByText(/탐지율은 아직 없어요/)).toBeInTheDocument();
});

it("위험이 없으면 없다고만 말하고, 영어 화면도 같은 내용을 보여 준다", async () => {
  setTxLang("en");
  show({ ...risks, counts: { pii: 0, conflict: 0, missing: 0, total: 0 }, kinds: {}, severity: { high: 0, medium: 0, low: 0 }, items: [] });
  expect(await screen.findByText("The rules found no risks.")).toBeInTheDocument();
  expect(screen.getByText("Source risks")).toBeInTheDocument();
  expect(screen.queryByText(/Personal data/)).not.toBeInTheDocument();
});
