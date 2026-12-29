import AxeBuilder from "@axe-core/playwright";
import { mkdirSync, readFileSync } from "node:fs";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

// P4-08: 외부 전송 확인 → 취소·로컬 대안은 호출 0회 → 승인하면 1회 → 이력 → 휴지통에서 완전히 지우기.
// 제공자 응답만 scripts/e2e_server.py의 시험용 응답(MOCK)이다. 실제 외부 전송과 비용은 없다.
test.describe.configure({ mode: "serial", timeout: 180_000 });
const SHOTS = "../docs/screenshots/transfer";
type Data = Record<string, unknown>;
const calls = () => Number(readFileSync("../.e2e-data/provider-calls.txt", "utf-8"));
const data = async <T = Data>(r: Promise<{ json(): Promise<unknown> }>) => ((await (await r).json()) as { data: T }).data;
let pid = "";
const before: Record<string, unknown> = {};
const PATCHES: Record<string, Data> = {
  providers: { items: [{ id: "mock", kind: "openai_compat", base_url: "https://provider.invalid/v1", api_key_env: "E2E_MOCK_KEY", enabled: true }] },
  pricing: { items: [{ provider_kind: "openai_compat", model: "m", input_per_1k: 1, output_per_1k: 2, updated_at: "2026-12-29" }] },
  security: { external_transfer: "ask" },
  budget: { app_limit: 1000 },
};

async function fits(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), { message: `${name} 폭 ${width}` }).toBe(true);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, animations: "disabled" });
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}

async function prepare(api: APIRequestContext) {
  for (const [name, body] of Object.entries(PATCHES)) {
    const now = await data(api.get(`/api/v1/settings/${name}`));
    before[name] = Object.fromEntries(Object.keys(body).map((key) => [key, now[key]])); // 바꾼 칸만 되돌린다
    expect((await api.patch(`/api/v1/settings/${name}`, { data: body })).ok(), name).toBe(true);
  }
  pid = (await data(api.post("/api/v1/projects", { data: { name: "전송 확인" } }))).id as string;
  const base = `/api/v1/projects/${pid}`;
  expect((await api.patch(base, { data: { budget_limit: 1000 } })).ok()).toBe(true);
  const text = "# 환불 안내\n환불 기한은 14일입니다. 문의: hong@example.com, 010-1234-5678\n";
  await api.post(`${base}/sources`, { multipart: { files: { name: "환불.md", mimeType: "text/markdown", buffer: Buffer.from(text) } } });
  await expect.poll(async () => (await data<Data[]>(api.get(`${base}/sources`)))[0]?.status, { timeout: 60_000 }).toBe("parsed");
  await api.post(`${base}/snapshots`, { data: {} });
  await expect.poll(async () => (await data<Data[]>(api.get(`${base}/snapshots`)))?.length, { timeout: 60_000 }).toBe(1);
  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "idx", type: "index.bm25", params: {} },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } },
      { id: "ans", type: "answer.llm", params: { provider_id: "mock", model: "m" } },
    ],
    edges: [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "idx"], online: ["q", "bm25", "ans"] },
  };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await api.post(`${base}/indexes`, { data: {} });
  await expect.poll(async () => (await data<Data[]>(api.get(`${base}/jobs`))).find((j) => j.kind === "index.build")?.status, { timeout: 60_000 }).toBe("succeeded");
  const vid = (await data(api.post(`${base}/pipelines/default/versions`, { data: { note: "외부 모델" } }))).id;
  expect((await api.post(`${base}/pipelines/default/versions/${vid}:activate`)).ok()).toBe(true);
}

async function ask(page: Page) {
  await page.goto(`/projects/${pid}/playground`);
  await page.getByLabel("질문", { exact: true }).fill("환불 기한은 며칠인가요?");
  await page.getByRole("button", { name: "실행", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog;
}

test.beforeAll(async ({ playwright, baseURL }) => {
  const api = await playwright.request.newContext({ baseURL });
  await prepare(api);
  await api.dispose();
});
test.afterAll(async ({ playwright, baseURL }) => {
  // 다음 시험이 이 시험의 제공자를 보지 않게 되돌린다
  const api = await playwright.request.newContext({ baseURL });
  for (const [name, value] of Object.entries(before)) expect((await api.patch(`/api/v1/settings/${name}`, { data: value })).ok(), name).toBe(true);
  await api.dispose();
});

test("보낼 내용을 먼저 보여 주고, 취소하거나 로컬을 고르면 한 번도 보내지 않는다", async ({ page }) => {
  let dialog = await ask(page);
  await expect(dialog).toContainText("provider.invalid");
  await expect(dialog).toContainText("환불.md");
  await expect(dialog).not.toContainText("hong@example.com");
  await expect(dialog).not.toContainText("010-1234-5678");
  await expect(dialog.getByRole("button", { name: "승인하고 보내기" })).toBeDisabled();
  await fits(page, "approval");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  dialog = await ask(page);
  await dialog.getByRole("button", { name: "로컬에서 시작" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText(/환불 기한은 14일/).first()).toBeVisible();
  expect(calls()).toBe(0);
});

test("승인하면 한 번만 보내고, 이력에 남는다", async ({ page }) => {
  const dialog = await ask(page);
  await dialog.getByRole("checkbox").first().check();
  await dialog.getByRole("button", { name: "승인하고 보내기" }).click();
  await expect(page.getByText(/환불 기한은 14일이에요/).first()).toBeVisible();
  expect(calls()).toBe(1);
  await page.goto(`/projects/${pid}/jobs`);
  const history = page.getByRole("region", { name: "외부 전송 이력" });
  await expect(history.getByRole("listitem")).toHaveCount(3);
  await fits(page, "history");
});

test("휴지통에서 ID를 적어야 완전히 지우고, 지운 뒤에는 열리지 않는다", async ({ page }) => {
  expect((await page.request.delete(`/api/v1/projects/${pid}?confirm=${pid}`)).ok()).toBe(true);
  // 휴지통은 비었으면 보이지 않아 다른 화면 시험에서 빠진다. 여기서 두 언어로 접근성과 폭을 본다
  for (const [lang, restore] of [["en", "Restore 전송 확인"], ["ko", "전송 확인 되돌리기"]] as const) {
    await page.goto("/");
    await page.evaluate((l) => localStorage.setItem("rag-studio.lang", l), lang);
    await page.reload();
    await expect(page.getByRole("button", { name: restore })).toBeVisible();
    await fits(page, `trash-${lang}`);
  }
  await page.getByRole("button", { name: "전송 확인 완전히 지우기" }).click();
  const dialog = page.getByRole("dialog");
  const run = dialog.getByRole("button", { name: "완전히 지우기" });
  await expect(run).toBeDisabled();
  await dialog.getByRole("textbox").fill(pid);
  await fits(page, "purge");
  await run.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "전송 확인 완전히 지우기" })).toHaveCount(0);
  expect((await page.request.get(`/api/v1/projects/${pid}`)).status()).toBe(404);
  expect((await page.request.get(`/api/v1/projects/${pid}/transfers`)).status()).toBe(404);
});
