import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setTxLang } from "../../i18n/tx";
import { EasyResultCard } from "./EasyResultCard";
import { ConditionCheck, PairedCard } from "./PairedCard";
import { changeText, type Counts, type EasyResultData, type PairedResult } from "./result";

const counts = (x: Partial<Counts> = {}): Counts => ({ right: 0, mixed: 0, wrong: 0, answered: 0, held: 0, refused: 0, unsupported: 0, failed: 0, ...x });
const paired = (x: Partial<PairedResult> = {}): PairedResult => ({
  primary_metric: "ndcg", total: 40, counts: { before: counts({ right: 30, wrong: 10 }), after: counts({ right: 35, wrong: 5 }) },
  scores: { n: 40, before: 0.7, after: 0.8, diff: 0.1 }, ci95: [0.02, 0.18], p95_ms: { before: 10, after: null }, cost: { before: 0, after: 0 },
  decision: "review", reasons: [], small_sample: false,
  changes: [{ case_id: "c1", seq: 3, before: { id: "r1", outcome: "wrong", score: 0 }, after: { id: "r2", outcome: "right", score: 1 } }], ...x,
});
const easy = (x: Partial<EasyResultData> = {}): EasyResultData => ({
  evaluation_id: "e2", status: "measured", total: 40, graded: 40, counts: counts({ right: 38, wrong: 2 }), correct: 38, small_sample: false, needed: 30,
  wrong: [{ id: "r9", seq: 9, outcome: "wrong", new: true }, { id: "r8", seq: 12, outcome: "wrong", new: false }], new_wrong: 1,
  previous: { evaluation_id: "e1", same_setup: false, paired: paired() }, ...x,
});
const show = (node: ReactElement, data?: unknown) => {
  if (data) vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ data }), { headers: { "content-type": "application/json" } }))));
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
};
const result = (x: Partial<EasyResultData> = {}) => show(<EasyResultCard pid="p" eid="e2" stamp={1} />, easy(x));

afterEach(() => { vi.unstubAllGlobals(); setTxLang("ko"); });

describe("쉬운 결과", () => {
  it("맞힌 수, 새 오답, 차이와 구간을 보이고 틀린 답으로 이어진다", async () => {
    result();
    expect(await screen.findByText("40개 중 38개를 맞혔어요.")).toBeVisible();
    expect(screen.getByText(/이번에 틀린 답이 1개예요/)).toBeVisible();
    expect(screen.getByText(/\+0\.100 \(95% 구간 \+0\.020 ~ \+0\.180, 40문항\) — 점수가 올랐어요/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "틀린 답 보기 (2)" }));
    expect(screen.getByRole("link", { name: "Q-009" })).toHaveAttribute("href", "/projects/p/evaluations/e2/cases/r9");
    expect(screen.getAllByText("새로 틀림")).toHaveLength(1);
  });

  it("0점과 재지 않은 것을 다르게 보인다", async () => {
    const zero = result({ correct: 0, counts: counts({ wrong: 40 }) });
    expect(await screen.findByText("40개 중 0개를 맞혔어요.")).toBeVisible();
    zero.unmount();
    result({ status: "unmeasured", correct: null, graded: 0, counts: null, wrong: [], new_wrong: null, previous: null });
    expect(await screen.findByText(/맞힌 수: —/)).toBeVisible();
    expect(screen.getByText("미측정")).toBeVisible();
    expect(screen.queryByText(/0개를 맞혔어요/)).toBeNull();
    expect(screen.queryByText(/틀린 답이 없어요/)).toBeNull();
  });

  it("표본이 적으면 점수가 올라도 나아졌다고 하지 않는다", async () => {
    result({ graded: 5, total: 7, small_sample: true, previous: { evaluation_id: "e1", same_setup: true, paired: paired({ small_sample: true }) } });
    expect(await screen.findByText("표본 부족")).toBeVisible();
    expect(screen.getByText(/표본이 적어 나아졌는지 말할 수 없어요/)).toBeVisible();
    expect(screen.getByText("전체 7문항 중 2문항은 채점하지 못해 뺐어요.")).toBeVisible();
    expect(screen.queryByText(/점수가 올랐어요/)).toBeNull();
  });

  it("영어 화면에는 한글이 없다", async () => {
    setTxLang("en");
    const { container } = result();
    fireEvent.click(await screen.findByRole("button", { name: "View errors (2)" }));
    expect(container.textContent).not.toMatch(/[가-힣]/);
  });
});

describe("비교", () => {
  it("구간이 0을 포함하면 우연일 수 있다고 말한다", () => {
    expect(changeText(paired({ ci95: [-0.01, 0.2] }))).toContain("우연일 수 있어요");
    expect(changeText(paired({ ci95: [-0.3, -0.1] }))).toContain("점수가 내렸어요");
    expect(changeText(paired({ scores: { n: 0, before: 0, after: 0, diff: 0 }, ci95: null }))).toContain("알 수 없어요");
  });

  it("조건이 다르면 다른 항목을 펼쳐 보이고 우세를 말하지 않는다", () => {
    show(<ConditionCheck comparable={false} conditions={[{ key: "k", label: "k", a: 5, b: 1, same: false }, { key: "s", label: "스냅샷", a: null, b: null, same: true }]} />);
    expect(screen.getByText("우세를 판정하지 않아요")).toBeVisible();
    expect(screen.getByText("다름")).toBeVisible();
    expect(screen.getAllByText("—")).toHaveLength(2);
  });

  it("차이 보기를 누르면 두 평가의 문항으로 갈 수 있고, 채점하지 못한 점수는 —이다", () => {
    show(<PairedCard pid="p" a="e1" b="e2" paired={paired({ scores: { n: 0, before: 0, after: 0, diff: 0 } })} />);
    expect(screen.queryByText("Q-003")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "차이 보기 (1)" }));
    expect(screen.getByRole("link", { name: "틀림 0.000" })).toHaveAttribute("href", "/projects/p/evaluations/e1/cases/r1");
    expect(screen.getByRole("link", { name: "맞음 1.000" })).toHaveAttribute("href", "/projects/p/evaluations/e2/cases/r2");
    expect(screen.getByRole("row", { name: "nDCG — —" })).toBeVisible();
  });

  it("검색만 잰 평가의 답변 결과는 0이 아니라 —이다", () => {
    setTxLang("en");
    const { container } = show(<PairedCard pid="p" a="e1" b="e2" paired={paired({ counts: null })} />);
    expect(screen.getByRole("row", { name: "Answer results — —" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Review differences (1)" }));
    expect(container.textContent).not.toMatch(/[가-힣]/);
  });
});
