import { expect, test, type Page } from "@playwright/test";

// README 첫 화면의 영어 그림 4장. 실제 백엔드에 지어낸 사내 규정을 올리고 실제로 색인·질의·평가한 화면을 찍는다.
const OUT = "../docs/screenshots/en";
const FACTS: [string, string, string][] = [
  ["Leave policy.md", "How many days of annual leave do employees get each year?", "Employees receive 15 days of paid annual leave each year."],
  ["Leave policy.md", "How early must annual leave be requested?", "Annual leave must be requested at least one day in advance."],
  ["Leave policy.md", "In what blocks can a half day be taken?", "A half day of leave is taken in blocks of four hours."],
  ["Leave policy.md", "Who can apply for a sabbatical?", "Employees with ten years of service can apply for a sabbatical."],
  ["Leave policy.md", "Which team approves family care leave?", "Family care leave is approved by the people team."],
  ["Leave policy.md", "Does unused annual leave carry over?", "Unused annual leave does not carry over to the next year."],
  ["Leave policy.md", "Where is sick leave requested?", "Sick leave is requested in the approval system."],
  ["Travel policy.md", "What is the nightly hotel limit for domestic trips?", "Hotels on domestic trips are reimbursed up to 120 dollars per night."],
  ["Travel policy.md", "What is the mileage rate for a private car?", "Private car use is paid at 25 cents per kilometer."],
  ["Travel policy.md", "How much is the daily allowance?", "The daily allowance on business trips is 20 dollars."],
  ["Travel policy.md", "When are travel expense documents due?", "Travel expense documents are due within seven days of returning."],
  ["Travel policy.md", "Which department books flights?", "Flights are booked by the general affairs department."],
  ["Travel policy.md", "Is travel insurance required for overseas trips?", "Travel insurance is required for every overseas trip."],
  ["Travel policy.md", "How long are corporate card receipts kept?", "Corporate card receipts are kept until the expense report is settled."],
  // 비교 화면에 견줄 문항이 충분하도록 이름만 다른 비슷한 규정을 더한다. 좁은 검색은 이런 글을 헷갈린다.
  ...["Cedar", "Maple", "Birch", "Aspen", "Willow", "Rowan", "Hazel", "Alder", "Linden", "Juniper", "Laurel", "Spruce", "Poplar", "Cypress", "Magnolia", "Hawthorn", "Chestnut", "Elder"].flatMap(
    (room, i): [string, string, string][] => [
      ["Room guide.md", `How many people fit in the ${room} room?`, `The ${room} room holds ${4 + i} people and has a screen.`],
      ["Room guide.md", `On which floor is the ${room} room?`, `The ${room} room is on floor ${2 + (i % 7)} next to the elevator.`],
    ],
  ),
];

