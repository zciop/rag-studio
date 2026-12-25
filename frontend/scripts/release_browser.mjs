// 설치된 wheel 서버에서만 실행한다. 소스 서버를 별도로 띄우지 않는다.
import { chromium, expect } from "@playwright/test";
import process from "node:process";

const baseURL = process.argv[2];
if (!baseURL || new URL(baseURL).hostname !== "127.0.0.1") {
  throw new Error("설치된 로컬 서버 주소가 필요해요.");
}
const origin = new URL(baseURL).origin;
const browser = await chromium.launch();
try {
  // UI 기본 언어는 브라우저 언어를 따르고(한국어가 아니면 영어), 이 검증은 한국어 문구를 확인한다.
  // playwright.config.ts(locale: ko-KR)와 같은 조건으로 띄운다.
  const page = await browser.newPage({ baseURL, viewport: { width: 1440, height: 900 }, locale: "ko-KR" });
  const errors = [];
  const assets = new Set();
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("response", (response) => {
    if (!response.url().startsWith(origin + "/assets/")) return;
    if (response.status() >= 400) errors.push(response.status() + " " + response.url());
    if (response.ok()) assets.add(response.request().resourceType());
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "무엇을 만들거나 점검할지부터 고르세요" })).toBeVisible();
  await expect(page.getByLabel("이 PC 상태")).toContainText("로컬 모드");
  const fonts = await page.evaluate(async () => {
    const stack = getComputedStyle(document.body).fontFamily;
    const families = stack.split(",").map((f) => f.trim().replace(/["']/g, ""));
    // v6.1: 라틴·숫자는 Inter Variable, 한글은 Pretendard Variable이 뒤를 받는다.
    if (families[0] !== "Inter Variable" && families[0] !== "Pretendard Variable") {
      throw new Error("Expected Inter Variable or Pretendard Variable first, got " + stack);
    }
    if (!families.includes("Pretendard Variable")) throw new Error("Expected Pretendard Variable in stack, got " + stack);
    const loaded = await document.fonts.load('400 13px "Pretendard Variable"', "한글");
    await document.fonts.ready;
    return loaded.filter((font) => font.status === "loaded").length;
  });
  expect(fonts, "실제 Pretendard Variable 글꼴 로딩").toBeGreaterThan(0);
  for (const type of ["script", "stylesheet", "font"]) expect(assets.has(type), "설치본 리소스: " + type).toBe(true);
  await page.getByRole("button", { name: "자료로 시작하기" }).click();
  const dialog = page.getByRole("dialog");
  const projectName = "설치본 브라우저 검증";
  await dialog.getByLabel("이름").fill(projectName);
  await dialog.getByRole("button", { name: "다음: 자료 추가" }).click();
  await dialog.getByRole("button", { name: "자료 추가하기" }).click();
  await expect(page).toHaveURL(/\/projects\/[^/]+\/sources$/);
  await expect(page.getByRole("heading", { name: "자료", exact: true })).toBeVisible();
  const pid = new URL(page.url()).pathname.split("/")[2];
  const stored = await page.request.get("/api/v1/projects/" + pid);
  expect(stored.ok()).toBe(true);
  expect((await stored.json()).data.name).toBe(projectName);
  await page.reload();
  await expect(page.getByRole("heading", { name: "자료", exact: true })).toBeVisible();
  expect(errors).toEqual([]);
  process.stdout.write(JSON.stringify({ status: "passed", assets: [...assets].sort(), loaded_fonts: fonts, project_created: true, source_navigation: true, reload: true, page_errors: errors }));
} finally {
  await browser.close();
}
