# PyPI `rag-studio` 릴리스 준비 가이드

> 기준: `zciop/rag-studio` `main` `c3ef4b6c2cd3ea5310e441eecea8869c26b28030` (2026-12-25 UTC).
> 상태: **배포 준비 문서 + 워크플로 초안**. 실제 PyPI 업로드 0회, API 토큰 없음, Trusted Publisher·GitHub environment 미설정(소유자 작업).
> 이번 작업은 Draft PR로만 올린다(`main` 직접 push·병합 없음, 유료 외부 호출 0).
> **2026-12-26 반영:** §6의 메타데이터(readme, license, urls, 영어 설명, `hatchling>=1.27`)를 `pyproject.toml`에 넣었다. 배포 액션을 v1.13.0의 커밋 SHA로 고정했고, 릴리스 태그와 패키지 버전이 다르면 빌드가 멈춘다. `[reader]` extra는 만들지 않았다(필요한 `onnxruntime`과 `tokenizers`가 이미 기본 의존성). 아래 본문은 2026-12-25의 기록이다.
> 짝 문서: [P2_01B_READER_GATE.md](P2_01B_READER_GATE.md)(독해 게이트 실측), [workflows/publish-pypi.yml](workflows/publish-pypi.yml)(배포 워크플로 원본).

## 0. 요약

| 항목 | 현재 상태 (2026-12-25) |
|---|---|
| PyPI 이름 `rag-studio` | **비어 있음** — `https://pypi.org/pypi/rag-studio/json` 응답 `404` (조회만 함, 등록 안 함) |
| 배포 인증 | **Trusted Publisher(OIDC)만** — API 토큰·비밀번호 저장 없음. 값은 §2 |
| 배포 워크플로 원본 | `docs/workflows/publish-pypi.yml` (이 PR에 포함). 저장소에서 실제로 도는 위치는 `.github/workflows/publish-pypi.yml` — 이 환경 토큰으로는 push가 거부되어 **웹 에디터 복붙이 필요**(§4) |
| `uv build` Dry-run | **성공**하지만 화면 자산(`web_dist`)이 없는 623 KB wheel이 나온다 → 워크플로가 `frontend`를 빌드해 `web_dist`를 넣고 빌드한다(§5) |
| `pyproject.toml` | **수정 안 함**. 빠진 메타데이터(`readme`·`license`·`authors`·`urls`·`classifiers`·`reader` extra)는 §6에 제안 diff로 남긴다 |
| `rag-studio[reader]` | 이 PR의 `runtime/reader_onnx.py`가 선택 설치 안내를 낸다. 모델 3종은 HF 카드 **`license: None`** 이라 **번들하지 않고 내려받지도 않는다**(§7) |

## 1. 현재 패키징 상태 (`pyproject.toml`, `c3ef4b6`)

| 항목 | 값 |
|---|---|
| name / version | `rag-studio` / `0.0.1` (정적) |
| description | `개인용 RAG 개발 도구 — 구축·평가·최적화·내보내기` |
| requires-python | `>=3.12,<3.13` |
| build backend | `hatchling.build` · `requires = ["hatchling"]`(**버전 미고정** → 2026-12-25 빌드에서 `hatchling==1.33.0`이 해석됨) |
| wheel 패키지 | `backend/src/rag_studio` + `force-include`: `docs/glossary.yaml` → `rag_studio/glossary.yaml` |
| console script | `rag-studio = rag_studio.cli:main` |
| 기본 의존성 | 21개 — `pydantic`, `fastapi`, `uvicorn`, `sqlalchemy`, `alembic`, `psycopg[binary]`, `python-multipart`, `pypdf`, `openpyxl==3.1.5`, `kiwipiepy`, `numpy`, **`onnxruntime>=1.20`**, `optuna==4.8.0`, `pytrec-eval-terrier==0.5.11`, **`tokenizers>=0.20`**, **`huggingface-hub>=0.30`**, `httpx`, `snowballstemmer`, `pdfplumber`, `duckdb` |
| optional extra | `ocr = ["docling>=2.50"]` 하나뿐 (`reader` 없음 → §6 제안) |

