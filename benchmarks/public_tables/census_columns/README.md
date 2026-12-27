# Census column check — 35 questions on one table

What happens when RAG Studio's own app is asked for single cells of Census Table A-1? This folder holds the questions, the raw answers, the settings and the scorer behind the first scene of the [Replay](../../../docs/replay/index.html).

**Run:** 26 December 2026, commit `12af9ac` with no code changes, `POST /api/v1/projects/{pid}/query`, paid API calls 0. The PDF is `p60-282.pdf` (SHA-256 `e6cf145c…eabba1cbf`), split into 373 chunks. Table calculation (`tables`) was off in both runs. The only difference between the runs is `reader_gate`.

| 30 questions with an answer in Table A-1 | Correct | Wrong column | Wrong row | Other text | Stopped |
|---|---:|---:|---:|---:|---:|
| Reader Gate off (default) | 0 | 0 | 0 | 19 | 11 |
| Reader Gate on (`"en"`) | 4 | **4** | **2** | 2 | 18 |

The other 5 questions ask for something the document does not hold. Both runs stopped on 5 of 5.

## CC-14, the case shown in the Replay

- **Question:** In Table A-1, what was the median income of married-couple family households in 2022, in 2023 dollars?
- **Answer, unedited:** `income ($119,400) in 2023. Post-Tax Household Income Summary Measures by Selected Characteristics: 2022 and 2023`
- **Table A-1:** $115,200 (cell C11 of the Census Bureau's `tableA1.xlsx`). $119,400 is the 2023 value of the same row (F11).
- **Where it came from:** a sentence on PDF page 10, not the table. None of the 10 passages kept by the search held `115,200`. The gate scored the sentence 21.89 against a threshold of 6.33, the quote check passed, and there was no human-review flag. No table cell was checked for this answer (`cells.total` is 0). See [`trace_cc14.json`](trace_cc14.json).

Nothing in the app catches this case yet.

## Files

| File | What it holds |
|---|---|
| [`census_column_questions.jsonl`](census_column_questions.jsonl) | 35 questions with the expected cell and the other values in the table |
| [`answers_reader_gate.jsonl`](answers_reader_gate.jsonl) | The 35 answers with the gate on, exactly as the app returned them |
| [`run_config_reader_gate.json`](run_config_reader_gate.json) | Commit, PDF hash, both pipeline settings, model files and hashes |
| [`score_reader_gate.txt`](score_reader_gate.txt) · [`score_default.txt`](score_default.txt) | Full scorer output for both runs (in Korean) |
| [`score_census_columns.py`](score_census_columns.py) | The scorer. Standard library only, no model, no network |
| [`trace_cc14.json`](trace_cc14.json) | The parts of the raw response for CC-14 that show where the answer came from |

```bash
cd benchmarks/public_tables/census_columns
python score_census_columns.py census_column_questions.jsonl answers_reader_gate.jsonl
```

This prints `score_reader_gate.txt` again. It re-scores the saved answers and does not run the app.

## Limits

- One table in one document, with questions we wrote. This is not a general error rate.
- The scorer called the direction "confirmed" because 6 of 30 is exactly its 20% line. With one wrong cell fewer it would have printed a different verdict.
- "Wrong column" describes the number, not the cause. In CC-14 the number came from body text. Across the 30 questions, the chunk with the asked table row was among the 10 kept passages for only 13.
- The raw answers of the gate-off run are not stored here, only the scorer output, which cuts each answer at 90 characters.
