import AxeBuilder from "@axe-core/playwright";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// STEP16: Linear(라이트)/Obsidian(다크) 디자인 시스템 — 토글·저장·캔버스 노드·axe·디자인 캡처.
// 캡처 폴더: REDESIGN_SHOTS_DIR가 있으면 그곳, 없으면 e2e 결과 폴더(CI 아티팩트).
const LIGHT_BG = "rgb(250, 250, 250)";
const DARK_BG = "rgb(10, 11, 14)";

async function audit(page: Page, label: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  await expect(page.locator("main .spinner")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  const result = await new AxeBuilder({ page }).analyze();
  const bad = result.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${label}: ${v.id} (${v.nodes.length})`), label + " 접근성").toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, label + " 가로 넘침").toBeLessThanOrEqual(0);
}

async function captureAt(page: Page, dir: string, name: string, theme: string, width: number) {
  await page.setViewportSize({ width, height: 900 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(160);
  await page.screenshot({ path: path.join(dir, `${name}-${theme}-${width}.png`) });
}

test("STEP16: 라이트/다크 토글·localStorage·캔버스 노드 스타일·axe·디자인 캡처", async ({ page }, info) => {
  test.setTimeout(240_000);
  const api = page.request;
  const pid = (await (await api.post("/api/v1/projects", { data: { name: "디자인 시스템 검수", template_id: "builtin-hybrid" } })).json()).data.id;
  const docs: Record<string, string> = {
    "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 하루 전까지 신청한다.",
    "출장.md": "# 출장비\n출장비는 실비로 정산한다. 숙박비는 1박 12만 원 한도다.",
  };
  for (const [name, text] of Object.entries(docs)) {
    await api.post(`/api/v1/projects/${pid}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
  }
  await expect.poll(async () => {
    const r = await api.get(`/api/v1/projects/${pid}/sources`);
    if (!r.ok()) return false;
    const list = (await r.json()).data as { status: string }[];
    return list.length === 2 && list.every((d) => d.status === "parsed");
  }, { timeout: 90_000 }).toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data.length, { timeout: 20_000 }).toBe(1);
  const spec = (await (await api.get(`/api/v1/projects/${pid}/pipelines/default/draft`)).json()).data.spec;
  spec.nodes.find((n: { id: string }) => n.id === "dense_idx").params.embedder = "hash";
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push(["q", "ans"], ["fuse", "ans"]);
  spec.lanes.online.push("ans");
  await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: spec });
  await api.post(`/api/v1/projects/${pid}/indexes`, { data: {} });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/indexes`)).json()).data[0]?.status, { timeout: 30_000 }).toBe("ready");
  await api.post(`/api/v1/projects/${pid}/pipelines/default/versions`, { data: {} });

  const outDir = process.env.REDESIGN_SHOTS_DIR || path.join(info.outputDir, "design-shots");
  await mkdir(outDir, { recursive: true });

  // 이전 실행이 남긴 테마 설정을 라이트로 되돌린 뒤 시작한다.
  await api.patch("/api/v1/settings/general", { data: { theme: "light" } });
  await page.setViewportSize({ width: 1440, height: 900 });
  try {
    await page.goto("/");
    await page.evaluate(() => window.localStorage.removeItem("rag-studio-theme"));
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(LIGHT_BG);

    // 사이드바 토글: 다크 → localStorage + 서버 설정 + 새로고침 유지
    await page.getByRole("radio", { name: "다크 모드" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    expect(await page.evaluate(() => window.localStorage.getItem("rag-studio-theme"))).toBe("dark");
    expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe(DARK_BG);
    await expect.poll(async () => (await (await api.get("/api/v1/settings/general")).json()).data.theme).toBe("dark");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    // 라이트로 되돌리기
    await page.getByRole("radio", { name: "라이트 모드" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    expect(await page.evaluate(() => window.localStorage.getItem("rag-studio-theme"))).toBe("light");
    await expect.poll(async () => (await (await api.get("/api/v1/settings/general")).json()).data.theme).toBe("light");

    for (const theme of ["light", "dark"] as const) {
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto("/");
      const radio = page.getByRole("radio", { name: theme === "dark" ? "다크 모드" : "라이트 모드" });
      if ((await radio.getAttribute("aria-checked")) !== "true") await radio.click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(page.getByRole("heading", { name: "모든 프로젝트" })).toBeVisible();
      await audit(page, `${theme}-home`);
      await captureAt(page, outDir, "home", theme, 1440);
      await captureAt(page, outDir, "home", theme, 1280);

      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(`/projects/${pid}`);
      await expect(page.locator("main h1")).toHaveText("디자인 시스템 검수");
      await audit(page, `${theme}-project-home`);
      await captureAt(page, outDir, "project-home", theme, 1440);
      await captureAt(page, outDir, "project-home", theme, 1280);

      // 캔버스는 fitView가 처음 그려질 때의 너비를 기준으로 맞춘다 — 1280에서 먼저 열어 양쪽 폭 모두 잘리지 않게 한다.
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.goto(`/projects/${pid}/builder`);
      await expect(page.locator("main h1")).toHaveText("Builder");
      await expect(page.getByText("검증 통과")).toBeVisible();
      await expect(page.locator(".react-flow__node")).toHaveCount(8);
      await expect(page.locator(".pnode")).toHaveCount(8);
      await expect(page.locator(".react-flow__background")).toBeVisible();
      // 선택 노드는 인디고/바이올렛 링(box-shadow) 강조, 라운드 카드 + 아이콘
      const selected = page.locator(".react-flow__node.is-selected .pnode");
      await expect(selected).toHaveCount(1);
      const selectedStyle = await selected.evaluate((el) => {
        const cs = getComputedStyle(el);
        return { radius: parseFloat(cs.borderTopLeftRadius), shadow: cs.boxShadow, icon: !!el.querySelector(".pnode__icon svg") };
      });
      expect(selectedStyle.radius).toBeGreaterThanOrEqual(10);
      expect(selectedStyle.shadow).not.toBe("none");
      expect(selectedStyle.icon).toBe(true);
      await audit(page, `${theme}-builder`);
      await captureAt(page, outDir, "builder", theme, 1280);
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.waitForTimeout(220);
      await captureAt(page, outDir, "builder", theme, 1440);

      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(`/projects/${pid}/playground`);
      await expect(page.locator("main h1")).toHaveText("Playground");
      await page.getByLabel("질문", { exact: true }).fill("연차 휴가는 1년에 며칠인가요?");
      await page.getByRole("button", { name: "실행", exact: true }).click();
      await expect(page.locator(".answer")).toContainText("15일", { timeout: 30_000 });
      await expect(page.getByLabel("인용", { exact: true })).toBeVisible();
      await audit(page, `${theme}-playground`);
      await captureAt(page, outDir, "playground", theme, 1440);
      await captureAt(page, outDir, "playground", theme, 1280);
    }
  } finally {
    await api.patch("/api/v1/settings/general", { data: { theme: "light" } });
    await page.goto("/");
    await page.evaluate(() => window.localStorage.setItem("rag-studio-theme", "light"));
  }
});
