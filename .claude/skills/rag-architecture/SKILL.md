---
name: rag-architecture
description: Design zero-config RAG and adaptive routing. Use for the corresponding RAG Studio task.
---
# Design zero-config RAG and adaptive routing
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: cards/P4-01.md, cards/P4-02.md, cards/P3-05.md (paths relative to rag-v5).

Profile corpus and infer goal with optional correction. Compare feasible registry candidates under fixed budgets; prefer deterministic SQL for structured tasks where appropriate. Preserve independent export. Validate held-out quality, latency and cost; reject unsupported architecture claims.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
