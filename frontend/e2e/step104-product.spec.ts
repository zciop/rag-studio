import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P1-03: 모든 화면을 영어로 열어 남은 한국어가 없는지, 접근성·가로 넘침·불러오기 실패가 없는지 실제 백엔드에서 확인한다.
// 자료·질문·이름을 모두 영어로 만들어, 화면에 한글이 보이면 그것은 앱의 문구다.
const DOCS: Record<string, string> = {
  "leave.md": "# Annual leave\nEmployees receive 15 days of paid annual leave each year.\n\n## Requests\nLeave requests are due one day in advance.",
  "travel.md": "# Travel\nThe hotel limit is 90 dollars per night.\n\n## Transport\nTransport is repaid at actual cost.",
};
const ROWS = [
  { external_id: "1", question: "How many days of annual leave do employees receive?", reference_answer: "15 days", gold_quotes: [{ doc: "leave.md", quote: "Employees receive 15 days of paid annual leave each year." }] },
  { external_id: "2", question: "What is the hotel limit per night?", reference_answer: "90 dollars", gold_quotes: [{ doc: "travel.md", quote: "The hotel limit is 90 dollars per night." }] },
  { external_id: "3", question: "zebra submarine mortgage?", reference_answer: "actual cost", gold_quotes: [{ doc: "travel.md", quote: "Transport is repaid at actual cost." }] },
];
const SETTINGS = ["general", "models", "library", "capabilities", "database", "compute", "budget", "pipeline", "storage", "security", "system", "deploy"];

/** 화면에 보이거나 화면 읽기 프로그램이 읽는 한글. 언어 고르기 단추의 표기는 뺀다. */
const hangul = (page: Page) => page.evaluate(() => {
  const has = /[가-힣]/;
  const found: string[] = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const parent = n.parentElement;
    if (parent && !["SCRIPT", "STYLE"].includes(parent.tagName) && has.test(n.textContent ?? "")) found.push((n.textContent ?? "").trim().slice(0, 120));
  }
  document.querySelectorAll("*").forEach((e) => {
    for (const name of ["aria-label", "placeholder", "title", "alt"]) {
      const value = e.getAttribute(name);
      if (value && has.test(value)) found.push(`@${name} ${value.slice(0, 120)}`);
    }
  });
  return found;
});

