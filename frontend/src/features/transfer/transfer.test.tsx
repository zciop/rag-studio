import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApiError } from "../../api/client";
import { transferEn, transferKo } from "../../i18n/catalog.transfer";
import { setTxLang } from "../../i18n/tx";
import { PurgeDialog } from "./PurgeDialog";
import { TransferDialog } from "./TransferDialog";
import { TransferHistory } from "./TransferHistory";
import { TrashProjects } from "./TrashProjects";
import { neededApproval, type TransferPreview } from "./types";

const shown: TransferPreview = {
  id: "trf_1", project_id: "p1", status: "pending", provider_id: "ext", endpoint: "api.example.com", model: "m",
  payload_sha256: "a".repeat(64),
  manifest: { documents: [{ document_id: "d1", pages: [1, 3] }], chars: 1200, images: 0, masked: { "이메일": 2 } },
  cost_max: 1.5, remaining: 10, document_names: { d1: "규정.pdf" }, sent: false, cost: null, error_code: null, recovery: null, created_at: "2026-12-29T00:00:00Z",
  preview: [{ role: "user", text: "환불 기한은? [이메일]" }],
  local_options: [{ id: "extractive", ready: true }, { id: "ollama", ready: null }],
};

let asked: { url: string; body: unknown }[] = [];
let reply: (url: string) => { status?: number; body: unknown };

beforeEach(() => {
  asked = [];
  reply = () => ({ body: { data: shown } });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const r = reply(url);
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200 });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); act(() => setTxLang("ko")); });

function show(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function dialog(transfer = shown) {
  const on = { approved: vi.fn(), cancelled: vi.fn(), local: vi.fn() };
  show(<TransferDialog transfer={transfer} onApproved={on.approved} onCancelled={on.cancelled} onLocal={on.local} />);
  return on;
}

test("보낼 곳·자료·가린 정보·비용·로컬 방법을 보여 주고, 동의하기 전에는 보낼 수 없다", async () => {
  const on = dialog();
  for (const text of [/api\.example\.com/, /규정\.pdf · 1, 3쪽/, /이메일 2/, /1\.5원/, /원문에서 그대로 뽑아 답하기/, /설치 여부 확인 안 함/])
    expect(screen.getAllByText(text).length).toBeGreaterThan(0);
  const send = screen.getByRole("button", { name: "승인하고 보내기" });
  expect(send).toBeDisabled();
  await userEvent.click(screen.getByRole("checkbox", { name: /비용이 들 수 있음을/ }));
  await userEvent.click(send);
  await waitFor(() => expect(on.approved).toHaveBeenCalledWith("trf_1"));
  expect(asked).toEqual([{ url: "/api/v1/projects/p1/transfers/trf_1:approve", body: { agree: true, payload_sha256: "a".repeat(64), budget_cap: 1.5, allow_images: false } }]);
});

test.each([["취소", "cancelled"], ["로컬에서 시작", "local"], ["Esc", "cancelled"]] as const)("%s은 승인 대기를 취소하고 승인 요청을 보내지 않는다", async (how, called) => {
  const on = dialog();
  await (how === "Esc" ? userEvent.keyboard("{Escape}") : userEvent.click(screen.getByRole("button", { name: how })));
  await waitFor(() => expect(on[called]).toHaveBeenCalled());
  expect(asked.map((x) => x.url)).toEqual(["/api/v1/projects/p1/transfers/trf_1:cancel"]);
  expect(on.approved).not.toHaveBeenCalled();
});

test("한도가 범위를 벗어나거나 그림 동의가 없으면 막는다", async () => {
  dialog({ ...shown, manifest: { ...shown.manifest, images: 2 } });
  const send = screen.getByRole("button", { name: "승인하고 보내기" });
  await userEvent.click(screen.getByRole("checkbox", { name: /비용이 들 수 있음을/ }));
  expect(send).toBeDisabled();
  await userEvent.click(screen.getByRole("checkbox", { name: /그림 2개를/ }));
  expect(send).toBeEnabled();
  const cap = screen.getByLabelText("이번 전송의 한도(원)");
  for (const value of ["1", "11"]) {
    await userEvent.clear(cap);
    await userEvent.type(cap, value);
    expect(send).toBeDisabled();
    expect(screen.getByRole("alert")).toBeInTheDocument();
  }
});

test("승인이 거절되면 창을 닫지 않고 이유를 보여 준다. 언어를 바꿔도 입력은 남고 다시 요청하지 않는다", async () => {
  reply = () => ({ status: 409, body: { error: { code: "TRANSFER_EXPIRED", message: "x", retryable: false, request_id: "r" } } });
  const on = dialog();
  await userEvent.click(screen.getByRole("checkbox", { name: /비용이 들 수 있음을/ }));
  await userEvent.click(screen.getByRole("button", { name: "승인하고 보내기" }));
  expect(await screen.findByText(transferKo["error.TRANSFER_EXPIRED"])).toBeInTheDocument();
  expect(on.approved).not.toHaveBeenCalled();
  act(() => setTxLang("en"));
  expect(screen.getByText(transferEn["error.TRANSFER_EXPIRED"])).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /may cost money/ })).toBeChecked();
  expect(asked).toHaveLength(1);
});

