import AxeBuilder from "@axe-core/playwright";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// P3-01~03: 같은 실행 ID로 질문(14) → 원문(15) → 복구 비교(16) → 실패 분석(17)을 오간다. 모델 호출 없음.
const WIDTHS = [360, 768, 1440];

async function fits(page: Page) {
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: `폭 ${width}` }).toBeLessThanOrEqual(0);
  }
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
  expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}

test("틀린 답을 원문·실패 분석·실험까지 같은 실행으로 따라간다", async ({ page }) => {
  test.setTimeout(240_000);
  const xlsx = path.join(mkdtempSync(path.join(tmpdir(), "loop-")), "sales.xlsx");
  const code = "import sys;from openpyxl import Workbook;b=Workbook();s=b.worksheets[0];[s.append(r) for r in (['구분','2024','2025'],['서울 매출',120,130],['부산 매출',70,90])];b.save(sys.argv[1])";
  execFileSync("uv", ["run", "--no-sync", "python", "-c", code, xlsx], { cwd: path.resolve(process.cwd(), "..") });
  const api = page.request;
  const data = async <T = Record<string, unknown>[]>(url: string) => ((await (await api.get(url)).json()) as { data: T }).data;
  const post = async (url: string, body: unknown) => {
    const r = await api.post(url, { data: body });
    expect(r.ok(), `${url} ${await r.text()}`).toBe(true);
    return ((await r.json()) as { data: Record<string, string> }).data;
  };
  const pid = (await post("/api/v1/projects", { name: "근거 흐름 E2E" })).id!;
  const base = `/api/v1/projects/${pid}`;
  const mimeType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  expect((await api.post(`${base}/sources`, { multipart: { files: { name: "매출.xlsx", mimeType, buffer: readFileSync(xlsx) } } })).ok()).toBe(true);
  await expect.poll(async () => (await data(`${base}/sources`))[0]?.status, { timeout: 90_000 }).toBe("parsed");
  await post(`${base}/snapshots`, {});
  await expect.poll(async () => (await data(`${base}/snapshots`)).length, { timeout: 60_000 }).toBe(1);
  const spec = {
    schema_version: 1,
    nodes: [
      { id: "src", type: "source.snapshot", params: { snapshot_id: "" } },
      { id: "idx", type: "index.bm25", params: {} },
      { id: "q", type: "query.input", params: {} },
      { id: "bm25", type: "retrieve.bm25", params: { k: 5 } },
      { id: "ans", type: "answer.extractive", params: {} },
    ],
    edges: [["src", "idx"], ["q", "bm25"], ["idx", "bm25"], ["q", "ans"], ["bm25", "ans"]],
    lanes: { offline: ["src", "idx"], online: ["q", "bm25", "ans"] },
  };
  expect((await api.put(`${base}/pipelines/default/draft`, { data: spec })).ok()).toBe(true);
  await post(`${base}/indexes`, {});
  await expect.poll(async () => (await data(`${base}/jobs`)).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 }).toBe("succeeded");
  const version = (await post(`${base}/pipelines/default/versions`, { note: "기준" })).id;
  const did = (await post(`${base}/datasets`, { name: "표" })).id;
  await post(`${base}/datasets/${did}:import`, { format: "csv", text: "question,answerable,type,gold_doc,gold_quote\n2025년 서울 매출과 부산 매출의 합계는?,true,table,매출.xlsx,서울 매출\n" });
  for (const c of await data(`${base}/datasets/${did}/cases`)) await api.patch(`${base}/cases/${c.id}`, { data: { review_status: "reviewed", reference_answer: "220" } });
  const eid = (await post(`${base}/evaluations`, { dataset_id: did, version_id: version, mode: "answer", k: 5 })).evaluation_id;
  await expect.poll(async () => (await data<Record<string, unknown>>(`${base}/evaluations/${eid}`)).ended_at, { timeout: 90_000 }).toBeTruthy();
  const one = (await data(`${base}/evaluations/${eid}/cases`))[0]!;
  const caseUrl = `/projects/${pid}/evaluations/${eid}/cases/${one.id}`;

  // 리포트에서 틀린 문항을 원인별로 찾아간다
  await page.goto(`/projects/${pid}/evaluations/${eid}`);
  await page.getByText("틀린 답과 보류한 답을 원인별로 보기").click();
  await page.getByRole("link", { name: "Q-001 틀림" }).click();
  await expect(page).toHaveURL(new RegExp(String(one.id)));

  // 17: 관찰·가설·검증이 나뉘어 있고, 재현은 같은 답을 낸다
  await page.goto(caseUrl);
  await expect(page.getByRole("list", { name: "관찰한 사실" })).toContainText("답이 기대한 답과 달라요");
  await expect(page.getByText("가설 · 확인 전").first()).toBeVisible();
  await expect(page.getByText("아직 실험한 결과가 없어요.")).toBeVisible();
  await page.getByRole("button", { name: "실패 재현" }).click();
  await expect(page.getByRole("list", { name: "재현 기록" })).toContainText("같은 답이 나옴");
  await fits(page);

  // 실험: 바뀌는 값을 확인해야 돌고, 결과는 전후 표로 남는다
  await page.getByRole("button", { name: "실험: 표에서 계산하기 켜기" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("answer.tables: 끔 → 켬");
  await page.getByRole("button", { name: "실험 실행" }).click();
  await expect(page.getByText("맞게 바뀐 문항 1개 · 틀리게 바뀐 문항 0개")).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText("실험으로 뒷받침됨").first()).toBeVisible();
  await expect(page.getByText("사람이 확정", { exact: true })).toHaveCount(0);
  await fits(page);
  if (process.env.LOOP_SHOT) await page.screenshot({ path: `${process.env.LOOP_SHOT}-17.png`, fullPage: true });

  // 17 → 14: 저장된 실행을 다시 열고 새 실행을 만들지 않는다
  const queries: string[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/query")) queries.push(r.url()); });
  await page.getByRole("link", { name: "이 답변 다시 열기" }).click();
  await expect(page).toHaveURL(new RegExp(`playground\\?run=${one.run_id}`));
  await expect(page.getByText("저장된 실행을 다시 열었어요.", { exact: false })).toBeVisible();
  await page.getByText("원본부터 답까지 근거 보기").click();
  await expect(page.getByRole("group", { name: "근거 사슬" })).toContainText("매출.xlsx");
  await fits(page);
  if (process.env.LOOP_SHOT) await page.screenshot({ path: `${process.env.LOOP_SHOT}-14.png`, fullPage: true });

  // 14 → 15 → 14
  await page.getByRole("group", { name: "근거 사슬" }).getByRole("link", { name: "근거 1 원본 보기" }).first().click();
  await expect(page).toHaveURL(new RegExp(`/review\\?.*run=${one.run_id}`));
  await expect(page.locator("mark.evidence").first()).toBeVisible();
  await fits(page);
  await page.getByRole("link", { name: "답변으로 돌아가기" }).click();
  await expect(page).toHaveURL(new RegExp(`playground\\?run=${one.run_id}`));
  await page.getByText("원본부터 답까지 근거 보기").click();
  await page.getByRole("link", { name: "이 실행의 실패 분석 보기" }).click();
  await expect(page).toHaveURL(new RegExp(String(one.id)));
  expect(queries).toEqual([]);

  // 영어 화면
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.reload();
  await expect(page.getByRole("button", { name: "Reproduce issue" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Observed facts" })).toContainText("The answer differs from the expected answer");
  expect(await page.getByRole("list", { name: "Observed facts" }).innerText()).not.toMatch(/[가-힣]/);

  // 표 계산 답: 쓴 칸에서 원본의 그 칸으로 간다
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "ko"));
  const better = (await data<{ items?: unknown[] } & Record<string, unknown>[]>(`${base}/pipelines/default/versions`)).find((v) => v.id !== version)!;
  const run = await post(`${base}/query`, { question: "2025년 서울 매출은?", version_id: better.id }) as unknown as { run: { run_id: string } };
  await page.goto(`/projects/${pid}/playground?run=${run.run.run_id}`);
  await page.getByRole("link", { name: "C2 칸 원본 보기" }).first().click();
  await expect(page.locator("mark.evidence")).toHaveText(/^C2 .*130$/);

  // 16: 스캔 표는 외부 모델이 읽어야 해서, 칸 목록만 정해 둔 값으로 바꿔(MOCK) 화면 배치와 접근성을 본다
  const doc = (await data(`${base}/sources`))[0]! as { id: string; current_revision: { id: string } };
  const locator = { document_id: doc.id, revision_id: doc.current_revision.id, page: null, char_start: 0, char_end: 5 };
  const cell = { char_start: 0, address: "C3", part: "C3 (2025): 30", page: null, sheet: "표 1", row: "클라우드 매출", field: "2025", value: "30", unit: "억원", evidence_state: "UNKNOWN", check: "no_text_layer", conflict: null, review: null, group: "open", can_decide: true, locator };
  const conflict = { ...cell, address: "C4", part: "C4 (2025): 57", row: "광고 매출", value: "57", char_start: 9, evidence_state: "CONFLICT", check: "text_layer_conflict", group: "conflict", can_decide: false, conflict: { read: "57", source: "광고 매출 75" } };
  await page.route("**/revisions/*/cells", (r) => r.fulfill({ json: { data: { revision: doc.current_revision, current: true, base_revision_id: null, before: { revision_id: "old", seq: 1, parser: "pdf", pages: { "": "광고 매출 75" } }, counts: { total: 2, verified: 0, open: 1, conflict: 1, rejected: 0, approved: 0 }, items: [cell, conflict] } } }));
  await page.goto(`/projects/${pid}/sources/${doc.id}/review?rev=${doc.current_revision.id}&view=cells&run=${one.run_id}`);
  await expect(page.getByText("읽은 값 57 · 원본 광고 매출 75")).toBeVisible();
  await expect(page.getByRole("button", { name: "변경 검토" })).toBeDisabled();
  await fits(page);
  await page.getByLabel("C3 칸 선택").check();
  await page.getByRole("button", { name: "변경 검토" }).click();
  await expect(page.getByRole("button", { name: "맞는 값으로 승인" })).toBeDisabled();
  await fits(page);
  if (process.env.LOOP_SHOT) await page.screenshot({ path: `${process.env.LOOP_SHOT}-16.png` });
});
