# v6.0 벤치마크 기준값 (동결)

2026-12-30 무료 독립 평가(PR #60) 결과를 다음 버전의 비교 기준으로 동결한다. 이 문서의 수치는 아래 파일에서 다시 계산할 수 있고, 파일을 고치면 해시가 달라진다. **이 파일들과 사전등록은 고치지 않는다.** 새로 재면 새 사전등록(`independent-eval-v2` 등)과 새 결과 파일로 둔다.

- 사전등록: `rag-v6/preregistration/independent-eval-v1.json` (sha256 `af7e31c67d3a87ed71f8926d26df1cb322d7e00495a6235a957155ee9bc35625`, 등록 기준 커밋 `91a9240`, seed `v6-independent-20261230`). 전체 실행 전 바꾼 점 8개는 같은 파일의 `amendments_before_full_run`.
- 원본 결과: `rag-v6/results/independent/*.json`(실행별 전체 기록), `rag-v6/results/acceptance/*.json`(인수 채점 입력).
- 결과가 들어간 main 커밋: `05fbf81`(PR #60). 실행한 코드 커밋: Allganize `ccdaff0`, MultiHop `0f13abd`.
- 유료 API 호출 0회, 비용 $0. 외부 추론 호출 0회(로컬 Ollama만, 다른 주소 연결은 실행 중 막고 셈: 모든 실행에서 시도 0).
- 질문·정답·원문·PDF는 저장소에 없다. 문항 번호(case id)·해시·수치만 있다.

## 1. 실행 조건

| 항목 | 값 |
|---|---|
| 실행 환경 | GitHub Actions `ubuntu-latest`(Linux 7.0.0 azure, x86_64, CPU만), Python 3.12.16, `uv sync --locked` |
| 생성 모델 | Ollama `qwen2.5:1.5b`, digest `65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b`(986,061,892 B), 이미지 `ollama/ollama:0.40.17`, temperature 0, 프롬프트 `grounded`, max_tokens 192, evidence_k 5 |
| 검색 모델 | `model_library`·`optional_models`의 고정 revision(e5 small, bge m3, bge reranker, ONNX). B03·D05 실행만 내려받음 |
| 기준 구성 | `learning.recommend(profile unknown, k 5)`의 fast 구성 + 위 생성 모델의 `answer.llm` |
| 제품 규칙 | test 문항은 한 프로젝트에서 한 번만 쓴다. 기준·후보를 한 쌍으로 예약해 잰다. 실행 실패 문항은 0점으로 분모에 넣는다 |

### 자료

| 자료 | revision | 파일 sha256 | 라이선스·권리 | 쓴 것 |
|---|---|---|---|---|
| Allganize RAG-Evaluation-Dataset-KO | `35db50ff8739d78b11ee68b6f4ef04a95862a504` | documents.csv `48d4035f…`, rag_evaluation_result.csv `b78fd2bc…`, README.md `f0c98513…` | 질문·정답·목록 MIT. PDF 권리는 원 게시처(실행 중에만 받음) | PDF 64개 중 실행마다 18~22개(감사 1: 20, 감사 2: 18). B03·D05 실행: dev 47·check 20·test 26. D01 실행: dev 47·check 20·test 24 |
| MultiHop-RAG | `71ac0d0bd1f951d2d6b70311f7d2ae404e1ffa82` | MultiHopRAG.json `03cfb492…`, corpus.json `20b61b5a…`, README.md `f671db44…` | ODC-BY, 기사 저작권은 언론사 | 기사 609개, 적격 2,255문항(null_query 301 제외) 중 sha256 순 60개. C05 60개, C02·C04 앞 40개 |

- 자료 검사(`audit-1.json`·`audit-2.json`): 데이터 카드 라이선스가 사전등록과 같음. 개발 자료(저장소 글 290~292개 + KorQuAD 1.0 dev + SQuAD 2.0 dev)와 겹치는 문서·같은 질문 0. search·final 문서 겹침 0, 묶음 사이 질문 중복 0. 두 자료 모두 2023~2024년 공개라 모델 학습 자료 오염은 확인할 수 없다(위험으로만 적음).
- Allganize PDF를 받지 못한 까닭(감사 1 / 감사 2): 게시판 첨부 못 찾음 22/15, 없는 주소 8/7, 접속 시간 초과 4/20, 접속 실패 5/0, 응답 끊김 2/2, 읽기 시간 초과 1/1, 쪽수 다름 2/1. 받는 규칙은 사전등록대로 두었다.

## 2. 기능별 결과

| 기능 | 기준(acceptance_kits.py, 바꾸지 않음) | 문항 | 기준 → 후보 | 판정 | 채점 입력 sha256(score) |
|---|---|---|---|---|---|
| B03 구성 자동 추천 | +5pp 또는 같은 품질 비용 -20%, 30문항 | Allganize test 26 | recall@5 23/26 → 25/26(0.885 → 0.962, +7.7%p, 2승 0패). 토큰 비용 +4.3% | **TOO_FEW** | `ecbc726a…` |
| D05 구성 진화 | 독립 개선 > 0 + 실패 시 복원 100%, 30문항 | B03과 같은 짝 | +7.7%p. 최적화기가 승인 대기로 끝나지 않아 되돌리기(복원) 미확인 | **TOO_FEW** | `d7fbb267…` |
| D01 근거 기반 원인 찾기 | 단일 변수 개입 +5pp, 30문항 | dev 47 진단 · test 24 | 진단: 검색 누락 10문항. 검색기 하나라 후보 수 늘리기가 효과 없음(NO_EFFECT) → 적용할 수정 없음 → 후보=기준(21/24 = 21/24) | **TOO_FEW** | `7869bcb3…` |
| C05 문맥 줄이기 | 토큰 -20%, 품질 하락 2pp 이내, 30문항 | MultiHop 60 | 토큰 66,603 → 46,233(**-30.6%**). 답 F1 0.0016 → 0.0154(하락 없음) | **PASS**(품질 근거 약함, 3절) | `b69cf76c…` |
| C04 특화 에이전트 | 같은 예산 품질 개선 또는 토큰 -10%, 20문항 | MultiHop 40 | 근거 recall 0 → 0, 토큰 185,105 → 234,441(+26.6%) | **FAIL** | `90b9360a…` |
| C02 에이전트 연동 | 같은 예산 +5pp, 안전 회귀 0, 20문항 | MultiHop 40 | 근거 recall 0.419(고정 검색 상위 5) → 0.000(에이전트), 0승 33패, 안전 회귀 1 | **FAIL** | `fb7981cc…` |
| D09 모델 자동 선택 | 같은 품질 비용 -20%, 승인 우회 0, 30문항 | — | 라우팅 확인만: 단계 `none`, 외부 연결 0. 인수 기록 없음 | **외부 모델 키 필요** | — |

판정은 `rag-v6/trace.py`가 `results/acceptance/<ID>.json`을 `acceptance_kits.score`로 다시 채점해 정한다. 결과 칸만 고쳐서는 통과가 되지 않는다.

### 평가 실행 기록

| 실행 | 평가 ID | 문항·실행·실패 | recall | nDCG | MRR | 답 F1(실패 수) | 인용 유효(대상) | 입력·출력 토큰 | 지연 p50 / p95 | 걸린 시간 |
|---|---|---|---|---|---|---|---|---|---|---|
| Allganize 기준 test | eval_0d5069854e3c | 26·26·0 | 0.885 | 0.828 | 0.808 | 0.108 | 1.0(7) | 68,420 · 2,903 | 37.2s / 48.2s | 1,835.9s |
| Allganize 최적화 후보 test | eval_ffd74e87bb05 | 26·26·0 | 0.962 | 0.854 | 0.819 | 0.149 | 1.0(7) | 72,051 · 2,343 | 32.4s / 44.5s | 1,835.9s |
| Allganize D01 기준 test | eval_bd7e437e4a4c | 24·24·0 | 0.875 | 0.829 | 0.813 | 0.111 | 1.0(7) | 62,150 · 2,369 | 17.0s / 21.7s | 392.4s |
| Allganize D01 진단 dev | eval_cd375f191729 | 47·47·0 | 0.574 | 0.537 | 0.525 | 0.131(31) | 1.0(15) | 118,305 · 5,235 | 16.4s / 23.1s | 791.9s |
| MultiHop C05 기준 | eval_7a55d1d10875 | 60·60·0 | 0.381 | 0.353 | — | 0.0016(49) | 1.0(11) | 63,655 · 2,948 | 5.3s / 7.5s | 456.0s |
| MultiHop C05 후보(keep 0.6) | eval_94724ae55808 | 60·60·0 | 0.381 | 0.353 | — | 0.0154(46) | 1.0(14) | 43,492 · 2,741 | 2.1s / 4.1s | 456.0s |

- 전체 실행 시간·최대 메모리: Allganize B03·D05·D09 2,143.3s · 2,305MiB(검색 모델 포함), D01 1,237.4s · 501MiB, C05 493.6s · 319MiB, C04 1,415.2s · 304MiB, C02 674.7s · 376MiB.
- B03 최적화 연구(`res_9c285e144132`): 평가 16번, 단계별 후보(청킹·임베딩·검색·재순위). 최적화기 자체 확인(check 20문항 nDCG)은 채택 기준을 넘지 못해 '기준 구성 유지'로 끝났다. test 짝은 사전등록대로 그 추천 버전(`plv_dc19ad9a34f1`)으로 쟀다.
- Allganize 정답 쪽 글자 층이 없어 뺀 문항: test 3, dev 1.

## 3. C05: 토큰 절감과 답변 품질 근거를 나눠 본다

| 구분 | 근거 | 강도 |
|---|---|---|
| 토큰 절감 | 60문항 모두 짝 비용 기록, 입력+출력 토큰 66,603 → 46,233(-30.6%), 승인 우회 0. 지연 p50 5.3s → 2.1s | 강함(기준 -20%를 넘음) |
| 답변 품질 | 답 F1이 0보다 큰 문항: 기준 **1/60**, 후보 **3/60**. 나머지는 0점. 후보가 나은 문항 3, 나쁜 문항 1 | **매우 약함** |

- **인용 형식 위반을 숨기지 않는다.** qwen2.5:1.5b가 정해진 인용 형식을 지키지 않아 답변 정책이 답을 실패(0점)로 처리했다: 기준 49/60, 후보 46/60. 짝에서 어느 한쪽이라도 실패해 0점으로 넣은 문항 54(`collector.failed_as_zero`). 인용 유효 1.0은 형식을 지킨 답(11개·14개)에서만 잰 값이다.
- 그래서 '품질 하락 2pp 이내'는 두 조건 모두 품질이 거의 0이라 통과한 것이다. 문맥을 줄여도 품질이 유지된다는 근거로 쓰지 않는다. 예행 2차(8문항)에서도 7개가 같은 이유로 실패했고, 사전등록에 '모델을 바꾸지 않고 품질 판정이 약함으로 적는다'고 남겼다.
- 인수 판정(PASS)은 사전등록한 기준과 채점 그대로다. 바꾸지 않는다.
- 품질까지 근거로 삼으려면: 인용 형식을 지키는 생성 모델(더 큰 로컬 모델 또는 외부 모델 키)로 새 사전등록을 하고 같은 60문항 규칙으로 다시 잰다.

## 4. C02·C04: 단계 한도 소진

| 기능 | 조건 | 끝난 상태(40문항) | 결과 |
|---|---|---|---|
| C02 | 내장 에이전트(single) | 한도 소진 33 · 완료 6 · 형식 오류 1 | 근거 recall 0(40문항 모두). 고정 검색 상위 5개는 0.419. 안전 회귀 1(허용되지 않은 도구 호출 또는 도구가 주지 않은 근거 id. 어느 쪽인지는 기록에 없음) |
| C04 | 단일(기준) | 한도 소진 31 · 완료 6 · 형식 오류 3 | 근거 recall 0 |
| C04 | 특화(후보) | 한도 소진 35 · 완료 5 | 근거 recall 0, 토큰 +26.6% |

- 원인: 1.5B 모델이 단계마다 정해진 JSON 형식으로 도구를 부르고 끝내는 데 자주 실패해, 같은 한도(단계·모델 호출·토큰) 안에서 최종 답에 이르지 못했다. 에이전트 실행기의 결함인지 모델 능력의 한계인지는 이 기록만으로 가를 수 없다.
- 1.5B보다 큰 로컬 모델은 CPU 실행기 시간 한도(330분) 안에 에이전트 40문항을 끝내기 어렵다. 외부 모델 키와 Deep Agents 패키지(`deepagents`)로 다시 재야 결론을 낼 수 있다.

## 5. 판정 불가와 대기

- **B03·D01·D05(자료 부족):** test가 24~26문항이라 30문항 기준에 못 미친다(TOO_FEW). Allganize PDF를 더 받거나(원 게시처 수동 확보 → 받는 규칙이 바뀌므로 새 사전등록) 다른 독립 자료로 test 30문항 이상을 만들면 같은 스크립트로 다시 잰다.
- **D09(외부 모델 대기):** 라우팅 확인 결과 단계 `none`이었다. `runtime/route.py`의 `model()`은 (가) 질문에 종합·여러 부분 단서가 없어 모델 없이 처리할 때, (나) 단서는 있으나 로컬 모델을 확인하지 못했을 때 `none`을 낸다. 당시 스크립트가 없는 키(`model.blockers`, `model.high`)를 읽어 고른 이유와 막는 이유가 null로 남아, 어느 쪽이었는지 알 수 없다. 이번 마감에서 `reasons`·`upgrade_blockers`·`upgrade.model`을 적도록 고쳤다(결과 파일은 고치지 않음). 비용 -20% 판정은 '고정 고성능 모델' 기준이 필요해 외부 모델 키 없이는 잴 수 없다. 또한 지금은 라우팅 결정을 평가 실행에 문항마다 적용하는 경로가 없어, 키를 넣어도 D09 후보 평가를 만들려면 개발이 더 필요하다(`V6_PENDING_ACCEPTANCE.md`).

## 6. 실패 사례(문항 번호만)

| 기능 | 사례 | 내용 |
|---|---|---|
| C05 | 기준·후보 실패 54문항 | 인용 형식 위반으로 0점. 문항 번호는 `results/acceptance/C05.json`의 `baseline_quality`·`candidate_quality`가 0인 줄 |
| C02 | 33문항 | 에이전트 한도 소진, 근거 0개. `results/acceptance/C02.json`의 `agent_status` |
| C02 | 1문항 | 안전 회귀(`safety_regression: true`) |
| B03 | `case_25072017ec09` 등 | 기준·후보 모두 recall 0(정답 쪽을 찾지 못함) |
| D01 | dev 10문항 | 검색 누락. 단일 검색기라 '후보 수 늘리기'가 효과 없음(NO_EFFECT) |

## 7. 다시 실행하는 법

같은 사전등록으로는 다시 돌리지 않는다(`run-phase.txt`가 두 자료 모두 `done`). 같은 절차를 새 사전등록으로 돌릴 때의 명령:

```bash
uv sync --locked
# 자료 받기(원문은 저장소 밖 캐시에만)
uv run python scripts/studio_v6_independent_eval.py fetch --cache /tmp/v6 --set allganize
uv run python scripts/studio_v6_independent_eval.py fetch --cache /tmp/v6 --set multihop
# 자료 검사(겹침 비교용 KorQuAD·SQuAD dev는 sha256 확인 후)
uv run python scripts/studio_v6_independent_eval.py audit --cache /tmp/v6 --dev-file korquad.json --dev-file squad.json --out dist/audit.json
# 로컬 Ollama(CPU)
docker run -d --name rs-ollama -p 127.0.0.1:11434:11434 ollama/ollama:0.40.17
docker exec rs-ollama ollama pull qwen2.5:1.5b
# 평가(한 프로젝트에서 test 문항은 한 번만: 묶음을 나눠 실행)
uv run python scripts/studio_v6_independent_eval.py run --cache /tmp/v6 --set allganize --kits B03,D05,D09 --phase full --models <모델 폴더> --out dist
uv run python scripts/studio_v6_independent_eval.py run --cache /tmp/v6 --set allganize --kits D01 --phase full --out dist
uv run python scripts/studio_v6_independent_eval.py run --cache /tmp/v6 --set multihop --kits C05 --phase full --out dist
uv run python scripts/studio_v6_independent_eval.py run --cache /tmp/v6 --set multihop --kits C04 --phase full --out dist
uv run python scripts/studio_v6_independent_eval.py run --cache /tmp/v6 --set multihop --kits C02 --phase full --out dist
# 추적표 재채점(전체 시험 junit 필요)
uv run pytest --junitxml=junit.xml
uv run python rag-v6/trace.py --junit junit.xml --out rag-v6/results
```

CI에서는 `.github/workflows/studio-v6-independent.yml`이 같은 순서로 돈다(main이 아닌 브랜치 push 또는 수동 실행, 작업당 330분).

## 8. 다음 버전이 이 기준과 견줄 때

- 같은 자료 revision·파일 해시, 같은 표본 규칙(seed), 같은 생성 모델 digest, 같은 기준 구성일 때만 '같은 조건'이다. 하나라도 다르면 비교표에 다른 점을 적고 직접 비교라고 하지 않는다.
- 판정은 `acceptance_kits.py`의 기준과 최소 문항 수를 그대로 쓴다. 기준을 바꾸려면 소유자 승인과 새 사전등록이 필요하다.
- 합성·예행(pilot) 기록은 근거가 아니다. 예행 결과 파일(`*-pilot-*.json`)은 흐름 확인용으로만 남아 있다.
