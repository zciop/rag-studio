# v6.0 인수인계

v6.0을 이어받는 사람(또는 다음 버전 작업)을 위한 안내다. 무엇이 확정됐는지, 어떻게 돌리는지, 무엇을 바꾸면 안 되는지, 무엇이 남았는지를 적는다. 수치와 판정은 `V6_FINAL_REPORT.md`, 남은 검증은 `V6_PENDING_ACCEPTANCE.md`, 독립 평가 기준값은 `V6_BENCHMARK_BASELINE.md`에 있다.

## 1. v6.0이 뜻하는 것

- **기능 구현 완료 기준 버전**이다. 기능 63개 모두 코드와 시험이 있고 앱·API·CLI 진입점에 이어져 있다.
- **전체 인수 완료가 아니다.** 인수 통과는 63개 중 20개(계약·회귀 시험 19개 + 독립 실측 1개)다. 독립 실측 실패 2개, 나머지는 자료·사람·외부 환경을 기다린다.
- **연구 검증 완료가 아니다.** 연구 14개 중 통과 0개(실행 기록 없음 11, 외부 필요로 막힘 3).
- v6은 v5 저장소 안의 하나의 RAG Studio다. v6 ZIP 시제품을 별도 앱으로 넣지 않았다(`rag-v6/STATE.md` 첫 절).

## 2. 설치·실행

```bash
uv sync --locked
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..
uv run rag-studio --local          # http://127.0.0.1:8765/ , SQLite + runtime/ 폴더
```

Windows는 `scripts\setup.ps1`(처음 한 번), `scripts\start-local.ps1`(다음부터). 자세한 것은 `README.ko.md`의 '빠른 시작'.

## 3. 평가

- 화면: 프로젝트 → 평가셋 → 평가 실행 → 평가 보고(유형별·언어 방향별 Recall@k) → 실험(후보 비교·반사실 보고).
- 서버 없이: `uv run rag-studio core --data-dir <폴더> projects|evaluations|breakdown|ask …`(있는 데이터 폴더만 열고 바꾸지 않음).
- 서버에 붙어: `uv run rag-studio api projects|evaluations|breakdown|ask …`(이 PC 주소만).
- 인수 측정: `uv run rag-studio acceptance list|template <ID>|score <파일> [--save rag-v6/results/acceptance]`, 화면 `인수 검증`.
- 추적표: `uv run pytest --junitxml=junit.xml` 뒤 `uv run python rag-v6/trace.py --junit junit.xml --out rag-v6/results`.
- 독립 평가 재실행: `V6_BENCHMARK_BASELINE.md` 7절(새 사전등록 필요).

## 4. 내보내기

- 화면의 내보내기 또는 API. 패키지는 Studio 없이 파이썬·CLI(`rag.py`)·HTTP·MCP로 돈다. 모든 패키지에 `skills/<이름>/SKILL.md`와 `plugin.json`(`rag-studio-plugin/1`)이 들어간다.
- 설치 관리자: `uv run rag-studio plugin install <패키지> --target <폴더>`, `remove <이름>`, `list`. 계약 검사를 통과한 패키지만 놓고, 사용자 폴더·더한 파일은 건드리지 않는다.
- 독립 실행 검증: 생성 직후 '플러그인 계약 검사', 독립 실행 검증의 '파일 해시 확인'. 자세한 것은 `docs/P1_03_PRODUCT_STANDALONE.md`.

## 5. 다음 버전이 지켜야 할 계약

바꾸면 v6.0 결과와 비교할 수 없게 되거나 안전 정책이 깨진다. 바꿔야 하면 소유자 승인 뒤 버전을 올리고 이전 값과 나란히 적는다.

### 평가·인수

