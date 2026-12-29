import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { AutoDesign, AutoMeasure, AutoReading, EvaluationSummary, SourceAnalysis } from "../../api/client";
import { AutoDesignPage } from "./AutoDesignPage";
import { ReadinessCard, ScoreStatus } from "./AutoEvaluationCard";
import { SourceAnalysisCard } from "./SourceAnalysisCard";

afterEach(() => vi.unstubAllGlobals());

function show(node: React.ReactNode, routes: Record<string, unknown>) {
  const posts: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push(url);
    return new Response(JSON.stringify({ data: routes[url.replace("/api/v1/projects/p1", "")] ?? {} }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/projects/p1/x"]}><Routes><Route path="/projects/:pid/x" element={node} /></Routes></MemoryRouter>
    </QueryClientProvider>,
  );
  return posts;
}

const analysis: SourceAnalysis = {
  inputs: { total: 3, included: 1, pending: 0, excluded: 2, by_state: {} },
  excluded: [
    { name: "잠긴.pdf", document_id: "d2", state: "failed", retry: true, error: { code: "X", message: "암호가 걸려 있어요" } },
    { name: "사본.md", document_id: "d1", state: "duplicate", retry: false, error: null, same_as: "원본.md" },
  ],
  documents: [{ document_id: "d1", name: "원본.md", quality: "good", newer: null, domain: "finance", domain_evidence: [{ term: "매출", quote: "매출은" }, { term: "배당", quote: "배당" }, { term: "자산", quote: "자산" }] }],
  summary: { documents: 1, kinds: { md: 1 }, languages: { ko: 1 }, domains: { finance: 1 }, with_tables: 0, scanned_pages: 0, image_regions: 0, unchecked_pdfs: 0, independent_groups: 1 },
  conflicts: [], next: "goal",
};
const card = (retry = vi.fn()) => <SourceAnalysisCard pid="p1" stamp="1" busy={false} onUpload={vi.fn()} onRetry={retry} />;

it("올린 파일 수를 빠짐없이 나누고, 실패한 파일만 다시 읽게 한다", async () => {
  const retry = vi.fn();
  show(card(retry), { "/source-analysis": analysis });
  expect(await screen.findByText("올린 파일 3개 = 읽음 1 + 제외 2")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "목적 선택" })).toHaveAttribute("href", "/projects/p1/auto");
  await userEvent.click(screen.getByText("제외된 파일 2개와 이유"));
  const again = screen.getAllByRole("button", { name: "다시 읽기" });
  expect(again).toHaveLength(1);
  await userEvent.click(again[0]!);
  expect(retry).toHaveBeenCalledWith("d2");
});

it("분야는 추정이라고 밝히고 근거 낱말을 보여 준다", async () => {
  show(card(), { "/source-analysis": analysis });
  expect(await screen.findByText("분야(추정)")).toBeInTheDocument();
  expect(screen.getByText("재무 1")).toBeInTheDocument();
  expect(screen.getByText(/“매출”, “배당”, “자산”/)).toBeInTheDocument();
  expect(screen.getByText(/구성을 고르는 데는 쓰지 않아요/)).toBeInTheDocument();
});

it("읽힌 자료가 없으면 목적 선택 대신 복구를 권한다", async () => {
  show(card(), { "/source-analysis": { ...analysis, inputs: { ...analysis.inputs, included: 0 }, documents: [], summary: { ...analysis.summary, documents: 0 }, next: "recover" } });
  expect(await screen.findByRole("button", { name: "다른 파일 올리기" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "목적 선택" })).toBeNull();
});

const m: AutoMeasure = { answerable: 20, unanswerable: 6, right: 12, mixed: 1, wrong: 2, held: 5, unsupported: 1, gold_found: 18, other_document: 0, p50_ms: 3, p95_ms: null };
const design: AutoDesign = {
  estimate: { documents: 4, seconds: null, cost: 0, external_calls: 0, keeps_existing: false, dense_ready: false },
  run: null,
};

it("잰 적 없는 시간은 —로 두고, 한 번 누르면 한 번만 시작한다", async () => {
  const posts = show(<AutoDesignPage />, { "/auto-design": design });
  const start = await screen.findByRole("button", { name: "로컬에서 시작" });
  expect(screen.getByText(/아직 잰 적이 없어요/)).toHaveTextContent("—");
  expect(screen.getByText("0원 · 외부로 보내지 않아요")).toBeInTheDocument();
  await userEvent.click(start);
  expect(posts).toEqual(["/api/v1/projects/p1/auto-design"]);
});

it("결과는 맞음과 값 섞임·틀림·보류를 나눠 보이고 참고값이라고 알린다", async () => {
  const stages = ["snapshot", "questions", "candidates", "chunking", "answer", "apply"].map((stage) => ({ stage, done: true }));
  show(<AutoDesignPage />, { "/auto-design": { estimate: { ...design.estimate, keeps_existing: true }, run: {
    job_id: "j", status: "succeeded", cancel_requested: false, error: null, progress: { done: 6, total: 6 }, stages,
    result: { active: false, version_id: "v", picked: "balanced", decision: "RECOMMENDED_HELD", reasons: [], chunk_chars: 800, measured: m, alternatives: [{ id: "fast", measured: m }], dimensions: [{ name: "embedding", compared: false, reason: "MODEL_NOT_INSTALLED" }] },
  } } satisfies AutoDesign });
  expect(await screen.findByText(/맞음 12 · 값 섞임 1 · 틀림 2 · 보류 5/)).toHaveTextContent("근거 없이 답함 1");
  expect(screen.getByText(/품질을 확정하지 않아요/)).toBeInTheDocument();
  expect(screen.getByText(/지금 쓰는 구성은 그대로예요/)).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "질문하기" })).toBeNull();
  expect(within(screen.getByRole("table")).getByText("—")).toBeInTheDocument();
});

