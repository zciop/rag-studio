# RAG Studio에 기여하기

들러 주셔서 고마워요. RAG Studio는 아직 작고(`0.0.1`, 혼자 관리하고 AI 도움을 많이 받아 만든 코드), 그만큼 여러 눈이 한 번씩 봐 주는 게 큰 힘이 돼요 — 버그 제보, 번역 고침, 내 PC에서 깨진 것에 대한 테스트 하나까지요.

이 글은 첫 PR을 보내려는 친구에게 해 줄 말을 적어 둔 거예요. 읽다가 헷갈리는 게 있으면 issue에 물어봐 주세요. README를 보고 추측하게 두고 싶지 않아요.

English: [CONTRIBUTING.md](CONTRIBUTING.md)

## 꼭 지키는 것 네 가지

RAG Studio는 "이 변경이 정말 나아졌는가"를 보여 주는 도구예요. 숫자를 믿을 수 있어야 그게 되니까:

1. **측정 없는 숫자는 쓰지 않아요.** 좋아졌다고 말하려면 같은 자료, 같은 질문, 같은 설정으로 전후를 보여 주고 분모를 붙여요.
2. **"안 쟀음"과 "0"을 섞지 않아요.** 미측정은 `—`, 미지원은 N/A, 실패는 0. 이 코드와 보고서에서는 셋이 완전히 다른 값이에요.
3. **유료 호출·외부 전송은 기본으로 막혀 있어요.** 예산 게이트와 매번의 승인 없이 돈을 쓰거나 자료를 밖으로 보내는 경로를 만들지 마세요.
4. **"됐음"은 돌려 봤다는 뜻이에요.** 실행한 명령이나 테스트를 붙여 주세요. 초록 불이 증거고, 자신 있는 문장은 증거가 아니에요.

## 1분 만에 돌려 보기 (API 키 없이)

