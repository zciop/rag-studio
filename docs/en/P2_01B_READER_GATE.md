# P2-01B Reader Gate (English)

_Translation of the main parts of [the Korean document](../P2_01B_READER_GATE.md), which is the record. Scored 2026-12-25 (UTC). Paid API calls: 0._

**What it is.** A small local reading model looks at the question and the retrieved passages before the answer is written. If its score is below a fixed threshold, RAG Studio refuses to answer. If it is above, the sentence the model points to is added to the extractive answer.

**In the product.** `reader_gate` (`off`, `ko`, `en`) and `reader_threshold` are settings of the answer node. Playground, evaluation, the Builder and exported packages run the same code (`runtime/answering.py`). It is off by default, and the models are installed from Settings.

## Result

The gate is the only difference between the two columns. Both use hybrid retrieval (BM25 + multilingual E5) and the same extractive settings (`min_overlap 0.5`). Seed `p2-01`, 300 answerable and 100 not-in-corpus questions per language, plus 100 English trap questions.

| Gate off → on | Korean | English |
|---|---|---|
| Answered a question that is not in the corpus | 5/100 → **1/100** | 10/100 → **5/100** |
| Answered a trap question | no such data in KorQuAD | 79/100 → **8/100** |
| Answer contains the correct fact | 241/300 (80.3%) → **278/300 (92.7%)** | 222/300 (74.0%) → **266/300 (88.7%)** |
| Refused a question it could have answered | 25/300 (8.3%) → **11/300 (3.7%)** | 52/300 (17.3%) → **27/300 (9.0%)** |

### Measured again through the product (2026-12-26)

The table above is a re-score. This one asks the product's own question API with real local models and changes only the `reader_gate` setting. No errors, every citation location matched, 0 paid calls.

| Gate off → on | Korean, P2-01 questions | Korean, new questions | English, P2-01 questions | English, new questions |
|---|---|---|---|---|
| Answered, not in corpus | 5/100 → 1/100 | 9/100 → 4/100 | 10/100 → 5/100 | 8/100 → 3/100 |
| Answered a trap question | — | — | 79/100 → 8/100 | 71/100 → 11/100 |
| Correct fact | 241/300 → 288/300 (96.0%) | 244/300 → 280/300 (93.3%) | 222/300 → 267/300 (89.0%) | 223/300 → 263/300 (87.7%) |
| Refused, answerable | 25/300 → 9/300 | 31/300 → 17/300 | 52/300 → 27/300 | 53/300 → 33/300 |
| Median time, by runner | 29–67 ms → 1.3–4.0 s | 44–51 ms → 1.9–2.3 s | 5–17 ms → 1.1–3.0 s | 8–16 ms → 1.8–2.9 s |

- The **new questions** (900) exclude every question used to pick the thresholds or in P2-01. Their IDs, the thresholds and the goals were committed before the run (`benchmarks/reader-gate-new-questions-v1.json`, commit `e92d99b`). The public sets are small, so some paragraphs repeat (265 of 400 in Korean, 196 of 400 in English).
- With the gate off, the P2-01 results match the December 24 run exactly. With it on, they are close to the re-score. Korean correct facts came out 10 higher; we did not trace why.
- Some gated answers insert only the phrase the model pointed to instead of a whole sentence. The text is cut from the source unchanged, but it can look short.

Against the keyword-search default, retrieval and the refusal threshold change as well, so the numbers below do not isolate the gate.

| Keyword default (`min_overlap 0.34`) | Korean | English |
|---|---|---|
| Not in corpus · trap | 17/100 | 19/100 · 86/100 |
| Correct fact | 256/300 (85.3%) | 241/300 (80.3%) |
| Refused, answerable | 10/300 (3.3%) | 28/300 (9.3%) |

## Goals

The goals in the code before measuring were correct facts ≥ 90% and unsupported answers ≤ 2% (`GOALS` in `scripts/studio_benchmark.py`).