test("이력은 전송 여부를 모르면 모른다고 하고, 다시 하는 방법을 알린다", async () => {
  reply = () => ({ body: { data: [
    { ...shown, id: "a", status: "unknown", sent: null, recovery: { stage: "after_send", next: "reconcile_first" } },
    { ...shown, id: "b", status: "cancelled", sent: false, recovery: { stage: "before_send", next: "approve_again" } },
  ] } });
  show(<TransferHistory pid="p1" />);
  expect(await screen.findByText("전송 여부 모름")).toBeInTheDocument();
  expect(screen.getByText("전송 안 함")).toBeInTheDocument();
  expect(screen.getAllByText("비용 미확인")).toHaveLength(1);
  expect(screen.getByText(transferKo["next.reconcile_first"])).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("완전 삭제는 ID를 정확히 적어야 하고 백업 처리를 함께 보낸다", async () => {
  reply = (url) => ({ body: { data: url.endsWith("/purge") ? { project_id: "p1", name: "규정", rows: { chunks: 4 }, files: 3, backups: 1 } : {} } });
  const done = vi.fn();
  show(<PurgeDialog pid="p1" onClose={vi.fn()} onDone={done} />);
  const run = screen.getByRole("button", { name: "완전히 지우기" });
  const input = await screen.findByLabelText(/프로젝트 ID p1/);
  expect(screen.getByText(transferKo["purge.backupsLeft"])).toBeInTheDocument();
  await userEvent.type(input, "p");
  expect(run).toBeDisabled();
  await userEvent.type(input, "1");
  await userEvent.click(screen.getByRole("checkbox", { name: /백업 1개/ }));
  await userEvent.click(run);
  await waitFor(() => expect(done).toHaveBeenCalled());
  expect(asked.at(-1)).toEqual({ url: "/api/v1/projects/p1:purge", body: { confirm: "p1", delete_backups: true } });
});

test("승인 요구 오류에서만 미리보기를 꺼낸다", () => {
  const body = { message: "", retryable: false, request_id: "r", details: { transfer: shown } };
  expect(neededApproval(new ApiError(409, { ...body, code: "TRANSFER_APPROVAL_REQUIRED" }))?.id).toBe("trf_1");
  expect(neededApproval(new ApiError(409, { ...body, code: "COST_CONFIRM_REQUIRED" }))).toBeNull();
});

test("한국어와 영어의 키와 값 자리가 같다", () => {
  const places = (text: string) => (text.match(/\{\w+\}/g) ?? []).sort().join();
  for (const [key, ko] of Object.entries(transferKo)) {
    const en = transferEn[key as keyof typeof transferKo];
    expect([key, places(en)]).toEqual([key, places(ko)]);
    expect(en).not.toMatch(/[가-힣]/);
  }
});

test("휴지통은 비었으면 보이지 않고, 있으면 되돌리기와 완전히 지우기를 준다", async () => {
  let items = [{ id: "p1", name: "옛 자료" }];
  reply = (url) => ({ body: { data: url.endsWith("/purge") ? { project_id: "p1", name: "옛 자료", rows: { runs: 3 }, files: 2, backups: 0 } : url.endsWith("/trash/projects") ? items : {} } });
  show(<TrashProjects />);
  await userEvent.click(await screen.findByRole("button", { name: "옛 자료 완전히 지우기" }));
  await userEvent.type(await screen.findByLabelText(/프로젝트 ID p1/), "p1");
  items = [];
  await userEvent.click(screen.getByRole("button", { name: "완전히 지우기" }));
  await waitFor(() => expect(screen.queryByText("휴지통")).toBeNull());
  expect(asked.filter((a) => a.body)).toEqual([{ url: "/api/v1/projects/p1:purge", body: { confirm: "p1", delete_backups: false } }]);
});
