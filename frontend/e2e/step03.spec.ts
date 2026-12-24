import { fileURLToPath } from "node:url";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// STEP 03 화면: P02 자료·처리 상태 / P03 Split View / P18 실행 이력 / P18-E 실패 상세 — 실제 백엔드
const WIDTHS = [1280, 1440, 1920] as const;
const SHOTS = "../docs/screenshots/step03";

/** 손으로 만든 최소 PDF(2쪽, 텍스트 층 있음). xref 오프셋을 계산한다. */
function makePdf(pages: string[]): Buffer {
  const objs: string[] = [];
  const kids = pages.map((_, i) => `${3 + i * 2} 0 R`).join(" ");
  objs.push("<< /Type /Catalog /Pages 2 0 R >>");
  objs.push(`<< /Type /Pages /Kids [${kids}] /Count ${pages.length} >>`);
  const fontId = 3 + pages.length * 2;
  pages.forEach((text, i) => {
    const content = `BT /F1 14 Tf 72 720 Td (${text}) Tj ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${4 + i * 2} 0 R /Resources << /Font << /F1 ${fontId} 0 R >> >> >>`);
    objs.push(`<< /Length ${content.length} >>\nstream\n${content}\nendstream`);
  });
  objs.push("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>");
  let out = "%PDF-1.4\n";
  const offsets: number[] = [];
  objs.forEach((o, i) => {
    offsets.push(out.length);
    out += `${i + 1} 0 obj\n${o}\nendobj\n`;
  });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n \n`).join("")}`;
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}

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

test.describe.configure({ mode: "serial" });
let pid = "";

test("P02: 업로드 → 처리 → 확인 필요 → 스냅샷", async ({ page }) => {
  const r = await page.request.post("/api/v1/projects", { data: { name: "STEP 03 E2E" } });
  pid = (await r.json()).data.id;
  await page.goto(`/projects/${pid}/sources`);
  await expect(page.getByText("아직 자료가 없어요")).toBeVisible();
  const md = "# 휴가 규정\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 이월\n사용하지 못한 연차는 이월하지 않는다.";
  await page.getByLabel("자료 파일 선택").setInputFiles([
    { name: "휴가.md", mimeType: "text/markdown", buffer: Buffer.from(md) },
    { name: "휴가_사본.md", mimeType: "text/markdown", buffer: Buffer.from(md + "\n\n") },
    { name: "policy.pdf", mimeType: "application/pdf", buffer: makePdf(["Vacation policy page one", "Travel policy page two"]) },
    { name: "broken.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nbroken body without objects") },
    { name: "fake.pdf", mimeType: "application/pdf", buffer: Buffer.from("plain text pretending") },
  ]);
  await expect(page.getByText(/4개를 올렸어요/)).toBeVisible();
  await expect(page.getByText(/1개는 올리지 못했어요: fake.pdf/)).toBeVisible();
  await expect(page.getByText(/처리 중 0개/)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(/확인 필요 \d+건/).first()).toBeVisible();
  await expect(page.getByText(/와 내용이 같아요/)).toBeVisible();
  await expect(page.getByText(/파싱하지 못했어요/)).toBeVisible();
  await axeCritical(page, "P02");
  await shots(page, "P02");
  await page.getByRole("button", { name: "스냅샷 1 만들기" }).click();
  await expect(page.getByText(/최근 스냅샷 1 · 청크 \d+개 · 제외 1개/)).toBeVisible({ timeout: 20_000 });
});

