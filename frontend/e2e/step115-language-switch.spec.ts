import AxeBuilder from "@axe-core/playwright";
import { mkdirSync, readFileSync } from "node:fs";
import { expect, test, type APIRequestContext, type Page, type Request } from "@playwright/test";

// P4-07: 한국어·영어 전환이 화면만 바꾸고 프로젝트·입력·실행 ID·작업을 건드리지 않는지, 모든 경로를 두 언어로 확인한다.
// 실제 백엔드로 돌고 외부 호출은 없다. 답변은 문서에서 그대로 뽑는 로컬 방식이다.
const SHOTS = "../docs/screenshots/language-switch";
const WIDTHS = [360, 768, 1440] as const;
type Row = Record<string, unknown>;

const DOCS: Record<string, string> = {
  "휴가 규정.md": "# 휴가 규정\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 사용 3일 전까지 신청한다.\n",
  "출장 규정.md": "# 출장 규정\n국내 출장 일비는 하루 30000원이다.\n\n## 정산\n출장비는 복귀 후 7일 안에 정산한다.\n",
};
const ROWS = [
  { external_id: "a", question: "연차는 며칠 전까지 신청하나요?", gold_quotes: [{ doc: "휴가 규정.md", quote: "연차는 사용 3일 전까지 신청한다." }] },
  { external_id: "b", question: "국내 출장 일비는 얼마인가요?", gold_quotes: [{ doc: "출장 규정.md", quote: "국내 출장 일비는 하루 30000원이다." }] },
];

let pid = "";
const ids: Record<string, string> = {};

const client = (request: APIRequestContext) => {
  const base = `/api/v1/projects/${pid}`;
  const get = async (path: string) => ((await (await request.get(base + path)).json()) as { data: Row[] }).data;
  const post = async (path: string, data: unknown = {}) => {
    const r = await request.post(base + path, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return ((await r.json()) as { data: Row }).data;
  };
  const idle = async () => expect.poll(async () => (await get("/jobs")).filter((j) => ["queued", "running"].includes(String(j.status))).length, { timeout: 120_000 }).toBe(0);
  return { base, get, post, idle };
};

const radio = (page: Page, name: "KO" | "EN") => page.getByRole("radio", { name, exact: true });

async function settled(page: Page) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  await expect(page.locator("main .spinner")).toHaveCount(0);
}

/** 화면에 나온 글과 접근성 이름·툴팁. 걸린 시간처럼 매번 달라지는 숫자는 뺀다. */
const words = (page: Page) => page.evaluate(() => {
  const main = document.querySelector("#app-sidebar")!.parentElement!;
  const names = [...main.querySelectorAll("[aria-label],[title],[placeholder]")].flatMap((e) => ["aria-label", "title", "placeholder"].map((a) => e.getAttribute(a) ?? ""));
  return [...main.innerText.split("\n"), ...names].map((x) => x.replace(/[\d.,:]+/g, "#").trim()).filter(Boolean);
});

/** 가로로 밀려난 요소와, 글이 잘렸는데 전체 글을 볼 방법이 없는 조작 요소. */
const broken = (page: Page) => page.evaluate(() => {
  const w = document.documentElement.clientWidth;
  const name = (e: Element) => `${e.tagName}.${String(e.className)}: ${(e.textContent ?? "").trim().slice(0, 40)}`;
  const wide = document.documentElement.scrollWidth <= w ? [] : ["문서 가로 넘침", ...[...document.querySelectorAll("main *, .topbar *")].filter((e) => e.getBoundingClientRect().right > w + 1 && !e.closest(".table-scroll")).slice(0, 4).map(name)];
  const cut = [...document.querySelectorAll<HTMLElement>("main button, main .btn, main .badge, main h1, main h2, main label, main [role=radio], main [role=tab]")]
    .filter((e) => e.offsetWidth > 2 && getComputedStyle(e).overflowX !== "visible" && e.scrollWidth > e.clientWidth + 1 && !e.title && !e.closest("[title]"))
    .slice(0, 4).map((e) => `잘림 ${name(e)}`);
  return [...wide, ...cut];
});

