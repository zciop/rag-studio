import AxeBuilder from "@axe-core/playwright";
import { mkdirSync, readFileSync } from "node:fs";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

// P4-04~06: 목적 대화 → 자동 구성 → 작업 도구 네 가지 → 후보 적용·거절·기록. 모두 이 컴퓨터에서 실행하고 외부 호출은 없다.
const SHOTS = "../docs/screenshots/workspace";
type Data = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

async function fits(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => { const w = document.documentElement.clientWidth; return document.documentElement.scrollWidth <= w ? [] : [...document.querySelectorAll("main *")].filter((e) => e.getBoundingClientRect().right > w + 1 && !e.closest(".table-scroll")).slice(0, 3).map((e) => `${e.tagName}.${e.className}`); })).toEqual([]);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true, animations: "disabled" });
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}
async function call(request: APIRequestContext, method: "get" | "post" | "put" | "patch", path: string, data?: unknown): Promise<any> { // eslint-disable-line @typescript-eslint/no-explicit-any
  const r = await request[method](`/api/v1${path}`, data === undefined ? {} : { data });
  expect(r.ok(), `${path} ${await r.text()}`).toBe(true);
  return ((await r.json()) as { data: unknown }).data;
}
const settled = (request: APIRequestContext, pid: string) => expect.poll(async () => ((await call(request, "get", `/projects/${pid}/jobs`)) as Data[]).filter((j) => ["queued", "running"].includes(String(j.status))).length, { timeout: 120_000 }).toBe(0);

const FILES: Record<string, string> = {
  "캠핑 안내.md": "# 캠핑 안내\n캠핑 정원은 12명입니다.\n환불 기간은 14일입니다.\n",
  "도서관 안내.md": "# 도서관 안내\n도서관 대출 기간은 14일입니다.\n환불 기간은 7일입니다.\n",
  "주차장 안내.md": "# 주차장 안내\n주차장 월 요금은 70000원입니다.\n",
  "수영장 안내.md": "# 수영장 안내\n수영장 강습 인원은 20명입니다.\n",
  "사물함 안내.md": "# 사물함 안내\n사물함 보관 기간은 45일입니다.\n",
  "인터뷰.md": "# 인터뷰\n사용자는 예약 버튼을 찾기 어렵다고 말했습니다.\n예약 버튼은 첫 화면에 있어야 합니다.\n알림이 늦게 와서 불편합니다.\n",
};

// 문장에 없는 낱말이 섞인 질문. 현재 구성은 맞히고, 모든 낱말을 요구하는 후보는 보류한다.
const QUESTIONS = [
  ["캠핑에 참여할 수 있는 정원은 모두 몇 명인가요?", "캠핑 안내.md", "캠핑 정원은 12명입니다.", "12명"],
  ["도서관에서 책을 빌리면 대출 기간은 며칠인가요?", "도서관 안내.md", "도서관 대출 기간은 14일입니다.", "14일"],
  ["주차장을 한 달 쓰려면 월 요금은 얼마를 내야 하나요?", "주차장 안내.md", "주차장 월 요금은 70000원입니다.", "70000원"],
  ["수영장 강습은 한 번에 몇 명까지 받나요? 강습 인원이 궁금해요.", "수영장 안내.md", "수영장 강습 인원은 20명입니다.", "20명"],
  ["사물함에 물건을 맡기면 보관 기간은 며칠인가요?", "사물함 안내.md", "사물함 보관 기간은 45일입니다.", "45일"],
] as const;

test.describe.configure({ mode: "serial" });
let pid = "";

test.beforeAll(async ({ request }) => {
  pid = String((await call(request, "post", "/projects", { name: "공부방" })).id);
  const form = new FormData();
  for (const [name, text] of Object.entries(FILES)) form.append("files", new Blob([text], { type: "text/markdown" }), name);
  expect((await request.post(`/api/v1/projects/${pid}/sources`, { multipart: form })).ok()).toBe(true);
  await settled(request, pid);
});

