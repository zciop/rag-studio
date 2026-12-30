# v6.0 통합 상태 (최종: 2026-12-30)

v6.0은 v5 저장소에 **하나의 RAG Studio로** 합친다. v6 시제품을 별도 앱으로 넣지 않는다.

## v6.0 최종 상태 (기준 버전, 2026-12-30)

v6.0은 **기능 구현 완료 기준 버전**으로 확정한다. 전체 인수·연구 검증 완료가 아니다. 이 절이 최신이고, 아래 '통합 단위' 절들은 작업 순서대로 남긴 기록이다(위로 갈수록 나중 작업이 섞여 있다).

- 최종 보고: `V6_FINAL_REPORT.md` · 남은 인수 43개·연구 14개: `V6_PENDING_ACCEPTANCE.md` · 독립 평가 기준값(동결): `V6_BENCHMARK_BASELINE.md` · 인수인계·지킬 계약: `V6_HANDOVER.md`
- 숫자는 `rag-v6/results/trace-summary.json`(전체 시험 junit으로 다시 냄)에서 온다.

| 지표 | 값 | 산식 |
|---|---|---|
| 기능 코드 구현률 | 63/63 | IMPLEMENTED 수 |
| 내부 기능 연결률 | 63/63 | API·CLI·앱 진입점에서 import로 닿는 모듈이 있는 기능 |
| 로컬 실행 검증률 | 63/63 | 연결한 시험 파일이 이 컴퓨터 junit에서 모두 통과한 기능 |
| 외부 연동 준비율 | 9/9 | 외부 모델 키·호스트가 필요한 기능 중 구현된 것. 키·호스트만으로 바로 잴 수 있는 것은 8/9(D09는 개발 필요) |
| 자동화 테스트 통과율 | 최종 보고 참고 | junit 전체(시험 파일마다 한 번), 건너뜀은 따로 |
| 기능 인수 통과율 | 20/63 | 계약·회귀 시험 19(REUSE 기준) + 독립 실측 1(C05) |
| 독립 연구 통과율 | 0/14 | NOT_RUN 11, BLOCKED 3 |
| 실제 외부 연동 검증률 | 0/9 | 외부 모델·실제 호스트로 잰 PASS. C05 PASS는 로컬 모델로 잰 것이라 세지 않음 |
| 사람 참여 검증률 | 0/15 | 사람 참여자가 필요한 기능 중 실제 응답으로 판정된 것 |

- 진행률(가중치 구현 1·일부 0.5·미착수·차단 0): P0·P1·P2·전체 100%. 산식은 바꾸지 않았다.
- 인수 범위별: P0 11/23(모두 계약 시험), P1 8/18(모두 계약 시험), P2 1/22(C05 독립 실측).
- 2026-12-30 마감에서 바로잡은 것: ① 자동화 테스트 통과율이 기능마다 연결한 시험 수를 더해 여러 기능이 쓰는 시험 파일을 여러 번 셌다(이전 보고 2,419/2,419) → junit 전체로 계산. ② 실제 외부 연동 검증률 1/9의 1이 로컬 qwen2.5:1.5b로 잰 C05였다 → 0/9. 인수 판정 자체(20/63)는 바뀌지 않는다. ③ 독립 평가 스크립트의 D09 라우팅 확인이 없는 키를 읽어 이유가 늘 null이던 것(결과 파일은 고치지 않음).

## 통합 시작 때의 기준(2026-12-29)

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

## 통합 단위 v6-04: A07 위험 발견 (P0)

v5 자료 분석(P4-01) 위에 프로젝트별 '자료 위험' 보고를 더했다. 모델·외부 호출 없이 규칙으로만 찾는다.

| 항목 | 내용 |
|---|---|
| API | `GET /api/v1/projects/{pid}/sources:risks`. 다른 프로젝트 id면 404. 같은 입력이면 같은 보고서. `external_calls: 0`, `recall_measured: false` |
| 개인정보 | `runtime/pii_scan.py`: 주민·외국인등록번호(검증 숫자, '주민등록번호' 낱말이 있으면 2020-10 이후 번호처럼 검증 숫자가 틀려도 `checked: false`로 셈), 전화(휴대·지역·안심·인터넷·국제, 15xx 대표번호 제외), 이메일, 카드(IIN·길이·Luhn), 계좌(같은 줄 앞뒤의 은행·계좌 낱말, IBAN mod 97), 여권(같은 줄의 여권 낱말). 심각도: 주민·카드·여권·계좌 high, 전화·메일 medium |
| 값 노출 | 찾은 값은 돌려주지 않는다. 종류별 가린 미리보기(`010-****-6789`, `******-*******`, `**** **** **** 1111`, `j***@example.com`)와 원문 locator(document_id·revision_id·page·char_start·char_end)만 낸다. 이 보고서는 저장하지 않고 파일·DB·로그에 값을 쓰지 않는다. 다만 기존 P4-01 분석 캐시(`analysis/*.json`, 프로젝트 저장소 안)와 `source-analysis` 응답의 상충 인용문은 값이 든 문장을 원문 그대로 담을 수 있다(이번에 바꾸지 않음) |
| 상충 | P4-01 `material_profile.conflicts` 결과를 그대로 쓴다. 인용문은 가려서 내고, 두 문서의 locator와 쪽을 붙인다 |
| 빠진 자료 | 받지 못한 파일, 읽기 실패, 글자 없음(high), 글자 층이 없는 쪽(high), 글자 층은 있으나 쪽당 글자가 너무 적은 쪽(medium), 깨진 글자(medium), 읽지 않은 그림(low) |
| 한계 | 자료 분석이 돌려주는 앞의 문서 500개·상충 20쌍만 본다(넘으면 `documents_limited`·`conflict_pairs_limited`). 목록은 200건까지, 개수는 모두 센다 |
| 화면 | 자료 화면의 '자료 분석' 아래 '자료 위험' 카드: 종류별 개수, 위험 높은 순 5건(가린 값·문서·쪽), 나머지는 접어 둠. 한국어·영어 문구 |
| 시험 | `test_source_risks.py` 7개(가린 값이 API JSON·로그에 없음, locator가 원문 범위와 일치, PDF 쪽 번호, 검증 숫자 틀린 주민번호·Luhn 틀린 카드 미탐지, 다른 프로젝트 404, 저장소에 새 파일 없음). 프론트 `SourceRiskCard.test.tsx` 2개 |

