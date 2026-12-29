import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// STEP 08 화면: P19 내보내기 — 실제 백엔드에서 패키지를 만들고 새 폴더·새 venv로 독립 실행 검증까지 한다
const WIDTHS = [1280, 1440, 1920] as const;
const SHOTS = "../docs/screenshots/step08";

async function axeCritical(page: Page, label: string) {
  const res = await new AxeBuilder({ page }).analyze();
  expect(res.violations.filter((v) => v.impact === "critical").map((v) => `${label}: ${v.id}`)).toEqual([]);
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

test.describe.configure({ mode: "serial", timeout: 300_000 }); // 새 venv 설치 포함
let pid = "";

test("준비: 자료·스냅샷·색인·활성 버전·검수 질문", async ({ page }) => {
  test.setTimeout(180_000);
  const api = page.request;
  pid = (await (await api.post("/api/v1/projects", { data: { name: "STEP 08 내보내기 E2E", template_id: "builtin-hybrid" } })).json()).data.id;
  const docs: Record<string, string> = {
    "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 하루 전까지 신청한다.",
    "출장.md": "# 출장비\n국내 출장 숙박비는 1박 12만 원 한도에서 실비로 정산한다.",
  };
  for (const [name, text] of Object.entries(docs)) {
    await api.post(`/api/v1/projects/${pid}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
  }
  await expect
    .poll(async () => {
      const r = await api.get(`/api/v1/projects/${pid}/sources`);
      if (!r.ok()) return `HTTP ${r.status()}`;
      const d = (await r.json()).data as { status: string }[];
      return d.length === 2 && d.every((x) => x.status === "parsed");
    }, { timeout: 90_000 })
    .toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data?.length, { timeout: 60_000 }).toBe(1);
  const draft = (await (await api.get(`/api/v1/projects/${pid}/pipelines/default/draft`)).json()).data;
  for (const n of draft.spec.nodes) if (n.type === "index.dense") n.params.embedder = "hash";
  expect((await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: draft.spec, headers: { "If-Match": String(draft.etag) } })).ok()).toBe(true);
  await api.post(`/api/v1/projects/${pid}/indexes`, { data: {} });
  await expect
    .poll(async () => {
      const jobs = (await (await api.get(`/api/v1/projects/${pid}/jobs`)).json()).data as { kind: string; status: string }[];
      return jobs.find((j) => j.kind === "index.build")?.status;
    }, { timeout: 90_000 })
    .toBe("succeeded");
  const v1 = (await (await api.post(`/api/v1/projects/${pid}/pipelines/default/versions`, { data: { note: "기본" } })).json()).data.id;
  await api.post(`/api/v1/projects/${pid}/pipelines/default/versions/${v1}:activate`);
  const did = (await (await api.post(`/api/v1/projects/${pid}/datasets`, { data: { name: "기준" } })).json()).data.id;
  const csv = "question\n연차 휴가는 1년에 며칠인가요?\n출장 숙박비 한도는 얼마인가요?\n";
  await api.post(`/api/v1/projects/${pid}/datasets/${did}:import`, { data: { format: "csv", text: csv } });
  for (const c of (await (await api.get(`/api/v1/projects/${pid}/datasets/${did}/cases`)).json()).data) {
    await api.patch(`/api/v1/projects/${pid}/cases/${c.id}`, { data: { answerable: false, review_status: "reviewed" } });
  }
});

test("P19: 사전 점검 → 원문 포함 동의 모달 → 색인만으로 패키지 만들고 검증 → 검증됨(Studio 순위 일치)", async ({ page }) => {
  await page.goto(`/projects/${pid}/export`);
  await expect(page.getByRole("heading", { name: "내보내기", exact: true })).toBeVisible();
  await expect(page.getByText(/원문 미포함: 색인/)).toBeVisible();
  await expect(page.getByLabel("패키지 파일 구성")).toContainText("rag_studio/runtime/engine.py");
  await expect(page.getByRole("button", { name: /GitHub 저장소로 보내기/ })).toBeDisabled();

  // 원문 포함은 동의 모달을 거친다 → 취소하면 색인만 유지
  await page.getByRole("radio", { name: "원문 포함(청크 글)" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "원문 포함으로 바꾸기" })).toBeDisabled();
  await dialog.getByRole("button", { name: "취소" }).click();
  await expect(page.getByRole("radio", { name: "원문 제외 · 색인만" })).toHaveAttribute("aria-checked", "true");

  await page.getByRole("button", { name: "패키지 만들기" }).click();
  await expect(page.getByText("검증됨", { exact: true }).first()).toBeVisible({ timeout: 240_000 });
  await expect(page.getByText(/문항 모두 Studio와 검색 순위 일치/)).toBeVisible();
  await expect(page.getByText(/패키지 안 코드/)).toBeVisible();
  await expect(page.getByRole("link", { name: "zip 내려받기" })).toBeVisible();
  await axeCritical(page, "P19");
  await shots(page, "P19");
});
