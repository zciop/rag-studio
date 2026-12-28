---
name: rag-evaluation
description: Build automatic evaluation and independent test sets. Use for the corresponding RAG Studio task.
---
# Build automatic evaluation and independent test sets
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: cards/P4-03.md, cards/P5-01.md, cards/P5-02.md (paths relative to rag-v5).

Split by source/template before generation. Verify synthetic gold against original evidence; separate dev and held-out test. Report denominator, missing values, uncertainty and judge agreement. Never tune on held-out or replace real results with fixtures.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
