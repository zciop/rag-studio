# Failure Graph 경량판 — 실패 4태그 · 원클릭 수정 프리셋 · Before/After 영수증

평가에서 실패·보류한 문항을 **4가지 원인 태그**로 결정론 분류하고, 태그마다 **원클릭 수정 프리셋(1줄 설명 + 파라미터 diff)**을 내고, 같은 질문셋으로 다시 실행한 결과와 비교해 **Before/After 영수증**을 돌려주는 경량 모듈이다.
모델·DB·네트워크를 쓰지 않는 **순수 함수**만 있고, 유료 외부 호출은 0회다. 모든 수치는 호출자가 넘긴 관측값에서만 계산하며 현재 값·변화량을 지어내지 않는다.

**지금 상태 (2026-12-26).** 아래 본문은 처음 모듈을 만들 때의 설계 기록이다. 제품에서는 이렇게 동작한다.

| 태그 | 분류 | 화면에서 다시 평가 |
|---|---|---|
| 근거 없이 답함 | 됨 | 됨. 답변 노드의 Reader Gate를 켠다. 모델이 없으면 설치하라고 안내한다 |
| 검색 누락 | 됨 | 후보를 더 찾아 상위 결과가 달라질 수 있는 구성에서만 된다. BM25나 의미 검색 하나만 쓰면 효과가 없다고 알린다 |
| 기준이 너무 엄격 | 됨. Reader Gate를 켠 평가에서만 나온다 | 됨. Reader Gate 문턱을 낮춘다 |
| 표를 잘못 읽음 | 됨 | **아직 지원하지 않는다.** 원인만 알려 준다 |

재실행을 취소하면 `stopped`로 표시하고 다시 누를 수 있다. 최종 test 평가처럼 다시 실행할 수 없는 평가에서는 버튼을 끄고 이유를 보여 준다.

| 파일 | 역할 |
|---|---|
| `backend/src/rag_studio/runtime/failure_diagnose.py` | 4태그 분류(`classify_case`, `classify_cases`), 원클릭 프리셋(`preset_for`, `build_fix_plan`), 재실행 비교(`compare_runs`) |
| `tests/backend/unit/test_failure_diagnose.py` | 태그 경계·우선순위·프리셋 diff·영수증 집계·순수성(외부 import 0) 테스트 29개 |
| `docs/FAILURE_DIAGNOSE_LITE.md` | 이 문서(설계 원칙·태그 정의·흐름·UI 연결 계약) |

이 PR은 **모듈·단위 테스트·문서만** 넣는다. API 라우트·프론트엔드·DB 마이그레이션은 건드리지 않는다(아래 §9 한계).

```
평가 실행(이전)                         원클릭 프리셋                       같은 질문셋 재실행            영수증
CaseObservation[] ──▶ classify_cases ──▶ build_fix_plan ──▶ apply diff ──▶ 재평가(run_id 새로) ──▶ compare_runs
                       (4태그 + reasons)  (파라미터 diff)   (호스트 앱)     CaseObservation[]      improved/regressed/
                                                                                                   unchanged/net_delta
```

## 1. 왜 경량판인가 — 풀버전 그래프 DB·Memory·Twin을 넣지 않은 이유

| 뺀 것 | 풀버전에서 하려던 일 | 이번에 넣지 않은 이유 |
|---|---|---|
| 그래프 DB | 실패 원인 노드·엣지를 영속 저장하고 질의 | 새 인프라·마이그레이션·운영 비용이 든다. 개인용 로컬 실행과 Vercel 경량 제약(절대 규칙 9)에 맞지 않는다. 4태그는 문항 관측값(기대 근거·top-k·게이트·표 상태)만으로 결정론 분류할 수 있어 저장소가 필요 없다. |
| Memory | 과거 원인 이력을 쌓아 원인·프리셋을 학습·자동 제안 | 표본이 쌓이기 전에는 학습할 근거가 없다. 자동 학습은 "같은 입력 → 같은 출력"이라는 결정론과 검증 부담을 깨뜨린다. 먼저 **같은 질문셋 재실행 영수증**으로 프리셋 효과를 실측한 뒤에 검토한다. |
| Twin | 실제 실행 전에 파이프라인을 시뮬레이션 | 유료 모델 호출·실행 비용이 크다. 같은 질문셋을 실제로 다시 돌리는 것이 이미 가장 정직한 검증이고, 로컬 실행 비용만 든다. |

그래서 이 모듈은 **문항 관측값 → 태그 → diff → 비교 영수증**만 순수 함수로 계산한다. DB 스키마·마이그레이션·프론트엔드 변경은 0건이라 병렬 PR(`README.md`/`scripts/`, `application/query.py`/`frontend/src/`, `runtime/reader_onnx.py`/`docs/PYPI_RELEASE.md`)과 파일이 겹치지 않는다.

