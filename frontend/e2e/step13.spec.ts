import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

async function shots(page: Page, name: string) {
  const result = await new AxeBuilder({ page }).analyze();
  expect(result.violations.filter((v) => v.impact === "critical").map((v) => v.id)).toEqual([]);
  for (const width of [1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(120);
    await page.screenshot({ path: `../docs/screenshots/step13/${name}-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test("STEP13: 자유 연결·순환 차단·모드 왕복·템플릿 저장·명령 팔레트·기본값", async ({ page }) => {
  test.setTimeout(180_000);
  const api = page.request;
  const pid = (await (await api.post("/api/v1/projects", { data: { name: "STEP13 자유 구성" } })).json()).data.id;
  const base = `/api/v1/projects/${pid}`;
  const before = (await (await api.get(base + "/pipelines/default/draft")).json()).data;
  await page.goto(`/projects/${pid}/builder`);
  await expect(page.getByText("검증 통과")).toBeVisible();
  await page.getByRole("radio", { name: "자유 구성" }).click();
  await page.getByRole("radio", { name: "가이드" }).click();
  await expect(page.getByRole("button", { name: "초안 저장" })).toBeDisabled();
  await page.getByRole("radio", { name: "자유 구성" }).click();
  await page.getByLabel("추가할 노드").selectOption("query.expand");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  await page.getByLabel("연결 선택").selectOption(JSON.stringify(["q", "bm25"]));
  await page.getByRole("button", { name: "선택 삭제" }).click();
  await page.getByLabel("연결 출발 노드").selectOption("q");
  await page.getByLabel("연결 도착 노드").selectOption("query_expand_1");
  await page.getByRole("button", { name: "연결 추가" }).click();
  await page.getByLabel("연결 출발 노드").selectOption("query_expand_1");
  await page.getByLabel("연결 도착 노드").selectOption("bm25");
  await page.getByRole("button", { name: "연결 추가" }).click();
  await expect(page.getByText("검증 통과")).toBeVisible();
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await expect(page.getByRole("button", { name: "다시 실행", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "다시 실행", exact: true }).click();
  await expect(page.getByText("검증 통과")).toBeVisible();
  await page.getByLabel("연결 도착 노드").selectOption("query_expand_1");
  await page.getByRole("button", { name: "연결 추가" }).click();
  await expect(page.getByText("순환 연결은 만들 수 없어요.")).toBeVisible();
  await page.getByRole("radio", { name: "가이드" }).click();
  await page.getByRole("radio", { name: "자유 구성" }).click();
  await shots(page, "P04-free");
  const saved = page.waitForResponse((response) =>
    response.request().method() === "PUT" && new URL(response.url()).pathname === base + "/pipelines/default/draft",
  );
  await page.getByRole("button", { name: "초안 저장" }).click();
  expect((await saved).ok()).toBeTruthy();
  await expect(page.getByText(/초안을 저장했어요/)).toBeVisible();
  await expect(page.getByRole("button", { name: "초안 저장" })).toBeDisabled();
  const after = (await (await api.get(base + "/pipelines/default/draft")).json()).data;
  expect(after.config_hash).not.toBe(before.config_hash);
  expect(after.spec.edges).toContainEqual(["query_expand_1", "bm25"]);
  expect(after.spec.edges).not.toContainEqual(["query_expand_1", "query_expand_1"]);
  await page.getByRole("button", { name: "버전으로 저장" }).click();
  await page.getByRole("button", { name: "템플릿 저장" }).click();
  await page.getByLabel("템플릿 이름").fill("STEP13 검증 구성");
  await page.getByRole("dialog").getByRole("button", { name: "저장", exact: true }).click();
  await expect(page.getByText("템플릿을 저장했어요.")).toBeVisible();
  await page.getByRole("link", { name: "템플릿 라이브러리 보기" }).click();
  await page.getByRole("button", { name: /STEP13 검증 구성/ }).click();
  await shots(page, "G03");
  await page.getByRole("button", { name: "이 템플릿으로 새 프로젝트" }).click();
  await page.getByRole("dialog").getByLabel("이름", { exact: true }).fill("STEP13 템플릿 사본");
  await page.getByRole("dialog").getByRole("button", { name: "만들기", exact: true }).click();
  await expect(page.getByRole("heading", { name: "STEP13 템플릿 사본" })).toBeVisible();
  const newPid = page.url().split("/projects/")[1];
  expect((await (await api.get(`/api/v1/projects/${newPid}/pipelines/default/draft`)).json()).data.config_hash).toBe(after.config_hash);
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog");
  await expect(palette.getByText("명령 팔레트")).toBeVisible();
  await palette.getByLabel("명령 검색").fill("평가 실행");
  await shots(page, "G04");
  await palette.getByLabel("명령 검색").press("Enter");
  await expect(page).toHaveURL(/\/evaluations$/);
  await page.goto("/settings/pipeline");
  await page.getByLabel("기본 구성").selectOption("builtin-hybrid");
  await page.getByRole("button", { name: "기본값 저장" }).click();
  await expect(page.getByText("기본 템플릿을 저장했어요.")).toBeVisible();
  await shots(page, "ST07");
  // 다른 테스트의 기본값을 바꾸지 않는다.
  await api.patch("/api/v1/templates/default", { data: { template_id: "builtin-bm25" } });
});