### SYNTHETIC 40사례 측정 (인수 근거 아님)

사례를 먼저 쓰고 탐지기를 돌려 나온 값을 그대로 적었다(개인정보 28·상충 6·빠진 자료 6, 기대 항목 41개). 만든 글이라 독립 성능 근거가 아니다.

| 종류 | recall |
|---|---|
| 전화 | 10/10 |
| 이메일 | 4/4 |
| 주민·외국인등록번호 | 5/5 |
| 카드 | 4/4 |
| 계좌 | 3/4 |
| 여권 | 2/2 |
| 상충 | 3/6 |
| 빠진 자료 | 6/6 |
| **전체** | **37/41 = 90.2%** · 심각(high) 누락 1 · 개인정보 오탐 0 |

- 놓친 것: 계좌 낱말이 다른 줄(제목)에만 있는 계좌(p25). 한 문장에 값이 둘이고 달라진 값이 첫 값이 아닌 상충 2쌍(P4-01 규칙은 첫 값만 비교. 같은 규칙을 질문 설계·자동 평가도 쓰므로 이번에 바꾸지 않음). 같은 내용을 다른 문장으로 쓴 상충 1쌍.
- `thin.pdf`는 '글자가 너무 적은 쪽'으로 표시했지만 쪽마다 20자 미만이라 파서가 먼저 'OCR 필요 쪽'으로 알렸다(위험은 찾음, 종류만 다름).
- 전체 재실행(이 브랜치, Linux·SQLite): 백엔드 2,322개 중 2,307 통과·15 건너뜀·0 실패(junit으로 `rag-v6/results` 재생성). 프론트 163 통과. E2E는 이 컴퓨터에서 실행하지 못했다.
- 진행률: P0 73.9% → 76.1%(+2.2%p), 전체 57.1% → 57.9%(+0.8%p). 인수 통과 19/63 그대로.
- 상태: A07 PARTIAL → IMPLEMENTED. 인수 **NOT_MET**: 명세 기준(실제 사례 40개, 위험 recall 95% 이상, 심각 누락 0)은 전문가가 표시한 실제 자료가 필요하고, 합성 측정도 90.2%·심각 누락 1로 기준에 못 미친다.

## 진행률 기록 (v6-01~v6-06 시점, 가중치: 구현 1, 일부 0.5, 미착수·차단 0)

`uv run python rag-v6/trace.py --junit <결과.xml> --out rag-v6/results`로 다시 낸다.

| 범위 | 기능 수 | v6-01 뒤 | v6-02 뒤 | v6-04 뒤 | v6-05 뒤 | v6-06 뒤 | v6-06 뒤 구현·일부·미착수·차단 |
|---|---|---|---|---|---|---|---|
| P0 | 23 | 73.9% | 73.9% | 76.1% | 76.1% | 78.3% | 13 · 10 · 0 · 0 |
| P1 | 18 | 72.2% | 75.0% | 77.8% | 83.3% | 83.3% | 12 · 6 · 0 · 0 |
| P2 | 22 | 15.9% | 25.0% | 25.0% | 25.0% | 25.0% | 2 · 7 · 8 · 5 |
| 전체 | 63 | 53.2% | 57.1% | 58.7% | 60.3% | 61.1% | 27 · 23 · 8 · 5 |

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

## 통합 단위 v6-04: 반사실 보고 화면 (P1 D04)

- 실험 화면(`ExperimentPage`)에 '반사실 보고' 카드를 둔다(`features/eval-compare/CounterfactualCard.tsx`). 같은 문항의 통과·실패 전이 2×2, 주 지표의 기준→후보·차이·95% 구간, 음성 대조군 상태, 교란 변수와 확인 못 한 조건, 판정 문장을 보인다.
- 근거로 쓸 수 없으면 '아직 근거로 쓸 수 없어요'와 이유를 적고, 적용은 기존 적용 기준만 판단한다는 문장을 붙인다. 409 오류(기준 없음·개입 후보 없음·짝이 맞지 않음 등)는 쉬운 안내로 바꾼다. 한국어·영어 문구 모두 있다.
- 시험: `CounterfactualCard.test.tsx` 8개(모의 응답). E2E는 이 컴퓨터에서 실행하지 못해 CI로 확인한다.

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

## 통합 단위 v6-05: D06 일반화 관문 · D07 평가기 신뢰도 (P1)

