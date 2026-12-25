# RAG Studio

**RAG를 바꿨을 때 정말 나아졌는지 재고, 자료에 답이 없으면 모른다고 답하게 만드는 도구예요.** 구축, 평가, 최적화, 내보내기를 내 컴퓨터에서 해요.

Nebius Token Factory의 `nvidia/Nemotron-3.5-Super-VL`은 글자가 없는 스캔 쪽만 읽는 데 쓸 계획이에요. 연결과 비용 잠금은 모의 서버로 확인했고, **실제 호출은 아직 0회**예요. 측정 결과와 한계는 [영문 README](README.md#claim--evidence)와 [Reader Gate 문서](docs/P2_01B_READER_GATE.md)에 있어요.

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