## 2. 4태그 정의

| 태그 (`tag`) | 표시 이름 | 판정 조건(실패·보류 문항에만 적용) | 프리셋 |
|---|---|---|---|
| `unsupported_trap` | 근거 부족·함정 | 답할 수 없는 질문(`answerable=false`, 기대 근거 없음)인데 답을 시도(`answer_status="answered"`) | Reader Gate 활성화 |
| `table_parse_broken` | 표 깨짐 | 표 질문(`is_table=true`)이고 표 파싱 상태가 `damaged` 또는 `low_confidence`이며 평가를 통과하지 못함 | VL 복구 대상 지정 |
| `retrieval_miss` | 검색 누락 | 답변 가능 문항인데 기대 근거(`gold_ids`)가 top-k(`retrieved_ids[:top_k]`) 안에 하나라도 없음 | top_k 상향 |
| `threshold_too_strict` | 문턱 과민 | 기대 근거가 모두 top-k 안에 있고 `answer_status="abstained"`인데 독해 게이트가 막음(`gate_open=false` 또는 `gate_score < gate_threshold`) | 문턱 완화 |

- **태그 없음 ≠ 통과.** 4태그 밖의 실패는 `failed=true, tag=null`로 두고 `reason`을 남긴다. 예: 실행 오류(`answer_status="error"`), 기대 근거는 top-k에 있고 게이트도 열렸는데 보류, 게이트 판정 기록 없는 보류, 답했지만 오답, 기대 근거(gold)가 지정되지 않은 문항.
- 게이트 규칙은 `runtime/reader_gate.py`의 `decide`와 같다: **점수 ≥ 문턱이면 연다**. `gate_open`이 있으면 그 판정을 먼저 믿고, 없으면 `gate_score`와 `gate_threshold`를 비교한다. 둘 다 없으면 `None` — 문턱 과민으로 단정하지 않는다.
- top-k는 `retrieved_ids[:top_k]`다. 기대 근거가 여러 개일 때 하나라도 빠지면 상류 손실로 보고 `retrieval_miss`로 분류한다(`missing_gold_ids`에 빠진 것만 기록).

## 3. 실패 판정과 우선순위

### 3-1. 문항이 실패인가

1. `answer_status == "error"` → 실패, **태그 없음**(실행 오류는 4태그 밖).
2. `passed`가 주어졌으면 `failed = not passed` (평가 판정이 우선).
3. `passed`가 없으면 관측값으로 파생한다.

| `answer_status` | 답변 가능(`answerable=true`) | 답변 불가(`answerable=false`) |
|---|---|---|
| `answered` | 통과 | **실패**(함정에 답함) |
| `abstained` | **실패**(오보류) | 통과(제대로 보류) |
| `error` | 실패·태그 없음 | 실패·태그 없음 |
| `null`(검색만 평가) | 기대 근거가 있고 top-k 밖이면 실패, 아니면 통과 | 통과 |

### 3-2. 분류 우선순위 (`TAG_PRIORITY`)

```
unsupported_trap  >  table_parse_broken  >  retrieval_miss  >  threshold_too_strict
```

먼저 맞는 태그 **하나만** 고른다.

- `unsupported_trap`이 최우선: 근거 없이 답한 것은 가장 먼저 막아야 할 실패이고, 표·검색 상태와 무관하게 성립한다.
- `table_parse_broken`이 `retrieval_miss`·`threshold_too_strict`보다 위: 표 구조가 깨지면 청크·검색·독해 점수까지 함께 나빠지므로 **재파싱이 먼저** 고칠 원인이다.
- `retrieval_miss`가 `threshold_too_strict`보다 위: 기대 근거가 top-k 밖이면 게이트가 닫힌 것은 결과일 뿐, 원인은 검색 누락이다.
- `threshold_too_strict`는 **기대 근거가 모두 top-k 안에 있고, 보류했고, 게이트가 막았다는 증거가 있을 때만** 붙는다. 게이트 기록이 없으면 태그를 달지 않는다.

## 4. 원클릭 프리셋 — 1줄 설명 + 파라미터 diff

`preset_for(tag, current_params=..., target_ids=...)`가 태그별 프리셋 하나를 돌려준다.

