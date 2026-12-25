import AxeBuilder from "@axe-core/playwright";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// v6.1 실기능 수직 슬라이스: 실측 5단계 ms 타임라인 · QUOTE VERIFIED 인용 카드 · Evidence DNA 영수증 · 사람 검토 보류/함정 배지.
// 실제 백엔드(유료 호출 없음, xlsx는 수식 계산값 미검증 셀 1개 포함)로 돈다.
const WIDTHS = [1280, 1440, 1920] as const;
const XLSX_B64 = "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";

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
    return {
      accent,
      radios: document.querySelectorAll('input[type="radio"]').length,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
  expect(res.accent, `${label} 좌/상단 컬러 강조선`).toEqual([]);
  expect(res.radios, `${label} 라디오 원`).toBe(0);
  expect(res.overflow, `${label} 가로 넘침`).toBeLessThanOrEqual(0);
}

async function axeAudit(page: Page, label: string) {
  const result = await new AxeBuilder({ page }).analyze();
  const bad = result.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${label}: ${v.id} (${v.nodes.length})`)).toEqual([]);
}

async function capture(page: Page, dir: string, name: string, theme: string, width: number, full = true) {
  await page.setViewportSize({ width, height: 900 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(dir, `${name}-${theme}-${width}.png`), fullPage: full });
}


async function fontAudit(page: Page, label: string) {
  const fonts = await page.evaluate(async () => {
    const samples: [string, string][] = [
      ['600 11px "Inter Variable"', "QUOTE VERIFIED"],
      ['600 13px "Pretendard Variable"', "\ud55c\uae00 \uae00\uaf74 \uac00\ub098\ub2e4"],
      ['500 12px "JetBrains Mono Variable"', "12.5 ms"],
    ];
    await Promise.all(samples.map(([font, text]) => document.fonts.load(font, text)));
    await document.fonts.ready;
    const faces = [...document.fonts];
    const loaded = [...new Set(faces.filter((f) => f.status === "loaded").map((f) => f.family.replace(/["']/g, "")))];
    const cs = (sel: string) => { const el = document.querySelector(sel); return el ? getComputedStyle(el).fontFamily : ""; };
    const probe = (text: string, family: string) => document.fonts.check(`13px "${family}"`, text);
    return {
      loaded,
      body: cs("body"),
      mono: cs(".mono"),
      checkInter: probe("QUOTE VERIFIED", "Inter Variable"),
      checkPretendard: probe("\ud55c\uae00 \uae00\uaf74 \uac00\ub098\ub2e4", "Pretendard Variable"),
      checkMono: probe("12.5 ms", "JetBrains Mono Variable"),
    };
  });
  expect(fonts.loaded, `${label} \ub85c\ub4dc\ub41c \uc6f9\ud3f0\ud2b8`).toEqual(expect.arrayContaining(["Inter Variable", "Pretendard Variable", "JetBrains Mono Variable"]));
  expect(fonts.body.startsWith('"Inter Variable"'), `${label} body font-family: ${fonts.body}`).toBe(true);
  expect(fonts.body).toContain("Pretendard Variable");
  expect(fonts.mono.startsWith('"JetBrains Mono Variable"'), `${label} mono font-family: ${fonts.mono}`).toBe(true);
  expect(fonts.checkInter && fonts.checkPretendard && fonts.checkMono, `${label} document.fonts.check inter=${fonts.checkInter} pretendard=${fonts.checkPretendard} mono=${fonts.checkMono}`).toBe(true);
}

type BarItem = { tag: string; text: string; top: number; height: number; center: number };
async function controlBarAudit(page: Page) {
  const items = await page.evaluate(() => {
    const bar = document.querySelector(".control-bar");
    if (!bar) return [] as BarItem[];
    return [...bar.querySelectorAll("select, .btn, .checkbox")].map((el) => {
      const r = el.getBoundingClientRect();
      return { tag: el.tagName.toLowerCase(), text: (el.textContent || "").trim().slice(0, 20), top: r.top, height: r.height, center: r.top + r.height / 2 };
    });
  });
  expect(items.length).toBeGreaterThanOrEqual(5);
  const heights = items.map((i) => i.height);
  const centers = items.map((i) => i.center);
  console.log("CONTROL_BAR", JSON.stringify(items));
  expect(Math.max(...heights) - Math.min(...heights), "control heights " + heights.join(",")).toBeLessThanOrEqual(0.5);
  expect(Math.max(...centers) - Math.min(...centers), "control centers " + centers.join(",")).toBeLessThanOrEqual(0.5);
  return items;
}

test.describe.configure({ mode: "serial", timeout: 180_000 });
let pid = "";
let eid = "";

test("준비: 문서(수식 미검증 xlsx 포함)·스냅샷·추출형 구성·색인·평가셋·평가", async ({ page }) => {
  test.setTimeout(180_000);
  const api = page.request;
  pid = (await (await api.post("/api/v1/projects", { data: { name: "v6.1 영수증 E2E", template_id: "builtin-hybrid" } })).json()).data.id;
  const docs: Record<string, string> = {
    "휴가.md": "# 휴가\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 신청\n연차는 하루 전까지 신청한다.",
    "출장.md": "# 출장비\n출장비는 실비로 정산한다.",
  };
  for (const [name, text] of Object.entries(docs)) {
    await api.post(`/api/v1/projects/${pid}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } });
  }
  await api.post(`/api/v1/projects/${pid}/sources`, { multipart: { files: { name: "표.xlsx", mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", buffer: Buffer.from(XLSX_B64, "base64") } } });
  await expect.poll(async () => {
    const r = await api.get(`/api/v1/projects/${pid}/sources`);
    if (!r.ok()) return false;
    const list = (await r.json()).data as { status: string }[];
    return list.length === 3 && list.every((d) => d.status === "parsed");
  }, { timeout: 90_000 }).toBe(true);
  await api.post(`/api/v1/projects/${pid}/snapshots`, { data: { chunk_config: { max_chars: 200 } } });
  await expect.poll(async () => (await (await api.get(`/api/v1/projects/${pid}/snapshots`)).json()).data.length, { timeout: 60_000 }).toBe(1);
  const draft = (await (await api.get(`/api/v1/projects/${pid}/pipelines/default/draft`)).json()).data;
  const spec = draft.spec;
  spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  spec.edges.push(["q", "ans"], ["fuse", "ans"]);
  spec.lanes.online.push("ans");
  for (const n of spec.nodes) if (n.type === "index.dense") n.params.embedder = "hash";
  expect((await api.put(`/api/v1/projects/${pid}/pipelines/default/draft`, { data: spec, headers: { "If-Match": String(draft.etag) } })).ok()).toBe(true);
  await api.post(`/api/v1/projects/${pid}/indexes`, { data: {} });
  await expect.poll(async () => {
    const jobs = (await (await api.get(`/api/v1/projects/${pid}/jobs`)).json()).data as { kind: string; status: string }[];
    return jobs.find((j) => j.kind === "index.build")?.status;
  }, { timeout: 90_000 }).toBe("succeeded");
  const vid = (await (await api.post(`/api/v1/projects/${pid}/pipelines/default/versions`, { data: { note: "v6.1" } })).json()).data.id;
  await api.post(`/api/v1/projects/${pid}/pipelines/default/versions/${vid}:activate`);

  const did = (await (await api.post(`/api/v1/projects/${pid}/datasets`, { data: { name: "영수증 기준" } })).json()).data.id;
  const csv =
    "question,answerable,type,gold_doc,gold_quote\n" +
    "연차 휴가는 1년에 며칠인가요?,true,fact,휴가.md,직원은 매년 15일의 연차 유급휴가를 받는다.\n" +
    "숙박 금액은 얼마인가요?,true,table,표.xlsx,숙박\n" +
    "회사 주차장 요금은 얼마인가요?,false,unanswerable,,\n";
  const imp = (await (await api.post(`/api/v1/projects/${pid}/datasets/${did}:import`, { data: { format: "csv", text: csv } })).json()).data;
  expect(imp.added).toBe(3);
  for (const c of (await (await api.get(`/api/v1/projects/${pid}/datasets/${did}/cases`)).json()).data) {
    await api.patch(`/api/v1/projects/${pid}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  const created = await api.post(`/api/v1/projects/${pid}/evaluations`, { data: { dataset_id: did, version_id: vid, mode: "answer", k: 5 } });
  expect(created.status()).toBe(202);
  eid = (await created.json()).data.evaluation_id;
  await expect.poll(async () => {
    const s = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${eid}`)).json()).data;
    return s.executed === s.total ? "done" : `${s.executed}/${s.total}`;
  }, { timeout: 120_000 }).toBe("done");
  const summary = (await (await api.get(`/api/v1/projects/${pid}/evaluations/${eid}`)).json()).data;
  expect(summary.evidence_receipt.cases).toBe(3);
  expect(summary.evidence_receipt.traps).toEqual({ total: 1, abstained: 1 });
  expect(summary.evidence_receipt.quote.verified).toBe(2);
  expect(summary.evidence_receipt.human_review.low_confidence_cells).toBe(1);
  expect(summary.evidence_receipt.unverified_cells_used_in_answer).toBe(0);
});

