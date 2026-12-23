import "@testing-library/jest-dom/vitest";

// 단위 테스트는 E2E(playwright.config.ts locale: ko-KR)와 같은 한국어 환경에서 돈다.
// 언어 기본값 규칙은 resolveLanguage()와 navigator.language를 직접 바꿔 검증한다.
Object.defineProperty(window.navigator, "language", { value: "ko-KR", configurable: true });
