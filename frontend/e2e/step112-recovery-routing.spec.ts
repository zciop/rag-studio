import AxeBuilder from "@axe-core/playwright";
import { mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// P3-04~06: 읽기 점검(로컬 복구 → 그림 읽기 → 칸 승인 → 답)과 자동 선택 이유. 그림 판독은 시험용 응답(MOCK)이고 외부 호출은 없다.
const DIR = path.resolve(process.cwd(), "../.e2e-data/regions");
const SHOTS = "../docs/screenshots/recovery-routing";
type Data = Record<string, unknown>;

async function fits(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: `${name} 폭 ${width}` }).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true });
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}
const get = async <T = Data[]>(page: Page, url: string) => ((await (await page.request.get(url)).json()) as { data: T }).data;

async function project(page: Page, name: string, kinds: string[]) {
  const made = await page.request.post("/api/v1/projects", { data: { name } });
  const pid = ((await made.json()) as { data: { id: string } }).data.id;
  const base = `/api/v1/projects/${pid}`;
  for (const kind of kinds) {
    const r = await page.request.post(`${base}/sources`, { multipart: { files: { name: `${kind}.pdf`, mimeType: "application/pdf", buffer: readFileSync(path.join(DIR, `${kind}.pdf`)) } } });
    expect(r.ok(), await r.text()).toBe(true);
  }
  await expect.poll(async () => (await get(page, `${base}/sources`)).every((d) => d.status === "parsed"), { timeout: 90_000 }).toBe(true);
  const docs = Object.fromEntries((await get(page, `${base}/sources`)).map((d) => [String(d.name), String(d.id)]));
  return { pid, base, docs };
}

test.describe.configure({ mode: "serial" });

test("정상 문서에는 복구 버튼이 없고, 표는 이 컴퓨터에서만 복구한다", async ({ page }) => {
  test.setTimeout(180_000);
  const { pid, docs } = await project(page, "읽기 점검 E2E", ["text", "ruled"]);
  await page.goto(`/projects/${pid}/sources/${docs["text.pdf"]}/review?view=regions`);
  await expect(page.getByRole("heading", { name: "복구할 곳이 없어요" })).toBeVisible();
  await expect(page.getByRole("button", { name: "로컬에서 시작" })).toHaveCount(0);

  await page.goto(`/projects/${pid}/sources/${docs["ruled.pdf"]}/review?view=regions`);
  await expect(page.getByText("표의 행과 열을 살려야 해요").first()).toBeVisible();
  await fits(page, "regions");
  await page.getByRole("button", { name: "로컬에서 시작" }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/rev=/);
  await expect(page.getByText("복구함", { exact: true }).first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("이 컴퓨터에서 실행").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "로컬에서 시작" })).toHaveCount(0);
});

