# P4-08 통합 계약

독립 모듈(PR #42)을 앱에 연결한 내용과 앞으로 지킬 계약이다. 연결은 `feat/v5-p4-08-integration`에서 했고, 쓰고 난 패치 파일은 지웠다.

## 1. 마이그레이션 순서 (해결)

PR #39가 먼저 병합돼(`570474d`) 이 브랜치에 main을 반영하고 `0029`의 `down_revision`을 `"0028"`로 바꿨다. 순서는 `0026 → 0027 → 0028 → 0029`이고 끝은 하나다. `0026`인 DB가 자료를 지킨 채 `0029`까지 올라가는 것을 `test_transfers.py`가 확인한다.

## 2. 공통 파일 변경

| 파일 | 변경 | 까닭 |
|---|---|---|
| `app.py` | 라우터 등록, 시작할 때 `transfers.recover`와 `purge.resume` | 꺼진 사이의 전송과 삭제를 정리한다 |
| `storage/db.py` | `hide_parameters=True` | DB 오류 기록에 원문이 섞이지 않게 한다 |
| `application/projects.py` | 휴지통에서 `purged` 제외 | 지운 프로젝트가 다시 보이지 않게 한다 |
| `application/query.py`, `api/query.py` | 화면의 유료 질문은 `transfers.call`, `transfer_id` 받기 | 내용 승인 없이 보내지 않는다 |
| `PlaygroundPage.tsx` | 전송 확인 창, 로컬에서 시작 | 화면 08 |
| `JobsPage.tsx` | 전송 이력 | 화면 25 |
| `ProjectsPage.tsx` | 휴지통 | 완전 삭제로 들어가는 길 |
| `server-en.ts` | 새 오류의 영어 문구 | 영어 화면 |
| `e2e_server.py`, `step116-transfer.spec.ts` | 시험용 제공자(MOCK)와 화면 시험 | 실제 외부 전송 없이 호출 수를 센다 |
| `test_generation.py`, `test_audit_reader_and_tags.py` | 비용 확인만으로 보내던 기대값을 내용 승인으로 | 계약 변경 |

**API 계약 변경**: `/query`에서 유료 모델은 `confirm_cost: true`만으로 더는 보내지 않는다. 409 `TRANSFER_APPROVAL_REQUIRED`를 받고 승인한 뒤 `transfer_id`를 넣어 다시 부른다. 소유자가 2026-12-29에 이 변경을 승인했다.

## 3. 다음 작업이 지킬 것

새 기능이 외부 모델을 부르면 `budget.call` 대신 `transfers.call`을 쓰고, `documents`에 실제로 보내는 문서와 쪽을 넣는다. 새 표에 `project_id` 열이 있으면 완전 삭제가 알아서 지운다. `project_id` 없이 프로젝트 자료를 담는 표를 만들면 삭제에서 빠지므로 만들지 않는다.

## 4. 아직 남은 호출부

아래는 기존 비용 확인과 예산 관문만 거친다. 내용 미리보기와 마스킹은 아직 없다. 한 작업이 여러 번 부르므로 '최대 호출 수·총한도·자료 범위'를 한 번에 승인하는 묶음 승인을 먼저 정해야 한다.

- 평가의 답변과 판정: `evaluations.py`, `query.py`의 `eval_case`
- 두 구성 비교: `/query:compare`
- AI 문항 생성: `ai_questions.py`
- 연구 계획 모델: `research_models.py`
- 비전 판독과 영역 복구: `vision_parse.py`, `region_recovery.py`
- 제공자 연결 시험: `/providers/{id}:test`(고정 문구만 보낸다)

외부 자료 피드, 외부 RAG 평가, 추적 내보내기는 모델 호출이 아니어서 이 관문의 대상이 아니다.
