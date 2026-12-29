import AxeBuilder from "@axe-core/playwright";
import { mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// P4-01~03: 자료를 올린 뒤 설정 없이 분석 → 자동 구성 → 질문 → 평가 문항까지. 모두 이 컴퓨터에서 실행하고 외부 호출은 없다.
const SHOTS = "../docs/screenshots/auto-design";
type Data = Record<string, unknown>;

async function fits(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  // 폭이 바뀔 때 옆 메뉴가 미끄러지는 중간 모습이 찍히지 않게 한다
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    // 넘치면 어느 요소가 밀어냈는지 이름으로 알린다
    await expect.poll(() => page.evaluate(() => { const w = document.documentElement.clientWidth; return document.documentElement.scrollWidth <= w ? [] : [...document.querySelectorAll("main *")].filter((e) => e.getBoundingClientRect().right > w + 1 && !e.closest(".table-scroll")).slice(0, 5).map((e) => `${e.tagName}.${e.className}`).concat("overflow"); }), { message: `${name} 폭 ${width}`, timeout: 5000 }).toEqual([]);
    await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: true, animations: "disabled" });
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}
const md = (name: string, text: string) => ({ name, mimeType: "text/markdown", buffer: Buffer.from(text) });
const TOPICS = [["캠핑", "정원", "12명"], ["도서관", "대출 기간", "14일"], ["주차장", "월 요금", "70000원"], ["수영장", "강습 인원", "20명"], ["사물함", "보관 기간", "45일"], ["헬스장", "이용 시간", "90분"], ["회의실", "예약 시간", "3시간"], ["식당", "좌석 수", "80개"], ["셔틀", "배차 간격", "25분"], ["기숙사", "퇴실 시각", "11시"]];

test.describe.configure({ mode: "serial" });
let pid = "";

test("이름을 정하지 않아도 만들고, 두 번 눌러도 프로젝트는 하나다", async ({ page }) => {
  const count = async () => ((await (await page.request.get("/api/v1/projects")).json()) as { data: Data[] }).data.length;
  const before = await count();
  await page.goto("/");
  await page.getByRole("button", { name: /자료로 시작하기|새 프로젝트/ }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("이름")).toHaveValue(/새 RAG \d+/);
  await dialog.getByRole("button", { name: "다음: 자료 추가" }).dblclick();
  await dialog.getByRole("button", { name: "자료 추가하기" }).click();
  await expect(page).toHaveURL(/\/sources$/);
  pid = page.url().match(/projects\/([^/]+)/)![1]!;
  expect(await count()).toBe(before + 1);
});

test("올린 파일을 빠짐없이 세고, 목적만 고르면 첫 구성으로 답한다", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto(`/projects/${pid}/sources`);
  const files = TOPICS.map(([a, b, v]) => md(`${a} 안내.md`, `# ${a} 안내\n${a} ${b}은 ${v}입니다.\n${a} 담당자는 매주 현장을 점검합니다.\n`));
  await page.getByLabel("자료 파일 선택").setInputFiles([...files, md("캠핑 사본.md", files[0]!.buffer.toString()), { name: "깨진.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4 broken") }]);
  await expect(page.getByText(/올린 파일 12개 = 읽음 10 \+ 제외 2$/)).toBeVisible({ timeout: 60_000 });
  await page.getByText("제외된 파일 2개와 이유").click();
  await fits(page, "analysis");
  await page.getByRole("link", { name: "목적 선택" }).click();
  await expect(page.getByText(/아직 잰 적이 없어요/)).toBeVisible();
  await fits(page, "setup");
  await page.getByRole("button", { name: "로컬에서 시작" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "진행 상황" })).toBeVisible();
  await page.reload(); // 새로 열어도 같은 작업을 이어 본다
  await expect(page.getByText(/첫 구성을 만들었어요/)).toBeVisible({ timeout: 120_000 });
  const jobs = ((await (await page.request.get(`/api/v1/projects/${pid}/jobs`)).json()) as { data: Data[] }).data;
  expect(jobs.filter((j) => j.kind === "auto.design")).toHaveLength(1);
  await page.getByText("비교한 후보와 비교하지 못한 항목").click();
  await fits(page, "result");
  await page.getByRole("link", { name: "진행 내역 보기" }).click();
  await expect(page.getByRole("link", { name: "자동 구성 결과 보기" })).toBeVisible();
  const asked = await page.request.post(`/api/v1/projects/${pid}/query`, { data: { question: "캠핑 정원은 얼마인가요?" } });
  expect(((await asked.json()) as { data: { run: { answer: string } } }).data.run.answer).toContain("12명");
});