const finished = (reading: AutoReading): AutoDesign => ({ ...design, run: {
  job_id: "j", status: "succeeded", cancel_requested: false, error: null, progress: { done: 7, total: 7 }, stages: [{ stage: "reading", done: true }],
  result: { active: true, version_id: "v", picked: "balanced", decision: "RECOMMENDED_HELD", reasons: [], chunk_chars: 800, measured: m, alternatives: [], dimensions: [{ name: "parsing", compared: true, reason: "SAME_QUESTIONS", count: 6, scanned: 2 }], reading },
} });
const readers = [{ id: "pdf.pypdf", measured: { ...m, right: 0 } }, { id: "pdf.recovered", measured: m }, { id: "pdf.layout", error: "PDF_LAYOUT_FAILED" }];

it("더 나은 읽기 방법은 제안만 하고, 자료를 바꾸지 않았다고 알린다", async () => {
  show(<AutoDesignPage />, { "/auto-design": finished({ current: "pdf.pypdf", picked: "pdf.recovered", decision: "MEASURED_BETTER", documents: 6, rows: readers }) });
  const part = within(await screen.findByRole("region", { name: "읽기 방법 비교", hidden: true }));
  expect(part.getByText(/추천 읽기 방법: 표·단 복구 읽기/)).toHaveTextContent("자료는 바꾸지 않았어요");
  expect(part.getByText("읽기 실패")).toBeInTheDocument();
  expect(part.getByText(/OCR과 외부 판독은 비교하지 않았어요/)).toBeInTheDocument();
  expect(screen.getByText(/글자가 없는 2쪽/)).toBeInTheDocument();
});

it("근거 없는 답이 늘어 막힌 읽기 방법은 권하지 않는다", async () => {
  show(<AutoDesignPage />, { "/auto-design": finished({ current: "pdf.pypdf", picked: "pdf.pypdf", decision: "RECOMMENDED_HELD", documents: 6, rows: readers }) });
  expect(await screen.findByText(/지금 읽기 방법\(기본 읽기\)을 유지하세요/)).toBeInTheDocument();
  expect(screen.queryByText(/추천 읽기 방법/)).toBeNull();
});

it("검수 자료가 모자라면 점수를 확정할 수 없다고 알린다", async () => {
  show(<ReadinessCard pid="p1" did="ds" stamp="1" onShowFlagged={vi.fn()} />, { "/datasets/ds/readiness": {
    dataset_id: "ds", can_confirm: false, blockers: [{ code: "TEST_SMALL", count: 4, need: 30 }], reviewed: 12, drafts: 3, flagged: 1, flags: { evaluator_held: 1 },
    splits: { train: 4, dev: 4, test: 4 }, document_groups: { total: 5 },
  } });
  expect(await screen.findByText("아직 참고용이에요")).toBeInTheDocument();
  expect(screen.getByText(/최종 시험 문항이 4개예요/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "검수 항목 보기 1" })).toBeInTheDocument();
});

const ready = { dataset_id: "ds", can_confirm: true, blockers: [], reviewed: 40, drafts: 0, flagged: 0, flags: {}, splits: { train: 0, dev: 5, test: 35 }, document_groups: { total: 12 } };
const scored = (split: string, extra: object = {}) => ({ conditions: { dataset_id: "ds", split }, total: 35, executed: 35, partial: false, ...extra }) as unknown as EvaluationSummary;

it("최종 시험을 모두 실행했고 평가셋 조건도 갖췄을 때만 확정 점수라고 한다", async () => {
  show(<ScoreStatus pid="p1" summary={scored("test")} running={false} />, { "/datasets/ds/readiness": ready });
  expect(await screen.findByText("확정 점수")).toBeInTheDocument();
  expect(screen.getByText(/사람이 검수한 문항 35개로 쟀어요/)).toBeInTheDocument();
});

it.each([
  ["개발 문항", scored("dev"), ready, /최종 시험\(test\) 문항으로 잰 점수가 아니에요/],
  ["일부만 실행", scored("test", { executed: 3, partial: true }), ready, /35문항 중 3문항만 실행됐어요/],
  ["구성에 쓴 자료", scored("test"), { ...ready, can_confirm: false, blockers: [{ code: "SEEN_IN_DESIGN", count: 7 }] }, /문항 7개가 자동 구성을 고를 때 본 자료에서/],
  ["일괄 승인", scored("test"), { ...ready, can_confirm: false, blockers: [{ code: "BULK_APPROVED", count: 9 }] }, /문항 9개는 한꺼번에 승인한 자동 문항/],
  ["작은 시험", scored("test"), { ...ready, can_confirm: false, blockers: [{ code: "TEST_SMALL", count: 4, need: 30 }] }, /최종 시험 문항이 4개예요/],
])("%s으로 잰 점수는 참고용이라고 하고 이유를 알린다", async (_, summary, readiness, why) => {
  show(<ScoreStatus pid="p1" summary={summary} running={false} />, { "/datasets/ds/readiness": readiness });
  expect(await screen.findByText("참고용 점수")).toBeInTheDocument();
  expect(screen.getByText(why)).toBeInTheDocument();
  expect(screen.queryByText("확정 점수")).toBeNull();
});