// 자료·평가·비교 실험이 있는 프로젝트. 실패한 시험 뒤에 작업자가 새로 떠도 다시 만들어지게 beforeAll에 둔다
test.beforeAll(async ({ request }) => {
  test.setTimeout(240_000);
  const made = await request.post("/api/v1/projects", { data: { name: "언어 전환 확인" } });
  pid = ((await made.json()) as { data: { id: string } }).data.id;
  const { base, get, post, idle } = client(request);
  for (const [name, text] of Object.entries(DOCS)) {
    const r = await request.post(`${base}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
    expect(r.ok()).toBe(true);
  }
  await idle();
  await post("/snapshots");
  await idle();
  const spec = ((await post("/recommendations")).candidates as { spec: { nodes: { id: string; type: string; params: Row }[]; edges: string[][]; lanes: { online: string[] } } }[])[0]!.spec;
  const [query, last] = [spec.nodes.find((n) => n.type === "query.input")!.id, spec.lanes.online.at(-1)!];
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push([query, "ans"], [last, "ans"]);
  spec.lanes.online.push("ans");
  const versions: string[] = [];
  for (const sentences of [2, 1]) {
    spec.nodes.at(-1)!.params = { max_sentences: sentences };
    expect((await request.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
    if (sentences === 2) { await post("/indexes"); await idle(); }
    versions.push(String((await post("/pipelines/default/versions")).id));
  }
  await post(`/pipelines/default/versions/${versions[0]}:activate`);
  const draft = String((await post("/datasets", { name: "규정 문항" })).id);
  await post(`/datasets/${draft}:commit-questions`, { official_split: "dev", rows: ROWS });
  for (const c of await get(`/datasets/${draft}/cases`)) await request.patch(`${base}/cases/${String(c.id)}`, { data: { review_status: "reviewed" } });
  ids.did = String(((await post(`/datasets/${draft}:freeze`)).frozen as Row).id);
  ids.eid = String((await post("/evaluations", { dataset_id: ids.did, version_id: versions[0], split: "dev", mode: "answer", k: 3 })).evaluation_id);
  await idle();
  await post("/experiments", { name: "문장 수 비교", dataset_id: ids.did, split: "dev", k: 3, primary_metric: "recall", version_ids: versions });
  await idle();
  ids.xid = String((await get("/experiments"))[0]!.id);
  ids.doc = String((await get("/sources"))[0]!.id);
  ids.cid = String((await get(`/datasets/${ids.did}/cases`))[0]!.id);
  ids.crid = String((await get(`/evaluations/${ids.eid}/cases`))[0]!.id);
  await post("/research:diagnose", { evaluation_id: ids.eid });
  await idle();
  ids.rid = String((await get("/research"))[0]!.id);
  ids.section = "general";
});

test("모든 경로: 전환 즉시 새로 연 영어 화면과 같아지고, 두 언어 모두 세 폭에서 넘치거나 잘리지 않는다", async ({ page }) => {
  test.setTimeout(900_000);
  // 경로 목록은 App.tsx에서 읽는다. 새 화면이 생기면 저절로 검사 대상이 된다.
  const all = [...readFileSync("src/App.tsx", "utf8").matchAll(/path: "([^"]+)"/g)].map((m) => m[1]!);
  expect(all.length).toBeGreaterThan(25);
  ids.pid = pid;
  const known = all.filter((p) => [...p.matchAll(/:(\w+)/g)].every((m) => ids[m[1]!]));
  // 보여 줄 실행이 없는 상세 화면은 건너뛴 사실을 결과에 남긴다
  for (const p of all.filter((x) => !known.includes(x))) test.info().annotations.push({ type: "검사 못 함", description: p });
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const route of known) {
    const path = route === "*" ? "/no-such-page" : route.replace(/:(\w+)/g, (_, k: string) => ids[k]!);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(path);
    await settled(page);
    if (await radio(page, "EN").getAttribute("aria-checked") === "true") { await radio(page, "KO").click(); }
    const before = page.url();
    const writes: string[] = [];
    const watch = (r: Request) => { if (r.method() !== "GET") writes.push(`${r.method()} ${r.url()}`); };
    page.on("request", watch);
    await radio(page, "EN").click();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    const live = await words(page);
    page.off("request", watch);
    expect.soft(writes, `${route} 전환 때문에 나간 쓰기 요청`).toEqual([]);
    expect.soft(page.url(), `${route} 주소`).toBe(before);
    for (const lang of ["en", "ko"] as const) {
      await page.evaluate((l) => localStorage.setItem("rag-studio.lang", l), lang);
      await page.goto(path);
      await settled(page);
      if (lang === "en") {
        const fresh = new Set(await words(page));
        expect.soft(live.filter((x) => /[가-힣]/.test(x) && !fresh.has(x)), `${route} 전환 뒤 한국어로 남은 글`).toEqual([]);
      }
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 900 });
        await expect.soft.poll(() => broken(page), { message: `${route} ${lang} ${width}px`, timeout: 3000 }).toEqual([]);
      }
      await page.setViewportSize({ width: 360, height: 900 });
      const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
      expect.soft(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`), `${route} ${lang} 접근성`).toEqual([]);
    }
  }
});