| 계약 | 자리 | 내용 |
|---|---|---|
| 지표 표시 | `CLAUDE.md` 절대 규칙 2 | 미측정 —, 미지원 N/A, 실패 0점. 섞지 않는다. 실행 실패 문항은 0점으로 분모에 넣는다 |
| 정답 근거 | 절대 규칙 4 | 원문 locator(document_id·revision_id·page·char_start·char_end). 청크 ID 금지 |
| test 문항 | 평가·최적화 | 잠근 최종 시험(test)은 한 프로젝트에서 한 번만 쓴다. 기준·후보는 한 쌍으로 예약해 잰다 |
| 인수 기준 | `application/acceptance_kits.py` | 33개 묶음의 기준·최소 문항 수. `source: independent`만 PASS·FAIL. sample·synthetic은 NOT_EVIDENCE, 문항 부족은 TOO_FEW. 테스트용 호스트는 실제 호스트로 세지 않는다 |
| 추적표 판정 | `rag-v6/trace.py` | 진행률 가중치(구현 1·일부 0.5·미착수·차단 0), 계약 시험 기준(REUSE) 19개는 연결한 시험이 junit에서 모두 통과해야 PASS, 측정 묶음 기능은 저장된 입력을 다시 채점, `evidence_basis` 네 종류 |
| 지표 8개 | `trace.py` `metrics()` | 2026-12-30부터 자동화 테스트 통과율은 junit 전체(시험 파일마다 한 번), 실제 외부 연동 검증은 외부 모델·실제 호스트로 잰 입력만 센다 |
| 기준값 | `V6_BENCHMARK_BASELINE.md` | 사전등록 v1과 결과 파일은 고치지 않는다 |
| 답변 규칙 | `rag-v5/STATE.md` | 답변 규칙 9. 번호를 올리면 이전 답변 평가와 비교할 수 없다 |

### 데이터

| 계약 | 자리 | 내용 |
|---|---|---|
| DB 스키마 | `storage/migrations/versions` | 마지막 `0030_human_studies`. 앞의 마이그레이션은 고치지 않고 새 번호로 더한다. 백업은 이전 백업을 빈 표로 읽는다 |
| 프로젝트 격리 | 절대 규칙 5 | 모든 데이터는 project_id로 나눈다. 다른 pid 요청은 404 |
| 구성 | 절대 규칙 3 | UI 노드 설정 = 엔진 입력 = 내보내기 입력. PipelineSpec 하나 |
| 플러그인 계약 | `application/export_plugin.py` | `rag-studio-plugin/1`: 내보내기 ID·형식·구성 버전·구성 해시·manifest SHA256, 진입점 4개, 선언 권한(`read_package` + manifest가 요구하는 네트워크만), 파일 SHA256. 검사기는 코드를 실행하지 않는다 |
| 인수 측정 입력 | `acceptance_kits.py` 머리말 | `{kit, source, collected_by, collected_at, description, records}` |
| 사람 평가 | `human_studies.py` | 가명 번호만, 이메일 거절, 문항마다 첫 응답만, `confirm_real_people`로 닫은 연구만 independent |
| 저장소에 넣지 않는 것 | 절대 규칙 8, 사전등록 정책 | 원문·질문·정답·PDF·API 키·.env·모델 파일·*.db, 비공개 명세 |

### API·CLI (v6에서 더한 것)

| 기능 | 경로 |
|---|---|
| 언어 방향별 평가 | `GET /api/v1/projects/{pid}/evaluations/{eid}/breakdown?by=language` |
| 자료 위험 | `GET …/projects/{pid}/sources:risks` |
| 활용 목적 | `GET …/projects/{pid}/opportunities` |
| 반사실 | `GET …/projects/{pid}/experiments/{eid}/counterfactual` |
| 문맥 줄이기·효과 추정 | `GET …/evaluations/{eid}/context-budget?keep=`, `GET …/evaluations/{eid}/impact?manual_minutes=` |
| 일반화·평가기 신뢰도 | `GET …/evaluations:generalization?dev=&test=`, `GET …/evaluations/{eid}/evaluator-reliability?source=` |
| 학습 진도·수준별 설명 | `GET …/learning-progress`, `GET /glossary/{term}:explain?level=` |
| 도구 추천·적합성 | `GET /tools:recommend`, `POST /suitability:classify` |
| 인수 측정 | `GET /acceptance/kits`, `GET /acceptance/kits/{ID}/template`, `POST /acceptance:score`, `POST /acceptance/kits/A02:collect`·`A04:collect`, `POST …/acceptance/kits/C03:collect`, `POST …/acceptance:collect-pair`, `POST …/acceptance:collect-replays` |
| 사람 평가 | `GET /human-studies/protocols/{ID}`, `…/projects/{pid}/human-studies[/{sid}[/responses|:close|/analysis]]` |
| 에이전트·호스트 | `POST …/agent:run`, `POST …/agent:compare`, `GET /integrations/status`, `POST /integrations/providers/{id}:test`, `POST …/integrations/hosts/{host}:check|config|connect|run` |
| CLI | `rag-studio api …`, `rag-studio core …`, `rag-studio acceptance …`, `rag-studio plugin …`, Python SDK `rag_studio.sdk.StudioClient` |

