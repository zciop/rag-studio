import { defineConfig } from "@playwright/test";

// 실제 백엔드(rag-studio)가 빌드된 화면을 제공하는 상태로 E2E를 돈다. mock 없음.
// 다른 작업 폴더의 E2E와 동시에 돌릴 때만 RAG_E2E_PORT로 바꾼다. CI는 기본값을 쓴다.
const PORT = Number(process.env.RAG_E2E_PORT ?? 8790);

export default defineConfig({
  testDir: "./e2e",
  outputDir: "./e2e-results",
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  // 실제 백엔드(색인·질의)로 도는 E2E라 CI 러너가 느리면 5초 기본 대기로는 간헐 실패가 난다(PR #16·#18).
  expect: { timeout: 15_000 },
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    locale: "ko-KR",
    trace: "retain-on-failure",
  },
  webServer: {
    command: `uv run python ../scripts/e2e_server.py ${PORT}`,
    url: `http://127.0.0.1:${PORT}/api/v1/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: "pipe",
    stderr: "pipe",
  },
});
