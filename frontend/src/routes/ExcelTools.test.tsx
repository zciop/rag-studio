import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, LANG_STORAGE_KEY } from "../i18n";
import { DEFAULT_OPTIONS, ExcelOptionsPanel, ExcelSql, optionsProblem, optionsQuery, ResultNotes, type ExcelLayout } from "./ExcelTools";

const layout: ExcelLayout = {
  suggested_header: { row: 2, rows: 2 }, merged_ranges: 6, hidden_rows: 1, total_rows: [9], date_system: "1904", sheet_unit: "천원",
  converted_text_columns: [], formula_cells: 4, formula_verified: 3, unusable_cells: 0,
};

function Panel({ seen }: { seen: (query: string) => void }) {
  const [value, setValue] = useState(DEFAULT_OPTIONS);
  return <ExcelOptionsPanel value={value} columns={["날짜", "금액"]} layout={layout} disabled={false} onChange={(next) => { setValue(next); seen(optionsQuery(next)); }} />;
}

const wrap = (node: React.ReactNode) => render(
  <QueryClientProvider client={new QueryClient()}><I18nProvider>{node}</I18nProvider></QueryClientProvider>,
);

afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear(); });

describe("표 읽기 설정", () => {
  it("기본값은 주소에 넣지 않고, 회계연도 이름을 정하기 전에는 막는다", () => {
    expect(optionsQuery(DEFAULT_OPTIONS)).toBe("header_row=1");
    expect(optionsQuery({ ...DEFAULT_OPTIONS, merged: "fill", last_row: 9 })).toBe("header_row=1&last_row=9&merged=fill");
    expect(optionsProblem({ ...DEFAULT_OPTIONS, fiscal_start_month: 4 })).toBe("excel.fiscalNeeded");
    expect(optionsProblem({ ...DEFAULT_OPTIONS, fiscal_start_month: 4, fiscal_label: "end" })).toBeNull();
    expect(optionsProblem({ ...DEFAULT_OPTIONS, header_rows: 0 })).toBe("excel.invalid");
    expect(optionsProblem({ ...DEFAULT_OPTIONS, header_row: 5, last_row: 5 })).toBe("excel.invalid");
  });

  it("머리글 제안을 적용하고 시트의 사정을 보여 준다", async () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "ko");
    const seen = vi.fn();
    wrap(<Panel seen={seen} />);
    await userEvent.click(screen.getByText("표 읽기 설정"));
    expect(screen.getByText(/병합 범위 6개 · 숨긴 행 1개 · 합계로 보이는 행 9 · 수식 4개 · 다시 계산해 확인 3개 · 1904 날짜 체계/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "제안대로 바꾸기" }));
    expect(seen).toHaveBeenLastCalledWith("header_row=2&header_rows=2");
    expect(screen.queryByRole("button", { name: "제안대로 바꾸기" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("연도·분기로 나눌 날짜 열"), "날짜");
    await userEvent.selectOptions(screen.getByLabelText("회계연도 시작 월"), "4");
    expect(screen.getByText(/시작하는 해로 부를지/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("회계연도 이름"), "start");
    expect(seen).toHaveBeenLastCalledWith("header_row=2&header_rows=2&date_column=%EB%82%A0%EC%A7%9C&fiscal_start_month=4&fiscal_label=start");
  });

  it("결과에 섞인 숨긴 행·합계 행·확인 못 한 수식을 알린다", () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "en");
    wrap(<ResultNotes mixed layout={{ hidden_rows_used: 2, total_rows_used: [9], formula_unverified: ["D3"] }}
      measure={{ currency: "KRW", currency_missing: false, unit: "천원", scale: 1000, percent: false, sheet_unit: null }} />);
    expect(screen.getByText(/2 hidden rows/)).toBeInTheDocument();
    expect(screen.getByText(/look like totals \(9\)/)).toBeInTheDocument();
    expect(screen.getByText(/could not be rechecked: D3/)).toBeInTheDocument();
    expect(screen.getByText(/no overall total/)).toBeInTheDocument();
    expect(screen.getByText(/Multiply by 1,000/)).toBeInTheDocument();
  });
});

describe("SQL 조회", () => {
  it("선택한 시트와 설정을 함께 보내고 근거 행을 보여 준다", async () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "ko");
    const bodies: unknown[] = [];
    vi.stubGlobal("fetch", vi.fn(async (_: string, init?: RequestInit) => {
      bodies.push(JSON.parse(String(init?.body)));
      const data = { columns: [{ name: "합", type: "DECIMAL(38,1)" }], rows: [["2.4"], [null]], truncated: false, approximate: true, sha256: "a", source_rows: { m: { sheet: "매출", rows: [2, 4], total: 2 } } };
      return new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    wrap(<ExcelSql endpoint="/x" sheet="매출" options={{ ...DEFAULT_OPTIONS, merged: "fill" }} sheets={["매출", "담당"]} available />);
    await userEvent.click(screen.getByLabelText("담당"));
    await userEvent.click(screen.getByRole("button", { name: "SQL 실행" }));
    expect(await screen.findByRole("cell", { name: "2.4" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "(빈 값)" })).toBeInTheDocument();
    expect(screen.getByText("매출 2행: 2, 4")).toBeInTheDocument();
    expect(screen.getByText(/근삿값/)).toBeInTheDocument();
    expect(bodies).toEqual([{ sql: 'SELECT * FROM "매출" LIMIT 20', sheets: [{ sheet: "매출", options: { ...DEFAULT_OPTIONS, merged: "fill" } }, { sheet: "담당" }] }]);
  });

  it("표 읽기 설정을 바꾸면 앞선 결과를 숨기고, 숨긴 행과 합계 행을 알린다", async () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "ko");
    const data = { columns: [{ name: "합", type: "INTEGER" }], rows: [["7"]], truncated: false, approximate: false, sha256: "a", source_rows: null, layouts: [{ sheet: "매출", hidden_rows_used: 1, total_rows_used: [9], formula_unverified: [] }] };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } })));
    function Host() {
      const [options, setOptions] = useState(DEFAULT_OPTIONS);
      return <><button onClick={() => setOptions({ ...options, merged: "fill" })}>바꾸기</button><ExcelSql endpoint="/x" sheet="매출" options={options} sheets={["매출"]} available /></>;
    }
    wrap(<Host />);
    await userEvent.click(screen.getByRole("button", { name: "SQL 실행" }));
    expect(await screen.findByRole("cell", { name: "7" })).toBeInTheDocument();
    expect(screen.getByText(/매출: .*숨긴 행 1개/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "바꾸기" }));
    expect(screen.queryByRole("cell", { name: "7" })).toBeNull();
  });

  it("엔진이 없는 환경에서는 실행 버튼을 보이지 않는다", () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "ko");
    wrap(<ExcelSql endpoint="/x" sheet="매출" options={DEFAULT_OPTIONS} sheets={["매출"]} available={false} />);
    expect(screen.queryByRole("button", { name: "SQL 실행" })).toBeNull();
    expect(screen.getByText(/로컬 실행에서/)).toBeInTheDocument();
  });
});
