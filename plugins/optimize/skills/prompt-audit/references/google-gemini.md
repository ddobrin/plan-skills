# Google Gemini Prompt & API Audit Reference

Load this reference whenever Step 0 resolves the target to **Gemini**, **cross-model**, or **mixed** (with Gemini surfaces). Ground all Gemini-specific findings in the documented model and API behaviors below.

- **Current flagship & active models (as of late 2026):**
  - **Gemini 4 family** (unified 1M input+thinking+output context window, 64K default / up to 1M long decode, implicit caching only, native thinking):
    - `gemini-4-carbon` — strongest deep-reasoning model (`thinking_level`: `low`, `medium` [default], `high`).
    - `gemini-4-neon` — fast frontier intelligence (`thinking_level`: `low`, `medium`, `high` [default], `xhigh`).
    - `gemini-4-hydrogen` — fast, high-efficiency everyday coding/agentic model (`thinking_level`: `low`, `medium`, `high` [default], `xhigh`).
    - `gemini-4-argon` — efficient frontier reasoning model (`thinking_level`: `low`, `medium` [default], `high`).
  - **Gemini 3.x active models** (1M input / 64K output):
    - `gemini-3.8-flash` (`thinking_level`: `low`, `medium` [default], `high`; `minimal` errors).
    - `gemini-3.6-flash` (replaces deprecated `gemini-3.5-flash`).
    - `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` (high-throughput, `minimal` [default], `low`, `medium`, `high`).
- **Retired / deprecated model IDs to flag (`High`):** `gemini-1.0-*`, `gemini-1.5-*`, `gemini-2.0-*`, `gemini-2.5-*` (when migrating to Gemini 3/4), `gemini-3-pro-preview` (shut down March 2026), `gemini-3.5-flash` (deprecated, auto-routed to `gemini-3.6-flash`). *(Exception: keep `gemini-2.5-flash` with thinking off if explicitly documented for image segmentation workloads not supported on Gemini 3.x.)*
- **Live documentation sources:** `https://ai.google.dev/gemini-api/docs/latest-model`, `https://ai.google.dev/gemini-api/docs/thinking`, `https://ai.google.dev/gemini-api/docs/prompting-strategies`, `https://aistudio.google.com/llms.txt`.

---

## 1. Gemini API & SDK Fossils (Group 1b / Group 4)

| Fossil / Pattern | Target Impact | Confidence | Concrete Fix |
|---|---|---|---|
| **Legacy SDK (`google-generativeai` / `import google.generativeai as genai` / `@google/generative-ai`)** | Deprecated legacy SDK; lacks Gemini 3/4 Interactions API, `thinking_level`, automatic long-decode continuation, and modern thought-signature handling | High | Migrate to `google-genai` (`from google import genai`) or `@google/genai` |
| **`thinking_budget` (Gemini 2.5 token budget) or sending both `thinking_budget` and `thinking_level`** | Returns a hard **HTTP `400` (`INVALID_ARGUMENT`) validation error** on Gemini 4 (`gemini-4-carbon`, `gemini-4-neon`, `gemini-4-hydrogen`, `gemini-4-argon`); deprecated on Gemini 3.x, where sending both `thinking_budget` and `thinking_level` in one request also returns `400` | High | Replace with `thinking_level` (`low` / `medium` / `high` / `xhigh` where supported) and remove `thinking_budget` plumbing |
| **`thinking_level: "minimal"` on Gemini 4 or Gemini 3.8 Flash** | Returns **HTTP `400` (`INVALID_ARGUMENT`)** (`minimal` is only supported on Flash-Lite / earlier 3.x Flash, not Gemini 4 or 3.8 Flash) | High | Change to `"low"` (or `"medium"` default) and verify latency/cost |
| **Sampling parameters (`temperature`, `top_p`, `top_k`, `candidate_count`)** | Gemini 4 and Gemini 3.6+ ignore in-range custom sampling params with deprecation warnings (future `400`), reject out-of-range values with `400`, and reject `candidate_count`. Earlier Gemini 3 models degrade or loop when `temperature < 1.0` | High | Remove `temperature`, `top_p`, `top_k`, and `candidate_count` from request configs and clean up test assertions |
| **Explicit Context Caching (`cachedContents` / `caches.create` / `cached_content`) targeting Gemini 4** | Unsupported on Gemini 4 (Carbon, Neon, Hydrogen, Argon) and returns an error. Gemini 4 provides **implicit caching** automatically for prompts ≥ 4,096 tokens (95% discount on cache hits) | High | Remove explicit cache creation/TTL management and `cached_content` references; ensure stable prefix ordering for implicit caching |
| **Prefilled `model` turn (`contents` ending with `role: "model"`) or empty final user turn** | Rejected by Gemini 3.6+ / Gemini 4 turn validation rules; completion-style prefill forcing JSON (`{"role": "model", "parts": [{"text": "{"}]}`) breaks | High | Remove trailing `model` turns, ensure the final turn is a non-empty user turn, and switch JSON extraction to Structured Outputs (`response_schema` + `response_mime_type` or Interactions API `response_format`) |
| **Raw-text JSON tool calling in system instructions with zero declared tools** | Prompting Gemini 4 to emit custom JSON tool calls without native `tools` declarations can trigger `MALFORMED_FUNCTION_CALL` | High | Declare tools natively via Function Calling (`tools` / `function_declarations`), or enforce JSON shapes via Structured Outputs |
| **Low `max_output_tokens` caps (e.g., `<= 8192` or `< 32768`) on reasoning workloads** | Thinking tokens count against `max_output_tokens`; low caps cause `finish_reason: "MAX_TOKENS"` mid-thought with empty final text. Non-streaming REST calls on Gemini 4 also cap per hop at 32K–64K | High | Raise `max_output_tokens` to at least `32768` (`65536` for coding/agentic; higher with SDK `automatic_continuation=True` or `background=True` + `continuation_token` for >64K long decode). Control cost via `thinking_level`, not output truncation |
| **Stripping, rewriting, or duplicating `thought_signature` in stateless multi-turn `generateContent`** | Gemini 3/4 requires encrypted thought signatures returned unchanged across turns and tool-calling loops (strict validation on current turn). Copying one signature across parallel `functionCall` parts breaks validation | High | Prefer Interactions API (`previous_interaction_id`) for server-managed state; in `generateContent`, preserve prior model turns and each part's exact `thought_signature` verbatim, and include `call_id` and `name` on every `FunctionResponse` |
| **Short HTTP client timeouts (`30s`–`120s`) on `gemini-4-carbon` / `high`/`xhigh` routes** | Deep reasoning passes can take several minutes before first non-thinking token | Medium | Use streaming, background execution (`background=True`), or raise HTTP client timeouts to 15–20+ minutes for deep-reasoning routes |

