import AxeBuilder from "@axe-core/playwright";
import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

// 답변 규칙이 섞인 실험: 우수 후보 표시가 비는 이유를 화면에 적는다.
// 실험과 평가는 실제 백엔드로 돌린다. 규칙이 바뀐 시점은 만들 수 없어 응답의 두 필드(pareto, mixed_answer_rules)만 바꿔 넣는다(MOCK).
// 서버가 그 값을 만드는 것은 tests/backend/unit/test_experiments.py가 확인한다.
const SHOTS = "../docs/screenshots/mixed-rules";
type Data = Record<string, unknown>;
const TITLE = "품질-지연 Pareto";

async function setup(page: Page) {
  const api = page.request;
  const read = async <T = Data>(url: string) => ((await (await api.get(url)).json()) as { data: T }).data;
  const send = async <T = Data>(url: string, data: unknown = {}) => {
    const r = await api.post(url, { data });
    expect(r.ok(), `${url} ${await r.text()}`).toBe(true);
    return ((await r.json()) as { data: T }).data;
  };
  const pid = (await send<{ id: string }>("/api/v1/projects", { name: "규칙 섞임 E2E", template_id: "builtin-hybrid" })).id;
  const base = `/api/v1/projects/${pid}`;
  const facts = ["연차 휴가는 15일이다.", "출장 숙박비는 12만 원이다.", "일비는 하루 2만 원이다.", "병가 신청은 인사팀에 한다.", "항공권 예매는 총무팀이 맡는다.", "정산 서류는 7일 안에 낸다."];
  await api.post(`${base}/sources`, { multipart: { files: { name: "규정.md", mimeType: "text/markdown", buffer: Buffer.from(facts.join("\n\n")) } } });
  await expect.poll(async () => (await read<Data[]>(`${base}/sources`)).every((d) => d.status === "parsed"), { timeout: 90_000 }).toBe(true);
  await send(`${base}/snapshots`, { chunk_config: { max_chars: 200 } });
  await expect.poll(async () => (await read<Data[]>(`${base}/snapshots`)).length, { timeout: 60_000 }).toBe(1);
  const save = async (change: (n: { id: string; type: string; params: Data }) => void) => {
    const draft = await read<{ spec: { nodes: { id: string; type: string; params: Data }[] }; etag: string }>(`${base}/pipelines/default/draft`);
    draft.spec.nodes.forEach(change);
    expect((await api.put(`${base}/pipelines/default/draft`, { data: draft.spec, headers: { "If-Match": String(draft.etag) } })).ok()).toBe(true);
  };
  await save((n) => { if (n.type === "index.dense") n.params.embedder = "hash"; });
  await send(`${base}/indexes`);
  await expect.poll(async () => (await read<Data[]>(`${base}/jobs`)).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 }).toBe("succeeded");
  const v1 = (await send<{ id: string }>(`${base}/pipelines/default/versions`, { note: "기본" })).id;
  await save((n) => { if (n.id === "fuse") n.params.top = 1; });
  const v2 = (await send<{ id: string }>(`${base}/pipelines/default/versions`, { note: "좁게" })).id;
  const did = (await send<{ id: string }>(`${base}/datasets`, { name: "기준" })).id;
  await send(`${base}/datasets/${did}:import`, { format: "csv", text: `question,answerable,type,gold_doc,gold_quote\n${facts.map((f) => `${f.split(" ").slice(0, 2).join(" ")} 규정은?,true,fact,규정.md,${f}`).join("\n")}` });
  for (const c of await read<Data[]>(`${base}/datasets/${did}/cases`)) await api.patch(`${base}/cases/${String(c.id)}`, { data: { review_status: "reviewed" } });
  const frozen = (await send<{ frozen: { id: string } }>(`${base}/datasets/${did}:freeze`)).frozen.id;
  const xid = (await send<{ id: string }>(`${base}/experiments`, { name: "규칙", dataset_id: frozen, split: "dev" })).id;
  for (const version_id of [v1, v2]) await send(`${base}/experiments/${xid}/candidates`, { version_id });
  await expect.poll(async () => (await read<{ candidates: Data[] }>(`${base}/experiments/${xid}`)).candidates.map((c) => c.status), { timeout: 90_000 }).toEqual(["succeeded", "succeeded"]);
  return { pid, xid };
}

test("답변 규칙이 섞이면 우수 후보 대신 이유와 다음 할 일을 보인다", async ({ page }) => {
  test.setTimeout(240_000);
  const { pid, xid } = await setup(page);
  await page.goto(`/projects/${pid}/experiments/${xid}`);
  await expect(page.getByRole("heading", { name: new RegExp(TITLE) })).toBeVisible();
  await expect(page.getByText("답변 규칙이 달라 우수 후보를 표시하지 않아요.")).toHaveCount(0); // 섞이지 않은 실험은 그대로다
  await expect(page.getByText("Pareto", { exact: true }).first()).toBeVisible();

  await page.route(`**/api/v1/projects/${pid}/experiments/${xid}`, async (route) => {
    const r = await route.fetch();
    const body = (await r.json()) as { data: Data };
    body.data = { ...body.data, pareto: [], mixed_answer_rules: [{ label: "A", version: null }, { label: "B", version: "9" }] };
    await route.fulfill({ response: r, json: body });
  });
  mkdirSync(SHOTS, { recursive: true });
  for (const [lang, reason, rules] of [
    ["ko", "답변 규칙이 달라 우수 후보를 표시하지 않아요.", "A: 규칙 기록 없음 · B: 규칙 9"],
    ["en", "No best candidate is marked because the answer rules differ.", "A: rules not recorded · B: rules 9"],
  ] as const) {
    await page.evaluate((l) => window.localStorage.setItem("rag-studio.lang", l), lang);
    await page.reload();
    await expect(page.getByText(reason)).toBeVisible();
    await expect(page.getByText(rules)).toBeVisible();
    await expect(page.getByText("Pareto", { exact: true })).toHaveCount(0);
    await expect(page.locator("figcaption")).toContainText("A: ");
    for (const width of [360, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: `${lang} ${width}` }).toBeLessThanOrEqual(0);
      await page.getByText(reason).scrollIntoViewIfNeeded();
      await page.waitForTimeout(400); // 옆 메뉴가 접히는 움직임이 끝난 뒤에 찍는다
      await page.screenshot({ path: `${SHOTS}/${lang}-${width}.png` });
    }
    const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    expect(bad.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
  }
});
