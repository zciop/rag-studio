# P4-04~06 개발 계약 (초안, 코드 없음)

구현할 때 Pydantic 모델로 옮긴다. 모두 `extra="forbid"`다. 시각은 UTC, 해시는 SHA-256이다. 다른 프로젝트의 ID는 404로 답한다.

## 1. 채택 판정 `AdoptionVerdict` (`runtime/adoption.py`, 순수 함수)

입력: 기준과 후보의 `Outcome{total, answerable, correct, wrong, abstained, unsupported, mixed, other_document, p95_ms}`, `condition` 해시 둘, 확정 평가인지(`final: bool`)

| 필드 | 형식 | 뜻 |
|---|---|---|
| `decision` | `adopt` \| `review` \| `blocked` \| `not_comparable` | 자동 적용은 `adopt`만 |
| `reasons[]` | `{code, count, total}` | 화면이 한·영 문장으로 바꾼다 |
| `ci95` | 지표별 `{diff, low, high, groups}` 또는 없음 | 문서 묶음 단위 쌍 부트스트랩 |
| `policy_version` | 문자열 | 기준이 바뀌면 올린다 |

- `not_comparable`: 자료·문항·답변 규칙·예산 조건이 다르거나 문항 수가 0
- `blocked`: 근거 없는 답이나 값 섞임이 늘었거나 새 실행 실패가 생김. 사람이 확인해도 적용하지 않는다
- `review`: 정답 감소, 오답 증가, 보류 증가, p95 한도 초과, 확정되지 않은 평가. 자동 적용하지 않고, 이유를 본 사람만 적용할 수 있다
- `adopt`: 위에 걸리지 않고 나아진 지표가 하나 이상
- 지금의 `route.adoptable`보다 느슨하지 않아야 한다. 그 함수가 거절하는 입력을 `adopt`로 답하면 시험 실패다

## 2. 실험 기록 `ExperimentRecord` v1 (`ResearchRunRow.state["records"][]`, 추가 전용)

| 묶음 | 필드 |
|---|---|
| 관찰 | `observation{evaluation_id, case_ids[], measured}` 실제로 잰 것만 |
| 가설 | `hypothesis{text, cause_code, source: rules\|mock\|local\|external}` 확인 전에는 원인이라고 쓰지 않는다 |
| 실험 | `change{node, parameter, before, after}` 하나만. `baseline_version_id`, `candidate_version_id` |
| 조건 | `snapshot_id`, `dataset_digest`, `case_input_sha256`, `answer_rules_version`, `metric_def_version`, `seed`, `limits` |
| 결과 | `outcomes{baseline, candidate}`, `flips[]{case_id, before, after}`, `result_sha256`, `verdict` |
| 비용 | `evaluations`, `model_calls`, `cost`, `seconds`, `run_mode` |
| 끝 | `stop_reason: improved\|no_gain_twice\|evaluations\|rounds\|time\|cost\|cancelled\|error` |

- `result_sha256`: `[case_id, answer_status, 지표값, 인용 locator]`를 `case_id` 순서로 놓은 JSON의 해시. 지연은 넣지 않는다
- 예전 연구에는 `records`가 없다. 빈 목록으로 읽고 채워 넣지 않는다
- API는 늘리지 않는다. `GET /projects/{pid}/research/{rid}`가 `records`를 함께 돌려준다. 승인과 되돌리기도 지금 경로를 쓴다
- 변경이 둘 이상이면 `422 ONE_CHANGE_REQUIRED`, 회귀로 막히면 `409 ADOPTION_BLOCKED`와 판정 전체

## 3. 목적 `PurposeChoice` (제품 계약의 선택 항목)

| 필드 | 형식 | 비어 있을 때 |
|---|---|---|
| `role` | `student`\|`teacher`\|`researcher`\|`developer`\|`worker`\|`general` | 정하지 않음 |
| `expertise` | `simple`\|`detailed` | `simple` |
| `goals[]` | `ask`\|`numbers`\|`compare`\|`practice`\|`changes`, 최대 5 | 근거 기반 질의응답 |
| `tools[]` | 도구 ID, 최대 20 | 추천 도구 |
| `skipped` | 참·거짓 | 거짓 |

