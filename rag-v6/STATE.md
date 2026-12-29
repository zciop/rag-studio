# v6.0 통합 상태 (2026-12-29)

v6.0은 v5 저장소에 **하나의 RAG Studio로** 합친다. v6 시제품을 별도 앱으로 넣지 않는다.

## 기준

- main `cf71341`(PR #46 병합). 이 커밋의 CI는 12개 중 10개 통과, 2개 실패였다.
  - 백엔드(Windows): `test_judge_scores_thousand_questions_quickly` 1건. 파일 두 개를 읽는 데 6,087ms(기준 300ms). 같은 트리인 `985bdf9`에서는 통과했다.
  - E2E: 3건. 다른 시험이 휴지통에 둔 프로젝트가 화면에 함께 나와 생겼다. 접근성 결함(영어 `Delete permanently` 버튼의 접근 이름)과 `step02` 선택자는 main의 PR #47이 같은 방법으로 고쳤고, 이 PR은 `step104`가 휴지통 프로젝트 이름도 사용자 자료로 보게 한 것만 더한다. 기대값은 그대로다.
  - PR #47은 Windows 판정 시간 시험도 고쳤다(시험이 쌓은 메모리 정리).
- 이 컴퓨터(Linux, SQLite)에서 main을 다시 돌린 결과: 백엔드 2,248 통과·15 건너뜀·0 실패, 프론트 155 통과. E2E는 이 컴퓨터에서 브라우저를 내려받지 못해 BLOCKED(CI에서 확인).
- 이전 보고의 수치(백엔드 2,244·프론트 155·E2E 106, v6 407 통과)는 그대로 쓰지 않고 위 재실행 값을 쓴다.

## v6 ZIP 분석 (`RAG_Studio_v6_full_source.zip`)

- 파일 220개, 폴더 없음. 파이썬 모듈 63개, 시험 파일 76개, 상태 문서 57개, 실행 기록 16개, 표·보고서 7개, `index.html` 1개.
- 표준 라이브러리 HTTP 서버와 자체 SQLite를 쓰는 **별도 시제품**이다. 지식은 `개체 | 관계 | 값` 줄로 다루며, v5의 원문 locator·검색·답변 규칙·평가와 다르다.
- ZIP 자체의 `INTEGRATION.md`도 v5를 기준(수집·검색·답변 규칙 9·평가·저장)으로 삼고 v6 SQLite를 옮기지 말라고 적었다.
- v6 시험 재실행(복사본, 외부 호출 0): 처음에는 410개 중 403 통과, 7 차단(`test_i01`이 `reportlab`을 요구). 소유자 요청으로 `reportlab`을 개발 의존성에 넣은 뒤 **410개 모두 통과, 건너뜀 0, 실패 0**.
  - `reportlab`은 시험용 PDF를 만드는 데만 쓴다(`pyproject.toml`의 `dev` 그룹, `uv.lock` 4.5.1). 제품의 PDF 읽기는 pypdf·pdfplumber이며 배포본에 들어가지 않는다. CI는 `uv sync --locked`로 같은 버전을 설치한다.
  - `test_i01`의 7개 경우를 v5 제품 수집 경로에서 다시 확인하는 `tests/backend/unit/test_v6_intake.py` 7개를 더했다(CI에서 실행). 글자 없는 PDF는 v6 시제품처럼 거절하지 않고 v5 계약대로 `needs_ocr`로 둔다.
- 명세표: 기능 63개 모두 `NOT_VERIFIED`, 연구 14개 모두 `DRAFT_NOT_RUN`. 원본 명세는 비공개 계획이라 올리지 않는다(sha256 `175d7b40…`, `c9697929…`).
- 기존 `feat/v6-integration` 브랜치의 `v6_staging/whole_diagnostics.py`는 ZIP 원본과 같은 파일이다. 시제품의 `builder.rank`(겹침 점수)로만 동작해 v5 검색과 무관하다. 이번 PR은 이 파일을 가져오지 않고, 같은 진단을 v5 평가 결과 위에 새로 구현했다(`application/language_breakdown.py`). 그 브랜치는 병합하지 않는다.

## 통합 단위 v6-01 (PR #48)

| 단위 | 범위 | 내용 | 시험 |
|---|---|---|---|
| 언어 방향별 평가 | P2 다국어 | `GET …/evaluations/{eid}/breakdown?by=language`. 질문 언어 → 정답 근거 언어별 지표. 감지한 언어(`DETECTED`), 번역·외부 호출 0 | `test_language_breakdown.py` 3 |
| Python SDK | P0 F11 | `rag_studio.sdk.StudioClient`. 이 PC 주소만, 프록시·리디렉션 거부, 비용 확인·전송 승인을 보내지 않음 | `test_sdk.py` 10(실제 uvicorn 서버로 HTTP 호출) |
| CLI | P0 F12 | `rag-studio api projects·evaluations·breakdown·ask` | `test_sdk.py` |
| 추적표 | 전체 | `rag-v6/trace.py`: 63개 기능·14개 연구를 v5 모듈·시험 파일에 잇는다. 근거 파일이 없으면 실패 | `test_v6_trace.py` 2 |
| main E2E 실패 | P0 UX | `step104`가 휴지통 프로젝트 이름을 사용자 자료로 보게 함(나머지는 PR #47) | CI E2E |

## 통합 단위 v6-02: Skill 패키징(F08) · 플러그인 계약(F13)

별도 앱이 아니라 v5 내보내기(`application/exports.py`) 위에 얹었다. MCP 서버처럼 모든 패키지에 기본으로 들어간다.

| 항목 | 내용 |
|---|---|
| Skill | `skills/<이름>/SKILL.md`. Agent Skills 머리말(name·description) + MCP 서버·`rag.py` 실행 안내. 이름·구성 버전·문서 수·MCP 도구·rag.py 명령·답변 능력·데이터 정책은 manifest에서만 가져온다. 검색 전용 패키지는 '항상 기권'으로 적고 없는 답변 능력을 적지 않는다 |
| 플러그인 계약 | `plugin.json`(`rag-studio-plugin/1`): 내보내기 ID·형식·구성 버전·구성 해시·manifest SHA256, 진입점(mcp·query·answer·info, 모두 `python <패키지 안 스크립트>`), 권한(`read_package` + manifest가 요구하는 네트워크만: `model_download`·`local_ollama`, 기본 없음), plugin.json을 뺀 모든 파일의 SHA256 |
| 검사기 | `export_plugin.validate`: 모르는 계약 버전, manifest·Studio 저장본과 버전·ID 불일치, 해시 불일치, 목록에 없는 파일, 절대 경로·`..`·역슬래시·드라이브, 심볼릭 링크, 넘친 권한, 패키지 밖·목록 밖 진입점, 중복 JSON 키를 거부한다. 파일을 읽고 해시만 계산하며 패키지 코드를 불러오거나 실행하지 않는다 |
| 연결 | 생성 직후 '플러그인 계약 검사' 단계, 독립 실행 검증의 '파일 해시 확인' 단계. plugin.json이 바뀌거나 없으면 검증 실패(설치·실행 단계는 건너뜀). 이 계약 전에 만든 패키지는 '플러그인 계약 없음(이전 버전)'으로 적고 통과로 세지 않는다 |
| 시험 | `test_export_plugin.py` 31개(LOCAL). 기존 내보내기 시험 5개 파일 그대로 통과 |

- 상태: F08·F13 IMPLEMENTED, 인수 NOT_MET. 명세의 인수 기준(실제 Claude·Codex 호스트 실행, 적대적 패키지 벤치마크)은 저장소 안에서 확인할 수 없다. 실제 호스트에서 Skill을 불러 본 적 없다.
- `plugin.json`은 RAG Studio 자체 형식이다. 특정 호스트(예: Claude Code 플러그인)의 매니페스트 형식이라고 주장하지 않는다.
- 진행률: P2 15.9% → 25.0%(+9.1%p), 전체 53.2% → 56.3%(+3.1%p). P0·P1 변화 없음.
- v6-01의 SDK·breakdown 오류 글 5개에 영어가 없던 것(`test_english_errors.py` 1건 실패)은 v6-01의 `36afd6c`에서 고쳤다.

## 통합 단위 v6-02: 평가 화면의 언어 방향 표 (P0 UX · P2 다국어)

- 평가 보고 화면(`EvalReportPage`)의 '질문 유형별 Recall@k' 아래에 '언어 방향별 Recall@k' 카드를 둔다. 평가가 끝나고 실행한 문항이 있을 때만 `breakdown?by=language`를 부른다.
- 줄마다 '한국어 질문 → 영어 근거'처럼 적고, 교차 언어 줄에 '교차 언어' 표시를 붙인다. 값은 유형별 표와 같은 형식(미측정 —, 미지원 N/A)이다.
- 표 아래에 '언어는 자동 감지했고 번역하지 않았으며, 진단용이라 성능을 따로 증명하는 근거가 아니다'라는 한 줄을 둔다. 한국어·영어 문구를 모두 넣었다.
- 시험: `LanguageBreakdown.test.tsx` 6개(프론트 161 통과). E2E·스크린샷은 이 컴퓨터에서 실행하지 못해 CI로 확인한다.

## 진행률 (가중치: 구현 1, 일부 0.5, 미착수·차단 0)

`uv run python rag-v6/trace.py --junit <결과.xml> --out rag-v6/results`로 다시 낸다.

| 범위 | 기능 수 | v6-01 뒤 | v6-02 뒤 | v6-02 뒤 구현·일부·미착수·차단 |
|---|---|---|---|---|
| P0 | 23 | 73.9% | 73.9% | 11 · 12 · 0 · 0 |
| P1 | 18 | 72.2% | 75.0% | 9 · 9 · 0 · 0 |
| P2 | 22 | 15.9% | 25.0% | 2 · 7 · 8 · 5 |
| 전체 | 63 | 53.2% | 57.1% | 22 · 28 · 8 · 5 |

- v6-01 전에는 F11(SDK) 미착수, F12(CLI) 일부였다(P0 67.4%, 전체 50.8%).
- **인수 통과 19/63**(`rag-v6/results/trace-summary.json`, 2026-12-29 전체 재실행 junit 기준). 명세의 기준이 '기존 계약 및 회귀 테스트 통과'인 구현 기능 중, 연결한 시험이 junit에서 모두 통과한 것만 센다. 나머지는 NOT_MET 39, BLOCKED 5.
- 전체 재실행(v6-02 브랜치, Linux·SQLite): 백엔드 2,299 통과·15 건너뜀·1 실패. 실패 1건은 반사실 실험 오류 문구 8개의 영어 누락(`test_english_errors.py`)이었고, 영어를 넣은 뒤 그 시험만 다시 돌려 통과했다. 프론트 161 통과. 전문가 판정·독립 자료·사람 실험·실제 Claude·Codex 실행이 필요한 기준은 저장소 안에서 확인할 수 없어 NOT_MET이다.
- 연구 14개 통과 0. 11개 NOT_RUN, 3개 BLOCKED(R04 Nemotron VL, R10 Deep Agents, R11 Claude·Codex). 합성 자료 결과는 독립 성능 근거로 세지 않는다.
- 이전 추정(P0 89%, P1 70%, P2 0%, 전체 53%)과 범위 나누는 법이 달라 바로 비교하지 않는다.

## 통합 단위 v6-02: D04 반사실 실험

- `GET /api/v1/projects/{pid}/experiments/{eid}/counterfactual?candidate=&control=&metric=`. 다른 프로젝트 id면 404. 구성을 바꾸지 않고, 기존 실험의 평가 결과만 다시 읽는다(`application/counterfactual.py`).
- 같은 질문 전후 비교: 기준은 실험의 첫 A 평가. 문항마다 통과·실패 전이(`pass_pass`·`pass_fail`·`fail_pass`·`fail_fail`)와 주 지표 차이, 쌍 부트스트랩 95% 구간을 낸다. 통과 판정은 실패 진단(`failure_fix`)과 같고, 점수는 실험 비교(`experiments._scores`)와 같다. v5 채점·적용 기준(adoption)은 그대로다.
- 문항 집합·문항 입력 해시·대화 맥락·스냅샷·답변 규칙 중 하나라도 다르면 `COUNTERFACTUAL_UNPAIRED`(409)로 거부한다. 청킹 실험처럼 스냅샷이 다른 후보는 이번에 지원하지 않는다.
- 음성 대조군: 기준과 구성(config_hash)이 같은 다른 실행(A 다시 실행, 또는 같은 설정을 새 버전으로 저장한 후보). 전이 0·점수 차이 0이면 통과. 대조군이 없거나 결과가 움직이면 `verdict.evidence=false`, `adoptable=false`.
- 교란 변수: 두 팔의 평가 행에 기록된 구성 해시와 조건 24개(스냅샷·색인·평가셋 버전·문항 해시·k·지표 정의·답변 규칙·판정기·한도·모델·프롬프트·시드·코드·환경·원문 리비전 등)를 같음·다름·unknown으로 적는다. 기록이 없으면 unknown이고, unknown이 있으면 근거로 세지 않는다. 개입 변수는 버전 간 구성 차이(`bm25.params.k` 등)로 적는다.
- 대조군이 깨끗해도 95% 구간이 0을 포함하면 근거로 세지 않는다. 채점 문항 30개 미만이면 표본 작음 경고를 붙인다.
- 시험: `test_counterfactual.py` 6개(외부 호출 0, 해시 임베더·예시 프로젝트). 예시 자료는 dev 4문항이라 개입 차이는 유의하지 않았다(합성 자료, 성능 근거 아님).
- 추적표: D04 PARTIAL → IMPLEMENTED. 인수는 독립 자료가 필요해 NOT_MET 그대로. 진행률 P1 72.2% → 75.0%, 전체 53.2% → 54.0%.
- DB 변경 없음(기존 EvaluationRow·ExperimentCandidateRow에서 계산). 화면은 아직 없다.

## 통합 단위 v6-04: C06 중단·재개 20개 시나리오

- 시험: `tests/backend/unit/test_resume_scenarios.py` 20개(LOCAL). 강제 종료는 처리 도중 `BaseException`을 던져 흉내 내고, 같은 DB로 앱을 다시 켜 시작 처리(lifespan)로 복구한다. 외부 응답은 모두 가짜 제공자(httpx.MockTransport)이며 루프백이 아닌 연결은 시도만 해도 실패한다. 실제 외부 호출 0회.
- 범위: 수집 7개(대기 중 취소·도중 취소·마지막 뒤 취소·k번째 종료·저장과 진행률 사이 종료·동시 재시도·두 번 종료), 재개 불가 작업 1개(최적화·외부 평가·문항 생성·연구 단계·피드는 interrupted로 남고 재시도 거절), 평가 5개(대기 중 취소·도중 취소·k번째 종료·동시 재시도·마지막 문항 뒤 종료 — 분모·문항 결과가 끊기지 않은 실행과 같음), 유료 평가 3개, 전송 승인 2개, 연구 1개, 자동 구성 1개.
- 시나리오가 찾은 결함 3개와 수정:
  1. 평가가 아닌 작업에서 '다시 실행'을 두 창에서 함께 누르면 이어 가는 작업이 둘 생겼다 → `jobs.retry`가 이미 이어 가는 작업이 있으면 `JOB_RETRY_SUPERSEDED`(평가와 같은 글)로 거절.
  2. 유료 호출 도중 앱이 꺼지면 예약이 reserved로 남고, 10분이 지나기 전에 다시 실행하면 같은 호출을 다시 보낼 수 있었다 → 시작 처리 `budget.recover`가 남은 예약을 곧바로 unknown(결과 모름)으로 바꿔 정산 전 유료 호출을 막는다.
  3. 유료 호출을 정산한 뒤 문항 결과를 저장하기 전에 꺼지면, 재시도가 그 문항을 다시 실행해 유료 호출이 두 번 나갔다 → 평가 작업이 시작할 때 마지막 문항 결과보다 늦게 만든 예약(보내지 않음 제외)이 있으면 `EVAL_UNSAVED_PAID_CALL`로 멈춘다(다시 실행 불가, 0점으로 채우지 않음, 새 평가로 실행).
- 상태: C06 PARTIAL → IMPLEMENTED. 인수는 NOT_MET 그대로다. 시나리오 20개는 이 저장소에서 정한 것이고 비공개 명세의 시나리오 목록과 대조하지 못했다. 실제 OS 강제 종료·실제 제공자로는 확인하지 않았다.
- 자동 구성은 단계 이어 하기가 없다. 다시 실행하면 처음부터 하되 스냅샷을 다시 쓰고 외부 호출은 0이다.
- 진행률: P1 75.0% → 77.8%(+2.8%p), 전체 57.1% → 57.9%(+0.8%p). P0·P2 변화 없음.

## 남은 일 (다음 실행 범위)

1. **P1**: 반사실 보고(D04)를 실험 화면에 보인다. 중단·재개(C06)는 v6-04에서 20개 시나리오로 확인(인수 NOT_MET).
2. **P0**: 목적 발견(A01)·위험 발견(A07)을 자료 분석에 잇는다. 언어 방향 표는 v6-02에서 화면에 보였다.
3. **P2**: 플러그인 계약(F13)·Skill 패키징(F08)은 v6-02에서 구현(인수 NOT_MET). Claude·Codex·Deep Agents·Nebius 실측은 소유자 계정·키가 필요해 BLOCKED.

## 소유자 확인 필요

- Nebius API 키 없음: 외부 모델 연결은 표시하지 않는다(미연결).
- E2E는 이 컴퓨터에서 미실행(브라우저 내려받기 차단). CI 결과로만 확인한다.