참고: `onnxruntime`·`tokenizers`·`huggingface-hub`는 이미 기본 의존성이다. 그래서 `runtime/reader_onnx.py`의 안내 문구는 `pip install "rag-studio[reader]"`를 말하지만, **`[reader]` extra가 아직 pyproject에 없어서** 지금 이 명령은 알 수 없는 extra 경고를 낼 수 있다 — §6 제안을 반영해야 완전해진다.

## 2. Trusted Publisher(OIDC) 설정값

PyPI는 GitHub Actions의 OIDC 단명 토큰으로 배포를 인증한다. 저장소 시크릿·PyPI API 토큰을 만들지 않는다.

| PyPI Pending Publisher 필드 | 값 |
|---|---|
| PyPI Project Name | `rag-studio` |
| Owner (GitHub 사용자/조직) | `zciop` |
| Repository name | `rag-studio` |
| Workflow name | `publish-pypi.yml` (`.github/workflows/` 아래 파일명만, 경로 없이) |
| Environment name | `pypi` |

등록 순서(소유자 1회):

1. PyPI 로그인 → **Your account → Publishing → Add a new pending publisher** (`https://pypi.org/manage/account/publishing/`)에서 위 5개 값을 넣는다. 첫 업로드가 성공하면 이 프로젝트의 Trusted Publisher로 자동 승격된다.
2. GitHub `https://github.com/zciop/rag-studio/settings/environments/new`에서 environment 이름 **`pypi`** 생성(선택: Required reviewers로 배포 승인 게이트, Deployments branches를 `main`으로 제한). 워크플로의 `publish` job이 `environment: name: pypi`를 선언하므로 OIDC 토큰의 `environment` 클레임이 `pypi`로 나온다.
3. 확인: 워크플로 `publish` job의 `permissions: id-token: write`가 있어야 한다(이미 포함). API 토큰 시크릿은 필요 없다.

## 3. 배포 워크플로 (`docs/workflows/publish-pypi.yml`)

- 트리거
  - `release: published` → 빌드 후 **PyPI 배포**
  - `workflow_dispatch` → `publish`를 체크하지 않으면 **빌드·검증만**(기본값 `false`), 체크하면 배포
- `build` job (`ubuntu-latest`, `contents: read`)
  1. `pnpm` 9 · Node 24로 `frontend/`에서 `pnpm install --frozen-lockfile && pnpm build`
  2. `cp -r frontend/dist backend/src/rag_studio/web_dist` — **화면 자산을 wheel에 넣는 단계**(CI `frontend` job·`scripts/build_local_release.py`와 같은 방식)
  3. `uv build` → sdist + wheel
  4. `python3 scripts/check_secrets.py` + 배포물 검증 스크립트:
     - wheel에 `rag_studio/web_dist/index.html`, `rag_studio/web_dist/assets/*`, `rag_studio/glossary.yaml`이 있어야 함
     - wheel에 `.db`·`.onnx`·`.env`·`.rsproj`·`.safetensors`·`.bin`이 없어야 함
     - sdist에 `backend/src/rag_studio/web_dist/index.html`이 있어야 함
  5. `pypi-dist` 아티팩트 업로드
- `publish` job (`needs: build`, `environment: pypi`, `permissions: id-token: write`만)
  - `pypa/gh-action-pypi-publish@release/v1`로 `dist/*` 업로드(Trusted Publisher OIDC). 비밀값 입력 없음.
- `concurrency: publish-pypi-${{ github.ref }}`, `cancel-in-progress: false` — 배포 중 중복 실행 방지.

YAML 파싱 검증: `yaml.safe_load` 성공, `jobs = [build, publish]`, `publish.permissions = {'id-token': 'write'}`, `publish.environment.name = 'pypi'`.

## 4. 저장소 반영 상태와 웹 에디터 복붙 안내

### 4.1 `docs/workflows/publish-pypi.yml`

이 PR에 포함했다. GitHub Actions는 `.github/workflows/` 아래 파일만 실행하므로 이 파일 자체는 실행되지 않는다(원본·복사용).

### 4.2 `.github/workflows/publish-pypi.yml` push 결과