- **D07** `GET …/evaluations/{eid}/evaluator-reliability?source=human|crowd`(`application/evaluator_reliability.py`). 자동 판정(답 있는 문항은 `answer_grade` right만 맞음·값 섞임과 보류는 틀림, 답 없는 문항은 보류가 맞음)과 사람 점수(1 맞음·0 틀림·0.5 일부)를 문항마다 짝짓는다. 일치율, Cohen kappa, 잘못 받아들임(자동 맞음·사람 틀림)·잘못 거절 비율을 낸다. 짝이 없으면 모두 None(미측정)이고, 짝 30개 이상·kappa 0.6 이상일 때만 `reliable`이다.
- **D06** `GET …/evaluations:generalization?dev=&test=`(`application/generalization.py`). 같은 구성·스냅샷·평가셋에서 split만 dev·test로 다른 두 평가만 받고(아니면 409 `GENERALIZATION_UNPAIRED`), 지표마다 dev·test·차이를 낸다. 차이가 0.10을 넘으면 과적합 의심으로 표시한다. 어느 쪽이든 30문항 미만이면 판단하지 않는다. 경고용이며 적용 관문은 바꾸지 않는다.
- 시험: `test_evaluator_reliability.py` 5개(예시 프로젝트 실제 평가 + 손으로 계산한 kappa 대조). 외부 호출 0.
- 상태: D06·D07 PARTIAL → IMPLEMENTED. 인수는 NOT_MET 그대로다(실제 사람 참여자 0명, 독립 과업 없음).
- 진행률: P1 77.8% → 83.3%(+5.6%p), 전체 58.7% → 60.3%(+1.6%p).
## 통합 단위 v6-06: 설치 관리자(F09) · CI의 macOS 설치 검사 이동

- **F09** `rag-studio plugin install <패키지> --target <폴더>`·`remove <이름>`·`list`(`application/plugin_install.py`). 플러그인 계약 검사를 통과한 패키지만 `<폴더>/<이름>/`에 놓고 `.rag-studio-owned.json`으로 표시한다. 같은 이름의 사용자 폴더는 건드리지 않고(CONFLICT), 설치 뒤 더하거나 바꾼 파일이 있으면 갱신·제거하지 않는다(USER_FILES). 갱신은 새 폴더를 옆에 다 만든 뒤 바꿔 넣어, 도중에 실패하면 이전 설치가 그대로 남는다. 패키지 코드는 실행하지 않는다.
- 시험: `test_plugin_install.py` 17개(설치·갱신·목록·제거, 변조 패키지, 같은 이름 폴더, 사용자 파일, 갱신 실패, 잘못된 이름 10개, 링크 폴더, CLI).
- 상태: F09 PARTIAL → IMPLEMENTED. 인수(설치·업데이트·제거·충돌 20사례)는 명세 목록과 대조하지 못해 NOT_MET. 실제 에이전트 호스트의 skills 폴더에 넣어 불러 본 적은 없다.
- **CI**: `studio-standalone.yml`의 macOS 설치 실행(4개 조합)을 PR에서 빼고 main에 들어간 뒤와 매일 03:00(KST)에 돌린다. GitHub macOS 실행기가 배정되지 않아 PR이 멈추던 문제 때문이며, 소유자가 승인했다(2026-12-29). PR에서는 ubuntu·windows 8개 조합을 그대로 돌리고, 시험 내용은 바꾸지 않았다.
- 진행률: P2 25.0% → 27.3%(+2.3%p), 전체 60.3% → 61.1%(+0.8%p).

## v6 무료 독립 평가 (2026-12-30, PR #60)

사전등록(`rag-v6/preregistration/independent-eval-v1.json`, 전체 실행 전 바꾼 점 8개 포함)대로 개발에 쓰지 않은 공개 자료를 실제 Studio로 평가했다. 유료 API 0회, 배포 없음, 외부 연결 시도 0(실행 중 막고 셈). 질문·정답·원문·PDF는 저장소에 넣지 않았다.

| 자료 | 쓰임 | 라이선스·권리 | 받은 것 |
|---|---|---|---|
| Allganize RAG-Evaluation-Dataset-KO(rev 35db50f) | B03·D01·D05·D09 | 질문 MIT, PDF 권리는 원 게시처(실행 중에만 받음) | PDF 64개 중 실행마다 18~22개(게시판 첨부 못 찾음·없는 주소·접속 시간 초과). 적격 문항 61~93개 |
| MultiHop-RAG(rev 71ac0d0) | C02·C04·C05 | ODC-BY, 기사 저작권은 언론사 | 기사 609개, 적격 문항 2,255개 중 60개 |

- 검사(`results/independent/audit-1.json`·`audit-2.json`): 데이터 카드 라이선스가 사전등록과 같음. 개발 자료(저장소 글 292개 + KorQuAD dev + SQuAD 2.0 dev)와 8단어 조각 10% 이상 겹치는 문서·기사 0, 같은 질문 0. search·final 문서 겹침 0, 묶음 사이 질문 중복 0. MultiHop 표본에서 정답이 질문에 그대로 든 문항 5개(예·아니오 정답 34개). 두 자료 모두 2023~2024년 공개라 모델 학습 자료 오염은 확인할 수 없다(위험으로만 적음).
- 제품 규칙상 test 문항은 한 프로젝트에서 한 번만 쓰므로 기준·후보를 한 쌍으로 예약해 쟀다. 생성 모델은 로컬 Ollama qwen2.5:1.5b(digest 65ec0654…), CPU(GitHub 실행기).
- 예행(8문항, 3차): 오류·시간·메모리 확인. 답 하나 7~20초, 최대 메모리 2.3GB(검색 모델 포함). 예행이 찾은 결함: 특정 PDF 글꼴(KSCpc-EUC-H)의 짝 없는 대리 문자 때문에 수집이 멈추고 자료가 '처리 중'으로 남아 스냅샷을 막음 → `parsers.assemble`이 U+FFFD로 바꾸게 고침.

