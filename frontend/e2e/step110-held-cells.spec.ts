import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";

// P3-01·P3-03: 확인하지 못한 칸은 답으로 확정하지 않고, 보류한 칸에서 원본으로 갈 수 있다. 모델 호출 없음.
test("확인하지 못한 칸은 보류하고 원본 위치로 연결한다", async ({ page }) => {
  test.setTimeout(180_000);
  const xlsx = path.join(mkdtempSync(path.join(tmpdir(), "held-")), "sales.xlsx");
  const code = "import sys;from openpyxl import Workbook;b=Workbook();s=b.worksheets[0];[s.append(r) for r in (['구분','1월','2월','합계'],['서울 매출',120,130,'=B2+C2'])];b.save(sys.argv[1])";
  execFileSync("uv", ["run", "--no-sync", "python", "-c", code, xlsx], { cwd: path.resolve(process.cwd(), "..") });
  const api = page.request;
  const data = async (url: string) => ((await (await api.get(url)).json()) as { data: Record<string, unknown>[] }).data;
  const created = (await (await api.post("/api/v1/projects", { data: { name: "보류한 칸 E2E" } })).json()) as { data: { id: string } };
  const pid = created.data.id;
  const base = `/api/v1/projects/${pid}`;
  const mimeType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  expect((await api.post(`${base}/sources`, { multipart: { files: { name: "매출.xlsx", mimeType, buffer: readFileSync(xlsx) } } })).ok()).toBe(true);
  await expect.poll(async () => (await data(`${base}/sources`))[0]?.status, { timeout: 90_000 }).toBe("parsed");
  await api.post(`${base}/snapshots`, { data: {} });
  await expect.poll(async () => (await data(`${base}/snapshots`)).length, { timeout: 60_000 }).toBe(1);
  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "bm25_idx", type: "index.bm25", params: {} },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } },
      { id: "ans", type: "answer.extractive", params: { tables: true } },
    ],
    edges: [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "bm25_idx"], online: ["q", "bm25", "ans"] },
  };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await api.post(`${base}/indexes`, { data: {} });
  await expect.poll(async () => (await data(`${base}/jobs`)).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 }).toBe("succeeded");

  const ask = async (lang: "ko" | "en") => {
    await page.goto(`/projects/${pid}/playground`);
    await page.evaluate((l) => window.localStorage.setItem("rag-studio.lang", l), lang);
    await page.reload();
    await page.getByRole("textbox").first().fill("서울 매출 합계는?");
    await page.getByRole("button", { name: lang === "ko" ? "실행" : "Run", exact: true }).click();
    return page.getByRole("list", { name: lang === "ko" ? "보류한 칸" : "Held cells" });
  };
  const english = await ask("en");
  await expect(english).toContainText("Value read");
  await expect(page.getByText("Held back: a number in the table is not confirmed.", { exact: false })).toBeVisible();

  const held = await ask("ko");
  await expect(held).toContainText("D2");
  for (const width of [360, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(held).toBeVisible();
    const box = await held.boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);
  }
  const issues = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(issues.map((v) => `${v.id} (${v.nodes.length})`)).toEqual([]);
  if (process.env.HELD_SHOT) await page.screenshot({ path: process.env.HELD_SHOT, fullPage: true });

  await held.getByRole("link", { name: "D2 칸 원본 보기" }).click();
  await expect(page).toHaveURL(/\/sources\/.+\/review\?rev=.+&start=\d+&end=\d+/);
  await expect(page.getByText(/연결된 근거 위치/)).toBeVisible();
});
