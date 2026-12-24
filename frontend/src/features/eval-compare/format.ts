// 비교 카드 값 표기 — backend eval_compare.format_value / format_delta와 같은 규칙.
// 측정되지 않은 값(null)은 0이 아니라 N/A로 표시한다.

import type { Winner } from "./types";
import { tx } from "../../i18n/tx";

function isNumber(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function signed(number: number, digits: number): string {
  const text = `${number >= 0 ? "+" : ""}${number.toFixed(digits)}`;
  const threshold = 0.5 * 10 ** -digits;
  return Math.abs(number) < threshold ? text.slice(1) : text;
}

export function formatValue(value: number | null | undefined, unit: string, currency?: string | null): string {
  if (!isNumber(value)) return "N/A";
  if (unit === "ratio") return `${(value * 100).toFixed(2)}%`;
  if (unit === "ms") return `${value.toFixed(2)} ms`;
  if (unit === "usd") return Math.abs(value) < 1 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
  if (unit === "krw") return tx("{0}원", Math.round(value).toLocaleString("ko-KR"));
  if (unit === "mixed") {
    const cur = (currency ?? "").toUpperCase();
    if (cur === "KRW") return tx("{0}원", Math.round(value).toLocaleString("ko-KR"));
    if (cur === "USD") return Math.abs(value) < 1 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
    return value.toFixed(4);
  }
  return value.toFixed(4);
}

export function formatDelta(delta: number | null | undefined, unit: string): string {
  if (!isNumber(delta)) return "—";
  if (unit === "ratio") return `${signed(delta * 100, 2)}pp`;
  if (unit === "ms") return `${signed(delta, 2)} ms`;
  if (unit === "usd") return `${signed(delta, Math.abs(delta) < 1 ? 4 : 2)} USD`;
  if (unit === "krw") return tx("{0}원", signed(delta, 0));
  return signed(delta, 4);
}

export function winnerLabel(winner: Winner): string {
  if (winner === "A" || winner === "B") return winner;
  if (winner === "tie") return tx("동률");
  return "—";
}

export function winnerTone(winner: Winner): "ok" | "neutral" {
  return winner === "A" || winner === "B" ? "ok" : "neutral";
}
