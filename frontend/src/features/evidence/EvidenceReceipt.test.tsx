import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  EvaluationReceiptCard,
  EvidenceDnaReceipt,
  fmtMs,
  HumanReviewBadge,
  QuoteBadge,
  StageTimeline,
  TrapBadge,
} from "./EvidenceReceipt";
import { setTxLang } from "../../i18n/tx";
import type { EvidenceDna, EvaluationEvidenceReceipt, StageTiming } from "../../api/client";

afterEach(() => setTxLang("ko"));

const TIMINGS: StageTiming[] = [
  { key: "retrieve", duration_ms: 12.5, measured: true, source: "engine_stages", steps: 2 },
  { key: "rerank", duration_ms: null, measured: false, source: "engine_stages", steps: 0 },
  { key: "gate", duration_ms: null, measured: false, source: "perf_counter", steps: null },
  { key: "verify", duration_ms: 0.8, measured: true, source: "perf_counter", steps: 1 },
  { key: "format", duration_ms: 0.2, measured: true, source: "perf_counter", steps: 1 },
];

const DNA: EvidenceDna = {
  version: 1,
  status: "verified",
  gate: {
    enabled: false,
    open: null,
    score: null,
    threshold: null,
    language: null,
    scored: false,
    best_index: null,
    reason: null,
  },
  quote_verified: true,
  quote: { quote_verified: true, checked: 1, verified: 1, checked_sentences: 1, matched_sentences: 1, citations: [] },
  cells: { total: 2, verified: 1, needs_human_review: 1, usable: 1, used_in_answer: 1, unverified_used_in_answer: 0, review_items: [] },
  abstain_reason: null,
  human_review: { required: true, reasons: ["low_confidence_cells"] },
  tokens: { input: 0, output: 0, measured: true, llm_called: false },
  cost: { amount: 0, measured: true, paid_call: false },
  stage_total_ms: 13.5,
};

const RECEIPT: EvaluationEvidenceReceipt = {
  cases: 3,
  status: { verified: 2, abstained: 1 },
  quote: { verified: 2, unverified: 0, not_checked: 1 },
  gate: { enabled: 1, open: 0, closed: 1 },
  human_review: { required: 1, low_confidence_cells: 2 },
  unverified_cells_used_in_answer: 0,
  traps: { total: 1, abstained: 1 },
  tokens: { input: 10, output: 2 },
  cost: { amount: 0 },
};

describe("StageTimeline", () => {
  it("5단계 실측 ms를 보여 주고 측정하지 않은 단계는 0이 아니라 — 로 둔다", () => {
    render(<StageTimeline timings={TIMINGS} />);
    const list = screen.getByLabelText("단계별 시간");
    expect(list.querySelectorAll("li")).toHaveLength(5);
    expect(screen.getByText("12.5 ms")).toBeInTheDocument();
    expect(screen.getByText("0.8 ms")).toBeInTheDocument();
    expect(screen.getAllByText("—")).toHaveLength(2);
    const steps = list.querySelectorAll("li");
    expect(steps[0].getAttribute("data-measured")).toBe("true");
    expect(steps[1].getAttribute("data-measured")).toBe("false");
    expect(steps[1].querySelector(".stage-timeline__fill")).toBeNull();
    expect(steps[0].querySelector(".stage-timeline__fill")).not.toBeNull();
  });

  it("ms 표기는 단위를 지키고 null은 — 다", () => {
    expect(fmtMs(null)).toBe("—");
    expect(fmtMs(0)).toBe("0.0 ms");
    expect(fmtMs(120.4)).toBe("120 ms");
  });
});

