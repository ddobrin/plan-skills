# Anthropic Claude Prompt & API Audit Reference

Load this reference whenever Step 0 resolves the target to **Claude**, **cross-model**, or **mixed** (with Claude surfaces). Adapted from Anthropic's [`prompt-audit.md`](https://github.com/anthropics/skills/blob/main/skills/claude-api/shared/prompt-audit.md), `model-migration.md`, and `prompt-caching.md`.

- **Current active models (as of late 2026):**
  - `claude-opus-5-5` (default `effort: "medium"`, thinking always on; `thinking: {type: "disabled"}` and forced `tool_choice` return `400`).
  - `claude-sonnet-5-5` (default `effort: "medium"`, `thinking: {type: "disabled"}` returns `400`—use adaptive thinking at `low` effort or `{type: "between_tools"}`; forced `tool_choice` returns `400`).
  - `claude-haiku-5-5` (1M context / 128K output, adaptive thinking with `effort`, default `medium`).
  - `claude-fable-5-2` / `claude-fable-5-1` / `claude-fable-5` / `claude-mythos-5-1` (always-on thinking, forced `tool_choice` returns `400`, preserved thinking enforced).
  - Earlier 4.x active targets (`claude-opus-4-6`, `claude-sonnet-4-6`, `claude-opus-4-7`, `claude-opus-4-8`, `claude-opus-5`, `claude-sonnet-5`): confirm exact breaking-change thresholds in the table below before claiming a `400` error.
- **Retired / dated model pins to flag (`High`):** `claude-2*`, `claude-instant*`, `claude-3-*`, `claude-3-5-*`, `claude-3-7-*`, and Claude 4.0–4.5 (`claude-sonnet-4*`, `claude-opus-4-0`, `claude-opus-4-1*`, `claude-sonnet-4-5*`, `claude-opus-4-5*`, `claude-haiku-4-5*`, including both first-party `-YYYYMMDD` and cloud `@YYYYMMDD` dated snapshots such as `claude-haiku-4-5-20251001` and `claude-haiku-4-5@20251001`).
- **Live documentation sources:** `https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback`, `https://github.com/anthropics/skills/tree/main/skills/claude-api/shared`.

---

## 1. Claude API & Request-Builder Fossils (Group 1b / Group 4)

Always confirm the resolved target model version before asserting an API `400` error versus deprecation:

