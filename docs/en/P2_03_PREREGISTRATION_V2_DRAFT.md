# P2-03 Pre-registration v2 — DRAFT, not registered

_Written 28 December 2026. Nebius real calls so far: 0. This draft becomes binding only when the material is frozen by hash and the owner registers it, before the first scored call. The [first pre-registration](P2_02_PREREGISTRATION.md) stays unedited._

## Why a second round is needed

1. **T2 of round 1 cannot be met.** It asks for at most half the page calls of the all-pages arm. All 20 pages of the primary set have no text layer, so `table-check` marks 20 of 20 as risky, and both arms send 20 pages.
2. **Cost is not the point.** At $0.30 / $0.90 per 1M tokens, sending every page is already cheap. The question that matters is how many wrong numbers reach the user after a vision model has read the page.
3. **Rules changed.** The page selector, the output schema and the answer step changed on 28 December, which round 1 does not allow.

## Question

Does checking each cell without a model reduce **wrong numbers given as answers**, compared with trusting the vision model, without stopping too often?

## Arms (same pages, same questions, same scorer)

| Arm | Reading | Cell check |
|---|---|---|
| A | Local parser only | – |
| B | Every page by `nvidia/Nemotron-3.5-Super-VL` | off |
| C | Risky pages only | off |
| D | Risky pages only | on |
| E | Every page | on |

B against E isolates the check. C against B isolates page selection.

## Material (to be frozen)

- At least 5 public documents of different kinds, about 100 pages, mixing clean, broken-text-layer and scanned pages.
- At least 200 questions, of which at least 50 have no answer in the document or ask for a year or column that is missing.
- Census Table A-1 and the 20 synthetic scan pages were used while building the answer step. They are reported separately and **do not count** in the main result.

## Measures

- **Main:** wrong-number answers / all questions.
- Also: correct / answerable, stopped / answerable, answered / unanswerable, page calls, tokens, cost, p50 and p95 latency.

## Proposed targets

| # | Target | Arms |
|---|---|---|
| V1 | Wrong-number answers at most 1/5 of arm B | E vs B |
| V2 | Correct at least 85% of answerable questions | E |
| V3 | Answered at most 2% of unanswerable questions | E |
| V4 | Arm D within 5 points of arm E on correct answers | D vs E |

If V1 is missed, the report opens with `TARGET MISSED`. If E is not better than B on the main measure, it opens with `NO EFFECT`.

## Known gaps before the run

- The cell check compares values and their order with the text layer. It does **not** catch a misread header, for example 2022 and 2023 swapped.
- A scanned page with no totals has nothing to compare with. Its cells can be used in answers and are labelled unconfirmed.
- Arms B and C need a switch that turns the cell check off for scoring. It does not exist yet.
