# RAG Studio

**Your team's RAG answers questions the documents never answer — and looks better when it does. Prove every change fixed it: same questions, before/after, and [`abstention accuracy`](docs/en/P2_01B_READER_GATE.md).**

RAG Studio is a local-first workbench that treats **abstention accuracy** — how often a RAG stops when the document does not hold the answer, and how often it keeps answering when it should — as a first-class metric. Bring your documents, wire a pipeline on a node canvas, check every answer against the cited span of the original text, score it on a fixed question set under identical conditions, and export a standalone package that runs without the Studio.

- **Problem:** a RAG change that looks better in a demo can quietly answer more questions it should refuse. RAG Studio measures both sides on the same questions and shows the denominator.
- **Result so far:** with the same retrieval, turning on a small local reading model (Reader Gate) cut answers to unanswerable English trap questions from 71/100 to 11/100, and raised answers that contain the correct fact from 74.3% to 87.7%, on questions set aside before the run. It still misses the goals we set. The weakest results are on this page too: with the default settings, 6.0% of questions that need several documents were answered correctly, and 46.5% of unanswerable single-document questions got an answer anyway. [Table and limits](#claim--evidence).
- **Open first (no install, no sign-in, $0):** [a wrong cell from our own app · 1-minute Replay · Silent Failure Museum · 30-second quiz](https://zciop.github.io/rag-studio/) — one static page ([source file](docs/replay/index.html)) · [public table-failure sample](benchmarks/public_tables/README.en.md) · [pre-registration for the Nebius live run](docs/en/P2_02_PREREGISTRATION.md)
- **Role of Nebius and NVIDIA Nemotron:** `nvidia/Nemotron-3.5-Super-VL` on Nebius Token Factory is there to read only the page regions that local parsing cannot (scans, charts, formulas and pictures), and a cheaper Nemotron model to cross-check the gate. The connection, budget lock, receipts and screens are built and tested against a mock server. **Real calls so far: 0**, so there is no Nebius result on this page yet. Real calls are planned for January and February 2027 ([plan](docs/en/P2_02_REAL_CALL_PREP.md), [pre-registration](docs/en/P2_02_PREREGISTRATION.md)).
- **Try it:** [Quick start](#quick-start-local). It runs on your own machine (SQLite and local folders on `127.0.0.1`) and needs no paid API.

![Playground: an answer with its cited source, English UI](docs/screenshots/en/playground.png)

> **Status:** early-stage (`0.0.1`), single-user, local mode only. The interface is in Korean and English. Most working documents are in Korean; the ones that back the claims on this page have English versions in [docs/en](docs/en). Korean README: [README.ko.md](README.ko.md).

## Built since December 18, 2026 (new vs existing)

RAG Studio existed before the hackathon: first commit December 1, 2026, and 692 commits by `4ae4be6` (December 16) built the local Studio. Everything below was added between December 18 and 26, 2026 (PR #1 to #32) and can be checked with `git log --since=2026-12-18`.

1. **Abstention accuracy, measured.** Reader Gate — a local reading model that refuses when evidence is weak — became an answer-node setting shared by Playground, evaluation and exports: English trap questions answered 79/100 → 8/100, and on new questions 71/100 → 11/100 (#17, #19, #27).
2. **A fixed 1,400-question public benchmark.** Goals written down before measuring, denominators on every score, and the goals it missed published on page one (#16, #28).
3. **Evidence and a failure-to-fix loop.** Literal quote check, per-cell confidence, formula cells labeled as saved results, four failure tags with a one-click before/after rerun on the same questions (#20, #21, #23, #25).
4. **Nebius Token Factory + `nvidia/Nemotron-3.5-Super-VL` slot.** Per-page scan reading with budget reservation, receipts, retry rules and a confirmation screen — mock-tested, **0 real calls so far** (#2, #17, #26).
5. **Public proof and packaging.** Full English UI, responsive light/dark themes, localhost-only server, export to Python/CLI/HTTP/MCP — plus the public table-failure sample, the Silent Failure Museum with a 30-second quiz, and the pre-registered VL experiment plan (#3, #5, #6, #8, #15, #24, #32).
6. **Offline checkers for any RAG or PDF.** An answer scorer with a pull-request gate, a table safety check for PDFs, and three smaller tools (#30, #31). They are separate commands, not part of the app's answers: [Offline tools](#offline-tools-run-from-source).

**Added on December 28 and 29 (PR #36 to #41).** All of it runs locally, with 0 external calls and $0:

- **Numbers from tables** are checked against their row, column, year and unit. Two values that conflict are both shown, and a value that cannot be confirmed is held back (#36).
- **Damaged regions** on PDF pages are found one by one. Tables and columns are rebuilt locally; scans, charts, formulas and pictures wait for a picture reader, which has only been tested with **mock** answers (#37).
- **Source analysis, automatic setup and automatic question drafts** from your own documents. The drafts count toward a score only after you review them (#38, #41).
- **One approval gate** for every way of applying a setup: a change that loses correct answers or adds wrong or unsupported ones is not applied (#39).
- **A purpose interview and four work tools** (review questions, evidence for each claim, setup check, problems and requirements). They work by rules and call no model (#39).
- **Language switching on every screen** without losing input, running jobs or answers (#40).

## Claim → Evidence

**One setting changed, everything else equal.** Every pair uses the same questions, the same retrieval (BM25 + multilingual E5) and the same extractive answer settings; only the Reader Gate is switched. Measured on December 26, 2026 through the product's own question API, with real local models on GitHub runners. Each set has 300 answerable and 100 not-in-corpus questions per language, plus 100 English trap questions written to look answerable (KorQuAD 1.0 dev, SQuAD 2.0 dev).

| Reader Gate off → on | New questions, fixed before the run | Benchmark questions (P2-01) |
|---|---|---|
| English: answered a trap question | 71/100 → **11/100** | 79/100 → **8/100** |
| English: answered a question that is not in the corpus | 8/100 → **3/100** | 10/100 → **5/100** |
| English: answer contains the correct fact | 74.3% → **87.7%** (263/300) | 74.0% → **89.0%** (267/300) |
| English: refused a question it could have answered | 17.7% → **11.0%** | 17.3% → **9.0%** |
| Korean: answered a question that is not in the corpus | 9/100 → **4/100** | 5/100 → **1/100** |
| Korean: answer contains the correct fact | 81.3% → **93.3%** (280/300) | 80.3% → **96.0%** (288/300) |
| Korean: refused a question it could have answered | 10.3% → **5.7%** | 8.3% → **3.0%** |

The new questions, the thresholds and the goals were committed before the run ([benchmarks/reader-gate-new-questions-v1.json](benchmarks/reader-gate-new-questions-v1.json)). None of them was used to pick a threshold. Details: [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md).

### December 26 quality update (PR #29) — measured, goals still missed

| Goal (written first) | First run | New questions, before → after | Verdict |
|---|---|---|---|
| Table questions correct ≥ 90% | 27/100 | 25.0% → **43.0%** (86/200) | **FAIL** |
| English: answer contains the correct fact ≥ 90% | 87.7% | 91.0% → **92.7%** (278/300) | PASS |
| English: answered without evidence ≤ 2% | 7% | 6.0% → **5.5%** (11/200) | **FAIL** |
| Auto-improvement ≥ 7/10 | 6/10 | 6/10 → **7/10** | PASS |

- **Trade-off, stated plainly:** lowering the unsupported-answer threshold to the 2% goal drops correct facts to about 80%. With the free local models the two goals cannot be met together.
- The first-run 87.7% and 7% were measured on different new questions, so the effect is the same-new-questions column. Table calculation and the English evidence check are new settings, **off by default**. **Paid API calls: $0.** [Details](docs/en/P2_01_BENCHMARK.md)

### December 28–29 update (v5) — new rules, no gain on public questions

Default settings, extractive answers, measured once after the rules were fixed. Local only, 0 external calls.

| Questions | Correct | Wrong | Stopped | Answered without evidence |
|---|---|---|---|---|
| One document (KLUE-MRC, TyDi QA) | 436/800 (54.5%) | 245/800 | 119/800 | **279/600 (46.5%)** |
| Several documents (MuSiQue) | **48/800 (6.0%)** | 484/800 | 268/800 | 21/286 (7.3%) |
| Look-alike documents we made up, before → after | 4/240 → 76/240 | 112/240 → 48/240 | 124/240 → 116/240 | 36/196 → 16/196 |

- **Public questions: no improvement.** All 2,486 of them got the same verdict before and after. The gain appears only when documents look alike and the question names one of them, and we wrote that set ourselves.
- **Tables, 400 questions set aside, table calculation on:** correct 171/400 → 169/400, wrong 210/400 → 179/400, stopped 19/400 → 52/400. Fewer wrong numbers, bought with more stops and 2 correct answers lost.
- **Damaged PDFs, 36 files we made:** local rebuilding took correct answers from 16/68 to 39/68. It still answered 25/36 of the unanswerable questions (30/36 before). Results with a picture reader exist only with mock answers and are not model performance.
- Raw results: [rule comparison](rag-v5/results/p4-rule-isolation.json) · [tables](rag-v5/results/p3-final-holdout.json) · [damaged PDFs](rag-v5/results/p3-06-recovery-sealed.json). Notes (Korean): [rag-v5/STATE.md](rag-v5/STATE.md)

### Honest limits (read before quoting the table)

- **Goals.** The goals written before measuring were a correct fact in at least 90% of answers and unsupported answers in at most 2%. **On new questions neither language meets both.** Korean meets the first (93.3%) and misses the second (4%). English misses both (87.7%, and 14/200 = 7%).
- **After the update on December 26** (table above) the English gate also checks its best passage with the Korean gate's reranker; table calculation and the English evidence check are off by default, and the 2% goal is still missed (5.5%).
- **New questions, partly familiar text.** The new questions were never used before, but many of them come from the same Wikipedia paragraphs as earlier ones, because the public sets are small.
- **Against the plain keyword (BM25) default** several things change at once, so that comparison does not show the effect of the gate. The default answers 86/100 trap questions with 80.3% correct facts in English, and 17/100 not-in-corpus questions with 85.3% in Korean.
- **Wrong cells still get through on tables.** In a small check (one Census table, 35 questions, 30 of them with an answer in it), turning the gate on gave 4 correct answers and 6 from the wrong cell (4 wrong column, 2 wrong row); 18 stopped and 2 held no table value. With the gate off there were 0 correct and 0 wrong cells. Asked for a 2022 value, the app answered with 2023. This was measured on December 26; the table rules added since then have not been run on these questions. [Questions, raw answers and scorer](benchmarks/public_tables/census_columns/README.md)
- **Off by default.** The gate needs models of 1.7 to 2.3 GB per language, installed from Settings, and adds about 1.7 seconds (English) to 2.2 seconds (Korean) per question on a 4-core CPU, computed from the per-passage time. The three model cards state no license, so the models are never bundled.
- **Extractive answers only.** Answers written by a 7B local model mostly exceed the 60-second limit on a 4-core CPU, so they could not be measured fully.
- **Quotes.** "Quote found in source" means the characters match. It does not mean the answer is right, and paraphrased answers are shown as "not a literal quote".

## How is this different from Ragas / DeepEval / LangSmith?

| Tool | Main role | Before/after A/B judge | `abstention` as a first-class metric | Risky-page VL recovery | Verification receipt · MCP export |
|---|---|---|---|---|---|
| `Ragas` / `DeepEval` | Scoring libraries | △ assemble it yourself | ✕ | ✕ | ✕ |
| `LangSmith` | Tracing and observability | △ tied to a hosted platform | △ custom metric | ✕ | ✕ |
| **RAG Studio** | **Improvement-verification workbench** | **○ same conditions, automatic** | **○ built in** | **△ mock-tested, 0 real calls: only the regions local parsing cannot read** | **△ MCP export built in; receipt checker is a separate script** |

## Why this is not another single-use RAG app

- **A fixed A/B benchmark with denominators.** Conditions have to match (snapshot, dataset version, metric definition) before two candidates are compared, and every score carries its denominator (`eligible`, `scored`, `failed`, `unsupported`, `excluded`, `N`) — an unsupported metric is N/A, never 0 or success. [docs/en/P2_01_BENCHMARK.md](docs/en/P2_01_BENCHMARK.md) runs 1,400 questions from 7 public datasets across Korean/English, cross-lingual, dialogue, tables and charts, and reports the goals it missed on its first page: key facts ≥90%, unsupported answers ≤2%, and auto-improvement ≥70% (it fixed 6 of 10 planted problems in the first run).
- **Abstention is a first-class metric.** Abstention accuracy, error vs. abstention, and "answered a question with no evidence" are separate columns, not an afterthought.
- **A recorded replay anyone can open.** [The Replay](https://zciop.github.io/rag-studio/) opens with a wrong answer from our own app, then shows the same questions before and after, the Silent Failure Museum (four tables a local parser broke or missed: three from U.S. federal documents, one synthetic set) and a 30-second quiz — one static HTML file, no install, no sign-in, no network call, $0.
- **A public table-failure sample.** [benchmarks/public_tables](benchmarks/public_tables/README.en.md) lists two U.S. federal public-domain documents (Census P60-282, Federal Reserve Bulletin Oct 1995), 72 verified gold cells, 9 gold and trap questions — including the `684,29 lr` OCR misread that `needs_ocr = 0` lets through — and the synthetic 20-page scan-table set (240 cells, 40 questions).
- **Values read from pictures wait for a person.** Spreadsheet answers return the source row, cell address and revision hash. A value read from a scan or picture is confirmed automatically only when it matches the page's own text; everything else stays out of answers until you approve it. The path is built and tested with mock answers. How well a real model reads scanned tables is planned, not measured ([docs/en/P2_02_REAL_CALL_PREP.md](docs/en/P2_02_REAL_CALL_PREP.md)).
- **Korean and English, tables and scanned tables included.** Korean (KorQuAD 1.0, Kiwi tokenizer) and English (SQuAD 2.0) are both benchmarked with the same rules; read-only Decimal aggregation covers CSV/XLSX merged headers, formulas and currency; the synthetic 20-page Korean scan-table set (240 gold cells, 40 questions) is frozen by hash and the A/B/C/D experiment is pre-registered ([docs/en/P2_02_PREREGISTRATION.md](docs/en/P2_02_PREREGISTRATION.md)) — planned, not measured.

## Visual preview

| Builder — pipeline canvas | Evaluation — every denominator shown | Experiments — A/B comparison + Pareto |
|---|---|---|
| ![Builder canvas](docs/screenshots/en/builder.png) | ![Evaluation result with denominators](docs/screenshots/en/evaluation.png) | ![Experiment comparison with Pareto chart](docs/screenshots/en/experiment.png) |

Captured from the running app (December 26, 2026) with a made-up company handbook, by `frontend/e2e/shots/readme.shots.ts`. The numbers in these pictures come from 50 made-up questions and are not benchmark results. The `KO | EN` toggle switches the language. Screen specifications are in [docs/SCREENS.md](docs/SCREENS.md).

## Policy check (offline)

```bash
uv sync --locked
uv run python scripts/reproduce_p2_01b.py --verify   # readable checks
uv run python scripts/reproduce_p2_01b.py --json     # JSON only
```

This checks the rule and the arithmetic; **it does not reproduce the benchmark**. The script uses no network, model or paid call, so the zeros in its output are constants and not measurements. It runs the deterministic Reader Gate policy on small synthetic Korean/English cases (answers at the threshold, abstains just below it, closes with no evidence, ignores span sentences for multi-chunk evidence), checks the score boundaries (`score ≥ threshold` opens, empty evidence closes), and re-checks the numbers printed in `docs/P2_01B_READER_GATE.md` — fraction-to-percentage arithmetic, thresholds, model IDs, `license: None`, 7B BLOCKED, paid calls 0. It exits non-zero if any check fails.

To re-measure with the real models, run the `Studio Reader Gate benchmark` workflow (Reader Gate on and off through the product) or `Studio unified free benchmark` (everything else).

## Offline tools (run from source)

These work on your own files, with no model, no network and no paid call. **They are not connected to the Studio's ingestion or answers yet.** The package is not on PyPI, so run them from a clone after `uv sync --locked`. Their printed text is in Korean; JSON field names are in English.

| Tool | What it checks | Try it on files in this repo |
|---|---|---|
| Table safety check | Pages where a table may be misread, totals and growth rates that do not add up, tables cut off between pages | `uv run rag-studio table-check benchmarks/scan-tables-v1.pdf` |
| External RAG scorer | Accuracy, abstention accuracy and answers given without evidence, for any RAG's answers in JSONL | `uv run python scripts/judge_external.py --answers examples/pr-gate/answers.baseline.jsonl --gold examples/pr-gate/gold.jsonl` |
| Abstention tax curve | How the answer rate and the unsupported-answer rate trade off as the threshold moves | `uv run python scripts/abstention_tax_curve.py --items examples/abstention-tax/synthetic_scores.jsonl` |
| Table parser comparison | pypdf and pdfplumber side by side on one PDF; the Docling and VL rows are placeholders and run nothing | `uv run python scripts/table_parser_benchmark.py benchmarks/scan-tables-v1.pdf` |
| Cell receipt check | Whether a cell's text and page still match the original PDF, by hash. Nothing in the app writes these receipts yet | `uv run python scripts/verify_receipt.py --receipt receipt.json --pdf doc.pdf` |

- **Pull-request gate:** with `--baseline` and `--policy` the scorer exits with code 1 when abstention accuracy drops, and writes a comment draft. A workflow you can copy is in [docs/workflows/rag-studio-gate.yml](docs/workflows/rag-studio-gate.yml); it is not active in this repository.
- **Number copy lock** (`number_copy_lock.py`) is library code with tests only. It has no command and the app does not call it.

## What it does

- **Build:** a node canvas with 26 node types for indexing and query steps. The canvas, the engine and exported packages share one pipeline definition.
- **Start from your purpose:** answer up to eight questions, and the app analyzes your sources, compares candidate setups on drafted questions and saves one. An existing setup is never replaced without your approval.
- **Bring sources:** PDF, DOCX, Markdown, CSV, JSON, XLSX and images. Spreadsheet answers keep the sheet and cell address, and formulas are recalculated or labeled as saved results.
- **Evaluate:** question sets with evidence marked in the original text, retrieval and answer metrics with denominators, and per-question reports.
- **Improve:** A/B experiments under fixed conditions with 95% intervals, failed questions grouped by cause, and automatic search within a budget. Once a setup is active, a change is never applied without your approval.
- **Export:** a package that runs without the Studio from Python, the command line, HTTP or MCP. Source text, keys and models are left out by default.
- **Stay safe:** local only (`127.0.0.1`), other hosts and origins rejected, and paid or external calls blocked until you set a budget and confirm.

Full list and architecture: [docs/en/FEATURES.md](docs/en/FEATURES.md).

## Quick start (local)

### Prerequisites

- [uv](https://docs.astral.sh/uv/) — installs and manages Python 3.12 and backend dependencies
- [Node.js](https://nodejs.org/) LTS and pnpm 9 (`npm install -g pnpm@9`) — needed to build the UI from source

A packaged release wheel includes the built UI and does not require Node.js on the target PC. It is a release candidate, not a published release (see [docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md)); the commands below run from source.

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

# Secret scan, README numbers against their evidence files
cd ..
uv run python scripts/check_secrets.py
uv run python scripts/studio_readme_check.py
```

CI (`.github/workflows/ci.yml`) runs backend tests on Windows and Linux with SQLite and on Ubuntu with PostgreSQL + pgvector, frontend checks, Playwright E2E with axe accessibility checks, token and secret checks, and smoke tests with a real local E5 embedding model and Ollama. Additional audit workflows cover individual quality experiments and run only when their relevant files change. Development conventions are in [CLAUDE.md](CLAUDE.md).

## Documentation

Most documents are written in Korean; the Korean README is [README.ko.md](README.ko.md).

- [docs/en/FEATURES.md](docs/en/FEATURES.md) — all features and the architecture
- [docs/en/P2_01B_READER_GATE.md](docs/en/P2_01B_READER_GATE.md) — Reader Gate measurements, thresholds and limits (the Claim → Evidence table) · [Korean](docs/P2_01B_READER_GATE.md)
- [docs/en/P2_01_BENCHMARK.md](docs/en/P2_01_BENCHMARK.md) — the unified free benchmark and the goals it missed · [Korean](docs/P2_01_BENCHMARK.md)
- [docs/en/P2_02_REAL_CALL_PREP.md](docs/en/P2_02_REAL_CALL_PREP.md) — Nebius real-call plan, budget gates, scan-table checklist (0 calls so far) · [Korean](docs/P2_02_REAL_CALL_PREP.md)
- [docs/en/P2_02_PREREGISTRATION.md](docs/en/P2_02_PREREGISTRATION.md) — pre-registration of the January–February VL experiment: hypothesis, targets T1–T8, four arms, $3–5 hard cap, `TARGET MISSED` rule
- [Replay](https://zciop.github.io/rag-studio/) — first scene, 1-minute Replay, Silent Failure Museum, 30-second quiz (static HTML, $0, no network) · [source file](docs/replay/index.html)
- [benchmarks/public_tables/census_columns](benchmarks/public_tables/census_columns/README.md) — 35 questions on Census Table A-1: raw answers, settings, scorer
- [benchmarks/public_tables](benchmarks/public_tables/README.en.md) — public table-failure benchmark v1 (EN-1 Census, EN-2 Federal Reserve Bulletin), gold cells and trap questions · [한국어](benchmarks/public_tables/README.md)
- [docs/PLAN.md](docs/PLAN.md) — product and technical specification (v3.1)
- [docs/SCREENS.md](docs/SCREENS.md) — screen specifications
- [docs/TASKS.md](docs/TASKS.md) · [docs/progress.md](docs/progress.md) — step checklist and development log
- [docs/ADR/](docs/ADR) — architecture decision records
- [docs/glossary.yaml](docs/glossary.yaml) — glossary of product terms (also shown in the app)
- [docs/LOCAL_RELEASE.md](docs/LOCAL_RELEASE.md) — local release candidate guide and limits (short English section)
- [docs/RELEASE_GATE.md](docs/RELEASE_GATE.md) — release checklist, how to run it, and what is still open (Korean)
- [docs/PRODUCT_UPGRADE.md](docs/PRODUCT_UPGRADE.md) — product goals and readiness gates
- [deploy/vercel/README.md](deploy/vercel/README.md) — optional Vercel deployment notes
- [CLAUDE.md](CLAUDE.md) — development conventions and verification commands

## Status and limitations

- Early-stage, single-user tool (`0.0.1`). Multi-user, teams, and billing are out of scope.
- Local mode is the only supported run mode today; the Vercel path is prepared but not deployed or verified.
- Several retrieval and reasoning features are experimental and labeled as such in the app.
- Dense embeddings, reranking models, OCR, and LLM answers depend on optional models or providers; results depend on what is installed.
- The app is available in Korean and English. Documentation is Korean-first; English documentation is being added incrementally.
- Exported packages run without RAG Studio from Python, the command line, HTTP and MCP, with guides in both languages. The messages their commands print are in Korean. See [docs/P1_03_PRODUCT_STANDALONE.md](docs/P1_03_PRODUCT_STANDALONE.md).
- Benchmark results are published with their denominators and limits. Nebius has not been called yet. See Honest limits above.
- Not tried yet: real users' documents, answers written by a paid model, a clean physical PC, and usability tests with people.
- Remote and paid API calls are blocked by default and must pass budget and confirmation gates.

## v6.0 baseline (2026-12-30)

v6.0 is the **feature-complete baseline**. It does not mean that every acceptance check or research study is done.

- Features with code 63/63, acceptance passed 20/63 (19 by contract and regression tests, 1 by independent measurement). Two features failed independent measurement (agent integration C02, specialized agents C04), and research passed 0/14.
- Free independent evaluation (no paid API calls, small local model qwen2.5:1.5b): context trimming (C05) cut tokens by 30.6% and met its target. Most of that model's answers broke the citation format and scored zero, so this is weak evidence that answer quality holds. Adaptive architecture, evidence-causal fixes and architecture evolution (B03, D01, D05) could not be judged because too few documents could be downloaded.
- The 43 features still waiting for acceptance are sorted into real failures, too little data, waiting for an external model or host, waiting for human studies, and no measurement kit yet.
- [Final report](rag-v6/V6_FINAL_REPORT.md) · [Pending acceptance](rag-v6/V6_PENDING_ACCEPTANCE.md) · [Benchmark baseline](rag-v6/V6_BENCHMARK_BASELINE.md) · [Handover (install, evaluate, export, contracts)](rag-v6/V6_HANDOVER.md) (Korean)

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