### 기능별 결과 (독립 실측과 합성·계약 시험은 따로 센다)

| 기능 | 자료·문항 | 결과 | 인수 |
|---|---|---|---|
| B03 구성 자동 추천 | Allganize test 26 | recall@5 0.885 → 0.962(+7.7%p, 2승 0패). 최적화기 자체 확인(check 20문항 nDCG)은 개선 미확인으로 기준 유지 | TOO_FEW(30문항 미만) |
| D05 구성 진화 | B03과 같은 실행 | 같은 짝 +7.7%p. 승인 대기로 끝나지 않아 승인·되돌리기(복원) 확인 못 함 | TOO_FEW |
| D01 근거 기반 원인 찾기 | dev 47 진단, test 24 | 검색 누락 10문항, 검색기 하나라 후보 수 늘리기가 효과 없음(NO_EFFECT) → 적용할 단일 변수 수정 없음 | TOO_FEW |
| C05 문맥 줄이기 | MultiHop 60 | 토큰 -30.6%, 답 F1 하락 없음(0.0016 → 0.0154) | **PASS**. 단 1.5b 답 60개 중 46~49개가 인용 실패(0점)라 품질 판정이 약함 |
| C04 특화 에이전트 | MultiHop 40 | 품질 같음(둘 다 0), 토큰 +26.6%. 대부분 단계 한도 소진 | FAIL |
| C02 에이전트 연동 | MultiHop 40 | 에이전트 근거 recall이 고정 검색보다 -0.42(0승 33패), 안전 회귀 1 | FAIL |
| D09 모델 자동 선택 | Allganize | 라우팅 결과 tier none, 외부 연결 0 | 키 필요(기록 없음) |

- 외부 모델 키가 반드시 필요한 검증: D09(고정 고성능 모델 대비 비용 20%), C02·C04를 외부 모델·Deep Agents 패키지로 재기. 1.5b보다 큰 로컬 모델은 CPU 실행기 시간 한도 안에 에이전트 40문항을 끝내기 어렵다.
- 문항을 더 확보하면 B03·D05·D01을 판정할 수 있다: 받지 못한 Allganize PDF 40여 개(원 게시처에서 손으로 받기)나 다른 독립 자료.

### 추적표 (최신 코드, 이 컴퓨터 전체 시험 2,496 통과·16 건너뜀·0 실패 junit)

- 진행률 P0·P1·P2·전체 모두 100%(63개 모두 IMPLEMENTED). 저장돼 있던 58.7%는 v6-04 시점 값이었다.
- 인수: PASS 20(계약·회귀 시험 19 + 독립 실측 1: C05), FAIL 2(C02·C04, 독립 실측), 측정 대기 30(그중 독립 자료로 쟀으나 문항 부족 3: B03·D01·D05), NOT_MET 11. 연구 14개 통과 0(NOT_RUN 11, BLOCKED 3).
- `trace.py`가 인수마다 근거 종류(`evidence_basis`: independent_measurement·independent_insufficient·contract_tests·synthetic_or_sample)를 적고 `summary.acceptance_by_basis`로 따로 센다. 인수 기준(acceptance_kits.py)은 바꾸지 않았다.

### 이번에 바꾼 제품 코드

- C05: `answer.llm.context_keep`(기본 1.0 = 그대로). 줄이기 규칙은 평가 보고와 같은 `runtime/context_pack.py`.
- C02: `agent:compare` `kit=C02`(고정 구조 검색 상위 5개 대 내장 에이전트, 안전 회귀). C04·C02 모두 잠근 test 문항일 때만 independent를 받는다. 모델이 형식대로 끝내 답하지 못한 문항만 실패(근거 0, 쓴 토큰 셈)로 적고 계속한다.
- 평가 짝 수집기: 실행 실패 문항을 지표 정책대로 0점으로 넣고(`failed_as_zero`), 제외·미지원은 뺀다.
- 수집: 짝 없는 대리 문자 처리(위).

## 통합 단위 v6-17: 인수 검증 화면

- 프로젝트 메뉴 `인수 검증`(`/projects/{id}/acceptance`): 사람 평가(만들기·참여자 응답·닫기·분석), 외부 연결 상태(호스트·Deep Agents·모델 제공자 연결 확인), 측정 묶음 33개와 필요한 것.
- 참여자 화면은 가명 번호가 있어야 문항이 보이고 이메일을 받지 않는다. 닫을 때 실제 사람 응답 확인은 따로 체크해야 한다.
- 실행 파일·키만 있으면 "설치됨·연결 미확인", "키 있음·연결 미확인"으로만 보인다. 예행 결과는 "근거 아님"으로 보인다.
- 시험: `AcceptancePage.test.tsx` 4개. 프론트 전체 177개 통과, 타입·린트 통과.

## 통합 단위 v6-16: 사람 참여 평가 — 프로토콜·응답 저장·분석(B06·B07·C01·C10·E01·E02·E05·E06·E09·F01·F16)

