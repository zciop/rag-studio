# P2-03 Pre-registration v2 — DRAFT, not registered

_Written 28 December 2026, updated 29 December 2026. Nebius real calls so far: 0. This draft becomes binding only when the material is frozen by hash and the owner registers it, before the first scored call. The [first pre-registration](P2_02_PREREGISTRATION.md) stays unedited._

The fixed values (arms, contrasts, measures, denominators, exclusions, budget, material hashes) are in [`benchmarks/vl-recovery-v2.draft.json`](../../benchmarks/vl-recovery-v2.draft.json). `scripts/studio_vl_manifest.py check` fails if the file and the material differ, or if the status says REGISTERED without the owner's confirmation of the current content. No command registers it.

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
| F | Same as D | on, and a person decides each held cell |

"Risky pages" now means the regions that the local recovery step cannot read. Contrasts: B and C isolate the selection, C and D the check on selected regions, B and E the check on every page, D and F the human review. F stays **not measured** until a real person reviews the held cells.

## Material (to be frozen)

**Secured for the main result: 0 documents, 0 pages.** Two sizes were proposed and the owner has not chosen one.

| Proposal | Needed | Secured | Missing |
|---|---|---|---|
| 80 pages | 50 normal, 10 damaged, 20 scanned | 0 / 0 / 0 | 80 pages |
| About 100 pages (below) | 5 documents, 200 questions, 50 without an answer | 0 / 0 / 0 | everything |

The manifest also lists 75 generated documents with 80 pages. They are for rehearsing the procedure and never count as public documents.

The proposal of about 100 pages:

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

- The cell check now also compares years, column names, row names, signs and units with the text layer. A column name that the text layer does not contain is left unjudged, unless it is a year, which is held.
- A scanned page has no text layer. Its cells are used in answers only when the totals add up and the table has no year labels, or after a person approves the cell on the document screen. Expect many stopped answers on scans, which puts target V2 at risk.
- A number in running text that the page's text layer does not contain is held. A number that does appear elsewhere on the page is not caught.
- When the sentence with the asked number is held, the answer step can still quote a nearby sentence with another number. The rehearsal shows this as wrong answers in arm E on two-column pages.
- Arms B and C turn the cell check off only inside the comparison script. The app has no such switch.

## Rehearsal (not a result)

`scripts/studio_vl_experiment.py rehearse` runs arms A to E offline on the generated documents. The reader is a mock that returns the drawn values with 10% injected errors, so the numbers in [`p5-02-rehearsal-mock.json`](../../rag-v5/results/p5-02-rehearsal-mock.json) show that the procedure works and say nothing about the model. Tokens and costs there are estimates. The targets are not judged.

`dry-run` needs no credentials and lists what blocks a paid run. `run --reader nebius` opens no connection unless the owner's confirmation, the approval of this exact content, the cost limit, the material, the run mode and the key are all present, and the app's own budget gate still applies after that.
