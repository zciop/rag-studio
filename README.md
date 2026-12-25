# RAG Studio

**Changed your RAG? Find out whether it actually got better, and make it say "I don't know" when the document doesn't have the answer.**

RAG Studio is a local-first workbench to build, evaluate, optimize, and export RAG pipelines. Bring your documents, wire a pipeline on a node canvas, check every answer against the cited span of the original text, score it on a fixed question set under identical conditions, and export a standalone package that runs without the Studio.

- **Problem:** a RAG change that looks better in a demo can quietly answer more questions it should refuse. RAG Studio measures both sides on the same questions and shows the denominator.
- **Result so far:** with the same retrieval, turning on a small local reading model (Reader Gate) cut answers to unanswerable English trap questions from 79/100 to 8/100, and raised the answers that contain the correct fact from 74.0% to 88.7%. [Table and limits](#claim--evidence).
- **Role of Nebius and NVIDIA Nemotron:** `nvidia/Nemotron-3.5-Super-VL` on Nebius Token Factory is there to read only the scanned pages that have no text layer, and a cheaper Nemotron model to cross-check the gate. The connection, budget lock, receipts and screens are built and tested against a mock server. **Real calls so far: 0**, so there is no Nebius result on this page yet. Real calls are planned for January and February 2027 ([plan](docs/en/P2_02_REAL_CALL_PREP.md)).
- **Try it:** [Quick start](#quick-start-local). It runs on your own machine (SQLite and local folders on `127.0.0.1`) and needs no paid API.

![Playground: an answer with its cited source, English UI](docs/screenshots/en/playground.png)

> **Status:** early-stage (`0.0.1`), single-user, local mode only. The interface is in Korean and English. Most working documents are in Korean; the ones that back the claims on this page have English versions in [docs/en](docs/en). Korean README: [README.ko.md](README.ko.md).

## What changed since December 18, 2026

This project existed before the hackathon. The first commit is dated December 1, 2026. Up to `4ae4be6` (December 16) there were 692 commits: the local Studio with its canvas, evaluation, experiments and export. Everything below came after December 18 and can be checked with `git log --since=2026-12-18` and the linked pull requests.

| Area | What was added or changed | Where |
|---|---|---|
| Nebius and Nemotron | Token Factory provider, per-page Nemotron VL reading of scanned pages with a cost confirmation screen, budget reservation and settlement, call receipts, retry rules. Mock-tested, 0 real calls | #2, #17, #26 |
| Knowing when not to answer | Reader Gate rules, local ONNX reading models, then the gate as an answer-node setting that Playground, evaluation and exports share | #17, #19, #27 |
| Benchmark | 1,400 public questions with goals written down first, and the goals it missed | #16, #28 |
| Evidence | Evidence view with a literal quote check and per-cell confidence; formula cells answered from the saved result and labeled as such | #21, #25 |
| Failure to fix | Failed questions grouped by cause, a suggested setting, and a before/after rerun on the same questions | #20, #23, #27 |
| Retrieval, research loop and evaluation | Cross-lingual retrieval and document structure, research runs under one budget, evaluation contracts, external RAG checks | #9 to #14 |
| Export | Exported packages usable from Python, CLI, HTTP and MCP without the Studio | #3, #15 |
| Safety | Local server rejects other hosts and origins, "exclude source text" exports no longer leak spreadsheet cells, wider secret patterns | #25, #26 |
| Interface | Full English UI, responsive layout, light and dark themes | #5, #6, #8, #24 |

## Claim → Evidence

**One setting changed, everything else equal.** Both columns use the same retrieval (BM25 + multilingual E5) and the same extractive answer settings; only the Reader Gate differs. Questions come from KorQuAD 1.0 dev and SQuAD 2.0 dev (seed `p2-01`), with 300 answerable and 100 not-in-corpus questions per language, plus 100 English trap questions written to look answerable. Source: [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md).

| Same questions, same retrieval | Reader Gate off | Reader Gate on |
|---|---|---|
| English: answered a trap question | 79/100 | **8/100** |
| English: answered a question that is not in the corpus | 10/100 | **5/100** |
| English: answer contains the correct fact | 222/300 (74.0%) | **266/300 (88.7%)** |
| English: refused a question it could have answered | 52/300 (17.3%) | **27/300 (9.0%)** |
| Korean: answered a question that is not in the corpus | 5/100 | **1/100** |
| Korean: answer contains the correct fact | 241/300 (80.3%) | **278/300 (92.7%)** |
| Korean: refused a question it could have answered | 25/300 (8.3%) | **11/300 (3.7%)** |

@@PRODUCT@@

### Honest limits (read before quoting the table)

- **Goals.** The goals written into the benchmark code before measuring were: correct fact in at least 90% of answers, and unsupported answers in at most 2%. With the gate, Korean meets both (92.7%, 1/100). **English misses both** (88.7%, and 13/200 = 6.5% unsupported).
- **Not a held-out test.** The thresholds were picked on a separate tuning split, but the benchmark tables were looked at during the same analysis. New questions still have to confirm the result.
- **The table is a re-score** of model scores logged in one CI run (`51736124008`). The raw logs are not in the repository.
- **Against the plain keyword (BM25) default** several things change at once, so that comparison does not show the effect of the gate. The default answers 86/100 trap questions with 80.3% correct facts in English, and 17/100 not-in-corpus questions with 85.3% in Korean.
- **Off by default.** The gate needs models of 1.7 GB per language, installed from Settings, and adds seconds per question on a CPU. The three model cards state no license, so the models are never bundled.
- **Extractive answers only.** Answers written by a 7B local model exceed the 60-second limit on a 4-core CPU and are not measured.
- **Quotes.** "Quote found in source" means the characters match. It does not mean the answer is right, and paraphrased answers are shown as "not a literal quote".

## Why this is not another single-use RAG app

- **A fixed A/B benchmark with denominators.** Conditions have to match (snapshot, dataset version, metric definition) before two candidates are compared, and every score carries its denominator (`eligible`, `scored`, `failed`, `unsupported`, `excluded`, `N`) — an unsupported metric is N/A, never 0 or success. [docs/en/P2_01_BENCHMARK.md](docs/en/P2_01_BENCHMARK.md) runs 1,400 questions from 7 public datasets across Korean/English, cross-lingual, dialogue, tables and charts, and reports the goals it missed on its first page: key facts ≥90%, unsupported answers ≤2%, and auto-improvement ≥70% (it fixed 6 of 10 planted problems).
- **Abstention is a first-class metric.** Abstention accuracy, error vs. abstention, and "answered a question with no evidence" are separate columns, not an afterthought.
- **Cell-level confidence with a human-review path (planned).** Spreadsheet answers already return source row/cell addresses and the revision hash. The planned scan-table experiment ([docs/en/P2_02_REAL_CALL_PREP.md](docs/en/P2_02_REAL_CALL_PREP.md)) will store a 0–1 confidence and page/coordinate evidence per cell, mark only deterministically verified cells as verified, and send low-confidence cells to a human review list instead of the answer. This is a design with a checklist, not a result.
- **Korean and English, tables and scanned tables included.** Korean (KorQuAD 1.0, Kiwi tokenizer) and English (SQuAD 2.0) are both benchmarked with the same rules; read-only Decimal aggregation covers CSV/XLSX merged headers, formulas and currency; scanned Korean table pages (20 pages, ~200 gold cells, A/B/C/D) are planned, not measured.

## Visual preview

| Builder — pipeline canvas | Evaluation — every denominator shown | Experiments — A/B comparison + Pareto |
|---|---|---|
| ![Builder canvas](docs/screenshots/en/builder.png) | ![Evaluation result with denominators](docs/screenshots/en/evaluation.png) | ![Experiment comparison with Pareto chart](docs/screenshots/en/experiment.png) |

Captured from the running app (December 26, 2026) with a made-up company handbook, by `frontend/e2e/shots/readme.shots.ts`. The numbers in these pictures come from 14 made-up questions and are not benchmark results. The `KO | EN` toggle switches the language. Screen specifications are in [docs/SCREENS.md](docs/SCREENS.md).

## Policy check (offline)

```bash
uv sync --locked
uv run python scripts/reproduce_p2_01b.py --verify   # readable checks
uv run python scripts/reproduce_p2_01b.py --json     # JSON only
```

This checks the rule and the arithmetic; **it does not reproduce the benchmark**. The script uses no network, model or paid call, so the zeros in its output are constants and not measurements. It runs the deterministic Reader Gate policy on small synthetic Korean/English cases (answers at the threshold, abstains just below it, closes with no evidence, ignores span sentences for multi-chunk evidence), checks the score boundaries (`score ≥ threshold` opens, empty evidence closes), and re-checks the numbers printed in `docs/P2_01B_READER_GATE.md` — fraction-to-percentage arithmetic, thresholds, model IDs, `license: None`, 7B BLOCKED, paid calls 0. It exits non-zero if any check fails.

To re-measure with the real models, run the `Studio Reader Gate benchmark` workflow (Reader Gate on and off through the product) or `Studio unified free benchmark` (everything else).

## Features

### Build and inspect

- **Node canvas (Builder)** — a visual DAG with separate offline (indexing) and online (query) lanes, a node inspector, a run console, and version diffing. One pipeline definition (`PipelineSpec`) is shared by the canvas, the execution engine, and exported packages.
- **26 node types from one registry** — snapshot and corpus input; BM25, dense, TF-IDF sparse, and graph indexes; BM25/dense/sparse/graph retrieval; metadata and validity-period filters; RRF fusion; query expansion, conversation context, and question decomposition; lexical and cross-encoder reranking; parent-chunk expansion; extractive and LLM answers. The registry generates the node library, inspector forms, validation, and execution from the same definitions.
- **Retrieval options** — BM25 with a Kiwi Korean tokenizer (or character bigram), dense retrieval with an ONNX multilingual-e5-small model (plus a deterministic hash embedder for tests), hybrid fusion with RRF, TF-IDF sparse retrieval, metadata and validity-period filters, lexical reranking, optional cross-encoder reranking, parent-chunk context expansion, and multi-query expansion. Experimental options include evidence-graph and semantic-graph retrieval, temporal prefiltering, adaptive/corrective/multi-hop retrieval, and query decomposition; the app marks these as experimental.
- **Answers** — extractive answers by default (no model required), or local LLM answers through Ollama. OpenAI-compatible and Anthropic endpoints can be configured, but paid calls are blocked unless budget limits and explicit confirmation allow them. Citations are validated against the candidates actually passed to the model, answers abstain when evidence is insufficient, and errors are reported separately from abstention.
- **Guided start** — a wizard that suggests a first configuration from your documents using local rules (no data leaves the machine), plus templates, a sample project, and `.rsproj` project import/export.

### Data and sources

- **Formats**: PDF (`pypdf`; optional Docling parser), DOCX, TXT, Markdown, CSV, JSON, XLSX, and PNG/JPG images. Optional OCR via the `ocr` extra (Docling, ~1 GB with PyTorch) and experimental image-OCR / visual-retrieval options.
- **Integrity**: content-addressed revisions (SHA-256), immutable snapshots, structure-aware chunking with original-document locators, and a review view that shows the source text and extracted chunks side by side.
- **Spreadsheet calculations**: read-only Decimal aggregation over CSV and XLSX, including merged cells, multi-row headers, formulas (recalculated or read from the saved result, and labeled as which), currencies, fiscal years, two-sheet lookups, and a read-only SQL view, returning the source row/cell addresses and revision hash.
- **Source checks**: disguised or empty files, damaged archives, and overlarge files are rejected before parsing; uploads are capped at 200 MB (15 MB for images).

### Evaluate and improve

- **Evaluation sets** — import or generate questions, attach gold evidence as original-document spans (not chunk IDs) so re-chunking does not invalidate ground truth, and use group-aware train/dev/test splits with leakage checks and frozen dataset versions.
- **Metrics** — deterministic retrieval metrics (nDCG@k, Recall@k, Hit@k, Precision@k, MRR, MAP), citation validity, abstention accuracy, success rate, latency p50/p95, and cost. Every metric result stores its denominator (`eligible`, `scored`, `failed`, `unsupported`, `excluded`, `N`); an unsupported metric is reported as N/A and is never shown as 0 or as success.
- **Diagnosis** — per-question reports, stage traces, failure classification, and regression protection for previously passing cases.
- **Experiments** — candidates are compared only when conditions match (snapshot, dataset version, metric definition); results include paired bootstrap confidence intervals (10,000 resamples) and permutation tests, Pareto fronts, and budget-limited automatic search (grid with pruning, plus Optuna TPE). No candidate becomes active without explicit approval.
- **External RAG checks** — connect an existing HTTP RAG endpoint or import JSONL results and score them through the same evaluation pipeline without changing the external system. Requests are restricted to an allowlist of hosts (resolving DNS before connecting), redirects are not followed, and response size and time are bounded; capabilities the external system does not report stay N/A.

### Export and verify

- **Standalone package** — export an approved pipeline version as a self-contained bundle: the `rag_runtime` engine, a FastAPI query server, a Dockerfile, a README, and `manifest.json` with file hashes, dependency licenses, and model identifiers. The bundle is checked in a fresh virtual environment, and its retrieval ranking is compared with the Studio's.
- **Interop** — exported servers provide optional `langchain_retriever()` / `langgraph_search()` hooks. A local-Ollama answer server can be enabled only with explicit opt-in and explicit inclusion of source text.
- **Safety in exports** — source documents, API keys, and model files are excluded by default; `scripts/check_secrets.py` scans for secret patterns in CI.

### Learning aids and guardrails

- Korean-first UI with a built-in glossary, "what happens if I change this" hints, recommended configurations, and metric explanations.
- Data is isolated by `project_id` (cross-project requests are rejected); local mode binds to `127.0.0.1` only; paid providers require a configured budget and per-run confirmation.
- Design tokens are enforced with `scripts/lint_tokens.py` in lint and CI.

## Quick start (local)

### Prerequisites

- [uv](https://docs.astral.sh/uv/) — installs and manages Python 3.12 and backend dependencies
- [Node.js](https://nodejs.org/) LTS and pnpm 9 (`npm install -g pnpm@9`) — needed to build the UI from source

A packaged release wheel includes the built UI and does not require Node.js on the target PC (see [docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md)); the commands below run from source.

### Windows (PowerShell)

From the repository root, first time:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

Later runs (no reinstall or rebuild):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-local.ps1
```

Open <http://127.0.0.1:8765/> and stop the server with `Ctrl+C` in the terminal. Add `-Port 8766` if the port is taken, or `-NoBrowser` to skip opening the browser. Development mode (Vite dev server + backend): `powershell -ExecutionPolicy Bypass -File scripts\dev.ps1`.

### macOS / Linux

```bash
uv sync --locked
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..
uv run rag-studio --local
```

The `rag-studio` command applies database migrations, serves the UI and API at `http://127.0.0.1:8765/`, and opens your browser (`--no-browser` and `--port` are available).

### Data and optional pieces

- `--local` ignores cloud database environment variables and uses SQLite plus the `runtime/` folder (override with `RAG_STUDIO_DATA_DIR`). Existing documents, databases, and models are not deleted or copied automatically.
- The first install needs internet access for packages. After that, BM25, sample projects, and retrieval evaluation need no external account. Dense embeddings and LLM answers need the corresponding model or provider setup; OCR needs `uv sync --extra ocr`.
- Copy `.env.example` to `.env` only if you need to change settings; local mode requires no values.
- A first walkthrough: open the sample project → create a snapshot → build a BM25 configuration in the Builder → build the index → ask in the Playground and inspect citations → create or import an evaluation set and review its evidence → run an evaluation → compare candidates → export.

### Optional: Vercel deployment (owner-only, not yet deployed)

There is no hosted demo, and none is planned on Vercel: that mode blocks model calls by design, so it could not show Nebius. The demo is the local install above. See [deploy/vercel/README.md](deploy/vercel/README.md). Local data is not synchronized automatically; `.rsproj` files are imported explicitly. This path is prepared, but deployment, real Postgres/Blob connections, and remote jobs longer than 300 seconds are not yet verified.

## Architecture

```text
React UI (TypeScript, Vite)  ·  CLI
            │  HTTP /api/v1 + SSE
            ▼
FastAPI application layer  —  project scoping, error mapping, owner auth (Vercel mode)
            ▼
Job runner  —  local: DB queue + one worker + SSE  |  Vercel: queue/workflow adapter
            ▼
Engines: Data · Retrieval · Context · Reasoning · Benchmark · Evaluation · Experiment · Operation
            ▼
Adapters (parsers, embedders, vector stores, LLM, external RAG)  ·  Storage (SQLite/Postgres, files/Blob)
```

- **Single source of truth**: the same `PipelineSpec` JSON DAG and node registry drive the UI library, inspector forms, validation, engine execution, and the exported runtime.
- **Runtime separated from the app**: `backend/src/rag_studio/runtime` (`rag_runtime`) ships unchanged in exports. It must not import Studio-only dependencies (FastAPI, SQLAlchemy, API/storage modules); a CI test enforces this boundary.
- **Storage adapters**: local SQLite (WAL) plus folders; Vercel Postgres (Neon) plus Blob, with pgvector for dense search. The same SQLAlchemy models and Alembic migrations support both.
- **Evidence model**: gold answers and citations are stored as original-document locators (document, revision, page, character offsets), not chunk IDs.
- **Repository layout**:

```text
backend/src/rag_studio/   domain · runtime · adapters · application · api · storage · samples
frontend/                 React UI and Playwright E2E tests
docs/                     product spec, screen specs, ADRs, benchmark notes (mostly Korean)
deploy/                   local install scripts and Vercel staging helpers
scripts/                  setup, smoke tests, quality audit scripts, reproduce_p2_01b.py
tests/                    backend and contract tests
design/                   design tokens and screen mockups
```

## Development and checks

```bash
uv sync --locked

# Backend
uv run ruff check .
uv run pyright
uv run pytest

# Frontend
cd frontend
pnpm install --frozen-lockfile
pnpm lint && pnpm typecheck && pnpm test
pnpm e2e

# Secret scan
cd ..
uv run python scripts/check_secrets.py
```

CI (`.github/workflows/ci.yml`) runs backend tests on Windows and Linux with SQLite and on Ubuntu with PostgreSQL + pgvector, frontend checks, Playwright E2E with axe accessibility checks, token and secret checks, and smoke tests with a real local E5 embedding model and Ollama. Additional audit workflows cover individual quality experiments and run only when their relevant files change. Development conventions are in [CLAUDE.md](CLAUDE.md).

## Documentation

Most documents are written in Korean; the Korean README is [README.ko.md](README.ko.md).

- [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md) — Reader Gate measurements, thresholds and limits (the Claim → Evidence table) · [Korean](docs/P2_01B_READER_GATE.md)
- [docs/en/P2_01_BENCHMARK.md](docs/en/P2_01_BENCHMARK.md) — the unified free benchmark and the goals it missed · [Korean](docs/P2_01_BENCHMARK.md)
- [docs/en/P2_02_REAL_CALL_PREP.md](docs/en/P2_02_REAL_CALL_PREP.md) — Nebius real-call plan, budget gates, scan-table checklist (0 calls so far) · [Korean](docs/P2_02_REAL_CALL_PREP.md)
- [docs/PLAN.md](docs/PLAN.md) — product and technical specification (v3.1)
- [docs/SCREENS.md](docs/SCREENS.md) — screen specifications
- [docs/TASKS.md](docs/TASKS.md) · [docs/progress.md](docs/progress.md) — step checklist and development log
- [docs/ADR/](docs/ADR) — architecture decision records
- [docs/glossary.yaml](docs/glossary.yaml) — glossary of product terms (also shown in the app)
- [docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md) — local release candidate guide and limits
- [docs/PRODUCT_UPGRADE.md](docs/PRODUCT_UPGRADE.md) — product goals and readiness gates
- [deploy/vercel/README.md](deploy/vercel/README.md) — optional Vercel deployment notes
- [CLAUDE.md](CLAUDE.md) — development conventions and verification commands

## Status and limitations

- Early-stage, single-user tool (`0.0.1`). Multi-user, teams, and billing are out of scope.
- Local mode is the only supported run mode today; the Vercel path is prepared but not deployed or verified.
- Several retrieval and reasoning features are experimental and labeled as such in the app.
- Dense embeddings, reranking models, OCR, and LLM answers depend on optional models or providers; results depend on what is installed.
- The app is available in Korean and English. Documentation is Korean-first; English documentation is being added incrementally.
- Exported packages run without RAG Studio from Python, the command line, HTTP and MCP. See [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md).
- Benchmark results are published with their denominators and limits. Nebius has not been called yet. See Honest limits above.
- Remote and paid API calls are blocked by default and must pass budget and confirmation gates.

## License

MIT License © 2026 zciop. See [LICENSE](LICENSE).

## v1.0 now, v2.0 after 3/12

| | v1.0 — in the submission, by 2027-03-11 | v2.0 — planned after 3/12 |
|---|---|---|
| The one move | Reader Gate abstention (measured) + risky-page VL recovery with an A/B benchmark (planned, 0 calls so far) | Full Failure Graph with Memory and Twin |
| How you use it | Local Studio, node canvas, A/B benchmark, export a standalone package (Python · CLI · HTTP · MCP) | Core / UI / CLI / SDK / Server / Bench / Plugins as separate packages · `pip install rag-studio` · `Studio().build()` |
| Community | Node registry, templates, one-topic PRs — [CONTRIBUTING.md](CONTRIBUTING.md) | RAG Studio Hub — pipeline, benchmark, plugin, research and template sharing |
| Business | Free, local-first, MIT | Open core — managed cloud and organization features planned paid |

Nothing in the v2.0 column exists yet. Full scope line and the reason for it: [ROADMAP.md](ROADMAP.md) · [한국어](ROADMAP.ko.md)
