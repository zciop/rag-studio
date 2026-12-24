import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

// P1-02: 폴더 자료 동기화 → 바뀐 것만 다시 읽기 → 내 PC의 외부 RAG 실행·평가 → 실행 기록과 여러 사람 평가. 외부 요청 0회.
async function audit(page: Page, label: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  for (const width of [1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    const res = await new AxeBuilder({ page }).analyze();
    expect(res.violations.filter((v) => v.impact === "critical" || v.impact === "serious").map((v) => `${label} ${width}: ${v.id} ${v.nodes[0]?.target}`)).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `${label} ${width}px 가로 넘침`).toBeLessThanOrEqual(0);
  }
}

const LEAVE = "# 휴가\n\n연차는 매년 15일을 준다.\n\n반차는 하루 두 번으로 나눈다.";
const TRIP = "# 출장\n\n숙박비는 하루 9만원까지다.\n\n교통비는 실비로 준다.";
const CASES = [
  { question: "연차는 며칠인가요?", doc: "휴가.md", quote: "연차는 매년 15일을 준다." },
  { question: "숙박비 한도는 얼마인가요?", doc: "출장.md", quote: "숙박비는 하루 9만원까지다." },
];
// Studio와 상관없는 별도 프로그램. 받은 줄을 남겨 질문만 전달됐는지 확인한다.
const RAG = `
import json, sys
sys.stdin.reconfigure(encoding="utf-8"); sys.stdout.reconfigure(encoding="utf-8")
DOCS = json.loads(open(sys.argv[1], encoding="utf-8").read())
for line in sys.stdin:
    open(sys.argv[2], "a", encoding="utf-8").write(line)
    q = json.loads(line)["question"]
    rows = sorted(((sum(c in p for c in set(q)), n, p) for n, t in DOCS.items() for p in t.split("\\n\\n")[1:]), reverse=True)
    print(json.dumps({"answer": rows[0][2], "status": "answered", "hits": [{"name": n, "text": p} for _, n, p in rows[:2]]}, ensure_ascii=False), flush=True)
`;

