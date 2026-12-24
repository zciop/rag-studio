import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompareCard } from "./CompareCard";
import { setTxLang } from "../../i18n/tx";
import type { ComparePayload } from "./types";

const MARKDOWN = "### A/B 평가 비교 카드 — bm25_char_bigram vs dense_hybrid_rrf\n\n| 구분 | 지표 | Run A | Run B | Δ (B−A) | 우세 |\n";

const payload: ComparePayload = {
  markdown: MARKDOWN,
  card: {
    schema_version: "eval-ab-compare-card-v1",
    title: "A/B 평가 비교 카드 — bm25_char_bigram vs dense_hybrid_rrf",
    left: {
      label: "bm25_char_bigram",
      id: "korean:bm25_char_bigram",
      n: 24,
      mode: "retrieval_only",
      source: "bilingual-retrieval-v1",
      cost_basis: "토큰 사용량 미기록(검색 전용 기준선)",
    },
    right: {
      label: "dense_hybrid_rrf",
      id: "korean:dense_hybrid_rrf",
      n: 24,
      mode: "retrieval_only",
      source: "bilingual-retrieval-v1",
      cost_basis: "토큰 사용량 미기록(검색 전용 기준선)",
    },
    sections: [
      {
        key: "accuracy",
        title: "정확도",
        winner: "A",
        verdict: "A 우세 (2/3), 동률 1",
        rows: [
          { key: "hit_at_1", label: "Hit@1", unit: "ratio", better: "higher", a: 0.9583, b: 0.9167, delta: -0.0417, winner: "A" },
          { key: "hit_at_3", label: "Hit@3", unit: "ratio", better: "higher", a: 1, b: 1, delta: 0, winner: "tie" },
          { key: "mrr", label: "MRR", unit: "ratio", better: "higher", a: 0.9792, b: 0.9514, delta: -0.0278, winner: "A" },
        ],
      },
      {
        key: "citation_precision",
        title: "출처 정밀도",
        winner: null,
        verdict: "측정 안 됨",
        rows: [
          {
            key: "citation_precision_answered",
            label: "인용 정밀도 (답변 기준)",
            unit: "ratio",
            better: "higher",
            a: null,
            b: null,
            delta: null,
            winner: null,
          },
        ],
      },
      {
        key: "speed",
        title: "속도",
        winner: "A",
        verdict: "A 우세 (1/1)",
        rows: [
          { key: "latency_ms", label: "지연 시간 (p95)", unit: "ms", better: "lower", a: 0.13, b: 8.16, delta: 8.03, winner: "A" },
        ],
      },
      {
        key: "cost",
        title: "예상 비용",
        winner: null,
        verdict: "측정 안 됨",
        rows: [{ key: "cost", label: "추정 비용", unit: "usd", better: "lower", a: null, b: null, delta: null, winner: null }],
      },
    ],
    summary: {
      overall: "A",
      line: "Run A(`bm25_char_bigram`) 우세 — 정확도: A 우세 (2/3), 동률 1 · 출처 정밀도: 측정 안 됨 · 속도: A 우세 (1/1) · 예상 비용: 측정 안 됨",
      sections: [],
    },
    warnings: [],
    notes: ["Run A·B: 생성 모드 retrieval_only — EM·F1·인용 정밀도는 측정하지 않아 N/A"],
  },
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("CompareCard", () => {
  it("요약·비교 표·N/A를 그리고 델타와 우세를 보여 준다", () => {
    render(<CompareCard payload={payload} />);
    expect(screen.getByText(/Run A\(`bm25_char_bigram`\) 우세/)).toBeInTheDocument();
    expect(screen.getAllByText("Hit@1").length).toBeGreaterThan(0);
    expect(screen.getByText("95.83%")).toBeInTheDocument();
    expect(screen.getByText("91.67%")).toBeInTheDocument();
    expect(screen.getByText("-4.17pp")).toBeInTheDocument();
    expect(screen.getByText("+8.03 ms")).toBeInTheDocument();
    expect(screen.getByText("0.13 ms")).toBeInTheDocument();
    // 측정되지 않은 출처 정밀도·비용은 0이 아니라 N/A (Run A·Run B 칸 각각)
    expect(screen.getAllByText("N/A").length).toBe(4);
    expect(screen.getByText("동률")).toBeInTheDocument();
    expect(screen.getAllByText("측정 안 됨").length).toBe(2);
    expect(screen.getByText(/N\/A는 측정되지 않은 값이며 0으로 채우지 않아요/)).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.tagName === "PRE" && el.textContent === MARKDOWN)).toBeInTheDocument();
  });

  it("경고가 있으면 표 위에 보여 준다", () => {
    const warned: ComparePayload = {
      ...payload,
      card: { ...payload.card, warnings: ["평가 조건이 달라요: k 5 ≠ 1. 같은 조건의 평가끼리 비교하세요."] },
    };
    render(<CompareCard payload={warned} />);
    expect(screen.getByText(/평가 조건이 달라요: k 5 ≠ 1/)).toBeInTheDocument();
  });

  it("영어 화면에서도 사용자가 붙인 구성 이름은 그대로 둔다", () => {
    const named: ComparePayload = {
      markdown: "- **Run A**: 균형 · 3문항",
      card: { ...payload.card, left: { ...payload.card.left, label: "균형" }, warnings: ["평가 조건이 달라요: k 5 ≠ 1. 같은 조건의 평가끼리 비교하세요."] },
    };
    setTxLang("en");
    render(<CompareCard payload={named} />);
    expect(screen.getByText(/The evaluation conditions differ: k 5 ≠ 1/)).toBeInTheDocument();
    expect(screen.getByText("- **Run A**: 균형 · 3 questions")).toBeInTheDocument();
    expect(screen.queryByText(/Balanced/)).toBeNull();
    setTxLang("ko");
  });

  it("Markdown 복사 버튼은 카드의 Markdown을 클립보드에 쓴다", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<CompareCard payload={payload} />);
    await userEvent.click(screen.getByRole("button", { name: "Markdown 복사" }));
    expect(writeText).toHaveBeenCalledWith(MARKDOWN);
  });
});
