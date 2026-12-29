import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// STEP 02 완료 조건: axe 치명 0 · 1280/1440/1920 스크린샷 · keep-all 줄바꿈 · 실제 API 흐름
const WIDTHS = [1280, 1440, 1920] as const;
const SHOTS = "../docs/screenshots/step02";

async function axeCritical(page: Page, label: string) {
  const res = await new AxeBuilder({ page }).analyze();
  const bad = res.violations.filter((v) => v.impact === "critical");
  expect(bad.map((v) => `${label}: ${v.id} ${v.help}`)).toEqual([]);
  return res.violations;
}

async function shots(page: Page, name: string) {
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    await page.screenshot({ path: `${SHOTS}/${name}-${w}.png`, fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${name} ${w}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test.describe.configure({ mode: "serial" });

test("G01-E 첫 실행: 시작 방식 3가지, 환경 줄, keep-all", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "무엇을 만들거나 점검할지부터 고르세요" })).toBeVisible();
  await expect(page.getByLabel("이 PC 상태")).toContainText("로컬 모드");
  const wb = await page.evaluate(() => getComputedStyle(document.body).wordBreak);
  expect(wb).toBe("keep-all");
  const font = await page.evaluate(() => getComputedStyle(document.body).fontFamily);
  expect(font).toContain("Pretendard");
  await axeCritical(page, "G01-E");
  await shots(page, "G01-E");
});

test("G02 → P01: 프로젝트를 만들고 홈의 다음 할 일을 본다", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "자료로 시작하기" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await axeCritical(page, "G02");
  await shots(page, "G02");
  await dialog.getByLabel("이름").fill("a/b");
  await expect(dialog.getByRole("alert")).toContainText("쓸 수 없는 문자");
  await dialog.getByLabel("이름").fill("한국어 규정 문서 RAG");
  await dialog.getByRole("button", { name: "다음: 자료 추가" }).click();
  await expect(dialog.getByRole("button", { name: "자료 추가하기" })).toBeVisible();
  await dialog.getByRole("button", { name: "나중에 추가" }).click();
  await expect(page.getByRole("heading", { name: "한국어 규정 문서 RAG" })).toBeVisible();
  await expect(page.getByText("아직 자료가 없어요")).toBeVisible();
  await axeCritical(page, "P01");
  await shots(page, "P01");
});

test("G01: 목록·이어서 작업·검색, 샘플 프로젝트", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "모든 프로젝트" })).toBeVisible();
  await expect(page.getByRole("button", { name: "자료 추가하기" })).toBeVisible();
  await axeCritical(page, "G01");
  await shots(page, "G01");
  await page.getByRole("button", { name: "＋ 새 프로젝트" }).isVisible();
  const r = await page.request.post("/api/v1/projects:sample");
  expect(r.status()).toBe(201);
  const pid = (await r.json()).data.id as string;
  await page.goto(`/projects/${pid}`);
  await expect(page.getByRole("note").first()).toContainText("샘플 데이터");
  await expect(page.getByText("자료 6개가 있어요")).toBeVisible();
});

test("P20 프로젝트 설정: 저장, 삭제 확인, 되돌리기", async ({ page }) => {
  const list = await (await page.request.get("/api/v1/projects")).json();
  const p = list.data.find((x: { name: string }) => x.name === "한국어 규정 문서 RAG");
  await page.goto(`/projects/${p.id}/settings`);
  await expect(page.getByRole("heading", { name: "프로젝트 설정" })).toBeVisible();
  await axeCritical(page, "P20");
  await shots(page, "P20");
  await page.getByLabel("비용 한도").fill("1000");
  await expect(page.getByText(/앱 한도\(0원\)보다 클 수 없어요/)).toBeVisible();
  await page.getByLabel("프로젝트 비용 한도(원)").fill("0");
  await page.getByRole("button", { name: "삭제…" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "휴지통으로 옮기기" })).toBeDisabled();
  await dialog.getByLabel("프로젝트 ID").fill(p.id);
  await dialog.getByRole("button", { name: "휴지통으로 옮기기" }).click();
  await expect(page.getByText(/휴지통으로 옮겼어요 — 30일 안에/)).toBeVisible();
  // 휴지통 목록에도 되돌리기가 있다. 목록이 다 뜬 뒤 알림의 되돌리기를 누른다
  await expect(page.getByRole("button", { name: "한국어 규정 문서 RAG 되돌리기" })).toBeVisible();
  await page.getByRole("button", { name: "되돌리기", exact: true }).click();
  await expect.poll(async () => (await page.request.get(`/api/v1/projects/${p.id}`)).status()).toBe(200);
});

for (const [section, title] of [
  ["general", "일반"],
  ["budget", "앱 전체 한도"],
  ["security", "보안·개인정보"],
] as const) {
  test(`ST ${section}: 화면·접근성·스크린샷`, async ({ page }) => {
    await page.goto(`/settings/${section}`);
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
    await axeCritical(page, `ST-${section}`);
    await shots(page, `ST-${section}`);
  });
}

test("ST09: 사설 주소 허용 목록 거부, 정상 host 저장", async ({ page }) => {
  await page.goto("/settings/security");
  const box = page.getByLabel("외부 RAG 연결 허용 host (한 줄에 하나)");
  await box.fill("localhost");
  await page.getByRole("button", { name: "저장" }).click();
  await expect(page.getByRole("alert")).toContainText("설정 값을 확인해 주세요");
  await box.fill("API.Example.com");
  await page.getByRole("button", { name: "저장" }).click();
  await expect.poll(async () => (await (await page.request.get("/api/v1/settings/security")).json()).data.url_allowlist).toEqual(["api.example.com"]);
});
