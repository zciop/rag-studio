import AxeBuilder from "@axe-core/playwright";
import { mkdirSync } from "node:fs";
import { expect, test } from "@playwright/test";

// 저장하지 않은 설정은 화면을 떠나기 전에 묻는다. 머무르면 값이 남고, 나가면 저장된 값이 그대로다.
const SHOTS = "../docs/screenshots/unsaved-settings";

test("프로젝트 설정과 앱 설정에서 저장하지 않고 나가면 묻는다", async ({ page }) => {
  test.setTimeout(120_000);
  mkdirSync(SHOTS, { recursive: true });
  const pid = ((await (await page.request.post("/api/v1/projects", { data: { name: "설정 이탈 E2E" } })).json()) as { data: { id: string } }).data.id;
  for (const [lang, title, stay, leave, name, home] of [
    ["ko", "저장하지 않은 변경이 있어요", "계속 고치기", "저장하지 않고 나가기", "이름", "앱 비용 설정"],
    ["en", "You have unsaved changes", "Keep editing", "Leave without saving", "Name", "App cost settings"],
  ] as const) {
    await page.goto("/");
    await page.evaluate((l) => window.localStorage.setItem("rag-studio.lang", l), lang);
    await page.goto(`/projects/${pid}/settings`);
    await page.locator("#p-name").fill("바꾼 이름");
    await expect(page.getByLabel(name, { exact: true })).toHaveValue("바꾼 이름");
    const link = page.locator('a[href="/settings/budget"]').last();
    await expect(link, home).toBeVisible();
    await link.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: title });
    await expect(dialog).toBeVisible();
    for (const width of [360, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await expect(dialog.getByRole("button", { name: stay })).toBeInViewport();
      await expect(dialog.getByRole("button", { name: leave })).toBeInViewport();
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await page.waitForTimeout(400);
      await page.screenshot({ path: `${SHOTS}/${lang}-${width}.png` });
    }
    const bad = (await new AxeBuilder({ page }).include('[role="dialog"]').analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    expect(bad.map((v) => v.id)).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(page.locator("#p-name")).toHaveValue("바꾼 이름");
    await link.click();
    await dialog.getByRole("button", { name: leave }).click();
    await expect(page).toHaveURL(/settings\/budget$/);
    await page.goto(`/projects/${pid}/settings`);
    await expect(page.locator("#p-name")).toHaveValue("설정 이탈 E2E"); // 저장된 값은 그대로다
  }
  // 저장한 뒤에는 묻지 않는다
  await page.locator("#p-name").fill("저장한 이름");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText(/Settings saved|saved/i).first()).toBeVisible();
  await page.locator('a[href="/settings/budget"]').last().click();
  await expect(page).toHaveURL(/settings\/budget$/);
  await page.locator("#b-limit").fill("12345");
  await page.locator('a[href="/settings/security"]').click();
  await expect(page.getByRole("dialog", { name: "You have unsaved changes" })).toBeVisible();
});
