# Nebius Token Factory + NVIDIA Nemotron 3.5 Super VL provider slot (Phase 2)

Optional, default-off paid slot for the Nebius AI Builder Hackathon (`nvidia/Nemotron-3.5-Super-VL`). It reuses the existing `openai_compat` provider kind — no new provider kind and no third-party router. The direct endpoint is `https://api.tokenfactory.nebius.com/v1` (OpenAI-compatible `/v1/chat/completions`, `Authorization: Bearer $NEBIUS_API_KEY`). The key is never stored: only the environment variable name `NEBIUS_API_KEY` is saved. Pricing shown by Nebius (checked 2026-12-23, model page `nebius.com/models/nvidia/Nemotron-3.5-Super-VL`): input $0.30 / output $0.90 per 1M tokens, cached input $0.06 — enter the KRW per 1,000-token price in Cost & usage before any call. Nebius AI Builder credits ($75 = $25 Token Factory + $25 AI Cloud + $25 Tavily) are a Phase 2 owner action.

## What is wired

- `domain/providers.py`: `nebius_preset()` (`id=nebius`, `kind=openai_compat`, `enabled=False`, `api_key_env=NEBIUS_API_KEY`).
- `runtime/llm.py`: `chat()` accepts multimodal `content` parts (text + `image_url` data URL) and an optional `response_format` (OpenAI-compatible structured output); the base URL keeps `/v1` only once for bases that already include it. Existing ollama / anthropic callers are unchanged.
- `application/budget.py`: `gate` / `reserve` / `call` take `extra_input_tokens` (vision image tokens that are not text), `response_format`, and `trust_env`; the existing external-transfer → zero-limit → unknown-price → estimate-over-remaining → confirmation gate is unchanged and runs before any network call.
- `adapters/nemotron_vl.py`: structured JSON schema (`PageOutput`: `blocks[]` of `{kind, text, citation}`), per-page multimodal messages, `parse_page_output`, and `parse_pdf_nemotron_vl` / `parse_image_nemotron_vl`. Each block stores the model-provided verbatim `citation` in `meta`, `verified=False`, `confidence=None`, and the result gets an `OCR_UNVERIFIED` warning. `available()` / `require_available()` fail closed with `VISION_DISABLED` when `NEBIUS_API_KEY` is absent.
- `application/vision_parse.py`: the only path that calls the paid vision model. Order: provider exists & enabled (`PROVIDER_DISABLED`) → OpenAI-compatible kind → direct Token Factory endpoint only (`VISION_ENDPOINT_INVALID`, routers rejected) → key env present → `budget.call` (reserve → call → settle). `parsers.parse()` refuses the `nebius-nemotron-vl` profile with `VISION_GATE_REQUIRED` so the pure parser can never bypass the gate.
- `application/sources.py`: source reparse options `ocr_profile="nebius-nemotron-vl"` (PDF) or `image_engine="nebius-nemotron-vl"` (PNG/JPG), plus `provider_id` (default `nebius`), `confirm_cost` (single reparse approval, never carried to the next revision) and optional `pages`. `confirm_cost` is required for every paid reparse.
- `frontend/src/routes/ModelsSettings.tsx`: "Nebius Token Factory (OpenAI 호환·유료)" preset button (fills the draft, `enabled=false`) and a per-provider on/off checkbox.

- Per-page safety: each page response is saved under the project files as soon as it arrives, so a later failure never buys the same page twice. Output that stops at the token limit (`finish_reason=length`, limit 8,192) is an error (`VISION_OUTPUT_TRUNCATED`), not a short table. Requests send `chat_template_kwargs: {"enable_thinking": false}` because reasoning tokens count toward the limit. Whether Nebius honours that switch is unverified until the first live call.
- `application/budget.py` retries only requests the provider refused (429, 529, connection failure). When it cannot tell whether a call was charged, it stops paid calls until the owner enters the real amount in Cost & usage.
- Screens: Sources → document → "Read scanned pages with Nemotron VL (paid)" shows the pages, the maximum cost and any blocker first. Models & API → "Check models (free)" compares the model IDs with `GET /v1/models`.

## Default-off and gate policy

Default configuration calls nothing: the provider preset is off, `external_transfer` defaults to `block`, the app budget is 0 KRW, and no price exists for the model. A paid call happens only after the owner enables the provider, allows external transfer, sets an app/project budget, enters the model price, and passes `confirm_cost: true` on that reparse. Text-layer PDF pages are not sent to the model: when `pages` is omitted only pages without a text layer (`needs_ocr_pages`) go to Nemotron VL, and a PDF with a text layer makes zero calls. A run reads at most 10 pages; running it again reads the next ones without resending pages already read.

## Phase 2 live-run procedure (not done in this PR)

No live Nebius key exists yet — all tests use `httpx.MockTransport` (zero paid calls). To run for real after the owner provides credits:

1. Put the Nebius key in the environment as `NEBIUS_API_KEY` (never in settings or the repo).
2. Settings → AI models & API: add the Nebius preset, save, then switch it on. Enter the KRW price for `nvidia/Nemotron-3.5-Super-VL` in the price table with the date checked.
3. Security: change external transfer to "ask". Cost & usage: set app and project budgets above the estimate.
4. Press "Check models (free)" and run the connection test once. Then use the button on the document screen, or reparse one scanned PDF or table image with `{"ocr_profile": "nebius-nemotron-vl", "confirm_cost": true}` (or `image_engine` for images); check the revision's `parse_error.warnings`, block citations, and the usage record cost.
5. Record the live run log and cost table separately; do not present them as verified until executed.