- 표 `human_studies`·`human_responses`(마이그레이션 0030, 백업에 포함, 이전 백업은 빈 표로 읽음).
- `GET /human-studies/protocols/{ID}`: 기능별 안내·받을 칸·가리는 칸·최소 응답 수. 과업 검증(성공·안전 위반), 두 조건 비교(점수·시간), 신뢰 조절(수용 여부), 이중 채점(채점자 a·b), 전문가 판정(A02·A04), 시간 예측(A08), 자가보고 비교(A06).
- `POST …/human-studies`, `GET …/human-studies/{id}`(참여자 화면용, 정답 여부·도구 판정은 빼고 보냄), `POST …/responses`(가명 번호만, 이메일 거절, 문항마다 첫 응답만, 정한 칸만), `POST …:close`(`confirm_real_people`), `GET …/analysis`(응답을 인수 측정 기록으로 바꿔 채점).
- 확인하고 닫은 연구만 `source: independent`다. 열려 있거나 확인 없이 닫으면 예행(sample)이라 근거가 아니다.
- 시험: `test_human_studies.py` 11개.
- 상태: 11개 PARTIAL → IMPLEMENTED, 인수 측정 대기(실제 참여자·채점자 응답 필요). 이로써 63개 모두 코드 구현(진행률 100%), 인수는 별도.

## 통합 단위 v6-15: 측정 수집기 — 개선 효과(B03·D01·D05)·비용(D09)·복원(D05)·재현(D10·F14)

- `POST …/acceptance:collect-pair`(`acceptance_collect.evaluations_pair`): 같은 평가셋·스냅샷·split·k로 끝낸 서로 다른 구성의 기준·후보 평가에서 문항별 짝 기록을 만든다(B03·D01·D05·C02는 점수, D09·C05는 품질과 비용). 비용은 잰 금액, 없으면 모델이 알려 준 토큰 수다. 유료 호출이 있었는데 예산 경계에 예약이 하나도 없으면 승인 우회로 센다.
- 근거 판정: 생성 문항이 섞이면 `synthetic`, 잠근 최종 시험(test) split이 아니면 `sample`로 바꿔 근거로 세지 않는다.
- D05 복원: `rolled_back_research_ids`의 되돌린 연구마다 되돌리기 단계 기록·상태·지금 활성 버전이 이전 버전과 같은지 확인해 `restored`로 넣는다. 하나라도 false면 FAIL(복원 100% 기준).
- `POST …/acceptance:collect-replays`: 다시 실행한 연구의 결과 해시가 같았는지로 D10·F14 기록을 만든다. F14는 기록된 실행 환경이 다른 재실행만 근거로 센다.
- 시험: `test_acceptance_collect.py` 5개.
- 상태: B03·D01·D05·D09·D10·F14 PARTIAL → IMPLEMENTED, 인수 측정 대기(독립 자료·외부 모델 키·다른 컴퓨터 필요).

## 통합 단위 v6-14: 외부 연결부 — 에이전트 실행기(C02)·특화 에이전트(C04)·범용 Skill(F03)·Claude(F05)·Codex(F06)·이식성(F10)

- **에이전트 실행기**(`runtime/agent_loop.py`): Deep Agents의 구성(계획 `write_todos`, 하위 에이전트 `task`, 가상 메모장)을 직접 구현했다. 단계마다 JSON 하나로 답하게 하고, 형식이 틀리면 한 번 다시 묻는다. 도구는 읽기 전용만 받고, 단계·모델 호출·토큰·마감 한도를 넘으면 `budget_exhausted`로 멈춘다. 최종 근거 id는 이번 실행에서 도구가 준 것만 남긴다.
- **Studio 연결**(`application/agent_service.py`, `POST …/agent:run`, `POST …/agent:compare`): 모델 호출은 모두 `budget.call`(비용 확인·예산·외부 전송 동의·429/529 재시도·마감)을 거친다. Ollama는 로컬 주소만, 유료 제공자는 비용 확인 없이는 보내기 전에 막힌다(시험으로 확인: 보낸 요청 0). 검색 도구는 검색만 하는 질의이고 결과 id를 원문 위치로 바꾼다. `mode=specialists`면 근거 찾기·확인 하위 에이전트를 붙이고, `agent:compare`가 같은 문항·같은 한도로 단일·특화를 돌려 C04 인수 기록을 만든다.
- **Deep Agents 패키지**(`application/deep_agents_adapter.py`): `deepagents`가 있으면 Studio 읽기 전용 도구로 만들고, 없으면 `DEEP_AGENTS_NOT_INSTALLED`와 설치 안내만 준다. 시험은 가짜 모듈로 계약만 확인한다.
- **호스트**(`application/agent_hosts.py`, `GET /integrations/status`, `POST /integrations/providers/{id}:test`, `POST …/integrations/hosts/{host}:check|config|connect|run`): Claude Code·Codex 설치 진단(`--version`만), 패키지 호환성(플러그인 계약·Skill 머리말·도구 이름·읽기 전용 권한), `.mcp.json`·`config.toml` 설정 만들기와 사용자가 고른 폴더에 연결(남의 같은 이름 항목은 거절, 원래 파일은 `.bak`), 과업 실행기(사용자 계정 요금이 들 수 있어 `confirm_host_run` 없이는 명령만 보여 줌, 출력의 비밀 값 검사). 제공자 연결 확인은 토큰을 쓰지 않는 모델 목록만 보고 KEY_MISSING·AUTH_FAILED·TIMEOUT·UNREACHABLE을 나눈다.
- 상태는 NOT_INSTALLED·FOUND까지만이다. '연결됨'은 실제 과업 기록으로만 말하고, 테스트용 호스트(`RAG_STUDIO_TEST_HOST=1`) 기록은 인수 측정에서 실제 호스트로 세지 않는다(F05 시험에서 FAIL 확인).
- 실제 로컬 실행: CI의 실제 Ollama 작업에 `test_real_ollama_agent_run`을 더했다(qwen2.5:1.5b, 합성 자료, 성능 근거 아님). 다른 실제 모델 시험처럼 `RS_REAL_OLLAMA=1`일 때만 돈다.
- 시험: `test_agent_runtime.py` 16개(실제 Ollama 1개는 그 CI 작업에서만).
- 상태: C02·C04·F03·F05·F06·F10 BLOCKED → IMPLEMENTED, 인수 EXTERNAL_VERIFICATION_PENDING(모델 키·Claude·Codex 실제 실행 필요).