test("P1-02: 폴더 동기화, 내 PC의 외부 RAG 평가, 내보내기", async ({ page }, info) => {
  test.setTimeout(240_000);
  const outside: string[] = [];
  page.on("request", (r) => { if (!/^(http:\/\/127\.0\.0\.1:|data:|blob:)/.test(r.url())) outside.push(r.url()); });
  const get = async (path: string) => (await (await page.request.get(`/api/v1${path}`)).json()).data;
  const post = async (path: string, data: unknown = {}) => {
    const r = await page.request.post(`/api/v1${path}`, { data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBe(true);
    return (await r.json()).data;
  };
  const root = await realpath(await mkdtemp(join(tmpdir(), "rag-feed-")));
  const work = await realpath(await mkdtemp(join(tmpdir(), "rag-program-")));
  await writeFile(join(root, "휴가.md"), LEAVE);
  await writeFile(join(root, "출장.md"), TRIP);
  await writeFile(join(work, "docs.json"), JSON.stringify({ "휴가.md": LEAVE, "출장.md": TRIP }));
  await writeFile(join(work, "rag.py"), RAG);
  const pid = (await post("/projects", { name: "외부 자료 시험", language: "ko" })).id;
  const base = `/projects/${pid}`;

  // 1. 허용하지 않은 폴더는 연결되지 않고, 설정에서 허용하면 된다
  await page.goto(`${base}/feeds`);
  await expect(page.getByText("연결한 외부 자료가 없어요.")).toBeVisible();
  await page.getByLabel("연결 이름").fill("규정 폴더");
  await page.getByLabel("폴더 경로").fill(root);
  await page.getByRole("button", { name: "연결 저장" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  expect(await get(`${base}/feeds`)).toEqual([]);
  await page.goto("/settings/security");
  await page.getByLabel("외부 자료로 읽을 수 있는 폴더 (한 줄에 하나)").fill(root);
  await page.getByLabel("내 PC의 외부 RAG 프로그램").selectOption("ask");
  await page.getByRole("button", { name: "저장", exact: true }).click();
  await expect.poll(async () => (await get("/settings/security")).folder_roots).toEqual([root]);
  await audit(page, "보안 설정");

  // 2. 가져오고, 바뀐 파일만 새 버전으로 남고, 사라진 파일도 문서는 지우지 않는다
  await page.goto(`${base}/feeds`);
  await page.getByLabel("연결 이름").fill("규정 폴더");
  await page.getByLabel("폴더 경로").fill(root);
  await page.getByRole("button", { name: "연결 저장" }).click();
  const row = page.getByRole("region", { name: "규정 폴더" });
  await expect(row.getByText("아직 동기화하지 않았어요")).toBeVisible();
  await row.getByRole("button", { name: "지금 동기화" }).click();
  await expect(row.getByRole("status")).toContainText("새 자료 2", { timeout: 60_000 });
  await expect(row.getByRole("link", { name: "휴가.md" })).toBeVisible();
  await expect.poll(async () => (await get(`${base}/sources`)).map((d: { status: string }) => d.status), { timeout: 60_000 }).toEqual(["parsed", "parsed"]);
  await audit(page, "외부 자료");
  await page.screenshot({ path: info.outputPath("feeds.png"), fullPage: true });
  await writeFile(join(root, "휴가.md"), `${LEAVE}\n\n병가는 10일이다.`);
  await row.getByRole("button", { name: "지금 동기화" }).click();
  await expect(row.getByRole("status")).toContainText("바뀜 1 · 그대로 1", { timeout: 60_000 });
  await rm(join(root, "출장.md"));
  await row.getByRole("button", { name: "지금 동기화" }).click();
  await expect(row.getByRole("status")).toContainText("그대로 1 · 사라짐 1", { timeout: 60_000 });
  await expect(row.getByText("원본에서 사라짐").first()).toBeVisible();
  const docs = await get(`${base}/sources`);
  expect(docs.map((d: { name: string; revision_count: number }) => [d.name, d.revision_count]).sort()).toEqual([["출장.md", 1], ["휴가.md", 2]]);
  await row.getByRole("button", { name: "연결 해제" }).click();
  await expect(row.getByRole("button", { name: "다시 연결" })).toBeVisible();
  await expect.poll(async () => (await get(`${base}/sources`)).every((d: { status: string }) => d.status === "parsed"), { timeout: 60_000 }).toBe(true);
  await page.goto(`${base}/sources`);
  await expect(page.getByText("외부 자료 · 출장.md · 원본에서 사라짐")).toBeVisible();

  // 3. 별도 파이썬 프로그램을 실제로 켜서 같은 평가셋으로 평가한다. 정답은 전달되지 않는다
  const did = (await post(`${base}/datasets`, { name: "규정 문항" })).id;
  await post(`${base}/datasets/${did}:commit-questions`, { official_split: "dev", rows: CASES.map((c, i) => ({ external_id: `q${i}`, question: c.question, reference_answer: c.quote, gold_quotes: [{ doc: c.doc, quote: c.quote }] })) });
  for (const c of await get(`${base}/datasets/${did}/cases`)) await page.request.patch(`/api/v1${base}/cases/${c.id}`, { data: { review_status: "reviewed" } });
  await post(`${base}/datasets/${did}:freeze`);
  await page.goto(`${base}/connections`);
  await page.getByLabel("연결 방식").selectOption("program");
  await page.getByLabel("연결 이름").fill("내 파이썬 RAG");
  await page.getByLabel("실행할 명령 (한 줄에 하나씩)").fill(["python3", join(work, "rag.py"), join(work, "docs.json"), join(work, "seen.jsonl")].join("\n"));
  await page.getByLabel("후보 배열 경로 (선택)").fill("hits");
  await page.getByLabel("후보 안의 문서 이름 경로 (선택)").fill("name");
  await page.getByLabel("후보 안의 원문 문장 경로 (선택)").fill("text");
  await page.getByLabel("명시적 답변 상태 경로 (선택)").fill("status");
  await page.getByRole("button", { name: "연결 저장" }).click();
  await page.getByLabel("테스트 질문").fill(CASES[0].question);
  const consent = async () => {
    await page.getByLabel("이 프로그램을 내 PC에서 실행하는 데 동의해요").check();
    await page.getByLabel("이 프로그램이 유료 API를 부르지 않는 것을 확인했어요").check();
  };
  await consent();
  await page.getByRole("button", { name: "다시 테스트" }).click();
  await expect(page.getByText(/연결·매핑 성공 .* 연차는 매년 15일을 준다\./)).toBeVisible({ timeout: 60_000 });
  await audit(page, "외부 RAG 프로그램");
  await page.screenshot({ path: info.outputPath("program.png"), fullPage: true });
  await consent();
  await page.getByRole("button", { name: "프로그램으로 평가 실행" }).click();
  await expect(page).toHaveURL(/evaluations\/eval_/);
  const eid = page.url().split("/").pop()!;
  await expect.poll(async () => (await get(`${base}/evaluations/${eid}`)).ended_at, { timeout: 60_000 }).not.toBeNull();
  const result = await get(`${base}/evaluations/${eid}`);
  expect(result.metrics.recall).toMatchObject({ value: 1, eligible: 2 });
  expect(result.metrics.answer_exact_match.value).toBe(1);
  const seen = (await readFile(join(work, "seen.jsonl"), "utf8")).trim().split("\n").map((x) => JSON.parse(x));
  expect(seen).toEqual([CASES[0], ...CASES].map((c) => ({ question: c.question })));

  // 4. 내보낼 내용을 먼저 보고, 동의한 파일만 받고, 전송은 기본으로 막혀 있다
  await page.reload();
  const crowd = page.getByRole("region", { name: "여러 사람 평가" });
  await crowd.getByRole("button", { name: "내보낼 내용 보기" }).click();
  await expect(crowd.getByText(/평가할 답 \d개/)).toBeVisible();
  const save = crowd.getByRole("button", { name: "평가 작업 파일 받기 (TSV)" });
  await expect(save).toBeDisabled();
  await crowd.getByLabel("내용을 확인했고 이 파일을 내보내는 데 동의해요").check();
  const trace = page.getByRole("region", { name: "실행 기록" });
  await trace.getByRole("button", { name: "내보낼 내용 보기" }).click();
  await expect(trace.getByText(/2문항 · 기록/)).toBeVisible();
  await audit(page, "내보내기");
  if (await save.isEnabled()) {
    const wait = page.waitForEvent("download");
    await save.click();
    const [head, ...tasks] = (await readFile((await (await wait).path())!, "utf8")).trim().split("\n").map((x) => x.split("\t"));
    expect(head[0]).toBe("INPUT:task_id");
    const votes = ["INPUT:task_id\tOUTPUT:verdict\tASSIGNMENT:worker_id", ...tasks.flatMap(([id]) => [`${id}\t맞음\tw1`, `${id}\t맞음\tw2`])].join("\n");
    await crowd.getByLabel("결과 파일 가져오기 (TSV)").setInputFiles({ name: "votes.tsv", mimeType: "text/tab-separated-values", buffer: Buffer.from(votes) });
    await expect(crowd.getByText(/개 답의 평가를 반영했어요/)).toBeVisible();
    await expect(crowd.getByText(/여러 사람 평가 1\.00/)).toBeVisible();
    expect((await get(`${base}/evaluations/${eid}`)).metrics).toEqual(result.metrics);
  }
  await trace.getByLabel("내용을 확인했고 LangSmith로 보내는 데 동의해요").check();
  await trace.getByRole("button", { name: "LangSmith로 보내기" }).click();
  await expect(trace.getByRole("alert")).toContainText("차단");

  // 5. 영어 화면
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "en"));
  await page.goto(`${base}/feeds`);
  await expect(page.getByRole("heading", { name: "External sources" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Reconnect" })).toBeVisible();
  await audit(page, "외부 자료 영어");
  await page.request.patch("/api/v1/settings/security", { data: { folder_roots: [], local_programs: "block" } });
  await Promise.all([rm(root, { recursive: true }), rm(work, { recursive: true })]);
  expect(outside, "외부 요청").toEqual([]);
});