| 태그 | 프리셋 라벨 | 바꾸는 경로 | 새 값 규칙 |
|---|---|---|---|
| `retrieval_miss` | top_k 상향 | `retrieve.k`, `answer.evidence_k` | `max(2k, k+10)` / `max(2k, k+5)`. 기본값(20/5) 기준 20→40, 5→10 |
| `table_parse_broken` | VL 복구 대상 지정 | `table_recovery.enabled`, `table_recovery.targets` | `enabled→true`, `targets→` 그 태그로 분류된 `case_id`를 정렬·중복 제거. 대상이 0건이면 `ValueError` |
| `unsupported_trap` | Reader Gate 활성화 | `reader_gate.enabled` | `→true` (이미 켜져 있으면 `from=true, to=true`로 그대로 보여 준다) |
| `threshold_too_strict` | 문턱 완화 | `reader_gate.threshold` | `현재 문턱 × (실측 완화 문턱 ÷ 정책 문턱)`, 소수 셋째 자리 반올림. ko 1.026→**0.867**, en 6.33→**4.3** |

- 완화 비율의 근거는 `docs/P2_01B_READER_GATE.md` §4의 실측 두 문턱이다(ko 1.026/0.867, en 6.33/4.3). 정책 문턱은 `reader_gate.POLICIES`에서 읽는다. 독해 게이트를 재지 않은 언어는 `ValueError` — 없는 숫자를 만들지 않는다. `reader_gate.language`를 주지 않으면 `ko`.
- 기본값(현재 값을 모를 때의 기준)은 `runtime/nodes.py`의 `RetrieveP.k=20`, `AnswerExtractiveP.evidence_k=5`, 그리고 언어별 정책 문턱이다. 이 값은 `to`를 제안할 때만 쓰고 `from`으로 내보내지 않는다.
- **diff 형식**: `{"path": "retrieve.k", "from": 20, "from_known": true, "to": 40}`. 현재 값이 없으면 `from: null, from_known: false` — 현재 값을 지어내지 않는다.

`current_params`는 점 표기 경로(`{"retrieve.k": 20}`) 또는 같은 모양의 중첩 dict(`{"retrieve": {"k": 20}}`)를 받는다. `null`은 미상으로 본다.

`build_fix_plan(diagnoses, current_params=...)`는 실패가 있는 태그만 `TAG_PRIORITY` 순으로 꺼내 `{tag, label, count, case_ids, preset}` 목록을 만들고, 태그 밖 실패 수(`untagged_failures`)를 함께 돌려준다.

## 5. 원클릭 재실행 흐름

1. **이전 실행 평가** 결과에서 문항별로 `CaseObservation`을 옮겨 담는다(호출자·어댑터 책임).
2. `diagnose_run(run_id, cases, current_params)` → `counts`, `cases`, `fix_plan`.
3. UI는 태그 카드의 프리셋 버튼을 보여 준다. 누르면 `changes`의 `path`를 앱 설정·파이프라인 노드 파라미터에 매핑해 **사람이 확인한 뒤 적용**한다(이 모듈은 파라미터를 저장·적용하지 않는다).
4. **같은 dataset·같은 질문셋**으로 다시 평가한다(새 `run_id`).
5. `compare_runs(RunSnapshot(before), RunSnapshot(after))` → 영수증.

- 이 모듈은 평가를 실행하지 않는다. 모델 호출·유료 API 호출은 0회이고 재실행 비용은 기존 앱의 로컬 실행 정책을 따른다.
- **같은 질문셋 강제**: 두 실행의 `case_id` 집합이 다르면 `ValueError`(이전에만/이후에만 몇 건인지 표시), 같은 실행에 중복 `case_id`가 있어도 `ValueError`.
- 파라미터를 바꿨는데 재실행 결과가 나빠졌다면 영수증의 `regressed_case_ids`로 바로 확인하고 되돌린다(자동 적용·자동 병합 없음).

## 6. Before/After 영수증 (`compare_runs`)

| 필드 | 정의 |
|---|---|
| `improved` | 이전 실패 → 이후 통과한 문항 수 (`improved_case_ids`) |
| `regressed` | 이전 통과 → 이후 실패한 문항 수 (`regressed_case_ids`) |
| `unchanged` | 상태가 그대로인 문항 수(통과→통과 + 실패→실패) |
| `net_delta` | `improved − regressed` = 이전 실패 수 − 이후 실패 수. **양수면 실패 감소** |
| `before`/`after` | 실행별 `{run_id, passed, failed}` 건수 |
| `tags[tag]` | `{label, before, after, delta, resolved, stayed, moved_out, moved_in, new}` |
| `untagged_failures` | 4태그 밖 실패의 `{before, after, delta}` |

태그별 전이 정의(모두 건수):