### 안전 정책

- 유료 API·외부 전송은 기본 차단, 모든 모델 호출은 `budget.call`(비용 확인·예산·외부 전송 동의·재시도·마감)을 거친다.
- 로컬 서버는 Host·Origin 검사, SDK·CLI는 이 PC 주소만, 프록시·리디렉션 거부.
- 호스트 과업 실행은 `confirm_host_run` 없이는 명령만 보여 준다(사용자 계정 요금). 출력의 비밀 값을 검사한다.
- 중단 뒤 남은 유료 예약은 시작 처리에서 결과 모름으로 바꾸고, 저장하지 못한 유료 호출이 있으면 평가를 멈춘다(`EVAL_UNSAVED_PAID_CALL`).
- 자료 위험 보고는 값을 돌려주지 않고 가린 미리보기와 locator만 낸다.

## 6. 알려진 문제

| 문제 | 영향 | 상태 |
|---|---|---|
| CI `Studio standalone package`의 macOS 작업이 실행기 배정 없이 15분 뒤 취소됨(main push·매일 03:00) | 그 워크플로가 '실패'로 보임. 시험 내용 실패가 아님 | 소유자 확인 필요(재실행 또는 macOS 조합 정리). ubuntu·windows 8개 조합은 통과 |
| main 보호 규칙의 필수 상태 검사가 비어 있음 | CI가 실패해도 병합할 수 있음 | `docs/progress.md` '소유자 확인 필요'에 제안 있음. 설정은 바꾸지 않음 |
| C05 독립 실측의 답 대부분이 인용 형식 위반(0점) | C05 PASS의 품질 근거가 약함 | `V6_BENCHMARK_BASELINE.md` 3절 |
| D09는 라우팅 결정을 평가 실행에 적용하는 경로가 없음 | 키가 있어도 D09 인수를 바로 잴 수 없음 | 다음 버전 개발 항목 |
| 측정 묶음이 없는 기능 11개 | 자료·사람을 준비해도 추적표로 통과 판정 불가 | 다음 버전에서 묶음 추가(인수 도구 변경이라 소유자 승인) |
| 여러 v6 API는 화면이 없음(C05 문맥 예산, D06·D07, E03·E07·E08·A06 학습 진도, A02·A04, 에이전트 실행) | API·CLI·SDK로만 씀 | 새 기능 개발 금지라 이번에 더하지 않음 |
| A07 합성 40사례 측정 90.2%, 심각 누락 1 | 기준(95%, 심각 누락 0)에 못 미침 | 계좌 낱말이 다른 줄, 한 문장의 두 번째 값 상충을 놓침 |
| E2E는 이 개발 컴퓨터에서 브라우저를 받지 못해 CI로만 확인 | 로컬 E2E 미실행 | CI에서 통과 |

## 7. 다음 버전 착수 전 주의

1. 기준 커밋(`V6_FINAL_REPORT.md` 맨 위)에서 갈라지고, 그 커밋의 추적표·기준값을 비교 기준으로 쓴다.
2. 인수 기준·진행률 산식·평가 기대값을 바꾸지 않는다. 바꿔야 하면 소유자 승인, 새 사전등록, 이전 값과 나란한 표.
3. 새로 잰 결과는 새 파일로 둔다. `results/independent`·`results/acceptance`의 v6 파일과 사전등록 v1을 덮어쓰지 않는다. `results/acceptance/<ID>.json`을 새 측정으로 바꾸면 v6 기준은 이 문서와 git 기록(기준 커밋)으로 본다.
4. 외부 모델·호스트 측정은 유료일 수 있다. 실행 전에 소유자의 승인과 예산 한도를 받는다.
5. 독립 실측과 합성·계약 시험 결과를 섞어 세지 않는다(`evidence_basis`).
6. `CLAUDE.md`: main 병합은 소유자가 그 PR의 병합을 승인했을 때만 한다(main 보호 규칙 우회 금지). 모든 커밋·PR·보고는 한글로 쓴다.
