# A/B 설정 비교 리포트 카드 (Shareable Eval Card) + Markdown 내보내기

두 실행 결과(Run A vs Run B)를 정확도·출처 정밀도·속도·예상 비용($)으로 나란히 비교해
**PR 코멘트·README에 바로 붙여넣을 수 있는 Markdown 표**로 내보낸다. 측정되지 않은 값은
0이나 가짜 숫자로 채우지 않고 `N/A`로 표시한다. 유료 API 호출·네트워크 접근은 없으며
순수 결정론적 계산과 기존 평가·벤치마크 JSON 재사용만 한다.

## 구성 파일

| 파일 | 역할 |
|---|---|
| `backend/src/rag_studio/runtime/eval_compare.py` | 순수 비교 코어 — 실행 정규화(어댑터 4종), 델타·우세 계산, Markdown 표, 회귀 게이트 |
| `scripts/studio_eval_ab_compare.py` | CLI — 매니페스트 초기 기준선·한국어 감사 보고서·일반 실행 JSON 비교, `--fail-on-regression` |
| `backend/src/rag_studio/application/evaluations.py` (`compare_evaluations`) | Studio 평가 요약 두 개를 비교 카드로 만들고 조건 차이 경고를 붙임 |
| `backend/src/rag_studio/api/evaluations.py` (`GET /api/v1/projects/{pid}/evaluations:compare`) | `?a=&b=` JSON 비교 카드, `format=md`면 Markdown |
| `frontend/src/features/eval-compare/` | `CompareCard`(표·요약·Markdown 복사·다운로드), 표기 유틸, 단위 테스트 |
| `frontend/src/routes/ComparePage.tsx` | 평가 화면 `/projects/:pid/compare` — 완료된 평가 두 개를 골라 카드 확인 |
| `tests/backend/unit/test_eval_compare.py` | N/A 처리·델타·Markdown·게이트 종료 코드·API 엔드포인트 테스트 |

## 카드가 보여 주는 것

| 구분 | 지표 | 기준 |
|---|---|---|
| 정확도 | EM, F1, Hit@k, Recall@k, MRR, nDCG@k, Precision@k, MAP@k (측정된 것만) | 높을수록 우세 |
| 출처 정밀도 | 인용 정밀도 (답변 기준 = `citation_precision_answered`), 인용 정밀도 (전체 기준 = `citation_accuracy_all`) | 높을수록 우세 |
| 속도 | 지연 시간 p95(없으면 평균 등 측정된 통계) | 낮을수록 우세 |
| 예상 비용 | 단가표 기반 추정 비용(USD) 또는 Studio 원장 정산 추정(원) | 낮을수록 우세 |

- `Δ`는 **Run B − Run A**다. 비율 지표는 퍼센트 포인트(pp), 속도는 ms, 비용은 통화 단위로 표기한다.
- 우세는 행 단위(`A`·`B`·동률·`—`)와 구분(섹션) 단위로 계산하고, 섹션 승수로 전체 우세를 요약한다.
- 값이 한쪽에만 있으면 델타·우세는 `—`, 칸은 `N/A`다. 둘 다 같으면 `동률`이다.

## 측정되지 않은 값은 N/A (0으로 채우지 않음)

| 상황 | 카드 표기 | 근거 |
|---|---|---|
| 검색 전용(`retrieval_only`) 실행 | EM·F1·인용 정밀도 `N/A` | 생성 모드가 검색 전용이라 측정 안 됨 |
| Studio 평가 요약 | 인용 정밀도(답변/전체) `N/A` | 요약에 해당 지표가 없음(인용 유효성만 있음) |
| 토큰 사용량 미기록 | 예상 비용 `N/A` — "토큰 사용량 미기록" | 추정 근거 없음 |
| 토큰은 있으나 단가표 없음 | 예상 비용 `N/A` — "단가표 없음" | 단가 미입력 |
| Studio 원장 추적이 없는 이전 평가 | 예상 비용 `N/A` — "비용 이력 미확인" | 원장 범위 밖 |
| Studio 원장이 추적했고 유료 호출 0회 | `0원` | 추적된 사실이므로 0이 정직한 값 |

