# Anthropic Claude (3P) Latency Optimization Reference

Load this reference whenever Step 0 resolves the target to **Claude**, **cross-model**, or **mixed** (with Claude surfaces). Grounded in Anthropic's [Latency Optimization Cookbook](https://github.com/anthropics/claude-cookbooks/blob/main/latency_optimization/latency_optimization.ipynb) and Claude 5.5 / 4.6+ Messages API specifications.

- **Public documentation:** `https://platform.claude.com/docs/en/build-with-claude/prompt-caching`, `https://platform.claude.com/docs/en/build-with-claude/fast-mode`, `https://platform.claude.com/docs/en/build-with-claude/effort`, `https://platform.claude.com/docs/en/build-with-claude/thinking`, `https://platform.claude.com/docs/en/build-with-claude/streaming`.

---

## 1. Claude Model Lineup, OTPS & Thinking Controls (Late 2026)

| Model ID | Relative OTPS / Role | Thinking Control | Key Latency Nuance |
|---|---|---|---|
| `claude-opus-5-5` | ~153 tok/s standard; **up to ~2.5× OTPS in fast mode** (`speed: "fast"`, 2× token price) | Always-on adaptive (`thinking: {"type": "adaptive"}` + `output_config: {"effort": "low"\|"medium"\|"high"...}`, default `medium`). `thinking: {"type": "disabled"}` returns **`400`** | Highest intelligence ceiling; often beats smaller models at p90 TTLT when smaller models emit more tokens/turns. Fast mode cuts p50/p90 TTLT ~50–60% on output-heavy tasks with zero accuracy loss |
| `claude-sonnet-5-5` | ~236 tok/s (~1.5× Opus standard) | Adaptive + `effort` (default `medium`), OR **`thinking: {"type": "between_tools"}`** (at `high` effort or below) to skip up-front thinking before first output. `thinking: {"type": "disabled"}` returns **`400`** | Strong p50/cost sweet spot; `between_tools` slashes TTFT on written-reply tasks (e.g. 15.8s → 0.5s in cookbook) at an eval-gated accuracy tradeoff |
| `claude-haiku-5-5` | ~581 tok/s (~3.8× Opus standard) | Adaptive + `effort` (default `medium`), OR **`thinking: {"type": "disabled"}`** (at `high` effort or below) | Best for parallel lookup/extraction subagents and simple classification. **Watch the OTPS paradox:** on complex tasks Haiku can emit far more tokens than Sonnet/Opus and finish *slower* at p90, and disabling thinking can drop accuracy sharply (e.g. -24 pts on complex rules)—always eval-gate |

**Retired / slower models to flag (`L4-retired-slower-model`, High):** `claude-2*`, `claude-instant*`, `claude-3-*`, `claude-3-5-*`, `claude-3-7-*`, `claude-sonnet-4*` / `claude-opus-4-0/1/5*` / `claude-haiku-4-5*` (both `-YYYYMMDD` and `@YYYYMMDD` cloud snapshots).

---

## 2. Claude 3P Latency Levers & Exact API Patterns

### L1 — Input Tokens, Prompt Caching, Pre-Warming & Message Threads
1. **Prompt Caching (`cache_control: {"type": "ephemeral"}`) — Clear Win:**
   - **Automatic caching:** pass top-level `cache_control={"type": "ephemeral"}` on the request so the API places the trailing breakpoint automatically.
   - **Explicit breakpoints (up to 4):** mark the end of static `tools`/`system` and the newest user turn so varying user turns still hit the static prefix cache (e.g., cut task cost by ~85% in cookbook and cut TTFT sharply on long prefixes such as 100K–200K tokens).
   - **Cache-stability rules (mandatory):** Never put `datetime.now()`, `uuid4()`, user/session IDs, unsorted `json.dumps(d)`, or user-varying tool lists before a cache breakpoint. Never edit earlier messages, change `tools`, drop `thinking` blocks (breaks preserved thinking on 5.5!), or mutate top-level `output_config.effort` mid-session. Monitor `usage.cache_read_input_tokens` and `usage.cache_creation_input_tokens`.
