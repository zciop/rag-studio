# P4-04~06 개발 계약 (구현 기준)

구현과 다르면 코드가 맞다. 시각은 UTC, 해시는 SHA-256이다. 다른 프로젝트의 ID는 404로 답한다.
초안에서 바뀐 것: 오답 증가는 확인을 받아도 적용하지 않는다(더 엄격). 목적은 제품 계약이 아니라 `purpose_sessions`에 둔다. 마이그레이션은 `0027_adoption_events`, `0028_purpose_and_tools`다.

## 1. 적용 판정 (`runtime/adoption.py` 순수 함수, `application/adoption.py` 관문)

| 판정 | 언제 | 적용 |
|---|---|---|
| `adopt` | 나빠진 것이 없고, 30문항 이상에서 주 지표 차이의 95% 구간이 0보다 크다 | 승인하면 적용. 이때만 '나아짐'이라고 쓴다 |
| `review` | 맞던 문항·근거를 잃음, 보류·지연·비용 증가, 점수가 같음, 표본 부족, 차이가 불확실함 | 잃는 것(`must_accept`)마다 `accept`에 코드를 보내야 적용 |
| `blocked` | 새 실행 실패, 정답 순감소, 오답·값 섞임·근거 없는 답 증가, 주 지표가 뚜렷이 낮아짐 | 확인해도 적용하지 않는다 |
| `not_comparable` | 문항이나 조건이 다르다 | 측정을 근거로 하는 경로는 적용하지 않는다 |
| `stale` | 평가 뒤에 자료나 문항이 바뀌었다 | 위와 같다 |
| `unmeasured` | 지금 구성과 함께 잰 기록이 없다 | 사람이 빌더에서 직접 고른 버전만 적용. 나아졌다고 쓰지 않는다 |

- 모든 적용은 `adoption.authorize`를 지난다: 빌더, 버전 되돌리기, 실험, 최적화, 연구, 반복 개선, 자동 구성. Export는 거절·회귀 버전을 막고, 확인하지 못한 버전에는 경고를 붙인다. 적용하는 CLI 명령은 없다.
- 전에 쓰던 구성으로 돌아가는 길은 막지 않는다. 거절한 구성은 다시 평가하기 전까지 어느 경로로도 적용하지 않는다.
- 오류(409): `ADOPTION_BLOCKED`, `ADOPTION_REVIEW_REQUIRED`, `CANDIDATE_REJECTED`, `EVIDENCE_STALE`, `NOT_COMPARABLE`. `details`에 판정 전체가 있다.
- 기록 `adoption_events`: `baseline`, `approve`, `apply`, `reject`, `blocked`, `rollback`. 추가만 한다. `GET /projects/{pid}/adoption-events`

## 2. 재현 정보 (`application/reproduction.py`, 평가의 `preflight.reproduction`)

`code_sha256`, `environment`, `config_hash`, `dataset_sha256`, `models`, `prompt_sha256`, `evaluator`, 시드와 예산(평가 조건), `source_revisions`. 실행 중에 코드가 바뀌면 `mixed`다. 결과 해시는 문항별 상태·지표·인용으로 만들고 지연은 넣지 않는다.

## 3. 목적 대화 (`purpose_sessions`, `GET/POST /projects/{pid}/purpose`, `:cancel`, `:resume`, `:complete`)

- 질문 순서: `target`, `purpose`, `role`, `goals`, `personal`, `external`, `budget`, `expertise`. 답하지 않으면 `UNKNOWN`이고, 글에서 짐작한 값은 `suggested`로만 돌려준다.
- `revision`이 다르면 `409 PURPOSE_CHANGED`. `complete`를 두 번 보내도 한 번만 처리한다.
- `target=new`면 새 프로젝트를 만들고 답만 옮긴다. `build=true`면 기존 자동 구성(`auto_design.start`)을 부른다. 이 화면은 구성을 직접 만들지 않는다.
- `advice.basis.kind`: `rule`(자료를 보고 고름), `compared`(초안 문항으로 비교), `confirmed`(최종 시험으로 확인).
- 전송과 비용 답은 앱 설정보다 엄격하게만 적용한다(`consent.require_external`): `PROJECT_LOCAL_ONLY`, `PROJECT_FREE_ONLY`. '물어보기'를 골라도 아무것도 켜지지 않는다. 역할과 설명 깊이는 권한 판정에 쓰지 않는다.

## 4. 작업 도구 (`tool_runs`, 작업 `tool.run`)

| 도구 | 입력 | 결과 |
|---|---|---|
| `practice` | `count` 1~30 | 문제와 정답을 나눠 저장. 답한 문제의 정답만 API가 돌려준다. 평가셋에 있는 질문은 내지 않는다 |
| `claims` | `claims[]` 최대 20개, 비우면 자동 | 문서마다 `SUPPORTED`·`CONFLICT`·`NEEDS_REVIEW`, 다루지 않은 문서, 보고서 |
| `pipeline` | `evaluation_id` 선택 | 같은 조건으로 다시 잰 결과의 일치 여부, 다른 버전의 적용 판정, 설정 JSON. 잠그지 않은 평가셋과 최종 시험은 쓰지 않는다 |
| `needs` | 없음 | 문제·요구사항 원문과 `NEEDS_REVIEW` 추론 |

- 모든 결과 항목에 근거 `{document_id, revision_id, page, char_start, char_end, sha256}`가 하나 이상 있어야 저장한다. 원문은 저장하지 않고 볼 때 다시 읽어 해시를 맞춘다.
- 근거가 없거나 비교하지 못한 것은 `held[]{item, status, reason_code}`에 `UNKNOWN`·`NEEDS_REVIEW`·`HOLD`로 남긴다.
- 외부 호출과 비용은 0이다. 같은 입력이 진행 중이면 그 실행을 돌려준다. 자료가 바뀌면 결과에 `stale`을 붙인다.
- API: `GET /tools`, `POST /tools/{id}:run`(202), `GET /tool-runs`, `GET /tool-runs/{id}`, `POST …/attempts`, `GET …/file?kind=&lang=`
