# Optional tools: audit before installation
These are candidates, not installed or runtime-verified. Use existing equivalent tools first. Check official README, license, pinned release, Windows/Desktop support, dependencies and network/permissions; show exact command and request approval before running external installers. Do not execute remote scripts blindly or enable unrestricted MCP permissions.

| Tool | Upstream | Use |
|---|---|---|
| Anthropic skills | https://github.com/anthropics/skills | Skill creator, PDF, XLSX, frontend, webapp testing, MCP builder; install only relevant official skills via supported Desktop UI |
| Serena | https://github.com/oraios/serena | Symbol search; optional MCP after permission review |
| RTK | https://github.com/rtk-ai/rtk | Output compression; preserve raw failures |
| Usage analyzer | https://github.com/SingggggYee/claude-usage-analyzer | Local usage analysis; inspect privacy and availability |
| Vercel skills | https://github.com/vercel-labs/agent-skills | React rules only, exclude Next-specific rules |
| Superpowers | https://github.com/obra/superpowers | Optional targeted debugging, avoid duplicate workflow |
| Docling | https://github.com/docling-project/docling | Local document parsing and provenance |
| PaddleOCR | https://github.com/PaddlePaddle/PaddleOCR | Local OCR and layout comparison |
| DSPy / AutoRAG | https://github.com/stanfordnlp/dspy ; https://github.com/Marker-Inc-Korea/AutoRAG | Compare optimization and architecture search |
| Ragas / DeepEval | https://github.com/explodinggradients/ragas ; https://github.com/confident-ai/deepeval | Independent evaluation, disable default remote judges |
| Promptfoo / Phoenix | https://github.com/promptfoo/promptfoo ; https://github.com/Arize-ai/phoenix | Local regression and tracing |
| RAGFlow / Optuna / DuckDB | https://github.com/infiniflow/ragflow ; https://github.com/optuna/optuna ; https://github.com/duckdb/duckdb | Comparison, budget search, deterministic tables |
| BEIR / MTEB | https://github.com/beir-cellar/beir ; https://github.com/embeddings-benchmark/mteb | Licensed benchmark subsets |

Python/TypeScript LSP, Playwright and axe: prefer existing project configuration. Never add every dependency at once. Compare baseline and candidate in isolated environment, document license and measured benefit, remove unused dependencies only with approval. No model downloads or external calls without approval. Desktop plugin installation may require manual UI interaction; mark blocked if unavailable.
