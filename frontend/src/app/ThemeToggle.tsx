// 사이드바 하단 라이트/다크 토글. Sun/Moon 아이콘 두 개짜리 세그먼트.
// 누르면 즉시 DOM·localStorage("rag-studio-theme")에 반영하고 서버 설정(settings/general.theme)도 함께 맞춘다.
import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type GeneralSettings } from "../api/client";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { Icon } from "./icons";
import { getTheme, setTheme, subscribeTheme, type ResolvedTheme } from "./theme";

const OPTIONS: { value: ResolvedTheme; icon: "sun" | "moon"; labelKey: string }[] = [
  { value: "light", icon: "sun", labelKey: "theme.light" },
  { value: "dark", icon: "moon", labelKey: "theme.dark" },
];

export function ThemeToggle() {
  const { t } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();
  const [theme, setLocalTheme] = useState<ResolvedTheme>(() => getTheme());

  useEffect(() => subscribeTheme(setLocalTheme), []);

  const save = useMutation({
    mutationFn: (next: ResolvedTheme) => api.patch<GeneralSettings>("/settings/general", { theme: next }),
    onSuccess: (data) => {
      qc.setQueryData(["settings", "general"], data);
      void qc.invalidateQueries({ queryKey: ["settings", "general"] });
    },
    onError: () => {
      toast({ tone: "err", message: t("theme.saveFailed") });
      void qc.invalidateQueries({ queryKey: ["settings", "general"] });
    },
  });

  const choose = (next: ResolvedTheme) => {
    if (next === theme) return;
    setTheme(next);
    qc.setQueryData<GeneralSettings>(["settings", "general"], (old) => (old ? { ...old, theme: next } : old));
    save.mutate(next);
  };

  return (
    <div className="theme-toggle" role="radiogroup" aria-label={t("theme.label")}>
      {OPTIONS.map((option) => {
        const active = theme === option.value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            aria-label={t(option.labelKey)}
            title={t(option.labelKey)}
            tabIndex={active ? 0 : -1}
            className={`theme-toggle__item ${active ? "is-active" : ""}`}
            onClick={() => choose(option.value)}
            onKeyDown={(e) => {
              if (!["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown"].includes(e.key)) return;
              e.preventDefault();
              const next = option.value === "light" ? "dark" : "light";
              choose(next);
              const sibling = e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[data-theme-option="${next}"]`);
              sibling?.focus();
            }}
            data-theme-option={option.value}
          >
            <Icon name={option.icon} size={14} />
          </button>
        );
      })}
    </div>
  );
}
