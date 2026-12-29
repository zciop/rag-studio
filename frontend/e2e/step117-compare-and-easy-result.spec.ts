import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P5-02 화면 18(비교)·19(쉬운 결과): 같은 조건에서만 우세를 말하고, 재지 않은 것과 0점을 나눠 보인다. 모델 호출 없음.
const SHOT = process.env.STEP117_SHOT;

async function check(page: Page, name: string) {
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: `${name} 폭 ${width}` }).toBeLessThanOrEqual(0);
    if (SHOT) await page.screenshot({ path: `${SHOT}/${name}-${width}.png`, fullPage: true, animations: "disabled" });
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${name} ${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}

test("비교와 쉬운 결과는 같은 조건에서만 차이를 말한다", async ({ page }) => {
  test.setTimeout(240_000);
  const api = page.request;
  const data = async <T = Record<string, unknown>[]>(url: string) => ((await (await api.get(url)).json()) as { data: T }).data;
  const post = async (url: string, body: unknown) => {
    const r = await api.post(url, { data: body });
    expect(r.ok(), `${url} ${await r.text()}`).toBe(true);
    return ((await r.json()) as { data: Record<string, string> }).data;
  };
  const pid = (await post("/api/v1/projects", { name: "Compare E2E" })).id!;
  const base = `/api/v1/projects/${pid}`;
  const text = "# Leave\n\nEmployees get 15 days of annual leave.\n\n# Travel\n\nThe daily meal limit is 40 dollars.\n";
  expect((await api.post(`${base}/sources`, { multipart: { files: { name: "rules.md", mimeType: "text/markdown", buffer: Buffer.from(text) } } })).ok()).toBe(true);
  await expect.poll(async () => (await data(`${base}/sources`))[0]?.status, { timeout: 90_000 }).toBe("parsed");
  await post(`${base}/snapshots`, {});
  await expect.poll(async () => (await data(`${base}/snapshots`)).length, { timeout: 60_000 }).toBe(1);
  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "idx", type: "index.bm25", params: {} },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } },
      { id: "ans", type: "answer.extractive", params: {} },
    ],
    edges: [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "idx"], online: ["q", "bm25", "ans"] },
  };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await post(`${base}/indexes`, {});
  await expect.poll(async () => (await data(`${base}/jobs`)).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 }).toBe("succeeded");
  const version = (await post(`${base}/pipelines/default/versions`, { note: "base" })).id;
  const did = (await post(`${base}/datasets`, { name: "rules" })).id;
  const csv = 'question,answerable,type,gold_doc,gold_quote\nHow many days of annual leave do employees get?,true,fact,rules.md,Employees get 15 days of annual leave.\nWhat is the daily meal limit?,true,fact,rules.md,The daily meal limit is 40 dollars.\n';
  await post(`${base}/datasets/${did}:import`, { format: "csv", text: csv });
  const wanted: Record<string, string> = { "How many days of annual leave do employees get?": "15 days", "What is the daily meal limit?": "99 dollars" };
  for (const c of await data(`${base}/datasets/${did}/cases`)) expect((await api.patch(`${base}/cases/${c.id}`, { data: { review_status: "reviewed", reference_answer: wanted[String(c.question)] } })).ok()).toBe(true);
  const evaluate = async (mode: string, k: number) => {
    const eid = (await post(`${base}/evaluations`, { dataset_id: did, version_id: version, mode, k })).evaluation_id!;
    await expect.poll(async () => (await data<Record<string, unknown>>(`${base}/evaluations/${eid}`)).ended_at, { timeout: 90_000 }).toBeTruthy();
    return eid;
  };
  const a = await evaluate("answer", 5);
  const b = await evaluate("answer", 5);
  const other = await evaluate("answer", 1);
  const search = await evaluate("retrieve", 5);

  // 19: 맞힌 수와 표본 부족, 바로 앞 평가와의 차이
  await page.goto(`/projects/${pid}/evaluations/${b}`);
  await expect(page.getByText("2개 중 1개를 맞혔어요.")).toBeVisible();
  await expect(page.getByText("표본 부족")).toBeVisible();
  await expect(page.getByText(/표본이 적어 나아졌는지 말할 수 없어요/)).toBeVisible();
  const errors = page.getByRole("button", { name: "틀린 답 보기 (1)" });
  await errors.focus();
  await page.keyboard.press("Enter");
  await expect(errors).toHaveAttribute("aria-expanded", "true");
  await check(page, "result-ko");
  await page.getByRole("list", { name: "틀린 답" }).getByRole("link").focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/evaluations/${b}/cases/`));

  // 검색만 잰 평가는 0개가 아니라 —이다
  await page.goto(`/projects/${pid}/evaluations/${search}`);
  await expect(page.getByText(/맞힌 수: —/)).toBeVisible();
  await expect(page.getByText(/개를 맞혔어요/)).toHaveCount(0);

  // 18: 같은 조건
  await page.goto(`/projects/${pid}/compare?a=${a}&b=${b}`);
  await expect(page.getByText("조건이 같아요", { exact: true })).toBeVisible();
  const differences = page.getByRole("button", { name: /^차이 보기/ });
  await differences.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("결과가 달라진 문항이 없어요.")).toBeVisible();
  await check(page, "compare-ko");

  // k가 다르면 우세를 말하지 않는다
  await page.goto(`/projects/${pid}/compare?a=${a}&b=${other}`);
  await expect(page.getByText("우세를 판정하지 않아요", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /^차이 보기/ })).toHaveCount(0);
  await expect(page.getByText(/[AB] 우세/)).toHaveCount(0);
  await check(page, "different-ko");

  // 영어 화면
  await page.evaluate(() => localStorage.setItem("rag-studio.lang", "en"));
  await page.reload();
  await expect(page.getByText("No winner is named", { exact: true })).toBeVisible();
  expect((await page.locator("main").innerText()).split("\n").filter((x) => /[가-힣]/.test(x))).toEqual([]);
  await check(page, "different-en");
  await page.goto(`/projects/${pid}/evaluations/${b}`);
  await page.getByRole("button", { name: "View errors (1)" }).click();
  await expect(page.getByText("1 of 2 correct.")).toBeVisible();
  expect((await page.locator("main").innerText()).split("\n").filter((x) => /[가-힣]/.test(x))).toEqual([]);
  await check(page, "result-en");
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Markdown report" }).click();
  const file = await (await download).createReadStream();
  let report = "";
  for await (const part of file) report += String(part);
  expect(report).toContain("# Evaluation report");
  expect(report).not.toMatch(/[가-힣]/);
});
