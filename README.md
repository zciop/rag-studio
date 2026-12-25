# RAG Studio

**RecallRadar checks one product. RAG Studio proves your RAG A/B.**

*No citation, no claim — measured, not promised.*

RAG Studio is a local-first workbench to build, evaluate, optimize, and export RAG pipelines — so you can measure whether a change actually improved retrieval and answers before you ship it. Bring your own documents, wire a retrieval-and-answering pipeline on a node canvas, check every answer against the cited span of the original text, score it on a fixed question set under identical conditions, compare candidates, and export a standalone package that runs without the Studio.

It runs on your own machine (SQLite and local folders on `127.0.0.1`) and works without a paid API: keyword search (BM25), sample projects, and retrieval evaluation are usable offline. Optional installations add dense embeddings, local LLMs, OCR, and external model providers.

> **Status:** early-stage (`0.0.1`) and under active development. Local mode is the primary path. The optional Vercel deployment path is prepared in `deploy/vercel/` but has not been deployed. The interface is available in Korean and English; most documents are in Korean, and the Korean README is [README.ko.md](README.ko.md).

## Claim → Evidence

One change — a **Reader Gate** in front of the answer — measured on a fixed benchmark (seed `p2-01`: 300 answerable questions + 100 not-in-corpus questions per language, plus 100 trap questions for English; KorQuAD 1.0 dev and SQuAD 2.0 dev). Every number below is quoted from [docs/P2_01B_READER_GATE.md](docs/P2_01B_READER_GATE.md) (PR #17, measured 2026-12-25 UTC; paid external API calls: 0):

| Claim (Reader Gate off → on) | P2-01 baseline | + Reader Gate | Denominator | Source |
|---|---|---|---|---|
| Korean — answers to questions whose answer is not in the corpus | 17 / 100 | **1 / 100** | 100 not-in-corpus questions | §0, §3 |
| Korean — key facts retained | 85.3% (256/300) | **92.7% (278/300)** | 300 answerable questions | §0, §3 |
| Korean — abstention on answerable questions (lower is better) | 3.3% (10/300) | 3.7% (11/300) | 300 answerable questions | §0, §5 |
| English — answers to trap questions | 86 / 100 | **8 / 100** | 100 trap questions | §0, §3 |
| English — key facts retained | 80.3% (241/300) | **88.7% (266/300)** | 300 answerable questions | §0, §3 |
| English — abstention on answerable questions (lower is better) | 9.3% (28/300) | 9.0% (27/300) | 300 answerable questions | §0, §5 |

The rule behind those numbers is deterministic and needs no model download to check: `backend/src/rag_studio/runtime/reader_gate.py` — Korean opens at cross-encoder `logit ≥ 1.026` (plus a span-sentence model), English at QA `margin ≥ 6.33`. Thresholds were selected on a separate tune split and checked once on bench. Run the [one-line check](#one-line-reproducibility) below to re-verify the policy, its score boundaries, and the arithmetic of this table offline.

### Honest limits (read before quoting the table)

- **What this is:** an offline re-score of the `exp/reader-probe` CI run (run `51736124008`, 7/7 jobs green). The score logs are not stored in the repository and no model was re-run for these numbers.
- **Not a pre-registered holdout:** the benchmark set is a same-seed validation set (§6 of the document); new questions or the P2-02 cross-check still have to confirm it.
- **Not yet on the query path:** PR #17 ships the deterministic decision rule and its unit tests; the ONNX reader adapters and the wiring into `application/query.py` are the next step.
- **English headroom is 1–2 questions:** trap answers 8/100 against a ≤10/100 target and key facts 88.7% against ≥88%; another threshold from the same tune rule (5.24) sits right at 10/100.
- **Paid Nebius API calls: $0 so far.** The cross-check with `nvidia/Nemotron-3.5-Lightning` is scheduled for January 2027 under a $5 cap ([docs/P2_02_REAL_CALL_PREP.md](docs/P2_02_REAL_CALL_PREP.md)).
- **Live hosted demo: not yet.** A hosted URL is planned before the March 2027 deadline; today the app runs locally (see [Quick start](#quick-start-local)).
- **Local 7B generation: BLOCKED** — it exceeds the 60 s limit on a 4-core CPU, so the report covers the extractive answer path only.
- **Reader model licenses: `license: None`.** All three Hugging Face model cards leave the license field empty, so the models are opt-in installs only — not bundled, not in the SBOM.
- **Every number on this page is tied to a dated document with its denominator.** Where something has not been measured, it says so; nothing here is a promise.

## Why this is not another single-use RAG app

- **A fixed A/B benchmark with denominators.** Conditions have to match (snapshot, dataset version, metric definition) before two candidates are compared, and every score carries its denominator (`eligible`, `scored`, `failed`, `unsupported`, `excluded`, `N`) — an unsupported metric is N/A, never 0 or success. [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md) runs 1,400 questions across Korean/English, cross-lingual, dialogue, tables, charts and auto-optimization — and reports the three of seven goals it missed (key facts ≥90%, no-evidence answers ≤2%, auto-improvement 7/10) on its first page.
- **Abstention is a first-class metric.** Abstention accuracy, error vs. abstention, and "answered a question with no evidence" are separate columns, not an afterthought; the Reader Gate is tuned to keep abstention on answerable questions within +5%p (Korean +0.4%p, English −0.3%p).
- **Cell-level confidence with a human-escalation path — designed in.** Spreadsheet answers already return source row/cell addresses and the revision hash; the P2-02 scan-table experiment ([docs/P2_02_REAL_CALL_PREP.md](docs/P2_02_REAL_CALL_PREP.md) §7) stores a 0–1 confidence and page/coordinate evidence per cell, marks only deterministically verified cells as verified, and routes low-confidence cells to a human review list instead of the answer. This is a design with a fixed checklist, not a result yet.
- **Korean and English, tables and scanned tables included.** Korean (KorQuAD 1.0, Kiwi tokenizer) and English (SQuAD 2.0) are both benchmarked with the same rules; read-only Decimal aggregation covers CSV/XLSX merged headers, formulas and currency; scanned Korean table pages (20 pages, ~200 gold cells, A/B/C/D) are the next measured experiment.

## Visual preview

| Builder — pipeline canvas | Evaluation — every denominator shown | Experiments — A/B comparison + Pareto |
|---|---|---|
| ![Builder canvas](docs/screenshots/step04/P04-1440.png) | ![Evaluation result with denominators](docs/screenshots/step06/P13-1440.png) | ![Experiment comparison with Pareto chart](docs/screenshots/step07/P15-1440.png) |

These are committed E2E captures in `docs/screenshots/` (1280/1440/1920); the screens shown are the Korean UI, which switches to English with the `KO | EN` toggle. Screen specifications are in [docs/SCREENS.md](docs/SCREENS.md).

## One-line reproducibility

```bash
uv sync --locked
uv run python scripts/reproduce_p2_01b.py --verify   # readable checks + receipt
uv run python scripts/reproduce_p2_01b.py --json     # JSON receipt only
```

No network, no ONNX download, no paid call: the receipt records `reproduced_at`, `paid_calls: 0`, `cost_usd: 0.0`, `model_downloads: 0`, `network_calls: 0`. The script runs the deterministic Reader Gate policy on small synthetic Korean/English cases (answers at the threshold, abstains just below it, closes with no evidence, ignores span sentences for multi-chunk evidence), checks the score boundaries (`score ≥ threshold` opens, empty evidence closes), and re-checks the numbers printed in `docs/P2_01B_READER_GATE.md` — fraction-to-percentage arithmetic, thresholds, model IDs, `license: None`, 7B BLOCKED, paid calls 0. It exits non-zero if any check fails.

**Scope, stated plainly:** this is a policy and receipt verification, not a full re-run of the KorQuAD 1.0 / SQuAD 2.0 benchmark. The probe score logs are not in the repository; the full benchmark is driven by the workflows in `.github/workflows/` (see [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md) §7).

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
- **Spreadsheet calculations**: read-only Decimal aggregation over CSV and XLSX, including merged cells, multi-row headers, saved formula results, currencies, fiscal years, two-sheet lookups, and a read-only SQL view, returning the source row/cell addresses and revision hash.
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

See [deploy/vercel/README.md](deploy/vercel/README.md). Local data is not synchronized automatically; `.rsproj` files are imported explicitly. This path is prepared, but deployment, real Postgres/Blob connections, and remote jobs longer than 300 seconds are not yet verified.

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

- [docs/P2_01B_READER_GATE.md](docs/P2_01B_READER_GATE.md) — Reader Gate measurements, thresholds and limits (the Claim → Evidence table)
- [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md) — the unified free benchmark and the goals it missed
- [docs/P2_02_REAL_CALL_PREP.md](docs/P2_02_REAL_CALL_PREP.md) — Nebius real-call plan, budget gates, scan-table checklist (0 calls so far)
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
- Benchmark results are published with their denominators and limits; the Reader Gate numbers in this README are an offline re-score, not yet wired into the query path, and the paid Nebius cross-check has not run yet. See Honest limits above.
- Remote and paid API calls are blocked by default and must pass budget and confirmation gates.

## License

MIT License © 2026 zciop. See [LICENSE](LICENSE).

## v1.0 now, v2.0 after 3/12

| | v1.0 — in the submission, by 2027-03-11 | v2.0 — planned after 3/12 |
|---|---|---|
| The one move | Reader Gate abstention + risky-page VL recovery, proven by an A/B benchmark | Full Failure Graph with Memory and Twin |
| How you use it | Local Studio, node canvas, A/B benchmark, export a standalone package (Python · CLI · HTTP · MCP) | Core / UI / CLI / SDK / Server / Bench / Plugins as separate packages · `pip install rag-studio` · `Studio().build()` |
| Community | Node registry, templates, one-topic PRs — [CONTRIBUTING.md](CONTRIBUTING.md) | RAG Studio Hub — pipeline, benchmark, plugin, research and template sharing |
| Business | Free, local-first, MIT | Open core — managed cloud and organization features planned paid |

Nothing in the v2.0 column exists yet. Full scope line and the reason for it: [ROADMAP.md](ROADMAP.md) · [한국어](ROADMAP.ko.md)
