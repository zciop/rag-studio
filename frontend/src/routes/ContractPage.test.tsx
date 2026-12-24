import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { I18nProvider } from "../i18n";
import { CapabilitiesSettings } from "./CapabilitiesSettings";
import { ContractPage } from "./ContractPage";

const SPLITS = { train: 0, dev: 20, test: 0 };
const dataset = (id: string, name: string, frozen: boolean) => ({ id, name, version: 1, frozen, case_count: 20, splits: SPLITS });
const criterion = (metric: string, value: number | null, status: string) => ({ metric, op: ">=", target: 0.9, note: "", value, n: value === null ? null : 20, is_estimate: false, status });
const contract = {
  id: "pct_1", seq: 3, content_hash: "ab".repeat(32), created_at: "2026-12-24T00:00:00Z",
  content: {
    purpose: "규정 확인", users: "인사팀", materials: "", criteria: [{ metric: "recall", op: ">=", target: 0.9, note: "메모" }],
    snapshot: { snapshot_id: "snp_1", seq: 1, content_hash: "x", documents: 6, chunks: 30 },
    evaluation: { split: "dev", mode: "answer", k: 5, metric_def_version: "1", dataset: { dataset_id: "ds_1", name: "공식", version: 1, digest: "d", cases: 20, official_ids: 0, split_policy: "internal", splits: SPLITS } },
  },
  pins: { valid: true, problems: [] },
  judgement: { evaluation_id: null, version_id: null, is_active_version: false, counts: {}, criteria: [criterion("recall", null, "unmeasured")] },
};

function open(current: unknown, node = <ContractPage />, extra: Record<string, unknown> = {}) {
  const posts: Record<string, unknown>[] = [];
  const data: Record<string, unknown> = {
    "/projects/p1/contract": current,
    "/projects/p1/contract/versions": current ? [current] : [],
    "/projects/p1/snapshots": [{ id: "snp_1", seq: 1, revision_ids: ["r1"], chunk_count: 30 }],
    "/projects/p1/datasets": [dataset("ds_1", "공식", true), dataset("ds_2", "작성 중", false)],
    "/evaluation-metrics": [{ id: "recall", family: "retrieval", available: true }, { id: "citation_validity", family: "answer", available: true }],
    ...extra,
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push(JSON.parse(String(init.body)));
    const body = init?.method === "POST" ? { ...contract, seq: 1 } : data[url.replace(/^.*\/api\/v1/, "")];
    return new Response(JSON.stringify({ data: body }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider>
      <ToastProvider>
        <MemoryRouter initialEntries={["/projects/p1/contract"]}>
          <Routes><Route path="/projects/:pid/contract" element={node} /></Routes>
        </MemoryRouter>
      </ToastProvider>
      </I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

afterEach(() => vi.unstubAllGlobals());

describe("제품 계약", () => {
  it("첫 계약은 필수 항목을 채워야 저장되고, 잠긴 평가셋만 고를 수 있다", async () => {
    const posts = open(null);
    const user = userEvent.setup();
    const save = await screen.findByRole("button", { name: "새 버전으로 저장" });
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText("목적"), "규정 확인");
    await user.type(screen.getByLabelText("사용자"), "인사팀");
    const ds = screen.getByLabelText("평가셋(잠긴 버전)");
    expect(ds).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("고정할 자료 스냅샷"), "snp_1");
    expect(within(ds).queryByText(/작성 중/)).toBeNull();
    await user.selectOptions(ds, "ds_1");
    await user.click(screen.getByRole("button", { name: "조건 추가" }));
    expect(save).toBeDisabled(); // 목표값이 비어 있으면 저장하지 않는다
    await user.type(screen.getByLabelText("목표값"), "0.9");
    await user.click(save);
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toEqual({
      base_seq: 0, purpose: "규정 확인", users: "인사팀", materials: "", snapshot_id: "snp_1",
      criteria: [{ metric: "recall", op: ">=", target: 0.9, note: "" }],
      evaluation: { dataset_id: "ds_1", split: null, mode: "answer", k: 5 },
    });
  });

  it("평가가 없으면 0점이 아니라 —와 미측정으로 보인다", async () => {
    open(contract);
    const table = await screen.findByRole("region", { name: "실측 판정" });
    expect(within(table).getByText("미측정")).toBeInTheDocument();
    expect(within(table).getAllByText("—")).toHaveLength(2);
    expect(screen.queryByRole("link", { name: "평가 결과 열기" })).toBeNull();
  });

  it("측정값과 분모, 달라진 고정 내용을 알린다", async () => {
    open({ ...contract, pins: { valid: false, problems: ["dataset"] }, judgement: { ...contract.judgement, evaluation_id: "ev_1", criteria: [criterion("recall", 0.5, "unmet")] } });
    expect(await screen.findByRole("alert")).toHaveTextContent("평가셋의 문항이 고정할 때와 달라요.");
    const table = screen.getByRole("region", { name: "실측 판정" });
    expect(within(table).getByText("미달")).toBeInTheDocument();
    expect(within(table).getByText("0.5")).toBeInTheDocument();
    expect(within(table).getByText("20")).toBeInTheDocument();
    expect(screen.getByText(/지금 적용된 구성 버전의 결과가 아니에요/)).toBeInTheDocument();
  });
});

it("모델 목록은 확인하지 않은 설치 상태를 '설치 안 됨'으로 쓰지 않는다", async () => {
  const facts = { support: "optional", source: { title: "출처", url: null }, limits: { ko: "한계", en: "limit" }, license_source: null, paid: false, resources: {}, role: "generator" };
  open(null, <CapabilitiesSettings />, {
    "/capabilities": {
      checked_on: "2026-12-24", techniques: [], not_supported: [],
      models: [
        { ...facts, id: "a", name: "모델 A", license: null, commercial_use: null, state: { installed: null } },
        { ...facts, id: "b", name: "모델 B", license: "연구용", commercial_use: false, state: { installed: false } },
      ],
    },
  });
  const a = (await screen.findByText("모델 A")).closest("tr")!;
  expect(a).toHaveTextContent("앱이 확인하지 않음");
  expect(a).toHaveTextContent("라이선스 확인 안 됨");
  const b = screen.getByText("모델 B").closest("tr")!;
  expect(b).toHaveTextContent("설치 안 됨");
  expect(b).toHaveTextContent("비상업 용도만");
});