test("P03: 청크를 누르면 원문 범위가 강조되고, 쪽을 넘기며 원본 PDF를 본다", async ({ page }) => {
  const docs = (await (await page.request.get(`/api/v1/projects/${pid}/sources`)).json()).data;
  const md = docs.find((d: { name: string }) => d.name === "휴가.md");
  await page.goto(`/projects/${pid}/sources/${md.id}/review`);
  const first = page.getByRole("button", { name: /#1/ }).first();
  await first.click();
  await expect(page.locator("mark.evidence").first()).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await expect(page.locator(".chunk.is-selected")).toHaveCount(1);
  await axeCritical(page, "P03");
  await shots(page, "P03");
  const pdf = docs.find((d: { name: string }) => d.name === "policy.pdf");
  await page.goto(`/projects/${pid}/sources/${pdf.id}/review`);
  await expect(page.getByText("PDF 쪽 1 / 2")).toBeVisible();
  await expect(page.locator(".source-text").getByText("Vacation policy page one")).toBeVisible();
  await page.getByRole("button", { name: "다음 쪽" }).click();
  await expect(page.getByText("PDF 쪽 2 / 2")).toBeVisible();
  await expect(page.locator(".source-text").getByText("Travel policy page two")).toBeVisible();
  await page.getByRole("radio", { name: "원본 PDF" }).click();
  await expect(page.getByRole("img", { name: "원본 PDF 2쪽" })).toBeVisible();
  await expect(page.getByText("원본 쪽을 그리는 중")).toBeHidden({ timeout: 15_000 });
  await shots(page, "P03-pdf");
});

test("P18·P18-E: 실행 이력과 부분 성공 상세, 새 실행으로 다시", async ({ page }) => {
  await page.goto(`/projects/${pid}/jobs`);
  await expect(page.getByRole("heading", { name: "실행 이력" })).toBeVisible();
  await page.getByRole("button", { name: "자료 처리" }).first().click();
  await expect(page.getByLabel("실패 상세")).toContainText("일부 항목만 처리했어요");
  await expect(page.getByLabel("실패 상세")).toContainText("ITEMS_FAILED");
  await axeCritical(page, "P18-E");
  await shots(page, "P18-E");
  await page.getByRole("button", { name: "새 실행으로 다시" }).click();
  await expect(page.getByText(/새 실행 job_\w+을 시작했어요/)).toBeVisible();
  await expect(page.getByRole("cell", { name: /재시도/ })).toHaveCount(0);
  await shots(page, "P18");
});


test("CSV 자료 직접 계산과 원문 레코드 추적", async ({ page }) => {
  const created = await page.request.post("/api/v1/projects", { data: { name: "CSV 직접 계산 E2E" } });
  expect(created.ok()).toBeTruthy();
  const pid = (await created.json()).data.id as string;
  await page.goto(`/projects/${pid}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles({
    name: "direct-calc.csv", mimeType: "text/csv", buffer: Buffer.from("item,amount\na,0.1\na,0.2\nb,99\n"),
  });
  await page.getByRole("button", { name: "direct-calc.csv", exact: true }).click();
  await expect(page.getByText("표 자료 직접 계산", { exact: true })).toBeVisible();
  await page.getByLabel("계산 방식", { exact: true }).selectOption("sum");
  await page.getByLabel("계산할 열").selectOption("amount");
  await page.getByRole("button", { name: "조건 추가 (0/8)" }).click();
  await page.getByLabel("조건 1 열").selectOption("item");
  await page.getByLabel("조건 값", { exact: true }).fill("a");
  await page.getByRole("button", { name: "직접 계산", exact: true }).click();
  await expect(page.getByText("0.3", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "근거 레코드 번호 보기" }).click();
  await expect(page.getByText("2, 3", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "조건 추가 (1/8)" }).click();
  await page.getByLabel("조건 2 열").selectOption("amount");
  await page.getByLabel("비교 방식", { exact: true }).nth(1).selectOption("gte");
  await page.getByLabel("조건 값", { exact: true }).nth(1).fill("0.2");
  await expect(page.getByText("0.3", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "직접 계산", exact: true }).click();
  await expect(page.getByText("0.2", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "근거 레코드 번호 보기" }).click();
  await expect(page.getByText("3", { exact: true }).last()).toBeVisible();
  await page.getByRole("button", { name: "조건 2 삭제" }).click();
  await expect(page.getByText("0.2", { exact: true })).toHaveCount(0);
});


test("공통 자료 입력 컨트롤의 토큰 크기 및 가로 넘침", async ({ page }) => {
  const response = await page.request.post("/api/v1/projects", { data: { name: "Design foundation audit" } });
  const id = (await response.json()).data.id;
  await page.goto(`/projects/${id}/sources`);
  await expect(page.getByLabel("청킹 방식")).toBeVisible();
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    const result = await page.getByLabel("청킹 방식").evaluate((el) => ({
      actual: getComputedStyle(el).height,
      expected: getComputedStyle(el).getPropertyValue("--control").trim(),
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    }));
    expect(result.actual).toBe(result.expected);
    expect(result.overflow).toBeLessThanOrEqual(0);
  }
});


test("Excel 두 시트 연결 계산과 양쪽 원문 셀 추적", async ({ page }) => {
  const created = await page.request.post("/api/v1/projects", { data: { name: "Excel 연결 계산 E2E" } });
  expect(created.ok()).toBeTruthy();
  const id = (await created.json()).data.id as string;
  await page.goto(`/projects/${id}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles(fileURLToPath(new URL("./fixtures/sheet-join.xlsx", import.meta.url)));
  // 처리 중에는 진행 목록에도 같은 이름의 버튼이 잠깐 보이므로 자료 표의 버튼을 누른다.
  await page.getByRole("cell", { name: "sheet-join.xlsx" }).getByRole("button", { name: "sheet-join.xlsx", exact: true }).click();
  await page.getByLabel("계산할 시트", { exact: true }).selectOption("Sales");
  await page.getByLabel("연결할 시트", { exact: true }).selectOption("Lookup");
  await page.getByLabel("Sales 연결 기준 열", { exact: true }).selectOption("Key");
  await page.getByLabel("Lookup 고유 키 열", { exact: true }).selectOption("Key");
  await page.locator("#join-operation").selectOption("sum");
  await page.locator("#join-value-column").selectOption("left.Amount");
  await page.locator("#join-group-by").selectOption("right.Label");
  await page.getByRole("button", { name: "연결하여 계산", exact: true }).click();
  await expect(page.getByRole("cell", { name: "Retail", exact: true })).toBeVisible();
  await expect(page.getByRole("cell", { name: "30", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "연결 근거 보기" }).click();
  await expect(page.getByRole("cell", { name: "Sales!A2", exact: true })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Sales!A3", exact: true })).toBeVisible();
  await expect(page.getByRole("cell", { name: "Lookup!A2", exact: true })).toHaveCount(2);
  await expect(page.getByText("계산 셀: Sales!B2, Sales!B3", { exact: true })).toBeVisible();
  await axeCritical(page, "Excel join");
});

test("병합·여러 줄 머리글 Excel을 설정대로 읽어 계산하고 SQL로 조회한다", async ({ page }) => {
  const created = await page.request.post("/api/v1/projects", { data: { name: "Merged Excel" } });
  const id = (await created.json()).data.id as string;
  await page.goto(`/projects/${id}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles(fileURLToPath(new URL("./fixtures/merged-report.xlsx", import.meta.url)));
  await page.getByRole("cell", { name: "merged-report.xlsx" }).getByRole("button", { name: "merged-report.xlsx", exact: true }).click();
  await page.getByLabel("계산할 시트", { exact: true }).selectOption("Report");
  // 설정을 고르기 전에는 병합 칸이 있는 시트를 계산하지 않는다.
  await expect(page.getByText(/병합 셀이 있는 시트는 직접 계산하지 않아요/)).toBeVisible();
  await page.getByText("표 읽기 설정", { exact: true }).click();
  await page.getByLabel("병합 칸을 첫 칸의 값으로 채워 읽기").check();
  await expect(page.getByText(/제안: 2행부터 2줄/)).toBeVisible();
  await page.getByLabel("머리글 행 번호 (1~100)").fill("2");
  await page.getByLabel("머리글 줄 수 (1~5)").fill("2");
  await page.getByLabel("마지막 자료 행 (비우면 끝까지)").fill("6");
  await page.locator("#table-operation").selectOption("sum");
  await page.locator("#table-column").selectOption("Staff");
  await page.getByRole("button", { name: "직접 계산", exact: true }).click();
  // 병합된 인원 7은 두 행에 걸쳐 있어도 한 번만 더한다.
  await expect(page.locator("dd").filter({ hasText: /^10$/ })).toBeVisible();
  await page.getByRole("button", { name: "근거 레코드 번호 보기" }).click();
  await expect(page.getByText(/계산 셀: D4, D6/)).toBeVisible();
  await page.getByLabel("SQL 문").fill('SELECT Region, sum("Sales / H1") AS total FROM Report GROUP BY Region ORDER BY Region');
  await page.getByRole("button", { name: "SQL 실행" }).click();
  await expect(page.getByRole("cell", { name: "40", exact: true })).toBeVisible();
  await page.getByText("근거 행", { exact: true }).click();
  await expect(page.getByText("Report 3행: 4, 5, 6")).toBeVisible();
  await page.getByLabel("SQL 문").fill("DROP TABLE Report");
  await page.getByRole("button", { name: "SQL 실행" }).click();
  await expect(page.getByText("조회(SELECT) 문만 실행할 수 있어요")).toBeVisible();
  await axeCritical(page, "Excel options and SQL");
  await page.getByLabel("SQL 문").fill('SELECT Region, sum("Sales / H1") AS total FROM Report GROUP BY Region ORDER BY Region');
  await page.getByRole("button", { name: "SQL 실행" }).click();
  await expect(page.getByRole("cell", { name: "40", exact: true })).toBeVisible();
  await shots(page, "P02-excel");
});

test("PDF를 표·좌표 보존 방식으로 다시 읽으면 검수 화면에 위치가 보인다", async ({ page }) => {
  const created = await page.request.post("/api/v1/projects", { data: { name: "PDF layout" } });
  const id = (await created.json()).data.id as string;
  await page.goto(`/projects/${id}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles({ name: "layout.pdf", mimeType: "application/pdf", buffer: makePdf(["Vacation policy grants fifteen days of paid leave."]) });
  await page.getByRole("cell", { name: "layout.pdf" }).getByRole("button", { name: "layout.pdf", exact: true }).click();
  await page.getByRole("button", { name: "표·좌표 보존하여 다시 읽기" }).click();
  await expect(page.getByRole("status").filter({ hasText: "표 0개를 행·열로 읽었어요" })).toBeVisible({ timeout: 20000 });
  await page.getByRole("button", { name: "원문과 나란히 검수" }).click();
  await expect(page.getByText(/쪽 안 위치\(pt\) 72,/)).toBeVisible();
});
