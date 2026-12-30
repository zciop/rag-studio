# RAG Studio

**믿었던 문서 RAG가 자료에 없는 답을 자신 있게 하고 있진 않나요? 그럴 때 점수가 오히려 좋아 보이기도 해요. 같은 질문으로 전·후를 비교하고, 멈춰야 할 때 멈추는지([`abstention accuracy`](docs/P2_01B_READER_GATE.md))까지 확인하세요.**

RAG Studio는 내 컴퓨터에서 도는 RAG 작업 도구예요. **기권 정확도**(`abstention accuracy`), 곧 자료에 답이 없을 때 얼마나 멈추고 답할 수 있을 때 얼마나 계속 답하는지를 핵심 지표로 다뤄요. 문서를 올려 노드 캔버스에서 파이프라인을 잇고, 답마다 인용한 원문 구간을 대조하고, 고정한 질문 세트에 같은 조건으로 점수를 매기고, Studio 없이 도는 독립 패키지로 내보내요.

- **문제:** 데모에서 좋아 보이는 변경이 답하지 말아야 할 질문에 더 많이 답하게 만들 수 있어요. RAG Studio는 같은 질문으로 양쪽을 재고 분모를 보여 줘요.
- **지금까지의 결과:** 검색은 그대로 두고 작은 로컬 독해 모델(Reader Gate)을 켜니, 답이 없는 영어 함정 질문에 답한 것이 71/100에서 11/100으로 줄고 정답 사실이 든 답은 74.3%에서 87.7%로 늘었어요. 재기 전에 따로 떼어 둔 질문으로 잰 값이에요. 정해 둔 목표에는 아직 못 미쳐요. 가장 나쁜 결과도 이 문서에 적었어요. 기본 설정에서 여러 문서를 함께 봐야 하는 질문은 6.0%만 맞혔고, 답이 없는 단일 문서 질문의 46.5%에 근거 없이 답했어요. [표와 한계](#주장과-증거).
- **바로 열어 보기 (설치·로그인 없음, $0):** [우리 앱이 틀린 칸을 답한 장면 · 1분 리플레이 · Silent Failure Museum · 30초 퀴즈](https://zciop.github.io/rag-studio/) — 정적 페이지 하나([원본 파일](docs/replay/index.html)) · [공개 표 실패 표본](benchmarks/public_tables/README.md) · [Nebius 실호출 사전 등록](docs/en/P2_02_PREREGISTRATION.md)
- **Nebius와 NVIDIA Nemotron의 역할:** Nebius Token Factory의 `nvidia/Nemotron-3.5-Super-VL`은 로컬에서 읽지 못하는 영역(스캔·차트·수식·그림)만 읽고, 더 싼 Nemotron 모델은 게이트를 교차 확인하는 자리예요. 연결, 예산 잠금, 영수증, 화면은 모의 서버로 만들고 시험했어요. **실제 호출은 지금까지 0회**라 이 문서에 Nebius 결과는 없어요. 실제 호출은 2027년 1~2월에 할 계획이에요([계획](docs/P2_02_REAL_CALL_PREP.md), [사전 등록](docs/en/P2_02_PREREGISTRATION.md)).
- **써 보기:** [빠른 시작](#빠른-시작-로컬). 내 컴퓨터에서만 돌고(SQLite와 `127.0.0.1`의 로컬 폴더) 유료 API가 필요 없어요.

![Playground: 인용한 원문이 붙은 답, 영어 화면](docs/screenshots/en/playground.png)

> **상태:** 초기 단계(`0.0.1`), 한 사람용, 로컬 전용이에요. 화면은 한국어와 영어로 쓸 수 있어요. 작업 문서는 대부분 한국어이고, 이 문서의 주장을 뒷받침하는 문서는 [docs/en](docs/en)에 영어판이 있어요. 영어 README: [README.md](README.md).

## 2026년 12월 18일 이후 새로 만든 것 (새것 vs 원래 있던 것)

RAG Studio는 해커톤 전부터 있던 프로젝트예요. 첫 커밋은 2026년 12월 1일이고, `4ae4be6`(12월 16일)까지 692개 커밋으로 로컬 Studio를 만들었어요. 아래는 모두 12월 18일~26일에 더했고(PR #1~#32), `git log --since=2026-12-18`로 확인할 수 있어요.

1. **기권 정확도를 측정:** 근거가 약하면 답을 거부하는 로컬 독해 모델 Reader Gate를 답변 노드 설정으로 넣어 Playground·평가·내보내기가 함께 써요. 영어 함정 질문에 답한 것이 79/100 → 8/100, 새 질문에서는 71/100 → 11/100 (#17, #19, #27).
2. **1,400문항 공개 벤치마크:** 재기 전에 목표를 적어 두고, 점수마다 분모를 붙이고, 못 미친 목표를 첫 장에 공개해요 (#16, #28).
3. **근거와 실패 고치기:** 인용 원문 대조, 칸별 신뢰도, 저장된 결과로 표시하는 수식 칸, 실패 태그 네 가지와 같은 질문으로 한 번에 다시 재는 전·후 비교 (#20, #21, #23, #25).
4. **Nebius Token Factory + `nvidia/Nemotron-3.5-Super-VL` 자리:** 쪽마다 스캔 읽기, 예산 예약, 영수증, 재시도 규칙, 확인 화면까지 모의 서버로 시험했고 **실제 호출은 아직 0회** (#2, #17, #26).
5. **공개 증빙과 포장:** 전체 영어 화면, 반응형 밝은·어두운 테마, 로컬 전용 서버, 파이썬/CLI/HTTP/MCP 내보내기 — 그리고 공개 표 실패 표본, 30초 퀴즈가 있는 Silent Failure Museum, VL 실험 사전 등록 (#3, #5, #6, #8, #15, #24, #32).
6. **어떤 RAG나 PDF에도 쓰는 오프라인 검사 도구:** PR을 막을 수 있는 답변 채점기, PDF 표 안전 검사, 작은 도구 세 개 (#30, #31). 앱의 답변과는 이어지지 않은 별도 명령이에요: [오프라인 도구](#오프라인-도구-소스에서-실행).

**12월 28~29일에 더한 것 (PR #36~#41).** 모두 로컬에서 돌고 외부 호출 0회, $0이에요:

- **표의 숫자**를 행·열·연도·단위와 대조해요. 서로 다른 두 값은 함께 보여 주고, 확인하지 못한 값은 보류해요 (#36).
- PDF에서 **깨진 영역**을 하나씩 찾아요. 표와 여러 단은 로컬에서 되살리고, 스캔·차트·수식·그림은 그림 판독기를 기다려요. 판독기는 **모의(MOCK)** 응답으로만 시험했어요 (#37).
- 내 문서로 하는 **자료 분석, 자동 구성, 자동 문항 초안.** 초안은 검수한 뒤에만 점수에 들어가요 (#38, #41).
- 구성을 적용하는 모든 길에 **승인 관문 하나.** 맞던 답을 잃거나 틀린 답·근거 없는 답이 늘어난 변경은 적용하지 않아요 (#39).
- **목적 대화와 작업 도구 네 가지**(복습 문제, 주장별 근거, 구성 점검, 문제·요구사항 정리). 규칙으로만 만들고 모델을 부르지 않아요 (#39).
- 입력, 진행 중인 작업, 답을 잃지 않는 **모든 화면의 언어 전환** (#40).

## 주장과 증거

**설정 하나만 바꾸고 나머지는 같아요.** 모든 짝은 같은 질문, 같은 검색(BM25 + 다국어 E5), 같은 추출형 답변 설정을 쓰고 Reader Gate만 켜고 꺼요. 2026년 12월 26일에 제품의 질문 API로, GitHub 러너에서 실제 로컬 모델로 쟀어요. 세트마다 언어별로 답이 있는 질문 300개와 자료에 없는 질문 100개, 그리고 답이 있어 보이게 쓴 영어 함정 질문 100개예요(KorQuAD 1.0 dev, SQuAD 2.0 dev).

| Reader Gate 끔 → 켬 | 재기 전에 고정한 새 질문 | 벤치마크 질문 (P2-01) |
|---|---|---|
| 영어: 함정 질문에 답함 | 71/100 → **11/100** | 79/100 → **8/100** |
| 영어: 자료에 없는 질문에 답함 | 8/100 → **3/100** | 10/100 → **5/100** |
| 영어: 답에 정답 사실이 있음 | 74.3% → **87.7%** (263/300) | 74.0% → **89.0%** (267/300) |
| 영어: 답할 수 있는 질문을 거부함 | 17.7% → **11.0%** | 17.3% → **9.0%** |
| 한국어: 자료에 없는 질문에 답함 | 9/100 → **4/100** | 5/100 → **1/100** |
| 한국어: 답에 정답 사실이 있음 | 81.3% → **93.3%** (280/300) | 80.3% → **96.0%** (288/300) |
| 한국어: 답할 수 있는 질문을 거부함 | 10.3% → **5.7%** | 8.3% → **3.0%** |

새 질문, 문턱, 목표는 재기 전에 커밋했어요([benchmarks/reader-gate-new-questions-v1.json](benchmarks/reader-gate-new-questions-v1.json)). 문턱을 고르는 데 쓴 질문은 없어요. 자세한 내용: [docs/P2_01B_READER_GATE.md](docs/P2_01B_READER_GATE.md).

### 12월 26일 품질 보완 (PR #29) — 쟀고, 목표에는 아직 못 미쳐요

| 목표 (먼저 적은 값) | 처음 잰 값 | 새 질문, 전 → 후 | 판정 |
|---|---|---|---|
| 표 질문 정답 ≥ 90% | 27/100 | 25.0% → **43.0%** (86/200) | **FAIL** |
| 영어: 답에 정답 사실이 있음 ≥ 90% | 87.7% | 91.0% → **92.7%** (278/300) | PASS |
| 영어: 근거 없이 답함 ≤ 2% | 7% | 6.0% → **5.5%** (11/200) | **FAIL** |
| 자동 개선 ≥ 7/10 | 6/10 | 6/10 → **7/10** | PASS |

- **맞바꿈, 그대로 말하면:** 근거 없는 답을 2% 목표까지 줄이면 정답 사실이 약 80%로 떨어져요. 무료 로컬 모델로는 두 목표를 함께 채우지 못해요.
- 처음 값 87.7%와 7%는 다른 새 질문으로 잰 값이라, 효과는 같은 새 질문 칸으로 봐야 해요. 표 계산과 영어 근거 확인은 새 설정이고 **기본으로 꺼져 있어요.** **유료 API 호출: $0.** [자세한 내용](docs/P2_01_BENCHMARK.md)

### 12월 28~29일 보완 (v5) — 새 규칙, 공개 질문에서는 나아지지 않았어요

기본 설정, 추출형 답변이고 규칙을 고정한 뒤 한 번만 쟀어요. 로컬에서만 돌렸고 외부 호출은 0회예요.

| 질문 | 정답 | 오답 | 멈춤 | 근거 없이 답함 |
|---|---|---|---|---|
| 문서 하나 (KLUE-MRC, TyDi QA) | 436/800 (54.5%) | 245/800 | 119/800 | **279/600 (46.5%)** |
| 여러 문서 (MuSiQue) | **48/800 (6.0%)** | 484/800 | 268/800 | 21/286 (7.3%) |
| 우리가 지어낸 비슷한 문서, 전 → 후 | 4/240 → 76/240 | 112/240 → 48/240 | 124/240 → 116/240 | 36/196 → 16/196 |

- **공개 질문: 나아지지 않았어요.** 2,486문항의 판정이 전과 후에 모두 같아요. 문서가 서로 비슷하고 질문이 그중 하나를 가리킬 때만 좋아졌고, 그 묶음은 우리가 직접 지었어요.
- **따로 떼어 둔 표 질문 400개, 표 계산 켬:** 정답 171/400 → 169/400, 오답 210/400 → 179/400, 멈춤 19/400 → 52/400. 틀린 숫자가 준 대신 더 많이 멈췄고 맞던 답 2개를 잃었어요.
- **직접 만든 손상 PDF 36개:** 로컬 복구로 정답이 16/68에서 39/68로 늘었어요. 답이 없는 질문에는 여전히 25/36에 답했어요(전에는 30/36). 그림 판독기를 쓴 결과는 모의 응답뿐이라 모델 성능이 아니에요.
- 원자료: [규칙 비교](rag-v5/results/p4-rule-isolation.json) · [표](rag-v5/results/p3-final-holdout.json) · [손상 PDF](rag-v5/results/p3-06-recovery-sealed.json). 기록: [rag-v5/STATE.md](rag-v5/STATE.md)

### 정직한 한계 (표를 인용하기 전에 읽어 주세요)

- **목표.** 재기 전에 적은 목표는 정답 사실이 든 답 90% 이상, 근거 없는 답 2% 이하예요. **새 질문에서는 두 언어 모두 둘을 함께 채우지 못했어요.** 한국어는 첫째를 채우고(93.3%) 둘째를 놓쳤어요(4%). 영어는 둘 다 놓쳤어요(87.7%, 그리고 14/200 = 7%).
- **12월 26일 보완 뒤**(위 표) 영어 게이트도 한국어 게이트의 재순위 모델로 가장 좋은 문단을 확인해요. 표 계산과 영어 근거 확인은 기본으로 꺼져 있고, 2% 목표는 아직 못 채웠어요(5.5%).
- **새 질문이지만 글은 일부 익숙해요.** 새 질문은 전에 쓴 적이 없지만, 공개 자료가 작아서 많은 질문이 앞선 질문과 같은 위키백과 문단에서 나왔어요.
- **기본 키워드 검색(BM25)과 비교하면** 여러 가지가 함께 바뀌므로 게이트의 효과로 볼 수 없어요. 기본 설정은 영어에서 함정 질문 86/100에 답하고 정답 사실은 80.3%, 한국어에서 자료에 없는 질문 17/100에 답하고 정답 사실은 85.3%예요.
- **표에서는 아직 틀린 칸이 나와요.** 작은 확인 실험(인구조사 표 1개, 질문 35개, 그중 답이 있는 것 30개)에서 게이트를 켜니 정답 4개, 틀린 칸 6개(열 4, 행 2)였어요. 18개는 멈췄고 2개에는 표 값이 없었어요. 끄면 정답도 틀린 칸도 0개예요. 2022년 값을 물었는데 앱이 2023년 값으로 답했어요. 12월 26일에 잰 값이고, 그 뒤에 더한 표 규칙은 이 질문들로 다시 재지 않았어요. [질문, 답 원문, 채점기](benchmarks/public_tables/census_columns/README.md)
- **기본으로 꺼져 있어요.** 게이트에는 언어마다 1.7~2.3GB의 모델이 필요하고 설정에서 설치해요. 문단당 시간으로 계산하면 4코어 CPU에서 질문마다 약 1.7초(영어)~2.2초(한국어)가 더 걸려요. 모델 카드 세 개에 라이선스가 적혀 있지 않아 모델은 절대 함께 넣지 않아요.
- **추출형 답변만 쟀어요.** 7B 로컬 모델이 쓴 답은 4코어 CPU에서 대부분 60초 제한을 넘어 끝까지 재지 못했어요.
- **인용.** "원문에서 인용문을 찾음"은 글자가 같다는 뜻이에요. 답이 맞다는 뜻이 아니고, 바꿔 쓴 답은 "글자 그대로의 인용 아님"으로 보여요.

## 다른 도구와 무엇이 다른가? (Ragas / DeepEval / LangSmith)

| 도구 | 주력 역할 | 변경 전/후 A/B 심판 | `abstention` 1급 지표 | 위험 페이지 VL 복구 | 검증 영수증 · MCP 내보내기 |
|---|---|---|---|---|---|
| `Ragas` / `DeepEval` | 점수 측정 라이브러리 | △ 직접 조립 | ✕ | ✕ | ✕ |
| `LangSmith` | 운영 트레이싱·관측 | △ 호스팅 플랫폼 종속 | △ 커스텀 지표 | ✕ | ✕ |
| **RAG Studio** | **개선 검증 심판 워크벤치** | **○ 같은 조건 자동** | **○ 기본 내장** | **△ 모의 서버로만 확인, 실제 호출 0회: 로컬에서 읽지 못하는 영역만** | **△ MCP 내보내기는 내장, 영수증 확인은 별도 스크립트** |

## 한 번 쓰고 마는 RAG 앱과 다른 점

- **분모가 있는 고정 A/B 벤치마크.** 조건(스냅샷, 평가셋 버전, 지표 정의)이 같아야 두 후보를 비교하고, 점수마다 분모(`eligible`, `scored`, `failed`, `unsupported`, `excluded`, `N`)가 붙어요. 지원하지 않는 지표는 0이나 성공이 아니라 N/A예요. [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md)는 공개 데이터셋 7개의 1,400문항을 한국어·영어, 교차 언어, 대화, 표, 차트로 돌리고, 못 미친 목표를 첫 장에 적어요: 핵심 사실 ≥90%, 근거 없는 답 ≤2%, 자동 개선 ≥70%(처음에는 심어 둔 문제 10개 중 6개를 고쳤어요).
- **기권이 핵심 지표예요.** 기권 정확도, 오류와 기권의 구분, "근거 없이 답함"이 따로 된 칸이에요.
- **누구나 열어 보는 기록 재생.** [리플레이](https://zciop.github.io/rag-studio/)는 우리 앱의 틀린 답으로 시작해 같은 질문의 전·후, Silent Failure Museum(로컬 파서가 깨뜨리거나 놓친 표 네 개: 미국 연방 문서 셋, 합성 세트 하나), 30초 퀴즈를 보여 줘요. 정적 HTML 하나이고 설치, 로그인, 네트워크 호출이 없고 $0이에요.
- **공개 표 실패 표본.** [benchmarks/public_tables](benchmarks/public_tables/README.md)에는 미국 연방 공공 도메인 문서 두 개(Census P60-282, Federal Reserve Bulletin 1995년 10월), 확인한 정답 칸 72개, 정답·함정 질문 9개가 있어요. `needs_ocr = 0`이 통과시키는 `684,29 lr` 오독과 합성 20쪽 스캔 표 세트(칸 240개, 질문 40개)도 들어 있어요.
- **그림에서 읽은 값은 사람을 기다려요.** 스프레드시트 답은 원본 행, 칸 주소, 리비전 해시를 돌려줘요. 스캔이나 그림에서 읽은 값은 그 쪽의 글자와 같을 때만 자동으로 확정하고, 나머지는 승인할 때까지 답에 쓰지 않아요. 이 길은 모의 응답으로 만들고 시험했어요. 실제 모델이 스캔 표를 얼마나 잘 읽는지는 계획만 있고 재지 않았어요([docs/P2_02_REAL_CALL_PREP.md](docs/P2_02_REAL_CALL_PREP.md)).
- **한국어와 영어, 표와 스캔 표까지.** 한국어(KorQuAD 1.0, Kiwi 토크나이저)와 영어(SQuAD 2.0)를 같은 규칙으로 재요. 읽기 전용 Decimal 집계는 CSV/XLSX의 병합 머리글, 수식, 통화를 다뤄요. 합성 20쪽 한국어 스캔 표 세트(정답 칸 240개, 질문 40개)는 해시로 고정했고 A/B/C/D 실험은 사전 등록했어요([docs/en/P2_02_PREREGISTRATION.md](docs/en/P2_02_PREREGISTRATION.md)). 계획이며 재지 않았어요.

## 화면 미리보기

| Builder — 파이프라인 캔버스 | 평가 — 모든 분모를 보여 줌 | 실험 — A/B 비교 + Pareto |
|---|---|---|
| ![Builder 캔버스](docs/screenshots/en/builder.png) | ![분모가 있는 평가 결과](docs/screenshots/en/evaluation.png) | ![Pareto 그래프가 있는 실험 비교](docs/screenshots/en/experiment.png) |

실행 중인 앱에서 지어낸 회사 안내서로 찍었어요(2026년 12월 26일, `frontend/e2e/shots/readme.shots.ts`). 그림 속 숫자는 지어낸 질문 50개에서 나온 것이고 벤치마크 결과가 아니에요. `KO | EN` 버튼으로 언어를 바꿔요. 화면 명세는 [docs/SCREENS.md](docs/SCREENS.md)에 있어요.

## 정책 확인 (오프라인)

```bash
uv sync --locked
uv run python scripts/reproduce_p2_01b.py --verify   # 읽기 쉬운 출력
uv run python scripts/reproduce_p2_01b.py --json     # JSON만
```

규칙과 산수를 확인할 뿐 **벤치마크를 다시 재는 것이 아니에요.** 네트워크, 모델, 유료 호출을 쓰지 않으므로 출력의 0은 측정값이 아니라 상수예요. 작은 합성 한국어·영어 사례로 결정적인 Reader Gate 정책을 돌리고(문턱에서 답함, 바로 아래에서 멈춤, 근거가 없으면 닫음, 여러 조각의 근거에서는 구간 문장을 무시), 점수 경계(`score ≥ threshold`면 열고 근거가 비면 닫음)를 확인하고, `docs/P2_01B_READER_GATE.md`에 적힌 숫자(분수와 백분율 계산, 문턱, 모델 ID, `license: None`, 7B BLOCKED, 유료 호출 0)를 다시 확인해요. 하나라도 틀리면 0이 아닌 코드로 끝나요.

실제 모델로 다시 재려면 `Studio Reader Gate benchmark` 워크플로(제품에서 Reader Gate 켬·끔)나 `Studio unified free benchmark`(나머지 전부)를 실행하세요.

## 오프라인 도구 (소스에서 실행)

내 파일로 바로 돌려 볼 수 있어요. 모델도, 네트워크도, 유료 호출도 쓰지 않아요. **Studio의 자료 수집이나 답변에는 아직 이어져 있지 않아요.** PyPI에는 올리지 않았으니 저장소를 받아 `uv sync --locked`를 한 뒤 실행하세요. 출력 글은 한국어이고 JSON 필드 이름은 영어예요.

| 도구 | 무엇을 확인하나 | 저장소에 있는 파일로 해 보기 |
|---|---|---|
| 표 안전 검사 | 표를 잘못 읽기 쉬운 쪽, 맞지 않는 합계와 증감률, 쪽 사이에서 잘린 표 | `uv run rag-studio table-check benchmarks/scan-tables-v1.pdf` |
| 외부 RAG 채점기 | 어떤 RAG든 답 JSONL의 정확도, 기권 정확도, 근거 없이 답한 비율 | `uv run python scripts/judge_external.py --answers examples/pr-gate/answers.baseline.jsonl --gold examples/pr-gate/gold.jsonl` |
| 기권 맞바꿈 곡선 | 문턱을 옮길 때 답변율과 근거 없는 답의 변화 | `uv run python scripts/abstention_tax_curve.py --items examples/abstention-tax/synthetic_scores.jsonl` |
| 표 파서 비교 | 한 PDF에서 pypdf와 pdfplumber 비교. Docling과 VL 줄은 자리만 있고 실행하지 않아요 | `uv run python scripts/table_parser_benchmark.py benchmarks/scan-tables-v1.pdf` |
| 셀 영수증 확인 | 셀 글자와 쪽이 원본 PDF와 아직 맞는지 해시로 확인. 이 영수증을 만드는 기능은 앱에 아직 없어요 | `uv run python scripts/verify_receipt.py --receipt receipt.json --pdf doc.pdf` |

- **PR 게이트:** 채점기에 `--baseline`과 `--policy`를 주면 기권 정확도가 떨어질 때 종료 코드 1을 내고 코멘트 초안을 써요. 복사해 쓸 워크플로는 [docs/workflows/rag-studio-gate.yml](docs/workflows/rag-studio-gate.yml)에 있고, 이 저장소에서는 켜 두지 않았어요.
- **숫자 잠금**(`number_copy_lock.py`)은 시험만 있는 라이브러리 코드예요. 명령도 없고 앱이 부르지도 않아요.

## 할 수 있는 일

- **만들기:** 색인과 질의 단계를 위한 노드 26종이 있는 캔버스. 캔버스, 엔진, 내보낸 패키지가 파이프라인 정의 하나를 함께 써요.
- **목적에서 시작하기:** 질문 여덟 개까지 답하면 앱이 자료를 분석하고, 초안 문항으로 후보 구성을 비교해 하나를 저장해요. 이미 있는 구성은 승인 없이 바꾸지 않아요.
- **자료 넣기:** PDF, DOCX, Markdown, CSV, JSON, XLSX, 이미지. 스프레드시트 답은 시트와 칸 주소를 남기고, 수식은 다시 계산하거나 저장된 결과라고 표시해요.
- **평가하기:** 원문에 근거를 표시한 질문 세트, 분모가 있는 검색·답변 지표, 문항별 보고서.
- **개선하기:** 고정한 조건에서 95% 구간을 붙인 A/B 실험, 원인별로 묶은 실패 문항, 예산 안의 자동 탐색. 활성 구성이 있으면 승인 없이는 변경을 적용하지 않아요.
- **내보내기:** Studio 없이 파이썬, 명령줄, HTTP, MCP로 도는 패키지. 원문, 키, 모델은 기본으로 넣지 않아요.
- **안전하게:** 로컬 전용(`127.0.0.1`), 다른 호스트와 출처는 거부, 예산을 정하고 확인하기 전에는 유료·외부 호출 차단.

전체 목록과 구조: [docs/en/FEATURES.md](docs/en/FEATURES.md).

## 빠른 시작 (로컬)

### 준비물

- [uv](https://docs.astral.sh/uv/) — Python 3.12와 백엔드 의존성을 설치하고 관리해요
- [Node.js](https://nodejs.org/) LTS와 pnpm 9(`npm install -g pnpm@9`) — 소스에서 화면을 빌드할 때 필요해요

릴리스 wheel에는 빌드한 화면이 들어 있어 받는 PC에 Node.js가 필요 없어요. 아직 후보이고 정식 배포한 릴리스가 아니에요([docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md)). 아래 명령은 소스에서 실행해요.

### Windows (PowerShell)

저장소 루트에서 처음 한 번:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

다음부터(다시 설치하거나 빌드하지 않음):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
```

<http://127.0.0.1:8765/>을 열고, 끝낼 때는 터미널에서 `Ctrl+C`를 누르세요. 포트가 쓰이고 있으면 `-Port 8766`, 브라우저를 열지 않으려면 `-NoBrowser`를 붙여요. 개발 모드(Vite 개발 서버 + 백엔드): `powershell -ExecutionPolicy Bypass -File scripts\dev.ps1`.

### macOS / Linux

```bash
uv sync --locked
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..
uv run rag-studio --local
```

`rag-studio` 명령은 데이터베이스 마이그레이션을 적용하고, `http://127.0.0.1:8765/`에서 화면과 API를 열고, 브라우저를 띄워요(`--no-browser`와 `--port`를 쓸 수 있어요).

### 데이터와 선택 항목

- `--local`은 클라우드 데이터베이스 환경 변수를 무시하고 SQLite와 `runtime/` 폴더를 써요(`RAG_STUDIO_DATA_DIR`로 바꿀 수 있어요). 기존 문서, 데이터베이스, 모델을 자동으로 지우거나 복사하지 않아요.
- 첫 설치에는 패키지를 받을 인터넷이 필요해요. 그 뒤에는 BM25, 샘플 프로젝트, 검색 평가에 외부 계정이 필요 없어요. Dense 임베딩과 LLM 답변에는 해당 모델이나 제공자 설정이, OCR에는 `uv sync --extra ocr`이 필요해요.
- 설정을 바꿀 때만 `.env.example`을 `.env`로 복사하세요. 로컬 모드에는 필수 값이 없어요.
- 처음 따라 하기: 샘플 프로젝트 열기 → 스냅샷 만들기 → Builder에서 BM25 구성 만들기 → 색인 만들기 → Playground에서 묻고 인용 확인 → 평가셋을 만들거나 가져와 근거 검수 → 평가 실행 → 후보 비교 → 내보내기.

### 선택: Vercel 배포 (소유자 전용, 아직 배포하지 않음)

호스팅한 데모는 없고 Vercel에 올릴 계획도 없어요. 그 모드는 설계상 모델 호출을 막아 Nebius를 보여 줄 수 없어요. 데모는 위의 로컬 설치예요. [deploy/vercel/README.md](deploy/vercel/README.md)를 보세요. 로컬 데이터는 자동으로 동기화하지 않고 `.rsproj` 파일을 직접 가져와요. 이 길은 준비만 했고 배포, 실제 Postgres/Blob 연결, 300초보다 긴 원격 작업은 아직 확인하지 않았어요.

## 개발과 검사

```bash
uv sync --locked

# 백엔드
uv run ruff check .
uv run pyright
uv run pytest

# 프론트엔드
cd frontend
pnpm install --frozen-lockfile
pnpm lint && pnpm typecheck && pnpm test
pnpm e2e

# 비밀 검사, README 숫자와 증거 파일 대조
cd ..
uv run python scripts/check_secrets.py
uv run python scripts/studio_readme_check.py
```

CI(`.github/workflows/ci.yml`)는 Windows와 Linux의 SQLite, Ubuntu의 PostgreSQL + pgvector에서 백엔드 시험을 돌리고, 프론트엔드 검사, axe 접근성 검사가 있는 Playwright E2E, 토큰·비밀 검사, 실제 로컬 E5 임베딩 모델과 Ollama 연기 시험을 돌려요. 그 밖의 점검 워크플로는 개별 품질 실험을 다루고 관련 파일이 바뀔 때만 돌아요. 개발 규칙은 [CLAUDE.md](CLAUDE.md)에 있어요.

## 문서

문서는 대부분 한국어예요. 영어 README는 [README.md](README.md)예요.

- [docs/en/FEATURES.md](docs/en/FEATURES.md) — 전체 기능과 구조(영어)
- [docs/P2_01B_READER_GATE.md](docs/P2_01B_READER_GATE.md) — Reader Gate 측정, 문턱, 한계(주장과 증거의 표) · [영어](docs/en/P2_01B_READER_GATE.md)
- [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md) — 통합 무료 벤치마크와 못 미친 목표 · [영어](docs/en/P2_01_BENCHMARK.md)
- [docs/P2_02_REAL_CALL_PREP.md](docs/P2_02_REAL_CALL_PREP.md) — Nebius 실제 호출 계획, 예산 관문, 스캔 표 점검표(지금까지 0회) · [영어](docs/en/P2_02_REAL_CALL_PREP.md)
- [docs/en/P2_02_PREREGISTRATION.md](docs/en/P2_02_PREREGISTRATION.md) — 1~2월 VL 실험 사전 등록: 가설, 목표 T1–T8, 네 조건, $3–5 상한, `TARGET MISSED` 규칙(영어)
- [리플레이](https://zciop.github.io/rag-studio/) — 첫 장면, 1분 리플레이, Silent Failure Museum, 30초 퀴즈(정적 HTML, $0, 네트워크 없음) · [원본 파일](docs/replay/index.html)
- [benchmarks/public_tables/census_columns](benchmarks/public_tables/census_columns/README.md) — Census 표 A-1에 물은 질문 35개: 답 원문, 설정, 채점기
- [benchmarks/public_tables](benchmarks/public_tables/README.md) — 공개 표 실패 벤치마크 v1(EN-1 Census, EN-2 Federal Reserve Bulletin), 정답 칸과 함정 질문 · [영어](benchmarks/public_tables/README.en.md)
- [docs/PLAN.md](docs/PLAN.md) — 제품과 기술 명세(v3.1)
- [docs/SCREENS.md](docs/SCREENS.md) — 화면 명세
- [docs/TASKS.md](docs/TASKS.md) · [docs/progress.md](docs/progress.md) — 단계별 할 일과 개발 기록
- [docs/ADR/](docs/ADR) — 설계 결정 기록
- [docs/glossary.yaml](docs/glossary.yaml) — 제품 용어집(앱에서도 보여요)
- [docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md) — 로컬 릴리스 후보 안내와 한계(짧은 영어 절 있음)
- [docs/RELEASE_GATE.md](docs/RELEASE_GATE.md) — 출시 점검표, 실행 방법, 아직 남은 것
- [docs/PRODUCT_UPGRADE.md](docs/PRODUCT_UPGRADE.md) — 제품 목표와 준비 관문
- [deploy/vercel/README.md](deploy/vercel/README.md) — 선택 사항인 Vercel 배포 안내
- [CLAUDE.md](CLAUDE.md) — 개발 규칙과 검사 명령

## 상태와 한계

- 초기 단계의 한 사람용 도구예요(`0.0.1`). 여러 사용자, 팀, 결제는 범위 밖이에요.
- 지금 지원하는 실행 방식은 로컬 모드뿐이에요. Vercel 길은 준비만 했고 배포하거나 확인하지 않았어요.
- 검색과 추론 기능 몇 가지는 실험이고 앱에도 그렇게 표시해요.
- Dense 임베딩, 재순위 모델, OCR, LLM 답변은 선택 모델이나 제공자에 달려 있어, 결과는 무엇을 설치했는지에 따라 달라요.
- 앱은 한국어와 영어로 쓸 수 있어요. 문서는 한국어가 먼저이고 영어 문서를 조금씩 더하고 있어요.
- 내보낸 패키지는 RAG Studio 없이 파이썬, 명령줄, HTTP, MCP로 돌고 안내서는 두 언어로 들어 있어요. 명령이 출력하는 글은 한국어예요. [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md)를 보세요.
- 벤치마크 결과는 분모와 한계를 붙여 공개해요. Nebius는 아직 부른 적이 없어요. 위의 정직한 한계를 보세요.
- 아직 해 보지 않은 것: 실제 사용자의 문서, 유료 모델이 쓴 답, 깨끗한 실제 PC, 사람과 하는 사용성 시험.
- 원격·유료 API 호출은 기본으로 막혀 있고 예산과 확인 관문을 지나야 해요.

## v6.0 기준 버전 (2026-12-30)

v6.0은 **기능 구현 완료 기준 버전**이에요. 전체 인수나 연구 검증이 끝났다는 뜻은 아니에요.

- 기능 코드 구현 63/63, 인수 통과 20/63(계약·회귀 시험 19개, 독립 실측 1개). 독립 실측 실패 2개(에이전트 연동 C02, 특화 에이전트 C04), 연구 통과 0/14.
- 무료 독립 평가(유료 API 0회, 작은 로컬 모델 qwen2.5:1.5b): 문맥 줄이기(C05)는 토큰을 30.6% 줄여 기준을 넘었어요. 다만 그 모델의 답 대부분이 인용 형식을 지키지 않아 0점이었기 때문에, 답변 품질이 유지된다는 근거로는 약해요. 구성 자동 추천·원인 찾기·구성 진화(B03·D01·D05)는 받은 자료가 적어 판정하지 못했어요.
- 남은 인수 43개는 실제 실패, 자료 부족, 외부 모델·호스트 대기, 사람 평가 대기, 측정 묶음 없음으로 나눠 적었어요.
- [최종 보고](rag-v6/V6_FINAL_REPORT.md) · [남은 인수 검증](rag-v6/V6_PENDING_ACCEPTANCE.md) · [벤치마크 기준값](rag-v6/V6_BENCHMARK_BASELINE.md) · [인수인계(설치·평가·내보내기·지킬 계약)](rag-v6/V6_HANDOVER.md)

## 라이선스

MIT License © 2026 zciop. [LICENSE](LICENSE)를 보세요.

## 지금의 v1.0, 3/12 이후의 v2.0

| | v1.0 — 제출물 (2027-03-11까지) | v2.0 — 3/12 이후 예정 |
|---|---|---|
| 핵심 | Reader Gate 보류(측정함) + 위험한 쪽만 VL 복구와 A/B 벤치마크(예정, 호출 0회) | 풀 Failure Graph + Memory + Twin |
| 쓰는 방법 | 로컬 Studio, 노드 캔버스, A/B 벤치마크, 독립 패키지 내보내기(파이썬 · CLI · HTTP · MCP) | Core / UI / CLI / SDK / Server / Bench / Plugins 모듈 분리 · `pip install rag-studio` · `Studio().build()` |
| 커뮤니티 | 노드 레지스트리, 템플릿, 한 PR에 한 주제 — [CONTRIBUTING.ko.md](CONTRIBUTING.ko.md) | RAG Studio Hub — 파이프라인·벤치마크·플러그인·연구·템플릿 공유 |
| 사업 | 무료, 로컬 우선, MIT | 오픈코어 — 관리형 클라우드·조직 기능은 추후 유료 |

v2.0 칸은 아직 아무것도 만들어지지 않았어요. 범위와 이유를 다 적은 문서: [ROADMAP.ko.md](ROADMAP.ko.md) · [English](ROADMAP.md)
