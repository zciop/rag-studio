import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P1-01: 화면에서 단계별 최적화 시작 → 실제 평가 → 독립 최종 평가 → 승인 → 되돌리기 → 결과 파일 → 사람 평가. 외부 요청 0회.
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

const CITIES = ["부산", "대구", "광주", "인천"];
const ANIMALS = "수달 고래 여우 사슴 늑대 참새 부엉이 거북 문어 연어".split(" ");

test("P1-01: 단계별 자동 최적화 전체 흐름", async ({ page }, info) => {
  test.setTimeout(240_000);
  const outside: string[] = [];
  page.on("request", (r) => { if (!/^(http:\/\/127\.0\.0\.1:|data:|blob:)/.test(r.url())) outside.push(r.url()); });
  const get = async (path: string) => (await (await page.request.get(`/api/v1${path}`)).json()).data;
  const post = async (path: string, data: unknown = {}) => {
    const r = await page.request.post(`/api/v1${path}`, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return (await r.json()).data;
  };
  // 제목과 사실이 다른 조각으로 갈라지는 자료라, 작은 조각에서는 어느 도시의 사실인지 실제로 놓친다.
  const pid = (await post("/projects", { name: "갈라진 제목", language: "ko" })).id;
  const base = `/projects/${pid}`;
  const rows: { question: string; gold_quotes: { doc: string; quote: string }[] }[] = [];
  for (const [n, city] of CITIES.entries()) {
    const parts = ANIMALS.flatMap((animal, i) => {
      const fact = `${animal} 정원은 ${n * 10 + i + 3}마리다. 매일 아침에 수를 센다.`;
      rows.push({ question: `${city} ${i + 1}호 보호소의 ${animal} 정원은 몇 마리인가요?`, gold_quotes: [{ doc: `doc${n}.md`, quote: fact }] });
      return [`${city} ${i + 1}호 보호소 안내문이다. 이 시설은 ${city} 시청이 관리하고 주말에는 문을 닫는다.`, fact];
    });
    const r = await page.request.post(`/api/v1${base}/sources`, { multipart: { files: { name: `doc${n}.md`, mimeType: "text/markdown", buffer: Buffer.from(parts.join("\n\n")) } } });
    expect(r.ok()).toBe(true);
  }
  await expect.poll(async () => { const d = await get(`${base}/sources`); return d.length === 4 && d.every((x: { status: string }) => x.status === "parsed"); }, { timeout: 90_000 }).toBe(true);
  await post(`${base}/snapshots`, { chunk_config: { method: "paragraph", max_chars: 60, overlap_chars: 0 } });
  await expect.poll(async () => (await get(`${base}/snapshots`)).length, { timeout: 30_000 }).toBeGreaterThan(0);
  const spec = (await post(`${base}/recommendations`)).candidates[0].spec;
  const put = await page.request.put(`/api/v1${base}/pipelines/default/draft`, { data: spec });
  expect(put.ok(), await put.text()).toBe(true);
  await post(`${base}/indexes`);
  await expect.poll(async () => (await get(`${base}/indexes`))[0]?.status, { timeout: 60_000 }).toBe("ready");
  const version = (await post(`${base}/pipelines/default/versions`)).id;
  await post(`${base}/pipelines/default/versions/${version}:activate`);
  for (const [name, split, part] of [["탐색 문항", "dev", rows.filter((_, i) => i % 5 === 0)], ["최종 문항", "test", rows.filter((_, i) => i % 5)]] as const) {
    const did = (await post(`${base}/datasets`, { name })).id;
    await post(`${base}/datasets/${did}:commit-questions`, { official_split: split, rows: part.map((r, i) => ({ external_id: `${split}${i}`, ...r })) });
    for (const c of await get(`${base}/datasets/${did}/cases`)) {
      await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
    }
    await post(`${base}/datasets/${did}:freeze`);
  }
  const activeVersion = async () => (await get(`${base}/pipelines/default/versions`)).find((v: { active: boolean }) => v.active).id;

  // 1. 점검하면 시험할 후보와 문항 수가 보이고, 동의해야 시작된다
  await page.goto(`${base}/research`);
  await page.getByRole("radio", { name: "단계별 자동 최적화" }).click();
  await page.getByLabel("검색 결과 수 k").fill("1");
  await page.getByRole("button", { name: "실행 전 점검" }).click();
  await expect(page.getByText("dev 8문항 · 최종 32문항", { exact: false })).toBeVisible();
  const start = page.getByRole("button", { name: "최적화 시작" });
  await expect(start).toBeDisabled();
  await page.getByLabel("이 한도로 실행하고 최종 test 문항을 한 번 쓰는 데 동의해요").check();
  await audit(page, "최적화 시작");
  await start.click();
  await expect(page).toHaveURL(/research\/res_/);

  // 2. 최종 문항에서 확인된 뒤에만 승인을 묻는다. 그 전에는 활성 버전이 그대로다
  await expect(page.getByRole("heading", { name: "추천안 승인" })).toBeVisible({ timeout: 150_000 });
  const run = await get(`${base}/research/${(await get(`${base}/research`))[0].id}`);
  expect(run.review).toMatchObject({ passed: true, cases: 32 });
  expect(run.review.paired.ci95[0]).toBeGreaterThan(0);
  expect(run.usage).toMatchObject({ model_calls: 0, external_calls: 0, cost: 0 });
  expect(await activeVersion()).toBe(version);
  await expect(page.getByText("처음 쓴 32문항에서도 나아진 것을 확인했어요.", { exact: false })).toBeVisible();
  await expect(page.getByRole("region", { name: "독립 최종 평가" }).last()).toContainText(run.review.candidate.metrics.ndcg.value.toFixed(3));
  await audit(page, "최적화 결과");
  await page.screenshot({ path: info.outputPath("optimize.png"), fullPage: true });

  // 3. 결과 파일은 화면과 같은 값이다
  const report = await get(`${base}/research/${run.id}/report`);
  expect(report.review.paired).toEqual(run.review.paired);
  const csv = await (await page.request.get(`/api/v1${base}/research/${run.id}/cases.csv`)).text();
  expect(csv.split("\n").filter((x) => x.startsWith("final,"))).toHaveLength(64);

  // 4. 승인하고 되돌린다
  await page.getByLabel("추천안을 활성 구성으로 적용해요").check();
  await page.getByRole("button", { name: "승인하고 적용" }).click();
  await expect(page.getByText("추천안이 활성 구성이에요.")).toBeVisible();
  expect(await activeVersion()).toBe(run.recommended_version_id);
  await page.getByLabel("연구 전 구성으로 되돌려요").check();
  await page.getByRole("button", { name: "되돌리기" }).click();
  await expect(page.locator(".card .badge", { hasText: "되돌림" }).first()).toBeVisible();
  expect(await activeVersion()).toBe(version);

  // 5. 사람 점수는 자동 지표를 바꾸지 않고 따로 집계된다
  const eid = run.review.candidate.evaluation_id;
  const before = (await get(`${base}/evaluations/${eid}`)).metrics;
  const first = (await get(`${base}/evaluations/${eid}/cases`))[0];
  await page.goto(`${base}/evaluations/${eid}/cases/${first.id}`);
  await page.getByLabel("결과가 맞나요?").selectOption("0.5");
  await page.getByRole("button", { name: "사람 평가 저장" }).click();
  await expect(page.getByText("저장했어요", { exact: true })).toBeVisible();
  const after = await get(`${base}/evaluations/${eid}`);
  expect(after.human).toEqual({ rated: 1, total: 32, mean: 0.5 });
  expect(after.metrics).toEqual(before);
  await page.goto(`${base}/evaluations/${eid}`);
  await expect(page.getByLabel("사람 평가")).toContainText("0.50 · 1 / 32문항");
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.goto(`${base}/research/${run.id}`);
  await expect(page.getByRole("heading", { name: "Independent final evaluation" })).toBeVisible();
  await audit(page, "최적화 영어");
  expect(outside, "외부 요청").toEqual([]);
});
