# P2-02 Nebius real-call plan (English)

_Translation of the main parts of [the Korean document](../P2_02_REAL_CALL_PREP.md), which is the working copy._

**Status: 0 real calls.** No API key exists yet. Everything below was tested against a mock server only. Real calls are planned for January and February 2027 and wait for the owner's approval.

**Pre-registration:** the hypothesis, targets, four arms and hard cost cap of the live run are fixed in [P2_02_PREREGISTRATION.md](P2_02_PREREGISTRATION.md) before any paid call.

## At a glance

| Item | Value |
|---|---|
| Endpoint | `https://api.tokenfactory.nebius.com/v1`, called directly from the running app. No third-party router |
| Key | Only the name of the environment variable (`NEBIUS_API_KEY`) is stored |
| Spending cap | **$5**, enforced by the app budget |
| Expected total | $3.3 to $4.5 (estimate) |
| First call | The free model list, then one call of at most 64 tokens |
| Demo | Local install. The Vercel mode blocks model calls by design |

## Models

| Role | Model ID | Input / output per 1M tokens |
|---|---|---|
| Cross-check for the Reader Gate | `nvidia/Nemotron-3_5-Lightning` | $0.06 / $0.24 |
| Reading scanned tables | `nvidia/Nemotron-3.5-Super-VL` | $0.30 / $0.90 |

Prices were read on 2026-12-25 from the Nebius model pages. The Lightning ID appears in two spellings (`3.5` and `3_5`); the code uses the one on the model page, and **Settings → AI models & API → Check models** compares it with the live list for free before any paid call.

## What the app does today (mock-tested)

- **Nothing is sent by default.** A call needs the provider switched on, external sending allowed, a price for the model, room in the budget, and a confirmation for that run.
- **Budget:** the highest possible cost is reserved before the call and settled with the real usage afterwards. A failure that was not billed (connection refused, 429, 529, most 4xx) releases the reservation. If billing is unknown (timeout, broken response), paid calls stop until a person enters the amount in Settings.
- **Retries:** at most two, and only for failures that were not billed.
- **Receipt for every call:** request ID, tokens (including cached and reasoning), finish reason, retries, latency, hashes of the request and the response. Answers and keys are not stored in it.
- **Scanned pages:** only pages without a text layer are sent, at most 10 per run. The next run continues where the last one stopped. The screen shows the pages and the highest cost first. Each page is saved as soon as it is read, so a later failure does not lose pages already paid for. A table cut off at the output limit is rejected, not used.
- Text read by the model is marked as unverified, because there is nothing to compare it with except the image.

## Scanned-table experiment (not started)

20 scanned Korean table pages and about 200 hand-checked cells. The same pages and questions in four groups:

| Group | What runs |
|---|---|
| A | Local parser only |
| B | Every page to Super VL |
| C | Only the risky regions to Super VL |
| D | Group C, then deterministic checks (numbers, totals, row and column counts). Cells that fail go to a person and are not used in answers |

Measured per group: cell accuracy, number of calls, tokens, cost, cells held back, and good cells held back by mistake. Five pages are measured first. If there is no effect, the report will say so. The 20 pages and the 240 gold cells were frozen on 2026-12-26 (`benchmarks/scan-tables-v1.pdf`, `benchmarks/scan-tables-v1.json`); first versions of the risk detector (`table_risk.py`) and of the deterministic checks (`table_audit.py`, `number_copy_lock.py`) now exist as separate offline code. `rag-studio table-check` runs the first two; `number_copy_lock` has only been run by its tests. **None of them is connected to document ingestion, to the answer step or to this experiment**, so groups C and D cannot run yet. Thresholds, cost cap and pass/fail rules: [P2_02_PREREGISTRATION.md](P2_02_PREREGISTRATION.md).

## Unknown until the first real call

- Whether the endpoint accepts `enable_thinking: false` and strict JSON schemas, and how many tokens an image costs
- Accuracy on Korean scanned tables
- Rate limits and real billing