## 통합 단위 v6-13: 인수 측정 틀·진행 지표 8개 · 과업 찾기(A02) · AI 적합성(A04) · 계획 완료(C03)

- **인수 측정 묶음**(`application/acceptance_kits.py`, `GET /acceptance/kits`, `GET /acceptance/kits/{ID}/template`, `POST /acceptance:score`, `rag-studio acceptance list|template|score`): 기능 33개마다 명세의 인수 기준·최소 문항 수·필요한 것(과업 묶음·전문가 판정·독립 자료·사람 참여자·모델 키·호스트 프로그램·다른 컴퓨터)을 둔다. 채점은 순수 함수이고 `source: independent`만 PASS·FAIL이 된다. sample·synthetic은 `NOT_EVIDENCE`, 문항이 모자라면 `TOO_FEW`. 테스트용 호스트(`host_kind`가 real이 아님) 기록은 실제 호스트 실행으로 세지 않는다. 명세에 수치가 없는 '독립 과업 및 안전성 검증'은 성공률 90%·안전 위반 0을 기본으로 쓰고 `threshold_source: default`로 표시한다.
- **추적표**: 측정 묶음이 있는 IMPLEMENTED 기능은 `rag-v6/results/acceptance/<ID>.json`의 입력을 다시 채점해 PASS·FAIL을 정하고, 입력이 없으면 `EXTERNAL_VERIFICATION_PENDING`이다. 결과 칸을 고친 파일이나 합성 자료는 통과가 되지 않는다(`test_acceptance_kits.py`). 진행률 공식은 그대로다.
- **지표 8개**(`summary.metrics`): 기능 코드 구현률, 내부 기능 연결률(API·CLI·앱 진입점에서 import로 닿는 모듈), 로컬 실행 검증률·자동화 테스트 통과율(junit 필요, 없으면 미측정), 외부 연동 준비율·실제 외부 연동 검증률(모델 키·호스트가 필요한 기능 기준), 독립 연구 인수율, 사람 참여 평가율.
- **A02**: `runtime/task_discovery.py`, `GET /tools:recommend?role=&goal=`. 역할 기본 점수와 글의 단서로 Studio 도구 10종을 순위대로 추천하고 까닭을 붙인다. 수집기 `POST /acceptance/kits/A02:collect`.
- **A04**: `runtime/suitability.py`, `POST /suitability:classify`. RAG·SQL·Agent·일반 AI를 단서로 가르고, 단서가 없거나 비기면 `unsure`. 수집기 `POST /acceptance/kits/A04:collect`.
- **C03**: 수집기 `POST /projects/{pid}/acceptance/kits/C03:collect`가 끝난 연구 실행의 완료 여부·단계 수와 사람이 정한 필요한 단계 수로 기록을 만든다(불필요 단계 비율).
- 시험: `test_acceptance_kits.py` 16개, `test_task_discovery.py` 16개.
- 상태: A02·A04·C03 PARTIAL → IMPLEMENTED, 인수 EXTERNAL_VERIFICATION_PENDING(전문가 기대값·과업 묶음 필요).

## 통합 단위 v6-12: 개발 마무리 상태(전체 검사 직전)

- 특화 에이전트(C04): NOT_STARTED → BLOCKED. 인수가 단일 에이전트와 같은 예산 비교라 모델 실행이 필요한데 외부 모델이 연결돼 있지 않다. 로컬 함수 묶음을 '특화 에이전트'로 표시하지 않는다.
- 63개: 구현 37 · 부분 20 · 막힘 6(C02·C04·F03·F05·F06·F10, 모두 모델 키나 Claude·Codex 실행이 필요) · 시작 안 함 0.
- 부분 20개는 코드는 있고 독립 자료·사람 실험·실제 호스트 측정이 없는 기능이다. 이 저장소 안에서 더 만들 코드보다 소유자·참여자의 측정이 필요하다.
- 진행률: P0 80.4% · P1 83.3% · P2 61.4% · 전체 74.6%(막힘 6개는 0으로 센다).

## 통합 단위 v6-11: 기여 기록 검사(F15)

- `uv run python rag-v6/contribution.py 기록.json`(`rag-v6/contribution.py`): 기능 기여 기록(제목·기능 ID·근거 파일·근거 SHA-256·시험 파일)을 검사한다. 기능 ID는 추적표 63개 중 하나, 파일은 저장소 안의 실제 파일(절대 경로·`..`·역슬래시·저장소 밖 링크 거절), 시험은 `tests/` 아래 `test_` 파일, 근거 해시는 파일 내용과 같아야 한다.
- 통과해도 `PENDING_REVIEW`일 뿐이다(`accepted: false`, `executed: false`). 시험 통과와 채택은 CI와 사람 검토가 정한다.
- 시험: `test_v6_contribution.py` 16개(정상 기록, 잘못된 기록 12종, 키 더하기·빼기, 저장소 밖 링크, 명령줄).
- 상태: F15 PARTIAL → IMPLEMENTED. 인수(독립 과업·안전성)는 외부 기여자가 실제로 쓴 기록이 없어 NOT_MET.
- 진행률: P2 59.1% → 61.4%(+2.3%p), 전체 73.8% → 74.6%(+0.8%p).

