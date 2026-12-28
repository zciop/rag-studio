import type { Locator } from "../../api/client";

/** 원문 화면에서 돌아올 자리. 같은 실행 ID로 질문·원문·비교·실패 분석을 오간다. */
export interface Origin {
  run?: string | null;
  eid?: string | null;
  crid?: string | null;
  /** 강조할 칸 주소. 원문 범위 안에서 하나로 정해질 때만 칸을 강조한다. */
  cell?: string | null;
  view?: "cells";
}

export function sourceHref(pid: string, loc: Locator, from: Origin = {}): string {
  const params = new URLSearchParams({ rev: loc.revision_id });
  if (loc.page) params.set("page", String(loc.page));
  params.set("start", String(loc.char_start));
  params.set("end", String(loc.char_end));
  for (const key of ["run", "eid", "crid", "cell", "view"] as const) if (from[key]) params.set(key, from[key]);
  return `/projects/${pid}/sources/${loc.document_id}/review?${params.toString()}`;
}

/** 블록 글에서 칸 하나가 차지하는 범위(코드 포인트). 칸이 없거나 둘 이상이면 null이라 자리를 지어내지 않는다. */
export function cellRange(text: string, address: string): { start: number; end: number } | null {
  let at = 0;
  const hits: { start: number; end: number }[] = [];
  for (const piece of text.split(" | ")) {
    if (piece.startsWith(`${address} (`) || piece.startsWith(`${address}:`)) hits.push({ start: at, end: at + piece.length });
    at += piece.length + 3;
  }
  const only = hits.length === 1 ? hits[0] : undefined;
  if (!only) return null;
  const points = (n: number) => Array.from(text.slice(0, n)).length;
  return { start: points(only.start), end: points(only.end) };
}
