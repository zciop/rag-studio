import AxeBuilder from "@axe-core/playwright";
import { writeFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";

const PROJECT_NAV = [
  ["홈", "", "STEP15 통합 검수"], ["자료", "/sources", "자료"], ["Builder", "/builder", "Builder"],
  ["Playground", "/playground", "Playground"], ["평가셋", "/datasets", "평가셋"],
  ["평가", "/evaluations", "평가"], ["실험", "/experiments", "실험"], ["연구 에이전트", "/research", "연구 에이전트"], ["자동 최적화", "/optimize", "자동 최적화"],
  ["외부 RAG", "/connections", "외부 RAG"], ["실행 이력", "/jobs", "실행 이력"],
  ["내보내기", "/export", "내보내기"], ["프로젝트 설정", "/settings", "프로젝트 설정"],
] as const;
const SETTINGS = [
  ["general", "일반", "일반"], ["models", "AI 모델·API", "제공자"], ["library", "모델 라이브러리", "모델 라이브러리"],
  ["database", "데이터베이스", "데이터베이스 상태"], ["compute", "컴퓨팅 자원", "이 PC의 컴퓨팅 자원"],
  ["budget", "비용·사용량", "앱 전체 한도"], ["pipeline", "기본 파이프라인", "새 프로젝트 기본 템플릿"],
  ["storage", "저장소·백업", "저장소 사용량"], ["security", "보안·개인정보", "보안·개인정보"],
  ["system", "시스템 정보", "시스템 정보"], ["deploy", "배포·접근", "배포 안 함 · 로컬 실행"],
] as const;

async function setTheme(page: Page, theme: "light" | "dark" | "system") {
  await page.goto("/settings/general");
  await page.getByLabel("테마", { exact: true }).selectOption(theme);
  await page.getByRole("button", { name: "저장", exact: true }).click();
  await expect.poll(async () => (await (await page.request.get("/api/v1/settings/general")).json()).data.theme).toBe(theme);
  if (theme !== "system") await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
}

async function audit(page: Page, name: string, info: import("@playwright/test").TestInfo) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  await expect(page.locator("main .spinner")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  const result = await new AxeBuilder({ page }).analyze();
  const controls = await page.locator("button, a[href], input, select, textarea, [role=button], [role=radio]").evaluateAll((els) =>
    els.filter((el) => el.getClientRects().length && !el.closest('[aria-hidden="true"]')).map((el) => ({
      tag: el.tagName, role: el.getAttribute("role"), label: el.getAttribute("aria-label") || el.textContent?.trim() || el.getAttribute("title") || el.getAttribute("id"),
      disabled: el.matches(":disabled, [aria-disabled=true]"), href: el.getAttribute("href"),
    })));
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const auditPath = info.outputPath(name + "-audit.json");
  await writeFile(auditPath, JSON.stringify({ controls, overflow, violations: result.violations.map(v => ({ id: v.id, impact: v.impact, nodes: v.nodes.map(n => ({ target: n.target, summary: n.failureSummary })) })) }, null, 2));
  await info.attach(name + "-audit", { path: auditPath, contentType: "application/json" });
  await page.screenshot({ path: info.outputPath(name + ".png"), fullPage: true });
  expect(overflow, name + " 전체 화면 가로 넘침").toBeLessThanOrEqual(0);
  expect(result.violations.filter(v => v.impact === "critical" || v.impact === "serious").map(v => v.id), name + " 중대/치명 접근성").toEqual([]);
}

test("STEP15: 저장된 테마·시스템 변경·키보드 탐색·모달 닫기", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  try {
    await setTheme(page, "dark");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await setTheme(page, "system");
    await page.emulateMedia({ colorScheme: "light" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.goto("/");
    await page.getByRole("link", { name: "본문 바로가기" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#main")).toBeFocused();
    const command = page.getByRole("button", { name: /명령 검색/ });
    await command.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(command).toBeFocused();
    const pid = (await (await page.request.post("/api/v1/projects", { data: { name: "STEP15 키보드" } })).json()).data.id;
    await page.goto(`/projects/${pid}/builder`);
    const group = page.getByRole("radiogroup", { name: "구성 모드" });
    const guide = group.getByRole("radio", { name: "가이드" });
    await guide.focus();
    await page.keyboard.press("ArrowRight");
    await expect(group.getByRole("radio", { name: "자유 구성" })).toBeFocused();
    await expect(group.getByRole("radio", { name: "자유 구성" })).toHaveAttribute("aria-checked", "true");
    await expect(guide).toHaveAttribute("tabindex", "-1");
    await expect(page.getByRole("button", { name: "초안 저장" })).toBeDisabled();
  } finally { await setTheme(page, "light"); }
});

test("STEP15: 전역·프로젝트 메뉴 25개 및 라이트/다크 실제 화면 감사", async ({ page }, info) => {
  test.setTimeout(420_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const res = await page.request.post("/api/v1/projects", { data: { name: "STEP15 통합 검수" } });
  expect(res.ok()).toBeTruthy();
  const pid = (await res.json()).data.id;
  try {
    for (const theme of ["light", "dark"] as const) {
      await setTheme(page, theme);
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "모든 프로젝트" })).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await audit(page, theme + "-G01", info);
      await page.getByRole("navigation", { name: "전역 메뉴" }).getByRole("link", { name: "템플릿", exact: true }).click();
      await expect(page.getByRole("heading", { name: "템플릿 라이브러리" })).toBeVisible();
      await audit(page, theme + "-G03", info);
      await page.goto(`/projects/${pid}`);
      for (const [label, path, heading] of PROJECT_NAV) {
        await page.getByRole("navigation", { name: "프로젝트 메뉴" }).getByRole("link", { name: label, exact: true }).click();
        await expect(page.locator("main h1")).toHaveText(heading);
        expect(new URL(page.url()).pathname.replace(/\/$/, "")).toBe(`/projects/${pid}${path}`);
        await audit(page, theme + "-project-" + (path.slice(1) || "home"), info);
      }
      await page.goto("/settings/general");
      for (const [section, label, heading] of SETTINGS) {
        await page.getByRole("navigation", { name: "설정 영역" }).getByRole("link", { name: label, exact: true }).click();
        await expect(page).toHaveURL(new RegExp("/settings/" + section + "$"));
        if (heading) await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
        await audit(page, theme + "-settings-" + section, info);
      }
    }
  } finally { await setTheme(page, "light"); }
});

test("STEP15: 1920/100%, 1536/125%, 1280/150% 렌더링과 글꼴", async ({ browser, page }, info) => {
  test.setTimeout(240_000);
  const pid = (await (await page.request.post("/api/v1/projects", { data: { name: "STEP15 배율 렌더링" } })).json()).data.id;
  try {
    for (const theme of ["light", "dark"] as const) {
      await setTheme(page, theme);
      for (const [width, height, scale] of [[1920, 1080, 1], [1536, 864, 1.25], [1280, 720, 1.5]]) {
        const ctx = await browser.newContext({ baseURL: new URL(page.url()).origin, viewport: { width, height }, deviceScaleFactor: scale });
        try {
          const p = await ctx.newPage();
          for (const route of ["builder", "playground", "sources"]) {
            await p.goto(`/projects/${pid}/${route}`);
            await expect(p.locator("main h1")).toBeVisible();
            await expect(p.locator("html")).toHaveAttribute("data-theme", theme);
            expect(await p.evaluate(() => window.devicePixelRatio)).toBe(scale);
            expect(await p.evaluate(() => getComputedStyle(document.body).fontFamily)).toContain("Pretendard");
            expect(await p.evaluate(() => getComputedStyle(document.body).wordBreak)).toBe("keep-all");
            await audit(p, `${theme}-${route}-${width}-${scale}`, info);
          }
        } finally { await ctx.close(); }
      }
    }
  } finally { await setTheme(page, "light"); }
});