async function shot(page: Page, name: string) {
  await expect(page.locator("#main")).toHaveAttribute("aria-busy", "false");
  await expect(page.locator("main .spinner")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate(() => window.scrollTo(0, 0));
  // 영어 화면에 한글이 남아 있으면 그림을 만들지 않는다(언어 전환 버튼과 노드 안의 값은 라틴 문자다).
  const korean = await page.evaluate(() => (document.querySelector("main") as HTMLElement).innerText.match(/[^\n]*[가-힣][^\n]*/g) ?? []);
  expect(korean, `${name}에 남은 한국어`).toEqual([]);
  await page.screenshot({ path: `${OUT}/${name}.png` });
}

test("README 영어 화면", async ({ page }) => {
  test.setTimeout(300_000);
  const api = page.request;
  const ok = async (r: { ok(): boolean; text(): Promise<string>; json(): Promise<unknown> }) => {
    expect(r.ok(), await r.text()).toBe(true);
    return ((await r.json()) as { data: any }).data; // eslint-disable-line @typescript-eslint/no-explicit-any
  };
  const pid = (await ok(await api.post("/api/v1/projects", { data: { name: "Company handbook", template_id: "builtin-hybrid" } }))).id as string;
  const root = `/api/v1/projects/${pid}`;
  const docs: Record<string, string> = {};
  for (const [name, , quote] of FACTS) docs[name] = (docs[name] ?? `# ${name.replace(".md", "")}\n`) + `\n${quote}\n`;
  for (const [name, text] of Object.entries(docs)) {
    await ok(await api.post(`${root}/sources`, { multipart: { files: { name, mimeType: "text/markdown", buffer: Buffer.from(text) } } }));
  }
  await expect
    .poll(async () => ((await ok(await api.get(`${root}/sources`))) as { status: string }[]).filter((x) => x.status === "parsed").length, { timeout: 90_000 })
    .toBe(Object.keys(docs).length);
  await ok(await api.post(`${root}/snapshots`, { data: { chunk_config: { max_chars: 200 } } }));
  await expect.poll(async () => (await ok(await api.get(`${root}/snapshots`))).length, { timeout: 60_000 }).toBe(1);

  const save = async (change: (n: { id: string; type: string; params: Record<string, unknown> }) => void, note: string) => {
    const draft = await ok(await api.get(`${root}/pipelines/default/draft`));
    draft.spec.nodes.forEach(change);
    await ok(await api.put(`${root}/pipelines/default/draft`, { data: draft.spec, headers: { "If-Match": String(draft.etag) } }));
    return note;
  };
  // 새 프로젝트의 기본 구성에는 답변 노드가 없어서 추출형 답변을 더한다. 의미 검색은 시험용 해시 임베딩이다.
  const first = await ok(await api.get(`${root}/pipelines/default/draft`));
  for (const n of first.spec.nodes) if (n.type === "index.dense") n.params.embedder = "hash";
  first.spec.nodes.push({ id: "ans", type: "answer.extractive", params: {} });
  first.spec.edges.push(["q", "ans"], ["fuse", "ans"]);
  first.spec.lanes.online.push("ans");
  await ok(await api.put(`${root}/pipelines/default/draft`, { data: first.spec, headers: { "If-Match": String(first.etag) } }));
  await ok(await api.post(`${root}/indexes`, { data: {} }));
  await expect
    .poll(async () => ((await ok(await api.get(`${root}/jobs`))) as { kind: string; status: string }[]).find((j) => j.kind === "index.build")?.status, { timeout: 90_000 })
    .toBe("succeeded");
  const v1 = (await ok(await api.post(`${root}/pipelines/default/versions`, { data: { note: "Baseline" } }))).id;
  await ok(await api.post(`${root}/pipelines/default/versions/${v1}:activate`));
  const note = await save((n) => {
    if (n.id === "bm25" || n.id === "dense") n.params.k = 1;
    if (n.id === "fuse") n.params.top = 1;
  }, "Narrow retrieval");
  const v2 = (await ok(await api.post(`${root}/pipelines/default/versions`, { data: { note } }))).id;

  const did = (await ok(await api.post(`${root}/datasets`, { data: { name: "Handbook questions" } }))).id;
  const csv = "question,answerable,type,gold_doc,gold_quote\n" + FACTS.map(([name, question, quote]) => `${question},true,fact,${name},${quote}`).join("\n");
  expect((await ok(await api.post(`${root}/datasets/${did}:import`, { data: { format: "csv", text: csv } }))).added).toBe(FACTS.length);
  for (const c of await ok(await api.get(`${root}/datasets/${did}/cases`))) {
    await ok(await api.patch(`${root}/cases/${c.id}`, { data: { review_status: "reviewed" } }));
  }
  const ev = (await ok(await api.post(`${root}/evaluations`, { data: { dataset_id: did, version_id: v1, mode: "answer", k: 5 } }))).evaluation_id;
  await expect
    .poll(async () => { const s = await ok(await api.get(`${root}/evaluations/${ev}`)); return s.ended_at ? s.executed === s.total : false; }, { timeout: 120_000 })
    .toBe(true);

  await ok(await api.post(`${root}/datasets/${did}:freeze`));
  const exp = (await ok(await api.post(`${root}/experiments`, { data: { name: "Retrieval depth", dataset_id: did, split: "dev", mode: "retrieve", k: 5 } }))).id;
  for (const version_id of [v1, v2]) await ok(await api.post(`${root}/experiments/${exp}/candidates`, { data: { version_id } }));
  await expect
    .poll(async () => {
      const jobs = (await ok(await api.get(`${root}/jobs`))) as { status: string }[];
      return jobs.filter((j) => j.status === "queued" || j.status === "running").length;
    }, { timeout: 120_000 })
    .toBe(0);

  await api.patch("/api/v1/settings/general", { data: { theme: "light" } });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.evaluate(() => window.localStorage.setItem("rag-studio.lang", "en"));

  await page.goto(`/projects/${pid}/builder`);
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.locator(".react-flow__node").first()).toBeVisible();
  await page.waitForTimeout(800);
  await shot(page, "builder");

  await page.goto(`/projects/${pid}/playground`);
  await page.locator(".console__q").fill(FACTS[0]![1]);
  await page.locator("form.console button[type=submit]").click();
  await expect(page.locator("main").getByText(/15 days of paid annual leave/).first()).toBeVisible();
  await shot(page, "playground");

  await page.goto(`/projects/${pid}/evaluations/${ev}`);
  await expect(page.getByRole("heading", { name: "Evaluation results" })).toBeVisible();
  await shot(page, "evaluation");

  await page.goto(`/projects/${pid}/experiments/${exp}`);
  await page.getByRole("button", { name: "Test the difference" }).click();
  await expect(page.getByText(/95%/).first()).toBeVisible();
  await shot(page, "experiment");
});
