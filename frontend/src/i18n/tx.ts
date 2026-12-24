// 화면에 바로 적힌 한국어 문구를 그 자리에서 영어로 바꾼다.
// 한국어 문구 자체가 키라서 한국어 화면의 글은 코드에 적힌 그대로이고, 영어는 en.ts 표에서 찾는다.
// 표에 없는 문구는 한국어로 남긴다. 모든 tx("…") 키가 표에 있는지는 tx.test.ts가 검사한다.
import { useSyncExternalStore } from "react";
import type { Lang } from "./messages";
import { EN } from "./en";
import { ERRORS, SERVER } from "./server-en";

let current: Lang = "ko";
const listeners = new Set<() => void>();

export function setTxLang(lang: Lang): void {
  if (lang === current) return;
  current = lang;
  listeners.forEach((notify) => notify());
}

export function txLang(): Lang {
  return current;
}

function subscribe(notify: () => void): () => void {
  listeners.add(notify);
  return () => listeners.delete(notify);
}

/** 날짜·시각 표기에 쓰는 지역. */
export function localeTag(): string {
  return current === "en" ? "en-US" : "ko-KR";
}

/** 언어가 바뀌면 이 훅을 부른 화면을 다시 그린다. */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, txLang, txLang);
}

/** "{0}개" 같은 자리에 값을 넣는다. 화면에 직접 쓸 때처럼 null·undefined·boolean은 빈 글이 된다. */
export function tx(ko: string, ...args: unknown[]): string {
  const template = current === "en" ? (EN[ko] ?? ko) : ko;
  if (args.length === 0) return template;
  return template.replace(/\{(\d+)\}/g, (whole, digits: string) => {
    const index = Number(digits);
    if (index >= args.length) return whole;
    const value = args[index];
    if (value === null || value === undefined || typeof value === "boolean") return "";
    return Array.isArray(value) ? value.join("") : String(value);
  });
}

const JOINTS = ["\n", " | ", " · ", " — ", ": ", ", "];

const patterns: { re: RegExp; en: string }[] = Object.entries(SERVER)
  .filter(([ko]) => ko.includes("{}"))
  // 고정된 글자가 많은 것부터 맞춰 본다: "{}개" 같은 짧은 꼴이 긴 글을 가로채지 않는다.
  .sort(([a], [b]) => b.replaceAll("{}", "").length - a.replaceAll("{}", "").length)
  .map(([ko, en]) => ({
    re: new RegExp(`^${ko.split("{}").map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("(.*?)")}$`, "s"),
    en,
  }));

/** 서버가 보낸 한국어 설명을 영어로 바꾼다. 표에 없는 글(사용자가 쓴 글 포함)은 그대로 둔다. */
export function sx(text: string): string;
export function sx(text: string | null | undefined): string | null | undefined;
export function sx(text: string | null | undefined): string | null | undefined {
  if (current !== "en" || !text || !/[가-힣]/.test(text)) return text;
  const exact = SERVER[text] ?? EN[text];
  if (exact !== undefined) return exact;
  for (const { re, en } of patterns) {
    const found = re.exec(text);
    if (found) return en.replace(/\{(\d+)\}/g, (_, digits: string) => sx(found[Number(digits) + 1] ?? ""));
  }
  if (text.startsWith("| ") && text.endsWith(" |") && !text.includes("\n") && text.length > 3) return `| ${sx(text.slice(2, -2))} |`;
  // 여러 설명을 이어 붙인 글은 이음표마다 나눠, 아는 조각만 바꾼다.
  for (const joint of JOINTS) {
    if (!text.includes(joint)) continue;
    const parts = text.split(joint);
    const changed = parts.map((part) => sx(part));
    if (changed.some((part, i) => part !== parts[i])) return changed.join(joint);
  }
  return text;
}

/** 오류 글. 영어 화면에서는 오류 코드의 영어 설명을, 없으면 서버 글을 보여 준다. */
export function errorText(error: { code?: string; message: string }): string {
  if (current !== "en") return error.message;
  return (error.code ? ERRORS[error.code] : undefined) ?? sx(error.message);
}
