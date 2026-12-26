# P2-01 Unified free benchmark (English)

_Translation of [the Korean document](../P2_01_BENCHMARK.md), which is the record. Measured 2026-12-24 (UTC) at commit `c61f014`. Paid API calls: 0._

**We did not meet every goal, so this is not declared a success.** Citation location passed. Correct facts, unsupported answers and auto-improvement did not.

| Kind | What it covers |
|---|---|
| **Actually run** | Public data uploaded through the Studio API, then retrieval, answers, table arithmetic, chart answers and auto-optimization with local models only (E5, BGE, Ollama) |
| **Mock** | The provider in the over-budget test |
| **Not measured here** | Paid API answers, and the datasets listed at the end |

## Rules

- The goals and the ten planted problems were written in the code before measuring (`GOALS` and `FAILURES` in `scripts/studio_benchmark.py`) and not changed afterwards.
- If one goal is missed the summary ends with `success: false`. A missing part or a model error is `BLOCKED`, not a pass.
- Results from different commits are never combined. Result files keep question IDs and hashes, not questions or source text.
- Samples are drawn in hash order with the seed `p2-01`.

| Group | Data | Questions | What is measured |
|---|---|---|---|
| Korean | KorQuAD 1.0 | 300 + 100 without an answer | Retrieval, correct facts, citation location, unsupported answers |
| English | SQuAD 2.0 | 300 + 100 without an answer + 100 traps | Same |
| Cross-lingual | Belebele | 100 Korean→English, 100 English→Korean | Retrieval |
| Conversation | MT-RAG (1,000 documents) | 100 | Retrieval that needs earlier turns |
| Tables | TAT-QA 60, FinQA 40 | 100 | Correct facts, arithmetic engine |
| Charts | ChartQA | 100 | Answers of a local image model |
| Auto-improvement | KorQuAD, SQuAD, Belebele from above | 10 planted problems | Improvement on questions kept apart from the final test |

That is 1,400 distinct questions from 7 public datasets. Questions "without an answer" come from articles that were not uploaded. "Trap" questions are SQuAD 2.0 questions written to look like an uploaded article answers them.

An answer counts as correct when it contains the expected expression. Citation location checks that the quoted text equals the uploaded text at that position. Neither proves that the citation supports the answer.

## Goals

| Goal | Result | Verdict |
|---|---|---|
| Citation location 100% | 1,855/1,855 extractive, 71/71 with the 1.5B model | **PASS** |
| Correct facts ≥ 90% | Baseline: Korean 256/300 (85%), English 241/300 (80%), tables 23 to 27/100 | **FAIL** |
| Unsupported answers ≤ 2% | Candidate: Korean 5/100, English 89/200 (10/100 not in corpus, 79/100 traps) | **FAIL** |
| Auto-improvement ≥ 70% | 6/10 | **FAIL** |
| Required regressions 0 | 0 rankings got worse in the protected regression and RETECO runs | **PASS** |
| Budget overruns 0 | Checked with a mock provider | **PASS** |
| Local 7B answers | All 60 Korean and 19 of 80 English questions passed the 60-second limit | **BLOCKED** (CPU) |

## Results

Measured on a GitHub Linux runner (4 cores, 16 GB). Times are rough. "Baseline" is what a new project gets (keyword search). "Candidate" adds multilingual E5 search and raises the refusal threshold to 0.5.

| Korean | Recall@5 | nDCG@10 | Correct facts | Citation location | Answered, not in corpus | p50 / p95 |
|---|---|---|---|---|---|---|
| Baseline (extractive) | .987 | .966 | 256/300 | 417/417 | 17/100 | 28 / 34 ms |
| Candidate (extractive) | .990 | .965 | 241/300 | 347/347 | 5/100 | 46 / 57 ms |
| Candidate + qwen2.5 1.5B | 1.000 | .960 | 12/40 | 25/25 | 6/20 | 21.5 / 27.7 s |
| Candidate + qwen2.5 7B | 1.000 | .960 | not measured | not measured | not measured | over 60 s |

