import AxeBuilder from "@axe-core/playwright";
import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";

// STEP 09: 실제 앱·실제 검색·JSONL. 외부 서버로 네트워크 요청하지 않는다.
const WIDTHS = [1280, 1440, 1920] as const;
async function verifyScreen(page: Page, name: string) {
  const a = await new AxeBuilder({ page }).analyze();
  expect(a.violations.filter((v) => v.impact === "critical").map((v) => v.id)).toEqual([]);
  for (const w of WIDTHS) {
    await page.setViewportSize({ width: w, height: 900 });
    await page.screenshot({ path: `../docs/screenshots/step09/${name}-${w}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test.describe.configure({ mode: "serial", timeout: 180_000 });
let pid = "";
let vid = "";
let did = "";
let caseId = "";
let devCount = 0;

test("준비: 샘플 자료·색인·버전·검수된 dev", async ({ page }) => {
  const api = page.request;
  const project = await api.post("/api/v1/projects:sample");
  expect(project.ok()).toBe(true);
  pid = (await project.json()).data.id;
  const base = `/api/v1/projects/${pid}`;
  await expect.poll(async () => {
    const r = await api.get(`${base}/sources`);
    if (!r.ok()) return false;
    const rows = (await r.json()).data as { status: string }[];
    return rows.length === 6 && rows.every((x) => x.status === "parsed");
  }, { timeout: 90_000 }).toBe(true);
  expect((await api.post(`${base}/snapshots`, { data: {} })).ok()).toBe(true);
  await expect.poll(async () => (await (await api.get(`${base}/snapshots`)).json()).data?.length, { timeout: 60_000 }).toBe(1);
  const draft = (await (await api.get(`${base}/pipelines/default/draft`)).json()).data;
  for (const n of draft.spec.nodes) if (n.type === "index.dense") n.params.embedder = "hash";
  expect((await api.put(`${base}/pipelines/default/draft`, { data: draft.spec, headers: { "If-Match": String(draft.etag) } })).ok()).toBe(true);
  expect((await api.post(`${base}/indexes`, { data: {} })).ok()).toBe(true);
  await expect.poll(async () => {
    const rows = (await (await api.get(`${base}/jobs`)).json()).data as { kind: string; status: string }[];
    return rows.find((j) => j.kind === "index.build")?.status;
  }, { timeout: 90_000 }).toBe("succeeded");
  vid = (await (await api.post(`${base}/pipelines/default/versions`, { data: { note: "기준" } })).json()).data.id;
  expect((await api.post(`${base}/pipelines/default/versions/${vid}:activate`)).ok()).toBe(true);
  const id = (await (await api.post(`${base}/datasets`, { data: { name: "STEP 09 기준" } })).json()).data.id;
  expect((await api.post(`${base}/datasets/${id}:import-sample`)).ok()).toBe(true);
  for (const c of (await (await api.get(`${base}/datasets/${id}/cases`)).json()).data) {
    expect((await api.patch(`${base}/cases/${c.id}`, { data: { review_status: "reviewed" } })).ok()).toBe(true);
  }
  const locked = (await (await api.post(`${base}/datasets/${id}:freeze`)).json()).data.frozen;
  did = locked.id;
  devCount = locked.splits.dev;
  expect(devCount).toBeGreaterThan(0);
  const cases = (await (await api.get(`${base}/datasets/${did}/cases?split=dev`)).json()).data as { id: string; split: string; answerable: boolean; gold_locators: unknown[] }[];
  caseId = cases.find((c) => c.split === "dev" && c.answerable && c.gold_locators.length > 0)?.id ?? "";
  expect(caseId).not.toBe("");
});

test("P16: 두 변수의 실제 격자 탐색 → 승인 전 버전 유지 → 승인 후 새 버전", async ({ page }) => {
  await page.goto(`/projects/${pid}/optimize`);
  await expect(page.getByRole("heading", { name: "자동 최적화", exact: true })).toBeVisible();
  await expect(page.getByLabel("기준 구성")).toHaveValue(vid);
  await expect(page.getByLabel("잠긴 평가셋")).toHaveValue(did);
  await page.getByLabel("탐색 파라미터 1", { exact: true }).selectOption("fuse:top");
  await page.getByLabel("탐색 값 1 (쉼표 구분)").fill("5,10");
  await page.getByRole("button", { name: "파라미터 추가" }).click();
  await page.getByLabel("탐색 파라미터 2", { exact: true }).selectOption("bm25:k");
  await page.getByLabel("탐색 값 2 (쉼표 구분)").fill("10,20");
  await expect(page.getByRole("button", { name: "탐색 실행", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "실행 전 점검" }).click();
  await expect(page.getByText(new RegExp(`후보 4개 · dev ${devCount}문항`))).toBeVisible();
  await page.getByRole("button", { name: "탐색 실행", exact: true }).click();
  await expect(page.getByRole("cell", { name: "추천", exact: true })).toBeVisible({ timeout: 90_000 });
  const base = `/api/v1/projects/${pid}/pipelines/default/versions`;
  const before = (await (await page.request.get(base)).json()).data as { id: string; active: boolean }[];
  expect(before.filter((v) => v.active).map((v) => v.id)).toEqual([vid]);
  await expect(page.getByRole("button", { name: "승인·적용" })).toBeDisabled();
  await verifyScreen(page, "P16");
  await page.getByLabel("추천 후보를 새 활성 버전으로 적용할게요").check();
  await page.getByRole("button", { name: "승인·적용" }).click();
  await expect(page.getByText(/승인한 새 버전이 적용됐어요/)).toBeVisible();
  const after = (await (await page.request.get(base)).json()).data as { id: string; active: boolean }[];
  expect(after).toHaveLength(before.length + 1);
  expect(after.find((v) => v.active)?.id).not.toBe(vid);
});

test("P17: 미허용 연결 차단 → JSONL 결과 입력 → P13 N/A 표시", async ({ page }) => {
  await page.goto(`/projects/${pid}/connections`);
  await expect(page.getByRole("heading", { name: "외부 RAG", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "HTTP 평가 실행" })).toBeDisabled();
  await page.getByLabel("HTTPS 엔드포인트").fill("https://localhost/query");
  await page.getByRole("button", { name: "연결 저장" }).click();
  await expect(page.getByText(/허용된 HTTPS 호스트의 경로만/)).toBeVisible();
  await expect(page.getByRole("button", { name: "다시 테스트" })).toBeDisabled();
  await expect(page.getByLabel("평가셋(잠긴 dev)")).toHaveValue(did);
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "검수된 dev 질문 JSONL 받기" }).click();
  const download = await downloadPromise;
  const downloadedPath = await download.path();
  expect(downloadedPath).toBeTruthy();
  const lines = (await readFile(downloadedPath!, "utf8")).trim().split("\n").map((line) => JSON.parse(line));
  expect(lines).toHaveLength(devCount);
  expect(lines.some((line) => line.case_id === caseId)).toBe(true);
  expect(lines.every((line) => Object.keys(line).sort().join(",") === "case_id,question")).toBe(true);
  await page.getByLabel("외부 실행 결과 파일 (JSONL, 최대 1MB)").setInputFiles({
    name: "results.jsonl",
    mimeType: "application/x-ndjson",
    buffer: Buffer.from(JSON.stringify({ case_id: caseId, response: { answer: "오프라인 응답" } })),
  });
  await expect(page.getByLabel("JSONL 결과")).toHaveValue(/오프라인 응답/);
  await verifyScreen(page, "P17");
  await page.getByRole("button", { name: "결과 가져오기·평가" }).click();
  await expect(page.getByRole("heading", { name: "평가 결과" })).toBeVisible();
  await expect(page.getByText(/외부 RAG를 평가한 결과예요\. 제공되지 않은 값은 N\/A/)).toBeVisible();
  await expect(page.getByText(/후보 원문 위치가 제공되지 않아 검색 지표는 N\/A/)).toBeVisible();
  await expect(page.getByText("N/A", { exact: true }).first()).toBeVisible();
  await verifyScreen(page, "P13-external");
});

test("P17: native 대회 지표 계산과 이력 재조회", async ({ page }) => {
  await page.goto(`/projects/${pid}/connections`);
  await page.getByLabel("데이터 릴리스").fill("synthetic-fixture");
  await page.getByLabel("도메인 1", { exact: true }).fill("fixture-a");
  await page.getByLabel("qrels 1 (qid 0 docid rel)").fill("q1 0 d1 1");
  await page.getByLabel("TREC run 1 (qid Q0 docid rank score tag)").fill("q1 Q0 d1 1 2 fixture");
  await page.getByRole("button", { name: "도메인 추가" }).click();
  await page.getByLabel("도메인 2", { exact: true }).fill("fixture-b");
  await page.getByLabel("qrels 2 (qid 0 docid rel)").fill("q2 0 d1 1");
  await page.getByLabel("TREC run 2 (qid Q0 docid rank score tag)").fill("q2 Q0 x 1 2 fixture\nq2 Q0 d1 2 1 fixture");
  await page.getByRole("button", { name: "로컬 공식 지표 계산" }).click();
  await expect(page.getByText("입력 도메인 macro nDCG@10: 0.8155", { exact: true })).toBeVisible();
  await expect(page.getByText("0.6309", { exact: true })).toBeVisible();
  await verifyScreen(page, "P17-official-scorer");
  await page.reload();
  await expect(page.getByText("입력 도메인 macro nDCG@10: 0.8155", { exact: true })).toBeVisible();
  const rows = (await (await page.request.get(`/api/v1/projects/${pid}/official-scores`)).json()).data;
  expect(rows).toHaveLength(1);
  expect(rows[0].organizer_verified).toBe(false);

  await page.getByLabel("채점 정책").selectOption("release");
  await page.getByLabel("데이터 릴리스").fill("synthetic-release-policy");
  await page.getByLabel("도메인 1", { exact: true }).fill("fixture-a");
  await page.getByLabel("qrels 1 (qid 0 docid rel)").fill("q1 0 d1 1\nq2 0 d1 1");
  await page.getByLabel("TREC run 1 (qid Q0 docid rank score tag)").fill("q1 Q0 d1 1 2 fixture\nq1 Q0 d1 2 1 fixture\nq1 Q0 unknown 3 99 fixture");
  await page.getByLabel("documents.jsonl 파일 1 (20MB 이하)").setInputFiles({
    name: "documents.jsonl", mimeType: "application/jsonl", buffer: Buffer.from('{"id":"d1","text":"sample"}\n'),
  });
  await expect(page.getByLabel("전체 corpus 문서 ID 1 (한 줄에 하나)")).toHaveValue("d1");
  await page.getByRole("button", { name: "도메인 추가" }).click();
  await page.getByLabel("도메인 2", { exact: true }).fill("fixture-b");
  await page.getByLabel("qrels 2 (qid 0 docid rel)").fill("q3 0 d1 1");
  await page.getByLabel("전체 corpus 문서 ID 2 (한 줄에 하나)").fill("d1");
  await page.getByRole("button", { name: "로컬 공식 지표 계산" }).click();
  await expect(page.getByText("입력 도메인 macro nDCG@10: 0.2500", { exact: true })).toBeVisible();
  await expect(page.getByText(/duplicate_documents 1/)).toBeVisible();
  await expect(page.getByText(/unknown_documents 1/)).toBeVisible();
  await verifyScreen(page, "P17-release-scorer");
  await page.reload();
  await expect(page.getByText("입력 도메인 macro nDCG@10: 0.2500", { exact: true })).toBeVisible();
});


test("STEP17: 공식 문항 가져오기부터 외부 결과 채점 대조와 반복 평가까지", async ({ page }) => {
  const base = `/api/v1/projects/${pid}`;
  const api = page.request;
  const ds = (await (await api.post(`${base}/datasets`, {data:{name:"STEP17 공식 채점"}})).json()).data;
  const path = `${base}/datasets/${ds.id}`;
  const original = [{id:"DEV01",question:"출장 시 필요한 증빙은?",answer:"출장비 영수증",key_facts:["출장비","영수증"]}];
  const preview = await api.post(`${path}:import-questions`,{data:{format:"json",text:JSON.stringify(original),preview:true}});
  expect(preview.ok()).toBe(true);
  expect((await api.post(`${path}:commit-questions`,{data:{rows:(await preview.json()).data.rows,official_split:"dev"}})).ok()).toBe(true);
  const c = (await (await api.get(`${path}/cases`)).json()).data[0];
  expect((await api.patch(`${base}/cases/${c.id}`,{data:{answer_only:true,review_status:"reviewed"}})).ok()).toBe(true);
  expect((await api.post(`${path}:freeze`)).ok()).toBe(true);
  await page.goto(`/projects/${pid}/connections`);
  await page.getByLabel("평가셋(잠긴 dev)").selectOption(ds.id);
  await page.getByLabel("평가 K").fill("7");
  await page.getByLabel("JSONL 결과").fill(JSON.stringify({id:"DEV01",response:{answer:"출장비"}}));
  await page.getByRole("button",{name:"결과 가져오기·평가"}).click();
  await expect(page.getByRole("heading",{name:"평가 결과"})).toBeVisible();
  const panel = page.getByText("사용자 채점 기준 대조",{exact:true}).locator("..");
  await panel.getByRole("button",{name:"열기"}).click();
  await page.getByLabel("핵심 사실 비중 (%)").fill("100");
  await page.getByLabel("검색 페이지 비중 (%)").fill("0");
  await page.getByRole("button",{name:"대조 점수 계산"}).click();
  await expect(page.getByText("자체 가중 점수: 50.00 / 100 · 공식 점수 미측정")).toBeVisible();
  await page.getByRole("link",{name:"수정한 외부 RAG 동일 DEV 평가"}).click();
  await expect(page.getByLabel("평가 K")).toHaveValue("7");
  await expect(page.getByLabel("평가 K")).toBeDisabled();
  await expect(page.getByLabel("평가셋(잠긴 dev)")).toHaveValue(ds.id);
  await page.getByLabel("외부 RAG 버전 또는 변경 내역").fill("개선 v2");
  await page.getByLabel("JSONL 결과").fill(JSON.stringify({id:"DEV01",response:{answer:"출장비 영수증"}}));
  await page.getByRole("button",{name:"결과 가져오기·평가"}).click();
  await expect(page.getByText(/개선 v2/)).toBeVisible();
  await verifyScreen(page,"STEP17-repeat-rubric");
});
