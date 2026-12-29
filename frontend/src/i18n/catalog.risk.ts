// 자료 위험 카드(features/auto/SourceRiskCard.tsx) 영어. 키는 화면 코드의 tx("…") 한국어와 글자까지 같아야 한다(tx.test.ts).
// 읽기 실패·글자를 찾지 못함·받지 못함·읽지 않은 그림·보통·개인정보·{0}쪽·다시 확인은 en.ts에 이미 있다.
export const riskEn: Readonly<Record<string, string>> = {
  "자료 위험": "Source risks",
  "자료 위험을 찾는 중": "Looking for risks in your sources",
  "주민등록번호": "Resident registration number",
  "카드 번호": "Card number",
  "여권 번호": "Passport number",
  "계좌 번호": "Bank account number",
  "전화번호": "Phone number",
  "이메일": "Email",
  "값 상충": "Conflicting values",
  "글자 층이 없는 쪽": "Pages without a text layer",
  "글자가 너무 적은 쪽": "Pages with very little text",
  "깨진 글자": "Broken characters",
  "높음": "High",
  "낮음": "Low",
  "{0}쪽 등 {1}개 쪽": "Pages {0} ({1} pages)",
  "{0} · 앞뒤 낱말로 찾았어요": "{0} · Found from nearby words",
  "쪽당 평균 {0}자": "{0} characters per page on average",
  "그림 영역 {0}개": "{0} image areas",
  "규칙으로 찾은 위험이 없어요.": "The rules found no risks.",
  "확인할 위험 {0}건": "{0} risks to check",
  "개인정보 {0}": "Personal data {0}",
  "값 상충 {0}": "Conflicting values {0}",
  "빠진 자료 {0}": "Missing content {0}",
  "나머지 {0}건 보기": "Show the other {0}",
  "앞의 {0}건만 보여 줘요. 개수는 모두 셌어요.": "Only the first {0} are shown. The counts include all of them.",
  "개인정보는 질문에 답할 때 그대로 나올 수 있어요. 필요 없으면 원본에서 지우고 다시 올리세요.":
    "Personal data can appear as-is in answers. If you don't need it, remove it from the original file and upload it again.",
  "이 컴퓨터에서 규칙으로만 찾았고, 찾은 값은 가려서 보여 줘요 · 외부 호출 {0}회":
    "Found on this computer with rules only, and the values found are masked · {0} external calls",
  "정답을 표시한 실제 사례로 잰 탐지율은 아직 없어요. 놓친 위험이 있을 수 있어요.":
    "Detection has not yet been measured on real labeled cases. Some risks may be missed.",
};