async function audit(page: Page, label: string, widths: number[]) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false", { timeout: 30_000 });
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    const res = await new AxeBuilder({ page }).analyze();
    expect.soft(res.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => `${v.id} ${v.nodes[0]?.target}`), `${label} ${width} 접근성`).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect.soft(overflow, `${label} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
}

test("P1-03: 모든 화면을 영어로 쓰고, 목표·독립 실행 결과가 보인다", async ({ page }, info) => {
  test.setTimeout(600_000);
  const get = async (path: string) => (await (await page.request.get(`/api/v1${path}`)).json()).data;
  const post = async (path: string, data: unknown = {}) => {
    const r = await page.request.post(`/api/v1${path}`, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return (await r.json()).data;
  };
  const idle = async () => expect.poll(async () => (await get(`${base}/jobs`)).filter((j: { status: string }) => ["queued", "running"].includes(j.status)).length, { timeout: 240_000 }).toBe(0);
  const pid = (await post("/projects", { name: "Handbook check", language: "en" })).id;
  const base = `/projects/${pid}`;

  // 빈 프로젝트도 영어로 다음 할 일을 말한다
  await page.addInitScript(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.goto(base);
  await expect(page.getByRole("heading", { name: "Add sources" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Set a goal" })).toBeVisible();
  expect(await hangul(page)).toEqual([]);

  for (const [name, text] of Object.entries(DOCS)) {
    const r = await page.request.post(`/api/v1${base}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
    expect(r.ok()).toBe(true);
  }
  await idle();
  await post(`${base}/snapshots`);
  await idle();
  const spec = (await post(`${base}/recommendations`)).candidates[0].spec;
  const [question, last] = [spec.nodes.find((n: { type: string }) => n.type === "query.input").id, spec.lanes.online.at(-1)];
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push([question, "ans"], [last, "ans"]);
  spec.lanes.online.push("ans");
  const versions: string[] = [];
  for (const sentences of [2, 1]) {
    spec.nodes.at(-1).params = { max_sentences: sentences };
    const put = await page.request.put(`/api/v1${base}/pipelines/default/draft`, { data: spec });
    expect(put.ok(), await put.text()).toBe(true);
    if (sentences === 2) {
      await post(`${base}/indexes`);
      await idle();
    }
    versions.push((await post(`${base}/pipelines/default/versions`, { note: `up to ${sentences}` })).id);
  }
  await post(`${base}/pipelines/default/versions/${versions[0]}:activate`);
  const draft = (await post(`${base}/datasets`, { name: "Handbook questions" })).id;
  await post(`${base}/datasets/${draft}:commit-questions`, { official_split: "dev", rows: ROWS });
  for (const c of await get(`${base}/datasets/${draft}/cases`)) await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  const did = (await post(`${base}/datasets/${draft}:freeze`)).frozen.id;
  await post(`${base}/contract`, { base_seq: 0, purpose: "Answer handbook questions", users: "New employees", materials: "", snapshot_id: null, criteria: [{ metric: "recall", op: ">=", target: 0.9, note: "" }], evaluation: null });
  const evaluations: string[] = [];
  for (const version of versions) {
    evaluations.push((await post(`${base}/evaluations`, { dataset_id: did, version_id: version, split: "dev", mode: "answer", k: 3 })).evaluation_id);
    await idle();
  }
  // 조건(k)이 다른 평가: 비교 화면의 주의 글도 영어여야 한다
  evaluations.push((await post(`${base}/evaluations`, { dataset_id: did, version_id: versions[0], split: "dev", mode: "answer", k: 1 })).evaluation_id);
  await idle();
  await post(`${base}/experiments`, { name: "Compare", dataset_id: did, split: "dev", k: 3, primary_metric: "recall", version_ids: versions });
  const exported = (await post(`${base}/exports`, { verify: true, data_policy: "include_text", confirm_include_text: true })).export_id;
  await idle();

  // 독립 실행: 새 가상환경에서 명령줄·파이썬·HTTP 결과가 모두 같아야 검증됨이다
  const result = await get(`${base}/exports/${exported}`);
  expect(result.status, JSON.stringify(result.verification)).toBe("verified");
  const contract = result.verification.steps.find((s: { key: string }) => s.key === "contract");
  expect(contract.status).toBe("ok");
  expect(contract.message).toContain("Studio 없이 실행");

  const doc = (await get(`${base}/sources`))[0].id;
  const kase = (await get(`${base}/datasets/${did}/cases`))[0].id;
  const rows = await get(`${base}/evaluations/${evaluations[0]}/cases`);
  const experiment = (await get(`${base}/experiments`))[0].id;
  const project = ["", "/settings", "/contract", "/sources", `/sources/${doc}/review`, "/jobs", "/export", "/builder", `/builder/versions?a=${versions[0]}&b=${versions[1]}`, "/playground", "/datasets", `/datasets/${did}/cases/${kase}`, "/evaluations", `/compare?a=${evaluations[0]}&b=${evaluations[1]}`, `/compare?a=${evaluations[0]}&b=${evaluations[2]}`, `/evaluations/${evaluations[0]}`, `/evaluations/${evaluations[0]}/cases/${rows.at(-1).id}`, "/experiments", `/experiments/${experiment}`, "/optimize", "/feeds", "/research", "/connections"].map((x) => base + x);
  const paths = ["/", "/templates", ...project, ...SETTINGS.map((s) => `/settings/${s}`)];
  const wide = new Set(["/", base, `${base}/export`, `${base}/evaluations/${evaluations[0]}`]);
  for (const [n, path] of paths.entries()) {
    await page.goto(path);
    await expect(page.locator("#main h1, #main h2").first()).toBeVisible();
    await audit(page, path, wide.has(path) ? [1280, 1440, 1920] : [1280]);
    await page.locator("details:not([open]) > summary").evaluateAll((all) => all.forEach((x) => ((x.parentElement as HTMLDetailsElement).open = true)));
    // 시험 도중 다른 시험이 만든 프로젝트·템플릿 이름은 사용자가 쓴 글이므로 목록과 설정 화면에서는 세지 않는다
    const projects = async () => [...await get("/projects?include_archived=true"), ...await get("/trash/projects"), ...await get("/backups")].flatMap((x) => Object.values(x).filter((v) => typeof v === "string"));
    const own = path === "/" || path.startsWith("/settings/") ? await projects() : path === "/templates" ? (await get("/templates")).flatMap((t: { name: string; purpose: string }) => [t.name, t.purpose]) : [];
    const left = (await hangul(page)).filter((x) => !own.some((name: string) => name && x.includes(name)));
    expect.soft(left, `${path} 남은 한국어`).toEqual([]);
    expect.soft(await page.getByText("Part of this page could not be loaded").count(), `${path} 불러오기 실패`).toBe(0);
    if (wide.has(path) || path.endsWith("/playground") || path.endsWith("/sources")) await page.screenshot({ path: info.outputPath(`en-${n}.png`), fullPage: true });
  }

  // 목표 카드는 잰 적 없는 기준을 통과로 보이지 않고, 언어를 바꾸면 새로 고치지 않아도 바뀐다
  await page.goto(base);
  await expect(page.getByText("Answer handbook questions")).toBeVisible();
  await expect(page.getByText("Not measured 1/1")).toBeVisible();
  await page.getByRole("radio", { name: "KO" }).click();
  await expect(page.getByRole("heading", { name: "품질 확인" })).toBeVisible();
  await expect(page.getByText("미측정 1/1")).toBeVisible();
  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByRole("heading", { name: "Quality" })).toBeVisible();

  // 오류도 영어로 말하고, 일부만 실패하면 빈 화면처럼 보이지 않는다
  await page.route(`**/api/v1${base}/pipelines/default/versions`, (route) => route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ error: { code: "NOT_FOUND", message: "찾을 수 없어요", retryable: false, request_id: "e2e" } }) }));
  await page.goto(`${base}/export`);
  const problem = page.getByRole("alert").filter({ hasText: "Part of this page could not be loaded" });
  await expect(problem).toContainText("The item could not be found.");
  await page.unroute(`**/api/v1${base}/pipelines/default/versions`);
  await problem.getByRole("button", { name: "Load again" }).click();
  await expect(problem).toHaveCount(0);
});