| Original goal | Korean, new questions | English, new questions | Korean, P2-01 | English, P2-01 |
|---|---|---|---|---|
| Correct facts ≥ 90% | 93.3%, **met** | 87.7%, **missed** | 96.0%, **met** | 89.0%, **missed** |
| Unsupported answers ≤ 2% | 4/100, **missed** | 14/200 = 7%, **missed** | 1/100, **met** | 13/200 = 6.5%, **missed** |

On new questions neither language meets both goals.

An earlier version of this document listed easier working goals for English (≥ 88% and ≤ 10/100 traps) and called them "pre-registered". They first appear in the same commit as the results, so that wording was wrong and has been removed.

## How the numbers were made

- A CI run (`51736124008`, branch `exp/reader-probe`, commit `a16d0c3`) logged the scores of each model for every question and passage. The scores were decoded and scored again offline. No model was run again for this table.
- The offline scorer first reproduced the P2-01 baseline and candidate numbers exactly.
- The question score is the highest score among the five retrieved passages.
- The raw logs are not in the repository.

## Models and thresholds

| Language | Gate | Threshold | Sentence model | Size |
|---|---|---|---|---|
| Korean | `onnx-community/bge-reranker-v2-m3-ONNX` (q8), logit | ≥ 1.026 | `onnx-community/mdeberta-v3-base-squad2-ONNX` (fp32) | 571 MB + 1.15 GB |
| English | `holisticon/deberta-v3-large-squad2-onnx` (fp32), span minus null | ≥ 6.33 (on the combined score below) | same model | 1.74 GB + 571 MB |

The threshold is the lowest one that keeps unsupported answers under 80% of the working goal on a separate tuning split (different questions and different articles).

| English threshold | Not in corpus · trap | Refused, answerable | Correct fact |
|---|---|---|---|
| 4.42 | 8/100 · 12/100 | 7.7% | 89.7% |
| 5.24 | 7/100 · 10/100 | 8.7% | 89.0% |
| **6.33** | 5/100 · 8/100 | 9.0% | 88.7% |
| 7.37 | 5/100 · 6/100 | 10.3% | 87.3% |
| 9.15 | 4/100 · 5/100 | 15.0% | 82.7% |

## Limits

- The P2-01 tables were looked at during the same analysis that chose the rule, so they are not a held-out test. The new questions are, apart from the repeated paragraphs.
- It adds about 1.7 seconds (English) to 2.2 seconds (Korean) per question on a 4-core CPU, computed from the per-passage time.
- The three converted model cards state no license. The base models do: `BAAI/bge-reranker-v2-m3` is Apache-2.0, `microsoft/mdeberta-v3-base` and `microsoft/deberta-v3-large` are MIT. The two DeBERTa conversions do not say which fine-tuned model they came from, so the models stay optional installs and are never bundled.
- 8-bit quantization ruins the mDeBERTa reader (AUC .768 against .955 in Korean), so that model runs in full precision.
- It covers extractive answers. Local 7B generation passes the 60-second limit and was not measured.
- The planned cross-check with a Nemotron model has not run. Real calls so far: 0.

## English gate update (December 26, 2026)

The best passage is now checked once more with the reranker the Korean gate already uses: `score = reader margin + 1.39 × relevance logit + 1.63`, same threshold of 6.33. The weight comes from a regression on the tuning questions. The questions below were fixed (commit `38c2e35`) before the run (`51891926279`), through the product's question API with real local models.

| 300 answerable, 100 not in corpus, 100 trap | Gate off | Previous gate | Current gate | Goal |
|---|---|---|---|---|
| Correct fact | 232/300 | 273/300 (91.0%) | **278/300 (92.7%)** | ≥ 90%: met |
| Answered without evidence | 75/200 | 12/200 (6.0%) | **11/200 (5.5%)** | ≤ 2%: **missed** |
| Refused, answerable | 43/300 | 23/300 | 19/300 | |

- The previous gate also passed 90% on this set, so the set is easier than the earlier one (87.7%). On the same questions the change is small: 5 more correct facts and 1 fewer unsupported answer.
- No threshold meets both goals. Offline, cutting unsupported answers to 2% drops correct facts to about 80%.