test("평가 문항은 초안으로 만들고, 검수 전에는 점수를 확정하지 않는다", async ({ page }) => {
  test.setTimeout(120_000);
  await page.goto(`/projects/${pid}/datasets`);
  await page.getByRole("button", { name: "자료로 평가 문항 만들기" }).click();
  await expect(page.getByText("아직 참고용이에요")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/검수한 문항이 없어요/)).toBeVisible();
  await expect(page.getByLabel("검수 진행")).toContainText(/\d+ 질문 · 0 검수 완료 · \d+ 남음/);
  await fits(page, "questions");
  // 몇 문항만 검수해 잰 점수에는 결과 화면에서도 참고용이라고 붙는다
  const base = `/api/v1/projects/${pid}`;
  const get = async (path: string) => ((await (await page.request.get(base + path)).json()) as { data: Data[] }).data;
  const did = String((await get("/datasets")).find((d) => Number(d.case_count) > 0)!.id);
  for (const c of (await get(`/datasets/${did}/cases`)).slice(0, 3)) expect((await page.request.patch(`${base}/cases/${String(c.id)}`, { data: { review_status: "reviewed" } })).ok()).toBe(true);
  const made = await page.request.post(`${base}/evaluations`, { data: { dataset_id: did, mode: "answer", k: 5 } });
  expect(made.ok(), await made.text()).toBe(true);
  await page.goto(`/projects/${pid}/evaluations/${((await made.json()) as { data: { evaluation_id: string } }).data.evaluation_id}`);
  await expect(page.getByText("참고용 점수")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/사람이 검수한 문항 3개로 쟀어요/)).toBeVisible();
  await fits(page, "score-status");
});

test("PDF는 읽기 방법끼리 비교해 제안만 하고, 자료는 다시 읽지 않는다", async ({ page }) => {
  test.setTimeout(180_000);
  const made = await page.request.post("/api/v1/projects", { data: { name: "읽기 비교 E2E" } });
  const base = `/api/v1/projects/${((await made.json()) as { data: { id: string } }).data.id}`;
  const read = async () => ((await (await page.request.get(`${base}/sources`)).json()) as { data: { status: string; current_revision: { id: string } }[] }).data;
  for (const kind of ["ruled", "borderless", "continued", "columns", "text"]) {
    const buffer = readFileSync(path.resolve(process.cwd(), `../.e2e-data/regions/${kind}.pdf`));
    expect((await page.request.post(`${base}/sources`, { multipart: { files: { name: `${kind}.pdf`, mimeType: "application/pdf", buffer } } })).ok()).toBe(true);
  }
  await expect.poll(async () => (await read()).every((d) => d.status === "parsed"), { timeout: 90_000 }).toBe(true);
  const before = (await read()).map((d) => d.current_revision.id).sort();
  await page.goto(`${base.replace("/api/v1", "")}/auto`);
  await page.getByRole("button", { name: "로컬에서 시작" }).click();
  await expect(page.getByText(/첫 구성을 만들었어요/)).toBeVisible({ timeout: 120_000 });
  await page.getByText("비교한 후보와 비교하지 못한 항목").click();
  const part = page.getByRole("region", { name: "읽기 방법 비교" });
  for (const name of ["기본 읽기", "표·좌표 보존 읽기", "표·단 복구 읽기"]) await expect(part.getByRole("cell", { name, exact: true })).toBeVisible();
  await expect(part.getByText(/OCR과 외부 판독은 비교하지 않았어요/)).toBeVisible();
  expect((await read()).map((d) => d.current_revision.id).sort()).toEqual(before);
  await fits(page, "readers");
});

test("영어 화면에도 한국어 안내가 남지 않는다", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("rag-studio.lang", "en"));
  await page.goto(`/projects/${pid}/auto`);
  await page.evaluate(() => document.documentElement.lang);
  await expect(page.getByRole("heading", { name: "Automatic setup" })).toBeVisible();
  const main = (await page.locator("main").innerText()).split("\n").filter((x) => /[가-힣]/.test(x));
  expect(main).toEqual([]);
  await page.goto(`/projects/${pid}/sources`);
  await expect(page.getByRole("heading", { name: "File analysis" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Choose a goal" })).toBeVisible();
  await fits(page, "analysis-en");
});