test("목적을 묻고, 새로고침·멈춤·재개 뒤에도 이어지며, 모르는 것은 모름으로 둔다", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto(`/projects/${pid}`);
  await page.getByRole("main").getByRole("link", { name: "목적 정하기" }).click();
  await page.getByRole("button", { name: "이 프로젝트를 고칠게요" }).click();
  await page.getByRole("textbox", { name: "하려는 일" }).fill("학생인데 시험 공부용 문제를 풀고 싶고, 결과를 메일로 보내 주세요");
  await page.getByRole("button", { name: "다음" }).click();
  await expect(page.getByText(/이쪽 같아요: 학생/)).toBeVisible();
  await expect(page.getByText(/메일이나 메시지를 대신 보내지 않아요/)).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "어떤 일을 하시나요?" })).toBeVisible();
  await fits(page, "purpose");
  await page.getByRole("button", { name: "대화 멈추기" }).click();
  await page.reload();
  await page.getByRole("button", { name: "이어서 하기" }).click();
  await page.getByRole("button", { name: "학생", exact: true }).click();
  await page.getByLabel("문제 풀며 복습하기").check();
  await page.getByRole("button", { name: "다음" }).click();
  await page.getByRole("button", { name: "모르겠어요 · 건너뛰기" }).click();
  await page.getByRole("button", { name: "보내지 않을게요" }).click();
  await page.getByRole("button", { name: "무료로만 쓸게요" }).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "쉽게" }).click();
  await expect(page.getByText(/모르는 채로 두는 것: 개인정보/)).toBeVisible();
  await fits(page, "purpose-confirm");
  await page.getByRole("button", { name: "이 답으로 자동 구성 시작" }).dblclick();
  await expect(page.getByText(/자동 구성을 시작했어요/)).toBeVisible();
  await settled(page.request, pid);
  expect(((await call(page.request, "get", `/projects/${pid}/jobs`)) as Data[]).filter((j) => j.kind === "auto.design")).toHaveLength(1);
});

test("학생: 문제를 풀고, 틀린 문제를 근거와 함께 다시 푼다", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto(`/projects/${pid}/tools`);
  await expect(page.locator("main .card__title").first()).toHaveText("복습 문제 풀기"); // 답한 목적에 맞는 도구가 먼저다
  await fits(page, "tools");
  await page.getByLabel("문제 수").fill("3");
  await page.getByRole("button", { name: "복습 문제 풀기 시작" }).click();
  await page.getByLabel("1번 답").fill("999명");
  await expect(page.getByText("정답:")).toHaveCount(0);
  await page.getByRole("button", { name: "채점하기" }).first().click();
  await expect(page.getByText("틀림", { exact: true })).toBeVisible();
  const answer = await page.locator("main [role=status] strong").first().innerText();
  await expect(page.locator(".quote-card__text").first()).toContainText(answer);
  await page.reload();
  await page.getByRole("button", { name: "틀린 문제만 다시 풀기" }).click();
  await fits(page, "practice");
  await page.getByLabel("1번 답").fill(answer);
  await page.keyboard.press("Enter");
  await expect(page.getByText("틀린 문제를 모두 다시 풀었어요.")).toBeVisible();
  const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "문제지 내려받기" }).click()]);
  expect(readFileSync(await file.path(), "utf-8")).not.toContain(answer);
});

test("연구자·기획자: 주장마다 근거와 상충을 보고, 추론은 사실과 나눈다", async ({ page }) => {
  await page.goto(`/projects/${pid}/tools`);
  await page.getByLabel(/확인할 주장/).fill("환불 기간은 14일입니다.\n캠핑 정원은 12명이다\n직원은 500명입니다.");
  await page.getByRole("button", { name: "주장별 근거 찾기 시작" }).click();
  await expect(page.getByText("환불 기간은 7일입니다.")).toBeVisible();
  await expect(page.getByText("자료끼리 다름").first()).toBeVisible();
  await expect(page.getByText("자료에서 근거를 찾지 못했어요.")).toBeVisible();
  await fits(page, "claims");
  await page.goto(`/projects/${pid}/tools`);
  await page.getByRole("button", { name: "문제와 요구사항 정리하기 시작" }).click();
  await expect(page.getByRole("heading", { name: "확인하지 않은 추론" })).toBeVisible();
  await expect(page.getByText("이 문제와 이어지는 요구사항이 자료에 없어요.")).toBeVisible();
  await fits(page, "needs");
});

