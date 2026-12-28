import { tx } from "../../i18n/tx";

// 결과를 무엇으로 만들었는지. 시험용 응답을 실제 모델 결과처럼 보이지 않게 늘 함께 적는다.
const MODE: Record<string, () => string> = {
  LOCAL: () => tx("이 컴퓨터에서 실행"),
  MOCK: () => tx("시험용 응답 (MOCK)"),
  REHEARSAL: () => tx("연습 실행 (REHEARSAL)"),
  LIVE: () => tx("외부 모델 실행 (LIVE)"),
};
export const modeLabel = (mode: string) => MODE[mode]?.() ?? mode;