- `before`/`after`/`delta`(`after − before`, **음수면 그 태그 실패 감소**)
- `resolved`: 이전 그 태그 → 이후 통과
- `stayed`: 이전 그 태그 → 이후 같은 태그
- `moved_out`: 이전 그 태그 → 이후 다른 태그 또는 태그 밖 실패
- `moved_in`: 이전 다른 태그 또는 태그 밖 실패 → 이후 그 태그
- `new`: 이전 통과 → 이후 그 태그

검산 항등식(테스트로 고정): `before = resolved + stayed + moved_out`, `after = stayed + moved_in + new`, `sum(tags[].before) + untagged_failures.before = before.failed`, `net_delta = before.failed − after.failed`.
모든 값은 입력에서만 계산한다. 측정하지 못한 것은 0으로 채우지 않고, 실패 중 태그를 못 붙인 것은 `untagged_failures`로 드러낸다.

## 7. UI 연결 계약 예시 JSON

### 7-1. 입력 — 문항 관측값 (`CaseObservation`)

```json
{
  "run_id": "ev_0412",
  "current_params": {
    "retrieve.k": 20,
    "answer.evidence_k": 5,
    "reader_gate.enabled": false,
    "reader_gate.language": "ko",
    "reader_gate.threshold": 1.026,
    "table_recovery.enabled": false,
    "table_recovery.targets": []
  },
  "cases": [
    {"case_id": "q-101", "question": "표의 3분기 매출 합계는?", "answerable": true, "gold_ids": ["doc7#c3"], "retrieved_ids": ["doc7#c3", "doc2#c1"], "top_k": 5, "answer_status": "answered", "passed": false, "is_table": true, "table_parse": "damaged"},
    {"case_id": "q-102", "question": "환불 규정은?", "answerable": true, "gold_ids": ["doc3#c8"], "retrieved_ids": ["doc1#c2", "doc5#c4", "doc9#c1"], "top_k": 3, "answer_status": "abstained"},
    {"case_id": "q-103", "question": "창립 연도의 대표는?", "answerable": false, "gold_ids": [], "retrieved_ids": ["doc1#c1", "doc2#c2"], "top_k": 5, "answer_status": "answered"},
    {"case_id": "q-104", "question": "보증 기간은?", "answerable": true, "gold_ids": ["doc4#c2"], "retrieved_ids": ["doc4#c2", "doc1#c1"], "top_k": 5, "answer_status": "abstained", "gate_score": 0.71, "gate_threshold": 1.026},
    {"case_id": "q-105", "question": "배송지는?", "answerable": true, "gold_ids": ["doc6#c1"], "retrieved_ids": ["doc6#c1", "doc2#c2"], "top_k": 5, "answer_status": "answered"}
  ]
}
```

### 7-2. 출력 — `diagnose_run` (건수·계획 부분 발췌, 실제 실행 출력)

