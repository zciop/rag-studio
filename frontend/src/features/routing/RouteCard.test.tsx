import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { RoutePlan } from "../../api/client";
import { RouteCard } from "./RouteCard";
import { routePlan } from "./routePlan.fixture";

const show = (plan: RoutePlan, onUse?: () => void) => render(<MemoryRouter><RouteCard pid="p1" plan={plan} onUse={onUse} /></MemoryRouter>);

it("추천과 이유를 먼저 보이고, 구현하지 않은 구조에는 적용 버튼이 없다", async () => {
  const use = vi.fn();
  show(routePlan, use);
  expect(screen.getAllByText("혼합 검색 RAG").length).toBeGreaterThan(0);
  expect(screen.getByText(/대부분의 문서에 무난한 출발점이에요/)).toBeInTheDocument();
  expect(screen.getByText(/실제 품질은 평가해야 알 수 있어요/)).toBeInTheDocument();
  expect(screen.getByText("아직 지원 안 함")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "스스로 계획하는 에이전트 적용", hidden: true })).toBeNull();
  await userEvent.click(screen.getByText("다른 방법과 고르지 않은 이유"));
  await userEvent.click(screen.getByRole("button", { name: "혼합 검색 RAG 적용" }));
  expect(use).toHaveBeenCalledOnce();
});

it("막힌 외부 모델은 제안하지 않고 막힌 이유를 적는다", () => {
  show(routePlan);
  expect(screen.queryByText(/더 큰 외부 모델 big로 다시 답할 수 있어요/)).toBeNull();
  expect(screen.getByText(/외부 전송이 꺼져 있어요 · 자료에 개인정보로 보이는 글이 있어요/)).toBeInTheDocument();
});

it("RAG가 필요 없으면 까닭과 갈 곳을 먼저 알린다", () => {
  show({ ...routePlan, rag: { needed: false, instead: "read", result: null, reasons: [{ code: "SMALL_CORPUS", values: { chars: 900 } }] } });
  expect(screen.getByText(/자료가 900자로 짧아 직접 읽는 편이 빨라요/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "자료 바로 읽기" })).toHaveAttribute("href", "/projects/p1/sources");
});
