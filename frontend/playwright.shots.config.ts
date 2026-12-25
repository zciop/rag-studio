import base from "./playwright.config";

// README에 넣는 영어 화면을 찍는다. 검사가 아니라 그림 만들기라서 `pnpm e2e`에는 들어가지 않는다.
// 실행: pnpm exec playwright test --config playwright.shots.config.ts
export default { ...base, testDir: "./e2e/shots", testMatch: "*.shots.ts" };
