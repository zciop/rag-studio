import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FailureDiagnosePanel } from "./FailureDiagnosePanel";

const COUNTS = { unsupported_trap: 1, table_parse_broken: 1, retrieval_miss: 1, threshold_too_strict: 0 };
const fix = (tag: string, applicable: boolean, code?: string) => ({
  tag, label: tag, count: 1, case_ids: ["c"], applicable, apply_blockers: code ? [{ code, path: "x" }] : [], target_nodes: [],
  preset: { id: tag, tag, label: tag, description: "", changes: [{ path: "x", from: null, from_known: false, to: 1 }] },
});
const BASE = {
  schema_version: "1", run_id: "e", evaluation_id: "e", total: 3, passed: 0, failed: 3, counts: COUNTS, untagged_failures: 0, cases: [], current_params: {},
  fix_plan: [fix("unsupported_trap", true), fix("table_parse_broken", false, "PRESET_NOT_WIRED"), fix("retrieval_miss", false, "NO_EFFECT")],
  latest_rerun: null, rerun_blocker: null,
};
const RERUN = { evaluation_id: "e2", job_id: "j", tag: "unsupported_trap", label: "", preset_label: "", changes: [], applied_nodes: [], version_id: "v", version_seq: 2, status: "stopped", executed: 0, total: 3, ended_at: null };

const NOTHING = { cases: 1, documents: [], job_ids: [] };

function show(diagnosis: object, recovery: object = NOTHING) {
  const fetcher = vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
    const data = String(url).endsWith("table-recovery") ? { ...recovery, job_ids: String(init?.body).includes("true") ? ["job"] : [] }
      : init?.method === "POST" ? { evaluation_id: "e3", tag: "unsupported_trap" }
      : String(url).endsWith("failure-diagnosis") ? diagnosis : { id: "e2", executed: 0, total: 3, ended_at: null };
    return Promise.resolve(new Response(JSON.stringify({ data }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  vi.stubGlobal("fetch", fetcher);
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><FailureDiagnosePanel pid="p" eid="e" cases={[]} /></MemoryRouter></QueryClientProvider>);
  return fetcher;
}

afterEach(() => vi.unstubAllGlobals());

describe("FailureDiagnosePanel", () => {
  it("할 수 없는 수정은 이유를 말하고, 없는 설정을 바꾸라고 하지 않는다", async () => {
    show(BASE);
    expect(await screen.findByText("다시 읽어도 채울 수 있는 칸이 없어요. Excel에서 다시 계산해 저장한 뒤 올려 주세요.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "표 다시 읽기" })).toBeNull();
    expect(screen.getByText("지금 구성에서는 후보를 더 찾아도 상위 결과가 바뀌지 않아요.", { exact: false })).toBeInTheDocument();
    expect(screen.queryByText("직접 바꾼 뒤", { exact: false })).toBeNull();
    expect(screen.getAllByRole("button", { name: "같은 질문으로 다시 평가" })).toHaveLength(1);
  });

  it("채울 수 있는 칸을 먼저 보여 주고, 누를 때만 새 자료 버전을 만든다", async () => {
    const cells = [{ address: "표!D2", before: "D2 (합계): 수식 계산값 미검증", after: "D2 (합계): 250 (직접 계산한 수식 결과)" }];
    const fetcher = show(BASE, { cases: 1, documents: [{ document_id: "d", name: "매출.xlsx", held: 2, filled: 1, cells }] });
    expect(await screen.findByText("보류된 칸 2개 중 1개를 채울 수 있어요", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("D2 (합계): 250 (직접 계산한 수식 결과)")).toBeInTheDocument();
    const sent = () => fetcher.mock.calls.filter(([url]) => String(url).endsWith("table-recovery")).map(([, init]) => String(init?.body));
    expect(sent().every((x) => !x.includes("true"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "표 다시 읽기" }));
    expect(await screen.findByText("표를 다시 읽은 새 자료 버전을 만들고 있어요.", { exact: false })).toBeInTheDocument();
    expect(sent().at(-1)).toContain("true");
  });

  it("취소된 재실행은 멈췄다고 알리고 다시 누를 수 있다", async () => {
    const fetcher = show({ ...BASE, latest_rerun: RERUN });
    expect(await screen.findByText("다시 평가가 끝나기 전에 멈췄어요. 같은 버튼을 누르면 처음부터 다시 평가해요.")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "같은 질문으로 다시 평가" });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith("failure-fix") && init?.method === "POST")).toBe(true));
  });

  it("다시 실행할 수 없는 평가에서는 버튼을 끄고 이유를 보여 준다", async () => {
    show({ ...BASE, rerun_blocker: { code: "FIX_RERUN_NOT_ELIGIBLE", message: "최종 test 평가는 다시 실행할 수 없어요" } });
    expect(await screen.findByText("최종 test 평가는 다시 실행할 수 없어요")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "같은 질문으로 다시 평가" })).toBeDisabled();
  });
});