[uv](https://docs.astral.sh/uv/)가 필요해요(Python 3.12를 알아서 챙겨요). 웹 화면을 보려면 Node.js LTS와 pnpm 9(`npm install -g pnpm@9`)도요.

```bash
git clone https://github.com/zciop/rag-studio.git
cd rag-studio
uv sync --locked          # 처음 받을 때는 몇 분 걸려요

# 가장 빠른 확인: 네트워크·모델 다운로드·API 키 전부 없이 돈다.
# docs/P2_01B_READER_GATE.md에 적힌 Reader Gate 문턱과 산수를 다시 확인한다.
uv run python scripts/reproduce_p2_01b.py --verify

# Studio 자체: BM25 키워드 검색, 샘플 프로젝트, 검색 평가 모두
# 외부 계정이나 키 없이 오프라인으로 돈다.
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..
uv run rag-studio --local
# http://127.0.0.1:8765/ 를 연다
```

알아 두면 좋은 것:

- 번들 샘플 프로젝트는 직접 만든 가상 사내 규정 6개와 질문 20개(영문 샘플 포함)예요. BM25 + Kiwi 한국어 토크나이저로 돌아서 모델을 받지 않아도 돼요.
- 모델 다운로드 없이 dense 검색 쪽을 만져 보려면 `hash` 임베더를 쓰면 돼요. 배선과 테스트용 결정론 임베더라서 품질 숫자에는 쓰면 안 되고, 화면에서도 테스트용이라고 표시돼요.
- Windows: 처음 한 번 `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1`, 다음부터 `scripts\start-local.ps1`.
- 로컬 모드는 클라우드 DB 설정을 무시하고 `127.0.0.1`에만 붙어요.
- 첫 설치 뒤에는 오프라인 경로(BM25, 샘플 프로젝트, 검색 평가)가 인터넷 없이 그대로 돌아요.

## 파일은 여기 있어요

```text
backend/src/rag_studio/runtime/   실행 엔진(rag_runtime) — 내보낸 패키지에 그대로 들어감.
                                  Studio 전용 모듈을 import하면 안 되고, CI 테스트가 강제함
backend/src/rag_studio/domain/    스키마, PipelineSpec, 노드 레지스트리
backend/src/rag_studio/application/, api/, adapters/, storage/
frontend/                         React 화면(한·영)과 Playwright E2E 테스트
docs/                             실측 문서, 명세, ADR, 화면 명세 (주로 한국어)
scripts/                          설치, 스모크 테스트, 벤치마크 스크립트, lint_tokens.py, check_secrets.py
tests/backend/                    백엔드·계약 테스트
design/tokens.css                 색·글자 크기·간격을 적는 유일한 곳
```

## PR을 보내기 전에

- **한 PR에 한 주제.** 수정 + 리팩터 + 번역을 한 PR에 넣으면 리뷰가 세 배 걸리고 되돌리기도 어려워요. 작은 PR이 더 빨리 병합돼요.
- **측정 없는 숫자 금지.** 검색이나 답변 동작을 바꿨다면 전후를 PR에 적어 주세요 — 같은 데이터셋, 같은 스냅샷, 같은 지표 정의, 그리고 분모(`eligible`, `scored`, `failed`). 안 쟀으면 "미측정"이라고 써 주세요.
- **검사는 이대로 돌려요.** CI와 같은 목록이에요:

```bash
# 백엔드
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest

# 프런트
cd frontend
pnpm lint && pnpm typecheck && pnpm test
pnpm e2e            # Playwright 브라우저가 필요하면 먼저: pnpm exec playwright install chromium

# 문서 주변·안전 검사
cd ..
python scripts/lint_tokens.py frontend/src
python scripts/check_secrets.py
```

- **디자인 토큰만.** 색, 글자 크기, 줄 높이, 간격, 모서리는 `design/tokens.css`에서 `var(--…)`로만 가져와요. `#hex`나 `16px`를 직접 쓰면 `lint_tokens.py`가 실패하고 CI도 이걸 돌려요. 푸시 전에 한 번 돌려 주세요.
- **커밋 금지:** API 키, `.env`, `*.db`, 모델 가중치, 재배포 권리가 없는 문서. `scripts/check_secrets.py`가 추적 중인 파일을 전부 검사해요.
- **새 화면 문구는 한국어와 영어 둘 다.** 문구는 `frontend/src/i18n/`에 있어요(화면 문구는 `en.ts`, 서버 메시지는 `server-en.ts`). 한쪽 언어만 넣으면 테스트가 실패해요.
- **새 노드·지표를 추가하면** `docs/glossary.yaml`에도 용어를 넣어 주세요 — 앱에서 사용자에게 이 용어집을 보여 줘요.
- **기능 PR에서 `.github/workflows/`는 건드리지 마세요.** 워크플로 변경이 목적이면 따로 PR을 열면 돼요.
- 커밋 메시지는 한국어든 영어든 괜찮아요. 무엇을 바꿨고 어떻게 확인했는지 적어 주세요.

## Good First Issue 아이디어

작고 혼자 끝낼 수 있으면서 진짜 쓸모 있는 것들이에요. 하나 골라 issue에 댓글 달고, 막히면 물어보세요.

1. **앱 용어집에 Reader Gate와 Evidence DNA 추가.** `docs/glossary.yaml`에 지금 91개 용어가 있는데 새 기능 두 개가 빠져 있어요. 기존 항목 모양(한국어 `term`, `short`, `analogy`, `when_to_change` + `en` 블록)을 그대로 따르고, 이 개념을 처음 보는 사람에게 말하듯 쉽게 풀어 써 주세요.
2. **짧은 문서 하나 영문으로.** README에 적힌 대로 영문 문서는 하나씩 늘려 가고 있어요. 13줄짜리 `docs/EXPERIMENT_ACCEPTANCE.md`가 시작하기 좋아요. 뜻을 바꾸거나 조건을 빼지 말고, 같은 문서에 영문을 붙이거나 `.en.md`를 옆에 두면 돼요.
3. **남아 있는 한국어 한 줄 영문화.** `docs/P1_03_PRODUCT_STANDALONE.md` §2에 내려받는 보고서와 내보낸 패키지 README 일부가 아직 한국어라고 적혀 있어요. 한 곳을 골라 영문을 추가하고, 그걸 지키는 테스트를 넣거나 고쳐 주세요.
4. **내 문서에서 나온 실패 사례 가져오기.** 문서에 답이 분명 있는데 Studio가 보류하거나, 인용이 같은데 `QUOTE VERIFIED`가 될 때, 가장 작은 사례로 `tests/backend/unit/` 아래 회귀 테스트를 만들어 주세요. 기대 동작을 테스트 이름에 적어 주면 좋아요. 처음엔 실패하는 테스트도 대환영 — 같이 고치면 돼요.
5. **내 PC에서 돌려 보고 깨진 걸 issue로.** 윈도우든 macOS든 빈 가상환경에서 샘플 프로젝트를 돌려 보고, 어떤 화면에서 무엇을 눌렀고 무엇을 기대했는데 무엇이 나왔는지 스크린샷과 함께 적어 주세요. 좋은 버그 제보도 진짜 기여예요.

issue가 너무 크거나 애매해 보이면 댓글로 말해 주세요. 저녁 한나절에 끝낼 수 있게 쪼개 드릴게요.

## 리뷰·CI·병합

- CI(`.github/workflows/ci.yml`)는 백엔드 테스트(Windows·Linux), PostgreSQL + pgvector 작업, 프런트 lint/typecheck/테스트(Windows·Ubuntu), axe 접근성 검사가 들어간 Playwright E2E, 토큰·비밀 검사를 돌려요. PR은 초록불이어야 병합돼요.
- 러너 대기열에 있다가 취소되거나 러너 문제로 실패한 것 같으면, 실패한 작업을 다시 돌리면 대개 해결돼요. 그래도 안 되면 알려 주세요.
- 리뷰는 한국어든 영어든 편한 쪽으로 해요. 리뷰 전에 커밋을 합칠 필요는 없어요.
- 기본값 변경, 유료 제공자, 자료를 밖으로 보내는 변경은 관리자가 병합을 결정해요 — 측정 결과를 붙여 주세요.

## 라이선스

RAG Studio는 **MIT 라이선스**예요([LICENSE](LICENSE)). PR을 보내면 그 기여도 같은 라이선스로 공개되는 것에 동의하는 거예요.

모델과 데이터는 따로 봐요: 라이선스가 불분명하거나 비어 있는 모델(예: Hugging Face 카드의 `license` 칸이 빈 경우)은 번들하지 않고 저장소에도 넣지 않아요. 재배포 권리가 없는 데이터셋은 주소와 해시만 남겨요. 둘 다 PR에 넣지 마세요.

## 질문

issue로 물어보세요. 너무 기초적인 질문도 괜찮아요. 도움이 된다면 어느 화면이었는지, 무엇을 해 봤는지, 무엇을 기대했는지 적어 주세요. 보통 그 정도면 도와드릴 수 있어요.