test("답변을 기다리는 중에 전환해도 질문·실행 ID가 그대로이고 모델을 다시 부르지 않는다", async ({ page }) => {
  const { get } = client(page.request);
  const runs = async () => (await get("/runs")).length;
  const before = await runs();
  let calls = 0;
  let release = () => {};
  const held = new Promise<void>((done) => { release = done; });
  // 응답을 바꾸지 않고, 진짜 서버 응답이 화면에 닿는 시점만 늦춘다
  await page.route("**/query", async (route) => { calls += 1; const r = await route.fetch(); await held; await route.fulfill({ response: r }); });
  await page.goto(`/projects/${pid}/playground`);
  await page.getByLabel("질문", { exact: true }).fill("연차는 며칠 전까지 신청하나요?");
  await page.getByRole("button", { name: "실행", exact: true }).click();
  await expect.poll(() => calls).toBe(1);
  await radio(page, "EN").click();
  await expect(page.getByLabel("Question", { exact: true })).toHaveValue("연차는 며칠 전까지 신청하나요?");
  await radio(page, "KO").click();
  await radio(page, "EN").click();
  release();
  await expect(page.getByRole("heading", { name: "Answer", exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(page).toHaveURL(/run=/);
  const url = page.url();
  // 답과 인용은 원문 그대로다. 화면 언어가 답변 언어를 바꾸지 않는다
  await expect(page.locator("main")).toContainText("연차는 사용 3일 전까지 신청한다.");
  await radio(page, "KO").click();
  await expect(page.getByRole("heading", { name: "답", exact: true })).toBeVisible();
  await expect(page.locator("main")).toContainText("연차는 사용 3일 전까지 신청한다.");
  expect(page.url()).toBe(url);
  expect(calls).toBe(1);
  expect(await runs()).toBe(before + 1);
});

test("작업이 도는 중에 전환해도 작업 하나가 같은 ID로 끝난다", async ({ page }) => {
  test.setTimeout(120_000);
  const { base, get, post, idle } = client(page.request);
  const jobs = async () => (await get("/jobs")).map((j) => String(j.id)).sort();
  const old = await jobs();
  // 화면이 '실행 중'을 확실히 보도록 작업 상태 응답만 붙잡는다. 작업 자체는 서버가 실제로 돌린다
  let hold = true;
  await page.route(`**${base}/jobs*`, async (route) => {
    const r = await route.fetch();
    const body = (await r.json()) as { data: Row[] };
    if (hold) body.data = body.data.map((j) => (old.includes(String(j.id)) ? j : { ...j, status: "running" }));
    await route.fulfill({ response: r, json: body });
  });
  await post("/evaluations", { dataset_id: ids.did, split: "dev", mode: "answer", k: 2 });
  const started = await jobs();
  expect(started).toHaveLength(old.length + 1);
  await page.goto(`/projects/${pid}/jobs`);
  await expect(page.getByText("실행 중").first()).toBeVisible();
  await radio(page, "EN").click();
  await expect(page.getByText(/^Running$/i).first()).toBeVisible();
  hold = false;
  await idle();
  await expect(page.getByText(/^Running$/i)).toHaveCount(0, { timeout: 20_000 });
  expect(await jobs()).toEqual(started);
});

test("쓰던 입력·펼침·초점·스크롤이 전환 뒤에도 그대로다", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 500 });
  await page.goto(`/projects/${pid}/connections`);
  await settled(page);
  const boxes = page.locator("main input:not([type=file]):not([type=checkbox]):not([type=radio]):not([disabled]), main textarea:not([disabled])");
  const count = await boxes.count();
  expect(count).toBeGreaterThan(1);
  const typed: string[] = [];
  for (let i = 0; i < count; i += 1) {
    const box = boxes.nth(i);
    if (!(await box.isVisible())) { typed.push(await box.inputValue()); continue; }
    if ((await box.getAttribute("type")) !== "number") await box.fill(`쓰던 값 ${i}`);
    typed.push(await box.inputValue());
  }
  await page.evaluate(() => document.querySelectorAll("main details").forEach((d) => { (d as HTMLDetailsElement).open = true; }));
  // 언어 버튼은 메뉴 위쪽에 있다. 버튼이 보이는 만큼만 내린 뒤 누른다
  await page.evaluate(() => window.scrollTo(0, 40));
  const open = await page.locator("main details[open]").count();
  await radio(page, "EN").click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  expect(await page.evaluate(() => window.scrollY)).toBe(40);
  await radio(page, "KO").click();
  await radio(page, "KO").focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(radio(page, "EN")).toBeFocused();
  expect(await boxes.evaluateAll((all) => all.map((e) => (e as HTMLInputElement).value))).toEqual(typed);
  expect(await page.locator("main details[open]").count()).toBe(open);
  expect(await page.evaluate(() => window.scrollY)).toBe(40);
});