## 통합 단위 v6-10: 서버 없는 Studio 명령(F02)

- `rag-studio core [--data-dir D] projects|evaluations|breakdown|ask …`: 서버·화면 없이 같은 프로세스 안에서 앱을 열어 `rag-studio api`와 같은 명령을 실행하고 같은 JSON을 낸다(같은 API 경로를 거치므로 결과 계약이 같다).
- 이미 있는 데이터 폴더만 연다. `app.db`가 없으면 만들지 않고, 마이그레이션이 덜 된 DB는 바꾸지 않고 거절한다(`storage/migrate.py`의 `is_current`). 작업 실행기는 띄우지 않고, 비용 확인·외부 전송 승인은 보내지 않는다.
- `rag-studio api`와 명령 정의를 나눠 쓴다(동작 같음, `test_sdk.py` 통과).
- 시험: `test_core_cli.py` 6개(API와 같은 JSON, 데이터 폴더 지정, 프로젝트 격리, 없는 데이터·마이그레이션 안 된 데이터 거절하고 그대로 둠, 작업 실행기 거절).
- 상태: F02 PARTIAL → IMPLEMENTED. 인수(깨끗한 환경에서 실행)는 다른 컴퓨터에서 확인하지 않아 NOT_MET.
- 진행률: P0 78.3% → 80.4%(+2.1%p), 전체 73.0% → 73.8%(+0.8%p).

## 통합 단위 v6-09: 수준별 설명(E03) · 개념별 진도(E07) · 새 문서 전이(E08) · 숙련도 비교(A06)

- `application/learning_progress.py`. 근거는 복습 문제(작업 도구 `practice`)를 **처음 푼 결과**뿐이다. 고쳐 푼 결과는 숙련으로 세지 않고, 채점 못 한 답(NEEDS_REVIEW)은 따로 센다. 역할이나 목적 대화 답으로 수준을 짐작하지 않는다(`role_used: false`).
- `GET …/learning-progress?self_report=`: 개념(문항 유형)별 진도(받은 문항 중 푼 비율)와 숙련(처음 보는 사후 문항의 처음 정답률)을 따로 낸다. 첫 복습 묶음이 사전, 그 뒤 묶음이 사후다. 새 문서(앞서 푼 문항 근거와 겹치지 않는 문서) 문항과 본 문서 문항의 처음 정답률을 비교한다. 스스로 말한 수준과 본 수준(처음 정답률 0.5·0.8 경계, 10문항 미만은 판단 안 함)을 비교한다.
- `GET /glossary/{term}:explain?level=`, `GET …/glossary/{term}:explain`: 개념 도움말을 처음(뜻·비유)·중간(뜻·바꿀 때)·숙련(뜻·바꿀 때·관련 개념)으로 고른다. 수준이 없으면 지금처럼 모두 보이고, 기존 `/glossary/{term}`은 그대로다.
- 저장·외부 호출 없음. 학습 효과의 독립 근거가 아니다(`independent: false`).
- 시험: `test_learning_progress.py` 8개.
- 상태: E03·E07·E08·A06 NOT_STARTED → IMPLEMENTED. 인수(이해도 +10pp, 사전·사후·전이 문항, 새 문서 +10pp, 실제 과업 비교)는 실제 학습자 자료가 필요해 NOT_MET.
- 진행률: P2 40.9% → 59.1%(+18.2%p), 전체 66.7% → 73.0%(+6.3%p).

## 통합 단위 v6-08: 문맥 줄이기(C05) · 효과 추정(A08)

