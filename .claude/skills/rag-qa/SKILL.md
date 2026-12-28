---
name: rag-qa
description: Verify browser routes and accessibility. Use for the corresponding RAG Studio task.
---
# Verify browser routes and accessibility
Read `rag-v5/START.md` and `rag-v5/STATE.md` if not already loaded. Read only relevant sections of: routes.md, screens.md, UX.md (paths relative to rag-v5).

Discover actual package scripts and route inventory. Use existing Playwright/Vitest/axe where available. Test all affected routes, loading/error/empty/permission states, locale switching without extra model calls, keyboard and responsive layout. Preserve raw failure logs and screenshots; report unrun routes.

## Completion
Use existing implementation and tests first. Report actual command, result, evidence path, unresolved risks and next card. Never claim unrun tests passed. Preserve current changes and approval gates. External tools are optional; consult `references/TOOLS.md` before installing anything.
