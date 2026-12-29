# RAG Studio 0.0.1 로컬 릴리스 후보

개인용 로컬 RAG 작업대. 이 버전은 Vercel 연결 없이 동작한다. 실제 클라우드 배포, 외부 모델 및 실사용 검증은 미완료다. 정식 릴리스는 STEP15·16 완료 게이트를 확인한 뒤 진행한다.

## Windows 설치 (Node 불필요)
1. uv를 공식 가이드 https://docs.astral.sh/uv/ 에서 설치한다. Python 3.12 환경은 uv로 준비된다. 첫 의존성 설치는 인터넷이 필요하다.
2. 검증된 CI local-release-windows-latest 아티팩트를 새 폴더에 풀고 manifest.json과 wheel을 함께 둔다. CI 성공 및 해시를 확인한다.
3. PowerShell에서 다음을 실행한다.
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```
4. 브라우저 http://127.0.0.1:8765/ 에서 시작한다. 종료는 터미널 Ctrl+C.
5. 다음 실행: `powershell -ExecutionPolicy Bypass -File run.ps1`. 포트 충돌 시 `-Port 8766`.

설치 스크립트는 파일마다 SHA-256을 확인한 뒤 이 폴더 안에만 `.venv`를 만든다. 관리자 권한, 레지스트리, PATH 변경은 없다. 지우려면 폴더를 지운다. 프로젝트 자료는 아래 데이터 폴더에 남는다.

## English (short)
This is a release candidate for one user on one PC, not a published release. Install [uv](https://docs.astral.sh/uv/), put all files of the bundle in one new folder, then run in PowerShell:
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```
The script checks the SHA-256 of every file, creates `.venv` inside this folder only, and opens http://127.0.0.1:8765/ . Node.js and administrator rights are not needed. The first install downloads packages. Later runs: `powershell -ExecutionPolicy Bypass -File run.ps1` (add `-Port 8766` if the port is taken). Your projects are kept in `%LOCALAPPDATA%\RAGStudio`, or in the folder set by `RAG_STUDIO_DATA_DIR`. To uninstall, delete the install folder; your projects stay. Installation on a clean physical PC and usability tests with people have not been done yet.

## 소스에서 설치
저장소 README의 setup.ps1 사용(Node/pnpm 필요). 릴리스 빌드는 frontend pnpm build 후 `uv run python scripts/build_local_release.py --out dist/local-release`. 실행 검증은 `uv run python scripts/release_smoke.py --bundle dist/local-release --report dist/release-smoke.json`. 설치·실측 보고서는 CI 아티팩트이며 Git에 원문/DB/모델을 올리지 않는다.

## 데이터와 이전
설치본 기본 %LOCALAPPDATA%\\RAGStudio, 개발판은 runtime/. 기존 개발 자료를 그대로 사용하려면 먼저 앱 종료 및 백업 후 RAG_STUDIO_DATA_DIR를 기존 폴더 절대 경로로 지정하거나 .rsproj로 새 프로젝트에 가져온다. 자동 복사·삭제하지 않는다. 새 버전을 설치하기 전에 저장소·백업에서 .rsproj를 내보내고 원래 폴더를 보존한다. 설치 폴더의 .venv는 앱 환경이며 개인 데이터가 아니다. 독립 서버 export와 .rsproj는 목적이 다르다.

## 첫 과업
샘플 프로젝트 열기 → 자료의 스냅샷 만들기 → Builder에서 BM25로 구성 → 색인 만들기 → 시험 실행 → 버전 저장·활성화 → 평가셋 샘플 가져오기·근거 검수 → 검색 평가 → 리포트·실험 비교 → 내보내기. 비용은 0원 기본, 외부 전송은 차단 기본. 자료에 답이 없거나 생성 노드가 없으면 답변을 강제하지 않는다.

## 검증과 한계
- CI 보고서에서 두 도메인의 실제 실행·분모·Recall/MRR/nDCG 등 값·시간·실패를 확인한다. 숫자는 자동 측정 전 기입하지 않는다. 동일 탐색 문항 비교이지 최종 test 일반화 성능이 아니다.
- 깨끗한 CI venv와 사용자 물리 Windows는 다르다. 물리 PC 설치, 3–5명 사용성 및 실제 OS 배율, 스크린리더 검수는 미측정.
- Dense/LLM/OCR/실제 유료 API는 별도 설치·비용·승인이 필요하며 실측되지 않은 모델 성능은 주장하지 않는다. 원격 색인·최적화·LLM, 실제 Vercel/Neon/Blob 연결·1주 운영 보류. 사용량 미확인값은 —, 미지원은 N/A.
- 합성 문서 및 NASA 공개 숫자 파생 데이터만 자동 검증. 사내·팀 자료는 사용하지 않는다. [데이터·모델 카드](DATA_MODEL_CARDS.md).

설치 시 manifest의 필수 파일 집합과 해시를 확인하고, uv.lock에서 내보낸 의존성 해시를 강제합니다. manifest는 파일 무결성 검사이며 배포자 인증 자체가 아니므로 신뢰하는 CI 출처를 확인하세요.

## 설치본 브라우저 검수(개발/CI 전용)
릴리스 smoke는 소스 서버가 아닌 설치 wheel 서버에 Chromium을 연결하여 JS/CSS/글꼴과 프로젝트 생성·자료 이동·DB 저장을 검사한다. 검수 환경에는 Node와 Playwright Chromium이 필요하다(실사용 설치에는 불필요). 프론트 폴더에서 `pnpm exec playwright install chromium` (Linux CI는 `--with-deps`) 후 smoke를 실행한다. 측정 결과는 release-smoke.json의 browser 항목에 저장한다.
