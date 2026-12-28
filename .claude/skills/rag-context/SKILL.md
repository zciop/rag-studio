---
name: rag-context
description: Resume work and minimize repeated context. Use for the corresponding RAG Studio task.
---
# Resume work and minimize repeated context
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: START.md and STATE.md (paths relative to rag-v5).

Read current card and changed symbols first. Record SHA, active card, decisions, test commands, failures and next action. Preserve existing state. After two unsuccessful attempts change hypothesis; do not erase dirty work. Use compact handoff, not repeated full repository reads.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
