---
name: rag-evidence
description: Verify source evidence, citations and numerical claims. Use for the corresponding RAG Studio task.
---
# Verify source evidence, citations and numerical claims
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: cards/P3-01.md, cards/P3-03.md (paths relative to rag-v5).

Trace source revision through parsed cell, chunk, retrieval and claim. Check year, header, unit, sign, decimal and totals independently. Use VERIFIED, REVIEW, CONFLICT, REJECTED, UNKNOWN consistently. Unknown or conflicting evidence must not silently become verified. Inject swapped headers and hallucinated cells; test abstention and over-abstention.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