```json
{
  "schema_version": "failure-diagnose-lite-v1",
  "run_id": "ev_0412",
  "total": 5,
  "passed": 1,
  "failed": 4,
  "counts": {
    "retrieval_miss": 1,
    "table_parse_broken": 1,
    "unsupported_trap": 1,
    "threshold_too_strict": 1
  },
  "untagged_failures": 0,
  "cases": [
    {"case_id": "q-101", "failed": true, "tag": "table_parse_broken", "label": "표 깨짐", "reason": "표 질문인데 표 구조 파싱 상태가 'damaged'예요", "evidence": {"answerable": true, "answer_status": "answered", "top_k": 5, "gold_count": 1, "gold_ranks": {"doc7#c3": 1}, "missing_gold_ids": [], "is_table": true, "table_parse": "damaged"}},
    {"case_id": "q-102", "failed": true, "tag": "retrieval_miss", "label": "검색 누락", "reason": "기대 근거 1개 중 1개가 top-3 안에 없어요", "evidence": {"answerable": true, "answer_status": "abstained", "top_k": 3, "gold_count": 1, "gold_ranks": {}, "missing_gold_ids": ["doc3#c8"]}},
    {"case_id": "q-103", "failed": true, "tag": "unsupported_trap", "label": "근거 부족·함정", "reason": "답할 수 없는 질문(기대 근거 없음)인데 답을 시도했어요", "evidence": {"answerable": false, "answer_status": "answered", "top_k": 5, "gold_count": 0, "gold_ranks": {}, "missing_gold_ids": []}},
    {"case_id": "q-104", "failed": true, "tag": "threshold_too_strict", "label": "문턱 과민", "reason": "기대 근거가 top-5 안에 있었지만 독해 게이트가 막아 보류했어요(점수 0.71 < 문턱 1.026)", "evidence": {"answerable": true, "answer_status": "abstained", "top_k": 5, "gold_count": 1, "gold_ranks": {"doc4#c2": 1}, "missing_gold_ids": [], "gate_open": null, "gate_score": 0.71, "gate_threshold": 1.026}},
    {"case_id": "q-105", "failed": false, "tag": null, "label": null, "reason": "실패 아님", "evidence": {}}
  ],
  "fix_plan": [
    {
      "tag": "unsupported_trap", "label": "근거 부족·함정", "count": 1, "case_ids": ["q-103"],
      "preset": {"id": "failure_fix_unsupported_trap", "tag": "unsupported_trap", "label": "Reader Gate 활성화", "description": "근거가 없는 질문에는 답하지 않도록 Reader Gate(reader_gate.enabled)를 켜요.", "changes": [{"path": "reader_gate.enabled", "from": false, "from_known": true, "to": true}]}
    },
    {
      "tag": "table_parse_broken", "label": "표 깨짐", "count": 1, "case_ids": ["q-101"],
      "preset": {"id": "failure_fix_table_parse_broken", "tag": "table_parse_broken", "label": "VL 복구 대상 지정", "description": "표 구조가 깨졌거나 신뢰도가 낮은 문항의 case_id를 표 복구(VL) 대상으로 지정해 표를 다시 읽습니다.", "changes": [{"path": "table_recovery.enabled", "from": false, "from_known": true, "to": true}, {"path": "table_recovery.targets", "from": [], "from_known": true, "to": ["q-101"]}]}
    },
    {
      "tag": "retrieval_miss", "label": "검색 누락", "count": 1, "case_ids": ["q-102"],
      "preset": {"id": "failure_fix_retrieval_miss", "tag": "retrieval_miss", "label": "top_k 상향", "description": "검색 후보 수(retrieve.k)와 근거 수(answer.evidence_k)를 늘려 순위 밖으로 밀린 정답 근거를 다시 찾아요.", "changes": [{"path": "retrieve.k", "from": 20, "from_known": true, "to": 40}, {"path": "answer.evidence_k", "from": 5, "from_known": true, "to": 10}]}
    },
    {
      "tag": "threshold_too_strict", "label": "문턱 과민", "count": 1, "case_ids": ["q-104"],
      "preset": {"id": "failure_fix_threshold_too_strict", "tag": "threshold_too_strict", "label": "문턱 완화", "description": "기준이 엄격해 보류된 문항이 통과하도록 Reader Gate 문턱을 재어 둔 한 단계 아래 값으로 낮춰요.", "changes": [{"path": "reader_gate.threshold", "from": 1.026, "from_known": true, "to": 0.867}]}
    }
  ]
}
```

### 7-3. 출력 — `compare_runs` 영수증 (실제 실행 출력)

이어서 프리셋을 적용해 재평가한 `ev_0413`(4건 개선, 1건은 게이트 기록 없는 보류로 회귀 → 4태그 밖 실패)과 비교한 예다.

```json
{
  "schema_version": "failure-diagnose-lite-receipt-v1",
  "same_question_set": true,
  "total": 5,
  "before_run": "ev_0412",
  "after_run": "ev_0413",
  "improved": 4,
  "regressed": 1,
  "unchanged": 0,
  "net_delta": 3,
  "improved_case_ids": ["q-101", "q-102", "q-103", "q-104"],
  "regressed_case_ids": ["q-105"],
  "before": {"run_id": "ev_0412", "passed": 1, "failed": 4},
  "after": {"run_id": "ev_0413", "passed": 4, "failed": 1},
  "tags": {
    "retrieval_miss": {"label": "검색 누락", "before": 1, "after": 0, "delta": -1, "resolved": 1, "stayed": 0, "moved_out": 0, "moved_in": 0, "new": 0},
    "table_parse_broken": {"label": "표 깨짐", "before": 1, "after": 0, "delta": -1, "resolved": 1, "stayed": 0, "moved_out": 0, "moved_in": 0, "new": 0},
    "unsupported_trap": {"label": "근거 부족·함정", "before": 1, "after": 0, "delta": -1, "resolved": 1, "stayed": 0, "moved_out": 0, "moved_in": 0, "new": 0},
    "threshold_too_strict": {"label": "문턱 과민", "before": 1, "after": 0, "delta": -1, "resolved": 1, "stayed": 0, "moved_out": 0, "moved_in": 0, "new": 0}
  },
  "untagged_failures": {"before": 0, "after": 1, "delta": 1}
}
```

- 위 예시의 `q-105`: 이전 통과 → 이후 기대 근거는 top-k에 있는데 게이트 기록 없이 보류 → 태그를 붙이지 않고 `untagged_failures`로 1건 드러낸다. 이런 문항은 `regressed_case_ids`와 `case_id`별 분류(`classify_case`)로 확인한다.

