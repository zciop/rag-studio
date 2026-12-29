App.tsx 전체 경로 회귀 목록
기존 경로와 추가 수용 조건. 구현 완료 표시는 아니다. 앱에 새 경로가 생기면 목록도 갱신한다.

|경로|화면 ID 또는 추가 검사|
|---|---|
|/|01·02 프로젝트 검색·정렬·최근 항목, 없음과 검색 결과 없음 구분|
|/templates|템플릿 미리보기·필요 모델·새 프로젝트로 복사, 원본 유지|
|/settings|24 전역 기본값|
|/settings/:section|24 섹션 직접 진입, 잘못된 섹션 복구|
|/projects/:pid|12·13|
|/projects/:pid/purpose|05 목적 대화, 모름 유지·멈춤·재개|
|/projects/:pid/auto|자동 구성 진행·결과, 새로 열어도 이어 보기|
|/projects/:pid/tools|13 목적별 작업 도구 네 가지|
|/projects/:pid/tools/:rid|도구 실행 결과·근거·보류 이유|
|/projects/:pid/settings|24 상속값 표시와 프로젝트 재정의 해제|
|/projects/:pid/contract|05·06 목적 및 평가 조건 편집|
|/projects/:pid/sources|03·04 자료 버전 교체 시 재색인 영향 표시|
|/projects/:pid/sources/:doc/review|15·16|
|/projects/:pid/jobs|09·25|
|/projects/:pid/export|22|
|/projects/:pid/builder|07 노드 연결 오류 위치 안내, 간편/전문 전환 시 설정 보존|
|/projects/:pid/builder/versions|버전별 노드·설정 차이, 이전 버전을 새 사본으로 복원|
|/projects/:pid/playground|14|
|/projects/:pid/datasets|10 초안 필터·일괄 검수·분할 잠금|
|/projects/:pid/datasets/:did/cases/:cid|문항별 질문·정답·근거 수정, 잠긴 세트는 새 버전으로 저장|
|/projects/:pid/evaluations|10 실행 이력·중단 상태 필터|
|/projects/:pid/compare|18|
|/projects/:pid/evaluations/:eid|19|
|/projects/:pid/evaluations/:eid/cases/:crid|17|
|/projects/:pid/experiments|실험 목록·조건·상태 필터, 새 비교 생성|
|/projects/:pid/optimize|11|
|/projects/:pid/feeds|자료 갱신 내역·마지막 동기화·변경 미리보기, 실패 시 이전 색인 유지|
|/projects/:pid/research|23|
|/projects/:pid/research/:rid|20|
|/projects/:pid/connections|21 연결 상태·권한 해제|
|/projects/:pid/experiments/:xid|실험 상세·변수별 결과·실패 로그·재현, 연구 기록 연결|
|*|잘못된 주소 / Page not found, 이전 화면 또는 홈 복귀|

