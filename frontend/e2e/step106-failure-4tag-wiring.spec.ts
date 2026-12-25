import AxeBuilder from "@axe-core/playwright";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// 실패 4태그 UI/API 배선(PR #20 경량판): 진단 배지·건수 → 수정 diff 미리보기 → 같은 질문셋 재실행 → Before/After 영수증.
// 실제 백엔드(무료 로컬 BM25 hash 경로)로 돈다. 유료 외부 호출 없음.
const LANG_KEY = "rag-studio.lang";

async function auditDesign(page: Page, label: string) {
  const res = await page.evaluate(() => {
    const sat = (c: string) => {
      const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
      if (!m) return 0;
      return Math.max(Number(m[1]), Number(m[2]), Number(m[3])) - Math.min(Number(m[1]), Number(m[2]), Number(m[3]));
    };
    const accent: string[] = [];
    for (const el of document.querySelectorAll("main *")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const cs = getComputedStyle(el);
      if (cs.borderLeftStyle !== "none" && parseFloat(cs.borderLeftWidth) >= 2 && sat(cs.borderLeftColor) > 12) accent.push(`left:${String(el.className)}`);
      if (cs.borderTopStyle !== "none" && parseFloat(cs.borderTopWidth) >= 2 && sat(cs.borderTopColor) > 12) accent.push(`top:${String(el.className)}`);
    }
    const panel = document.querySelector(".failure-tags")?.closest("section.card") as HTMLElement | null;
    return {
      accent,
      radios: document.querySelectorAll('input[type="radio"]').length,
      // 생짜 file input 금지: 새 진단 카드 안에만 확인한다(앱의 다른 업로드 위젯은 각자 규칙을 따른다).
      fileInputs: (panel ?? document.querySelector("main"))!.querySelectorAll('input[type="file"]').length,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      panelOverflow: panel ? panel.scrollWidth - panel.clientWidth : 0,
      viewport: window.innerWidth,
    };
  });
  expect(res.accent, `${label} 좌/상단 컬러 강조선`).toEqual([]);
  expect(res.radios, `${label} 라디오 원`).toBe(0);
  expect(res.fileInputs, `${label} 생짜 file input`).toBe(0);
  expect(res.panelOverflow, `${label} 진단 카드 가로 넘침`).toBeLessThanOrEqual(0);
  // 리포트 전체 레이아웃(기존 표들 포함)은 데스크톱 폭에서만 문서 넘침을 막는다. 모바일은 새 진단 카드 안에서만 확인한다.
  if (res.viewport >= 1000) expect(res.overflow, `${label} 가로 넘침`).toBeLessThanOrEqual(0);
}

