import { readFile } from "node:fs/promises";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P5-05·P5-06: 기록 찾기 → 비교 → 근거·재현 → 다시 실행 → 보고서 → 블라인드 양식 → 예행 응답. 외부 요청 0회.
const SHOTS = "../docs/screenshots/research-replay";
const Q = [
  ["연차 신청 기한이 2024년과 2025년 사이에 어떻게 바뀌었나요?", ["01_휴가_규정_2024.md", "연차는 사용 3일 전까지 전자결재로 신청한다."], ["02_휴가_규정_2025_개정.md", "연차는 사용 1일 전까지 전자결재로 신청한다."]],
  ["2025년 개정 규정에서 연차는 며칠 전까지 신청하나요?", ["02_휴가_규정_2025_개정.md", "연차는 사용 1일 전까지 전자결재로 신청한다."]],
] as const;

async function audit(page: Page, name: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const res = await new AxeBuilder({ page }).analyze();
    expect(res.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => `${name} ${width}: ${v.id} ${v.nodes[0]?.target}`)).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${name} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true });
  }
}

test("P5-05·06: 연구 기록 되살리기와 사람 검수 준비", async ({ page, browser }) => {
  test.setTimeout(300_000);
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
  const spec = (await post(`${base}/recommendations`)).candidates[0].spec;
  spec.nodes.find((n: { type: string }) => n.type === "retrieve.bm25").params.k = 1;
  const query = spec.nodes.find((n: { type: string }) => n.type === "query.input").id;
  const last = spec.lanes.online.at(-1);
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push([last, "ans"], [query, "ans"]);
  spec.lanes.online.push("ans");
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
  for (const c of await get(`${base}/datasets/${did}/cases`)) await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  await post(`${base}/datasets/${did}:freeze`);
  const study = async (purpose: string, mode: string) => {
    const id = (await post(`${base}/research`, { purpose, dataset_id: did, mode, confirmed: true, limits: { max_rounds: 1, max_evaluations: 6 } })).id;
    await expect.poll(async () => (await get(`${base}/research/${id}`)).status, { timeout: 120_000 }).not.toBe("running");
    return id;
  };
  const older = await study("검색만 살핀 연구", "retrieve");
  const rid = await study("답변까지 살핀 연구", "answer");
  const activeVersion = async () => (await get(`${base}/pipelines/default/versions`)).find((v: { active: boolean }) => v.active).id;
  const before = await activeVersion();

  // 1. 기록 찾기: 질문 글, 상태, 자료 버전으로 찾고 조건은 주소에 남는다
  await page.goto(`${base}/research`);
  const items = page.locator(".replay-list > li");
  await expect(items).toHaveCount(2);
  await page.getByLabel("실패·질문으로 찾기").fill("답변까지");
  await expect(items).toHaveCount(1);
  await expect(page.getByText("2건 중 1건")).toBeVisible();
  await expect(page).toHaveURL(/q=/);
  await page.reload();
  await expect(items).toHaveCount(1);
  await page.getByLabel("상태", { exact: true }).selectOption("running");
  await expect(page.getByText("기록은 지워지지 않았어요", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "조건 지우기" }).click();
  await expect(items).toHaveCount(2);

  // 2. 기록 두 개를 골라 견준다. 평가 방식이 다르면 점수를 바로 견주지 말라고 알린다
  await page.getByRole("checkbox", { name: /^비교에 넣기: 검색만/ }).check();
  await page.getByRole("checkbox", { name: /^비교에 넣기: 답변까지/ }).check();
  const compare = page.getByRole("region", { name: "기록 비교", exact: true });
  await expect(compare.getByText("점수를 바로 견주지 마세요", { exact: false })).toBeVisible();
  await expect(compare.getByRole("row", { name: /^재현 / })).toContainText("가능");
  await audit(page, "history");

  // 3. 키보드로 기록을 연다. 고른 조건은 그대로 따라온다
  const open = page.getByRole("link", { name: /^기록 열기: 답변까지/ });
  await open.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`research/${rid}\\?pick=`));
  const card = page.locator("section.card", { has: page.getByRole("heading", { name: "근거와 재현" }) });
  await expect(card.getByRole("region", { name: "비교군과 분모" })).toContainText("n=");
  await expect(card.getByText(`uv run python -m rag_studio.replay --project ${pid} --run ${rid}`)).toBeVisible();

  // 4. 다시 실행해 결과 해시를 견준다. 활성 구성은 그대로다
  await card.getByRole("button", { name: "다시 실행해 견주기" }).click();
  await expect(card.getByText("결과가 같아요", { exact: false }).first()).toBeVisible({ timeout: 90_000 });
  await expect(card.getByText("실행 중")).toHaveCount(0, { timeout: 90_000 });
  expect(await activeVersion()).toBe(before);

  // 5. 보고서를 두 언어로 내려받는다
  for (const [name, title, missing] of [["한국어 보고서", "# 연구 보고서", "실제 참여자 0명"], ["영어 보고서", "# Study report", "0 real participants"]] as const) {
    const [file] = await Promise.all([page.waitForEvent("download"), card.getByRole("button", { name }).click()]);
    const text = await readFile((await file.path())!, "utf-8");
    expect(text.startsWith(title)).toBe(true);
    expect(text).toContain(missing);
    expect(text).not.toMatch(/undefined|NaN|replay\.[a-z]/);
  }

  // 6. 블라인드 양식: 지금 실제 참여자는 0명이고 점수가 없다
  const human = page.locator("section.card", { has: page.getByRole("heading", { name: "사람 검수", exact: true }) });
  await expect(human.getByText("실제 참여자 0명", { exact: true })).toBeVisible();
  await human.getByLabel("용도").selectOption("rehearsal");
  await human.getByLabel("평가자 수").fill("1");
  await human.getByRole("button", { name: "양식 만들기" }).click();
  const rehearsal = human.getByRole("region", { name: "예행(지어낸 응답)", exact: true });
  await rehearsal.getByText("양식 내려받기").click();
  const [form] = await Promise.all([page.waitForEvent("download"), rehearsal.getByRole("link", { name: "TEST-01 한국어" }).click()]);
  const html = await readFile((await form.path())!, "utf-8");
  for (const hint of ["baseline", "candidate", "추천안", rid, before]) expect(html).not.toContain(hint);

  // 양식은 파일로 열리고, 어디에도 연결하지 않으며, 키보드로 채울 수 있다
  const context = await browser.newContext({ acceptDownloads: true, locale: "ko-KR" });
  const paper = await context.newPage();
  const asked: string[] = [];
  paper.on("request", (r) => { if (!/^(about|blob|data):/.test(r.url())) asked.push(r.url()); });
  await paper.setContent(html);
  const groups = paper.getByRole("group");
  const total = await groups.count();
  for (let i = 0; i < total; i++) {
    await groups.nth(i).getByRole("radio").first().focus();
    await paper.keyboard.press("Space");
  }
  await expect(paper.getByRole("status")).toContainText(`${total} / ${total}`);
  const seen = await new AxeBuilder({ page: paper }).analyze();
  expect(seen.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => v.id)).toEqual([]);
  for (const width of [360, 1440]) {
    await paper.setViewportSize({ width, height: 900 });
    expect(await paper.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await paper.screenshot({ path: `${SHOTS}/form-${width}.png` });
  }
  const [saved] = await Promise.all([paper.waitForEvent("download"), paper.getByRole("button", { name: "응답 파일 저장" }).click()]);
  const answers = await readFile((await saved.path())!);
  await context.close();
  expect(asked).toEqual([]);

  // 7. 예행 응답을 읽어도 실제 참여자는 0명이다
  await human.getByLabel("돌려받은 응답 파일").setInputFiles({ name: "responses-TEST-01.tsv", mimeType: "text/tab-separated-values", buffer: answers });
  await human.getByRole("button", { name: "응답 읽기" }).click();
  await expect(human.getByText("TEST-01의 응답을 읽었어요.")).toBeVisible();
  await expect(rehearsal).toContainText("1 / 1명");
  await expect(human.getByText("실제 참여자 0명", { exact: true })).toBeVisible();
  expect((await get(`${base}/research/${rid}/human-review`)).study.raters).toBe(0);
  await audit(page, "detail");

  // 8. 영어 화면. 검색만 잰 연구는 사람 검수를 열지 않고 이유를 보인다
  await page.evaluate(() => localStorage.setItem("rag-studio.lang", "en"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "Evidence and reproduction" })).toBeVisible();
  await expect(page.getByText("Real participants: 0", { exact: true })).toBeVisible();
  await audit(page, "detail-en");
  await page.goto(`${base}/research/${older}`);
  await expect(page.getByText("This study measured retrieval only.", { exact: false })).toBeVisible();

  // 9. 자료가 삭제된 기록의 모양(문서 삭제 화면이 아직 없어 응답만 바꿔 배치를 본다)
  await page.route(`**/api/v1${base}/research`, async (route) => {
    const res = await route.fetch();
    const got = await res.json();
    got.data[1].sources = { ...got.data[1].sources, deleted: 1, deleted_names: ["01_휴가_규정_2024.md"] };
    got.data[1].blockers = ["SOURCES_DELETED"];
    await route.fulfill({ response: res, json: got });
  });
  await page.goto(`${base}/research`);
  await expect(page.getByText("Cannot be reproduced: Sources used in the evaluation were deleted.")).toBeVisible();
  await audit(page, "history-deleted-en");
  expect(outside).toEqual([]);
});