| Fossil / Pattern | Affected Targets | Confidence | Concrete Fix |
|---|---|---|---|
| **`thinking: {type: "enabled", budget_tokens: N}`** | Returns **`400`** on Opus 4.7+, Opus 5/5.5, Sonnet 5/5.5, Haiku 5.5, Fable 5.1+; deprecated on Opus/Sonnet 4.6 | High | Replace with `thinking: {type: "adaptive"}` + `output_config: {effort: "..."}`; remove `budget_tokens` plumbing and tests |
| **`thinking: {type: "disabled"}`** | Returns **`400`** on Opus 5.5, Sonnet 5.5, Fable 5.1+ | High | On Opus 5.5 / Fable 5.1+: remove and lower `output_config.effort`. On Sonnet 5.5: try adaptive at `low` effort first, else `{type: "between_tools"}` at `high` effort or below |
| **Non-default `temperature`, `top_p`, `top_k`** | Returns **`400`** on Opus 4.7+, Opus 5/5.5, Sonnet 5/5.5, Haiku 5.5, Fable 5.1+ | High | Strip sampling parameters from request builders and steer tone/determinism via prompt instructions |
| **Trailing assistant-turn prefill (`messages[-1]["role"] == "assistant"`) + JSON-forcing stack** | Returns **`400`** on Opus 4.6+, Sonnet 4.6+, Haiku 5.5, Fable 5.1+. *(Mid-array assistant turns are normal history—keep them; only trailing prefills—including few-shot blocks ending on assistant—error)* | High | Eliminate trailing assistant turns across **every** code branch; replace JSON-forcing prefills, stop sequences, regex strippers, and parse-retry loops with Structured Outputs (`output_config.format`) |
| **Forced tool use (`tool_choice: {type: "any"}` or `{type: "tool", name: ...}`)** | Returns **`400`** on Opus 5.5, Sonnet 5.5, Fable 5.1+, Mythos 5.1 (including `count_tokens` and Batches); elsewhere usually a prompt instruction in disguise | High | Replace with `tool_choice: {type: "auto"}` + `strict: true` on tool schemas + clear prompt instruction naming the tool (or Structured Outputs for extraction); audit retry-on-missing-tool loops |
| **Small `max_tokens` on thinking routes** | Thinking tokens count toward `max_tokens` even when omitted from rendered text; low caps truncate responses mid-thought | High | Raise `max_tokens` (e.g., `64000` starting point for agentic coding / `xhigh` or `max` effort); read response content blocks by `type` (response may start with `thinking` blocks) |
| **Missing `stop_reason == "refusal"` handling** | Claude 5.x models (Opus 5.5, Sonnet 5.5, Haiku 5.5, Fable 5.1+) return structured refusal stop reasons; reading `content[0]` directly crashes or mishandles partial streams | High | Check `stop_reason == "refusal"` before reading `content`; configure fallback behavior where supported (`reasoning_extraction` is not retried on fallback) |
| **Legacy computer-use tool declarations (`computer_20250124` / `computer_20251124`) or stale beta headers** | On Claude API and Google Cloud, 5.5 models use `{"type": "computer_toolset_20260801"}` without legacy beta headers; `fine-grained-tool-streaming-2025-05-14` replaced by `eager_input_streaming: true` per tool *(check platform—Bedrock may still accept `computer_20251124`)* | High | Update toolset declarations, agent loop handling, and strip retired beta headers |
| **History-editing harness (rewriting `system`, `tools`, or earlier `messages` mid-session; deleting per-turn reminders; late-declaring tools)** | Invalidates preserved-thinking blocks (enforced on Claude Fable 5.1+, Opus 5.5, Sonnet 5.5, Haiku 5.5) and busts the prompt cache | High | Keep conversation history strictly append-only; declare all session tools on request 1; pass `thinking` blocks back unmodified; send per-turn reminders as turn-scoped `role: "system"` with `clear_at: "next_user_message"` (or appended user text blocks kept in place) |
| **Mid-turn user input placed inside `tool_result` or as a mid-conversation `system` message directly after `tool_result`** | On Sonnet 5.5 and Haiku 5.5, the model may treat user words inside `tool_result` (or per-tool task-budget countdowns in interactive sessions) as potential prompt injection | High | Deliver mid-turn user input as a `text` block after the last `tool_result` in the user message; put harness notices in a separate `role: "system"` message; remove task-budget countdowns on interactive sessions |

---

## 2. Claude Behavioral Shifts & Prompt Fossils (Group 1)