2. **Cache Pre-Warming & 1-Hour TTL (`Cost-for-Speed`):**
   - Default ephemeral cache TTL is **5 minutes** (refreshed on read). On bursty traffic with >5 min idle gaps and long static prefixes (>50K–150K tokens), cold turn-1 reads hurt p90 TTFT.
   - Pre-warm off the user path by sending the identical prefix (`model`, `tools`, `system`, `thinking`, `output_config.effort`, explicit breakpoint) with **`max_tokens=0`** (generates nothing; non-streaming), OR adopt the **1-hour cache duration** when bursts are spaced 5–60 min apart. Skip pre-warming when steady traffic already keeps the cache warm.
3. **Message Threads (`thread: {"type": "create" | "continue"}`) — Loop/Arch Win:**
   - Prompt caching skips model prefill, but stateless calls still re-upload and re-tokenize the entire history on every turn.
   - For long or image/PDF-heavy multi-turn conversations (e.g., multi-MB scanned pages or hundreds of tool results), Message Threads (`betas=["message-threads-2026-08-12"]`) store conversation state server-side (`thread={"type": "continue", "previous_message_id": prev.id}`)—halving TTFT on 16-page image threads in the cookbook by cutting per-turn upload from 22 MB to 0.3 KB. **Keep `cache_control` enabled** alongside threads; threads save upload/tokenization, not prefill recompute.
4. **Deferring tools & trimming context:**
   - Mark rarely used tools with `defer_loading` + **Tool Search** once tool schemas exceed ~10,000 tokens.
   - Resize vision inputs to the minimum resolution needed. Use server-side **context editing** cautiously—clearing earlier results restarts the cache at the edit point (though 5.5 preserves earlier thinking validity).

### L2 — Agent Loop Efficiency, Background Compaction & Subagents
1. **Background Compaction (`L2-bg-compaction`):**
   - Synchronous threshold compaction stalls the user turn that crosses the token threshold (e.g., 21.4s spike vs. 4.9s in cookbook).
   - On long multi-turn interactive sessions, trigger on-demand compaction asynchronously **in the background** early enough that in-flight turns still fit the window, then swap in the summary on the next turn.
2. **Parallel Subagent Fan-Out + Cache-Warm Staggering (`L2-subagent-fanout`):**
   - Delegate independent lookups/checks to parallel `claude-haiku-5-5` or `claude-sonnet-5-5` subagents given only the context slice they need (cut 9.5s serial Opus run to 5.7s in cookbook).
   - **Shared-prefix stampede trap:** Launching N subagents simultaneously on the same large uncached document causes all N to read cold! Fix by **pre-warming (`max_tokens=0`)** first, or launching subagent 1 and dispatching subagents `2..N` once subagent 1 starts streaming.
3. **Prefetch, Bigger Pages & Programmatic Tool Calling (`L2-prefetch`, `L2-bigger-pages`, `L2-code-or-ptc`):**
   - Prefetching the deterministic first lookup cut p50 TTLT by ~13% in cookbook; doubling page size cut p50 by ~10%.
   - Use **Programmatic Tool Calling** when a job loops over many pages/items to sum, filter, or count—the model writes one script that invokes tools in a container and reads only the printed aggregate, eliminating N model round-trips and thousands of output tokens. Skip PTC when the task takes only a few calls or requires inspecting each result before choosing the next call.

### L3 — Output Management, Effort & Per-Turn Effort
1. **Prompt for concise output shape & use Structured Outputs (`output_config.format`):**
   - Asking for a tight 2-line shape cut both visible tokens and thinking tokens (46.4s → 4.9s in cookbook).
   - When deep reasoning + brief output are both required, enforce the response schema with **`output_config.format`** (Structured Outputs) and tune reasoning separately with `output_config.effort`. Keep schemas stable (compiled grammar rules cache for 24h after last use; changing schemas pays a first-call compile penalty).
   - Never use trailing assistant prefills (`messages[-1]["role"] == "assistant"`)—they return **`400`** on Claude 4.6+ / 5.5!
