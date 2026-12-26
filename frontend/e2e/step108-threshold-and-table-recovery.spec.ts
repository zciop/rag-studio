import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { readFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

// '기준이 너무 엄격'과 '표를 잘못 읽음'의 화면 흐름. 백엔드·평가·재실행은 실제로 돌고 외부 호출은 없다.
// 영어 Reader Gate의 점수만 scripts/e2e_server.py의 가짜 판독기(늘 5.0)가 준다. 모델의 정확도를 재는 시험이 아니다.
test.describe.configure({ mode: "serial", timeout: 240_000 });

type File = { name: string; mimeType: string; buffer: Buffer };

type Row = { id: string; evaluation_id: string; added: number; ended_at: string | null; status: string; length: number; run: { answer: string; answer_status: string } };

async function data<T = Row & Row[]>(r: Promise<{ json(): Promise<unknown> }>): Promise<T> {
  return ((await (await r).json()) as { data: T }).data;
}

/** 자료·색인·평가셋·평가까지 만들고 [프로젝트, 평가] ID를 돌려준다. */
async function evaluated(api: APIRequestContext, name: string, file: File, csv: string, answer: Record<string, unknown>) {
  const pid = (await data(api.post("/api/v1/projects", { data: { name } }))).id as string;
  const base = `/api/v1/projects/${pid}`;
  expect((await api.post(`${base}/sources`, { multipart: { files: file } })).ok()).toBe(true);
  await expect.poll(async () => (await data(api.get(`${base}/sources`)))[0]?.status, { timeout: 90_000 }).toBe("parsed");
  await api.post(`${base}/snapshots`, { data: {} });
  await expect.poll(async () => (await data(api.get(`${base}/snapshots`)))?.length, { timeout: 60_000 }).toBe(1);
  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "bm25_idx", type: "index.bm25", params: {} },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } },
      { id: "ans", type: "answer.extractive", params: answer },
    ],
    edges: [["src", "bm25_idx"], ["q", "bm25"], ["bm25_idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "bm25_idx"], online: ["q", "bm25", "ans"] },
  };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await api.post(`${base}/indexes`, { data: {} });
  await expect
    .poll(async () => (await data<{ kind: string; status: string }[]>(api.get(`${base}/jobs`))).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 })
    .toBe("succeeded");
  const vid = (await data(api.post(`${base}/pipelines/default/versions`, { data: { note: "기준" } }))).id;
  const did = (await data(api.post(`${base}/datasets`, { data: { name: "기준" } }))).id;
  expect((await data(api.post(`${base}/datasets/${did}:import`, { data: { format: "csv", text: csv } }))).added).toBe(1);
  for (const c of await data(api.get(`${base}/datasets/${did}/cases`))) {
    await api.patch(`${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  }
  const eid = (await data(api.post(`${base}/evaluations`, { data: { dataset_id: did, version_id: vid, mode: "answer", k: 5 } }))).evaluation_id as string;
  await expect.poll(async () => (await data(api.get(`${base}/evaluations/${eid}`))).ended_at, { timeout: 120_000 }).toBeTruthy();
  return [pid, eid] as const;
}

async function openPanel(page: Page, pid: string, eid: string) {
  await page.goto(`/projects/${pid}/evaluations/${eid}`);
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "ko"));
  await page.reload();
  const panel = page.locator("section.card").filter({ has: page.getByRole("heading", { name: "실패 원인 진단" }) });
  await expect(panel).toBeVisible();
  return panel;
}

async function noSeriousIssues(page: Page) {
  const found = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(found.map((v) => `${v.id} (${v.nodes.length})`)).toEqual([]);
}

test("기준이 너무 엄격: 진단 → 낮출 문턱 미리보기 → 다시 평가 → 전·후 비교", async ({ page }) => {
  const text = "Employees receive 15 days of annual leave each year. Unused leave expires in March.";
  const [pid, eid] = await evaluated(
    page.request,
    "문턱 과민 E2E",
    { name: "leave.md", mimeType: "text/markdown", buffer: Buffer.from(text) },
    "question,answerable,type,gold_doc,gold_quote\nHow many days of annual leave do employees receive?,true,fact,leave.md,Employees receive 15 days of annual leave each year.\n",
    { reader_gate: "en" },
  );
  const panel = await openPanel(page, pid, eid);
  const tag = panel.locator('.failure-tag[data-tag="threshold_too_strict"]');
  await expect(tag).toContainText("기준이 너무 엄격");
  await expect(tag).toContainText("1");
  const fix = panel.locator(".failure-fix").filter({ hasText: "기준이 너무 엄격" });
  const row = fix.locator("tbody tr").filter({ hasText: "reader_gate.threshold" });
  await expect(row).toContainText("4.3");
  await expect(fix.getByText("바꿀 노드: ans")).toBeVisible();
  await noSeriousIssues(page);

  await fix.getByRole("button", { name: "같은 질문으로 다시 평가" }).click();
  const receipt = page.getByRole("region", { name: "전·후 비교" });
  await expect(receipt).toBeVisible({ timeout: 120_000 });
  await expect(receipt.getByText("좋아짐 1 · 나빠짐 0 · 순변화 +1")).toBeVisible();
  await expect(receipt.locator(".failure-receipt__tag").filter({ hasText: "기준이 너무 엄격" })).toContainText("1 → 0 (-1)");
});

test("표를 잘못 읽음: 채워질 칸 미리보기 → 승인 → 새 자료 버전에서 값으로 답함", async ({ page }) => {
  // 결과가 저장되지 않은 수식이 든 엑셀. openpyxl로 쓰면 수식만 남는다.
  const xlsx = path.join(mkdtempSync(path.join(tmpdir(), "table-")), "sales.xlsx");
  const code = "import sys;from openpyxl import Workbook;b=Workbook();s=b.worksheets[0];[s.append(r) for r in (['구분','1월','2월','합계'],['서울 매출',120,130,'=B2+C2'])];b.save(sys.argv[1])";
  execFileSync("uv", ["run", "--no-sync", "python", "-c", code, xlsx], { cwd: path.resolve(process.cwd(), "..") });
  const [pid, eid] = await evaluated(
    page.request,
    "표 다시 읽기 E2E",
    { name: "매출.xlsx", mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", buffer: readFileSync(xlsx) },
    "question,answerable,type,gold_doc,gold_quote\n서울 매출 합계는?,true,table,매출.xlsx,서울 매출\n",
    {},
  );
  const panel = await openPanel(page, pid, eid);
  const fix = panel.locator(".failure-fix").filter({ hasText: "표를 잘못 읽음" });
  await expect(fix.getByText("보류된 칸 1개 중 1개를 채울 수 있어요")).toBeVisible();
  await expect(fix.getByText("250 (직접 계산한 수식 결과)")).toBeVisible();
  await noSeriousIssues(page);
  await fix.getByRole("button", { name: "표 다시 읽기" }).click();
  await expect(fix.getByText("표를 다시 읽은 새 자료 버전을 만들고 있어요.")).toBeVisible();

  const base = `/api/v1/projects/${pid}`;
  await expect.poll(async () => (await data(page.request.get(`${base}/sources`)))[0]?.status, { timeout: 90_000 }).toBe("parsed");
  await page.request.post(`${base}/snapshots`, { data: {} });
  await expect.poll(async () => (await data(page.request.get(`${base}/snapshots`)))?.length, { timeout: 60_000 }).toBe(2);
  await page.request.post(`${base}/indexes`, { data: {} });
  await expect
    .poll(async () => (await data<{ kind: string; status: string }[]>(page.request.get(`${base}/jobs`))).filter((j) => j.kind === "index.build" && j.status === "succeeded").length, { timeout: 90_000 })
    .toBe(2);
  const run = (await data(page.request.post(`${base}/query`, { data: { question: "서울 매출 합계는?", mode: "answer" } }))).run;
  expect(run.answer_status).toBe("answered");
  expect(run.answer).toContain("250");
});
