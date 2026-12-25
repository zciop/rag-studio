import { useQuery } from "@tanstack/react-query";
import { api, type BudgetSettings } from "../api/client";
import { tx } from "../i18n/tx";

/** 사용자가 적은 환율로 원화 옆에 붙일 달러 글을 만든다. 환율이 없으면 빈 글이다(환율을 짐작하지 않는다). */
export function useUsd(): (won: number | null | undefined) => string {
  const q = useQuery({ queryKey: ["settings", "budget"], queryFn: () => api.get<BudgetSettings>("/settings/budget") });
  const rate = q.data?.krw_per_usd ?? 0;
  return (won) => {
    if (!rate || won === null || won === undefined) return "";
    const usd = won / rate;
    return ` ${tx("(약 ${0})", usd.toFixed(usd > 0 && usd < 0.1 ? 4 : 2))}`;
  };
}