## 입력 모드 3가지 (CLI)

```bash
# 1) 동결 매니페스트의 초기 기준선 (bilingual-retrieval-v1, 한국어 KorQuAD 슬라이스)
uv run --no-sync python scripts/studio_eval_ab_compare.py \
  --manifest benchmarks/bilingual-retrieval-v1.json --a bm25_char_bigram --b dense_hybrid_rrf \
  --out dist/eval-compare/card.json --markdown-out dist/eval-compare/card.md

# 2) 한국어 검색 감사 보고서 (studio_korean_retrieval_audit.py 출력 JSON)
uv run --no-sync python scripts/studio_eval_ab_compare.py \
  --a-report dist/bilingual/korean-retrieval.json --a-candidate bm25_char_bigram \
  --b-report dist/bilingual/korean-retrieval.json --b-candidate dense_hybrid_rrf \
  --markdown-out dist/eval-compare/card.md

# 3) 일반 실행 JSON (파서·비전 모델 슬롯 비교 등 — docs/examples/eval-ab-compare/)
uv run --no-sync python scripts/studio_eval_ab_compare.py \
  --a-run docs/examples/eval-ab-compare/parser-a.json \
  --b-run docs/examples/eval-ab-compare/parser-b-vl.json \
  --a-label "Parser A" --b-label "Nemotron 3.5 Super VL" \
  --fail-on-regression --gate-metric em --gate-metric ndcg_at_5
```

일반 실행 JSON(또는 `eval-compare-run-v1`)에서 읽는 키:

```json
{
  "label": "Parser B (vision slot)",
  "n": 24,
  "metrics": {"em": 0.72, "char_f1": 0.78, "hit_at_1": 0.88, "ndcg_at_5": 0.91},
  "citation_precision_answered": 0.97,
  "citation_accuracy_all": 0.93,
  "latency": {"p95_ms": 640},
  "tokens": {"input": 100000, "output": 20000},
  "pricing": {"input_per_1m_usd": 0.2, "output_per_1m_usd": 0.6},
  "notes": ["..."]
}
```

- 비용은 `tokens.input`/`tokens.output`과 `pricing.*_per_1m_usd`(1M 토큰당 USD)가 모두 있을 때만
  `입력 × 단가 + 출력 × 단가`로 추정한다. `cost_usd`가 있으면 실측·보고 비용으로 그대로 쓴다.
- `--a-pricing` / `--b-pricing`으로 단가표 JSON을 따로 줄 수도 있다(같은 모양).

### 실제 출력 예 (매니페스트 기준선, 2026-12-24)

```markdown
### A/B 평가 비교 카드 — bm25_char_bigram vs dense_hybrid_rrf

- **Run A**: `bm25_char_bigram` · 24문항 · retrieval_only · bilingual-retrieval-v1 · 비용 근거: 토큰 사용량 미기록(검색 전용 기준선)
- **Run B**: `dense_hybrid_rrf` · 24문항 · retrieval_only · bilingual-retrieval-v1 · 비용 근거: 토큰 사용량 미기록(검색 전용 기준선)

| 구분 | 지표 | Run A | Run B | Δ (B−A) | 우세 |
|---|---|---:|---:|---:|:---:|
| 정확도 | Hit@1 | 95.83% | 91.67% | -4.17pp | A |
| 정확도 | Hit@3 | 100.00% | 100.00% | 0.00pp | 동률 |
| 정확도 | Hit@5 | 100.00% | 100.00% | 0.00pp | 동률 |
| 정확도 | Recall@3 | 100.00% | 100.00% | 0.00pp | 동률 |
| 정확도 | Recall@5 | 100.00% | 100.00% | 0.00pp | 동률 |
| 정확도 | MRR | 97.92% | 95.14% | -2.78pp | A |
| 정확도 | nDCG@5 | 98.46% | 96.38% | -2.08pp | A |
| 출처 정밀도 | 인용 정밀도 (답변 기준) | N/A | N/A | — | — |
| 출처 정밀도 | 인용 정밀도 (전체 기준) | N/A | N/A | — | — |
| 속도 | 지연 시간 (p95) | 0.13 ms | 8.16 ms | +8.03 ms | A |
| 예상 비용 | 추정 비용 | N/A | N/A | — | — |

**요약** — Run A(`bm25_char_bigram`) 우세 — 정확도: A 우세 (3/7), 동률 4 · 출처 정밀도: 측정 안 됨 · 속도: A 우세 (1/1) · 예상 비용: 측정 안 됨

- Run A·B: 생성 모드 retrieval_only — EM·F1·인용 정밀도는 측정하지 않아 N/A
- Run A·B: 지연 시간은 실행 환경에 따라 달라지며 게이트하지 않아요

> N/A는 측정되지 않은 값이며 0으로 채우지 않습니다. Δ = Run B − Run A. 속도·비용은 낮을수록 우세합니다.
```

