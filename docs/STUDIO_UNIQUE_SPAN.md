# Unique literal and normalized citation recovery
Experimental candidate reuses the exact focused-model output, without a second inference. Every recovered answer is still a verbatim substring of the cited source document (`exact_source_span: True`); normalization only changes how the model output is matched to the source, never what text is returned.

## Recovery grades (`citation_origin`)
1. **Exact focused answer** — explicit single `[n]` citation and the stripped answer is already an exact substring of the cited document. No `citation_origin`.
2. **`unique_literal_match`** — `CITATION_MISSING`: the whole stripped response is an exact substring of exactly one non-injection source document.
3. **`normalized_literal_match`** — `CITATION_MISSING`: after NFKC, quote/case folding, whitespace removal, and leading/trailing punctuation removal, the response matches exactly one non-injection source document. Returns the exact original source substring (for example `300만원` → `300만 원`, `A Hard Day’s Night` → `A Hard Day's Night`).
4. **`normalized_span_in_cited_doc`** — `ANSWER_SPAN_MISSING`: the model's single cited document is kept; only inside that document is the same normalized match attempted (for example `15일. [1]` → `15일`, `“15일” [1]` → `15일`).

## Still blocked (fail safely)
- Explicit invalid or forged citations (`[2]` pointing at a wrong document, `[99]`) are never overridden.
- Broken numeric citation fragments (`[ 1`, `[1`, `[99`) are rejected by the PR #126 guard before any recovery.
- Ambiguous matches are rejected: a phrase matching more than one source document, or matching more than one distinct original spelling inside one document, returns the original error without guessing.
- For `ANSWER_SPAN_MISSING`, a phrase found only in another document is rejected.
- Injection-suspect documents are excluded; particles, endings, or invented wording that do not occur in the source are not repaired (`15일 입니다`, `청나라는` stay errors). Internal punctuation is kept in the comparison key so `1.5` can never collapse into `15`.
- Length 1..160 characters, at least one alphanumeric character, and no injection phrase are required.

Heritage: the `resolve_unique_span` API keeps its name and signature. Literal attribution does not guarantee entailment or correctness. No default promotion; results must be measured on the fixed Korean cohort (and the 100-question expansion) before adoption.