- 네 항목이 모두 비면 저장 내용과 해시 계산에서 뺀다. 예전 계약의 `content_hash`가 그대로여야 한다
- 권한·전송·예산 함수는 이 값을 받지 않는다

## 4. 추천 `PurposeAdvice` (`GET /projects/{pid}/purpose:advice`, 읽기만 한다)

- `possible[]{goal, tools[], reasons[{code, values}]}`: 이 자료로 지금 할 수 있는 일
- `approach`: `rag`\|`sheet`\|`read`\|`calculator`\|`chat`. `route.need`의 결과를 쓴다
- `unsupported[]{id, reason, instead}`: 에이전트처럼 구현하지 않은 것
- `basis`: `rule`(자료를 보고 고름) \| `compared`(미검수 문항으로 비교) \| `confirmed`(검수한 최종 문항으로 확인). 증거가 되는 평가 ID가 없으면 `rule`이다
- 자료를 읽지 못했으면 `possible`은 빈 목록이고 이유를 돌려준다

## 5. 도구 정의 `ToolSpec` (코드에 두는 등록부)

`id`, `version`, `title_key`, `roles[]`(추천용), `needs{documents_min, tables, conflicts, local_model}`, `input_schema`, `output_schema`(JSON Schema 2020-12), `run_modes[]`, `answers_with: "query"|"none"`

- 문장으로 답하는 도구는 `answers_with="query"`여야 한다. 그러지 않으면 등록 시험이 실패한다
- `needs`를 채우지 못하면 실행하지 않고 `409 TOOL_NOT_READY`와 모자란 것을 알린다

## 6. 도구 실행 `ToolRun` (새 표 `tool_runs`, 마이그레이션 `0027_tool_runs`)

| 열 | 형식 | 비고 |
|---|---|---|
| `id`, `project_id` | 문자열, 색인 | 프로젝트를 지우면 함께 지운다 |
| `tool_id`, `tool_version` | 문자열 | |
| `status` | `queued`\|`running`\|`succeeded`\|`partial`\|`failed`\|`cancelled` | 작업 큐를 그대로 쓴다 |
| `run_mode` | `LOCAL`\|`MOCK`\|`REHEARSAL`\|`LIVE` | `domain/run_mode.py` |
| `snapshot_id`, `answer_rules_version` | 문자열 | 다시 만들 때의 조건 |
| `input`, `result` | JSON | `result.items[]`마다 `evidence[]`가 하나 이상 |
| `held` | JSON | `{item, reason_code}` 근거가 없어 넣지 않은 항목 |
| `created_at`, `ended_at` | 시각 | |

- `evidence`: `{document_id, revision_id, page, char_start, char_end, sha256}`. 청크 ID는 저장하지 않는다
- API: `GET /projects/{pid}/tools`, `POST /projects/{pid}/tools/{tool_id}:run`(202, `Idempotency-Key`), `GET /projects/{pid}/tool-runs/{id}`
- 시험지와 정답지는 `result.sheets{questions, answers}`로 나눈다. 문제지를 내보낼 때 정답이 들어가지 않는지 시험한다
- 백업·복원·삭제·프로젝트 격리 시험을 마이그레이션과 같은 커밋에 넣는다

## 7. 먼저 쓸 시험

1. 네 채택 경로가 정답 감소·보류 증가·근거 없는 답 증가를 자동 적용하지 않는다
2. 변경 두 개짜리 실험을 거절하고, 2회 무개선에서 멈춘다
3. 같은 입력을 다시 실행하면 `result_sha256`이 같다
4. 승인 → 되돌리기 뒤 답과 인용이 처음과 같다
5. 예전 제품 계약의 해시가 바뀌지 않는다
6. 역할·전문성 조합 12개에서 권한 판정이 같다
7. 구현하지 않은 구조가 추천에 나오지 않는다
8. 근거 없는 도구 결과를 저장하려 하면 실패한다
9. 도구 답, 앱 답, Export 답이 같은 질문에서 같다
