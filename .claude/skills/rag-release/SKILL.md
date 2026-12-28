---
name: rag-release
description: Verify integration, independent export and submission readiness. Use for the corresponding RAG Studio task.
---
# Verify integration, independent export and submission readiness
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: release.md, cards/P5-07.md, cards/P5-08.md (paths relative to rag-v5).

Check actual CI, regression, clean-environment export, bilingual docs, licenses, reproducibility and evidence manifest. Record SHA, commands, model/data hashes, seed, denominator, costs and environment. Separate LOCAL/MOCK/LIVE/BLOCKED. Stop for merge, deployment and submission approval.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
