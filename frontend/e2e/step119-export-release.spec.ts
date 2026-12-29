import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// P5-07 내보내기: 실행 버전, 의존성, 들어가는 자료, 비밀 검사, 새 가상환경의 샘플 실행을 두 언어와 세 폭에서 확인한다
const SHOTS = "../docs/screenshots/step119";
test.describe.configure({ mode: "serial", timeout: 300_000 }); // 새 venv 설치 포함
let base = "";

async function project(page: Page, name: string, docs: Record<string, string>) {
  const api = page.request;
  const id = (await (await api.post("/api/v1/projects", { data: { name } })).json()).data.id as string;
  const at = `/api/v1/projects/${id}`;
  const post = async (path: string, data: unknown = {}) => {
    const r = await api.post(at + path, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return (await r.json()).data;
  };
  const idle = () => expect.poll(async () => ((await (await api.get(`${at}/jobs`)).json()).data as { status: string }[]).filter((j) => ["queued", "running"].includes(j.status)).length, { timeout: 120_000 }).toBe(0);
  for (const [file, text] of Object.entries(docs)) {
    expect((await api.post(`${at}/sources`, { multipart: { files: { name: file, mimeType: "text/markdown", buffer: Buffer.from(text) } } })).ok()).toBe(true);
  }
  await idle();
  await post("/snapshots");
  await idle();
  const spec = (await post("/recommendations")).candidates[0].spec;
  const [query, last] = [spec.nodes.find((n: { type: string }) => n.type === "query.input").id, spec.lanes.online.at(-1)];
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push([query, "ans"], [last, "ans"]);
  spec.lanes.online.push("ans");
  expect((await api.put(`${at}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await post("/indexes");
  await idle();
  const version = (await post("/pipelines/default/versions", { note: "" })).id;
  await post(`/pipelines/default/versions/${version}:activate`);
  const did = (await post("/datasets", { name: "확인용" })).id;
  await post(`/datasets/${did}:import`, { format: "csv", text: "question\n연차 휴가는 1년에 며칠인가요?\n" });
  for (const c of (await (await api.get(`${at}/datasets/${did}/cases`)).json()).data) {
    expect((await api.patch(`${at}/cases/${c.id}`, { data: { answerable: false, review_status: "reviewed" } })).ok()).toBe(true);
  }
  return `/projects/${id}/export`;
}

async function language(page: Page, name: "KO" | "EN") {
  await page.getByRole("radio", { name, exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", name.toLowerCase());
}

test("만들기 전에 버전·의존성·들어가는 자료를 보이고, 키보드로 만든 뒤 새 환경의 샘플 실행을 보인다", async ({ page }) => {
  base = await project(page, "내보내기 확인", { "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n" });
  await page.goto(base);
  const facts = page.locator(".card", { has: page.getByRole("heading", { name: "실행 버전과 들어가는 자료" }) });
  await expect(facts).toContainText(">=3.12");
  await expect(facts.locator("dt", { hasText: "답변 규칙 버전" }).locator("+ dd")).toHaveText("9");
  await expect(facts.locator("dt", { hasText: "자료 글(청크)" }).locator("+ dd")).toHaveText("안 들어가요");
  await expect(facts.locator("dt", { hasText: "API 키" }).locator("+ dd")).toHaveText("안 들어가요");

  await page.getByRole("radio", { name: "원문 포함(청크 글)" }).click();
  await page.getByLabel("자료 권한을 확인했고, 청크 글을 패키지에 넣는 데 동의해요").click();
  await page.getByRole("button", { name: "원문 포함으로 바꾸기" }).click();
  await expect(facts.locator("dt", { hasText: "자료 글(청크)" }).locator("+ dd")).toHaveText("들어가요");

  const create = page.getByRole("button", { name: "패키지 만들기", exact: true });
  await expect(create).toBeEnabled();
  await page.getByRole("button", { name: "구성 미리보기" }).focus();
  await page.keyboard.press("Tab");
  await expect(create).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("검증됨", { exact: true }).first()).toBeVisible({ timeout: 240_000 });
  const result = page.locator(".card", { has: page.getByRole("heading", { name: "독립 실행 검증" }) });
  await expect(result.locator("dt", { hasText: "비밀값 검사 결과" }).locator("+ dd")).toHaveText("통과");
  await expect(result.locator("dt", { hasText: "개인 경로 검사 결과" }).locator("+ dd")).toHaveText("통과");
  await expect(page.getByRole("region", { name: "샘플 실행 명령" })).toHaveText('python rag.py answer "연차 휴가는 1년에 며칠인가요?" --json');
  await expect(result).toContainText("직원은 매년 15일의 연차 유급휴가를 받는다.");
  await expect(result).toContainText("근거 자료: 휴가.md");
});

test("두 언어와 360·768·1440폭에서 넘치지 않고 접근성 위반이 없다", async ({ page }) => {
  await page.goto(base);
  await expect(page.getByText("검증됨", { exact: true }).first()).toBeVisible();
  for (const lang of ["KO", "EN"] as const) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await language(page, lang);
    await expect(page.getByRole("button", { name: lang === "KO" ? "패키지 만들기" : "Create package", exact: true })).toBeVisible();
    if (lang === "EN") {
      const left = (await page.locator("main .kv, main .verify-steps, main .preflight__list").allInnerTexts()).join("\n");
      expect(left.split("\n").filter((x) => /[가-힣]/.test(x))).toEqual([]);
    }
    for (const width of [360, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), `${lang} ${width}px`).toBeLessThanOrEqual(0);
      const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
      expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`), `${lang} ${width}px`).toEqual([]);
      await page.screenshot({ path: `${SHOTS}/export-${lang.toLowerCase()}-${width}.png`, fullPage: true });
    }
  }
});

test("자료에 적힌 키는 색인만 내보내도 막고, 키 값은 화면에 보이지 않는다", async ({ page }) => {
  const body = "Zq7Lm2Xw9Rt4Vb8Nc3Kd6Hf1"; // 지어낸 값
  const url = await project(page, "키가 든 자료", { "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n", "메모.md": `# 연결\n서버 연결 값은 ${"sk-" + "proj-" + body} 이다.\n` });
  await page.goto(url);
  await page.getByRole("button", { name: "패키지 만들기", exact: true }).click();
  await expect(page.getByText("검사 실패", { exact: true }).first()).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/비밀값 의심 1건: 자료 메모\.md/)).toBeVisible();
  await expect(page.getByRole("link", { name: "zip 내려받기" })).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(body);
});
