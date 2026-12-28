---
name: rag-ux
description: Implement global bilingual adaptive UX. Use for the corresponding RAG Studio task.
---
# Implement global bilingual adaptive UX
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: UX.md, screens.md, cards/P4-05.md, cards/P4-06.md, cards/P4-07.md (paths relative to rag-v5).

Reuse existing tokens and components. One primary decision, progressive disclosure, explainable defaults, real progress and recovery. Preserve independent interface/document/answer language. Check natural Korean and English, role workflows, 360/768/1440 widths, keyboard and reduced motion.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
