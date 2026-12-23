# Korean answer diagnosis and integrated regression
A paired local CPU model diagnostic compares grounded text with a candidate Korean structured short-answer prompt. KorQuAD validation is resolved to an immutable revision before download; file SHA-256 and model identity are recorded. Same three contexts and question in each arm, no gold answer in prompts. Gold-containing context is supplied deliberately: this measures generation conditional on evidence, not retrieval or official KorQuAD performance. No paid API, no default prompt promotion. The citation parser now rejects overlong numeric markers and citation-only outputs rather than accepting a valid citation alongside an unrecognized invalid marker. Main push runs the protected retrieval gate as well as normal CI.

## Metrics (per profile)
- `coverage` — answered / n. How often an arm produced a validated answer at all.
- `citation_precision_answered` — answered items whose citation includes the gold document / answered. `null` when an arm answered nothing. This is the citation accuracy among answers the arm actually gave.
- `citation_accuracy_all` — answered items whose citation includes the gold document / n. Kept also under the legacy key `correct_source` for continuity. An unanswered item counts as a miss here, which is why coverage and citation accuracy must be read separately.
- `answered_with_wrong_source` — answered items that cited a document other than the gold document.
- `error_counts` — error code frequency (`CITATION_MISSING`, `ANSWER_SPAN_MISSING`, `SHORT_ANSWER_INVALID`, `CITATION_FORGED`, …).
- `paired_vs_grounded` — paired bootstrap of each candidate arm minus `grounded` for `em`, `char_f1`, `correct_source`, and `answered` (seed 42, 10,000 resamples). With n=24 the `small_sample` flag is true, so a 95% interval including 0 means "difference not confirmed", not "no difference".

## Raw evidence in the artifact
Every row stores `answer`, bounded `raw_response` (first 2,000 characters), `citations`, `citation_origin`, `evidence_ids`, `selected_ids` (focused arms), `gold_ids`, and `gold_span_in_selected` (focused arms) so each failure can be inspected from the artifact without re-running the model. `focused_answer.parse()` keeps the model output in `notes["raw"]` (plus `phrase` and `cited_chunk_ids` for span failures) on `SHORT_ANSWER_INVALID` and `ANSWER_SPAN_MISSING`, matching the raw note `generate.parse_llm_answer()` already keeps for citation errors. These are diagnostics only; no metric gate and no automatic promotion.
