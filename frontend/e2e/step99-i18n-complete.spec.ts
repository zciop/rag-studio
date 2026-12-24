import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";

// STEP 16(i18n 완성): Builder · Playground · OwnerGate의 KO/EN 즉시 전환, 영문 기본 샘플 체험.
// 기본 로케일(ko-KR)에서 기존 한국어 문구가 그대로 보이는지도 함께 확인한다.
const SHOTS = process.env.RAG_I18N_SHOTS ?? "../docs/screenshots/i18n-complete";

async function axeCritical(page: Page, label: string) {
  const res = await new AxeBuilder({ page }).analyze();
  expect(res.violations.filter((v) => v.impact === "critical").map((v) => `${label}: ${v.id}`)).toEqual([]);
}

async function shot(page: Page, name: string, width = 1280) {
  mkdirSync(SHOTS, { recursive: true });
  await page.setViewportSize({ width, height: 900 });
  await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, `${name} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
}

test.describe.configure({ mode: "serial" });
let pid = "";

test("준비: 영문 문서가 든 샘플 구성(색인·버전 포함)을 만든다", async ({ page }) => {
  test.setTimeout(180_000);
  const api = page.request;
  pid = (await (await api.post("/api/v1/projects", { data: { name: "STEP 16 i18n", template_id: "builtin-hybrid" } })).json()).data.id;
  const docs: Record<string, string> = {
    "leave-en.md": "# Annual leave\nEmployees receive 15 days of annual paid leave each year.\n\n## Requests\nRequests must be made at least one day in advance.",
    "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 하루 전까지 신청한다.",
  };
  for (const [name, text] of Object.entries(docs)) {
    await api.post(`/api/v1/projects/${pid}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
  }
  await expect.poll(async () => {
    const r = await api.get(`/api/v1/projects/${pid}/sources`);
    if (!r.ok()) return false;
    const rows = (await r.json()).data as { status: string }[];
    return rows.length === 2 && rows.every((d) => d.status === "parsed");
  }, { timeout: 90_000 }).toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data.length, { timeout: 20_000 }).toBe(1);
  const spec = (await (await api.get(`/api/v1/projects/${pid}/pipelines/default/draft`)).json()).data.spec;
  spec.nodes.find((n: { id: string }) => n.id === "dense_idx").params.embedder = "hash";
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push(["q", "ans"], ["fuse", "ans"]);
  spec.lanes.online.push("ans");
  await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: spec });
  await api.post(`/api/v1/projects/${pid}/indexes`, { data: {} });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/indexes`)).json()).data[0]?.status, { timeout: 30_000 }).toBe("ready");
  await api.post(`/api/v1/projects/${pid}/pipelines/default/versions`, { data: {} });
});

test("Builder: KO 기본 문구 유지 · EN 즉시 전환(인스펙터 파라미터 포함) · 스크린샷", async ({ page }) => {
  await page.goto(`/projects/${pid}/builder`);
  await expect(page.getByRole("heading", { name: "Builder" })).toBeVisible();
  await expect(page.getByRole("button", { name: "초안 저장" })).toBeVisible();
  await expect(page.getByText("검증 통과")).toBeVisible();
  await shot(page, "builder-ko", 1280);

  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByText(/Guided mode/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Save draft" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Build index" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "RRF fusion" })).toBeVisible();
  await expect(page.getByLabel("Keep after fusion", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Recommended setup" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Test run" }).first()).toBeVisible();
  await axeCritical(page, "Builder EN");
  await shot(page, "builder-en", 1280);
  await shot(page, "builder-en", 1440);

  // 새로고침 없이 즉시 KO로 돌아오고 URL·편집 상태가 유지된다
  await page.getByRole("radio", { name: "KO" }).click();
  await expect(page).toHaveURL(new RegExp(`/projects/${pid}/builder`));
  await expect(page.getByRole("button", { name: "초안 저장" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "RRF 결합" })).toBeVisible();
  expect(await page.evaluate(() => window.localStorage.getItem("rag-studio.lang"))).toBe("ko");
});

test("Playground: EN 전환 후 질의·인용·근거·실행 추적 · 스크린샷", async ({ page }) => {
  await page.goto(`/projects/${pid}/playground`);
  await expect(page.getByRole("heading", { name: "Playground" })).toBeVisible();
  await expect(page.getByLabel("질문", { exact: true })).toBeVisible();
  await shot(page, "playground-ko", 1280);

  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByRole("button", { name: "Run", exact: true })).toBeVisible();
  await expect(page.getByText("Enter a question and run it")).toBeVisible();
  await page.getByLabel("Question", { exact: true }).fill("How many days of annual leave do employees get?");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Answer" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Run trace" })).toBeVisible();
  await expect(page.locator(".badge").filter({ hasText: /^(Grounded|Retrieval only|Abstained)/ }).first()).toBeVisible();
  await expect(page.getByLabel("Citations")).toContainText("Source");
  await axeCritical(page, "Playground EN");
  await shot(page, "playground-en", 1280);
  await shot(page, "playground-en", 1440);

  await page.getByRole("button", { name: "Run trace" }).click();
  await expect(page.getByRole("heading", { name: "Run trace" })).toBeVisible();
  await expect(page.getByRole("radio", { name: "Stages" })).toBeVisible();
  await shot(page, "playground-trace-en", 1280);
  await page.getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("heading", { name: "Run trace" })).toBeHidden();

  // 영문 결과 화면에서 한국어로 되돌리면 한국어 라벨로 즉시 바뀐다
  await page.getByRole("radio", { name: "KO" }).click();
  await expect(page.getByRole("heading", { name: "답" })).toBeVisible();
  await expect(page.getByRole("button", { name: "실행 추적" })).toBeVisible();
});

test("OwnerGate: KO/EN 전환(로그인 화면) · 스크린샷", async ({ page }) => {
  await page.route("**/api/v1/auth/status", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ data: { mode: "vercel", authenticated: false, configured: true, read_only: false } }) }),
  );
  await page.addInitScript(() => window.localStorage.setItem("rag-studio.lang", "ko"));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "RAG Studio · 소유자 확인" })).toBeVisible();
  await expect(page.getByRole("button", { name: "소유자 확인" })).toBeVisible();
  await shot(page, "owner-ko", 1280);

  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByRole("heading", { name: "RAG Studio · Owner verification" })).toBeVisible();
  await expect(page.getByText("Enter the owner password to access this private workspace.")).toBeVisible();
  await expect(page.getByLabel("Owner password")).toBeVisible();
  await expect(page.getByRole("button", { name: "Verify owner" })).toBeVisible();
  await axeCritical(page, "OwnerGate EN");
  await shot(page, "owner-en", 1280);

  await page.getByRole("radio", { name: "KO" }).click();
  await expect(page.getByRole("heading", { name: "RAG Studio · 소유자 확인" })).toBeVisible();
});

test("영문 샘플: EN 1분 체험 버튼이 영문 규정이 든 샘플 프로젝트를 만든다", async ({ page }) => {
  test.setTimeout(120_000);
  await page.addInitScript(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: /All projects|Choose what to build/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Start the 1-minute tour" })).toBeVisible();
  await expect(page.getByText("Tour RAG in one minute with sample data")).toBeVisible();
  await shot(page, "home-en-walkthrough", 1280);
  await page.getByRole("button", { name: "Start the 1-minute tour" }).click();
  await expect(page).toHaveURL(/\/projects\/prj_/);
  await expect(page.getByRole("note").first()).toContainText("Sample data");
  await expect(page.getByRole("heading", { name: "Sample · Fictional company policies" })).toBeVisible({ timeout: 30_000 });
  const projects = (await (await page.request.get("/api/v1/projects")).json()).data as { id: string; name: string; language: string }[];
  const sample = projects.find((p) => p.name === "Sample · Fictional company policies");
  expect(sample?.language).toBe("en");
  const sources = (await (await page.request.get(`/api/v1/projects/${sample!.id}/sources`)).json()).data as { name: string; status: string }[];
  expect(sources.length).toBe(9);
  expect(sources.map((s) => s.name)).toContain("07_Annual_Leave_Policy_EN.md");
});
