// 화면에 바로 적힌 한국어 문구를 그 자리에서 영어로 바꾼다.
// 한국어 문구 자체가 키라서 한국어 화면의 글은 코드에 적힌 그대로이고, 영어는 en.ts 표에서 찾는다.
// 표에 없는 문구는 한국어로 남긴다. 모든 tx("…") 키가 표에 있는지는 tx.test.ts가 검사한다.
import { useSyncExternalStore } from "react";
import type { Lang } from "./messages";
import { EN } from "./en";
import { agree } from "./plural";
import { MESSAGES } from "./errors-en";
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

/** 화면 언어는 그대로 두고 한 번만 다른 언어로 글을 만든다(두 언어로 내려받는 보고서). fn은 바로 끝나야 한다. */
export function inLang<T>(lang: Lang, fn: () => T): T {
  const before = current;
  current = lang;
  try {
    return fn();
  } finally {
    current = before;
  }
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
  return (current === "en" ? agree(template, args) : template).replace(/\{(\d+)\}/g, (whole, digits: string) => {
    const index = Number(digits);
    if (index >= args.length) return whole;
    const value = args[index];
    if (value === null || value === undefined || typeof value === "boolean") return "";
    return Array.isArray(value) ? value.join("") : String(value);
  });
}

const JOINTS = [" | ", " · ", " — ", ": ", ", "];

const TEXTS: Readonly<Record<string, string>> = { ...MESSAGES, ...SERVER };
const HANGUL = /[가-힣]/;

type Pattern = { re: RegExp; en: string };

function toPattern(ko: string, en: string): Pattern {
  const parts = ko.split("{}");
  // "{}개"·"{}원"처럼 글자가 적은 꼴은 숫자·부호에만 맞춘다. "무지개"나 "서울 병원"을 바꾸지 않게 한다.
  const short = (ko.match(/[가-힣]/g) ?? []).length < 5;
  let source = "";
  parts.forEach((part, i) => {
    source += part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (i === parts.length - 1) return;
    source += short && HANGUL.test((parts[i + 1] ?? "").slice(0, 1)) ? "([^가-힣\\s]*?)" : "(.*?)";
  });
  return { re: new RegExp(`^${source}$`, "s"), en };
}

const patterns: Pattern[] = Object.entries(TEXTS)
  .filter(([ko]) => ko.includes("{}"))
  // 고정된 글자가 많은 것부터 맞춰 본다: "{}개" 같은 짧은 꼴이 긴 글을 가로채지 않는다.
  .sort(([a], [b]) => b.replaceAll("{}", "").length - a.replaceAll("{}", "").length)
  .map(([ko, en]) => toPattern(ko, en));

/** 글 전체가 표의 한 줄과 맞을 때만 영어를 돌려준다. */
function whole(text: string): string | undefined {
  const exact = TEXTS[text] ?? EN[text];
  if (exact !== undefined) return exact;
  for (const { re, en } of patterns) {
    const found = re.exec(text);
    if (found)
      return agree(en, found.slice(1)).replace(/\{(\d+)(!?)\}/g, (_, digits: string, name: string) => {
        const value = found[Number(digits) + 1] ?? "";
        return name ? value : sx(value); // {0!}는 사용자가 붙인 이름이라 그대로 둔다
      });
  }
  return undefined;
}

/** 서버가 보낸 한국어 설명을 영어로 바꾼다. 표에 없는 글(사용자가 쓴 글 포함)은 그대로 둔다. */
export function sx(text: string): string;
export function sx(text: string | null | undefined): string | null | undefined;
export function sx(text: string | null | undefined): string | null | undefined {
  if (current !== "en" || !text || !HANGUL.test(text)) return text;
  // 여러 줄이면 줄마다 따로 바꾼다. 첫 줄의 값 자리가 나머지 줄을 통째로 삼키지 않게 한다.
  if (text.includes("\n")) return text.split("\n").map((line) => sx(line)).join("\n");
  const found = whole(text);
  if (found !== undefined) return found;
  if (text.startsWith("| ") && text.endsWith(" |") && !text.includes("\n") && text.length > 3) return `| ${sx(text.slice(2, -2))} |`;
  // 여러 설명을 이어 붙인 글은 이음표마다 나눠, 아는 조각만 바꾼다.
  for (const joint of JOINTS) {
    if (!text.includes(joint)) continue;
    const parts = text.split(joint);
    const changed = parts.map((part) => sx(part));
    // 쉼표는 이름 안에도 흔하다("인사팀, 검색"). 모든 조각을 알 때만 바꾼다.
    if (joint === ", " && changed.some((part, i) => part === parts[i] && HANGUL.test(part))) return text;
    if (changed.some((part, i) => part !== parts[i])) return changed.join(joint);
  }
  return text;
}

/** 사용자가 붙인 이름이 섞인 글. keep의 이름은 표에 같은 말이 있어도 그대로 둔다. */
export function sxKeep(text: string, keep: readonly (string | null | undefined)[]): string {
  if (current !== "en") return text;
  const names = [...new Set(keep.filter((name): name is string => !!name && HANGUL.test(name)))].sort((a, b) => b.length - a.length);
  let hidden = text;
  names.forEach((name, i) => { hidden = hidden.replaceAll(name, `\uE000${i}\uE001`); });
  return sx(hidden).replace(/\uE000(\d+)\uE001/g, (_, digits: string) => names[Number(digits)] ?? "");
}

/** 템플릿 이름·용도. 기본 제공 템플릿만 번역하고 사용자가 만든 것은 쓴 그대로 둔다. */
export function templateText(template: { source?: string }, text: string): string {
  return template.source === "기본 제공" ? sx(text) : text;
}

/** 오류 글. 영어 화면에서는 글에 맞는 영어를, 없으면 오류 코드의 영어 설명을, 그것도 없으면 서버 글을 보여 준다. */
export function errorText(error: { code?: string; message: string }): string {
  if (current !== "en" || !HANGUL.test(error.message)) return error.message;
  return whole(error.message) ?? (error.code ? ERRORS[error.code] : undefined) ?? sx(error.message);
}