### 7-4. 함수 표면

| 함수/클래스 | 입력 | 출력 |
|---|---|---|
| `CaseObservation` | 문항 관측값(§7-1) | 검증된 불변 객체(잘못된 status·top_k·비유한 점수는 `ValueError`) |
| `classify_case(case)` | `CaseObservation` | `CaseDiagnosis(case_id, failed, tag, label, reason, evidence)` (+`.to_dict()`) |
| `classify_cases(cases)` | 시퀀스 | `CaseDiagnosis[]` (입력 순서 유지) |
| `tag_counts(diagnoses)` | `CaseDiagnosis[]` | 4태그 건수(0 포함) |
| `preset_for(tag, current_params=None, target_ids=())` | 태그, 현재 파라미터 | `{id, tag, label, description, changes[]}` |
| `build_fix_plan(diagnoses, current_params=None)` | 분류 결과 | `{schema_version, failed, untagged_failures, items[]}` |
| `diagnose_run(run_id, cases, current_params=None)` | 실행 하나 | `counts`·`cases`·`fix_plan` 묶음(§7-2) |
| `RunSnapshot(run_id, cases)` / `compare_runs(before, after)` | 이전·이후 실행 | Before/After 영수증(§7-3) |

## 8. 검증

```bash
uv run --no-sync ruff check . && uv run --no-sync ruff format --check .
uv run --no-sync pyright
uv run --no-sync pytest tests/backend/unit/test_failure_diagnose.py
uv run --no-sync python scripts/check_secrets.py
```

- 단위 테스트는 외부 네트워크·모델·DB를 쓰지 않는다. `test_module_imports_only_stdlib_and_reader_gate`가 이 모듈이 표준 라이브러리(`math`, `collections.abc`, `dataclasses`, `typing`)와 `runtime.reader_gate`만 import하는지 AST로 확인한다(HTTP·LLM·DB 라이브러리 import 0).
- 테스트가 고정한 것: 4태그 구분, top-k 경계(인덱스 `top_k−1`은 안/`top_k`는 밖), 부분 gold 누락, 검색만 평가, 답변 불가 보류/답변/오류, 표 파싱 상태 경계, 게이트 동점(`>=`로 연다)·`gate_open` 우선·증거 없음, 우선순위 4조합, 프리셋 diff(현재 값 있음/없음/중첩/최소 증가/문턱 실측값), 영수증 집계·전이 항등식·질문셋 불일치·중복 `case_id`, JSON 직렬화와 결정론.

## 9. 한계와 다음 단계

- **실행·재평가·파라미터 저장 배선은 이 PR 범위 밖이다.** 평가 요약·`CaseResultRow` → `CaseObservation` 변환 어댑터, `fix_plan`을 보여 줄 UI(평가 화면 태그 카드), 프리셋 적용 후 같은 dataset으로 재평가를 트리거하는 API는 후속 PR에서 붙인다. 이번 PR은 계약 JSON과 순수 계산만 제공한다.
- **입력은 호출자가 정직하게 채워야 한다.** `is_table`(데이터셋 `qtype`), `table_parse` 상태(파서의 신뢰도·손상 기록), 게이트 판정·점수(`reader_gate.GateDecision.note()`), `passed`(평가 결과)가 없으면 해당 태그는 붙지 않고 `tag=null`이 된다. 이는 잘못 분류하느니 태그를 비우는 쪽을 택한 것이다.
- **4태그는 경량 휴리스틱 분류이고, 실제 평가 데이터로 정밀도를 측정하지 않았다.** 이 모듈은 "개선됐다"고 주장하지 않으며, 개선 여부는 `compare_runs` 영수증(before/after 실측)으로만 판단한다.
- **문턱 완화 값은 P2-01B §4의 실측 두 문턱 비율에서 나왔다.** 독해 게이트를 재지 않은 언어는 `ValueError`로 거부한다. 현재 문턱을 주지 않으면 언어 정책 문턱을 기준으로 계산하며, 현재 값은 `from_known=false`로 표시한다.
- **프리셋은 자동 적용되지 않는다.** 재실행에서 `regressed`가 나오면 `regressed_case_ids`로 확인해 되돌린다.
- 풀버전(그래프 DB·Memory·Twin)은 이 태그 분류와 Before/After 영수증이 실제 데이터에서 유효하다는 근거가 쌓인 뒤에 검토한다.

## 10. 평가 화면 배선 (PR #22)

