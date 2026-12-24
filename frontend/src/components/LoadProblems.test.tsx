import { afterEach, expect, test, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ApiError } from "../api/client";
import { setTxLang } from "../i18n/tx";
import { LoadProblems } from "./LoadProblems";

afterEach(() => setTxLang("ko"));

const broken = (refetch = vi.fn()) => ({
  isError: true, refetch,
  error: new ApiError(404, { code: "NOT_FOUND", message: "평가셋을 찾을 수 없어요", retryable: false, request_id: "r" }),
});
const fine = { isError: false, error: null, refetch: vi.fn() };

test("실패한 자료가 없으면 아무것도 보이지 않는다", () => {
  const { container } = render(<LoadProblems queries={[fine]} />);
  expect(container).toBeEmptyDOMElement();
});

test("이유는 한 번만 말하고, 실패한 자료만 다시 부른다", () => {
  const [a, b] = [vi.fn(), vi.fn()];
  render(<LoadProblems queries={[broken(a), fine, broken(b)]} />);
  expect(screen.getByRole("alert").textContent?.match(/평가셋을 찾을 수 없어요/g)).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "다시 불러오기" }));
  expect([a, b, fine.refetch].map((f) => f.mock.calls.length)).toEqual([1, 1, 0]);
});

test("영어 화면에서는 오류 코드의 영어 설명을 쓴다", () => {
  setTxLang("en");
  render(<LoadProblems queries={[broken()]} />);
  expect(screen.getByRole("alert")).toHaveTextContent("The item could not be found.");
});