async function axeAudit(page: Page, label: string) {
  const result = await new AxeBuilder({ page }).analyze();
  const bad = result.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${label}: ${v.id} (${v.nodes.length})`)).toEqual([]);
}

async function capture(page: Page, dir: string, name: string, full = true) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(dir, `${name}.png`), fullPage: full });
}

test.describe.configure({ mode: "serial", timeout: 240_000 });
let pid = "";
let beforeId = "";
let outDir = "";

test("준비: BM25 k=1 파이프라인·문서 2개·문항 1개·검색 누락 평가", async ({ page }, info) => {
  outDir = process.env.PR22_SHOTS_DIR || path.join(info.outputDir, "pr22-shots");
  await mkdir(outDir, { recursive: true });
  const api = page.request;
  pid = (await (await api.post("/api/v1/projects", { data: { name: "실패 4태그 E2E" } })).json()).data.id;
  const docs: Record<string, string> = {
    "오답.md": "연차 휴가 연차 휴가 연차 휴가 안내문.",
    "휴가.md": "직원은 매년 15일의 연차 유급휴가를 받는다.",
  };
  for (const [name, text] of Object.entries(docs)) {
    const r = await api.post(`/api/v1/projects/${pid}/sources`, {
      multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } },
    });
    expect(r.ok()).toBe(true);
  }
  await expect
    .poll(async () => {
      const r = await api.get(`/api/v1/projects/${pid}/sources`);
      if (!r.ok()) return false;
      const d = (await r.json()).data as { status: string }[];
      return d.length === 2 && d.every((x) => x.status === "parsed");
    }, { timeout: 90_000 })
    .toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data?.length, { timeout: 60_000 }).toBe(1);

  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "bm25_idx", type: "index.bm25", params: { tokenizer: "kiwi", k1: 1.2, b: 0.75 } },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 1 } },
      { id: "ans", type: "answer.extractive", params: { evidence_k: 5 } },
    ],
    edges: [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "bm25_idx"], online: ["q", "bm25", "ans"] },
  };
  const put = await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: spec });
  expect(put.ok()).toBe(true);
  await api.post(`/api/v1/projects/${pid}/indexes`, { data: {} });
  await expect
    .poll(async () => {
      const jobs = (await (await api.get(`/api/v1/projects/${pid}/jobs`)).json()).data as { kind: string; status: string }[];
      return jobs.find((j) => j.kind === "index.build")?.status;
    }, { timeout: 90_000 })
    .toBe("succeeded");
  const vid = (await (await api.post(`/api/v1/projects/${pid}/pipelines/default/versions`, { data: { note: "기준 k=1" } })).json()).data.id;
  await api.post(`/api/v1/projects/${pid}/pipelines/default/versions/${vid}:activate`);

  const did = (await (await api.post(`/api/v1/projects/${pid}/datasets`, { data: { name: "기준" } })).json()).data.id;
  const csv =
    "question,answerable,type,gold_doc,gold_quote\n" +
    "연차 휴가 일수는?,true,fact,휴가.md,직원은 매년 15일의 연차 유급휴가를 받는다.\n";
  const imp = (await (await api.post(`/api/v1/projects/${pid}/datasets/${did}:import`, { data: { format: "csv", text: csv } })).json()).data;
  expect(imp.added).toBe(1);
  for (const c of (await (await api.get(`/api/v1/projects/${pid}/datasets/${did}/cases`)).json()).data) {
    await api.patch(`/api/v1/projects/${pid}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  const created = await api.post(`/api/v1/projects/${pid}/evaluations`, {
    data: { dataset_id: did, version_id: vid, mode: "retrieve", k: 2, metrics: ["recall"] },
  });
  expect(created.status()).toBe(202);
  beforeId = (await created.json()).data.evaluation_id;
  await expect
    .poll(async () => {
      const s = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${beforeId}`)).json()).data;
      return s.executed === s.total && s.ended_at ? "done" : `${s.executed}/${s.total}`;
    }, { timeout: 120_000 })
    .toBe("done");
  const summary = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${beforeId}`)).json()).data;
  expect(summary.metrics.recall.value).toBe(0);
});

