import { fileURLToPath, pathToFileURL } from "node:url";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

// 공개 체험 페이지(docs/replay/index.html): 파일 하나로 열리고, 네트워크 요청이 없고, 좁은 화면에서도 넘치지 않는다.
const FILE = fileURLToPath(new URL("../../docs/replay/index.html", import.meta.url));
const PAGE = pathToFileURL(FILE).href;
const SHOTS = "../docs/screenshots/replay";

for (const width of [390, 1280]) {
  test(`공개 체험 페이지 ${width}px: 첫 장면, 한국어, 퀴즈, axe`, async ({ page }) => {
    const requests: string[] = [];
    const errors: string[] = [];
    page.on("request", (r) => {
      if (!r.url().startsWith("data:") && r.url() !== PAGE) requests.push(r.url());
    });
    page.on("pageerror", (e) => errors.push(e.message));
    await page.setViewportSize({ width, height: 900 });
    await page.goto(PAGE);

    const answer = page.locator("#sceneAnswer");
    const original = await answer.innerText();
    expect(original).toContain("income ($119,400) in 2023.");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.locator("#scene").screenshot({ path: `${SHOTS}/${width}-scene-en.png` });

    await page.locator("#langBtn").click();
    await expect(page.locator("#scene-h2")).toHaveText("2022년을 물었는데 2023년 값으로 답했습니다.");
    expect(await answer.innerText()).toBe(original); // 앱의 답은 번역하지 않는다
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.locator("#scene").screenshot({ path: `${SHOTS}/${width}-scene-ko.png` });

    for (const q of [0, 1, 2]) await page.locator(`.opt[data-q="${q}"][data-i="0"]`).click();
    await page.locator("#checkBtn").click();
    await expect(page.locator("#result")).toContainText("글자 그대로");
    await expect(page.locator("#result")).toContainText("0/3");

    const axe = await new AxeBuilder({ page }).analyze();
    expect(axe.violations.filter((v) => v.impact === "critical").map((v) => `${v.id} ${v.help}`)).toEqual([]);
    expect(requests).toEqual([]);
    expect(errors).toEqual([]);
  });
}
