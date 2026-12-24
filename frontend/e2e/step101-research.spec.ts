import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P0-03: 화면에서 연구 시작 → 실제 평가 → 가설·실측 구분 → 승인 → 되돌리기 → 진단. 외부 요청 0회.
async function audit(page: Page, label: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  for (const width of [1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    const res = await new AxeBuilder({ page }).analyze();
    expect(res.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => `${label} ${width}: ${v.id} ${v.nodes[0]?.target}`)).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${label} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
}

const Q = [
  ["연차 신청 기한이 2024년과 2025년 사이에 어떻게 바뀌었나요?", ["01_휴가_규정_2024.md", "연차는 사용 3일 전까지 전자결재로 신청한다."], ["02_휴가_규정_2025_개정.md", "연차는 사용 1일 전까지 전자결재로 신청한다."]],
  ["2025년 개정 규정에서 연차는 며칠 전까지 신청하나요?", ["02_휴가_규정_2025_개정.md", "연차는 사용 1일 전까지 전자결재로 신청한다."]],
] as const;

test("P0-03: 연구 에이전트 전체 흐름", async ({ page }, info) => {
  test.setTimeout(240_000);
  const outside: string[] = [];
  page.on("request", (r) => { if (!/^(http:\/\/127\.0\.0\.1:|data:|blob:)/.test(r.url())) outside.push(r.url()); });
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
  // 결과를 하나만 남기는 구성이라 근거가 두 곳인 질문을 실제로 놓친다.
  const spec = (await post(`${base}/recommendations`)).candidates[0].spec;
  spec.nodes.find((n: { type: string }) => n.type === "retrieve.bm25").params.k = 1;
  const put = await page.request.put(`/api/v1${base}/pipelines/default/draft`, { data: spec });
  expect(put.ok(), await put.text()).toBe(true);
  await post(`${base}/indexes`);
  await expect.poll(async () => (await get(`${base}/indexes`))[0]?.status, { timeout: 60_000 }).toBe("ready");
  const version = (await post(`${base}/pipelines/default/versions`)).id;
  await post(`${base}/pipelines/default/versions/${version}:activate`);
  const did = (await post(`${base}/datasets`, { name: "연구 문항" })).id;
  await post(`${base}/datasets/${did}:commit-questions`, {
    official_split: "dev",
    rows: Q.map(([question, ...gold], i) => ({ external_id: `r${i}`, question, gold_quotes: gold.map(([doc, quote]) => ({ doc, quote })) })),
  });
  for (const c of await get(`${base}/datasets/${did}/cases`)) {
    await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  await post(`${base}/datasets/${did}:freeze`);
  const activeVersion = async () => (await get(`${base}/pipelines/default/versions`)).find((v: { active: boolean }) => v.active).id;

  // 1. 점검하고 한도에 동의해야 시작할 수 있고, 설정을 바꾸면 동의가 풀린다
  await page.goto(`${base}/research`);
  const start = page.getByRole("button", { name: "연구 시작" });
  await expect(start).toBeDisabled();
  await page.getByLabel("목적", { exact: true }).fill("직원이 사내 규정을 근거와 함께 찾는다");
  await page.getByLabel("분석 방식").selectOption("mock");
  await page.getByRole("button", { name: "실행 전 점검" }).click();
  await expect(page.getByText("외부로 보내는 내용이 없어요", { exact: false })).toBeVisible();
  await page.getByLabel("위 한도로 실행하는 데 동의해요").check();
  await expect(start).toBeEnabled();
  await page.getByLabel("검색 결과 수 k").fill("4");
  await expect(start).toBeDisabled();
  await page.getByLabel("검색 결과 수 k").fill("5");
  await expect(start).toBeEnabled();
  await audit(page, "연구 시작");
  await start.click();
  await expect(page).toHaveURL(/research\/res_/);

  // 2. 실제 평가가 끝나고 승인을 기다린다. Mock 문장과 실제 실행을 구분해 보여 준다
  await expect(page.getByRole("heading", { name: "추천안 승인" })).toBeVisible({ timeout: 120_000 });
  await expect(page.getByText("모델의 판단이 아니에요. 평가 수치만 실제 실행 결과예요.", { exact: false })).toBeVisible();
  const measured = page.getByRole("region", { name: "연구: 기준선과 설계 후보" });
  await expect(measured.getByText("채택")).toBeVisible();
  const run = (await get(`${base}/research`))[0];
  const detail = await get(`${base}/research/${run.id}`);
  const chosen = detail.rounds[0].candidates.find((c: { version_id: string }) => c.version_id === detail.rounds[0].accepted_version_id);
  await expect(measured).toContainText(chosen.metrics.ndcg.value.toFixed(3));
  expect(detail.usage).toMatchObject({ model_calls: 0, external_calls: 0, cost: 0 });
  expect(await activeVersion()).toBe(version);
  await audit(page, "연구 결과");
  await page.screenshot({ path: info.outputPath("research.png"), fullPage: true });

  // 3. 별도 검토가 없으면 그 사실을 받아들여야 적용된다. 되돌리면 원래 버전이다
  const approve = page.getByRole("button", { name: "승인하고 적용" });
  await page.getByLabel("추천안을 활성 구성으로 적용해요").check();
  await expect(approve).toBeDisabled();
  await page.getByLabel("별도 검토 없이 적용하는 것을 받아들여요").check();
  await approve.click();
  await expect(page.getByText("추천안이 활성 구성이에요.")).toBeVisible();
  expect(await activeVersion()).toBe(detail.recommended_version_id);
  await page.getByLabel("연구 전 구성으로 되돌려요").check();
  await page.getByRole("button", { name: "되돌리기" }).click();
  await expect(page.locator(".card .badge", { hasText: "되돌림" }).first()).toBeVisible();
  expect(await activeVersion()).toBe(version);

  // 4. 진단은 가설만 남기고 구성을 바꾸지 않는다. 영어 화면도 같은 기능을 쓴다
  //    실패가 있던 기준선 평가를 고른다. 기본값인 최근 평가는 추천안을 잰 것이라 실패가 없을 수 있다
  await page.getByRole("radio", { name: "평가 진단만" }).click();
  const baseline = detail.rounds[0].candidates.find((c: { outcome: string }) => c.outcome === "baseline");
  await page.getByLabel("진단할 평가").selectOption(baseline.evaluation_id);
  await page.getByRole("button", { name: "진단 시작" }).click();
  await expect(page.getByText("구성은 바꾸지 않았어요", { exact: false })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByRole("region", { name: "가설" }).getByText("미검증").first()).toBeVisible();
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "Research agent" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Hypotheses" })).toContainText("Unverified");
  await audit(page, "연구 영어");
  expect(outside, "외부 요청").toEqual([]);
});