**거부됨(우회 필요).** 2026-12-25 이 브랜치에 `.github/workflows/publish-pypi.yml`(내용은 `docs/workflows/publish-pypi.yml`과 동일)을 커밋해 `git push` 하자 GitHub가 아래처럼 거절했다:

```text
! [remote rejected] feat/reader-onnx-adapter-and-pypi-prep -> feat/reader-onnx-adapter-and-pypi-prep
(refusing to allow a GitHub App to create or update workflow `.github/workflows/publish-pypi.yml` without `workflows` permission)
```

작업 환경의 GitHub 자격증명(GitHub App)에 `workflows` 쓰기 권한이 없어서다. 거부된 커밋은 로컬에서 되돌렸고(`git reset --hard HEAD~1`) 원격 브랜치에는 워크플로 파일이 없다. 우회 경로는 아래 §4.3(웹 에디터 복붙) 또는 `workflows` 권한이 있는 소유자 계정의 직접 커밋뿐이다.

### 4.3 `@zciop` 웹 에디터 복붙 안내 (GitHub 계정 소유자)

`.github/workflows/publish-pypi.yml`이 아직 저장소에 없다면:

1. `https://github.com/zciop/rag-studio` → **Add file → Create new file**
2. 파일 이름 칸에 `.github/workflows/publish-pypi.yml` 입력(슬래시 입력 시 폴더가 자동 생성됨)
3. 이 PR의 `docs/workflows/publish-pypi.yml` 내용 전체를 붙여 넣는다
4. **Commit changes…** → 브랜치 `chore/publish-pypi-workflow`(또는 `main`에 직접 커밋) → **Propose changes → Create pull request**
5. PR의 CI에서 YAML이 문제없는지 확인 후 병합한다. 병합 전에는 배포가 실행되지 않는다(트리거가 `release: published`·수동 `workflow_dispatch`뿐)

## 5. `uv build` Dry-run 검증 결과

명령(로컬, `uv 0.13.12`, Python `3.12.16`, `uv sync --locked` 후):

```bash
uv build --out-dir /workspace/work/rsbuild-check
```

결과(2026-12-25):

| 산출물 | 크기 | 내용 |
|---|---:|---|
| `rag_studio-0.0.1-py3-none-any.whl` | 623,792 bytes | 215개 항목 = `rag_studio/` 패키지 209 + `rag_studio/glossary.yaml` 1 + `rag_studio-0.0.1.dist-info/` 5 (`METADATA`, `WHEEL`, `entry_points.txt`, `licenses/LICENSE`, `RECORD`) |
| `rag_studio-0.0.1.tar.gz` | 14,537,956 bytes | 820개 파일. 최상위: `.github` 46, `backend` 209, `benchmarks` 2, `deploy` 10, `design` 42, `docs` 200, `frontend` 138, `scripts` 68, `tests` 95, `README*`, `pyproject.toml`, `uv.lock`, `CLAUDE.md`, `LICENSE`, `.env.example` 등 (PyPI sdist 한도 100 MB 이내) |

wheel `METADATA`(Metadata-Version 2.5)에 실제로 들어간 것:

- `Name: rag-studio`, `Version: 0.0.1`, `Summary: …`, `Requires-Python: <3.13,>=3.12`, `License-File: LICENSE`
- `Requires-Dist` 21개(기본 의존성 그대로) + `Provides-Extra: ocr`, `Requires-Dist: docling>=2.50; extra == 'ocr'`
- `entry_points.txt`: `[console_scripts] rag-studio = rag_studio.cli:main`
- 패키지 안에 `storage/migrations/versions/*`(0001~), `samples/questions.json`, `samples/docs*`, `capabilities.json`, `export_template/` 포함 → 마이그레이션·샘플·glossary 누락 없음

발견한 빠진 것·금지 파일:

1. **화면 자산 없음**: wheel에 `rag_studio/web_dist/`가 없다. `app.py`는 `web_dist/index.html`이 없으면 `Path(__file__).parents[3] / "frontend" / "dist"`로 떨어지는데, site-packages 설치에는 그 경로도 없다 → `pip install rag-studio && rag-studio`는 **API만 뜨고 화면은 안 뜬다**. `scripts/build_local_release.py`가 스테이징에서 `web_dist`를 넣는 것과 같은 처리가 PyPI 빌드에도 필요하다.
   - 확인 실험: `backend/src/rag_studio/web_dist/index.html`·`assets/a.js` 가짜 파일을 추적 밖(untracked)으로 두고 `uv build` → **wheel·sdist 모두에 `web_dist`가 포함됨**(hatchling은 VCS 추적 여부와 무관하게 패키지 폴더 파일을 담는다). 실험 뒤 파일 삭제. 워크플로는 이 방식을 `pnpm build` 결과로 수행한다.
2. **금지 파일 없음**: wheel에 `.db`·`.onnx`·`.env`·`.safetensors`·`.bin` 없음 ✓
3. **메타데이터 빠짐**: `readme`(long description 없음)·`license` 식(`License-File`만 있고 License 텍스트 없음)·`authors`·`keywords`·`classifiers`·`[project.urls]` 없음 → §6 제안
4. **`[reader]` extra 없음** → §6 제안
5. `sdist`가 저장소 전체(테스트·문서 스크린샷·`.github/workflows`·`frontend` 소스까지)를 담는다(14.5 MB). 동작 문제는 없지만 원하면 `[tool.hatch.build.targets.sdist] exclude`로 줄일 수 있다(제안만).
6. `[build-system] requires = ["hatchling"]`가 버전 미고정 → 빌드마다 hatchling 버전이 달라질 수 있다(2026-12-25 `1.33.0`). `hatchling>=1.27` 정도로 고정 제안(PEP 639 `license = "MIT"` 지원 버전).

## 6. `pyproject.toml` 보완 제안 (이 PR에서는 수정하지 않음)

PR #18(`README.md`·`scripts/`)과 진행 중인 `feat/v6-1-fullstack-slice`와의 충돌을 피하려고 수정하지 않았다. 별도 커밋/PR로 반영을 제안한다.

```toml
[project]
name = "rag-studio"
version = "0.0.1"            # 첫 배포도 가능하지만 PyPI는 같은 버전 재업로드 불가 — 릴리스마다 올리는 정책 필요
description = "개인용 RAG 개발 도구 — 구축·평가·최적화·내보내기"
readme = "README.md"          # PyPI long description (README.md는 영문)
license = "MIT"               # PEP 639. hatchling>=1.27 필요(LICENSE 파일은 자동 포함됨)
authors = [{ name = "zciop" }]
keywords = ["rag", "retrieval", "evaluation", "onnx", "korean", "fastapi"]
classifiers = [
    "Development Status :: 3 - Alpha",
    "License :: OSI Approved :: MIT License",
    "Programming Language :: Python :: 3.12",
    "Operating System :: OS Independent",
]
requires-python = ">=3.12,<3.13"

[project.optional-dependencies]
ocr = ["docling>=2.50"]
# 독해 게이트 ONNX 어댑터(runtime/reader_onnx.py). 모델 가중치는 라이선스 미표기(license: None)라 번들하지 않는다.
reader = ["onnxruntime>=1.20", "tokenizers>=0.20", "transformers>=4.46"]

[project.urls]
Homepage = "https://github.com/zciop/rag-studio"
Repository = "https://github.com/zciop/rag-studio"
Issues = "https://github.com/zciop/rag-studio/issues"

[build-system]
requires = ["hatchling>=1.27"]
build-backend = "hatchling.build"
```

메모:

- 현재 기본 의존성에 `onnxruntime`·`tokenizers`가 이미 들어 있어서, 위 `reader` extra를 넣어도 **지금은 새로 받는 것이 `transformers`뿐**이다. 기본 설치를 가볍게 하려면 `onnxruntime`·`tokenizers`를 base에서 빼고 extra로 옮기는 방법도 있지만, 기존 ONNX 계열 코드·테스트(`real-e5` 잡 등)가 영향받으므로 별도 PR에서 `uv.lock` 재생성과 함께 검토해야 한다.
- `runtime/reader_onnx.py`가 실제로 import하는 선택 패키지는 `onnxruntime`과 `tokenizers`다. `transformers`는 안내 문구·extra에만 예약되어 있고 아직 로더가 없다(현재 세 ONNX 모델은 probe에서 `tokenizers.Tokenizer.from_file("tokenizer.json")`로 충분했다).
- `license = "MIT"`를 쓰면 classifiers의 License 분류는 PyPI가 거부(중복 금지)하므로 둘 중 하나만 쓰는 것이 최신 규칙이다 — PyPI 업로드 시 경고/오류에 따라 classifier를 빼도 된다.

