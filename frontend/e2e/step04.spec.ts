import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// STEP 04 화면: P04 캔버스·P05 인스펙터·시험 실행 — 실제 백엔드. 완료 조건 'UI 변경 → dry-run 반영'을 화면에서 확인한다.
const WIDTHS = [1280, 1440, 1920] as const;
const SHOTS = "../docs/screenshots/step04";

async function axeCritical(page: Page, label: string) {
  const res = await new AxeBuilder({ page }).analyze();
  expect(res.violations.filter((v) => v.impact === "critical").map((v) => `${label}: ${v.id}`)).toEqual([]);
}

async function shots(page: Page, name: string) {
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    // 스크롤한 상태로 fullPage 캡처하면 화면 밖 캔버스 노드가 비어 찍히므로 맨 위로 되돌린 뒤 찍는다(step16과 동일).
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(120);
    await page.screenshot({ path: `${SHOTS}/${name}-${w}.png`, fullPage: true });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${name} ${w}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test("P04·P05: 색인 → 시험 실행 → 인스펙터 변경이 결과에 반영 → 버전 저장", async ({ page }) => {
  const api = page.request;
  const pid = (await (await api.post("/api/v1/projects", { data: { name: "STEP 04 E2E", template_id: "builtin-hybrid" } })).json()).data.id;
  await api.post(`/api/v1/projects/${pid}/sources`, {
    multipart: {
      files: { name: "휴가.md", mimeType: "text/markdown", buffer: Buffer.from("# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 이월\n연차는 이월하지 않는다.") },
    },
  });
  await api.post(`/api/v1/projects/${pid}/sources`, {
    multipart: { files: { name: "출장.md", mimeType: "text/markdown", buffer: Buffer.from("# 출장비\n숙박비는 1박 12만 원 한도에서 정산한다.\n\n일비는 하루 2만 원이다.") } },
  });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/sources`)).json()).data.every((d: { status: string }) => d.status === "parsed"), { timeout: 20_000 }).toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data.length, { timeout: 20_000 }).toBe(1);
  // CI에서 모델 다운로드를 피하려고 Dense 임베더만 해시(테스트용)로 바꾼 가이드 템플릿을 쓴다
  const draft = (await (await api.get(`/api/v1/projects/${pid}/pipelines/default/draft`)).json()).data;
  draft.spec.nodes.find((n: { id: string }) => n.id === "dense_idx").params.embedder = "hash";
  await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: draft.spec });

  await page.goto(`/projects/${pid}/builder`);
  await expect(page.getByRole("heading", { name: "Builder" })).toBeVisible();
  await expect(page.getByText("검증 통과")).toBeVisible();
  await expect(page.locator(".react-flow__node")).toHaveCount(7);

  await page.getByLabel("시험 질문").fill("연차 휴가는 며칠인가요?");
  await page.getByRole("button", { name: "시험 실행" }).click();
  await expect(page.getByText("구축 레인에 맞는 색인이 없어요")).toBeVisible();
  await page.getByRole("button", { name: "색인 만들기" }).click();
  await expect(page.getByText("색인을 만들었어요")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "시험 실행" }).click();
  const finals = page.getByLabel("최종 후보").locator("li");
  await expect(finals.first()).toContainText("연차", { timeout: 15_000 });
  const before = await finals.count();
  expect(before).toBeGreaterThan(1);
  await axeCritical(page, "P04");
  await shots(page, "P04");

  // 인스펙터: RRF 결합 노드를 골라 '결합 후 남길 수'를 1로 → 저장하지 않아도 시험 실행에 반영
  await page.getByLabel("노드 선택").selectOption("fuse");
  await expect(page.getByRole("heading", { name: "RRF 결합" })).toBeVisible();
  await expect(page.getByRole("button", { name: "결합 후 남길 수 도움말", exact: true })).toBeVisible();
  await page.getByRole("spinbutton", { name: "결합 후 남길 수", exact: true }).fill("1");
  await expect(page.getByText("저장하지 않은 변경 있음")).toBeVisible();
  await page.getByRole("button", { name: "시험 실행" }).click();
  await expect(finals).toHaveCount(1);
  await shots(page, "P05");

  // 범위 밖 값은 검증 오류로 표시하고 실행을 막는다
  await page.getByRole("spinbutton", { name: "결합 후 남길 수", exact: true }).fill("0");
  await expect(page.getByText(/오류 \d+건/)).toBeVisible();
  await expect(page.getByRole("button", { name: "시험 실행" })).toBeDisabled();
  await page.getByRole("spinbutton", { name: "결합 후 남길 수", exact: true }).fill("3");

  await page.getByRole("button", { name: "초안 저장" }).click();
  await expect(page.getByText(/초안을 저장했어요/)).toBeVisible();
  await page.getByRole("button", { name: "버전으로 저장" }).click();
  await expect(page.getByText(/v1로 저장했어요/)).toBeVisible();
  await page.getByRole("button", { name: "활성화" }).click();
  await expect(page.getByText("활성 버전 v1")).toBeVisible();
});
