import AxeBuilder from "@axe-core/playwright";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// v6.2 비주얼·UX 라이팅·반응형 감사: 1440 / 1280 / 1024 / 768 / 640 / 390px에서
// 핵심 화면(온보딩·Builder·평가 리포트(실패 진단 카드 포함)·Playground)의
// 문서·카드 가로 넘침 0건, 좌/상단 컬러 강조선 0건, axe serious/critical 0건을 확인한다.
// 검수용 스크린샷은 V62_SHOTS_DIR가 있을 때만 그 폴더에 저장한다.
const WIDTHS = [1440, 1280, 1024, 768, 640, 390] as const;
const LANG_KEY = "rag-studio.lang";

async function audit(page: Page, label: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  await expect(page.locator("main .spinner")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  const res = await page.evaluate(() => {
    const vw = window.innerWidth;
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
      if (cs.borderLeftStyle !== "none" && parseFloat(cs.borderLeftWidth) >= 2 && sat(cs.borderLeftColor) > 12) accent.push(`left:${String(el.className).slice(0, 48)}`);
      if (cs.borderTopStyle !== "none" && parseFloat(cs.borderTopWidth) >= 2 && sat(cs.borderTopColor) > 12) accent.push(`top:${String(el.className).slice(0, 48)}`);
    }
    const overflowingCards: string[] = [];
    for (const card of document.querySelectorAll("main .card")) {
      const r = card.getBoundingClientRect();
      if (r.width === 0) continue;
      if (card.scrollWidth - card.clientWidth > 1) overflowingCards.push(String(card.className).slice(0, 48));
    }
    const scrollers = document.querySelectorAll("main .table-scroll").length;
    // 실패 진단 4태그 칩의 라벨이 칩 밖으로 잘리지 않는지 확인한다.
    const clippedChips: string[] = [];
    for (const tag of document.querySelectorAll(".failure-tag")) {
      const badge = tag.querySelector(".badge") as HTMLElement | null;
      if (!badge) continue;
      if (badge.scrollWidth - badge.clientWidth > 1 || tag.scrollWidth - tag.clientWidth > 1) clippedChips.push(badge.textContent ?? "");
    }
    return {
      clippedChips,
      docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      vw,
      accent: accent.slice(0, 6),
      overflowingCards: overflowingCards.slice(0, 6),
      // 생짜 file input은 새 진단 카드 안에서만 확인한다(앱의 다른 업로드 위젯은 각자 규칙을 따른다).
      fileInputs: (document.querySelector(".failure-tags")?.closest("section.card") ?? document.querySelector("main"))!.querySelectorAll('input[type="file"]').length,
      scrollers,
    };
  });
  expect(res.docOverflow, `${label} 문서 가로 넘침`).toBeLessThanOrEqual(0);
  expect(res.accent, `${label} 좌/상단 컬러 강조선`).toEqual([]);
  expect(res.overflowingCards, `${label} 카드 가로 넘침`).toEqual([]);
  expect(res.fileInputs, `${label} 생짜 file input`).toBe(0);
  expect(res.clippedChips, `${label} 4태그 칩 라벨 잘림`).toEqual([]);
  const axe = await new AxeBuilder({ page }).analyze();
  const bad = axe.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${label}: ${v.id} (${v.nodes.length}) ${v.nodes.slice(0, 2).map((n) => n.target.join(" ")).join(" | ")}: ${(v.nodes[0]?.failureSummary ?? "").replace(/\n/g, " ").slice(0, 160)}`), label + " 접근성").toEqual([]);
}

async function capture(page: Page, dir: string | null, name: string, fullPage = false) {
  if (!dir) return;
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(120);
  await page.screenshot({ path: path.join(dir, `${name}.png`), fullPage });
}

test.describe.configure({ mode: "serial", timeout: 300_000 });
let pid = "";
let eid = "";
let shotsDir: string | null = null;

test("준비: 검색 누락이 있는 평가(실패 원인 진단 카드 포함)를 만든다", async ({ page }) => {
  shotsDir = process.env.V62_SHOTS_DIR ? path.join(process.env.V62_SHOTS_DIR) : null;
  if (shotsDir) await mkdir(shotsDir, { recursive: true });
  const api = page.request;
  pid = (await (await api.post("/api/v1/projects", { data: { name: "v6.2 반응형 감사" } })).json()).data.id;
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
  expect((await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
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
  eid = (await created.json()).data.evaluation_id;
  await expect
    .poll(async () => {
      const s = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${eid}`)).json()).data;
      return s.executed === s.total && s.ended_at ? "done" : `${s.executed}/${s.total}`;
    }, { timeout: 120_000 })
    .toBe("done");
  const summary = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${eid}`)).json()).data;
  expect(summary.metrics.recall.value).toBe(0);
});

test("5개 폭(1440/1024/768/640/390)에서 핵심 화면 가로 넘침 0·강조선 0·axe 통과 + 검수 스크린샷", async ({ page }) => {
  const screens: { key: string; url: string }[] = [
    { key: "onboarding", url: "/" },
    { key: "project-home", url: `/projects/${pid}` },
    { key: "builder", url: `/projects/${pid}/builder` },
    { key: "playground", url: `/projects/${pid}/playground` },
    { key: "eval-report", url: `/projects/${pid}/evaluations/${eid}` },
  ];
  await page.request.patch("/api/v1/settings/general", { data: { theme: "light" } });
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    for (const screen of screens) {
      await page.goto(screen.url, { waitUntil: "domcontentloaded" });
      await page.evaluate((lang) => window.localStorage.setItem(lang, "ko"), LANG_KEY);
      await page.reload({ waitUntil: "domcontentloaded" });
      await expect(page.locator("main h1")).toBeVisible();
      if (screen.key === "eval-report") await expect(page.getByRole("heading", { name: "실패 원인 진단" })).toBeVisible();
      await audit(page, `${screen.key} ${width}px`);
      if (screen.key === "eval-report") {
        // 실패 4태그 진단 카드 안의 표도 카드 밖으로 넘치지 않는다.
        const overflow = await page.evaluate(() => {
          const panel = document.querySelector(".failure-tags")?.closest("section.card") as HTMLElement | null;
          return panel ? panel.scrollWidth - panel.clientWidth : 0;
        });
        expect(overflow, `eval-report ${width}px 진단 카드 넘침`).toBeLessThanOrEqual(0);
      }
      if (width === 1440 || width === 1024 || width === 768 || width === 390) {
        await capture(page, shotsDir, `${screen.key}-light-${width}`, screen.key !== "builder");
      }
    }
  }
  // 다크 테마 1440: Builder·Playground·평가 리포트.
  await page.request.patch("/api/v1/settings/general", { data: { theme: "dark" } });
  await page.setViewportSize({ width: 1440, height: 900 });
  for (const screen of screens.filter((s) => ["builder", "playground", "eval-report"].includes(s.key))) {
    await page.goto(screen.url, { waitUntil: "domcontentloaded" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator("main h1")).toBeVisible();
    await audit(page, `${screen.key} dark 1440px`);
    await capture(page, shotsDir, `${screen.key}-dark-1440`, screen.key !== "builder");
  }
  await page.request.patch("/api/v1/settings/general", { data: { theme: "light" } });
});

test("태블릿·폰 메뉴 드로어: ≤768px에서 오프캔버스로 열고 고르면 닫힌다 · 영문 스크린샷", async ({ page }) => {
  await page.request.patch("/api/v1/settings/general", { data: { theme: "light" } });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/projects/${pid}/builder`, { waitUntil: "domcontentloaded" });
  await page.evaluate((lang) => window.localStorage.setItem(lang, "ko"), LANG_KEY);
  await page.reload({ waitUntil: "domcontentloaded" });
  const sidebar = page.locator("#app-sidebar");
  // 폰 폭에서는 사이드바가 화면 밖에 있다.
  await expect(sidebar).not.toBeInViewport();
  const menu = page.getByRole("button", { name: "메뉴 열기" });
  await expect(menu).toBeVisible();
  await menu.click();
  await expect(page.getByRole("button", { name: "메뉴 닫기" })).toHaveAttribute("aria-expanded", "true");
  await expect(sidebar).toBeInViewport();
  // 메뉴에서 다른 화면을 고르면 드로어가 닫힌다.
  await sidebar.getByRole("link", { name: "자료", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/projects/${pid}/sources$`));
  await expect(sidebar).not.toBeInViewport();
  // Escape로도 닫힌다.
  await page.getByRole("button", { name: "메뉴 열기" }).click();
  await expect(sidebar).toBeInViewport();
  await page.keyboard.press("Escape");
  await expect(sidebar).not.toBeInViewport();

  // 768px에서도 같은 드로어를 쓴다.
  await page.setViewportSize({ width: 768, height: 900 });
  await page.goto(`/projects/${pid}`, { waitUntil: "domcontentloaded" });
  await expect(sidebar).not.toBeInViewport();
  await page.getByRole("button", { name: "메뉴 열기" }).click();
  await expect(sidebar).toBeInViewport();
  await page.keyboard.press("Escape");

  // 1024px에서는 사이드바가 항상 보이고 메뉴 버튼은 숨는다.
  await page.setViewportSize({ width: 1024, height: 900 });
  await page.goto(`/projects/${pid}`, { waitUntil: "domcontentloaded" });
  await expect(sidebar).toBeInViewport();
  await expect(page.getByRole("button", { name: "메뉴 열기" })).toBeHidden();

  // 영어 화면(Linear/Stripe 문구) 검수용 캡처: 평가 리포트 1440px.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/projects/${pid}/evaluations/${eid}`, { waitUntil: "domcontentloaded" });
  await page.getByRole("radio", { name: "EN" }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.getByRole("heading", { name: "Evaluation results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Failure diagnosis" })).toBeVisible();
  await audit(page, "eval-report en 1440px");
  await capture(page, shotsDir, "eval-report-en-1440", true);
  await page.getByRole("radio", { name: "KO" }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "ko");
});
