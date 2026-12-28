import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { CellReviewData, RecoveredCell } from "../../api/client";
import { api } from "../../api/client";
import { CellComparison } from "./CellComparison";

const loc = (char_start: number) => ({ document_id: "d", revision_id: "r2", page: 1, char_start, char_end: char_start + 20 });
const cell = (address: string, value: string, start: number, extra: Partial<RecoveredCell> = {}): RecoveredCell => ({
  char_start: start, address, part: `${address} (2025): ${value}`, page: 1, sheet: "표 1", row: "클라우드 매출", field: "2025", value, unit: "억원",
  evidence_state: "UNKNOWN", check: "no_text_layer", conflict: null, review: null, group: "open", can_decide: true, locator: loc(start), ...extra,
});
const data = (over: Partial<CellReviewData> = {}): CellReviewData => ({
  revision: { id: "r2" } as CellReviewData["revision"], current: true, base_revision_id: null,
  before: { revision_id: "r1", seq: 1, parser: "pdf", pages: { "1": "클라우드 매출 20 130" } },
  counts: { total: 3, verified: 0, open: 2, conflict: 1, rejected: 0, approved: 0 },
  items: [
    cell("B3", "20", 10), cell("C3", "30", 10),
    cell("C4", "57", 40, { row: "광고 매출", evidence_state: "CONFLICT", check: "text_layer_conflict", group: "conflict", can_decide: false, conflict: { read: "57", source: "광고 매출 75" } }),
  ],
  ...over,
});
const show = (d: CellReviewData, onSaved = vi.fn()) => {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><CellComparison pid="p" doc="d" data={d} page={1} original={<i>원본 그림</i>} onSaved={onSaved} /></MemoryRouter></QueryClientProvider>);
  return onSaved;
};

afterEach(() => vi.restoreAllMocks());

test("원본·복구 전 글·복구한 칸을 함께 보이고 충돌 칸은 고를 수 없다", () => {
  show(data());
  expect(screen.getByText("원본 그림")).toBeInTheDocument();
  expect(screen.getByText("클라우드 매출 20 130")).toBeInTheDocument();
  const row = (name: RegExp) => screen.getByRole("row", { name });
  expect(within(row(/^B3|B3 /)).getByText("같은 값 있음")).toBeInTheDocument();
  expect(within(row(/C3 /)).getByText("없던 값")).toBeInTheDocument(); // 130 안의 30은 같은 값이 아니다
  expect(within(row(/C4 /)).getByText("읽은 값 57 · 원본 광고 매출 75")).toBeInTheDocument();
  expect(screen.queryByLabelText("C4 칸 선택")).toBeNull();
});

test("비교했다고 표시해야 승인할 수 있고, 고른 칸만 보낸다", async () => {
  const post = vi.spyOn(api, "post").mockResolvedValue({ revision_id: "r3" });
  const saved = show(data());
  expect(screen.getByRole("button", { name: "변경 검토" })).toBeDisabled();
  fireEvent.click(screen.getByLabelText("클라우드 매출 행 전체 선택"));
  fireEvent.click(screen.getByLabelText("B3 칸 선택"));
  fireEvent.click(screen.getByRole("button", { name: "변경 검토" }));
  const approve = screen.getByRole("button", { name: "맞는 값으로 승인" });
  expect(approve).toBeDisabled();
  fireEvent.click(screen.getByLabelText("값·행·열·단위를 원본과 하나씩 비교했어요"));
  fireEvent.click(approve);
  await vi.waitFor(() => expect(saved).toHaveBeenCalledWith("r3"));
  expect(post).toHaveBeenCalledWith("/projects/p/sources/d/revisions/r2/cells:review", {
    confirmed: true, items: [{ char_start: 10, address: "C3", part: "C3 (2025): 30", decision: "approve" }],
  });
});

test("과거 버전은 보기만 한다", () => {
  show(data({ current: false }));
  expect(screen.getByText("과거 버전이라 보기만 할 수 있어요.")).toBeInTheDocument();
  expect(screen.queryByLabelText("B3 칸 선택")).toBeNull();
});
