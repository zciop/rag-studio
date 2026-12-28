---
name: rag-document
description: Implement document parsing and multimodal recovery. Use for the corresponding RAG Studio task.
---
# Implement document parsing and multimodal recovery
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: cards/P3-01.md, cards/P3-04.md (paths relative to rag-v5).

Preserve original page, region, row, column, header and unit provenance. Compare local parsing against selective VL fixtures; detect risky regions. Test scans, charts, equations, multipage tables and shifted headers. No external upload or live calls without approval.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
