// 내보내기 화면(/export)의 영어. exportEn은 화면 글, exportServerEn은 서버가 한국어로 보내는 글이다.
export const exportEn: Readonly<Record<string, string>> = {
  "만들 패키지": "Package to create",
  "패키지 만들기": "Create package",
  "만들면 이어서 새 폴더와 새 가상환경에서 샘플 질문까지 실행해 확인해요.": "After building, it is checked in a new folder and a new virtual environment, including a sample question.",
  "실행 버전과 들어가는 자료": "Versions and contents",
  "RAG Studio 버전": "RAG Studio version",
  "답변 규칙 버전": "Answer rules version",
  "패키지 형식": "Package format",
  "설치할 의존성": "Dependencies to install",
  "자료 글(청크)": "Source text (chunks)",
  "자료 파일 이름": "Source file names",
  "확인용 질문": "Check questions",
  "API 키": "API keys",
  "모델 파일": "Model files",
  "들어가요": "Included",
  "안 들어가요": "Not included",
  "비밀값 검사 결과": "Secret scan result",
  "개인 경로 검사 결과": "Personal path scan result",
  "실행 버전": "Versions",
  "Studio {0} · 답변 규칙 {1} · Python {2}": "Studio {0} · answer rules {1} · Python {2}",
  "별도 환경 샘플 실행": "Sample run in a separate environment",
  "실행함": "Completed",
  "샘플 실행 명령": "Sample command",
  "검색 결과 {0}개를 받았어요.": "Returned {0} search results.",
  "근거 자료: {0}": "Sources: {0}",
};

export const exportServerEn: Readonly<Record<string, string>> = {
  "개인 경로 검사": "Personal path scan",
  "이 PC의 폴더 경로 없음": "No folder paths from this computer",
  "이 PC의 폴더 경로가 있어요: {}": "Folder paths from this computer were found in: {0}",
  "파일 이름 {}개와 확인용 질문 {}개가 들어가요 (최종 시험 질문은 제외)": "Included: source file names ({0}) and check questions ({1}). Final test questions are left out.",
};