describe("배지", () => {
  it("QUOTE VERIFIED 배지가 대조 결과를 나눈다", () => {
    const { rerender } = render(<QuoteBadge verified />);
    expect(screen.getByText("QUOTE VERIFIED")).toBeInTheDocument();
    rerender(<QuoteBadge verified={false} />);
    expect(screen.getByText("원문 대조 불일치")).toBeInTheDocument();
    rerender(<QuoteBadge verified={null} />);
    expect(screen.getByText("대조 전")).toBeInTheDocument();
  });

  it("바꿔 쓴 답과 모델이 읽은 글을 검증됨으로 올리지 않는다", () => {
    const { rerender } = render(<QuoteBadge verified={false} state="paraphrased" />);
    expect(screen.getByText("바꿔 쓴 문장 · 뜻 미확인")).toBeInTheDocument();
    rerender(<QuoteBadge verified={false} state="numbers_missing" />);
    expect(screen.getByText("근거에 없는 숫자")).toBeInTheDocument();
    rerender(<QuoteBadge verified state="exact" machineRead />);
    expect(screen.getByText("읽은 글과 일치 · 원본 미대조")).toBeInTheDocument();
    expect(screen.queryByText("QUOTE VERIFIED")).toBeNull();
  });

  it("사람 검토 보류·함정 배지", () => {
    render(
      <>
        <HumanReviewBadge dna={DNA} />
        <TrapBadge />
      </>,
    );
    expect(screen.getByText("사람 검토 보류 1")).toBeInTheDocument();
    expect(screen.getByText("함정 질문 · 답 없음")).toBeInTheDocument();
  });

  it("검토가 필요 없으면 사람 검토 보류 배지를 그리지 않는다", () => {
    const clean: EvidenceDna = {
      ...DNA,
      cells: { ...DNA.cells, needs_human_review: 0 },
      human_review: { required: false, reasons: [] },
    };
    const { container } = render(<HumanReviewBadge dna={clean} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("EvidenceDnaReceipt", () => {
  it("근거 상태·인용 대조·사람 검토 보류·실측 토큰/비용 0을 보여 준다", () => {
    render(<EvidenceDnaReceipt dna={DNA} />);
    expect(screen.getByText("영수증 검증됨")).toBeInTheDocument();
    expect(screen.getAllByText("QUOTE VERIFIED").length).toBeGreaterThan(0);
    expect(screen.getByText("저신뢰·미검증 셀")).toBeInTheDocument();
    expect(screen.getByText("셀 1개")).toBeInTheDocument();
    expect(screen.getByText("검증 셀 1 / 전체 2")).toBeInTheDocument();
    expect(screen.getByText("0 / 0")).toBeInTheDocument();
    expect(screen.getByText("0원")).toBeInTheDocument();
    expect(screen.getByText("13.5 ms")).toBeInTheDocument();
  });

  it("게이트가 켜졌다 닫히면 판정 점수·문턱·보류 사유를 보여 준다", () => {
    const gated: EvidenceDna = {
      ...DNA,
      status: "abstained",
      quote_verified: null,
      abstain_reason: "독해 점수가 문턱보다 낮아 보류했어요",
      human_review: { required: false, reasons: [] },
      gate: {
        enabled: true,
        open: false,
        score: 0.526,
        threshold: 1.026,
        language: "ko",
        scored: true,
        best_index: null,
        reason: "독해 점수가 문턱보다 낮아 보류했어요",
      },
    };
    render(<EvidenceDnaReceipt dna={gated} />);
    expect(screen.getByText("닫힘")).toBeInTheDocument();
    expect(screen.getByText("점수 0.526 · 문턱 1.026")).toBeInTheDocument();
    expect(screen.getAllByText("독해 점수가 문턱보다 낮아 보류했어요").length).toBeGreaterThan(0);
    expect(screen.getByText("보류 사유")).toBeInTheDocument();
  });

  it("영어에서는 영수증 문구가 영어다", () => {
    setTxLang("en");
    render(<EvidenceDnaReceipt dna={DNA} />);
    expect(screen.getByText("Receipt verified")).toBeInTheDocument();
    expect(screen.getByText("Evidence status")).toBeInTheDocument();
    expect(screen.getByText("Tokens")).toBeInTheDocument();
  });
});

describe("EvaluationReceiptCard", () => {
  it("평가 전체 영수증 집계를 보여 준다", () => {
    render(<EvaluationReceiptCard receipt={RECEIPT} />);
    expect(screen.getByText("2 / 3문항")).toBeInTheDocument();
    expect(screen.getByText("1 / 1 보류")).toBeInTheDocument();
    expect(screen.getByText("켬 1 · 열림 0 · 닫힘 1")).toBeInTheDocument();
    expect(screen.getByText("1문항")).toBeInTheDocument();
    expect(screen.getByText("저신뢰·미검증 셀 2개 · 답변에 쓴 미검증 셀 0개")).toBeInTheDocument();
  });
});
