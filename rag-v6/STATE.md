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

## 이번 통합 단위 (PR: v6-01)

| 단위 | 범위 | 내용 | 시험 |
|---|---|---|---|
| 언어 방향별 평가 | P2 다국어 | `GET …/evaluations/{eid}/breakdown?by=language`. 질문 언어 → 정답 근거 언어별 지표. 감지한 언어(`DETECTED`), 번역·외부 호출 0 | `test_language_breakdown.py` 3 |
| Python SDK | P0 F11 | `rag_studio.sdk.StudioClient`. 이 PC 주소만, 프록시·리디렉션 거부, 비용 확인·전송 승인을 보내지 않음 | `test_sdk.py` 10(실제 uvicorn 서버로 HTTP 호출) |
| CLI | P0 F12 | `rag-studio api projects·evaluations·breakdown·ask` | `test_sdk.py` |
| 추적표 | 전체 | `rag-v6/trace.py`: 63개 기능·14개 연구를 v5 모듈·시험 파일에 잇는다. 근거 파일이 없으면 실패 | `test_v6_trace.py` 2 |
| main E2E 실패 | P0 UX | `step104`가 휴지통 프로젝트 이름을 사용자 자료로 보게 함(나머지는 PR #47) | CI E2E |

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

## 남은 일 (다음 실행 범위)

1. **P1**: 반사실 실험(D04)에 음성 대조군·교란 변수 기록을 v5 실험에 더한다. 중단·재개(C06) 시나리오 시험.
2. **P0**: 평가 화면에 언어 방향 표를 보인다. 목적 발견(A01)·위험 발견(A07)을 자료 분석에 잇는다.
3. **P2**: 플러그인 계약(F13)·Skill 패키징(F08)을 v5 Export 위에 만든다. Claude·Codex·Deep Agents·Nebius 실측은 소유자 계정·키가 필요해 BLOCKED.

## 소유자 확인 필요

- Nebius API 키 없음: 외부 모델 연결은 표시하지 않는다(미연결).
- E2E는 이 컴퓨터에서 미실행(브라우저 내려받기 차단). CI 결과로만 확인한다.
