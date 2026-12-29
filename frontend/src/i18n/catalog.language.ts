// 평가 결과의 언어 방향별 표(features/eval-compare/LanguageBreakdown.tsx) 영어.
// 키는 화면 코드의 tx("…") 한국어와 글자까지 같아야 한다(tx.test.ts). 한국어·영어·알 수 없음·근거 없음은 en.ts에 이미 있다.
export const languageEn: Readonly<Record<string, string>> = {
  "일본어": "Japanese",
  "중국어": "Chinese",
  "라틴 문자(언어 미확정)": "Latin script (language not determined)",
  "여러 언어": "Mixed languages",
  "교차 언어": "Cross-language",
  "같은 언어": "Same language",
  "판단 어려움": "Undetermined",
  "언어 방향": "Language direction",
  "{0} 질문": "{0} question",
  "{0} 근거": "{0} evidence",
  "질문 언어 알 수 없음": "Question language unknown",
  "근거 언어 알 수 없음": "Evidence language unknown",
  "정답 근거 없음": "No correct evidence",
  "언어 방향별 Recall@{0}": "Recall@{0} by language direction",
  "자동 감지": "Auto-detected",
  "질문과 정답 근거의 언어는 자동으로 감지했고(규칙 v{0}), 번역은 하지 않았어요. 이 표는 진단용이라 성능을 따로 증명하는 근거는 아니에요.":
    "The languages of questions and their correct evidence were detected automatically (rules v{0}), and nothing was translated. This table is a diagnosis, not independent proof of performance.",
};