test("평가 화면: 4태그 진단 → diff 미리보기 → 같은 질문셋 재실행 → Before/After 영수증", async ({ page }, info) => {
  outDir = process.env.PR22_SHOTS_DIR || path.join(info.outputDir, "pr22-shots");
  await mkdir(outDir, { recursive: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.request.patch("/api/v1/settings/general", { data: { theme: "light" } });
  await page.goto(`/projects/${pid}/evaluations/${beforeId}`);
  await page.evaluate((lang) => window.localStorage.setItem(lang, "ko"), LANG_KEY);
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

  await expect(page.getByRole("heading", { name: "실패 원인 진단" })).toBeVisible();
  const counts = page.getByRole("group", { name: "원인별 실패 건수" });
  await expect(counts).toBeVisible();
  await expect(counts.locator(".failure-tag").filter({ hasText: "검색 누락" })).toContainText("1");
  await expect(counts.locator(".failure-tag").filter({ hasText: "표를 잘못 읽음" })).toContainText("0");
  await expect(counts.locator(".failure-tag").filter({ hasText: "근거 없이 답함" })).toContainText("0");
  await expect(counts.locator(".failure-tag").filter({ hasText: "기준이 너무 엄격" })).toContainText("0");
  await expect(page.getByText("통과 0 · 실패 1 · 원인 미확인 0")).toBeVisible();

  const fix = page.getByRole("region", { name: "검색 누락 · 찾는 문서 수 늘리기" });
  await expect(fix).toBeVisible();
  await expect(fix.getByRole("cell", { name: "retrieve.k" })).toBeVisible();
  const diffRows = fix.locator("tbody tr");
  await expect(diffRows.filter({ hasText: "retrieve.k" })).toContainText("1");
  await expect(diffRows.filter({ hasText: "retrieve.k" })).toContainText("11");
  await expect(diffRows.filter({ hasText: "answer.evidence_k" })).toContainText("5");
  await expect(diffRows.filter({ hasText: "answer.evidence_k" })).toContainText("10");
  await expect(fix.getByText("바꿀 노드: bm25, ans")).toBeVisible();
  const rerun = fix.getByRole("button", { name: "같은 질문으로 다시 평가" });
  await expect(rerun).toBeEnabled();

  await auditDesign(page, "진단·diff (라이트 1440)");
  await axeAudit(page, "진단·diff (라이트 1440)");
  await capture(page, outDir, "failure-diagnosis-light-1440");
  const panel = page.locator("section.card").filter({ has: page.getByRole("heading", { name: "실패 원인 진단" }) });
  await panel.screenshot({ path: path.join(outDir, "failure-diagnosis-panel-light-1440.png") });

  await rerun.click();
  const receipt = page.getByRole("region", { name: "전·후 비교" });
  await expect(receipt).toBeVisible({ timeout: 120_000 });
  await expect(receipt.getByText("좋아짐 1 · 나빠짐 0 · 순변화 +1")).toBeVisible();
  await expect(receipt.getByText("같은 질문 1개를 실제로 다시 평가한 결과예요. 외부로 보낸 요청은 없어요.")).toBeVisible();
  await expect(receipt.locator(".failure-receipt__side").filter({ hasText: "이전" })).toContainText("통과 0 · 실패 1");
  await expect(receipt.locator(".failure-receipt__side").filter({ hasText: "이후" })).toContainText("통과 1 · 실패 0");
  const missTag = receipt.locator(".failure-receipt__tag").filter({ hasText: "검색 누락" });
  await expect(missTag).toContainText("1 → 0 (-1)");
  await expect(missTag).toContainText("해결 1 · 유지 0 · 빠짐 0 · 들어옴 0 · 새 실패 0");
  await expect(receipt.getByText("좋아진 문항")).toBeVisible();
  await expect(receipt.getByRole("link", { name: "새 평가 보기" })).toBeVisible();

  await auditDesign(page, "영수증 (라이트 1440)");
  await axeAudit(page, "영수증 (라이트 1440)");
  await capture(page, outDir, "failure-receipt-light-1440");
  await panel.screenshot({ path: path.join(outDir, "failure-receipt-panel-light-1440.png") });

  // 모바일 폭에서도 카드·표·영수증이 넘치지 않는지 확인한다.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await auditDesign(page, "영수증 (라이트 390)");
  await capture(page, outDir, "failure-receipt-light-390");
  await panel.screenshot({ path: path.join(outDir, "failure-receipt-panel-light-390.png") });

  // 다크 테마: 사이드바 토글로 바꾸고 새로고침해도 최근 재실행 영수증이 자동으로 다시 보인다.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("radio", { name: "다크 모드" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.getByRole("heading", { name: "실패 원인 진단" })).toBeVisible();
  await expect(page.getByRole("region", { name: "전·후 비교" })).toBeVisible({ timeout: 30_000 });
  await auditDesign(page, "영수증 (다크 1440)");
  await axeAudit(page, "영수증 (다크 1440)");
  await capture(page, outDir, "failure-receipt-dark-1440");
  await panel.screenshot({ path: path.join(outDir, "failure-receipt-panel-dark-1440.png") });

  // 영문 모드: 새 4태그·프리셋·영수증 문구가 영어로 나온다.
  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.getByRole("heading", { name: "Failure diagnosis" })).toBeVisible();
  const enCounts = page.getByRole("group", { name: "Failures by cause" });
  await expect(enCounts.locator(".failure-tag").filter({ hasText: "Missed by search" })).toContainText("1");
  await expect(enCounts.locator(".failure-tag").filter({ hasText: "Misread table" })).toBeVisible();
  await expect(enCounts.locator(".failure-tag").filter({ hasText: "Answered without evidence" })).toBeVisible();
  await expect(enCounts.locator(".failure-tag").filter({ hasText: "Threshold too strict" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Before and after" })).toBeVisible({ timeout: 30_000 });
  await capture(page, outDir, "failure-receipt-en-1440");
  await page.getByRole("radio", { name: "KO" }).click();
  await page.getByRole("radio", { name: "라이트 모드" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("기본 구성: 효과 없는 수정과 모델이 없는 수정은 이유를 보여 주고, 영어 화면에 한글이 남지 않는다", async ({ page }) => {
  const api = page.request;
  const base = `/api/v1/projects/${pid}`;
  const draft = (await (await api.get(`${base}/pipelines/default/draft`)).json()).data;
  const spec = draft.spec;
  for (const node of spec.nodes) if (node.type === "retrieve.bm25") node.params = { k: 20 };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  const vid = (await (await api.post(`${base}/pipelines/default/versions`, { data: { note: "기본 k=20" } })).json()).data.id;
  const did = (await (await api.post(`${base}/datasets`, { data: { name: "함정" } })).json()).data.id;
  const text = "question,answerable,type,gold_doc,gold_quote\n연차 휴가를 다른 직원에게 줄 수 있나요?,false,fact,,\n사내 카페 영업 시간은 언제인가요?,true,fact,휴가.md,직원은 매년 15일의 연차 유급휴가를 받는다.\n";
  await api.post(`${base}/datasets/${did}:import`, { data: { format: "csv", text } });
  for (const c of (await (await api.get(`${base}/datasets/${did}/cases`)).json()).data) {
    await api.patch(`${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  const eid = (await (await api.post(`${base}/evaluations`, { data: { dataset_id: did, version_id: vid, mode: "answer", k: 5 } })).json()).data.evaluation_id;
  await expect
    .poll(async () => (await (await api.get(`${base}/evaluations/${eid}`)).json()).data.ended_at, { timeout: 120_000 })
    .toBeTruthy();

  await page.goto(`/projects/${pid}/evaluations/${eid}`);
  const panel = page.locator("section.card").filter({ has: page.getByRole("heading", { name: "실패 원인 진단" }) });
  await expect(panel.getByText("지금 구성에서는 후보를 더 찾아도 상위 결과가 바뀌지 않아요.")).toBeVisible({ timeout: 30_000 });
  await expect(panel.getByText("Reader Gate 모델이 필요해요.")).toBeVisible();
  await expect(panel.getByRole("button", { name: "같은 질문으로 다시 평가" })).toHaveCount(0);
  await page.getByRole("radio", { name: "EN" }).click();
  const english = page.locator("section.card").filter({ has: page.getByRole("heading", { name: "Failure diagnosis" }) });
  await expect(english.getByText("Answered without evidence").first()).toBeVisible();
  expect(await english.innerText()).not.toMatch(/[가-힣]/);
  await axeAudit(page, "효과 없는 수정 안내 (EN)");
  await page.getByRole("radio", { name: "KO" }).click();
});
