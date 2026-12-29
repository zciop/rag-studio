// 작업 도구와 목적 화면이 함께 쓰는 이름. 상태는 글자로도 보인다.
import type { Tone } from "../../components/ui";
import { tx } from "../../i18n/tx";

export const TOOL: Record<string, { name: () => string; what: () => string }> = {
  practice: { name: () => tx("복습 문제 풀기"), what: () => tx("자료에 답이 있는 문제를 만들고, 풀고 나면 정답과 근거를 보여 줘요. 틀린 문제는 모아 다시 풀어요.") },
  claims: { name: () => tx("주장별 근거 찾기"), what: () => tx("주장마다 자료를 비교해 뒷받침하는 근거, 서로 다른 값, 다루지 않은 자료를 보고서로 정리해요.") },
  pipeline: { name: () => tx("구성 점검하기"), what: () => tx("지금 구성을 같은 조건으로 다시 재서 결과가 같은지 보고, 다른 버전과 견주고, 설정을 내려받아요.") },
  needs: { name: () => tx("문제와 요구사항 정리하기"), what: () => tx("자료에 적힌 사용자 문제와 요구사항을 모으고, 확인하지 않은 추론은 따로 적어요.") },
};
export const ROLE: Record<string, () => string> = {
  student: () => tx("학생"), teacher: () => tx("교육자"), researcher: () => tx("연구자"), developer: () => tx("개발자"),
  designer_pm: () => tx("디자이너·PM"), worker: () => tx("실무자"), general: () => tx("그 밖"),
};
export const MISSING: Record<string, { text: () => string; to: string; link: () => string }> = {
  SOURCES: { text: () => tx("읽을 수 있는 자료가 없어요."), to: "sources", link: () => tx("자료로 가기") },
  SNAPSHOT: { text: () => tx("검색용 자료 묶음이 아직 없어요."), to: "auto", link: () => tx("자동 구성으로 가기") },
  ACTIVE_VERSION: { text: () => tx("쓰고 있는 구성이 없어요."), to: "auto", link: () => tx("자동 구성으로 가기") },
  LOCKED_QUESTIONS: { text: () => tx("평가셋을 잠가 개발용과 최종 시험용 문항을 먼저 나누세요."), to: "datasets", link: () => tx("평가셋으로 가기") },
  REVIEWED_QUESTIONS: { text: () => tx("사람이 검수한 문항이 없어요."), to: "datasets", link: () => tx("평가셋으로 가기") },
};
export const STATE: Record<string, { tone: Tone; label: () => string }> = {
  SUPPORTED: { tone: "ok", label: () => tx("근거 있음") },
  CONFLICT: { tone: "err", label: () => tx("자료끼리 다름") },
  NEEDS_REVIEW: { tone: "warn", label: () => tx("검토 필요") },
  UNKNOWN: { tone: "neutral", label: () => tx("모름") },
  HOLD: { tone: "warn", label: () => tx("보류") },
};
export const HELD: Record<string, () => string> = {
  NO_EVIDENCE: () => tx("자료에서 근거를 찾지 못했어요."),
  NO_REQUIREMENT: () => tx("이 문제와 이어지는 요구사항이 자료에 없어요."),
  NO_NEEDS_FOUND: () => tx("자료에서 사용자 문제나 요구사항 문장을 찾지 못했어요."),
  TOO_MANY: () => tx("너무 많아 나머지는 싣지 않았어요."),
  NOT_ENOUGH_MATERIAL: () => tx("자료에서 만들 수 있는 문제가 요청한 수보다 적어요."),
  EVALUATION_INCOMPLETE: () => tx("평가가 끝까지 실행되지 않아 결과를 비교하지 않았어요."),
  CONDITIONS_CHANGED: () => tx("두 평가의 조건이 달라 비교하지 않았어요."),
  NOT_MEASURED: () => tx("지금 구성과 같은 조건에서 잰 기록이 없어요."),
};
