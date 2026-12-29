// 상태 → 배지 색·문구 (파랑=진행, 초록=완료, 주황=확인 필요, 빨강=실패. 글자를 항상 함께 쓴다)
import type { JobStatus, ParseStatus } from "../api/client";
import type { Tone } from "./ui";
import { tx, localeTag } from "../i18n/tx";

export const PARSE_STATUS: Record<ParseStatus, { tone: Tone; label: string }> = {
  pending: { tone: "progress", get label() { return tx("처리 중"); } },
  parsed: { tone: "ok", get label() { return tx("완료"); } },
  needs_ocr: { tone: "warn", get label() { return tx("OCR 필요"); } },
  error: { tone: "err", get label() { return tx("오류"); } },
};

export const JOB_STATUS: Record<JobStatus, { tone: Tone; label: string }> = {
  queued: { tone: "progress", get label() { return tx("대기"); } },
  running: { tone: "progress", get label() { return tx("실행 중"); } },
  succeeded: { tone: "ok", get label() { return tx("완료"); } },
  partial: { tone: "warn", get label() { return tx("부분 성공"); } },
  failed: { tone: "err", get label() { return tx("실패"); } },
  cancelled: { tone: "neutral", get label() { return tx("취소됨"); } },
  interrupted: { tone: "warn", get label() { return tx("중단됨"); } },
};

export const JOB_KIND: Record<string, string> = {
  get ingest() { return tx("자료 처리"); },
  get "snapshot.create"() { return tx("스냅샷 만들기"); },
  get "index.build"() { return tx("색인 만들기"); },
  get "evaluation.run"() { return tx("평가 실행"); },
  get "auto.design"() { return tx("자동 구성"); },
  get "tool.run"() { return tx("작업 도구"); },
  get "auto.questions"() { return tx("평가 문항 만들기"); },
  get "export.build"() { return tx("내보내기 생성"); },
  get "export.verify"() { return tx("독립 실행 검증"); },
};

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function formatTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString(localeTag(), { dateStyle: "short", timeStyle: "medium" }) : "—";
}