2. **Step down `output_config.effort` empirically (`Quality-Gated`):**
   - Start at default (`medium`), test `low`, and only raise to `high`/`xhigh`/`max` when evals prove the accuracy gain justifies extra latency.
   - Replace deprecated `thinking: {"type": "enabled", "budget_tokens": N}` (returns **`400`** on Opus 4.7+ and all 5.5 models) with `thinking: {"type": "adaptive"}` + `output_config: {"effort": "..."}`.
3. **Mid-Conversation Per-Turn Effort (`L3-per-turn-effort`):**
   - Changing top-level `output_config.effort` mid-conversation **invalidates the prompt cache**!
   - On Claude 5.5 with adaptive thinking, keep routine turns at `low` and escalate hard turns without busting cache by appending a system message (`betas=["mid-conversation-output-config-2026-07-01"]`):
   ```python
   history.append({"role": "system", "content": [], "output_config": {"effort": "high"}})
   ```
   *(Works with adaptive thinking on 5.5; not supported with Haiku `disabled` or Sonnet `between_tools`.)*

### L4 — Fast Mode & Thinking-Off Modes
- **Fast Mode (`Opus 5.5` only, `Cost-for-Speed`):** Pass `speed="fast"` with `betas=["fast-mode-2026-02-01"]` for up to ~2.5× OTPS at 2× token price. Cuts p50/p90 TTLT by ~53–59% on output-heavy Opus workloads without changing accuracy. Low ROI if tasks consist solely of tiny 10-token responses dominated by fixed TTFT.
- **Up-front thinking reduction (`Quality-Gated`):**
  - `claude-sonnet-5-5`: `thinking={"type": "between_tools"}` (at `high` effort or below) skips pre-answer thinking to slash TTFT while retaining lighter reasoning between tool calls.
  - `claude-haiku-5-5`: `thinking={"type": "disabled"}` (at `high` effort or below) for trivial low-latency tasks where evals confirm accuracy holds.

### L5 — Tail-Latency Limits (`p99` Stops + Signals)
- **API & client stops:** Keep `max_tokens` generous (thinking counts toward it; catch `stop_reason in ("max_tokens", "refusal")` explicitly). Set client `max_retries=0` when running your own deadline-aware watchdog retry wrapper (or cap SDK `max_retries` + per-request `timeout` strictly).
- **Turn cap + last-call wrap-up notice:** Bound loops at `TURN_CAP` and append a wrap-up note on turn `TURN_CAP - 1` so the model emits a best-effort answer instead of dying mid-lookup.
- **Elapsed clock + watchdog timeout:** Append `elapsed Xs / Ys` to the **newest** user message only (never overwrite earlier turns, preserving cache) and enforce a hard deadline watchdog in code.
- **Task Budgets:** For long multi-turn autonomous loops, pair external stops with API task budgets so the model paces total loop tokens.

### L6 — Streaming, Incremental Tool Dispatch & Thinking Display
- **Stream every interactive request:** Use `with client.messages.stream(**req) as stream:` instead of blocking `client.messages.create(**req)`.
- **Start tools before the message ends:** In multi-tool turns, dispatch each `tool_use` block as soon as its content block finishes streaming. Enable `eager_input_streaming: true` per tool (replaces retired `fine-grained-tool-streaming-2025-05-14` beta header) when streaming large tool arguments early helps UX or pipelining.
- **Show progress during thinking (`display`):** Default `thinking.display` is `"omitted"`, leaving the UI blank for 10–25+ seconds while Claude thinks (and hiding inter-tool progress updates on Opus/Sonnet 5.5). Set:
  - `thinking={"type": "adaptive", "display": "summarized"}` to stream readable thinking summaries immediately, OR
  - `display: "updates"` (with `betas=["thinking-display-updates-2026-08-18"]`) to stream concise inter-tool progress notes while keeping internal reasoning hidden.
  - Always pair with UI status lines naming active tools (`"Checking ledger..."`).