| English | Recall@5 | nDCG@10 | Correct facts | Citation location | Answered, not in corpus · trap | p50 / p95 |
|---|---|---|---|---|---|---|
| Baseline (extractive) | .953 | .915 | 241/300 | 605/605 | 19/100 · 86/100 | 5.5 / 7.8 ms |
| Candidate (extractive) | .980 | .943 | 222/300 | 486/486 | 10/100 · 79/100 | 15.5 / 22 ms |
| Candidate + qwen2.5 1.5B | .975 | .955 | 20/40 | 46/46 | 9/20 · 13/20 | 12.5 / 15.1 s |
| Candidate + qwen2.5 7B | .975 | .955 | 21/40 (9 timeouts) | 32/32 | 0/17 · 6/13 (10 timeouts) | 53.3 / 59.3 s |

The candidate answers fewer unsupported questions but also refuses more answerable ones, so the default was not changed. Reader Gate, added later, targets exactly this: see [P2-01B](P2_01B_READER_GATE.md).

| Cross-lingual (100 each) | Korean→English Recall@5 | nDCG@10 | English→Korean Recall@5 | nDCG@10 |
|---|---|---|---|---|
| Baseline | .07 | .061 | .15 | .126 |
| E5 | .74 | .663 | .82 | .738 |
| BGE-M3 | .97 | .892 | .93 | .894 |
| BGE-M3 + reranking | .97 | .928 | .94 | .920 |

- **Conversation (100):** nDCG@10 .656. Adding earlier questions changed nothing, because the rule never triggered on this data. Questions rewritten by people reach .701.
- **Tables (100):** correct facts 27/100 baseline, 23/100 candidate. Only 2 of 63 questions that need arithmetic were right. When given the right formula, the arithmetic engine got 54/54.
- **Charts (100, qwen2.5vl:3b):** the expected answer appears in 76/100. That model has a non-commercial research license and is not shipped.
- **Auto-improvement: 6/10.** The first run got 4/10 and exposed a product bug: similar candidates used up every trial slot. After the fix the same questions were measured again, which is a limitation.

## Measured again after quality work (December 26, 2026)

The tables above stay as the first record. Goals and scoring did not change, and the new questions were fixed before the run (`benchmarks/quality-questions-v1.json`).

| Goal | First run | Now, same questions | Now, new questions | Verdict on new questions |
|---|---|---|---|---|
| Table facts ≥ 90% | 27/100 | 49/100 | 86/200 (43.0%) | **FAIL** |
| English facts ≥ 90%, Reader Gate on | 267/300 | not run | 278/300 (92.7%) | PASS |
| English unsupported ≤ 2%, Reader Gate on | 13/200 | not run | 11/200 (5.5%) | **FAIL** |
| Auto-improvement ≥ 70% | 6/10 | 7/10 | 7/10 | PASS |

- **Table calculation** is a new answer setting, off by default. It reads the question with rules, picks cells and shows the formula and cell addresses. It uses no model. 42 of its 94 calculated answers were still wrong, almost always because it picked a similar table from another company; the screen names other documents that match equally well.
- **Why 90% is out of reach here:** the public questions do not name the company, and only 136 of the 200 new questions have all their numbers inside the table. The rest need the report text.
- **Auto-improvement** now re-measures the real response time before using the one-time final questions, and tries the answer settings once more after a gain. The second change came after seeing 6/10 on the first new questions, so those were removed and new ones drawn, except for the two cross-lingual cases where too few questions were left.

## Data not used

FinanceBench (no license file found), DocVQA (needs an account and accepted terms), SpreadsheetBench (edits sheets; this product is read-only), MIRACL (1.48 million Korean passages do not fit a CPU runner), MLDR (license and size not confirmed).

## Run it again

Run the `Studio unified free benchmark` workflow. The Korean document has the local commands.
