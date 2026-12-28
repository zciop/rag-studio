---
name: rag-cost
description: Optimize development context and product inference cost. Use for the corresponding RAG Studio task.
---
# Optimize development context and product inference cost
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: cards/P3-05.md, cards/P3-06.md, release.md (paths relative to rag-v5).

Separate Claude usage from product API usage. Deduplicate calls, cache by content/model/version, reprocess changed pages only, route simple work locally, cap retries and iterations. Measure actual usage where available, otherwise mark unknown. Do not sacrifice accuracy or hide increased abstention. No paid or external live calls.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
