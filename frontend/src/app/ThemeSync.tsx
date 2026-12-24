import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type GeneralSettings } from "../api/client";
import { resolveTheme, setTheme, type ThemePreference } from "./theme";

export type Theme = GeneralSettings["theme"];
export { resolveTheme } from "./theme";

/**
 * 서버 설정(settings/general.theme)을 DOM 테마에 반영한다.
 * - light / dark: 명시값이므로 localStorage("rag-studio-theme")에도 기록해 다음 첫 페인트부터 일치시킨다.
 * - system: OS 설정을 따르고 localStorage는 건드리지 않는다(인라인 스크립트의 임시값을 덮어쓴다).
 */
export function ThemeSync() {
  const settings = useQuery({ queryKey: ["settings", "general"], queryFn: () => api.get<GeneralSettings>("/settings/general") });
  const theme: Theme | undefined = settings.data?.theme;
  useEffect(() => {
    if (!theme) return;
    if (theme === "light" || theme === "dark") {
      setTheme(theme);
      return;
    }
    const preference: ThemePreference = theme;
    const media = typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : undefined;
    const apply = () => setTheme(resolveTheme(preference, media?.matches ?? false), { persist: false });
    apply();
    media?.addEventListener("change", apply);
    return () => media?.removeEventListener("change", apply);
  }, [theme]);
  return null;
}
