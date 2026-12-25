# Contributing to RAG Studio

Thanks for stopping by. RAG Studio is still small (version `0.0.1`, one maintainer, lots of AI-assisted code), and every careful pair of eyes helps — a bug report, a translation fix, a test for something that broke on your machine.

This page is what I'd tell a friend who wants to send a first PR. If anything here is unclear, open an issue and ask; the README is not a better place to guess from.

한국어 안내: [CONTRIBUTING.ko.md](CONTRIBUTING.ko.md)

## The few things we won't bend on

RAG Studio exists to show whether a RAG change actually helped. That only works if the numbers can be trusted, so:

1. **No number without a measurement.** If you claim something got better, show the before/after on the same documents, the same questions and the same settings, with the denominator.
2. **Don't mix "not measured" and "zero".** Unmeasured is `—`, unsupported is N/A, failed is 0. They are three different things in this codebase and in its reports.
3. **Paid calls and outbound transfers are blocked by default.** Don't add a path that spends money or sends documents somewhere without a budget gate and an explicit approval.
4. **"Done" means you ran it.** Paste the command or the test you ran. A green test is evidence; a confident sentence is not.

## Run it in about a minute (no API key)

You need [uv](https://docs.astral.sh/uv/) (it brings Python 3.12). For the web UI you also need Node.js LTS and pnpm 9 (`npm install -g pnpm@9`).

```bash
git clone https://github.com/zciop/rag-studio.git
cd rag-studio
uv sync --locked          # the first download is a few minutes

# Fastest check: no network, no model download, no API key.
# Re-checks the Reader Gate thresholds and the arithmetic printed in docs/P2_01B_READER_GATE.md.
uv run python scripts/reproduce_p2_01b.py --verify

# The Studio itself: BM25 keyword search, the sample project and retrieval
# evaluation all work offline, no account or key needed.
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..
uv run rag-studio --local
# then open http://127.0.0.1:8765/
```

A few things worth knowing:

- The bundled sample project is 6 made-up company policy documents with 20 questions (also in English). It runs with BM25 + the Kiwi Korean tokenizer, so it needs no model download.
- If you want to poke at dense retrieval without downloading a model, the `hash` embedder is a deterministic test embedder. Good for wiring and tests, useless for quality numbers — and the UI labels it as test-only.
- On Windows: `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1` once, then `scripts\start-local.ps1`.
- Local mode ignores cloud database settings and binds only to `127.0.0.1`.
- After the first install, the offline path (BM25, sample project, retrieval evaluation) works with no internet at all.

## Where things live

```text
backend/src/rag_studio/runtime/   the execution engine (rag_runtime) — ships unchanged in exports
                                  and must not import Studio-only modules (a CI test enforces this)
backend/src/rag_studio/domain/    schemas, PipelineSpec, node registry
backend/src/rag_studio/application/, api/, adapters/, storage/
frontend/                         React UI (KO/EN) and Playwright E2E tests
docs/                             measurements, specs, ADRs, screen specs (mostly Korean)
scripts/                          setup, smoke tests, benchmark scripts, lint_tokens.py, check_secrets.py
tests/backend/                    backend and contract tests
design/tokens.css                 the only place colours, sizes and spacing are allowed to live
```

## Before you send a PR

- **One PR, one topic.** A fix, a refactor and a translation in one PR takes three times as long to review and is harder to undo. Small PRs get merged faster.
- **No unmeasured numbers.** If your change touches retrieval or answer behaviour, put the before/after in the PR — same dataset, same snapshot, same metric definition, and the denominator (`eligible`, `scored`, `failed`). If you didn't measure it, write "not measured".
- **Run the checks.** This is the same list CI runs:

```bash
# backend
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest

# frontend
cd frontend
pnpm lint && pnpm typecheck && pnpm test
pnpm e2e            # needs the Playwright browsers: pnpm exec playwright install chromium

# docs-adjacent and safety checks
cd ..
python scripts/lint_tokens.py frontend/src
python scripts/check_secrets.py
```

- **Design tokens only.** Colours, font sizes, line heights, spacing and radii come from `design/tokens.css` through `var(--…)`. A hard-coded `#hex` or `16px` fails `lint_tokens.py`, and CI runs it — so run it before you push.
- **Never commit** API keys, `.env`, `*.db`, model weights, or documents you don't have the right to redistribute. `scripts/check_secrets.py` scans every tracked file.
- **New UI text needs Korean and English.** UI strings live in `frontend/src/i18n/` (`en.ts` for the screen text, `server-en.ts` for server messages). Tests fail when a string has no English, so don't add one language only.
- **New node or metric?** Add its term to `docs/glossary.yaml` as well — the app shows that glossary to users.
- **Don't edit `.github/workflows/` in a feature PR.** Open a separate PR if a workflow change is the point.
- Commit messages can be Korean or English; say what changed and how you checked it.

## Good first issues

Small, self-contained things that are genuinely useful. Pick one, comment on the issue, and ask if you get stuck.

1. **Add Reader Gate and Evidence DNA to the in-app glossary.** `docs/glossary.yaml` has 91 terms but is missing the two newest features. Follow the shape of an existing entry (Korean `term`, `short`, `analogy`, `when_to_change`, plus an `en` block) and keep the explanations in plain words — the glossary is for people meeting this idea for the first time.
2. **Translate one short doc to English.** The README says English docs are being added step by step. `docs/EXPERIMENT_ACCEPTANCE.md` is about 13 lines and a good start: add English to it (or a `.en.md` next to it) without changing the meaning or dropping any condition.
3. **English for one leftover Korean string.** `docs/P1_03_PRODUCT_STANDALONE.md` §2 notes that a few lines in downloaded reports and in the exported package's README are still Korean. Pick one, add the English text, and add or update the test that guards it.
4. **Bring a failing case from your own documents.** If Studio abstains on a question your documents clearly answer, or marks a quote as verified when it shouldn't, turn the smallest version of it into a regression test under `tests/backend/unit/` — with the expected behaviour in the name. A test that fails first is very welcome; we fix it together.
5. **Run it on your machine and open an issue with what broke.** Windows or macOS, clean venv, the sample project: the screen, what you clicked, what you expected, what happened instead. Screenshots help. A good bug report is a real contribution.

If an issue feels too big or too vague to start, say so in the comments and we'll split it into something you can finish in an evening.

## Review, CI and merge

- CI (`.github/workflows/ci.yml`) runs backend tests on Windows and Linux, a PostgreSQL + pgvector job, frontend lint/typecheck/tests on Windows and Ubuntu, Playwright E2E with axe accessibility checks, plus the token and secret checks. A PR needs it green.
- If a job sits in the runner queue and gets cancelled, or fails for something that looks like runner trouble, re-running the failed jobs usually clears it. Say so if it doesn't.
- I review in English or Korean, whichever you prefer. Small follow-up commits are fine; no need to squash before review.
- Changes to defaults, paid providers or anything that sends data out are the maintainer's call to merge — those need a measurement attached.

## License

RAG Studio is released under the **MIT License** (see [LICENSE](LICENSE)). By sending a pull request you agree that your contribution is released under the same license.

Model and data files are a separate story: models whose license is unclear or missing (for example, Hugging Face cards with an empty `license` field) are not bundled and not added to the repository, and datasets without redistribution rights are linked by URL and hash only. Don't add either to a PR.

## Questions

Open an issue — no question is too basic. If it helps, say which screen you were on, what you tried and what you expected. That's usually enough for someone to help.
