import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { HeldCells } from "./HeldCells";
import { numberGuard, type GuardCell } from "./numberGuard";

afterEach(cleanup);
const locator = { document_id: "d1", revision_id: "r1", page: 2, char_start: 3, char_end: 9 };
const show = (state: string, cells: GuardCell[], expected: GuardCell[] = [], token?: string) =>
  render(
    <MemoryRouter>
      <HeldCells guard={{ state, kind: "x", cells, expected, token }} href={(l) => `/${l.document_id}?page=${l.page}`} />
    </MemoryRouter>,
  );

describe("HeldCells", () => {
  it("충돌이면 읽은 값과 원문 값을 함께 보여 주고 원본으로 보낸다", () => {
    show("CONFLICT", [{ address: "C3", value: "20", field: "2025년", conflict: { read: "2025", source: "2024" }, locator }]);
    expect(screen.getByText("값 충돌")).toBeInTheDocument();
    expect(screen.getByText("20")).toBeInTheDocument();
    expect(screen.getByText("원문: 2024")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "C3 칸 원본 보기" })).toHaveAttribute("href", "/d1?page=2");
  });

  it("생성한 답이 다른 칸을 말했으면 답의 값과 물은 칸의 값을 나란히 보여 준다", () => {
    show("CONFLICT", [{ address: "B4", value: "20", locator }], [{ address: "C4", value: "30", unit: "억원", locator }], "20");
    expect(screen.getByText("답에 나온 값")).toBeInTheDocument();
    expect(screen.getByText("물은 칸의 값")).toBeInTheDocument();
    expect(screen.getByText("30 억원")).toBeInTheDocument();
  });

  it("표에 없는 수를 말했으면 그 수를 칸의 값처럼 보이지 않는다", () => {
    const cell = { address: "C4", value: "30", unit: "억원", locator };
    render(<MemoryRouter><HeldCells guard={{ state: "CONFLICT", kind: "absent", token: "35", cells: [cell], expected: [cell] }} href={() => "/d1"} /></MemoryRouter>);
    expect(screen.getByText("답에 나온 값 35: 표와 근거 글 어디에도 없어요.")).toBeInTheDocument();
    expect(screen.getByText("물은 칸의 값")).toBeInTheDocument();
    expect(screen.getAllByText("30 억원")).toHaveLength(1);
  });

  it("위치를 모르면 링크를 지어내지 않는다", () => {
    show("REVIEW", [{ address: "C3", value: "20", locator: null }]);
    expect(screen.getByText("확인 필요")).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText(/원문 위치를 확인하지 못했어요/)).toBeInTheDocument();
  });

  it("다른 이유의 보류와 이전 기록에는 나타나지 않는다", () => {
    expect(numberGuard(undefined)).toBeNull();
    expect(numberGuard({ reason: "근거 부족" })).toBeNull();
    expect(numberGuard({ number_guard: { cells: [] } })).toBeNull();
  });
});