## CI 회귀 게이트

```bash
uv run --no-sync python scripts/studio_eval_ab_compare.py \
  --manifest benchmarks/bilingual-retrieval-v1.json --a bm25_char_bigram --b dense_hybrid_rrf \
  --fail-on-regression --quiet
```

- 기준 Run(`--baseline a|b`, 기본 `a`) 대비 후보 Run의 정확도 지표가 `--gate-tolerance`(기본 0.0)보다
  더 떨어지면 종료 코드 `1`, 통과면 `0`, 입력 오류는 `2`다.
- `--gate-metric`을 주지 않으면 `hit_at_1`·`em` 중 측정된 지표를 게이트한다. 둘 다 없으면
  `hit_at_5` → `ndcg_at_5` → `char_f1` → `mrr` 순으로 측정된 지표 하나를 고른다.
- **fail-closed**: 지정한 지표를 양쪽에서 측정할 수 없거나 측정된 지표가 하나도 없으면 실패(1)다.
- 게이트 결과는 카드 JSON의 `gate`와 Markdown의 `#### 회귀 게이트` 절에 함께 기록된다.
- 예: `bm25_char_bigram`(기준) → `dense_hybrid_rrf`(후보)는 Hit@1이 95.83% → 91.67%(-4.17pp)로
  하락해 `--fail-on-regression`에서 종료 코드 1, `--gate-tolerance 0.05`에서는 0이다.

## 앱 안에서: 평가 A/B 비교 화면

- 평가 목록의 **A/B 비교 카드** 버튼 또는 평가 결과의 "이전 평가와 비교"에서 `/projects/:pid/compare`로 간다.
- 완료된 평가 두 개를 Run A(기준)·Run B(후보)로 고르면 같은 계산을 서버
  `GET /api/v1/projects/{pid}/evaluations:compare?a=&b=`에서 받아 카드로 그린다.
  `format=md`는 같은 내용의 Markdown을 돌려준다.
- 카드의 **Markdown 복사**는 PR 코멘트용 Markdown을 클립보드에, **Markdown 다운로드**는 `.md` 파일을 내려준다.
- 조건(평가셋·버전·split·k·지표 정의·스냅샷)이 다르면 카드 위에 경고가 붙는다. 부분 실행도 경고로 표시한다.
- Studio 평가에서는 속도로 지연 p95, 비용으로 원장 정산 추정(원)을 쓴다. 원장 추적이 없는 이전 평가는 `N/A`다.
- 앱 셸은 기존 디자인대로 최소 폭 1280px이며, 비교 표는 좁은 화면에서 가로 스크롤된다.

## 한계

- 두 실행의 문항·평가셋이 같은지는 자동으로 검증하지 않는다(Studio 화면은 조건 차이를 경고로만 표시).
  CLI는 입력 JSON을 그대로 신뢰한다.
- Studio 평가 요약에는 골드 청크 인용 여부 지표가 없어 출처 정밀도가 `N/A`다. 골드 인용 기반 정밀도는
  한국어 검색 감사 보고서(`studio_korean_retrieval_audit.py`)의 생성 지표에서 읽는다.
- 지연 시간은 실행 환경에 따라 달라지며 게이트하지 않는다(매니페스트 정책과 동일).
- `docs/examples/eval-ab-compare/`의 일반 실행 예시 수치는 형식을 보여 주기 위한 가상 값이다. 측정값이 아니다.