test("그림은 고른 영역만 읽고, 확인 전에는 답하지 않고, 승인한 뒤 같은 값으로 답한다", async ({ page }) => {
  test.setTimeout(240_000);
  const { pid, base, docs } = await project(page, "그림 읽기 E2E", ["chart"]);
  const doc = docs["chart.pdf"]!;
  const asked = (JSON.parse(readFileSync(path.join(DIR, "chart.json"), "utf-8")) as { question: string; answer: string | null }[]).find((q) => q.answer)!;
  await page.goto(`/projects/${pid}/sources/${doc}/review?view=regions`);
  const read = page.getByRole("button", { name: /고른 그림 \d+개 읽기/ });
  await expect(read).toBeDisabled();
  await page.getByRole("checkbox", { name: /차트 .* 고르기/ }).first().check();
  await read.click();
  const dialog = page.getByRole("dialog");
  // 외부 모델: 막힌 이유가 보이고 실행할 수 없다
  await dialog.getByLabel("읽는 방법").selectOption("nebius");
  await expect(dialog.getByRole("link", { name: "설정에서 고치기" })).toBeVisible();
  await expect(dialog.getByRole("button", { name: /확인하고 보내기|읽기 시작/ })).toBeDisabled();
  await fits(page, "read-dialog");
  // 취소하면 새 버전이 생기지 않는다
  await dialog.getByRole("button", { name: "취소" }).click();
  expect((await get<{ revisions: unknown[] }>(page, `${base}/sources/${doc}`)).revisions).toHaveLength(1);
  await read.click();
  await dialog.getByLabel("읽는 방법").selectOption("fixture");
  await expect(dialog.getByText(/실제 모델이 읽은 결과가 아니에요/)).toBeVisible();
  await dialog.getByRole("button", { name: "읽기 시작" }).click();
  await expect(page.getByText("시험용 응답 (MOCK)").first()).toBeVisible({ timeout: 60_000 });
  await fits(page, "recovered");

  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } }, { id: "idx", type: "index.bm25", params: {} }, { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } }, { id: "ans", type: "answer.extractive", params: { tables: true } },
    ],
    edges: [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "idx"], online: ["q", "bm25", "ans"] },
  };
  const build = async (n: number) => {
    expect((await page.request.post(`${base}/snapshots`, { data: {} })).ok()).toBe(true);
    await expect.poll(async () => (await get(page, `${base}/snapshots`)).length, { timeout: 60_000 }).toBe(n);
    const draft = await page.request.put(`${base}/pipelines/default/draft`, { data: spec });
    expect(draft.ok(), await draft.text()).toBe(true);
    expect((await page.request.post(`${base}/indexes`, { data: {} })).ok()).toBe(true);
    await expect.poll(async () => (await get(page, `${base}/jobs`)).filter((j) => j.kind === "index.build" && j.status === "succeeded").length, { timeout: 90_000 }).toBe(n);
  };
  const ask = async () => {
    const r = await page.request.post(`${base}/query`, { data: { question: asked.question } });
    expect(r.ok(), await r.text()).toBe(true);
    return ((await r.json()) as { data: { run: { answer: string | null; answer_status: string } } }).data;
  };
  await build(1);
  expect((await ask()).run.answer ?? "").not.toContain(asked.answer!);

  await page.getByRole("button", { name: /확인할 값 \d+개 보기/ }).click();
  await expect(page.getByRole("heading", { name: "복구한 표의 칸" })).toBeVisible();
  await page.getByRole("button", { name: "확인할 칸 모두 선택" }).click();
  await page.getByRole("button", { name: "변경 검토" }).click();
  await page.getByLabel("값·행·열·단위를 원본과 하나씩 비교했어요").check();
  await page.getByRole("button", { name: "맞는 값으로 승인" }).click();
  await expect(page.getByText("사람 승인", { exact: true }).first()).toBeVisible({ timeout: 60_000 });
  await build(2);
  const done = await ask();
  expect(JSON.stringify(done).replace(/,/g, "")).toContain(asked.answer!.replace(/,/g, ""));
  expect(done.run.answer_status).toBe("answered");

  // 질문 화면: 근거 사슬에 복구 방식이 남고, 이 질문에 맞는 방법을 설명한다
  await page.goto(`/projects/${pid}/playground`);
  await page.getByRole("textbox").first().fill(asked.question);
  await page.getByRole("button", { name: "실행", exact: true }).click();
  await page.getByRole("button", { name: "이 질문에 맞는 방법 보기" }).click();
  await expect(page.getByRole("heading", { name: "자동으로 고른 방법" })).toBeVisible();
  await page.getByText("다른 방법과 고르지 않은 이유").click();
  await expect(page.getByText("아직 지원 안 함")).toBeVisible();
  await fits(page, "route-question");
  await page.setViewportSize({ width: 1280, height: 900 });

  // 인사말과 순수 계산은 자료를 찾지 않는다. 원하면 그대로 찾을 수 있다
  await page.getByRole("textbox").first().fill("1200 / 4 = ?");
  await page.getByRole("button", { name: "실행", exact: true }).click();
  await expect(page.getByRole("heading", { name: "자료를 찾지 않고 답했어요" })).toBeVisible();
  await expect(page.getByText(/→ 300/)).toBeVisible();
  await page.getByRole("button", { name: "그래도 자료에서 찾기" }).click();
  await expect(page.getByRole("heading", { name: "자료를 찾지 않고 답했어요" })).toHaveCount(0);
});

test("영어 화면에 한국어가 섞이지 않고, 추천 이유를 보고 구조를 고른다", async ({ page }) => {
  test.setTimeout(180_000);
  const { pid, base, docs } = await project(page, "Routing E2E", ["text", "ruled", "chart"]);
  expect((await page.request.post(`${base}/snapshots`, { data: {} })).ok()).toBe(true);
  await expect.poll(async () => (await get(page, `${base}/snapshots`)).length, { timeout: 60_000 }).toBe(1);
  await page.goto(`/projects/${pid}/sources/${docs["chart.pdf"]}/review?view=regions`);
  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByText("This chart has axes and bars").first()).toBeVisible();
  const main = page.getByRole("main");
  expect(await main.innerText()).not.toMatch(/[가-힣]/);
  await page.goto(`/projects/${pid}/builder?recommend=1`);
  const card = page.getByRole("dialog");
  await expect(card.getByRole("heading", { name: "Automatically chosen method" })).toBeVisible({ timeout: 30_000 });
  await card.getByText("Other methods and why they were not chosen").click();
  await expect(card.getByText("Not supported yet")).toBeVisible();
  await fits(page, "route-wizard");
  await page.setViewportSize({ width: 1280, height: 900 });
  await card.getByRole("button", { name: "Use Hybrid search RAG" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});
