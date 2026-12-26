# v6.1 실기능 수직 슬라이스 — Evidence DNA 영수증

2026-12-25 · `feat/v6-1-fullstack-slice` (PR #18, Draft) · 유료 외부 호출 0건 · 모두 무료·로컬 결정론.

## 1. 단계별 실측 `stage_timings`

질의 응답(`POST /api/v1/projects/{pid}/query`)의 `data.stage_timings`, 실행 추적(`GET …/traces/{run_id}`),
Builder dry-run(`POST …/pipelines/default:dry-run`), 평가 문항 기록(`diagnosis.stage_timings`)에 5단계
타임라인을 담는다.

| key | 무엇을 잰 것인가 | 출처 |
|---|---|---|
| `retrieve` | 검색·융합·확장·필터 노드 `Stage.latency_ms` 합 | 엔진이 단계마다 잰 값 |
| `rerank` | 재순위 노드(`rerank.*`) `latency_ms` 합 | 엔진이 단계마다 잰 값 |
| `gate` | 독해 게이트 판정 구간 | `perf_counter` |
| `verify` | 인용 검증(`verify_citations`) + 원문 대조(`verify_quotes`) 구간 | `perf_counter` |
| `format` | 응답 payload·근거 글 직렬화 구간 | `perf_counter` |

- 단계가 돌지 않았으면 `duration_ms: null`, `measured: false`다. 0으로 채우지 않는다(가짜 숫자 금지).
  예: 재순위 노드가 없는 구성은 `rerank`가 null, 독해 게이트가 꺼져 있으면 `gate`가 null,
  `mode=retrieve`는 `verify`·`format`이 null이다.
- `steps`는 합산한 엔진 단계 수, `source`는 `engine_stages` 또는 `perf_counter`.

## 2. `QUOTE VERIFIED` — 인용 원문 대조

`data.quote_verification` (그리고 `data.quote_verified`):

```json
{
  "quote_verified": true,
  "checked": 1, "verified": 1,
  "checked_sentences": 2, "matched_sentences": 2,
  "unmatched_sentences": [],
  "citations": [{
    "citation_id": "c1", "chunk_id": "chk_…", "evidence_no": 1,
    "checked_sentences": 2, "matched_sentences": 2,
    "quote": "직원은 매년 15일의 연차 유급휴가를 받는다.",
    "match_span": { "chunk_id": "chk_…", "start": 41, "end": 84, "page": null },
    "quote_verified": true
  }]
}
```

- 답 문장마다 인용한 근거 청크 글 안에 **그대로 존재하는지**를 결정론 대조한다(NFKC·소문자·공백 접기,
  천 단위 쉼표는 같은 값으로 봄). `[n]`이 붙은 문장은 그 번호의 인용만, 추출형(번호 없음)은 인용된 모든 근거를 본다.
- 모든 인용이 일치해야 `quote_verified: true`. 답·인용이 없으면 `null`(미측정).
- `match_span`은 **답을 쓸 때 넘긴 근거 글**(원문 청크 글, 표 검토 보류 셀이 있으면 그 값을 자리표시로 바꾼 글) 기준의 문자 위치다.
  원문 문서 절대 오프셋이 아니다. 문서 원문 위치는 `run.citations[].locator`(청크 범위)로 연다.

## 3. 독해 게이트(`reader_gate`) opt-in

`PR #17`의 `runtime/reader_gate.py` 순수 함수를 `application/query.py`에 **opt-in**으로 연결했다. 기본은 꺼짐(기존 동작과 동일).

```json
{ "question": "…", "reader_gate": { "enabled": true, "language": "ko",
  "scores": [1.53, 0.0], "spans": [[12, 14], null] } }
```

- `reader_gate: true` 또는 `{enabled, language?, scores?, spans?}`. `language` 기본 `ko`(측정한 언어 `ko`·`en`만 허용).
- **점수 입력(`scores`)은 결정론 테스트·외부 판독기 연결용**이다. ONNX 판독기 모델은 다운로드하지 않는다.
- `answer.extractive`: `reader_gate.gated_extractive`를 그대로 호출한다.
  - 닫힘 → `answer_status: "abstained"`, `evidence_dna.abstain_reason`에 사유.
  - 열림 → `answer_status: "answered"`, 게이트 1등 근거의 span 문장 + 추출형 문장(`notes.reader_sentence`).
- `answer.llm`: 게이트가 닫히면 LLM을 호출하지 않고 보류한다(유료 호출 0회). 열리면 평소대로 LLM이 답한다.
- 점수 없이 `reader_gate: true`만 주면 닫힌 판정 + 사유 `독해 점수가 없어 게이트를 열지 못했어요 — 점수 입력이 필요해요`.
- 점수 개수가 근거 개수와 다르면 422 `VALIDATION_ERROR`.

## 4. 셀 신뢰도·저신뢰 사람 검토 계약 (`Docs Proc` 패턴)

- 계약: `domain/evidence.py`의 `CellRef`(행/열 좌표·A1 주소) · `CellEvidence`(`confidence` 0~1, `verified`,
  `needs_human_review`, `usable_as_evidence`, `reason`, `used_in_answer`).
  JSON Schema: `docs/contracts/cell_ref.schema.json`, `docs/contracts/cell_evidence.schema.json`.
- 결정론 판정(`runtime/cell_evidence.py`): **신뢰도 < 0.8 · 미검증 · 신뢰도 없음 → `needs_human_review=true`,
  `usable_as_evidence=false`**(답변 근거 미사용 + 사람 검토 보류). `same_value_in_source`는 같은 값이 원문 글에
  있는지 대조한다.
- 적용 지점
  - `adapters/xlsx_parser.py`: 블록 `meta.cells[]`에 `cell_ref·confidence·verified·needs_human_review·usable_as_evidence·reason·part`를 붙인다.
    셀마다 `value_basis`를 남긴다(2026-12-26 수정).
    - `literal`: 셀에 적힌 값. `verified=true, confidence=1.0`.
    - `recalculated`: 저장된 수식 결과를 지원하는 산술 범위에서 다시 계산해 같았다. `verified=true, confidence=1.0`.
    - `stored_formula`: 다시 계산하지 못했지만 Excel이 파일에 저장한 결과가 있다. 답에 쓰되 `verified=false`로 두고
      "저장된 수식 결과"라고 밝힌다.
    - `filled_formula`: 저장된 결과가 없어 표 다시 읽기에서 직접 계산했다. 같은 규칙으로 답에 쓰되 `verified=false`다.
    - 비어 있음: 저장된 결과가 없거나, 다시 계산한 값과 다르거나, 다른 파일을 가리키는 수식, Excel 오류값. 사람 검토 보류.
  - `runtime/generate.extractive`: 질문이 묻는 칸이 보류 셀이면 그 행을 답으로 쓰지 않는다. 쓸 행이 없으면 답을 보류하고
    어느 셀 때문인지 사유에 적는다(`notes.withheld_cells`).
  - `application/pipelines.py corpus_of`: 블록 메타의 셀 계약을 청크 `meta.cells`로 색인(`corpus.json`)에 옮긴다.
  - `runtime/answer_evidence.collect`: 답변 근거 글에서 검토 보류 셀의 값 부분을 `검토 보류(사람 확인 필요)`로 바꾼다 → 추출형·LLM 어느 쪽도 그 값을 답에 쓰지 못한다.
  - `runtime/structured_xlsx.execute_table`: `value_cells`마다 `cell_evidence`와 `cell_evidence_summary`를 추가(검증 안 된 수식 결과는 보류).
- 기존 색인(`corpus.json`에 `cells` 없음)은 셀 영수증이 0건으로 표시된다(새 색인부터 셀 계약이 실린다).

## 5. Evidence DNA 영수증 (`evidence_dna`)

질의 응답 `data.evidence_dna`, 실행 추적, 평가 문항 `diagnosis.evidence_dna`에 같은 구조가 남는다.
평가 리포트에는 `summary.evidence_receipt` 집계(인용 대조·게이트·사람 검토 보류·함정 문항·토큰/비용)가 붙는다.

```json
{
  "version": 1,
  "status": "verified | review_required | unverified | abstained | error | retrieve_only",
  "gate": { "enabled": false, "open": null, "score": null, "threshold": null, "language": null, "scored": false, "best_index": null, "reason": null },
  "quote_verified": true,
  "quote": { "…": "2번 그대로" },
  "cells": { "total": 6, "verified": 5, "needs_human_review": 1, "usable": 5, "used_in_answer": 5, "unverified_used_in_answer": 0, "review_items": [] },
  "abstain_reason": null,
  "human_review": { "required": false, "reasons": [] },
  "tokens": { "input": 0, "output": 0, "measured": true, "llm_called": false },
  "cost": { "amount": 0.0, "measured": true, "paid_call": false },
  "stage_total_ms": 1.8
}
```

- `tokens`·`cost`: 추출형처럼 LLM을 부르지 않았으면 0(실측: 호출 없음). 로컬 무료 LLM(Ollama)은 `cost 0원 · paid_call false`.
  제공자가 사용량을 주지 않으면 `measured: false`, `input/output/amount: null`(미측정 —, 0 아님).
- `quote_verified`는 **글자가 같은지**만 뜻한다. 답이 맞다는 뜻이 아니다. `quote.quote_state`가 나머지를 구분한다:
  `exact`(글자 일치) / `paraphrased`(LLM이 바꿔 씀, 뜻은 확인 안 함) / `numbers_missing`(인용한 근거에 없는 숫자) /
  `mismatch`(옮겨 적은 답인데 원문에 없음).
- `quote.machine_read=true`는 OCR·비전 모델이 읽은 글과 대조했다는 뜻이다. 원본 이미지와는 대조하지 않았으므로 사람 검토로 남긴다.
- `human_review.reasons`: `low_confidence_cells` / `quote_unverified` / `quote_not_checked` / `quote_numbers_missing` /
  `machine_read_source`. 답한 문항에서만 `required=true`. `notices`는 검토를 요구하지 않는 알림이다
  (`meaning_unchecked`, `stored_formula_used`).
- `cells.used_in_answer`는 답 글에 실제로 나온 셀만 센다. `cells.review_in_answer`는 답에 필요했지만 가려진 셀이다.
- `cells`는 **답이 인용한 근거 청크**의 셀만 센다. 보류 셀이 인용 근거에 있으면 `human_review.required=true`.

## 6. 화면 (`v6.1` 실프런트)

- **Playground**: 5단계 실측 ms 타임라인 바(`StageTimeline`), `QUOTE VERIFIED` 인용 카드(인용 문장·원문 일치 위치),
  Evidence DNA 영수증, 사람 검토 보류 배지. 실행 추적 드로어에도 타임라인.
- **Builder**: dry-run 결과에 5단계 타임라인(게이트·검증·정리는 미측정 —).
- **평가 리포트**: `Evidence DNA 영수증` 카드(집계), 문항 표의 `함정 질문 · 답 없음`·`사람 검토 보류 N` 배지.
- **실패 분석**: 문항별 Evidence DNA 영수증·타임라인·인용 대조 카드·함정/보류 배지.
- 디자인 규칙: 좌/상단 컬러 강조선 0건(기존 `.flow-node--*`·`.walkthrough`의 좌측 강조선 제거), 라디오 원 0건
  (추천 구성 후보를 카드 선택 버튼 + 기본 선택 + `추천` 배지로 변경). CSS는 토큰만 사용(`lint_tokens.py` 통과).
- i18n: 새 문구 전부 KO/EN(`en.ts`, `server-en.ts`).

## 7. 한계 (정직)

- ONNX 판독기 모델은 받지 않는다 — 게이트 점수는 요청으로 주입하거나 외부 스코어러가 넘겨야 한다(미연결 시 닫힘 판정).
- `QUOTE VERIFIED`는 **문자 그대로 대조**다. LLM의 바꿔쓴 답은 일치하지 않아 `false`가 될 수 있다(의미 충실도 판정이 아님).
- 셀 근거는 xlsx 파서·구조화 계산 결과에만 붙는다. Nemotron VL `Span`은 이번 범위에서 바꾸지 않았다.
- `match_span`은 근거 글 기준 오프셋이며 원문 문서 절대 오프셋이 아니다.
- Playground UI에는 게이트 점수 입력란이 없다(옵션은 API·평가 기록에서 확인).
- 기존 색인의 `cells` 메타가 없는 청크는 셀 영수증 0건이다.
