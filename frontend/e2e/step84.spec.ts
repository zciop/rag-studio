import { expect, test } from "@playwright/test";

test("자료 업로드부터 주제 추천 및 첫 로컬 RAG 만들기", async ({ page }) => {
  const res = await page.request.post("/api/v1/projects", { data: { name: "간편 RAG E2E" } });
  expect(res.ok()).toBeTruthy();
  const pid = (await res.json()).data.id;
  await page.goto(`/projects/${pid}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles({
    name: "manual.txt", mimeType: "text/plain",
    buffer: Buffer.from("프린터 매뉴얼. 오류 E42가 발생하면 전원을 확인하세요. 먼저 전원을 끈 뒤 켜세요."),
  });
  await page.getByRole("button", {name:"추천받고 시작하기"}).click();
  await expect(page.getByText("이 자료로 만들 수 있는 것")).toBeVisible({timeout:30000});
  await expect(page.getByText("문제 해결 도우미", {exact:true})).toBeVisible();
  await page.getByRole("button", {name:"이 목적 사용하기"}).first().click();
  const recovery = page.getByRole("checkbox", {name:"인용 누락 시 로컬 모델로 한 번 다시 답변하기 (실험)"});
  await expect(recovery).toHaveCount(0);
  await page.getByLabel("답변 방식").selectOption("ollama");
  await expect(recovery).not.toBeChecked();
  await recovery.check();
  await page.getByLabel("답변 방식").selectOption("extractive");
  await expect(recovery).toHaveCount(0);
  await page.getByLabel("답변 방식").selectOption("ollama");
  await expect(recovery).not.toBeChecked();
  await page.getByLabel("답변 방식").selectOption("extractive");
  await page.getByRole("button", {name:"자료 준비하기", exact:true}).click();
  await page.getByRole("button", {name:"첫 구성 적용하고 질문하기"}).click({timeout:30000});
  await expect(page).toHaveURL(new RegExp(`/projects/${pid}/playground`));
  await page.getByRole("textbox", {name:"질문", exact:true}).fill("오류 E42가 발생하면 무엇을 확인해야 하나요?");
  await page.getByRole("button", {name:"실행", exact:true}).click();
  await expect(page.locator(".answer")).toContainText("전원", {timeout:30000});
  await expect(page.getByLabel("인용", {exact:true})).toBeVisible();
});


test("로컬 인용 복구의 요청 계약과 준비 상태", async ({ page }) => {
  const res = await page.request.post("/api/v1/projects", { data: { name: "로컬 복구 요청 E2E" } });
  expect(res.ok()).toBeTruthy();
  const pid = (await res.json()).data.id;
  await page.goto(`/projects/${pid}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles({
    name: "manual.txt", mimeType: "text/plain",
    buffer: Buffer.from("프린터 매뉴얼. 오류 E42가 발생하면 전원을 확인하세요."),
  });
  await page.getByRole("button", {name:"추천받고 시작하기"}).click();
  await expect(page.getByText("이 자료로 만들 수 있는 것")).toBeVisible({timeout:30000});
  await page.getByRole("button", {name:"이 목적 사용하기"}).first().click();
  // This browser test checks the request contract, not real model installation.
  // The backend first-build API and actual Ollama are tested separately.
  const requests: Array<{phase: string; ollama_model: string; recover_missing_citation: boolean}> = [];
  await page.route(`**/api/v1/projects/${pid}/first-build`, async route => {
    const body = route.request().postDataJSON();
    requests.push(body);
    await route.fulfill({json: {data: {status: body.phase === "finish" ? "active" : "ready", job_id: null}}});
  });
  await page.getByLabel("답변 방식").selectOption("ollama");
  await page.getByLabel("설치된 Ollama 모델 이름").fill("qwen2.5:1.5b");
  const recovery = page.getByRole("checkbox", {name:"인용 누락 시 로컬 모델로 한 번 다시 답변하기 (실험)"});
  await expect(recovery).toHaveAccessibleDescription(/기본값은 꺼짐/);
  await page.getByRole("button", {name:"자료 준비하기", exact:true}).click();
  await expect(page.getByRole("button", {name:"첫 구성 적용하고 질문하기"})).toBeEnabled();
  expect(requests[0]).toMatchObject({phase:"prepare", ollama_model:"qwen2.5:1.5b", recover_missing_citation:false});
  await recovery.check();
  await expect(page.getByRole("button", {name:"첫 구성 적용하고 질문하기"})).toHaveCount(0);
  await page.getByRole("button", {name:"자료 준비하기", exact:true}).click();
  await expect(page.getByRole("button", {name:"첫 구성 적용하고 질문하기"})).toBeEnabled();
  expect(requests[1]).toMatchObject({phase:"prepare", ollama_model:"qwen2.5:1.5b", recover_missing_citation:true});
  await page.getByRole("button", {name:"첫 구성 적용하고 질문하기"}).click();
  await expect(page).toHaveURL(new RegExp(`/projects/${pid}/playground`));
  expect(requests[2]).toMatchObject({phase:"finish", ollama_model:"qwen2.5:1.5b", recover_missing_citation:true});
});


test("추천을 다시 불러오는 동안 입력한 로컬 모델 이름이 유지된다", async ({ page }) => {
  const res = await page.request.post("/api/v1/projects", { data: { name: "추천 재로드 입력 유지 E2E" } });
  expect(res.ok()).toBeTruthy();
  const pid = (await res.json()).data.id;
  await page.goto(`/projects/${pid}/sources`);
  await page.getByLabel("자료 파일 선택").setInputFiles({
    name: "manual.txt", mimeType: "text/plain",
    buffer: Buffer.from("프린터 매뉴얼. 오류 E42가 발생하면 전원을 확인하세요."),
  });
  await page.getByRole("button", {name:"추천받고 시작하기"}).click();
  await expect(page.getByText("이 자료로 만들 수 있는 것")).toBeVisible({timeout:30000});
  await page.getByLabel("답변 방식").selectOption("ollama");
  // 실제 서버 응답을 그대로 쓰되, 다음 추천 응답만 입력이 끝날 때까지 붙잡는다.
  let release = () => {};
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route(`**/api/v1/projects/${pid}/recommendations`, async route => { await held; await route.continue(); });
  const model = page.getByLabel("설치된 Ollama 모델 이름");
  await model.click();
  await page.keyboard.type("qwen");
  const reloading = page.waitForRequest(`**/api/v1/projects/${pid}/recommendations`);
  // 키보드로 목적을 고르는 대신 클릭 이벤트만 보내 입력란의 포커스를 유지한다.
  await page.getByRole("button", {name:"이 목적 사용하기"}).first().dispatchEvent("click");
  await reloading;
  await expect(page.getByText("스냅샷 통계 분석 중")).toBeVisible();
  await page.keyboard.type("2.5:1.5b");
  release();
  await expect(page.getByRole("button", {name:"자료 준비하기", exact:true})).toBeEnabled();
  await expect(model).toHaveValue("qwen2.5:1.5b");
});