| Pattern in Prompt / Skill | Claude 4.7–5.5 Behavior | Confidence | Action |
|---|---|---|---|
| **Requesting reasoning reproduction (`"show your thinking"`, required `reasoning`/`thinking`/`trace` JSON or tool-input fields)** | On Claude Fable 5/5.1, Opus 5/5.5, and Sonnet 5.5, asking the model to reproduce internal reasoning can trigger a `stop_reason: "refusal"` (`reasoning_extraction`, not retried on fallback) | High | `replace-with-API-feature` (read `thinking` blocks with `display: "summarized"` / `"updates"`) or `rewrite` to request a brief user-facing explanation of the final answer |
| **Prose steering thinking depth (`"think harder"`, `"think less"`, `"don't overthink"`, `"do not think"`)** | Where thinking is always on (Opus 5.5, Fable 5.1), `"do not think"` cannot be obeyed; on Sonnet 5.5 at `medium+` effort, prose requests to think less have minimal effect | High | `remove` prose steering and control depth with `output_config.effort` (or per-message effort beta without resetting cache) |
| **Tool-use discouragement (`"only use tools when strictly necessary"`, `"minimize tool calls"`)** | Sonnet 5.5 obeys literally and already leans toward answering from parametric memory on chat/knowledge tasks when a connected tool, search, or skill would be better | High | `remove`; where connected sources should be preferred, `add` explicit guidance stating *when* to check them |
| **Update suppressors (`"hold all findings for the final response"`, `"don't narrate"`, `"no interim updates"`)** | Current models (Fable 5.1, Opus 5.5, Sonnet 5.5) already under-narrate—and progress notes between tool calls arrive in `thinking` blocks (`display: "updates"`), making text-only UIs look silent | High | `remove` first and re-test; if user-facing updates are wanted, specify *when* to emit text (or render `thinking` update blocks / provide an upfront send-message tool) |
| **Anti-formatting rules (`"never use bullets"`, `"no headers"`, `"no bold"`)** | Written for older over-formatting models; newer models (especially Fable 5.1) under-format when restricted | Medium / High | `remove`, or `rewrite` to state when formatting helps readability |
| **Thinking-disabled mitigations (`"say a sentence before a tool call / say so if no tool fits / no internal XML tags"`)** | Written for Opus 5 with thinking off; dead weight on always-on thinking models (Opus 5.5), and reasoning-substitute halves risk `reasoning_extraction` refusal | High | `remove` and re-test on the target model |
| **Opus 5 verbosity / over-verification / scope clamps when migrating to Opus 5.5; Sonnet 5 refusal softeners / retry shims / `"do not be lazy"` when migrating to Sonnet 5.5** | Named re-test candidates documented in migration guides—older workarounds often misfire on 5.5 | Medium / High | On Sonnet 5.5: `remove` and re-run evals before re-tuning. On Opus 5.5: `rewrite` or test removals one at a time against evals |
| **Vague frontend design guardrails (`"avoid a generic AI look"`) targeting Opus 5.5** | **Exception to positive-only prohibition cleanup:** vague negative lines swap one default style for another; **explicit named anti-default lists** (e.g., cream background, italic headline accents, numbered `01/02/03` section labels, monospace tags, pill buttons) actually work | Medium | `rewrite` vague aesthetic lines into concrete named anti-defaults or explicit palette/typography specs—**never delete** a specific named visual anti-default list |
| **Heavy visual-input scaffolding (step-by-step chart scripts, pre-OCR passes, mandatory crop/zoom prose)** | Opus 4.7/5.5 reads high-res charts, diagrams, and screenshots accurately without rigid prompt scripts | Medium | `remove` prose scaffolding one step at a time and re-test; keep image-zoom/crop tools for ultra-dense technical drawings |

---

## 3. Claude Prompt-Caching Silent Invalidators (Group 4)

Grep all prompt-assembly and request-building code for these prefix invalidators (every hit is a **High-confidence** finding when prompt caching is used or intended):

| Code Pattern in Prefix (`tools`, `system`, early `messages`) | Why It Invalidates Cache | Fix |
|---|---|---|
| `datetime.now()` / `Date.now()` / `time.time()` in `system` | Prefix changes every request | Move timestamp into the latest user message or mid-conversation `role: "system"` turn |
| `uuid4()` / `crypto.randomUUID()` / request IDs early in prefix | Unique prefix per request | Move out of prefix or strip if model does not use it |
| `json.dumps(d)` without `sort_keys=True`, or iterating an unordered `set` | Non-deterministic bytes break exact prefix match | Pass `sort_keys=True`; sort tool definitions deterministically by `name` |
| Interpolating user/session IDs or dynamic flags (`if flag: system += ...`) into `system` | Splits cache per user or flag combination | Keep `system` frozen across users/modes; pass per-user/mode context in messages |
| `tools = build_tools(user)` varying per user or mutating mid-session | `tools` renders at position 0; any change invalidates the entire cache and breaks preserved thinking | Keep a stable, sorted tool catalog from turn 1 |
| Side forks (compaction, summarization, subagents) rebuilding a slightly different `system`/`tools`/`model` | Misses parent cache completely | Copy parent `system`, `tools`, and `model` verbatim and append fork instructions at the end |