## 7. 선택 설치 `rag-studio[reader]`와 모델 라이선스

### 7.1 어댑터 (`backend/src/rag_studio/runtime/reader_onnx.py`)

| 구성 | 내용 |
|---|---|
| 모델 명세 | `READER_MODELS` 3개 — `ko_gate`(cross), `ko_span`(qa), `en`(qa). repo·revision(40자 SHA)·파일명 고정 |
| 정책 연결 | `model_specs(language)`이 `reader_gate.POLICIES`와 repo·점수 종류·문장 모델 유무를 대조(어긋나면 `ValueError`), `policy_for(language)`로 문턱값 사용 |
| 러너 | `CrossEncoderRunner`(logit) · `QaRunner`(margin·span·p_ans). 세션·토크나이저 **주입 가능** |
| 판정 연결 | `read(question, evidence, policy, gate_runner, sentence_runner)` → `reader_gate.decide`·`gated_extractive`·`sentence_for_span` 사용. `PolicyReader.answer()`가 같은 일을 함 |
| 로컬 로더 | `load_onnx_session(path)` · `load_tokenizer(path)` — 파일이 없으면 `FileNotFoundError`. **네트워크·다운로드 0**(`huggingface_hub` import 없음) |
| 빌더 | `build_runner(spec, model_path, tokenizer_path=None, score_kind=…)` · `build_policy_reader(language, gate_model=…, sentence_model=…)` — ko는 문장 선택 모델 필수, en은 받지 않음 |
| 점수 디코드 | QA: `start[i]+end[j]`(i≤j, j−i<40, 두 번째 시퀀스 토큰만), null=`start[0]+end[0]`, `p_null=softmax(start)[0]×softmax(end)[0]` — `exp/reader-probe`(`a16d0c3`)와 같은 규칙 |
| 선택 의존성 안내 | `onnxruntime`/`tokenizers`가 없으면 `ImportError`: `pip install "rag-studio[reader]"` + "Hugging Face 모델 카드 license: None, 기본 번들 없음" 문구 포함 |
| 예외 안전 | 게이트 추론 실패(세션 오류·비유한 점수·모양/길이 불일치·토큰화 실패) → **보류**(`open=False`, `reader_error=예외 이름`). 문장 선택 추론만 실패 → span 문장 없이 추출형 답(`reader_span_error`). 설정 오류(점수 종류 불일치, 잘못된 문장 러너)만 `ValueError`로 올림 |

### 7.2 모델 3종 — Hugging Face API로 2026-12-25 재확인

| 키 | HF 저장소 | revision (full SHA) | 파일 | 크기 | 역할 | 라이선스 필드 |
|---|---|---|---|---|---:|---|---|
| `ko_gate` | `onnx-community/bge-reranker-v2-m3-ONNX` | `6f5ff65298512715a1e669753bc754d2bc8f367b` | `onnx/model_quantized.onnx` (q8) | 571 MB (570,727,094 B) | ko 게이트 cross logit ≥ 1.026, en 1등 근거 확인 | **None** |
| `ko_span` | `onnx-community/mdeberta-v3-base-squad2-ONNX` | `2ff2ab03627f6f3e83c3570d8c937caee33b47b5` | `onnx/model.onnx` (fp32) | 1.15 GB | ko 문장 선택 span | **None** |
| `en` | `holisticon/deberta-v3-large-squad2-onnx` | `d778f8e97285e7f2c3715dd865fb4157576d90b1` | `model.onnx` (fp32) | 1.74 GB | en 게이트·문장 선택 margin ≥ 6.33 | **None** |