test("Playground: 5단계 실측 ms 타임라인 · QUOTE VERIFIED 인용 카드 · Evidence DNA · 사람 검토 보류", async ({ page }, info) => {
  const outDir = process.env.PR18_SHOTS_DIR || path.join(info.outputDir, "pr18-shots");
  await mkdir(outDir, { recursive: true });
  await page.goto(`/projects/${pid}/playground`);
  await page.evaluate(() => window.localStorage.setItem("rag-studio-theme", "light"));
  await page.reload();
  await page.getByLabel("질문", { exact: true }).fill("숙박 금액은 얼마인가요?");
  await page.getByRole("button", { name: "실행", exact: true }).click();
  await expect(page.getByText("근거 있음")).toBeVisible({ timeout: 30_000 });

  const timeline = page.getByLabel("단계별 시간");
  await expect(timeline).toBeVisible();
  const steps = timeline.locator("li");
  await expect(steps).toHaveCount(5);
  for (const label of ["검색", "재순위", "독해 게이트", "인용 검증", "정리"]) await expect(steps.filter({ hasText: label })).toHaveCount(1);
  await expect(steps.nth(2)).toContainText("—"); // 독해 게이트는 기본 꺼짐 → 0이 아니라 미측정
  await expect(steps.nth(0)).toContainText("ms");
  await expect(steps.nth(3)).toContainText("ms");
  await expect(steps.nth(4)).toContainText("ms");
  await expect(steps.nth(0).locator(".stage-timeline__fill")).toHaveCount(1);
  await expect(steps.nth(2).locator(".stage-timeline__fill")).toHaveCount(0);

  const quotes = page.getByLabel("인용");
  await expect(quotes.getByText("QUOTE VERIFIED").first()).toBeVisible();
  await expect(quotes.getByText(/원문 \d+–\d+자 일치/).first()).toBeVisible();
  await expect(quotes.locator(".quote-card__text").first()).toContainText(/숙박|연차|출장/);

  await expect(page.getByText("Evidence DNA 영수증")).toBeVisible();
  const receipt = page.getByLabel("근거 영수증");
  await expect(receipt).toBeVisible();
  await expect(receipt.getByText("QUOTE VERIFIED").first()).toBeVisible();
  await expect(receipt.getByText("사람 검토 보류").first()).toBeVisible();
  await expect(receipt.getByText("저신뢰·미검증 셀")).toBeVisible();
  await expect(receipt.getByText("셀 1개")).toBeVisible();
  await expect(receipt.getByText("0 / 0")).toBeVisible();
  await expect(receipt.getByText("0원")).toBeVisible();
  await expect(page.getByText("사람 검토 보류 1")).toBeVisible();
  // 수식 계산값 미검증 셀(식비 행)은 답에 쓰이지 않는다 — 답은 검증된 리터럴 셀(숙박 120000)만 인용한다.
  await expect(page.locator(".answer")).toContainText("120000");
  await expect(page.locator(".answer")).not.toContainText("식비");

  await fontAudit(page, "playground");
  const barItems = await controlBarAudit(page);
  expect(barItems.every((i) => Math.abs(i.height - 40) < 0.01), "control height 40 " + barItems.map((i) => i.height).join(",")).toBe(true);
  await axeAudit(page, "playground");
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    await auditDesign(page, `playground ${w}`);
  }
  await capture(page, outDir, "playground-receipt", "light", 1440);

  // 다크 테마에서도 같은 실데이터를 렌더한다.
  await page.getByRole("radio", { name: "다크 모드" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await auditDesign(page, "playground dark");
  await capture(page, outDir, "playground-receipt", "dark", 1440);
  await page.getByRole("radio", { name: "라이트 모드" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("평가 리포트: Evidence DNA 영수증 · 함정 질문/사람 검토 보류 배지", async ({ page }, info) => {
  const outDir = process.env.PR18_SHOTS_DIR || path.join(info.outputDir, "pr18-shots");
  await mkdir(outDir, { recursive: true });
  await page.goto(`/projects/${pid}/evaluations/${eid}`);
  await expect(page.getByRole("heading", { name: "평가 결과" })).toBeVisible();
  const card = page.locator(".report__side .card").filter({ hasText: "Evidence DNA 영수증" });
  await expect(card).toBeVisible();
  await expect(card.getByText("QUOTE VERIFIED")).toBeVisible();
  await expect(card.getByText("2 / 3문항")).toBeVisible();
  await expect(card.getByText("함정 질문")).toBeVisible();
  await expect(card.getByText("1 / 1 보류")).toBeVisible();
  await expect(card.getByText("켬 0")).toHaveCount(0);
  await expect(card.getByText("꺼짐")).toBeVisible();
  await expect(card.getByText("1문항")).toBeVisible();
  await expect(card.getByText("저신뢰·미검증 셀 1개 · 답변에 쓴 미검증 셀 0개")).toBeVisible();
  await expect(card.getByText("0원")).toBeVisible();

  // 문항 표(전체)에서 함정 질문·사람 검토 보류 배지를 확인한다.
  await page.getByRole("radio", { name: /전체 3/ }).click();
  const table = page.locator("#report-cases").locator("xpath=following-sibling::section[1]");
  await expect(table.getByText("함정 질문 · 답 없음")).toBeVisible();
  await expect(table.getByText("사람 검토 보류 1")).toBeVisible();

  await fontAudit(page, "evaluation report");
  await axeAudit(page, "evaluation report");
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    await auditDesign(page, `evaluation ${w}`);
  }
  const share = page.locator(".card").filter({ hasText: "내보내기와 여러 명의 평가" });
  const file = share.locator("#crowd-file");
  await expect(file).toHaveAttribute("type", "file");
  await expect(share.getByRole("button", { name: "TSV 파일 선택" })).toBeVisible();
  await expect(share.getByText("선택된 파일 없음")).toBeVisible();
  const nativeFileBox = await file.evaluate((el) => { const r = el.getBoundingClientRect(); return { w: r.width, h: r.height }; });
  expect(nativeFileBox.w).toBeLessThanOrEqual(1); // 생짜 파일 입력은 보이지 않게 숨긴다(sr-only)
  const cols = await page.evaluate(() => {
    const grid = document.querySelector(".share-grid");
    if (!grid) return null;
    const cols = [...grid.querySelectorAll(".share-col")].map((el) => el.getBoundingClientRect());
    return { tops: cols.map((c) => c.top), heads: [...grid.querySelectorAll(".share-col > strong")].map((el) => el.getBoundingClientRect().top) };
  });
  expect(cols).not.toBeNull();
  expect(Math.abs(cols!.tops[0] - cols!.tops[1])).toBeLessThanOrEqual(0.5);
  expect(Math.abs(cols!.heads[0] - cols!.heads[1])).toBeLessThanOrEqual(0.5);
  // 접힌 아코디언 카드 2개: 위·아래 패딩 대칭 + 제목/버튼 헤더 수직 중앙.
  const folded = await page.evaluate(() => {
    const titles = ["프로젝트별 종합 평가 기준", "사용자 채점 기준 대조"];
    return [...document.querySelectorAll(".card")]
      .filter((c) => titles.some((t) => (c.querySelector(".card__title")?.textContent ?? "").includes(t)))
      .map((c) => {
        const cs = getComputedStyle(c);
        const r = c.getBoundingClientRect();
        const head = c.querySelector(".card__head") as HTMLElement;
        const hr = head.getBoundingClientRect();
        const btn = head.querySelector("button") as HTMLElement | null;
        const br = btn ? btn.getBoundingClientRect() : null;
        return {
          title: c.querySelector(".card__title")?.textContent ?? "",
          paddingTop: parseFloat(cs.paddingTop),
          paddingBottom: parseFloat(cs.paddingBottom),
          topGap: hr.top - r.top,
          bottomGap: r.bottom - hr.bottom,
          headAlign: getComputedStyle(head).alignItems,
          headMarginBottom: parseFloat(getComputedStyle(head).marginBottom),
          children: c.children.length,
          btnCenterOffset: br ? Math.abs((br.top + br.height / 2) - (hr.top + hr.height / 2)) : null,
        };
      });
  });
  console.log("FOLDED_CARDS", JSON.stringify(folded));
  expect(folded.length).toBe(2);
  for (const c of folded) {
    expect(Math.abs(c.paddingTop - c.paddingBottom), `${c.title} padding ${c.paddingTop}/${c.paddingBottom}`).toBeLessThanOrEqual(0.01);
    expect(Math.abs(c.topGap - c.bottomGap), `${c.title} top/bottom gap ${c.topGap}/${c.bottomGap}`).toBeLessThanOrEqual(0.5);
    expect(c.headAlign, `${c.title} align-items`).toBe("center");
    expect(c.headMarginBottom, `${c.title} head margin-bottom`).toBe(0);
    expect(c.children, `${c.title} folded children`).toBe(1);
    expect(c.btnCenterOffset ?? 0, `${c.title} button center`).toBeLessThanOrEqual(0.5);
  }
  await capture(page, outDir, "eval-receipt", "light", 1440);
  await page.getByRole("radio", { name: "다크 모드" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await auditDesign(page, "evaluation dark");
  await capture(page, outDir, "eval-receipt", "dark", 1440);
  await page.getByRole("radio", { name: "라이트 모드" }).click();

  // 실패 분석(문항 상세)에서도 같은 영수증·인용 대조를 보여 준다.
  const cases = (await (await page.request.get(`/api/v1/projects/${pid}/evaluations/${eid}/cases`)).json()).data as { id: string; seq: number }[];
  const tableRow = table.locator("tr").filter({ hasText: "함정 질문 · 답 없음" }).getByRole("link");
  await tableRow.click();
  await expect(page.getByRole("heading", { name: /회사 주차장/ })).toBeVisible();
  await expect(page.getByText("함정 질문 · 답 없음").first()).toBeVisible();
  const detailReceipt = page.locator(".card").filter({ hasText: "Evidence DNA 영수증" });
  await expect(detailReceipt).toBeVisible();
  await expect(detailReceipt.getByLabel("단계별 시간")).toBeVisible();
  await expect(detailReceipt.getByText("보류", { exact: true }).first()).toBeVisible();
  await auditDesign(page, "failure case");
  await axeAudit(page, "failure case");
  expect(cases.length).toBe(3);
});