`application/failure_fix.py`가 평가 결과를 `CaseObservation`으로 옮겨 담고, API 3개와 평가 화면 카드로 연결한다.
분류·diff·영수증 계산은 전부 이 문서의 순수 함수(`diagnose_run`, `preset_for`, `compare_runs`)가 하며 새 추측 로직은 없다.

### 10-1. API

| 메서드·경로 | 응답 | 하는 일 |
|---|---|---|
| `GET /api/v1/projects/{pid}/evaluations/{eid}/failure-diagnosis` | `diagnose_run` 결과 + `fix_plan[].applicable`·`apply_blockers`·`target_nodes` + `current_params` + `latest_rerun` | 저장된 문항 결과만으로 4태그 진단·건수·프리셋 diff·지금 값·자동 적용 가능성 계산(읽기 전용, 외부 호출 0) |
| `POST /api/v1/projects/{pid}/evaluations/{eid}/failure-fix` `{tag, confirmed:true}` → 202 | `{evaluation_id, job_id, tag, changes, applied_nodes, version_id, version_seq}` | 승인한 태그의 프리셋 diff를 **새 비활성 파이프라인 버전**에 적용하고 같은 질문셋으로 `evaluation.run` Job 제출 |
| `GET /api/v1/projects/{pid}/evaluations/{eid}/failure-receipt?after={after_eid}` | `{receipt: compare_runs 결과, before, after, fix}` | 두 평가의 `CaseObservation`으로 Before/After 영수증 생성 |

### 10-2. 평가 결과 → `CaseObservation` 어댑터 규칙

- **gold·후보 매칭은 Recall과 같은 규칙**이다. 기대 근거마다 `gold:{i}` ID를 주고, 최종 후보(`candidates`)를 앞에서부터 보며 아직 찾지 못한 기대 근거와 1자 이상 겹치면(`Locator.matches`) 그 ID를, 아니면 `cand:{chunk_id}`를 쓴다. `top_k`는 평가의 `k`다.
- **`passed`(평가 통과)**: 실행 실패(`row.failed`), 답변 오류, 기존 실패 원인(`row.cause`), 또는 `recall`·`abstention_accuracy`·`citation_validity` 중 `scored` 값이 1 미만이면 실패다. 순위·표현 비교 지표(`ndcg`, `answer_exact_match`)는 품질 검토 항목이라 통과/실패를 가르지 않는다.
- **표 상태(`table_parse`)**: 데이터셋 `qtype == "table"`인 문항만, 답·인용에 실제로 쓰인 표 셀의 신뢰도 기록(`evidence_dna.cells`)에서 읽는다. `total > 0`이고 `needs_human_review > 0`이면 `low_confidence`, 아니면 `ok`, 기록이 없으면 `None`(표 깨짐 태그를 붙이지 않음).
- **게이트**: `evidence_dna.gate`가 `enabled`이고 점수가 매겨진(`scored`) 기록일 때만 `gate_open`·`gate_score`·`gate_threshold`를 옮긴다. 점수 없이 닫힌 게이트는 문턱 과민으로 보지 않는다.
- **현재 값(`current_params`)**: 버전 spec의 모든 retrieve 노드 `k`가 같을 때만 `retrieve.k`, answer 노드 `evidence_k`가 같을 때만 `answer.evidence_k`를 넣는다. 게이트 값은 지난 평가의 Evidence DNA 기록에서만 읽는다. `table_recovery.*`는 아직 실행 경로에 없어 값을 넣지 않는다(`from_known=false`).

### 10-3. 자동 적용 범위와 정직한 한계