- 세 저장소 모두 HF 모델 카드 `cardData.license`가 `None`(미표기)이다. 원 모델은 `BAAI/bge-reranker-v2-m3` Apache-2.0, `microsoft/mdeberta-v3-base`·`microsoft/deberta-v3-large` MIT지만(2026-12-26 조회), 두 DeBERTa 변환본은 어느 학습본에서 바꿨는지 적지 않았다 → **제품 번들·PyPI 패키지·SBOM에 넣지 않는다**. 사용자가 라이선스를 직접 확인하고 선택 설치한다.
- 또한 `bge-reranker-v2-m3-ONNX`의 비양자화 `onnx/model.onnx`(657 KB)는 외부 데이터 `onnx/model.onnx_data`(2.27 GB)가 함께 필요하다. q8 파일은 단일 파일(570,727,094 B)이다.
- 토크나이저는 각 저장소 루트의 `tokenizer.json`이다(onnex 폴더 아래가 아니라 저장소 루트 → `build_runner`의 `_find_tokenizer`가 모델 옆·위 폴더에서 찾는다).

### 7.3 사용자가 직접 내려받는 예 (문서용, 이 작업에서는 실행하지 않음)

```bash
pip install "rag-studio[reader]"
```

```python
from pathlib import Path
from huggingface_hub import hf_hub_download
from rag_studio.runtime import reader_onnx

root = Path("models/reader")


def fetch(repo: str, revision: str, file: str) -> Path:
    folder = root / repo.replace("/", "__")
    hf_hub_download(repo_id=repo, filename=file, revision=revision, local_dir=folder)
    hf_hub_download(repo_id=repo, filename="tokenizer.json", revision=revision, local_dir=folder)
    return folder / file


ko = reader_onnx.build_policy_reader(
    "ko",
    gate_model=fetch(
        "onnx-community/bge-reranker-v2-m3-ONNX",
        "6f5ff65298512715a1e669753bc754d2bc8f367b",
        "onnx/model_quantized.onnx",
    ),
    sentence_model=fetch(
        "onnx-community/mdeberta-v3-base-squad2-ONNX", "2ff2ab03627f6f3e83c3570d8c937caee33b47b5", "onnx/model.onnx"
    ),
)
result, decision = ko.answer("연차 휴가는 1년에 며칠인가요?", evidence)  # evidence: list[generate.EvidenceItem]
```

(라이선스 확인 전에는 내려받지 않는다. 이 스니펫은 API 모양 설명용이며 이 PR에서 실행·검증하지 않았다.)

### 7.4 어댑터 단위 테스트 (`tests/backend/unit/test_reader_onnx.py`, 25개)

- 목업 세션·가짜 토크나이저 주입, 소켓 차단 fixture(autouse), `huggingface_hub` import 차단 → **모델 다운로드 0·네트워크 0**
- 명세↔정책 대조, QA 디코드(최고 span·null·p_null·대각선 제한·질문 토큰 무시·오류 출력 5종), cross 로짓 검증, feed 구성(`token_type_ids` 유무), 점수 종류 3종(margin·span·p_ans), 빈 offset span 제거
- 정책 경계: ko `1.026` 열림/`1.025` 닫힘(닫히면 문장 모델 호출 0), en `6.33` 열림/`6.32` 닫힘(추출형은 답할 수 있어도 보류)
- 예외 안전: 게이트 세션 오류→보류, NaN 점수→보류, 러너 예외→보류, 문장 선택 실패→추출형 답, 빈 근거→러너 호출 0, 설정 불일치→`ValueError`
- 선택 의존성: `onnxruntime`/`tokenizers` 없음→안내 문구 포함 `ImportError`, 로컬 로더가 파일 없음→`FileNotFoundError`(다운로드 안 함), 선택 패키지 없이 모듈 import 가능(subprocess), 실제 `tokenizers`로 `only_second` 절단 확인(`importorskip`)

## 8. 릴리스 체크리스트 (소유자 순서)

