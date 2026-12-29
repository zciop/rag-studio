# v6.0 통합 상태 (2026-12-29)

v6.0은 v5 저장소에 **하나의 RAG Studio로** 합친다. v6 시제품을 별도 앱으로 넣지 않는다.

## 기준

- main `cf71341`(PR #46 병합). 이 커밋의 CI는 12개 중 10개 통과, 2개 실패였다.
  - 백엔드(Windows): `test_judge_scores_thousand_questions_quickly` 1건. 파일 두 개를 읽는 데 6,087ms(기준 300ms). 같은 트리인 `985bdf9`에서는 통과했다. 시험 컴퓨터의 일시 지연으로 보이며 이번에는 고치지 않았다(기준을 늦추지 않음).
  - E2E: 3건. 다른 시험이 휴지통에 둔 프로젝트가 화면에 함께 나와 생겼다. 실제 접근성 결함 1건(영어 `Delete permanently` 버튼의 접근 이름이 보이는 글자를 포함하지 않음)을 고쳤고, 시험 2건은 의도한 버튼과 사용자 자료 이름만 정확히 고르게 했다. 기대값은 그대로다.
- 이 컴퓨터(Linux, SQLite)에서 main을 다시 돌린 결과: 백엔드 2,248 통과·15 건너뜀·0 실패, 프론트 155 통과. E2E는 이 컴퓨터에서 브라우저를 내려받지 못해 BLOCKED(CI에서 확인).
- 이전 보고의 수치(백엔드 2,244·프론트 155·E2E 106, v6 407 통과)는 그대로 쓰지 않고 위 재실행 값을 쓴다.

## v6 ZIP 분석 (`RAG_Studio_v6_full_source.zip`)

- 파일 220개, 폴더 없음. 파이썬 모듈 63개, 시험 파일 76개, 상태 문서 57개, 실행 기록 16개, 표·보고서 7개, `index.html` 1개.
- 표준 라이브러리 HTTP 서버와 자체 SQLite를 쓰는 **별도 시제품**이다. 지식은 `개체 | 관계 | 값` 줄로 다루며, v5의 원문 locator·검색·답변 규칙·평가와 다르다.
- ZIP 자체의 `INTEGRATION.md`도 v5를 기준(수집·검색·답변 규칙 9·평가·저장)으로 삼고 v6 SQLite를 옮기지 말라고 적었다.
- v6 시험 재실행(복사본, 외부 호출 0): 410개 중 **403 통과, 7 차단**(`test_i01`이 `reportlab`을 요구, 설치하지 않음). 실패 0.
- 명세표: 기능 63개 모두 `NOT_VERIFIED`, 연구 14개 모두 `DRAFT_NOT_RUN`. 원본 명세는 비공개 계획이라 올리지 않는다(sha256 `175d7b40…`, `c9697929…`).
- 기존 `feat/v6-integration` 브랜치의 `v6_staging/whole_diagnostics.py`는 ZIP 원본과 같은 파일이다. 시제품의 `builder.rank`(겹침 점수)로만 동작해 v5 검색과 무관하다. 이번 PR은 이 파일을 가져오지 않고, 같은 진단을 v5 평가 결과 위에 새로 구현했다(`application/language_breakdown.py`). 그 브랜치는 병합하지 않는다.

## 이번 통합 단위 (PR: v6-01)

| 단위 | 범위 | 내용 | 시험 |
|---|---|---|---|
| 언어 방향별 평가 | P2 다국어 | `GET …/evaluations/{eid}/breakdown?by=language`. 질문 언어 → 정답 근거 언어별 지표. 감지한 언어(`DETECTED`), 번역·외부 호출 0 | `test_language_breakdown.py` 3 |
| Python SDK | P0 F11 | `rag_studio.sdk.StudioClient`. 이 PC 주소만, 프록시·리디렉션 거부, 비용 확인·전송 승인을 보내지 않음 | `test_sdk.py` 10(실제 uvicorn 서버로 HTTP 호출) |
| CLI | P0 F12 | `rag-studio api projects·evaluations·breakdown·ask` | `test_sdk.py` |
| 추적표 | 전체 | `rag-v6/trace.py`: 63개 기능·14개 연구를 v5 모듈·시험 파일에 잇는다. 근거 파일이 없으면 실패 | `test_v6_trace.py` 2 |
| main E2E 실패 | P0 UX | 휴지통 버튼 접근 이름 수정, 시험 2건 선택자 정밀화 | CI E2E |

## 진행률 (가중치: 구현 1, 일부 0.5, 미착수·차단 0)

`uv run python rag-v6/trace.py --junit <결과.xml> --out rag-v6/results`로 다시 낸다. 숫자는 `rag-v6/results/trace-summary.json`.

| 범위 | 기능 수 | 구현 | 일부 | 미착수 | 차단 | 진행률 |
|---|---|---|---|---|---|---|
| P0 | 23 | 11 | 12 | 0 | 0 | 73.9% |
| P1 | 18 | 8 | 10 | 0 | 0 | 72.2% |
| P2 | 22 | 0 | 7 | 10 | 5 | 15.9% |
| 전체 | 63 | 19 | 29 | 10 | 5 | 53.2% |

- 이번 PR 전에는 F11(SDK) 미착수, F12(CLI) 일부였다. 이번 증가: P0 +6.5%p, 전체 +2.4%p.
- 인수 통과는 명세의 기준이 '기존 계약 및 회귀 테스트 통과'인 구현 기능 중, 연결한 시험이 모두 통과한 것만 센다(최대 19개). 전문가 판정·독립 자료·사람 실험·실제 Claude·Codex 실행이 필요한 기준은 저장소 안에서 확인할 수 없어 NOT_MET이다.
- 연구 14개 통과 0. 11개 NOT_RUN, 3개 BLOCKED(R04 Nemotron VL, R10 Deep Agents, R11 Claude·Codex). 합성 자료 결과는 독립 성능 근거로 세지 않는다.
- 이전 추정(P0 89%, P1 70%, P2 0%, 전체 53%)과 범위 나누는 법이 달라 바로 비교하지 않는다.

## 통합 단위 v6-02 D04 반사실 실험 (브랜치 `feat/v6-02-d04`)

- `GET /api/v1/projects/{pid}/experiments/{eid}/counterfactual?candidate=&control=&metric=`. 다른 프로젝트 id면 404. 구성을 바꾸지 않고, 기존 실험의 평가 결과만 다시 읽는다(`application/counterfactual.py`).
- 같은 질문 전후 비교: 기준은 실험의 첫 A 평가. 문항마다 통과·실패 전이(`pass_pass`·`pass_fail`·`fail_pass`·`fail_fail`)와 주 지표 차이, 쌍 부트스트랩 95% 구간을 낸다. 통과 판정은 실패 진단(`failure_fix`)과 같고, 점수는 실험 비교(`experiments._scores`)와 같다. v5 채점·적용 기준(adoption)은 그대로다.
- 문항 집합·문항 입력 해시·대화 맥락·스냅샷·답변 규칙 중 하나라도 다르면 `COUNTERFACTUAL_UNPAIRED`(409)로 거부한다. 청킹 실험처럼 스냅샷이 다른 후보는 이번에 지원하지 않는다.
- 음성 대조군: 기준과 구성(config_hash)이 같은 다른 실행(A 다시 실행, 또는 같은 설정을 새 버전으로 저장한 후보). 전이 0·점수 차이 0이면 통과. 대조군이 없거나 결과가 움직이면 `verdict.evidence=false`, `adoptable=false`.
- 교란 변수: 두 팔의 평가 행에 기록된 구성 해시와 조건 24개(스냅샷·색인·평가셋 버전·문항 해시·k·지표 정의·답변 규칙·판정기·한도·모델·프롬프트·시드·코드·환경·원문 리비전 등)를 같음·다름·unknown으로 적는다. 기록이 없으면 unknown이고, unknown이 있으면 근거로 세지 않는다. 개입 변수는 버전 간 구성 차이(`bm25.params.k` 등)로 적는다.
- 대조군이 깨끗해도 95% 구간이 0을 포함하면 근거로 세지 않는다. 채점 문항 30개 미만이면 표본 작음 경고를 붙인다.
- 시험: `test_counterfactual.py` 6개(외부 호출 0, 해시 임베더·예시 프로젝트). 예시 자료는 dev 4문항이라 개입 차이는 유의하지 않았다(합성 자료, 성능 근거 아님).
- 추적표: D04 PARTIAL → IMPLEMENTED. 인수는 독립 자료가 필요해 NOT_MET 그대로. 진행률 P1 72.2% → 75.0%, 전체 53.2% → 54.0%.
- DB 변경 없음(기존 EvaluationRow·ExperimentCandidateRow에서 계산). 화면은 아직 없다.

## 남은 일 (다음 실행 범위)

1. **P1**: 반사실 보고(D04)를 실험 화면에 보인다. 중단·재개(C06) 시나리오 시험.
2. **P0**: 평가 화면에 언어 방향 표를 보인다. 목적 발견(A01)·위험 발견(A07)을 자료 분석에 잇는다.
3. **P2**: 플러그인 계약(F13)·Skill 패키징(F08)을 v5 Export 위에 만든다. Claude·Codex·Deep Agents·Nebius 실측은 소유자 계정·키가 필요해 BLOCKED.
4. Windows 판정 시간 시험의 일시 지연을 다시 보면 원인을 따로 본다.

## 소유자 확인 필요

- Nebius API 키 없음: 외부 모델 연결은 표시하지 않는다(미연결).
- E2E는 이 컴퓨터에서 미실행(브라우저 내려받기 차단). CI 결과로만 확인한다.
