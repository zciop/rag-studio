# 공개 표 실패 벤치마크 (v1 스캐폴드)

English: [README.en.md](README.en.md)

로컬 파서가 조용히 망가뜨리는 실제 공개 표 문서와, 파서가 잃어버린 값을 보여 주는 검증된 골드 셀의 작은 **공공도메인** 표본입니다. v1 스캐폴드로, 미국 연방 문서 2종 · 골드 셀 72개 · 질문 9개입니다. 완성된 벤치마크가 아니며 일반화할 수 없습니다.

**PDF 원본은 저장소에 넣지 않았습니다.** 두 문서 모두 미국 연방 공공도메인이지만, 이 폴더에는 출처 URL·SHA-256·발췌 범위·라이선스 인용문만 두어 누구나 같은 바이트를 내려받아 재현할 수 있게 했습니다. 같은 실험에 쓰는 합성 스캔 표 20쪽은 우리가 만든 자료라 저장소에 있습니다([합성 스캔 표](#합성-스캔-표-pr-29)).

## 파일

| 파일 | 내용 |
|---|---|
| [`gold_cells_sample.jsonl`](gold_cells_sample.jsonl) | 골드 셀 72개 — EN-1 40개(공식 Census XLSX와 교차검증), EN-2 32개(쪽 이미지에서 확인). 셀 1개 = 1줄 |
| [`census_columns/`](census_columns/README.md) | 35 questions on Table A-1 asked to the app itself: raw answers, settings, scorer |
| [`trap_questions.jsonl`](trap_questions.jsonl) | 질문 9개 — 골드 2, 열 혼동 2, 범위 밖(기권해야 함) 1, 글리프 깨진 그림 1, OCR 오식(`684,29 lr`) 1, OCR 행 라벨 줄 1, 헤더 순서 뒤섞임 1 |

모든 줄에는 문서 URL·SHA-256·쪽 번호·텍스트 층 추출 원문·검증 방법이 들어 있습니다.

## 문서

| ID | 문서 | 라이선스 | 쪽수 | 발췌 범위 | 파일 | 바이트 | SHA-256 |
|---|---|---|---|---:|---|---|---:|---|
| **EN-1** | U.S. Census Bureau, *Income in the United States: 2023*, Current Population Reports P60-282 (2024년 9월 발간) | 미국 연방 공공도메인 (17 U.S.C. §105) | 59 | PDF 21~40쪽 = 인쇄 15~34쪽, Table A-1~A-4b | [p60-282.pdf](https://www2.census.gov/library/publications/2024/demo/p60-282.pdf) · [페이지](https://www.census.gov/data/tables/2024/demo/income-poverty/p60-282.html) | 1,890,167 | `e6cf145cb10b5d037f5e77fa199d2e558bfe24f76273f385e9767c2eabba1cbf` |
| **EN-2** | Board of Governors of the Federal Reserve System, *Federal Reserve Bulletin*, Vol. 81, No. 10 (1995년 10월), FRASER 스캔본(ABBYY FineReader 10 텍스트 층) | 미국 연방 공공도메인 (Federal Reserve Board 고지문, FRASER FAQ) | 159 | PDF 79~98쪽 = 인쇄 A4~A23, Tables 1.10~1.28 · 특수표 PDF 143~148쪽 = A68~A73 | [frb_101995.pdf](https://fraser.stlouisfed.org/files/docs/publications/FRB/1990s/frb_101995.pdf) · [페이지](https://fraser.stlouisfed.org/title/federal-reserve-bulletin-62/october-1995-20880) | 23,575,456 | `a2490a269a7437d4a8aaf5313cf34997b4373f77195e5df0d7c611aa37efa3ed` |

### 라이선스 인용문

- **EN-1** — U.S. Census Bureau: “Copyright protection is not available for any work of the United States Government (Title 17 U.S.C., Section 105). Thus, you are free to reproduce census materials as you see fit. We would ask, however, that you cite the Census Bureau as the source.” (Census Bureau, TIGER/Line Technical Documentation, Ch. 1 §1.2)
- **EN-2** — Federal Reserve Board: “Unless otherwise indicated, information on Board's website is in the public domain and may be copied and distributed without permission. Please cite to the Board as the source of the information.” FRASER FAQ: “Most FRASER documents are in the public domain and are free of any copyright restrictions.”

인용: U.S. Census Bureau, *Income in the United States: 2023*, Current Population Reports P60-282 (2024). · Board of Governors of the Federal Reserve System, *Federal Reserve Bulletin*, Vol. 81, No. 10 (October 1995).

> EN-2 주의: 표지와 통계 쪽은 **October 1995**인데, 같은 스캔본의 일부 기사 러닝헤더는 “September 1995”로 찍혀 있습니다. 파일명·표지·FRASER 항목(20880) 기준 October 1995로 인용하고, 이 불일치는 숨기지 않고 적어 둡니다.

### 공식 XLSX 교차검증 (EN-1)

`Table A-1`은 Census Bureau가 XLSX로도 배포하므로, EN-1 골드 셀은 우리 판독이 아니라 배포 기관의 파일과 대조했습니다.

| 파일 | URL | SHA-256 |
|---|---|---|
| `tableA1.xlsx` | https://www2.census.gov/programs-surveys/demo/tables/p60/282/tableA1.xlsx | `df2e4f8b57cd1ba4d8a4ab0c1d44bc1e2fa05be48ac7dd890d6a200ab6a55596` |

- EN-1 줄마다 `cross_check.cell`(예: `F11`)과 `cross_check.match: true`가 있습니다.
- XLSX에는 유의성 별표가 숫자값으로 없습니다(`4`). PDF에는 `*4.0`으로 찍히므로, `printed`(찍힌 문자열)와 `significant_90`을 나눠 기록했습니다.

## 로컬 파서가 본 것 (2026-12-26 실측)

도구: `pypdf 6.21.4`, `pdfplumber 0.11.11`, `pymupdf (fitz) 2.1`, RAG Studio `parse_pdf()`(`backend/src/rag_studio/adapters/parsers.py`). 유료 호출 0회, 파일 다운로드 밖의 외부 요청 없음.

| 확인 | EN-1 (P60-282) | EN-2 (FRB 1995년 10월) |
|---|---|---|
| `pypdf` 글자 수 | 255,369자, 0자 쪽 0 | 684,388자, 0자 쪽 0 |
| RAG Studio `parse_pdf` | blocks 63 · 252,843자 · `needs_ocr = []` | blocks 159 · 671,245자 · **`needs_ocr = []`** |
| 문서 성격 | 텍스트 PDF, 병합 헤더 | 전 쪽 스캔 이미지 + OCR 텍스트 층, 벡터 그리기 0 |
| 실제로 깨지는 곳 | Table A-1 헤더가 첫 데이터 행 앞에서 15줄로 분해 · 그림 라벨이 글리프 이름(`/two.tab/zero.tab/two.tab/three.tab`)으로 나오는 쪽 5쪽 | `684,291` → **`684,29 lr`**(PDF 143쪽) · 헤더 순서 뒤섞임(89쪽) · 값이 행 라벨 줄에 끼어듦(143쪽) · `206. 9`, `3,7283`(93쪽) |
| `pdfplumber.extract_tables()` | 21쪽에서 표 1개를 잡지만, 병합 셀 여러 행 값이 한 셀에 뭉침 | PDF 89·93·143쪽 모두 **표 0개** (선 0 · 사각형 0 — 찾을 규칙선이 없음) |

## `684,29 lr` 사례 (EN-2, PDF 143쪽 = 인쇄 A68)

- Table 4.30, 2번 줄 `Claims on nonrelated parties`, All states · Total including IBFs.
- **쪽 이미지:** `684,291`, 각주 `r`(revised).
- **텍스트 층(`pypdf`):** `2 Claims on nonrelated parties 684,29 lr 186,164' 515,903 150,021 72,710 17,511 63,900 13,090`.
- RAG Studio `parse_pdf`는 159쪽 모두 `needs_ocr = []`로 판정합니다. 모든 쪽에 OCR 텍스트 층이 있기 때문입니다. OCR 오식이 깨끗한 텍스트로 색인되고, 숫자로 읽으면 1,000분의 1 크기가 됩니다.
- `gold_cells_sample.jsonl` → `EN-2/4.30/L2/c1` (`printed: "684,291^r"`, `text_layer_value: "684,29 lr"`, `text_layer_match: false`).
- `trap_questions.jsonl` → `EN-2-T1`.

## 합성 스캔 표 (PR #29)

같은 실험에는 글자 층 없이 그림만 있는 합성 한국어 표 20쪽을 씁니다. 2026-12-26 PR #29에서 만들어 해시로 고정했고, 우리가 만든 자료라 저장소에 들어 있습니다.

| 파일 | 내용 | SHA-256 |
|---|---|---|
| [`benchmarks/scan-tables-v1.pdf`](../scan-tables-v1.pdf) | 20쪽(A4 150 dpi, 이미지만). 쪽마다 다른 상태: 깨끗함, 기울어짐, 흐린 인쇄, 잡음, 낮은 해상도, 세로선 없음, 도장 겹침, 그림자, 번짐, 선 없음 및 조합 | `515323c2740db1f2ec9a29bea9c669c2c1e5afb536cca1f829e0c61ca7606b48` |
| [`benchmarks/scan-tables-v1.json`](../scan-tables-v1.json) | 골드: **20쪽 · 240칸 · 40문항**(쪽마다 2문항: 조회, 차이), 상태, 해시 | `gold_sha256 f818770a803c1776900a042dfb07745fffd45daf44c463a6e35a677e5adb5cf3` |
| [`scripts/studio_scan_tables.py`](../../scripts/studio_scan_tables.py) | 생성기·해시 확인·채점기(`check`, `score`) | — |
| [`tests/backend/unit/test_scan_tables.py`](../../tests/backend/unit/test_scan_tables.py) | 시험: 20쪽·240칸·쪽마다 2문항, 채점기 동작 | — |

- 값은 모두 시험용으로 지어냈고, 정답은 생성기가 그린 값 그대로입니다. 어떤 모델 결과도 보기 전에 해시로 동결했고 결과를 보고 바꾸지 않습니다.
- 2026-12-26 실측: 이 PDF에 RAG Studio `parse_pdf` → **blocks 0 · 0자 · `needs_ocr` 20쪽 전체**. 텍스트만 쓰는 파서는 240칸 중 0칸을 읽습니다. **VL 호출은 아직 0회**입니다.
- 4군 실험(A 로컬 파서 · B 모든 쪽 Super VL · C 위험 쪽만 VL · D C + 결정론 검증)은 [`docs/en/P2_02_PREREGISTRATION.md`](../../docs/en/P2_02_PREREGISTRATION.md)에 사전 등록했고, 체크리스트는 [`docs/P2_02_REAL_CALL_PREP.md`](../../docs/P2_02_REAL_CALL_PREP.md) §7에 있습니다.
- 한계: 종이를 실제로 스캔한 것이 아니라 기울기·흐림·잡음·낮은 해상도·도장 같은 상태를 흉내 낸 그림이고, 모든 쪽이 한국어입니다. 이 세트의 결과가 실제 스캔에서 같다고 주장하지 않습니다.

## 재현

```bash
# 1. 같은 바이트를 내려받는다 (저장소에는 없음)
curl -sL -o p60-282.pdf    https://www2.census.gov/library/publications/2024/demo/p60-282.pdf
curl -sL -o tableA1.xlsx   https://www2.census.gov/programs-surveys/demo/tables/p60/282/tableA1.xlsx
curl -sL -o frb_101995.pdf https://fraser.stlouisfed.org/files/docs/publications/FRB/1990s/frb_101995.pdf
sha256sum p60-282.pdf tableA1.xlsx frb_101995.pdf
# e6cf145c…eabba1cbf  p60-282.pdf
# df2e4f8b…ab6a55596  tableA1.xlsx
# a2490a26…37efa3ed  frb_101995.pdf

# 2. 합성 세트의 고정 해시 확인
uv run python scripts/studio_scan_tables.py check

# 3. 로컬 파서가 보고하는 값 (모델·네트워크 없음)
python - <<'PY'
from pypdf import PdfReader
r = PdfReader("frb_101995.pdf")
t = r.pages[142].extract_text()
print([l for l in t.splitlines() if "Claims on nonrelated" in l][0])
# 2 Claims on nonrelated parties 684,29 lr 186,164' 515,903 150,021 72,710 17,511 63,900 13,090
PY
```

- 쪽 이미지를 읽으려면 렌더러(예: `pymupdf`, 200 dpi 이상)가 필요합니다. `verified_by: page image`로 표시한 값은 2026-12-26에 렌더한 쪽 이미지에서 직접 읽었습니다.
- `gold_cells_sample.jsonl`·`trap_questions.jsonl`의 값은 `pypdf 6.21.4` 텍스트 층과 대조했습니다. `pypdf` 버전이 다르면 공백이 달라질 수 있으니 숫자로 비교하면 됩니다.

## 한계 (인용 전에 읽어 주세요)

- **문서 2종 · 셀 72개 · 질문 9개.** 실패 양상을 보여 주는 표본이며 통계적으로 의미 있는 벤치마크가 아닙니다.
- **우리가 만든 골드.** EN-1은 Census Bureau가 배포한 XLSX와 대조했지만, EN-2는 공식 기계 판독 표가 없어 우리가 쪽 이미지에서 읽었습니다. 가장 분명한 `684,291`은 500 dpi에서도 한 가지로만 읽히지만, EN-2 셀 전체를 외부 검토자가 확인한 것은 아닙니다.
- **발췌 범위와 확인한 쪽.** EN-2 발췌 범위는 PDF 79~98쪽이지만, 이 표본에서 실제로 확인한 쪽은 PDF 89·93·143쪽(인쇄 A14·A18·A68)입니다.
- **EN-1 그림.** PDF 16쪽(Figure 6)은 표가 아니라 그림이지만, 다른 방식으로 깨지기 때문에(글리프 이름) 포함했습니다.
- **VL 결과는 아직 없습니다.** 이 쪽들에 대한 Nemotron VL 복구는 계획이며 실측이 아닙니다.
