# RAG Studio

**A local-first workbench to build, evaluate, optimize, and export RAG pipelines — so you can prove that a change actually improved retrieval and answers before you ship it.**

RAG Studio is a single-user tool for people who build retrieval-augmented generation (RAG) systems repeatedly — for competitions, side projects, or learning. Bring your own documents, wire a retrieval-and-answering pipeline on a node canvas, check answers against citations in the original text, evaluate with fixed metrics on a frozen question set, compare candidates under identical conditions, and export a standalone package that runs without the Studio.

It runs on your own machine (SQLite and local folders on `127.0.0.1`) and works without a paid API: keyword search (BM25), sample projects, and retrieval evaluation are usable offline. Optional installations add dense embeddings, local LLMs, OCR, and external model providers.

> **Status:** early-stage (`0.0.1`) and under active development. Local mode is the primary path. The optional Vercel deployment path is prepared in `deploy/vercel/` but has not been deployed. The interface and most documentation are currently in Korean; the original Korean README is [README.ko.md](README.ko.md).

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
docs/                     product spec, screen specs, ADRs, experiment notes (mostly Korean)
deploy/                   local install scripts and Vercel staging helpers
scripts/                  setup, smoke tests, quality audit scripts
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
- Dense embeddings, reranking models, OCR, and LLM answers depend on optional models or providers; results depend on what is installed. This README makes no performance claims.
- The app is available in Korean and English. Documentation is Korean-first; English documentation is being added incrementally.
- Exported packages run without RAG Studio from Python, the command line, HTTP and MCP. See [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md).
- A free benchmark over public Korean and English data measures retrieval, answers, tables, charts and auto-optimization, and reports missed goals as failures. See [docs/P2_01_BENCHMARK.md](docs/P2_01_BENCHMARK.md).
- Remote and paid API calls are blocked by default and must pass budget and confirmation gates.

## License

MIT License © 2026 zciop. See [LICENSE](LICENSE).
