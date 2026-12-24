import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P0-01: 제품 계약 저장 → 같은 규격으로 평가 → 실측 판정, 인용 번호와 원문 위치 일치, 기술·모델 목록.
async function audit(page: Page, label: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  for (const width of [1280, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    const res = await new AxeBuilder({ page }).analyze();
    expect(res.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => `${label} ${width}: ${v.id}`)).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${label} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
}

test("P0-01: 제품 계약·실측 판정·인용 번호·기술 목록", async ({ page }, info) => {
  test.setTimeout(240_000);
  const get = async (path: string) => (await (await page.request.get(`/api/v1${path}`)).json()).data;
  const post = async (path: string, data: unknown = {}) => {
    const r = await page.request.post(`/api/v1${path}`, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return (await r.json()).data;
  };
  const pid = (await post("/projects:sample")).id;
  const base = `/projects/${pid}`;
  await expect.poll(async () => (await get(`${base}/sources`)).every((d: { status: string }) => d.status === "parsed"), { timeout: 90_000 }).toBe(true);
  await post(`${base}/snapshots`);
  await expect.poll(async () => (await get(`${base}/snapshots`)).length, { timeout: 30_000 }).toBeGreaterThan(0);
  const spec = (await get(`${base}/pipelines/default/draft`)).spec;
  spec.nodes.find((n: { id: string }) => n.id === "dense_idx").params.embedder = "hash";
  if (!spec.nodes.some((n: { type: string }) => n.type.startsWith("answer."))) {
    spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
    spec.edges.push(["q", "ans"], [spec.nodes.some((n: { id: string }) => n.id === "fuse") ? "fuse" : "rrf", "ans"]);
    spec.lanes.online.push("ans");
  }
  const put = await page.request.put(`/api/v1${base}/pipelines/default/draft`, { data: spec });
  expect(put.ok(), await put.text()).toBe(true);
  await post(`${base}/indexes`);
  await expect.poll(async () => (await get(`${base}/indexes`))[0]?.status, { timeout: 60_000 }).toBe("ready");
  const version = (await post(`${base}/pipelines/default/versions`)).id;
  await post(`${base}/pipelines/default/versions/${version}:activate`);
  const did = (await post(`${base}/datasets`, { name: "공식 규정" })).id;
  await post(`${base}/datasets/${did}:import-sample`);
  for (const c of await get(`${base}/datasets/${did}/cases`)) {
    await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  await post(`${base}/datasets/${did}:freeze`);

  // 1. 계약 저장: 측정 전에는 미측정
  await page.goto(`${base}/contract`);
  await expect(page.getByText("아직 제품 계약이 없어요", { exact: false })).toBeVisible();
  await page.getByLabel("목적", { exact: true }).fill("직원이 사내 규정을 근거와 함께 확인한다");
  await page.getByLabel("사용자", { exact: true }).fill("전 직원");
  await page.getByLabel("고정할 자료 스냅샷").selectOption({ index: 1 });
  await page.getByLabel("평가셋(잠긴 버전)").selectOption(did);
  await page.getByLabel("평가 split").selectOption("dev");
  await page.getByRole("button", { name: "조건 추가" }).click();
  await page.getByLabel("지표").selectOption("citation_validity");
  await page.getByLabel("목표값").fill("1");
  await page.getByRole("button", { name: "새 버전으로 저장" }).click();
  const judged = page.getByRole("region", { name: "실측 판정" });
  await expect(judged.getByText("미측정")).toBeVisible();
  await audit(page, "제품 계약");

  // 2. 같은 규격으로 평가하면 그 결과로만 판정한다
  const { evaluation_id: eid } = await post(`${base}/evaluations`, { dataset_id: did, split: "dev", mode: "answer", k: 5 });
  await expect.poll(async () => Boolean((await get(`${base}/evaluations/${eid}`)).ended_at), { timeout: 90_000 }).toBe(true);
  const report = await get(`${base}/evaluations/${eid}`);
  expect(report.metrics.citation_validity.value, "인용 유효성").toBe(1);
  await page.reload();
  await expect(judged.getByText("충족")).toBeVisible();
  await expect(judged.locator("tbody tr").first()).toContainText(String(report.metrics.citation_validity.eligible));
  await page.screenshot({ path: info.outputPath("contract.png"), fullPage: true });
  await page.getByRole("link", { name: "평가 결과 열기" }).click();
  await expect(page).toHaveURL(new RegExp(`${eid}$`));

  // 3. 인용 버튼의 번호가 근거 목록의 번호와 같고, 원문 링크가 실제로 인용한 문장을 연다
  await page.goto(`${base}/playground`);
  await page.getByLabel("질문", { exact: true }).fill("연차 신청은 언제까지 해야 하나요?");
  const answered = page.waitForResponse((r) => r.url().endsWith("/query") && r.request().method() === "POST");
  await page.getByRole("button", { name: "실행", exact: true }).click();
  const run = (await (await answered).json()).data.run;
  expect(run.answer_status).toBe("answered");
  const numbers = (texts: string[]) => new Set(texts.map((x) => x.match(/\d+/)?.[0]));
  const buttons = await page.getByLabel("인용", { exact: true }).getByRole("button").allInnerTexts();
  expect(buttons.length).toBeGreaterThan(0);
  const cited = page.locator(".result-list li").filter({ has: page.getByRole("link", { name: /원문에서 보기|근거 문장 위치/ }) });
  expect(numbers(await cited.locator(".badge").filter({ hasText: /^#\d+$/ }).allInnerTexts())).toEqual(numbers(buttons));
  await page.getByRole("link", { name: /원문에서 보기|근거 문장 위치/ }).first().click();
  await expect(page).toHaveURL(/review\?.*start=\d+/);
  await expect(page.locator("mark").first()).toBeVisible();
  const flat = (x: string) => x.replace(/\s+/g, "");
  const marked = flat((await page.locator("mark").allInnerTexts()).join(""));
  const sentences = String(run.answer).split(/(?<=다\.)\s*/).filter(Boolean).map(flat);
  expect(sentences.some((x) => marked.includes(x)), "연 원문에 인용한 문장이 있어야 한다").toBe(true);

  // 4. 기술·모델 목록
  await page.goto("/settings/capabilities");
  await expect(page.getByRole("heading", { name: "아직 지원하지 않는 기술" })).toBeVisible();
  await expect(page.getByRole("region", { name: "모델", exact: true })).toContainText("Qwen2.5 3B");
  await audit(page, "기술·모델 목록");
  await page.screenshot({ path: info.outputPath("capabilities.png"), fullPage: true });
});