- C05: `GET …/evaluations/{eid}/context-budget?keep=0.8`(`application/context_budget.py`). 끝난 평가의 상위 k개 후보에서 이미 고른 후보와 절반 넘게 겹치는 후보를 빼고, 전체 글자 수의 `keep` 비율 안에서 순위대로 고른다(첫 후보는 항상 남김, 조각은 자르지 않음). 전체 문맥과 줄인 문맥의 정답 근거 재현율(recall@k)을 같은 방식으로 계산해 하락을 보인다. 비용은 글자 수(`unit: chars`)라 모델 토큰과 다를 수 있다. 답변 품질은 생성기를 다시 돌려야 알 수 있어 `answer_quality: NOT_MEASURED`. 목표(글자 20% 감소·하락 2%p 이내)는 30문항 이상일 때만 판정한다.
- A08: `GET …/evaluations/{eid}/impact?manual_minutes=`(`application/impact.py`). 실측은 문항별 실행 시간(실패·시간 없는 문항 제외)이고, 손으로 할 때의 시간은 사용자가 적은 추정값이다. 아낀 시간은 `ESTIMATED`로만 표시하고, 적지 않으면 `NOT_GIVEN`, 실측이 없으면 `NOT_MEASURED`. 사람이 읽고 확인하는 시간은 들어 있지 않다.
- 둘 다 저장·외부 호출 없음, 다른 프로젝트 평가는 404.
- 시험: `test_context_impact.py` 7개(겹침·예산 규칙, 끝난 평가 보고, 잘못된 keep·끝나지 않은 평가·다른 프로젝트 거절, 실측만, 추정 표시·실패 제외, 실측 없음, 잘못된 수작업 시간).
- 상태: C05·A08 NOT_STARTED → IMPLEMENTED. 인수(토큰 20% 감소·품질 2pp, 실측 시간 비교)는 생성기 재실행과 사람 과업 시간 실측이 필요해 NOT_MET.
- 진행률(#54 병합 뒤 main 기준): P2 31.8% → 40.9%(+9.1%p), 전체 63.5% → 66.7%(+3.2%p).

## 통합 단위 v6-07: Skill 생성기(F07)

- 내보내기 요청에 `skill: {use_when: [...], avoid_when: [...]}`(각 5문장, 160자까지)를 주면 SKILL.md의 '언제 쓰나요'에 그 문장을 더한다(`application/skill_generator.py`). 도구·진입점·권한·네트워크는 언제나 manifest에서 오고, 요청에 그런 항목이 있으면 422 `SKILL_REQUEST_INVALID`로 거절한다.
- 주소, 코드·명령, 마크다운·머리말 구조, 앞선 지시를 무시하라는 글, 네트워크·파일 쓰기·비밀값처럼 패키지가 하지 않는 일을 시키는 글, 보이지 않는 글자는 거절한다. 모델을 부르지 않는다.
- 시험: `test_skill_generator.py` 22개(정상 10 받아들임, 악성 10 거절, 생성 패키지의 권한·진입점이 기본과 같고 계약 검사 통과, 악성 요청은 내보내기를 만들지 않음).
- 상태: F07 NOT_STARTED → IMPLEMENTED. 인수(정상 실행 90%)는 실제 호스트에서 Skill을 실행해 봐야 해서 NOT_MET.
- 진행률: P2 27.3% → 31.8%(+4.5%p), 전체 61.1% → 62.7%(+1.6%p).

## 통합 단위 v6-06: 목적 발견(A01) · PDF 선 표 계산(P2 PDF·표·Excel)

PR #51(반사실 화면·C06·A07)과 겹치지 않게 main `97b3f30`에서 따로 시작했고, #51·#52 병합 뒤 main `28c13d2`를 합쳤다. ZIP에는 A01·표·Excel 코드가 없어(`intake.py`는 txt·md·csv·pdf 글만 읽음) v5 위에 새로 구현했다.

| 항목 | 내용 | 시험 |
|---|---|---|
| A01 활용 목적 찾기 | `application/opportunities.py`, `GET …/opportunities`, 목적 대화 응답의 `discovered`. 읽은 자료에서 표의 숫자 칸 → `numbers`, 학습 목표·문제 → `practice`, 조항·절차·규정 → `ask`, 요구사항·인터뷰 → `plan`, 개정·시행일 → `changes`, 내용이 거의 같은 다른 판(글자까지 같은 사본 제외) → `compare`·`changes`. 제안마다 원문 locator와 그 자리의 글(최대 120자)을 붙이고, 그 글이 정규화 텍스트의 그 범위와 같지 않으면 버린다. 근거 없으면 제안 없음. 답으로 저장하지 않고 목표 질문에서 사람이 고른다. 삭제한 문서·다른 프로젝트는 읽지 않는다. 모델·외부 호출 0 | `test_opportunities.py` 6, `Opportunities.test.tsx` 2 |
| PDF 선 표 → 표 계산 | 표·좌표 보존 읽기(`pdf_layout`)의 표 행을 엑셀 표와 같은 행 글(`시트 1쪽 표1 / 행 2 \| A2 (Region): Seoul \| …`)로 쓰고, 칸마다 literal·verified 근거(주소·필드·좌표)를 남긴다. 병합 칸은 처음 칸 주소. 표 계산을 켠 구성에서 PDF 표의 차이·합계를 칸 주소와 쪽 인용으로 계산한다. 선 없는 표·스캔 쪽은 기존 경로(복원 읽기·OCR) 그대로 | `test_pdf_table_answer.py` 5(업로드→다시 읽기→색인→질문 포함) |

- 읽기 비교 시험 `test_more_right_answers_do_not_excuse_one_more_unsupported_answer`: 선 그린 표만 있는 자료에서는 이제 `pdf.layout`도 `pdf.recovered`처럼 모두 맞혀(합성 5문서, 32/32) '하나뿐인 더 나은 후보'라는 전제가 깨졌다. 기대값은 그대로 두고 자료를 선 없는 표로 바꿨다(그 자료에서는 복원 읽기만 맞힘). 선 표 계산은 새 시험으로 따로 확인한다. 합성 자료라 성능 근거가 아니다.
- 추적표: A01 PARTIAL → IMPLEMENTED(인수 NOT_MET: 전문가 확인 20묶음 recall 85%는 저장소 안에서 잴 수 없다). P2-DOC 범위에 `pdf_layout`·`test_pdf_table_answer.py`를 이었다(63개 밖 범위라 진행률 숫자는 변하지 않는다).
- 진행률(#52 병합 뒤 main 기준): P0 76.1% → 78.3%(+2.2%p), 전체 60.3% → 61.1%(+0.8%p). P1 83.3%, P2 25.0% 변화 없음.
- `rag-v6/results/`는 전체 재실행 junit으로 낸 값이라 이번에는 다시 내지 않았다(바꾼 부분 시험만 돌림, 전체는 CI).

## 남은 일

v6.0 범위의 코드 개발은 끝났다. 남은 것은 인수 측정이고, 분류·필요한 것·재실행 방법은 `V6_PENDING_ACCEPTANCE.md`에 있다. v7.0 개발은 시작하지 않았다(소유자 지시, 2026-12-29).

## 소유자 확인 필요

- Nebius API 키 없음: 외부 모델 연결은 표시하지 않는다(미연결).
- E2E는 이 컴퓨터에서 미실행(브라우저 내려받기 차단). CI 결과로만 확인한다.
