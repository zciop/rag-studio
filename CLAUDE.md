# RAG Studio — Claude Code 작업 규칙

## 제품
개인용 RAG 개발 도구. 구축·평가·최적화·내보내기. 로컬 실행 + Vercel 배포(나만 사용, 소유자 1명).
단일 원천: docs/PLAN.md (기획안 v3.1). 충돌 시 PLAN.md가 우선, 모호하면 묻는다.
v5 작업은 rag-v5/START.md, rag-v5/STATE.md와 현재 카드를 따른다. 카드와 PLAN.md가 다르면 소유자에게 묻는다.

## 절대 규칙
1. 가짜 기능·mock 응답·가짜 수치로 완료 처리 금지. 실행 증거(테스트·명령 출력)가 완료 기준.
2. 미측정은 —, 미지원은 N/A, 실패는 0점. 셋을 섞지 않는다.
3. UI 노드 설정 = 엔진 입력 = 내보내기 입력. PipelineSpec 하나만 쓴다.
4. 정답 근거는 원문 locator로 저장한다(청크 ID 금지).
5. 모든 프로젝트 데이터는 project_id로 격리. 다른 pid 요청은 404.
6. 유료 API·외부 전송은 기본 차단, 실행 전 확인.
7. 색·글자 크기·간격은 design/tokens.css 토큰만 사용(lint로 강제).
8. 원문·API 키·.env·모델 파일·*.db 커밋 금지.
9. Vercel 함수에 무거운 모델(PyTorch·bge-m3·Docling OCR·재순위 모델) 금지. Vercel 작업은 300초 안에 끝나는 조각 + 체크포인트.

## 작업 방식
- STEP 단위 브랜치(step-NN-…). 시작 전 계획 보고, 끝나면 완료 보고 형식으로 보고.
- 순서: 계약(Pydantic 스키마·OpenAPI) → 테스트 → 구현 → 검증.
- 새 노드·지표를 추가하면 docs/glossary.yaml에 용어를 함께 추가.
- 저장소 설정 변경·범위 변경은 소유자 승인 후에만.
- main 병합: 소유자가 해당 PR을 승인한 뒤에만 한다. 배포, 유료 API, 외부 실모델 호출도 같다(2026-12-01 병합 위임은 2026-12-28 종료). main 보호 규칙을 우회하지 않는다. 검증하지 못한 조건은 PR 본문과 docs/progress.md에 '미검증·소유자 확인 필요'로 적는다.
- v5 카드는 관련된 2~3개를 묶어 구현·시험·실측하고, 보고한 뒤 멈춘다. LOCAL·MOCK·LIVE·BLOCKED를 구분해 적고 MOCK을 실제 성능으로 쓰지 않는다.
- 기획명세 PDF와 비공개 사업·대회 계획은 커밋하지 않는다.
- 소유자만 할 수 있는 일(Windows 실기 이외 기기, 외부 계정 생성·연결, 유료 API 실행, 결제)은 하지 않고 docs/progress.md '소유자 확인 필요'에 적는다.
- 모든 커밋·PR·보고는 한글로 쓴다.

## 검증 명령
- 백엔드: uv run ruff check . && uv run pyright && uv run pytest
- 프론트: pnpm lint && pnpm typecheck && pnpm test
- E2E: pnpm e2e (1280·1440·1920 스크린샷 포함)
- 비밀 검사: uv run python scripts/check_secrets.py

## 완료 보고 형식
변경 요약 / 바뀐 파일 / 실행한 명령과 결과 / 완료 조건별 통과·실패 / 미검증 항목 / 다음 STEP 위험

## 막혔을 때
같은 오류로 두 번 실패하면 멈추고: 원인 가설 / 시도한 것 / 대안 2개를 정리해 소유자에게 묻는다.

## 참조
- 화면 명세: docs/SCREENS.md (시안: design/screens/<ID>.png — 정보 우선순위·주 버튼 위치를 맞추고 픽셀 복제는 하지 않는다)
- 작업 목록: docs/TASKS.md
- 디자인 토큰: design/tokens.css (A. Precision Studio 확정)
