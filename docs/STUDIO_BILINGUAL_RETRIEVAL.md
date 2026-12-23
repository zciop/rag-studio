# 한·영 동결 검색 E2E 벤치마크 (`bilingual-retrieval-v1`)

한국어 검색 E2E가 없던 공백을 메우고, 이미 있는 영어 protected 회귀(HotpotQA·NFCorpus·SciFact)와
같은 매니페스트에서 지표 정의·데이터 고정값·최소 기준을 관리한다. 자동 승격은 없다
(`automatic_promotion: false`). 유료 API 호출은 0회이며 로컬 모델과 공개 데이터셋만 사용한다.

## 구성 파일

| 파일 | 역할 |
|---|---|
| `benchmarks/bilingual-retrieval-v1.json` | 고정 데이터 리비전·파일 SHA-256·문항 ID·컨텍스트 해시·청킹/파이프라인 해시·지표 정의·최소 기준 |
| `scripts/studio_korean_retrieval_audit.py` | 고정 KorQuAD 검증 슬라이스로 실제 Studio 청킹→검색→선택적 생성 감사 실행 |
| `scripts/studio_bilingual_retrieval_report.py` | 한국어 실측 결과와 영어 protected 결과를 하나의 보고서로 집계하고 매니페스트 기준 검사 |
| `.github/workflows/studio-bilingual-retrieval.yml` | PR 경로 필터/수동 실행. 한국어 감사 → 보고서·게이트 검사, 아티팩트 업로드 |
| `tests/backend/unit/test_korean_retrieval_audit.py` | 청킹→골드 청크 매핑, 검색 채점, SHA-256 고정 검증, `retrieval_only` 폴백, 결정적 스키마, 게이트 단위 테스트 |

## 한국어 데이터와 범위

- 데이터: `KorQuAD/squad_kor_v1` `validation` (`01aad23853355e5f4f6317eeaaa8186811424834`),
  `squad_kor_v1/validation-00000-of-00001.parquet`, SHA-256 `03c3e924…1e360d`, 1,159,740바이트.
- 선택 규칙은 한국어 생성 감사(`studio_korean_generation_audit.py`)와 동일하다.
  `0 < len(context) <= 3000`·정답 문자열이 본문에 있는 문항을 `sha256("rs-korean-v1:" + id)` 순으로
  정렬해 서로 다른 컨텍스트 32개(질문 24 + 방해 8)를 고정한다.
- 32개 컨텍스트를 모두 하나의 코퍼스로 청킹한다(`ChunkConfig(method="paragraph", max_chars=800,
  overlap_chars=50, respect_pages=True)`, 해시 `778afcf0…`). 각 질문의 정답 문자 범위
  (`answer_start`~`answer_start+len(text)`)와 1자 이상 겹치는 청크를 골드 청크 집합으로 매핑한다.
- 범위 한계: 공개 검증 split의 32문서 풀링 슬라이스이므로 fullwiki·공식 KorQuAD 점수·blind test가 아니다.
  문서 수가 작아 검색 난이도가 낮을 수 있고, 이 점수는 제품 품질 보증이 아니라 회귀 기준선이다.

## 한국어 후보 파이프라인

실제 Studio 엔진(`engine.build_offline`/`run_online`)을 그대로 실행한다.

| 후보 | 구성 | 오프라인 해시 |
|---|---|---|
| `bm25_char_bigram` | `index.bm25(char_bigram)` → `retrieve.bm25(k=10)` | `fda744c7…` |
| `bm25_kiwi` | `index.bm25(kiwi)` → `retrieve.bm25(k=10)` | `d6cfd58b…` |
| `dense_e5_small_q8` | `index.dense(onnx.e5_small_q8)` → `retrieve.dense(k=10)` | `593bf0de…` |
| `dense_hybrid_rrf` | `bm25(kiwi)` + `dense(E5)` → `fuse.rrf(k=60, top=10)` | `5bfbbe38…` |

E5 모델은 `model_library.download()`가 로컬에 내려받아 해시를 검증한다(유료 아님).
모델 디렉터리를 주지 않거나 다운로드가 실패하면 dense 후보는 `status: "skipped"`와 사유를 남긴다.
CI는 `--require-dense`로 E5가 없을 때 작업을 실패 처리한다.

## 지표 정의

검색(질문별 평균, 골드 청크 이진 관련도):
- `hit_at_k`: 상위 k개 안에 골드 청크가 하나라도 있으면 1.
- `recall_at_k`: |상위 k개 ∩ 골드 청크| / |골드 청크|.
- `mrr`: 첫 골드 청크 순위의 역수(없으면 0).
- `ndcg_at_5`: 이진 관련도 nDCG@5. IDCG는 `min(|골드|, 5)`개 1로 채운다.
- `p95_ms`: 질문별 검색 지연 95백분위(러너 성능 의존, 게이트하지 않음).

