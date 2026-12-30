# v6.0 최종 보고

**결론:** v6.0을 **기능 구현 완료 기준 버전**으로 확정한다. 기능 63개 모두 코드·시험·진입점이 있고, 인수 통과는 20/63(계약·회귀 시험 19 + 독립 실측 1), 연구 통과는 0/14다. 전체 인수나 연구 검증이 끝났다고 하지 않는다.

- 기준 커밋: 이 문서를 넣은 PR(#61)의 main 병합 커밋. 제품 코드는 `05fbf81`(PR #60)과 같고, 이 PR은 추적표 지표 계산·독립 평가 스크립트의 기록 칸·문서만 바꾼다.
- 유료 API 호출 0회, 실제 배포 0회, 외부 데이터 전송 0회. v7.0 개발은 시작하지 않았다.

## 1. 구현률과 인수 통과율 (지표 8개)

`rag-v6/results/trace-summary.json`의 값이다. 진행률 산식과 인수 기준은 바꾸지 않았다.

| 지표 | 값 | 무엇을 셌나 |
|---|---|---|
| 기능 코드 구현률 | **63/63** | 상태 IMPLEMENTED |
| 내부 기능 연결률 | 63/63 | 모듈이 API·CLI·앱 진입점에서 import로 닿음 |
| 로컬 실행 검증률 | 63/63 | 연결한 시험 파일이 이 컴퓨터 junit에서 모두 통과 |
| 외부 연동 준비율 | 9/9 | 외부 모델 키·실제 호스트가 필요한 기능 중 구현된 것. 키·호스트만 있으면 바로 잴 수 있는 것은 8/9(D09는 개발 필요) |
| 자동화 테스트 통과율 | **2,498/2,498**(건너뜀 16) | 백엔드 junit 전체(시험 파일마다 한 번). 건너뜀은 분모에서 뺌 |
| 기능 인수 통과율 | **20/63** | 계약·회귀 시험 19(기준이 '기존 계약·회귀 시험 통과'인 기능) + 독립 실측 1(C05) |
| 독립 연구 통과율 | **0/14** | 실행 기록 없음 11, 외부 필요로 막힘 3 |
| 실제 외부 연동 검증률 | **0/9** | 외부 모델·실제 호스트로 잰 PASS. C05 PASS는 로컬 모델로 재서 세지 않음 |
| 사람 참여 검증률 | **0/15** | 실제 참여자 응답으로 판정한 것 |

- 진행률(구현 1·일부 0.5·미착수·차단 0): P0·P1·P2·전체 100%. 이것은 코드 구현 진행률이고 인수 진행률이 아니다.
- 보고된 '구현 63/63, 인수 20/63(계약 19 + 독립 1)'은 실제 증거와 맞았다: 계약 시험 PASS 19개는 이 컴퓨터의 전체 시험 junit으로 다시 채점했고, C05는 저장된 독립 측정 입력을 다시 채점해 PASS가 나왔다.
- 바로잡은 것 2개(인수 판정은 그대로):
  1. 자동화 테스트 통과율이 기능마다 연결한 시험 수를 더해, 여러 기능이 함께 쓰는 시험 파일(예: `test_human_studies.py`는 11개 기능)을 여러 번 셌다. 이전 보고 '2,419/2,419'는 실제 시험 수가 아니었다 → junit 전체로 계산.
  2. 실제 외부 연동 검증률 1/9의 1은 로컬 qwen2.5:1.5b로 잰 C05였다 → 0/9. 로컬 모델로 잰 측정 입력(C02·C04·C05)을 sha256으로 고정해, 외부 모델로 다시 재면 자동으로 빠지게 했다.

## 2. P0·P1·P2별

| 범위 | 기능 | 코드 구현 | 인수 통과 | 독립 실측 실패 | 측정 대기 | NOT_MET(측정 묶음 없음) |
|---|---|---|---|---|---|---|
| P0 | 23 | 23 (100%) | 11 (47.8%) — 모두 계약 시험 | 0 | 9 | 3 (A01·A07·F02) |
| P1 | 18 | 18 (100%) | 8 (44.4%) — 모두 계약 시험 | 0 | 6 (B03·D01·D05는 TOO_FEW) | 4 (C06·D04·D06·D07) |
| P2 | 22 | 22 (100%) | 1 (4.5%) — C05 독립 실측 | 2 (C02·C04) | 15 | 4 (F08·F09·F13·F15) |
| 전체 | 63 | 63 (100%) | 20 (31.7%) | 2 | 30 | 11 |

## 3. 기능 63개 최종 상태

| ID | 기능 | 범위 | 구현 | 인수 | 근거 종류 / 남은 까닭 |
|---|---|---|---|---|---|
| A01 | AI opportunity discovery | P0 | 구현 | NOT_MET | 측정 묶음 없음 |
| A02 | Task discovery | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| A03 | Knowledge profiler | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| A04 | AI suitability | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| A05 | Purpose recommendation | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| A07 | Risk discovery | P0 | 구현 | NOT_MET | 측정 묶음 없음 |
| B01 | Purpose-to-architecture | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| B02 | Zero-config creation | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| B04 | Automatic evaluation | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| B05 | Model recommendation | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| B06 | Capability validation | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| B07 | Build verification | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| C09 | Work artifact generator | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| E01 | Learning by building | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E02 | Contextual explanation | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E04 | Interactive evidence | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| F01 | License audit | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| F02 | Independent core | P0 | 구현 | NOT_MET | 측정 묶음 없음 |
| F04 | MCP server | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| F11 | Python SDK | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| F12 | CLI and API | P0 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| F14 | Reproducibility package | P0 | 구현 | 측정 대기 | 다른 컴퓨터 |
| F16 | Supply chain security | P0 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| B03 | Adaptive architecture | P1 | 구현 | 측정 대기(TOO_FEW) | 자료 부족 |
| B08 | AI version management | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| C03 | Planning engine | P1 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| C06 | Persistent execution | P1 | 구현 | NOT_MET | 측정 묶음 없음 |
| C07 | Research memory | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| C08 | Human approval | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| C10 | Verified execution | P1 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| D01 | Evidence-causal RAG | P1 | 구현 | 측정 대기(TOO_FEW) | 자료 부족 |
| D02 | Failure Graph | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| D03 | Evidence DNA | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| D04 | Counterfactual experiment | P1 | 구현 | NOT_MET | 측정 묶음 없음 |
| D05 | Architecture evolution | P1 | 구현 | 측정 대기(TOO_FEW) | 자료 부족 |
| D06 | Generalization gate | P1 | 구현 | NOT_MET | 측정 묶음 없음 |
| D07 | Evaluator reliability | P1 | 구현 | NOT_MET | 측정 묶음 없음 |
| D08 | Selective evidence recovery | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| D10 | Research replay | P1 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| D11 | Research memory | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| D12 | Research report | P1 | 구현 | PASS | 계약·회귀 시험(연결 시험 junit 통과) |
| C01 | Intent router | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| C02 | Deep Agents integration | P2 | 구현 | FAIL | 실제 실패 |
| C04 | Specialized subagents | P2 | 구현 | FAIL | 실제 실패 |
| C05 | Context engineering | P2 | 구현 | PASS | 독립 실측(로컬 1.5b, 품질 근거 약함) |
| D09 | Adaptive model routing | P2 | 구현 | 측정 대기 | 외부 모델 키(+개발) |
| F03 | Universal Skills | P2 | 구현 | 측정 대기 | 실제 호스트 |
| F05 | Claude integration | P2 | 구현 | 측정 대기 | 실제 호스트 |
| F06 | Codex integration | P2 | 구현 | 측정 대기 | 실제 호스트 |
| F07 | Skill generator | P2 | 구현 | 측정 대기 | 실제 호스트 |
| F08 | Skill packaging | P2 | 구현 | NOT_MET | 측정 묶음 없음 |
| F09 | Installation manager | P2 | 구현 | NOT_MET | 측정 묶음 없음 |
| F10 | Cross-agent portability | P2 | 구현 | 측정 대기 | 실제 호스트 |
| F13 | Plugin contract | P2 | 구현 | NOT_MET | 측정 묶음 없음 |
| F15 | Contribution system | P2 | 구현 | NOT_MET | 측정 묶음 없음 |
| A06 | Expertise profiling | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| A08 | Impact estimation | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E03 | Adaptive explanation | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E05 | Failure education | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E06 | Trust calibration | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E07 | Concept progress | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E08 | Knowledge transfer | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |
| E09 | Learning assessment | P2 | 구현 | 측정 대기 | 사람 평가·전문가·과업 묶음 대기 |

연구 14개: R01~R03·R05~R09·R12~R14 NOT_RUN(실험 기록 없음), R04·R10·R11 BLOCKED(Nemotron VL 유료 호출, 외부 모델 키, Claude·Codex 실행). 자세한 것은 `V6_PENDING_ACCEPTANCE.md` 6절.

### 이번에 다시 확인한 것

- 63개 기능마다 추적표가 적은 모듈·시험 파일이 모두 있고(없으면 `trace.py`가 실패), 모든 기능이 API·CLI·앱 진입점에 닿는다.
- 기능 모듈에 임시 구현(미구현 예외·자리표시)이 없다. 'mock'이 나오는 곳은 시험용 판독기·계획기를 명시적으로 고를 때뿐이고 '근거 아님'으로 표시된다.
- 화면이 없는 v6 API가 있다(C05 문맥 예산, D06·D07, E03·E07·E08·A06 학습 진도, A02·A04, 에이전트 실행). API·CLI·SDK로 쓸 수 있고, 새 기능 개발 금지라 이번에 화면을 더하지 않았다. 측정에 필요한 화면(인수 검증, 사람 평가, 외부 연결 상태)은 있다.
- 열린 PR 0개. main `05fbf81` CI 통과. `Studio standalone package`의 macOS 작업은 실행기 배정 없이 취소된다(시험 실패 아님, 알려진 문제).

## 4. 독립 평가 결과 (동결)

`V6_BENCHMARK_BASELINE.md`에 자료 revision·모델 digest·환경·파라미터·커밋·문항 수·원본 결과·비용·실패 사례·재실행 명령을 적었다.

| 기능 | 결과 | 판정 |
|---|---|---|
| C05 문맥 줄이기 | 토큰 -30.6%(66,603 → 46,233, 60문항). **품질 근거는 매우 약함:** qwen2.5:1.5b 답의 인용 형식 위반으로 기준 49/60·후보 46/60이 0점, F1이 0보다 큰 문항은 1개 대 3개 | PASS(토큰 절감과 품질 근거를 나눠 봄) |
| C02 에이전트 연동 | 근거 recall 0.419 → 0.000, 0승 33패, 안전 회귀 1. 에이전트 40문항 중 33문항 단계 한도 소진 | FAIL |
| C04 특화 에이전트 | 품질 0 → 0, 토큰 +26.6%. 기준 31·후보 35문항 단계 한도 소진 | FAIL |
| B03·D05 | test 26문항 recall +7.7%p(2승 0패), D05 복원 미확인 | TOO_FEW(자료 부족) |
| D01 | dev 진단 검색 누락 10, 적용할 단일 변수 수정 없음, test 24문항 | TOO_FEW(자료 부족) |
| D09 | 라우팅 확인만(외부 연결 0) | 외부 모델 키 대기 + 개발 필요 |

## 5. 남은 검증과 막는 것

| 분류 | 수 | 막는 것 |
|---|---|---|
| 실제 실패 | 2 | 1.5B 로컬 모델의 단계 한도 소진. 외부 모델 키 또는 GPU의 큰 모델 필요 |
| 자료 부족 | 3 | Allganize PDF 64개 중 18~22개만 자동으로 받아짐(test 24~26문항 < 30) |
| 외부 환경 | 7 | 외부 모델 키(D09, 개발도 필요), Claude Code·Codex(F03·F05·F06·F07·F10), 다른 컴퓨터(F14) |
| 사람 평가 대기 | 20 | 참여자·채점자·전문가 판정·과업 묶음 |
| 측정 묶음 없음 | 11 | 추적표로 통과 판정할 경로가 없음. 묶음 추가는 인수 도구 변경이라 소유자 승인 필요 |

## 6. 바꾼 파일

| 파일 | 내용 |
|---|---|
| `rag-v6/trace.py` | 자동화 테스트 통과율을 junit 전체로, 로컬 모델 측정 입력(sha256)을 실제 외부 연동 검증에서 제외, 기능 행에 `external_exercised` 추가 |
| `tests/backend/unit/test_v6_trace.py` | 위 두 가지 회귀 시험 2개 |
| `scripts/studio_v6_independent_eval.py` | D09 라우팅 확인이 `reasons`·`upgrade.blockers`·`upgrade.model`을 적도록(전에는 없는 키라 null) |
| `rag-v6/results/*` | 추적표를 전체 시험 junit으로 다시 냄(인수 판정 그대로) |
| `rag-v6/V6_FINAL_REPORT.md` 외 3개 | 최종 보고, 남은 인수, 벤치마크 기준값, 인수인계 |
| `rag-v6/STATE.md`, `docs/progress.md` | 최종 상태 절, 오래된 '남은 일' 정리, 진행 기록·소유자 확인 |
| `README.md`, `README.ko.md`, `scripts/readme_claims.json` | v6.0 기준 버전 절(수치는 증거 파일과 대조 등록) |

## 7. 시험·CI

이 컴퓨터(Linux, SQLite, Python 3.12, 2026-12-30):

| 검사 | 결과 |
|---|---|
| 백엔드 전체 `pytest`(main `05fbf81` 코드) | 2,493 통과 · 16 건너뜀 · 오류 3. 오류 3은 `test_deployment.py`가 쓰는 `argon2`가 이 컴퓨터에 없어서였다(CI는 `uv pip install argon2-cffi==25.1.0`으로 따로 설치). 같은 버전을 설치하고 그 파일만 다시 돌려 9 통과 · 3 건너뜀 |
| 바꾼 추적표 시험 `test_v6_trace.py`(이 PR) | 4 통과(새 회귀 시험 2개 포함) |
| 추적표에 넣은 합친 junit | **2,498 통과 · 16 건너뜀 · 0 실패** |
| `ruff check .` · `ruff format --check .` · `pyright` | 통과 · 710 파일 정리됨 · 오류 0 |
| 프론트 `pnpm lint` · `typecheck` · `test` | 통과 · 통과 · 43 파일 178 통과 |
| 비밀 검사 · README 수치 대조 | 통과 · 61개 확인, 실패 0 |
| E2E | 이 컴퓨터에서는 실행하지 않음(CI에서 확인) |

- 기존 기능·안전성 회귀: 위 전체 시험에 v5·v6 안전 시험(유료 호출 차단, 전송 승인, 프로젝트 격리, 비밀 노출, 중단·재개 20시나리오, 플러그인 계약 검사)이 모두 들어 있고 실패 0이다. 평가 기대값과 시험은 지우거나 바꾸지 않았다.
- CI: PR #61에서 돌린다. 모든 필수 작업이 통과해야 병합하고, 결과는 PR 화면에 남는다. 병합 커밋 SHA가 v6.0 기준 커밋이다.

## 8. 유료 API 사용량

0회, $0. 독립 평가는 로컬 Ollama(127.0.0.1)만 썼고 다른 주소 연결 시도 0. 이번 마감 작업은 모델을 부르지 않았다.

## 9. 기준 버전 확정

확정한다: **기능 구현 완료 기준 버전**. 확정하지 않는 것: 전체 인수 완료(20/63), 연구 검증(0/14), 실제 외부 연동(0/9), 사람 참여 평가(0/15).

## 10. 다음 버전 착수 전 주의

- 이 기준 커밋과 `V6_BENCHMARK_BASELINE.md`를 비교 기준으로 쓰고, 사전등록 v1·결과 파일을 덮어쓰지 않는다.
- 인수 기준·진행률 산식·평가 기대값은 소유자 승인 없이 바꾸지 않는다.
- 측정 묶음 없는 11개와 D09의 평가 경로는 개발 항목이다. 인수 도구를 바꾸는 일이라 먼저 소유자와 정한다.
- 외부 모델·호스트 측정은 비용이 들 수 있다. 실행 전 승인과 예산 한도를 받는다.
- 지킬 API·데이터·평가 계약은 `V6_HANDOVER.md` 5절.
