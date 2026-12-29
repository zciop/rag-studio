# P4-08 통합 계약

P4-04~06(PR #39), P4-07(PR #40), P4-01~03 보완(PR #41)이 고치는 공통 파일은 이 PR에서 고치지 않았다. 아래를 그 PR들이 병합된 뒤 통합 브랜치에서 적용한다. 실제 변경은 `P4-08-integration.patch`에 있다. PR #39(`65d7f9d`)·#40(`58d3e98`)·#41(`f3590ca`)과 이 브랜치를 모두 합친 상태에서 충돌 없이 적용하고 시험했다. #40과 #41에는 마이그레이션이 없다. 패치는 #39의 코드를 전제로 하므로 main에 바로는 적용되지 않는다.

```
git apply --check rag-v5/plans/P4-08-integration.patch
git apply rag-v5/plans/P4-08-integration.patch
```

## 1. 마이그레이션 순서

이 PR은 `0029 → 0026`이고, PR #39는 `0028 → 0027 → 0026`이다. 번호는 겹치지 않지만 둘 다 병합하면 끝이 두 개가 되어 Alembic이 멈춘다.

- **나중에 병합하는 쪽이** `down_revision`을 먼저 병합된 쪽의 마지막 번호로 바꾼다.
- PR #39가 먼저면 `0029`의 `down_revision`을 `"0028"`로 바꾼다. **패치에 들어 있으나, 병합하는 순간 main이 깨지므로 이 PR의 병합 전에 이 브랜치에서 먼저 바꾼다.**
- 이 PR이 먼저면 `0027`의 `down_revision`을 `"0029"`로 바꾸고 패치의 해당 부분은 뺀다. 이 경우 `0029`를 이미 적용한 DB도 `0027`, `0028`을 차례로 받는다.

## 2. 공통 파일 변경 (패치에 포함)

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

**API 계약 변경**: `/query`에서 유료 모델은 `confirm_cost: true`만으로 더는 보내지 않는다. 409 `TRANSFER_APPROVAL_REQUIRED`를 받고 승인한 뒤 `transfer_id`를 넣어 다시 부른다. 기존 API 사용자에게 영향이 있으므로 소유자 확인이 필요하다.

## 3. P4-07에 바라는 것

P4-07이 외부 모델을 부르면 `budget.call` 대신 `transfers.call`을 쓰고, `documents`에 실제로 보내는 문서와 쪽을 넣는다. 새 표에 `project_id` 열이 있으면 완전 삭제가 알아서 지운다. `project_id` 없이 프로젝트 자료를 담는 표를 만들면 삭제에서 빠지므로 만들지 않는다.

## 4. 통합 패치 뒤에도 남는 호출부

아래는 기존 비용 확인과 예산 관문만 거친다. 내용 미리보기와 마스킹은 아직 없다. 한 작업이 여러 번 부르므로 '최대 호출 수·총한도·자료 범위'를 한 번에 승인하는 묶음 승인을 먼저 정해야 한다.

- 평가의 답변과 판정: `evaluations.py`, `query.py`의 `eval_case`
- 두 구성 비교: `/query:compare`
- AI 문항 생성: `ai_questions.py`
- 연구 계획 모델: `research_models.py`
- 비전 판독과 영역 복구: `vision_parse.py`, `region_recovery.py`
- 제공자 연결 시험: `/providers/{id}:test`(고정 문구만 보낸다)

외부 자료 피드, 외부 RAG 평가, 추적 내보내기는 모델 호출이 아니어서 이 관문의 대상이 아니다.

## 5. 문서에 옮길 내용

`docs/progress.md`와 `rag-v5/STATE.md`는 PR #39도 고치고 있어 여기에 적어 둔다. 통합할 때 옮긴다.

> v5 P4-08 개인정보·승인·복구: 내용에 묶인 한 번짜리 승인, 취소 시 호출 0회, 전송 이력, 프로젝트 완전 삭제. MOCK 제공자로만 확인했고 실제 외부 호출은 0회다.
>
> 미검증·소유자 확인 필요: 실제 제공자의 청구액과 예상 비용의 차이, 실제 사용자 자료에서 마스킹이 놓치는 정보, 여러 번 부르는 작업의 묶음 승인 방식, `/query` 계약 변경 승인.