test("개발자: 평가를 재현하고, 나빠진 후보는 막히고, 거절과 기록이 남는다", async ({ page }) => {
  test.setTimeout(240_000);
  const api = page.request;
  const base = `/projects/${pid}`;
  // 자동 문항은 무작위 문서 ID로 나뉘어, 드물게 채점할 수 없는 문항만 dev에 남는다. 비교할 답이 늘 있도록 문항과 split을 고정한다.
  const did = String((await call(api, "post", `${base}/datasets`, { name: "안내 문항" })).id);
  await call(api, "post", `${base}/datasets/${did}:commit-questions`, { official_split: "dev", rows: QUESTIONS.map(([question, doc, quote, answer], i) => ({ external_id: `q${i}`, question, reference_answer: answer, gold_quotes: [{ doc, quote }] })) });
  for (const c of (await call(api, "get", `${base}/datasets/${did}/cases`)) as Data[]) await call(api, "patch", `${base}/cases/${c.id}`, { review_status: "reviewed" });
  const frozen = String((await call(api, "post", `${base}/datasets/${did}:freeze`)).frozen.id);
  await page.goto(`${base}/tools`);
  await page.getByRole("button", { name: "구성 점검하기 시작" }).click();
  await expect(page.getByRole("heading", { name: "같은 조건으로 다시 재니 결과가 같았어요" })).toBeVisible({ timeout: 90_000 });
  await fits(page, "pipeline");
  const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "설정 내려받기" }).click()]);
  const config = JSON.parse(readFileSync(await file.path(), "utf-8")) as Data;
  const versions = (await call(api, "get", `${base}/pipelines/default/versions`)) as Data[];
  expect(config.config_hash).toBe(versions.find((v) => v.active)!.config_hash);

  // 질문의 모든 낱말이 문장에 있어야 답하게 해 대부분 보류하는 후보를 만든다. 답을 잃으므로 적용되면 안 된다.
  const spec = structuredClone(config.spec) as Data;
  const node = (spec.nodes as Data[]).find((n) => String(n.type).startsWith("answer."))!;
  node.params.min_overlap = 1;
  await call(api, "put", `${base}/pipelines/default/draft`, spec);
  const worse = await call(api, "post", `${base}/pipelines/default/versions`, { note: "모두 보류" });
  const xid = String((await call(api, "post", `${base}/experiments`, { name: "문턱 비교", dataset_id: frozen, split: "dev", mode: "answer" })).id);
  for (const id of [versions.find((v) => v.active)!.id, worse.id]) await call(api, "post", `${base}/experiments/${xid}/candidates`, { version_id: id });
  await settled(api, pid);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${base}/experiments/${xid}`);
  const row = page.locator("main table").first().locator("tbody tr").nth(1);
  await expect(row.getByText("적용 차단")).toBeVisible();
  await expect(row.getByRole("button", { name: "적용…" })).toBeDisabled();
  await expect(page.getByText(/min_overlap/)).toBeVisible();
  await fits(page, "experiment");
  await row.getByRole("button", { name: "거절…" }).click();
  await page.getByLabel("거절한 이유 (선택)").fill("답을 모두 잃음");
  await page.getByRole("dialog").getByRole("button", { name: "거절" }).click();
  await expect(row.getByText("거절한 후보")).toBeVisible();

  // 다른 화면으로 돌아가도 같은 관문에 막힌다
  await page.goto(`${base}/builder/versions?a=${worse.id}`);
  await page.getByRole("button", { name: /되돌리기/ }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: /되돌리기|만들기|적용/ }).last().click();
  await expect(page.getByText(/거절한 후보예요/)).toBeVisible();
  await expect(page.getByRole("cell", { name: "차단", exact: true })).toBeVisible();
  await expect(page.getByText(/답을 모두 잃음/)).toBeVisible();
  await fits(page, "adoption-log");
  const after = (await call(api, "get", `${base}/pipelines/default/versions`)) as Data[];
  expect(after.find((v) => v.active)!.id).toBe(versions.find((v) => v.active)!.id);
});

test("영어 화면에도 한국어 안내가 남지 않는다", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("rag-studio.lang", "en"));
  for (const [path, title] of [["purpose", "Set your goal"], ["tools", "Work tools"]] as const) {
    await page.goto(`/projects/${pid}/${path}`);
    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
    await expect(page.locator("main .card").nth(1)).toBeVisible();
    const left = (await page.locator("main").innerText()).split("\n").filter((x) => /[가-힣]/.test(x) && !x.includes("학생인데"));
    expect(left).toEqual([]);
    await fits(page, `${path}-en`);
  }
});