**Greppable Gemini API Signals:**
- `google\.generativeai|@google/generative-ai`
- `thinking_budget|thinkingBudget`
- `thinking_level['"]?\s*[:=]\s*['"]minimal['"]`
- `cachedContents|caches\.create|cached_content|cachedContent`
- `candidate_count|candidateCount`
- `temperature|top_p|topP|top_k|topK` in Gemini `GenerateContentConfig` / `generation_config`
- `gemini-1\.|gemini-2\.0|gemini-2\.5|gemini-3-pro-preview|gemini-3\.5-flash`
- `role['"]?\s*[:=]\s*['"]model['"]` on the final turn of `contents`

---

## 2. Gemini 3.x / Gemini 4 Prompting & Behavioral Shifts (Group 1)

| Pattern in Prompt / Skill | Gemini 3/4 Behavior | Confidence | Action |
|---|---|---|---|
| **Verbose, persuasive, or overly elaborate prompt-engineering prose** | Gemini 3/4 reasoning models respond best to direct, concise instructions and can *over-analyze* elaborate rhetorical framing or layered prompt hacks designed for pre-reasoning models | Medium | `rewrite` to direct, concrete task and constraint statements |
| **Output-verbosity suppressors (`"be brief"`, `"do not elaborate"`, hard word caps) when detailed explanations are expected** | By default, Gemini 3/4 prefers direct, terse, efficient answers. Legacy anti-chattiness rules compound this and produce clipped or under-explained outputs | Medium | `remove` legacy suppressors; if a conversational or thorough explanation is needed, `add` an explicit positive verbosity/tone directive |
| **Instructions buried *before* huge context dumps in long-context prompts** | For large single-turn context inputs (books, codebases, transcripts), Gemini 3/4 grounds better when large static context precedes the query and the final instruction anchors explicitly (`"Based on the information above..."`) | Medium | `rewrite` user-turn assembly to place large data first and anchor the task at the end—while keeping the **system instruction** static at the prefix for implicit cache hits |
| **Mixed delimiter syntax (interleaving raw XML tags, Markdown headings, and ad-hoc `===` dividers inconsistently)** | Gemini 3/4 follows structured boundaries cleanly when one delimiter convention (XML tags *or* Markdown headings) is used consistently within a prompt | Low / Medium | `rewrite` to a single consistent structure when delimiter confusion is visible; otherwise `flag` |
| **Explicit chain-of-thought or `<scratchpad>` output scaffolds (`"outline your plan step by step before answering"`)** | Gemini 3/4 generates internal thinking automatically; forcing visible scratchpads duplicates thinking tokens and adds latency | High | `remove` the scaffold; tune reasoning depth via `thinking_level` (`low` / `medium` / `high` / `xhigh`) |
| **Static pre-tool narration rules causing `MALFORMED_FUNCTION_CALL`** | Rigid prose rules forcing specific text formats before every tool call can conflict with native function calling on Gemini 3.6+/4 | Medium | `remove` or relax pre-tool formatting mandates; test tool reliability under native function calling |
| **Manual frame-extraction / OCR scripts for video & dense media where native capabilities exist** | Gemini 4 and 3.6+/3.8 Flash support native `media_resolution` (`low`/`medium`/`high`/`ultra_high`) and opt-in agentic video understanding (dynamically adjusting frame rates and inspecting transcripts) | Medium | `rewrite` or `remove` rigid 1-FPS / manual OCR prose scaffolds; keep specialized zoom/crop tools only for ultra-dense technical drawings |

---

## 3. Gemini Caching Hygiene (Group 4)

Because **Gemini 4 uses implicit caching exclusively** (automatic on prefixes ≥ 4,096 tokens, 95% input discount):

- Keep `system_instruction`, tool declarations, and static reference blocks **byte-identical** at the start of every request.
- Flag any interpolation of `datetime.now()`, `uuid4()`, request IDs, per-user metadata, or unsorted dictionary/tool serialization (`json.dumps` without `sort_keys=True`) inside `system_instruction` or early `contents`—these silently destroy the 95% implicit cache hit rate.
- Move per-turn or per-user dynamic state into the latest user turn rather than mutating the prefix.
