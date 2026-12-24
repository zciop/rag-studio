import { beforeEach, describe, expect, it } from "vitest";
import { THEME_STORAGE_KEY, getTheme, initTheme, readStoredTheme, resolveTheme, setTheme, writeStoredTheme } from "./theme";

describe("테마 저장·적용", () => {
  beforeEach(() => {
    window.localStorage.clear();
    delete document.documentElement.dataset.theme;
  });

  it("저장값이 없으면 라이트(A안)로 시작한다", () => {
    expect(readStoredTheme()).toBeNull();
    expect(initTheme()).toBe("light");
    expect(document.documentElement.dataset.theme).toBe("light");
  });

  it("localStorage의 rag-studio-theme 값이 첫 적용에 쓰인다", () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, "dark");
    expect(initTheme()).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("알 수 없는 저장값은 무시하고 라이트로 시작한다", () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, "neon");
    expect(initTheme()).toBe("light");
  });

  it("setTheme은 DOM·저장소를 함께 바꾸고, persist=false면 저장소는 그대로 둔다", () => {
    initTheme();
    setTheme("dark");
    expect(getTheme()).toBe("dark");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");

    setTheme("light", { persist: false });
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });

  it("writeStoredTheme은 유효한 값만 저장한다", () => {
    writeStoredTheme("light");
    expect(readStoredTheme()).toBe("light");
    expect(resolveTheme("system", true)).toBe("dark");
    expect(resolveTheme("system", false)).toBe("light");
    expect(resolveTheme("dark", false)).toBe("dark");
  });
});
