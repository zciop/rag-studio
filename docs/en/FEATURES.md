# Features and architecture

_Moved out of the README to keep it short. What is measured and what is not is on the [README](../../README.md#claim--evidence)._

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