test("이미 떠 있는 오류 안내도 새 언어로 바뀐다", async ({ page }) => {
  await page.goto(`/projects/${pid}/connections`);
  await settled(page);
  await page.locator("main input[type=file]").first().setInputFiles({ name: "big.jsonl", mimeType: "application/json", buffer: Buffer.alloc(1_000_001, 97) });
  await expect(page.getByText("결과 파일은 1MB 이하여야 해요.")).toBeVisible();
  await radio(page, "EN").click();
  await expect(page.getByText("결과 파일은 1MB 이하여야 해요.")).toHaveCount(0);
  await expect(page.getByRole("alert").filter({ hasText: "1 MB" })).toBeVisible();
});

test("설정의 화면 언어를 고르면 바로 바뀌고, 저장하지 않은 다른 설정은 남는다", async ({ page }) => {
  await page.goto("/settings/general");
  await page.getByLabel("시작 화면").selectOption("projects");
  await page.getByLabel("화면 언어").selectOption("en");
  await expect(page.getByLabel("Display language")).toHaveValue("en");
  await expect(radio(page, "EN")).toHaveAttribute("aria-checked", "true");
  await expect(page.getByLabel("Start screen")).toHaveValue("projects");
  await radio(page, "KO").click();
  await expect(page.getByLabel("화면 언어")).toHaveValue("ko");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "ko");
});

test("좁은 화면: 키보드로 메뉴를 열어 언어를 바꾸고 닫으면 초점이 돌아온다", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(`/projects/${pid}`);
  await settled(page);
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: `${SHOTS}/home-ko-360.png` });
  const menu = page.locator(".topbar__menu");
  await menu.focus();
  await page.keyboard.press("Enter");
  const inside = () => page.evaluate(() => !!document.activeElement?.closest("#app-sidebar"));
  await expect.poll(inside).toBe(true);
  // 가려진 본문으로 초점이 새지 않는다
  await page.keyboard.press("Shift+Tab");
  expect(await inside()).toBe(true);
  await page.keyboard.press("Tab");
  expect(await inside()).toBe(true);
  await radio(page, "KO").focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.locator("#app-sidebar")).toHaveClass(/is-open/);
  await page.screenshot({ path: `${SHOTS}/menu-en-360.png` });
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.screenshot({ path: `${SHOTS}/home-en-360.png` });
  const moving = await page.evaluate(() => [...document.querySelectorAll("body *")].filter((e) => { const s = getComputedStyle(e); return [...s.transitionDuration.split(","), ...s.animationDuration.split(",")].some((d) => parseFloat(d) > 0.01); }).slice(0, 5).map((e) => `${e.tagName}.${String(e.className)}`));
  expect(moving, "모션 감소에서 움직이는 요소").toEqual([]);
});
