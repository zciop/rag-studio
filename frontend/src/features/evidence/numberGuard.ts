import type { Locator } from "../../api/client";

export interface GuardCell {
  address: string | null;
  value: string | null;
  row?: string | null;
  column?: string | null;
  field?: string | null;
  unit?: string | null;
  evidence_state?: string | null;
  conflict?: { kind?: string; read?: string; source?: string } | null;
  /** 원문에서 자리를 확인하지 못한 칸은 null이다. 이때는 링크를 만들지 않는다. */
  locator?: Locator | null;
}

export interface NumberGuard {
  state: string;
  kind: string;
  token?: string;
  cells: GuardCell[];
  expected: GuardCell[];
}

/** 숫자 확인에서 보류한 답이면 그 칸들. 이전 기록이나 다른 이유의 보류면 null. */
export function numberGuard(generation: Record<string, unknown> | undefined): NumberGuard | null {
  const guard = generation?.number_guard as Partial<NumberGuard> | undefined;
  if (!guard || !Array.isArray(guard.cells) || guard.cells.length === 0) return null;
  return { ...guard, expected: guard.expected ?? [] } as NumberGuard;
}
