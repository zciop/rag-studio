# Public table-failure benchmark (v1 scaffold)

Korean: [README.md](README.md)

A small, **public-domain** sample of real documents whose tables break local parsers quietly — and the verified gold cells that show what the parsers lost. This is the v1 scaffold: two U.S. federal documents, 72 hand-checked gold cells and 9 questions. It is a sample, not a finished benchmark, and it does not generalize.

**The PDFs are not committed here.** Both are U.S. federal public-domain works; this folder keeps the source URL, SHA-256, excerpt range and license quotation so anyone can fetch the exact bytes. The synthetic scan-table set that the same experiment uses **is** in the repo at [`benchmarks/scan-tables-v1.pdf`](../scan-tables-v1.pdf) (see [Synthetic scan tables](#synthetic-scan-tables-pr-29) below).

## Files

| File | What it holds |
|---|---|
| [`gold_cells_sample.jsonl`](gold_cells_sample.jsonl) | 72 gold cells — 40 from EN-1 (cross-checked against the official Census XLSX) and 32 from EN-2 (verified from the page image). One record per cell |
| [`census_columns/`](census_columns/README.md) | 35 questions on Table A-1 asked to the app itself: raw answers, settings, scorer |
| [`trap_questions.jsonl`](trap_questions.jsonl) | 9 questions — 2 gold, 2 column-confusion, 1 out-of-scope (must abstain), 1 glyph-broken chart, 1 OCR misread (`684,29 lr`), 1 OCR label line, 1 scrambled header |

Every record carries the document URL, SHA-256, page numbers, the text-layer line as extracted, and how the value was verified.

## Documents

| ID | Document | License | Pages | Excerpt used | File | Bytes | SHA-256 |
|---|---|---|---|---:|---|---|---:|---|
| **EN-1** | U.S. Census Bureau, *Income in the United States: 2023*, Current Population Reports P60-282 (issued September 2024) | U.S. federal public domain (17 U.S.C. §105) | 59 | PDF pp. 21–40 = printed pp. 15–34, Table A-1 to Table A-4b | [p60-282.pdf](https://www2.census.gov/library/publications/2024/demo/p60-282.pdf) · [page](https://www.census.gov/data/tables/2024/demo/income-poverty/p60-282.html) | 1,890,167 | `e6cf145cb10b5d037f5e77fa199d2e558bfe24f76273f385e9767c2eabba1cbf` |
| **EN-2** | Board of Governors of the Federal Reserve System, *Federal Reserve Bulletin*, Vol. 81, No. 10 (October 1995), FRASER scan (ABBYY FineReader 10 text layer) | U.S. federal public domain (Federal Reserve Board disclaimer; FRASER FAQ) | 159 | PDF pp. 79–98 = printed pp. A4–A23, Tables 1.10–1.28; special tables PDF pp. 143–148 = A68–A73 | [frb_101995.pdf](https://fraser.stlouisfed.org/files/docs/publications/FRB/1990s/frb_101995.pdf) · [page](https://fraser.stlouisfed.org/title/federal-reserve-bulletin-62/october-1995-20880) | 23,575,456 | `a2490a269a7437d4a8aaf5313cf34997b4373f77195e5df0d7c611aa37efa3ed` |

### License quotations

- **EN-1** — U.S. Census Bureau: “Copyright protection is not available for any work of the United States Government (Title 17 U.S.C., Section 105). Thus, you are free to reproduce census materials as you see fit. We would ask, however, that you cite the Census Bureau as the source.” (Census Bureau, TIGER/Line Technical Documentation, Ch. 1 §1.2)
- **EN-2** — Federal Reserve Board: “Unless otherwise indicated, information on Board's website is in the public domain and may be copied and distributed without permission. Please cite to the Board as the source of the information.” FRASER FAQ: “Most FRASER documents are in the public domain and are free of any copyright restrictions.”

Citations: U.S. Census Bureau, *Income in the United States: 2023*, Current Population Reports P60-282 (2024). · Board of Governors of the Federal Reserve System, *Federal Reserve Bulletin*, Vol. 81, No. 10 (October 1995).

> EN-2 note: the cover and statistical pages say **October 1995**, while some article running heads in the same scan read “September 1995”. We cite the issue as October 1995 (file name, cover, FRASER item 20880) and record the mismatch rather than hide it.

### Official XLSX cross-check (EN-1)

`Table A-1` is republished by the Census Bureau as an XLSX, so EN-1 gold cells are checked against the publisher's own file, not against our reading of the PDF.

| File | URL | SHA-256 |
|---|---|---|
| `tableA1.xlsx` | https://www2.census.gov/programs-surveys/demo/tables/p60/282/tableA1.xlsx | `df2e4f8b57cd1ba4d8a4ab0c1d44bc1e2fa05be48ac7dd890d6a200ab6a55596` |

- Each EN-1 record has `cross_check.cell` (e.g. `F11`) and `cross_check.match: true`.
- The XLSX stores significance without the asterisk (`4`), while the PDF prints `*4.0`; the record keeps the printed string (`printed`) and `significant_90` separately.

## What the local parser sees (measured 2026-12-26)

Tools: `pypdf 6.21.4`, `pdfplumber 0.11.11`, `pymupdf (fitz) 2.1`, and RAG Studio `parse_pdf()` (`backend/src/rag_studio/adapters/parsers.py`). No paid calls, no network beyond the file downloads.

| Check | EN-1 (P60-282) | EN-2 (FRB Oct 1995) |
|---|---|---|
| `pypdf` text | 255,369 chars, 0 zero-char pages | 684,388 chars, 0 zero-char pages |
| RAG Studio `parse_pdf` | 63 blocks · 252,843 chars · `needs_ocr = []` | 159 blocks · 671,245 chars · **`needs_ocr = []`** |
| Text layer | text PDF, merged headers | scan + OCR on every page, 0 vector drawings |
| Real breakage | Table A-1 header split into 15 lines before the first data row; chart labels come out as glyph names (`/two.tab/zero.tab/two.tab/three.tab`) on 5 pages | `684,291` → **`684,29 lr`** (PDF p.143); header order scrambled (PDF p.89); values pushed into row-label lines (pp. 143); `206. 9`, `3,7283` (p.93) |
| `pdfplumber.extract_tables()` | 1 table on p.21, but merged-cell rows bunch together | **0 tables** on PDF pp. 89, 93, 143 (0 lines, 0 rects — nothing to find) |

## The `684,29 lr` case (EN-2, PDF p.143, printed A68)

- Table 4.30, line 2 `Claims on nonrelated parties`, All states · Total including IBFs.
- **Page image:** `684,291` with footnote `r` (revised).
- **Text layer (`pypdf`):** `2 Claims on nonrelated parties 684,29 lr 186,164' 515,903 150,021 72,710 17,511 63,900 13,090`.
- RAG Studio `parse_pdf` reports `needs_ocr = []` for all 159 pages, because every page carries an OCR text layer. The misread string is indexed as clean text; read as a number it is 1,000× too small.
- `gold_cells_sample.jsonl` → `EN-2/4.30/L2/c1` (`printed: "684,291^r"`, `text_layer_value: "684,29 lr"`, `text_layer_match: false`).
- `trap_questions.jsonl` → `EN-2-T1`.

## Synthetic scan tables (PR #29)

The same experiment uses a **synthetic** set of 20 Korean table pages that exist only as images (no text layer), built and frozen on 2026-12-26 in PR #29. It lives in the repo because we made it:

| File | What it is | SHA-256 |
|---|---|---|
| [`benchmarks/scan-tables-v1.pdf`](../scan-tables-v1.pdf) | 20 pages (A4 150 dpi, image-only), each a table under a different condition: clean, tilted, faint print, noise, low resolution, missing column rules, stamp overlap, shadow, blur, no rules, plus combinations | `515323c2740db1f2ec9a29bea9c669c2c1e5afb536cca1f829e0c61ca7606b48` |
| [`benchmarks/scan-tables-v1.json`](../scan-tables-v1.json) | Gold: **20 pages · 240 cells · 40 questions** (2 per page: lookup, difference), conditions, hashes | `gold_sha256 f818770a803c1776900a042dfb07745fffd45daf44c463a6e35a677e5adb5cf3` |
| [`scripts/studio_scan_tables.py`](../../scripts/studio_scan_tables.py) | Generator, hash check and scorer (`check`, `score`) | — |
| [`tests/backend/unit/test_scan_tables.py`](../../tests/backend/unit/test_scan_tables.py) | Tests: 20 pages, 240 cells, 2 questions per page; scorer behaviour | — |

- Every value is made up for testing; the gold is the value the generator drew. The gold was frozen before any model saw it and is not changed after results.
- Measured 2026-12-26: RAG Studio `parse_pdf` on the PDF → **0 blocks · 0 chars · `needs_ocr` = all 20 pages**. A text-only parser reads 0 of 240 cells; **no VL call has been made yet (0 calls)**.
- The four-arm experiment (A local parser · B every page to Super VL · C risky pages only · D C + deterministic verification) is pre-registered in [`docs/en/P2_02_PREREGISTRATION.md`](../../docs/en/P2_02_PREREGISTRATION.md); the checklist is §7 of [`docs/P2_02_REAL_CALL_PREP.md`](../../docs/P2_02_REAL_CALL_PREP.md).
- Limit: these are rendered conditions, not real paper scans (tilt, blur, noise, low resolution, stamps), and all pages are Korean. Results on this set do not prove behaviour on real scans.

## Reproduce

```bash
# 1. Fetch the exact bytes (not committed here)
curl -sL -o p60-282.pdf    https://www2.census.gov/library/publications/2024/demo/p60-282.pdf
curl -sL -o tableA1.xlsx   https://www2.census.gov/programs-surveys/demo/tables/p60/282/tableA1.xlsx
curl -sL -o frb_101995.pdf https://fraser.stlouisfed.org/files/docs/publications/FRB/1990s/frb_101995.pdf
sha256sum p60-282.pdf tableA1.xlsx frb_101995.pdf
# e6cf145c…eabba1cbf  p60-282.pdf
# df2e4f8b…ab6a55596  tableA1.xlsx
# a2490a26…37efa3ed  frb_101995.pdf

# 2. Check the synthetic set's frozen hashes
uv run python scripts/studio_scan_tables.py check

# 3. What the local parser reports (no model, no network)
python - <<'PY'
from pypdf import PdfReader
r = PdfReader("frb_101995.pdf")
t = r.pages[142].extract_text()
print([l for l in t.splitlines() if "Claims on nonrelated" in l][0])
# 2 Claims on nonrelated parties 684,29 lr 186,164' 515,903 150,021 72,710 17,511 63,900 13,090
PY
```

- Reading the page image needs a renderer (e.g. `pymupdf` at ≥200 dpi). The values marked “verified_by page image” were read from a rendered page on 2026-12-26.
- The `gold_cells_sample.jsonl` / `trap_questions.jsonl` values were checked against the text layer with `pypdf 6.21.4`; `pypdf` versions may change spacing in the extracted text, so compare numbers, not whitespace.

## Limits (read before quoting)

- **Two documents, 72 cells, 9 questions.** This is a sample to show the failure shapes, not a statistically meaningful benchmark.
- **Self-authored gold.** EN-1 is checked against the Census Bureau's own XLSX; EN-2 has no official machine-readable table, so its gold was read from the page image by us. The `684,291` cell, the clearest case, reads unambiguously at 500 dpi, but no outside reviewer has checked the EN-2 cells.
- **EN-2 excerpt range vs. what was checked.** The excerpt range is PDF pp. 79–98; the specific verified pages in this sample are PDF pp. 89, 93 and 143 (printed A14, A18, A68).
- **EN-1 charts.** PDF p.16 (Figure 6) is a chart, not a table; it is included because it breaks in a different way (glyph names).
- **No VL result exists yet.** Anything about Nemotron VL recovery on these pages is a plan, not a measurement.
