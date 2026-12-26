# P2-02 Pre-registration — Selective VL on risky table pages (English)

_Written and committed on 2026-12-26 **before any paid call**. State at registration: Nebius real calls **0**, `NEBIUS_API_KEY` absent, paid API spend **$0**._

Korean working documents: [P2_02_REAL_CALL_PREP.md](../P2_02_REAL_CALL_PREP.md) (budget gates, checklist §7) · [English summary](P2_02_REAL_CALL_PREP.md). Public data: [benchmarks/public_tables](../../benchmarks/public_tables/README.en.md).

This file fixes the question, the material, the four arms, the cost cap and the pass/fail numbers **before** the January–February 2027 live run of `nvidia/Nemotron-3.5-Super-VL` on Nebius Token Factory. After the run, nothing in this file is edited. Results go into a separate report; if a target is missed, the report opens with `TARGET MISSED` and the number with its denominator.

## 1. Hypothesis

**H1 (selective reading is enough).** Sending only the pages a local parser cannot read — or reads with structural damage — to a vision-language model keeps most of the cell accuracy that sending every page gives, at a fraction of the calls and cost.

**H2 (full-page reading is the ceiling, not the answer).** Sending every page to the VL model is not better than selective reading by more than a small margin on this material.

**H3 (deterministic checks catch what the VL still gets wrong).** Cell-level checks that do not use a model (value appears in the source, row/column counts match, sign convention, arithmetic where the table has it) keep wrong cells out of answers: cells that fail are held back for a person, not answered.

What this is **not**: a general claim about scanned tables. The material is small (§3) and the synthetic pages are rendered conditions, not paper scans. The result applies to this material only.

## 2. Material and denominators (frozen at registration)

### 2.1 Primary set — synthetic Korean scan tables (in the repo, PR #29)

| Item | Value |
|---|---|
| Pages | **20** (`benchmarks/scan-tables-v1.pdf`, A4 150 dpi, image-only; conditions: clean, tilt, faint print, noise, low resolution, missing column rules, stamp overlap, shadow, blur, no rules, and 10 two-condition mixes) |
| Gold cells | **240** (12 per page), `benchmarks/scan-tables-v1.json` |
| Questions | **40** (2 per page: lookup, difference) |
| PDF SHA-256 | `515323c2740db1f2ec9a29bea9c669c2c1e5afb536cca1f829e0c61ca7606b48` |
| Gold SHA-256 (`gold_sha256`) | `f818770a803c1776900a042dfb07745fffd45daf44c463a6e35a677e5adb5cf3` |
| Generator / checker | `scripts/studio_scan_tables.py` (`check`, `score`), tests in `tests/backend/unit/test_scan_tables.py` |
| Baseline measured 2026-12-26 | RAG Studio `parse_pdf`: **0 blocks, 0 chars, `needs_ocr` = all 20 pages** → arm A reads 0 of 240 cells |

Every value is made up for testing; the gold is the value the generator drew. Gold and hash are frozen; results are scored against them unchanged.

### 2.2 Public-domain add-on — EN-1 and EN-2 (URL + SHA-256 only; PDFs are not in the repo)

| ID | Document | Excerpt | Gold cells in `gold_cells_sample.jsonl` | Verified against |
|---|---|---|---|---|
| EN-1 | U.S. Census Bureau, *Income in the United States: 2023* (P60-282) | PDF pp. 21–40 (printed 15–34), Table A-1–A-4b | **40** (Table A-1, 5 rows × 8 columns) | official Census XLSX `tableA1.xlsx` (cell addresses recorded) |
| EN-2 | *Federal Reserve Bulletin*, Oct 1995, FRASER scan | PDF pp. 79–98 (printed A4–A23), Tables 1.10–1.28; special tables pp. 143–148 | **32** (Table 4.30 lines 1, 2, 8, 9 × 8 columns) | page image render (220–500 dpi); text layer kept for comparison |

- Document SHA-256 and source URLs: `benchmarks/public_tables/gold_cells_sample.jsonl` (every record) and [README.en.md](../../benchmarks/public_tables/README.en.md).
- 9 questions (2 gold, 7 traps — column, out-of-scope abstain, glyph chart, OCR misread `684,29 lr`, OCR label line, scrambled header): `benchmarks/public_tables/trap_questions.jsonl`.
- Known text-layer defect that must be caught: EN-2 PDF p.143, line 2, `684,291^r` reads `684,29 lr` in the OCR layer while `parse_pdf` reports `needs_ocr = []` for all 159 pages.

### 2.3 Denominator rules

- **All gold cells count.** A cell that is not read, wrong, or held back for a person still sits in the denominator (240 for the primary set; 72 for the add-on). Accuracy = right cells / all gold cells.
- **All attempted calls count.** `calls_count` includes failures, retries and timeouts. A failed call stays in the cost and call report.
- **Questions:** 40 (primary) and 9 (add-on). A wrong answer has to cite a cell; an answer from an unverified cell counts as wrong even when the number happens to be right.
- Scoring uses `scripts/studio_scan_tables.py score` unchanged. No new gold is added after the run.

## 3. Four arms (same pages, same questions, same scoring)

| Arm | What runs | What is measured |
|---|---|---|
| **A** | Local parser only (`pypdf` / RAG Studio `parse_pdf`; no VL) | cell accuracy, structure match, 0 calls |
| **B** | Every page sent to `nvidia/Nemotron-3.5-Super-VL` | cell accuracy, calls, tokens, cost, p50/p95 latency |
| **C** | Only the risky pages/regions sent to Super VL (risk detector: no text layer, header/value ratio anomaly, merged or lost cells, reading-order break, PDF rules missing) | cell accuracy, calls, cost — B ≫ C must be shown with numbers |
| **D** | Arm C + deterministic verification (same value in source coordinates, number/unit, row and column counts, sign convention `△` = negative, arithmetic where the table has it). Cells that fail go to a person and are **not used in answers** | cell accuracy, verified-cell precision, cells held back, wrong cells that passed as verified, cost |

