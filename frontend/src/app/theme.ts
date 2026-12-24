// 테마 상태(라이트/다크). 사이드바 토글이 localStorage("rag-studio-theme")에 저장하고,
// index.html의 인라인 스크립트가 첫 페인트 전에 같은 값을 읽어 깜박임을 막는다.
// 서버 설정(settings/general.theme)은 ThemeSync가 읽어 명시값(light/dark)일 때 이 상태를 맞춘다.

export type ResolvedTheme = "light" | "dark";
export type ThemePreference = ResolvedTheme | "system";

export const THEME_STORAGE_KEY = "rag-studio-theme";
export const DEFAULT_THEME: ResolvedTheme = "light";

let currentTheme: ResolvedTheme = DEFAULT_THEME;
const listeners = new Set<(theme: ResolvedTheme) => void>();

function isResolvedTheme(value: unknown): value is ResolvedTheme {
  return value === "light" || value === "dark";
}

export function resolveTheme(theme: ThemePreference, systemDark: boolean): ResolvedTheme {
  return theme === "system" ? (systemDark ? "dark" : "light") : theme;
}

export function readStoredTheme(): ResolvedTheme | null {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    return isResolvedTheme(stored) ? stored : null;
  } catch {
    return null;
  }
}

export function writeStoredTheme(theme: ResolvedTheme): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    // 저장소를 쓸 수 없으면 이번 세션에만 적용한다.
  }
}

export function systemPrefersDark(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function applyTheme(theme: ResolvedTheme): void {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
}

export function getTheme(): ResolvedTheme {
  return currentTheme;
}

export function subscribeTheme(listener: (theme: ResolvedTheme) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 현재 테마를 DOM과 상태에 반영한다. persist=false면 localStorage를 건드리지 않는다(시스템 따름용). */
export function setTheme(theme: ResolvedTheme, options: { persist?: boolean } = {}): void {
  currentTheme = theme;
  applyTheme(theme);
  if (options.persist !== false) writeStoredTheme(theme);
  listeners.forEach((listener) => listener(theme));
}

/** 첫 렌더 전에 호출한다. 저장된 선택이 있으면 즉시 적용하고, 없으면 라이트(A안)로 시작한다. */
export function initTheme(): ResolvedTheme {
  const next = readStoredTheme() ?? DEFAULT_THEME;
  currentTheme = next;
  applyTheme(next);
  return next;
}