- 지금 파이프라인 버전 설정에 실제로 있어 자동 재실행으로 적용할 수 있는 경로는 **`retrieve.k`와 `answer.evidence_k`뿐**이다(온라인 레인 파라미터라 색인 재구축이 필요 없다 — 구축 레인 해시가 달라지면 차단한다).
- `reader_gate.enabled`, `reader_gate.threshold`는 2026-12-26(PR #27)부터 답변 노드 설정이라 모델이 설치돼 있으면 자동 재실행으로 적용한다.
- **표 깨짐**은 파이프라인 설정이 아니라 자료를 고치는 일이라 `table_recovery.*`는 그대로 `PRESET_NOT_WIRED`다. 대신 화면의 **표 다시 읽기**(`POST /evaluations/{eid}/table-recovery`)가 맡는다(10-4).
- 재실행은 현재 활성 버전·기존 버전을 바꾸지 않는다(새 버전은 비활성 후보, 자동 활성화 없음).
- **같은 질문셋 강제**: 새 평가 전 점검의 `case_ids` 순서와 `case_input_sha256`이 원래 평가와 같아야 한다. 다르면 `FIX_QUESTION_SET_CHANGED`로 차단한다.
- **무료 로컬 경로만**: `est_cost`가 0이 아니거나 차단 사유가 있으면 `FIX_PAID_BLOCKED`/`FIX_RERUN_BLOCKED`로 차단한다. 유료 외부 호출 0건, 원격(Vercel)·최종 test·외부 RAG 평가·미완료 평가는 `FIX_RERUN_NOT_ELIGIBLE`이다.
- 같은 평가의 재실행이 진행 중이면 `FIX_RERUN_IN_PROGRESS`(409)로 중복을 막는다.
- `latest_rerun`은 `preflight.failure_fix`에 원래 평가 id를 남긴 평가 중 가장 최근 것이다. 새로고침해도 완료된 영수증이 다시 보인다.

### 10-4. 화면 (`EvalReportPage` → `FailureDiagnosePanel`)

- 평가 결과 리포트의 본문에 **실패 4태그 진단** 카드를 둔다(외부 RAG 평가 제외, 실행 중에는 숨김).
- 4태그 배지·건수(`근거 부족·함정` / `표 깨짐` / `검색 누락` / `문턱 과민`), 통과·실패·4태그 밖 실패 요약, 원인별 프리셋 카드(경로·현재·제안 diff 표와 적용 대상 노드·해당 문항 링크).
- 적용 가능한 프리셋은 **같은 질문셋 재실행** 버튼 한 번으로 Job을 제출하고 진행(`{executed}/{total}문항`)을 폴링한 뒤 **Before/After 영수증**(개선·회귀·순변화, 이전/이후 통과·실패, 태그별 before→after와 해결·유지·이동·유입·신규, 4태그 밖 실패, 개선·회귀 문항)을 보여 준다. 표시하는 수치는 모두 API 응답에서만 온다.
- 한·영 번역 키를 모두 넣었고, 좌/상단 컬러 강조선·생짜 file input·색 리터럴 없이 토큰만 쓴다.

### 10-5. 검증

```bash
uv run --no-sync pytest tests/backend/unit/test_failure_fix_wiring.py
pnpm --dir frontend lint && pnpm --dir frontend test && pnpm --dir frontend build
PLAYWRIGHT_BROWSERS_PATH=/workspace/.cache/ms-playwright pnpm --dir frontend exec playwright test e2e/step106-failure-4tag-wiring.spec.ts
```

- 백엔드: 실제 BM25 k=1 파이프라인·문서 2개·문항 1개 평가에서 `retrieval_miss` 진단 → 승인 → `retrieve.k 1→11`·`answer.evidence_k 5→10` 새 버전 → 같은 문항 재실행 → recall 0→1 영수증(improved 1, net_delta +1)을 API로 검증한다. 적용 불가 경로(`PRESET_NOT_WIRED`), 노드 없음, 범위 초과도 단위 테스트로 고정한다.
- E2E: 위 흐름을 실제 화면에서 버튼 클릭으로 돌려 영수증 표시까지 확인하고, 라이트·다크·영문·모바일(390)에서 디자인 감사(좌/상단 강조선·라디오 원·생짜 file input·진단 카드 가로 넘침)와 axe serious/critical 0건을 확인한다.

### 10-4. 표 다시 읽기 (로컬, 외부 호출 없음)

- 대상: 표 깨짐으로 분류된 문항이 찾은 엑셀. 결과가 저장되지 않아 보류한 수식 칸을 `runtime/excel_formula.py`의 산술 범위(`+ - * /`, `SUM·AVERAGE·MIN·MAX`, 같은 시트)에서 직접 계산해 채운다.
- 먼저 메모리에서만 읽어 채워질 칸을 보여 준다. 승인하면 `xlsx_fill_formulas` 설정으로 새 자료 버전을 만들고, 원래 버전과 평가는 그대로 둔다. 색인을 새로 만들고 다시 평가하는 일은 사용자가 한다.
- 채운 값에는 "(직접 계산한 수식 결과)"를 붙이고 `value_basis="filled_formula"`, `verified=false`로 둔다. 견줄 저장 값이 없어 검증됨으로 올리지 않는다.
- 채우지 않는 칸: 지원하지 않는 함수, 다른 파일 참조, Excel 오류값, 저장된 값이 다시 계산한 값과 다른 수식과 그 값을 쓰는 수식.
- 글자 없는 스캔 표를 다시 읽는 일은 이 기능에 없다. 1~2월 실제 호출에서 Super VL로 확인한다.
- 시험: `test_failure_fix_wiring.py`(실제 업로드부터 답까지), `e2e/step108`(화면). '기준이 너무 엄격' 화면은 점수가 고정된 가짜 판독기로 시험하며 모델 정확도를 재지 않는다.
