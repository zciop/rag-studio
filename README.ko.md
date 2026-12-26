# RAG Studio

**믿었던 사내·공공 문서 RAG가 없는 숫자를 자신 있게 답하고 있진 않나요? 같은 질문으로 전·후를 증명합니다 — 답하지 않아야 할 때 멈추는 능력(`abstention accuracy`)까지.**

`abstention accuracy`(기권 정확도)는 자료에 답이 없을 때 RAG가 멈추는 비율, 그리고 답할 수 있는데도 멈추지 않는 비율을 함께 보는 지표예요. RAG Studio는 내 컴퓨터에서 RAG 파이프라인을 짓고 평가하고 최적화하고 내보내는 도구예요. 문서를 올려 노드 캔버스에서 파이프라인을 잇고, 답마다 인용한 원문 구간을 대조하고, 고정한 질문 세트에 같은 조건으로 점수를 매기고, Studio 없이 도는 독립 패키지로 내보내요.

- **바로 열어 보기 (설치·로그인 없음, $0):** [우리 앱이 틀린 칸을 답한 장면 · 1분 리플레이 · Silent Failure Museum · 30초 퀴즈](https://zciop.github.io/rag-studio/) — 정적 페이지 하나([원본 파일](docs/replay/index.html)) · [공개 표 실패 표본](benchmarks/public_tables/README.md) · [Nebius 실호출 사전 등록](docs/en/P2_02_PREREGISTRATION.md)
- **Nebius·NVIDIA Nemotron:** Nebius Token Factory의 `nvidia/Nemotron-3.5-Super-VL`은 글자 층이 없는 스캔 쪽만 읽는 데 쓸 계획이에요. 연결과 비용 잠금은 모의 서버로 확인했고, **실제 호출은 아직 0회**예요. 측정 결과와 한계는 [영문 README](README.md#claim--evidence)와 [Reader Gate 문서](docs/P2_01B_READER_GATE.md)에 있어요.

## 2026년 12월 18일 이후 새로 만든 것 (새것 vs 원래 있던 것)

RAG Studio는 해커톤 전부터 있던 프로젝트예요. 첫 커밋은 2026년 12월 1일이고, 12월 16일 `4ae4be6`까지 692개 커밋으로 로컬 Studio를 만들었어요. 아래 여섯 가지는 12월 18일~26일에 얹었고(PR #1~#32), `git log --since=2026-12-18`로 확인할 수 있어요.

1. **기권 정확도를 측정:** 근거가 약하면 답을 거부하는 Reader Gate를 답변 노드 설정으로 넣어 Playground·평가·내보내기가 함께 써요. 영어 함정 질문에 답한 비율 79/100 → 8/100, 새 문항은 71/100 → 11/100 (#17, #19, #27).
2. **1,400문항 공개 벤치마크:** 재기 전에 목표를 적어 두고, 점수마다 분모를 붙이고, 미달한 목표를 첫 장에 공개해요 (#16, #28).
3. **근거와 실패 고치기:** 인용 원문 대조, 셀별 신뢰도, 수식 셀의 저장 결과 표시, 실패 4태그와 같은 문항 원클릭 전/후 재실행 (#20, #21, #23, #25).
4. **Nebius Token Factory + `nvidia/Nemotron-3.5-Super-VL` 자리:** 스캔 쪽 읽기, 예산 예약·영수증·재시도·확인 화면까지 모의 서버로 시험했고 **실호출은 아직 0회** (#2, #17, #26).
5. **공개 증빙과 포장:** 전체 영문 UI, 반응형 라이트/다크, 로컬호스트 전용 서버, 파이썬/CLI/HTTP/MCP 내보내기 — 그리고 공개 표 실패 표본, 30초 퀴즈가 있는 Silent Failure Museum, VL 실험 사전 등록 (#3, #5, #6, #8, #15, #24, #32).
6. **오프라인 검사 도구:** 어떤 RAG의 답이든 채점하고 PR을 막을 수 있는 채점기, PDF 표 안전 검사, 작은 도구 세 개 (#30, #31). 앱의 답변과는 이어지지 않은 별도 명령이에요: [오프라인 도구](#오프라인-도구-소스에서-실행).

## 12월 26일 품질 보완 실측 (PR #29) — 목표는 여전히 미달

| 목표 (먼저 적은 값) | 처음 잰 값 | 새 문항: 고치기 전 → 후 | 판정 |
|---|---|---|---|
| 표 질문 정답 ≥ 90% | 27/100 | 25.0% → **43.0%** (86/200) | **FAIL** |
| 영어 핵심 사실 ≥ 90% | 87.7% | 91.0% → **92.7%** (278/300) | PASS |
| 영어 근거 없는 답 ≤ 2% | 7% | 6.0% → **5.5%** (11/200) | **FAIL** |
| 자동 개선 ≥ 7/10 | 6/10 | 6/10 → **7/10** | PASS |

- **맞바꿈, 그대로 말하면:** 문턱을 2% 목표까지 내리면 핵심 사실이 약 80%로 떨어져요. 지금 쓰는 무료 로컬 모델로는 두 목표를 함께 채우지 못해요.
- 처음 값 87.7%·7%는 다른 새 문항으로 잰 값이라 효과는 ‘새 문항’ 칸으로 봐야 해요. 표 계산과 영어 답 확인은 **기본으로 꺼져 있고**, **유료 API 호출은 $0**이에요. [자세한 내용](docs/en/P2_01_BENCHMARK.md)

- **표에서는 아직 틀린 칸이 나와요.** 표 1개에 질문 35개를 물은 확인 실험이에요. 답이 있는 30개에서 게이트를 켜면 정답 4개, 틀린 칸 6개(열 4, 행 2), 멈춤 18개, 표 값이 없는 글 2개였어요. 끄면 정답도 틀린 칸도 0개예요. 2022년 값을 물었는데 2023년 값으로 답한 경우가 있고, 앱은 아직 이걸 잡아내지 못해요. [질문, 답 원문, 채점기](benchmarks/public_tables/census_columns/README.md)

## 다른 도구와 무엇이 다른가? (Ragas / DeepEval / LangSmith)

| 도구 | 주력 역할 | 변경 전/후 A/B 심판 | `abstention` 1급 지표 | 위험 페이지 VL 복구 | 검증 영수증 · MCP 내보내기 |
|---|---|---|---|---|---|
| `Ragas` / `DeepEval` | 점수 측정 라이브러리 | △ 직접 조립 | ✕ | ✕ | ✕ |
| `LangSmith` | 운영 트레이싱·관측 | △ 호스팅 플랫폼 종속 | △ 커스텀 지표 | ✕ | ✕ |
| **RAG Studio** | **개선 검증 심판 워크벤치** | **○ 같은 조건 자동** | **○ 기본 내장** | **△ 모의 서버로만 확인, 실호출 0회: 글자 층이 없는 쪽만** | **△ MCP 내보내기는 내장, 영수증 확인은 별도 스크립트** |

## 오프라인 도구 (소스에서 실행)

내 파일로 바로 돌려 볼 수 있어요. 모델도, 네트워크도, 유료 호출도 쓰지 않아요. **Studio의 자료 수집이나 답변에는 아직 이어져 있지 않아요.** PyPI에는 올리지 않았으니 저장소를 받아 `uv sync --locked`를 한 뒤 실행하세요.

| 도구 | 무엇을 확인하나 | 저장소에 있는 파일로 해 보기 |
|---|---|---|
| 표 안전 검사 | 표를 잘못 읽기 쉬운 쪽, 맞지 않는 합계와 증감률, 쪽 사이에서 잘린 표 | `uv run rag-studio table-check benchmarks/scan-tables-v1.pdf` |
| 외부 RAG 채점기 | 어떤 RAG든 답 JSONL의 정확도, 기권 정확도, 근거 없이 답한 비율 | `uv run python scripts/judge_external.py --answers examples/pr-gate/answers.baseline.jsonl --gold examples/pr-gate/gold.jsonl` |
| 기권 맞바꿈 곡선 | 문턱을 옮길 때 답변율과 근거 없는 답의 변화 | `uv run python scripts/abstention_tax_curve.py --items examples/abstention-tax/synthetic_scores.jsonl` |
| 표 파서 비교 | 한 PDF에서 pypdf와 pdfplumber 비교. Docling과 VL 줄은 자리만 있고 실행하지 않아요 | `uv run python scripts/table_parser_benchmark.py benchmarks/scan-tables-v1.pdf` |
| 셀 영수증 확인 | 셀 글자와 쪽이 원본 PDF와 아직 맞는지 해시로 확인. 이 영수증을 만드는 기능은 앱에 아직 없어요 | `uv run python scripts/verify_receipt.py --receipt receipt.json --pdf doc.pdf` |

- **PR 게이트:** 채점기에 `--baseline`과 `--policy`를 주면 기권 정확도가 떨어질 때 종료 코드 1을 내고 코멘트 초안을 써요. 복사해 쓸 워크플로는 [docs/workflows/rag-studio-gate.yml](docs/workflows/rag-studio-gate.yml)에 있고, 이 저장소에서는 켜 두지 않았어요.
- **숫자 잠금**(`number_copy_lock.py`)은 시험만 있는 라이브러리 코드예요. 명령도 없고 앱이 부르지도 않아요.

## Windows 로컬 실행

릴리스 후보 패키지(검증 후 배포)는 UI가 포함된 wheel로 설치하며, 사용자 PC에 Node.js가 필요하지 않습니다. 현재 소스에서 실행하는 방법은 아래와 같습니다. [설치·이전·복구 가이드](docs/LOCAL_RELEASE.md)

필수: uv, Node.js LTS, pnpm 9. Python 3.12는 uv가 관리합니다. 설치 방법: https://docs.astral.sh/uv/ 및 https://nodejs.org/ ; pnpm은 `npm install -g pnpm@9`.

저장소 루트에서 처음 한 번:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

이후 재실행(설치·빌드 반복 없음):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
```

브라우저: http://127.0.0.1:8765/ . 종료: 서버 터미널에서 Ctrl+C. 포트 충돌 시 `-Port 8766` 추가. 브라우저 자동 열기 생략: `-NoBrowser`.

- 로컬 전용 실행은 SQLite와 저장소 `runtime/`을 기본 사용합니다. 별도 `RAG_STUDIO_DATA_DIR`를 지정하면 해당 폴더를 사용합니다. 기존 원문·DB·모델은 삭제하지 않습니다. 클라우드 DATABASE_URL은 무시합니다.
- 첫 실행의 패키지 설치에는 인터넷이 필요할 수 있습니다. 설치 뒤 BM25·합성 샘플·검색 평가는 외부 계정 없이 가능합니다. 실제 Dense/LLM은 별도 모델 설치/제공자 설정이 필요합니다.
- 개발 모드(Vite + 백엔드): `powershell -ExecutionPolicy Bypass -File scripts\dev.ps1`.
- 업데이트 후 의존성 또는 프론트가 변경되었으면 setup.ps1을 다시 실행하세요.

## Linux/macOS 또는 직접 실행

```bash
uv sync --locked
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..
uv run rag-studio --local
```

## 선택: 원격 배포

[배포 설정·제약·검증](deploy/vercel/README.md). 로컬 데이터는 자동으로 클라우드에 동기화하지 않으며 .rsproj를 직접 선택해 가져옵니다. 실제 클라우드 계정 연결은 별도입니다.

## 설계 및 진행

- [PLAN](docs/PLAN.md) · [TASKS](docs/TASKS.md) · [화면 명세](docs/SCREENS.md) · [진행 현황](docs/progress.md)

## 지금의 v1.0, 3/12 이후의 v2.0

| | v1.0 — 제출물 (2027-03-11까지) | v2.0 — 3/12 이후 예정 |
|---|---|---|
| 핵심 | Reader Gate 보류(측정함) + 위험한 쪽만 VL 복구와 A/B 벤치마크(예정, 호출 0회) | 풀 Failure Graph + Memory + Twin |
| 쓰는 방법 | 로컬 Studio, 노드 캔버스, A/B 벤치마크, 독립 패키지 내보내기(파이썬 · CLI · HTTP · MCP) | Core / UI / CLI / SDK / Server / Bench / Plugins 모듈 분리 · `pip install rag-studio` · `Studio().build()` |
| 커뮤니티 | 노드 레지스트리, 템플릿, 한 PR에 한 주제 — [CONTRIBUTING.ko.md](CONTRIBUTING.ko.md) | RAG Studio Hub — 파이프라인·벤치마크·플러그인·연구·템플릿 공유 |
| 사업 | 무료, 로컬 우선, MIT | 오픈코어 — 관리형 클라우드·조직 기능은 추후 유료 |

v2.0 칸은 아직 아무것도 만들어지지 않았어요. 범위와 이유를 다 적은 문서: [ROADMAP.ko.md](ROADMAP.ko.md) · [English](ROADMAP.md)