1. §6 `pyproject.toml` 보완 + 버전 결정(첫 배포는 `0.0.1`도 가능, 이후 릴리스마다 올림 — PyPI는 같은 버전 재업로드 불가, 삭제 대신 yank만 가능)
2. PyPI Pending Publisher 등록 + GitHub environment `pypi` 생성(§2)
3. `.github/workflows/publish-pypi.yml` 반영(§4)
4. 로컬 검증: `uv build` → §5의 배포물 검증(화면 자산 포함 여부)
5. GitHub Release `vX.Y.Z` 게시 → `publish-pypi` 워크플로 자동 실행(`publish` job은 `pypi` environment 승인 대기 가능)
6. 배포 후 확인(미실행): `python -m venv /tmp/rs && pip install rag-studio` → `rag-studio --no-browser --port 8766` → 화면·API 확인

## 9. 검증 기록 (2026-12-25, 이 작업 환경)

| 명령 | 결과 |
|---|---|
| `uv sync --locked` | 성공 (Python 3.12.16, uv 0.13.12) |
| `uv run --no-sync ruff check .` | `All checks passed!` (460 files) |
| `uv run --no-sync ruff format --check .` | `460 files already formatted` |
| `uv run --no-sync pyright` (전체) | **이 환경 메모리 한도로 JavaScript heap OOM** — 코드 오류 아님(PR #18 보고와 같은 환경 제약). CI 결과로 확인 필요 |
| `uv run --no-sync pyright backend/src/rag_studio/runtime/reader_onnx.py tests/backend/unit/test_reader_onnx.py` | `0 errors, 0 warnings, 0 informations` |
| `uv run --no-sync pytest tests/backend/unit/test_reader_onnx.py tests/backend/unit/test_reader_gate.py tests/backend/unit/test_runtime_boundary.py tests/backend/unit/test_repo_checks.py` | `47 passed` (신규 25 + 게이트 11 + 경계 2 + 저장소 검사 9) |
| `uv run --no-sync python scripts/check_secrets.py` | `비밀 검사 통과` |
| `uv build` (×3, 산출물 검사 포함) | 성공 — §5 |
| `yaml.safe_load(docs/workflows/publish-pypi.yml)` | 성공 — `jobs=[build, publish]`, `publish.permissions={'id-token': 'write'}`, `publish.environment.name='pypi'` |
| `curl -s -o /dev/null -w "%{http_code}" https://pypi.org/pypi/rag-studio/json` | `404` (이름 비어 있음) |
| Hugging Face API `GET /api/models/<repo>` ×3 | revision SHA 3개·`cardData.license=None` 확인 (§7.2) |
| `.github/workflows/publish-pypi.yml` push 시도 | **거부** — `without workflows permission`(GitHub App 토큰). `docs/workflows/`로 대체(§4.2) |

## 10. 미검증·남은 한계 (정직 표기)

- **실제 PyPI 업로드 0회 · 워크플로 실행 0회**: Trusted Publisher·environment `pypi` 미설정, `.github/workflows/publish-pypi.yml`은 토큰 권한 때문에 저장소에 아직 없다(웹 에디터 복붙 필요, §4). 워크플로의 `pnpm build`·`pypa/gh-action-pypi-publish` 단계도 처음 실행될 때 검증된다.
- **실제 ONNX 모델 추론 미검증**: 모델 파일을 내려받지 않았고(0 downloads) 목업 세션 테스트만 통과했다. 실모델 점수·지연은 `docs/P2_01B_READER_GATE.md`의 probe 실측(오프라인 재채점)에 의존한다.
- **질의 경로(`application/query.py`) 미연결**: 이 PR은 어댑터 모듈과 테스트만 넣었다(진행 중 `feat/v6-1-fullstack-slice`와 파일 분리). 연결·기본 비활성 토글은 후속 작업.
- **프론트 빌드 로컬 미실행**: 워크플로가 `ci.yml` frontend job과 같은 명령(`pnpm install --frozen-lockfile && pnpm build`)을 쓴다.
- **전체 pyright/pytest 로컬 OOM**: 이 환경 한도로 전체 실행을 못 했고, 신규 파일 대상 pyright와 관련 테스트만 로컬 통과 → CI 결과로 전체 확인해야 한다.
- **모델 라이선스 `None`**: 원 모델 라이선스 미확인 — 재배포·번들 전에 확인 필요.
- **sdist에 저장소 전체 포함(14.5 MB)**: 기능 문제는 없으나 정리 여부는 결정 필요.