생성·인용(검색 상위 5개 근거 사용, 검색 지표와 분리):
- `extractive`: 비용 0의 `generate.extractive` 기준선. 항상 기록한다.
- `coverage`: 답변한 문항 수 / n. Ollama가 없으면 LLM 지표는 `null`이고 모드는 `retrieval_only`다(0으로 채우지 않음).
- `citation_precision_answered`: 답변한 문항 중 골드 청크를 인용한 비율. 답변이 없으면 `null`.
- `citation_accuracy_all`: 골드 청크를 인용한 문항 / n(답변 실패는 오답으로 셈).
- Ollama가 `127.0.0.1:11434`에서 로컬 모델(`qwen2.5:3b`)로 응답 가능할 때만 `mode: "ollama"`로 실제 호출하고
  `raw_response`(2,000자 제한)·인용을 저장한다. 원격 모델(`remote_model`/`remote_host`)은 거부한다.

## 영어(기존 protected 회귀) 연동

- 기존 `studio-protected-regression.yml`과 `scripts/studio_release_regression.py`를 그대로 쓴다(중복 구현 없음, 워크플로 변경 없음).
- 매니페스트에 고정한 슬라이스: HotpotQA distractor validation 128문항(`1908d6af…`, CC BY-SA 4.0),
  NFCorpus dev 324문항(`b5026a0e…`/qrels `a451b3b2…`), SciFact train 809문항(`b3b53356…`/qrels `2938d17d…`).
- 보고서 스크립트는 `--protected-root`에 `protected-{hotpot,nfcorpus,scifact}/summary.json`·`after.json`이
  있으면 파일 SHA·문항 수·fail-closed `passed`·후보별 `after` 평균이 매니페스트 최소 기준 이상인지 검사한다.
- 이 아티팩트가 없으면 영어는 `status: "delegated_to_protected_regression"`으로 표시하고 기준·참조 실측값만
  남긴다(새로 측정한 척하지 않음). 참조 실측값은 main `4986354`의 protected 실행
  [51369503348](https://github.com/zciop/rag-studio/actions/runs/51369503348) 아티팩트에서 확인한 값이다.

## 기준선과 게이트

최소 기준은 측정값을 2자리로 내림한 초기 바닥값이며 튜닝한 값이 아니다. 기준을 바꾸려면 매니페스트 버전을 올린다.

한국어(모든 후보 공통): `hit_at_1 ≥ 0.85`, `hit_at_3 ≥ 0.95`, `recall_at_3 ≥ 0.95`, `mrr ≥ 0.90`, `ndcg_at_5 ≥ 0.93`.
초기 로컬 실측(2026-12-24, PR 브랜치, Python 3.12.16, `OMP_NUM_THREADS=1`, 생성 모드 `retrieval_only`):

| 후보 | Hit@1 | Hit@3 | MRR | nDCG@5 | p95 ms |
|---|---:|---:|---:|---:|---:|
| `bm25_char_bigram` | 0.9583 | 1.0000 | 0.9792 | 0.9846 | 0.13 |
| `bm25_kiwi` | 0.8750 | 1.0000 | 0.9375 | 0.9539 | 0.53 |
| `dense_e5_small_q8` | 0.9583 | 1.0000 | 0.9792 | 0.9846 | 9.34 |
| `dense_hybrid_rrf` | 0.9167 | 1.0000 | 0.9514 | 0.9638 | 8.16 |

영어 최소 기준(주요 후보): Hotpot `dense_hybrid` nDCG@5 ≥ 0.80·all@5 ≥ 0.69, NFCorpus `tuned_cross` nDCG@10 ≥ 0.31,
SciFact `tuned_cross` nDCG@10 ≥ 0.72. 전체 후보 기준은 매니페스트에 있다.

## 실행

```bash
# 한국어 감사 (고정 parquet 다운로드·SHA-256 검증, 로컬 E5 다운로드, Ollama 없으면 자동 retrieval_only)
uv run --locked --with pyarrow==19.0.1 python scripts/studio_korean_retrieval_audit.py \
  --out dist/bilingual/korean-retrieval.json --cache .cache/hf --models .cache/models --require-dense

# 보고서 + 게이트 (영어 protected 결과가 없으면 delegated로 표시)
uv run --locked --with pyarrow==19.0.1 python scripts/studio_bilingual_retrieval_report.py \
  --manifest benchmarks/bilingual-retrieval-v1.json \
  --korean dist/bilingual/korean-retrieval.json \
  --out dist/bilingual/bilingual-retrieval-v1.json --enforce-gates
```

## 라이선스·데이터 취급

- KorQuAD 데이터셋 카드 라이선스는 CC BY-ND 4.0이다. 원문·정답 텍스트는 저장소에 커밋하지 않고,
  런타임에 고정 리비전 파일을 받아 SHA-256을 검증한 뒤 문항 ID·컨텍스트 해시·집계 지표만 남긴다.
- HotpotQA·NFCorpus·SciFact는 각 카드의 CC BY-SA 4.0이며, 기존 protected 회귀가 쓰는 방식 그대로
  해시·provenance만 기록한다.
- 외부 유료 API·Nebius 호출은 없다. Ollama는 로컬 서버가 있을 때만 선택적으로 호출한다.
