# RAG Studio roadmap — v1.0 now, v2.0 after 3/12

_Last updated 2026-12-26 (PRs #1–#28). 한국어: [ROADMAP.ko.md](ROADMAP.ko.md)._

RAG Studio is going into the **Nebius AI Builder Hackathon**, and the submission closes at 2027-03-12 05:00 KST. This page draws one line through the work:

- **v1.0** — what is in the submission by 2027-03-11. Part of it already works; the rest is marked *planned* or *not yet*.
- **v2.0** — the bigger platform we want to build after 3/12. Nothing in this half exists yet.

The short version: we did not leave the v2.0 items out because they are too hard to build. We left them out on purpose, so that one thing can be proven properly before the deadline: **on scanned Korean tables, send only the risky pages to a vision model, check what comes back against the original, and hold back answers that have no evidence — then show the before and after with an A/B benchmark.**

Every number on this page comes from a dated document in `docs/`. Where something has not been measured, it says so.

## v1.0 — what works today (2026-12-26)

These run on your own machine (`127.0.0.1`, SQLite and local folders) and need no paid API.

| Area | What it does today | Where to check |
|---|---|---|
| Local Studio | Node canvas (26 node types), Playground with citations, evaluation sets, experiments with paired bootstrap confidence intervals (10,000 resamples) and permutation tests, budget-limited auto-optimization; nothing is activated without your approval | [README.md](README.md), [docs/SCREENS.md](docs/SCREENS.md) |
| Korean + English | UI strings, server messages and error messages in Korean and English | [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md) §2 |
| Reader Gate | Decides whether there is enough evidence to answer, and abstains when there isn't. A setting of the answer node, used by Playground, evaluation and exports. Off by default; the models are installed from Settings | [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md) |
| Evidence DNA | Measured 5-stage timeline, literal quote check (`QUOTE VERIFIED`), per-cell confidence, low-confidence cells routed to a human review list | [docs/V6_1_EVIDENCE_DNA.md](docs/V6_1_EVIDENCE_DNA.md) |
| Failure classification (light) | 4 failure tags on the evaluation report. Retrieval misses, traps and a too-strict gate offer a setting to change and a before/after rerun; broken tables are labeled "not supported yet" | [docs/FAILURE_DIAGNOSE_LITE.md](docs/FAILURE_DIAGNOSE_LITE.md) |
| Free benchmark | 1,400 distinct questions from 7 public datasets, with denominators and the goals it missed | [docs/en/P2_01_BENCHMARK.md](docs/en/P2_01_BENCHMARK.md) |
| Export | A standalone package that runs without the Studio: Python, CLI, HTTP, MCP, with `verify` | [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md) |
| Nebius slot | Direct `api.tokenfactory.nebius.com/v1` preset, `nvidia/Nemotron-3.5-Super-VL` page reading with a cost confirmation screen, budget reservation and settlement, call receipts; tested against a mock server — **0 real calls so far** | [docs/en/P2_02_REAL_CALL_PREP.md](docs/en/P2_02_REAL_CALL_PREP.md) |

### The one move: Reader Gate

We put small local reading models in front of the answer and switched only that setting, with **the same questions, the same retrieval and the same answer settings**. Measured on 2026-12-26 through the product's own question API with real local models. The new questions were committed before the run.

| Reader Gate off → on | Korean, new questions | English, new questions |
|---|---|---|
| Answered a trap question | no such data | 71/100 → **11/100** |
| Answered a question that is not in the corpus | 9/100 → **4/100** | 8/100 → **3/100** |
| Answer contains the correct fact | 81.3% → **93.3% (280/300)** | 74.3% → **87.7% (263/300)** |
| Refused a question it could have answered | 10.3% → **5.7%** | 17.7% → **11.0%** |

What to keep in mind:

- The goals written before measuring were 90% correct facts and 2% unsupported answers. **On new questions neither language meets both**: Korean gets 93.3% and 4%, English 87.7% and 7% (14/200).
- On the original benchmark questions the results are a little better (Korean 96.0% and 1/100, English 89.0% and 13/200). Both sets are in [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md).
- The Hugging Face model cards leave the license field empty (`license: None`), so the models are optional installs, not bundled and not in the SBOM.

### The rest of the benchmark, said plainly (P2-01)

We wrote 7 goals down before measuring and did not change them afterwards. Result: **3 PASS** (citation location 100%; required regression 0; budget overrun 0 under a mock provider), **3 FAIL** (key facts ≥90%, ungrounded answers ≤2%, auto-improvement ≥70% — it reached 6/10), **1 BLOCKED** (local 7B generation exceeds the 60 s limit on a 4-core CPU). The summary ends with `success: false`.

## v1.0 — what is left before 2027-03-11

Everything below is **planned or in progress, not done**. None of it should be quoted as a result yet.

| Task | Where it stands on 2026-12-26 | What "done" means |
|---|---|---|
| Nebius real calls (early Jan 2027, $5 cap) | Prepared; 0 calls; no key yet; expected $3.3–4.5 [estimate] | A real-call receipt with token counts and cost, separate from mocks |
| Scanned-table VL recovery (20 Korean pages, ~200 gold cells) | The page-reading screen works against a mock server; the test pages, the gold cells and the comparison are not made yet | Groups A/B/C/D on the same pages: local parser only / all pages to Super VL / risky regions only / risky regions + deterministic verification. Low-confidence cells go to a human review list and are not used in the answer |
| PyPI first release | Workflow (`publish-pypi.yml`, Trusted Publisher) and [docs/PYPI_RELEASE.md](docs/PYPI_RELEASE.md) prepared; **0 uploads**; the name `rag-studio` is not registered on PyPI yet | `pip install rag-studio` → `rag-studio` in a clean environment on Windows and Linux (the owner still has to set up the PyPI Trusted Publisher and the `pypi` GitHub environment) |
| Demo for judges | Local install ([README](README.md#quick-start-local)). No hosted demo is planned on Vercel, because that mode blocks model calls and could not show Nebius | A judge can follow the install steps on a clean PC. A read-only public address on Nebius AI Cloud is decided in February |
| 3-minute demo video | Not recorded | Under three minutes: the working app, the Nebius calls, and the limits |

## v1.0 vs v2.0 at a glance

| | v1.0 — in the submission (by 2027-03-11) | v2.0 — planned after 3/12 |
|---|---|---|
| The one move | Reader Gate abstention (measured) + risky-page VL recovery with an A/B benchmark (planned, 0 calls so far) | Full Failure Graph, with Memory and Twin |
| How you use it | Local Studio, node canvas, A/B benchmark, export a standalone package (Python · CLI · HTTP · MCP) | Core / UI / CLI / SDK / Server / Bench / Plugins as separate packages · `pip install rag-studio` · `Studio().build()` |
| Community | Node registry, templates, one-topic PRs ([CONTRIBUTING.md](CONTRIBUTING.md)) | RAG Studio Hub — pipeline, benchmark, plugin, research and template sharing |
| Business | Free, local-first, MIT | Open core — the core stays free; managed cloud, large GPU runs and organization features planned paid |

## v2.0 — after 3/12 (nothing here is built yet)

### 1. Modules: Core / UI / CLI / SDK / Server / Bench / Plugins

What we want: `pip install rag-studio` sets up the local Studio in one step, and `Studio().build()` gives Python code a pipeline without opening the web UI. Core, UI, CLI, SDK, Server, Bench and Plugins stay as modules in one repository, and move to separate packages only when each one is big enough to stand alone.

What is actually there today: the runtime boundary is real — `backend/src/rag_studio/runtime` (`rag_runtime`) must not import Studio-only modules, a CI test enforces it, and every exported package ships that same runtime unchanged. The CLI exists, but it only starts the server (`--no-browser`, `--port`, `--local`, `--migrate-only`, `--recover-legacy-db`). There is no `Studio().build()` API and no split packaging. A single-package PyPI release is on the v1.0 list; the split is not.

Why later: one wheel, one version is what keeps the UI, the engine and exported packages in step while the interfaces still move every week. Splitting packages before the boundary settles costs more than it saves.

### 2. Full Failure Graph (the direction RAGdx and Agentic AutoRAG point to), with Memory and Twin

_Prior work like RAGdx and Agentic AutoRAG has not been audited yet — we have not read its code, so nothing here claims to be newer or better._

What we want: observed failure → candidate causes as nodes and edges in a graph store → a testable hypothesis → one intervention at a time → result with a confidence interval. **Memory** would remember what fixed what across past runs and suggest it. **Twin** would simulate a pipeline change before you spend a real run on it.

What is actually there today: only the lightweight piece (PRs #20 and #23). It classifies a failed or abstained case into 4 tags — unsupported trap, table parse broken, retrieval miss, threshold too strict — from numbers the run already produced, proposes a one-click parameter diff, and compares before and after on the same question set. There is no graph store, no Memory and no Twin.

Why later: a graph store brings migrations and operating cost that don't fit a local tool; Memory needs enough past runs to learn from, and there aren't enough yet; Twin needs paid model calls to simulate, while re-running the same questions and showing a receipt is cheaper and more honest. Prove the preset effect first, then decide.

### 3. RAG Studio Hub

What we want: one place to share pipelines, benchmarks, plugins, research notes and templates. It starts small: a list of templates in GitHub, not a hosted platform.

What is actually there today: nothing. Nodes are built from one registry and there are no shared templates or plugin loader yet.

Why later: a hub with three things in it is an empty room. Share a few real templates from real projects first; build the place once people are actually showing up with things to put in it.

### 4. Open core

What stays free: Core, local mode, basic automatic evaluation, Export, and the SDK direction — MIT. What may be paid later: a managed cloud, large GPU runs, organization permissions and support.

What is actually there today: no hosted service and no billing. Nothing to charge for yet; adding a paywall before the free part is worth using would only make the free part harder to try.

### 5. Where RAG Studio sits

RAG Studio is not trying to replace LangChain, LlamaIndex, Haystack, AutoRAG, DSPy or Ragas. Those build pipelines, search chains and evaluation metrics. RAG Studio sits one layer above them: it decides which technique to use for your documents and proves with an A/B benchmark whether it actually helped. Exported packages already offer optional `langchain_retriever()` / `langgraph_search()` hooks, and separate CI experiments check LangChain, LangGraph and Ragas bridges — they are not default dependencies.

We don't claim "world's first" or "better than X" anywhere. Where we have no measurement, we say so.

## How we decide what makes the cut

- Every claim has a dated document and a denominator. Unmeasured is `—`, unsupported is N/A, failed is 0 — the three are never mixed.
- If a goal is missed, the report says so on its first page (see [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md)).
- Paid external calls are blocked by default and need a budget and a per-call approval.
- The same rule applies to this page: the v2.0 section is a direction, not a promise with a date.
