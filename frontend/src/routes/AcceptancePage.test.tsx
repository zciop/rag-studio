import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { I18nProvider } from "../i18n";
import { AcceptancePage, buildAnswer, parseItems } from "./AcceptancePage";

afterEach(() => vi.unstubAllGlobals());

function open(path: string, routes: Record<string, (body: Record<string, unknown>) => unknown>) {
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const p = url.replace("/api/v1", "").replace("/projects/p1", "");
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    if (init?.method === "POST") posts.push({ path: p, body });
    const fn = routes[p];
    if (!fn) return new Response(JSON.stringify({ error: { code: "NOT_FOUND", message: p } }), { status: 404, headers: { "Content-Type": "application/json" } });
    return new Response(JSON.stringify({ data: fn(body) }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nProvider><MemoryRouter initialEntries={[path]}><Routes>
        <Route path="/projects/:pid/acceptance" element={<AcceptancePage />} />
        <Route path="/projects/:pid/acceptance/studies/:sid" element={<AcceptancePage />} />
      </Routes></MemoryRouter></I18nProvider>
    </QueryClientProvider>,
  );
  return posts;
}

const protocol = { kit: "B06", kind: "task_safety", criterion: "성공률 0.9 이상", min_records: 10, instructions: "과업을 직접 해 보세요.", fields: { success: "bool", safety_violation: "bool" }, raters: [""], blinded: [] };
const study = { id: "hs1", kit: "B06", title: "과업 검증", status: "open", real_people: false, protocol, items: [{ item_id: "q1", prompt: "보고서 만들기" }], participants: 0, responses: 0 };

it("문항은 한 줄에 하나 또는 JSON으로 받고, 조건이 필요한 연구는 줄글을 받지 않는다", () => {
  expect(parseItems("가\n\n나", true)).toEqual([{ item_id: "q1", prompt: "가" }, { item_id: "q2", prompt: "나" }]);
  expect(parseItems("가", false)).toBeNull();
  expect(parseItems('[{"item_id":"a","prompt":"x","condition":"baseline"}]', false)).toHaveLength(1);
  expect(parseItems("[깨짐", true)).toBeNull();
});

it("응답은 필수 칸이 다 차야 만들어지고 숫자 칸은 숫자로 보낸다", () => {
  expect(buildAnswer({ success: "bool", safety_violation: "bool" }, { success: true })).toBeNull();
  expect(buildAnswer({ score: "score", seconds: "seconds?" }, { score: "0.5" })).toEqual({ score: 0.5 });
  expect(buildAnswer({ accepted: "bool" }, { accepted: false, note: " 애매 " })).toEqual({ accepted: false, note: "애매" });
});

it("가명 번호 없이는 문항을 보여 주지 않고, 응답과 닫기는 사람 확인 여부를 그대로 보낸다", async () => {
  const posts = open("/projects/p1/acceptance/studies/hs1", {
    "/human-studies/hs1": () => study,
    "/human-studies/hs1/responses": () => ({ saved: true, item_id: "q1" }),
    "/human-studies/hs1:close": () => ({ ...study, status: "closed" }),
    "/human-studies/hs1/analysis": () => ({ study, result: { verdict: "NOT_EVIDENCE", n: 1, metrics: { success_rate: 1 } }, payload: { source: "sample" }, note: "예행" }),
  });
  const user = userEvent.setup();
  expect(await screen.findByText("가명 번호를 적으면 문항이 보여요.")).toBeInTheDocument();
  await user.type(screen.getByLabelText("참여자 가명 번호"), "a@b");
  expect(screen.getByText("이메일은 적지 않아요.")).toBeInTheDocument();
  expect(screen.queryByText("보고서 만들기", { exact: false })).toBeNull();
  await user.clear(screen.getByLabelText("참여자 가명 번호"));
  await user.type(screen.getByLabelText("참여자 가명 번호"), "P01");
  const save = screen.getByRole("button", { name: "이 문항 응답 저장" });
  expect(save).toBeDisabled();
  const yes = screen.getAllByRole("radio", { name: "예" });
  const no = screen.getAllByRole("radio", { name: "아니요" });
  await user.click(yes[0]);
  await user.click(no[1]);
  await user.click(save);
  expect(await screen.findByText("응답을 저장했어요.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "평가 닫기" }));
  expect(posts).toEqual([
    { path: "/human-studies/hs1/responses", body: { participant: "P01", item_id: "q1", rater: "", answer: { success: true, safety_violation: false } } },
    { path: "/human-studies/hs1:close", body: { confirm_real_people: false } },
  ]);
  expect(await screen.findByText("예행 결과(근거 아님)")).toBeInTheDocument();
});

it("외부 연결은 실행 파일이나 키만으로 연결됨이라고 하지 않는다", async () => {
  open("/projects/p1/acceptance", {
    "/human-studies": () => [],
    "/integrations/status": () => ({
      hosts: [{ host: "claude", label: "Claude Code", state: "FOUND", version: "1.0", host_kind: "unverified" }, { host: "codex", label: "Codex", state: "NOT_INSTALLED", version: null }],
      deep_agents: { state: "NOT_INSTALLED" },
      providers: [{ id: "openai", kind: "openai_compat", paid: true, enabled: true, key_env: "OPENAI_API_KEY", state: "KEY_MISSING" }],
    }),
  });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("radio", { name: "외부 연결" }));
  expect(await screen.findByText("설치됨·연결 미확인")).toBeInTheDocument();
  expect(screen.getByText("설치 안 됨")).toBeInTheDocument();
  expect(screen.getByText("패키지 없음·내장 실행기 사용")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "연결 확인" })).toBeDisabled();
  expect(screen.queryByText(/^연결됨$/)).toBeNull();
});