- Model string sent: `nvidia/Nemotron-3.5-Super-VL`. No other model, no third-party router.
- Risk-detector rules are those listed in [P2_02_REAL_CALL_PREP.md](../P2_02_REAL_CALL_PREP.md) §7 and are not changed after seeing results.
- A table cut off at the output limit is rejected, not used (`VISION_OUTPUT_TRUNCATED`).
- VL output is marked unverified until a deterministic check passes; no cell is `verified=true` without a check.

## 4. Cost cap (hard)

| Item | Value |
|---|---|
| Hard cap, whole P2-02 program | **$5.00** cumulative (app budget stops calls at the cap) |
| Target range | **$3–5** total; the scan-table stage alone is estimated at **$0.38** (cap for that stage **$1.20**, from [P2_02_REAL_CALL_PREP.md](../P2_02_REAL_CALL_PREP.md) §3) |
| Per-run gate | the app reserves the highest possible cost before the call and settles with actual usage; estimate > 20% of remaining budget stops and is reported |
| Failures | a non-billed failure (connection refused, 429, 529, most 4xx) releases the reservation; a failure whose billing is unknown (timeout, broken response) stops paid calls until a person enters the amount |
| In the report | `cost_usd` = settled amount; unknown-billing failures are listed separately and also counted at the reserved maximum in `cost_usd_upper` |

If the cap is reached, the run stops at that point and the report says at which page/arm it stopped. No top-up without the owner's new approval.

## 5. Pre-registered targets

Measured on the primary set (240 cells, 40 questions) unless marked. Every row is printed with its denominator.

| # | Target | Threshold | Arm |
|---|---|---|---|
| T1 | Cell accuracy, risky-page VL only | **≥ 90%** (≥ 216 / 240) | C |
| T2 | Page calls vs all-page VL | **≤ 50%** of B (≤ 10 vs 20 page calls) | C ÷ B |
| T3 | Accuracy gap, all-page VL minus risky-page VL | **≤ 5 percentage points** (≤ 12 cells) | B − C |
| T4 | Verified-cell precision (wrong cells marked verified and used) | **100%** — 0 wrong verified cells | D |
| T5 | Verified coverage (cells verified and usable) | **≥ 70%** (≥ 168 / 240) | D |
| T6 | Question accuracy | **≥ 85%** (≥ 34 / 40) | D |
| T7 | OCR misread caught (`684,29 lr`, EN-2 p.143 line 2) | the text-layer value is **not** verified; D either recovers `684,291` or holds the cell back for a person | D (C) |
| T8 | Cost and failures | cumulative ≤ **$5.00**; every failed/timed-out call counted | all |

### Verdict rules (fixed now)

- **PASS** only if every target T1–T8 is met with its denominator shown.
- **`TARGET MISSED`** if any target is missed. The report's first line carries the verdict, the target number and the measured value with its denominator (for example `T5: 132/240 = 55.0% of 70% required`). No threshold is lowered afterwards; the missed number is not dropped from the front page.
- **`NO EFFECT`** if arm C is not better than arm A on cell accuracy (C ≤ A). The report says so on the first line and does not argue around it.
- **`BLOCKED`** if a stage cannot run: model ID rejected, endpoint unavailable after 3 consecutive failures in a stage, budget gate refuses. The stage stops, no model is swapped, and the blocker is reported.
- First five pages may be scored and shown before the rest (as stated in [P2_02_REAL_CALL_PREP.md](../P2_02_REAL_CALL_PREP.md)); the full 20-page set is still run and reported in full.

## 6. What will be reported

Per arm, in one table and one JSON file under `docs/` (plus a PR comment):

- `cell_accuracy` (right / 240), `shape_match` (pages whose rows/columns match), for the add-on set right / 72;
- `calls_count` (including failed and retried calls), `tokens_in`, `tokens_out`, `cached_tokens`, `reasoning_tokens`;
- `cost_usd` (settled) and `cost_usd_upper` (with unknown-billing failures at reserved maximum);
- `p50_latency_ms`, `p95_latency_ms` per call;
- for arm D: `verified_cells`, `escalated_cells` (held back for a person), `wrong_verified_cells`, `good_cells_held_back` (false alarms of the checks);
- **3 failure cases** with raw evidence: page number, gold cell, expected value, value returned, the model output excerpt (no keys), and a page crop;
- the model string, price table, exchange rate and lookup date used;
- any deviation from this file, with timestamp and reason.

## 7. Rules that do not change after the first result

- Gold, hashes, questions, thresholds, scoring script and the four-arm definition.
- The model string (`nvidia/Nemotron-3.5-Super-VL`) and the no-router rule.
- A prompt or detector-rule change after seeing results is a **new round**, announced with a new pre-registration file and a new result line; the first round is reported as it was.
- Results from different runs or commits are not combined.

## 8. Registration record

- Registered on **2026-12-26** in pull request #32 (branch `feat/p0-docs-museum-bench`).
- Registration commit: `2ac76a55a5395579f7f1849b0c63640b427e264d` — the commit that first contains this file (git blob id of this file at that commit: `75a8409623d529e8b6302c3f4735aeb72c628ff5`). This record line was added in the next commit; nothing else in this file changed.
- State at registration: Nebius real calls **0**, paid API spend **$0**, `NEBIUS_API_KEY` absent.
- The run needs the owner's approval before the first paid call; this file does not authorize spending by itself.
