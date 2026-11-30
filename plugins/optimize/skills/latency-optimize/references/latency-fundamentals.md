# Latency Optimization Fundamentals & Universal Lever Catalog (`L1`–`L6`)

Load this reference during **Step 4** for every latency audit regardless of provider. Pair it with [`google-gemini.md`](google-gemini.md), [`anthropic-claude.md`](anthropic-claude.md), and/or [`agy-surfaces.md`](agy-surfaces.md) as selected in Step 0.

---

## 1. The Latency Equation & Core Metrics

Every LLM request or multi-turn agent task accumulates wall-clock wait according to:

$$\text{TTLT} \approx \text{calls} \times \text{TTFT} + \frac{\text{thinking\_tokens} + \text{output\_tokens}}{\text{OTPS}} + \text{tool\_and\_network\_overhead}$$

| Metric | Definition | What Drives It | Primary Levers |
|---|---|---|---|
| **TTFT** *(Time to First Token)* | Seconds from request send until the first streamed token arrives. Separate **TTFT-thinking** (first thought summary/update) from **TTFT-text** (first visible answer token) | Model fixed floor + uncached prefill length + network upload size + up-front thinking before first visible text | Trim/defer context, prefix caching, cache pre-warming, server-side conversation state, lower up-front thinking / `between_tools`, resize media |
| **OTPS / TPOT** *(Output Tokens/s · Time/Output Token)* | Decode rate once generation starts ($\text{TPOT} = 1 / \text{OTPS}$) | Model architecture/size, serving tier (Claude `speed: "fast"`, Gemini Priority tier), regional load | Fast mode / Priority tier, faster model tier *(watch the OTPS paradox below)* |
| **TTLT / E2E** *(Time to Last Token / Task Wall-Clock)* | Total seconds from user request to complete final answer across all agent loop turns | `calls × TTFT` + `(thinking + output) / OTPS` + serial tool/subagent/compaction waits + retries | Fewer round-trips (prefetch, bigger pages, code/PTC), parallel tool & subagent fan-out, shorter output shape, lower effort/thinking, faster decode |
| **p50 / p90 / p99** | Median (typical wait), 90th-percentile (slow interactive wait), and 99th-percentile (worst-case runaway tail) | Variance in thinking depth, extra tool turns, compaction pauses, network stalls, retry storms | p50/p90: `L1`–`L4` levers; p99: `L5` paired Stops + Signals + background compaction |
| **Perceived Latency** | How long the user *feels* they are waiting (blank screen vs. progressive output) | Non-streaming responses, omitted thinking display, silent tool execution | `L6` streaming, thinking summaries / progress updates, incremental tool dispatch, active-tool status |

### Product-Shape Targeting (TTFT vs. TTLT Tension)
Never optimize without naming which percentile and metric the user actually feels:
- **Voice / Call-Center / Real-Time Autocomplete:** Users sit in silence until the first token arrives → optimize **p90 TTFT** (and TTFT-text). *Warning:* Adding large prefetched context can *increase* TTFT if it causes the first call to think longer, even when it cuts p50 TTLT!
- **Interactive Chat / Coding Assistant:** Users read streamed output and watch progress indicators until task completion → optimize **p50 & p90 TTLT** plus **perceived TTFT** (streaming + thinking summaries / tool progress).
- **Synchronous API Gate / Fraud Check / Router:** Downstream caller blocks until a verdict returns before a timeout → optimize **p95/p99 TTLT** with minimal/zero output tokens and strict deadlines.
- **Background Workflow / Multi-Agent Batch:** Optimize **total makespan** via parallel fan-out, cache reuse across siblings, and right-sized worker tiers.

---

## 2. The OTPS Paradox (Why Smaller Models Are Not Always Faster)

A smaller model almost always has higher **OTPS** (e.g., Haiku 5.5 generates ~3.8× faster per token than Opus 5.5; Flash-Lite generates faster per token than Carbon). Yet **faster tokens do not guarantee a faster task**:

- If a smaller model requires **more output or thinking tokens** to reach the same answer, or makes **extra tool round-trips** to recover from a weaker plan, its total TTLT (especially p90) can exceed the larger model's TTLT while simultaneously losing accuracy.
- Always decompose total time by measuring `(calls × TTFT)` and `(total_output_tokens / OTPS)` on the workload's eval before downsizing. Move only subtasks with bounded reasoning requirements (lookups, extraction, classification, templated formatting, parallel fact-gathering) to smaller tiers.

---

## 3. Universal Six-Group Lever Catalog (`L1`–`L6`)

### Group L1 — Input & Prefix Latency

| Lever ID | Anti-Pattern / Opportunity | Metric | Tradeoff Class | Concrete Fix |
|---|---|---|---|---|
| `L1-trim-context` | Sending large unused docs, full database rows, unresized images/PDFs, or dead prompt boilerplate on every call | TTFT, Cost | Clear Win / Loop | Trim unused sections, resize images / lower `media_resolution`, expose narrower query/projection tools instead of dumping entire files into context |
| `L1-defer-loading` | Loading 30+ tool schemas (>10K tokens) or massive reference manuals eagerly on turn 1 | TTFT, Cost | Loop / Arch | Use deferred tool search / progressive disclosure (`SKILL.md` + on-demand `references/`) so schemas load only when needed |
| `L1-prefix-caching` | Resending identical tools, system prompt, and conversation prefix uncached across turns or requests | TTFT, Cost | Clear Win | Enable Claude `cache_control` (automatic or explicit static+sliding breakpoints); on Gemini, structure prefixes `>= 4,096` tokens statically for implicit caching |
| `L1-cache-invalidator` | Placing `datetime.now()`, `uuid4()`, request/user IDs, unsorted `json.dumps(d)`, unordered sets, or conditional flags ahead of static instructions—or mutating earlier turns/tools mid-session | TTFT, Cost | Clear Win | Freeze static prefix (`tools` → `system` → static docs) byte-identically; pass `sort_keys=True`; move dynamic values to the newest user turn or mid-conversation system turn |
| `L1-cache-prewarm` | Bursty traffic with idle gaps longer than cache TTL (e.g., >5 min) hitting cold 50K–200K-token prefixes on user-facing calls | p90 TTFT | Cost-for-Speed | Pre-warm shared static prefix off the user path (or use longer TTL where supported); skip when steady traffic already keeps cache warm |
| `L1-server-state` | Multi-turn conversations carrying heavy images, PDFs, or hundreds of tool results re-uploaded on every turn | TTFT | Loop / Arch | Use server-side conversation state (Gemini Interactions API `previous_interaction_id`; Claude Message Threads) to eliminate per-turn payload re-upload and re-tokenization |

### Group L2 — Agent Loop, Round-Trips & Parallelism

**Rule of thumb:** *Fix the loop before touching the model.* Eliminating a round-trip removes an entire `TTFT + tool wait + decode` cycle with zero loss of intelligence ceiling.

| Lever ID | Anti-Pattern / Opportunity | Metric | Tradeoff Class | Concrete Fix |
|---|---|---|---|---|
| `L2-prefetch` | Every task deterministically starts with the same first lookup (e.g., fetching the ticket, claim, PR diff, or user profile named in the request) | p50 TTLT, Cost | Loop / Arch | Run deterministic first lookup in code before call 1 and inject the result into the first user turn *(verify p90 TTFT on voice/real-time paths where extra input may trigger first-turn thinking)* |
| `L2-bigger-pages` | Tool returns tiny pages (e.g., 5–10 rows), forcing 5–20 sequential pagination round-trips | p50/p90 TTLT | Loop / Arch | Increase page size / return compact projections so tasks finish in 1–2 calls (trading modest input tokens for eliminated round-trips) |
| `L2-parallel-calls` | Executing independent LLM calls in a `for` loop, or executing multiple requested `tool_use`/`functionCall` parts sequentially instead of concurrently | TTLT (N× speedup) | Clear Win | Fan out independent calls with `asyncio.gather`, `ThreadPoolExecutor`, `Promise.all`, or AGY `await parallel(items, fn)` / parallel `invoke_subagent` calls in a single turn |
| `L2-subagent-fanout` | One flagship model serially performing N independent lookups/checks across documents or files | TTLT, Cost | Loop / Arch | Delegate independent subtasks to parallel faster/smaller subagents scoped only to the needed slice, then synthesize in the orchestrator. **Stagger or pre-warm** if all subagents share a large static prefix so they don't all read cold in parallel |
| `L2-code-or-ptc` | Agent making 10–50 tool calls just to sum, count, filter, join, or transform data in LLM context | TTLT, Cost | Loop / Arch | Move deterministic aggregation/routing into plain code, a composite backend endpoint, or Programmatic Tool Calling (script runs calls in container and prints only the aggregate) |
| `L2-bg-compaction` | Long-running sessions triggering synchronous threshold compaction on the user's hot turn (causing 15–30s stall spikes) | p90/p99 TTLT | Loop / Arch | Trigger compaction asynchronously in the background before the hard window limit so no user turn blocks waiting for summary generation |

### Group L3 — Output & Thinking Token Management

Decode is sequential (one token at a time) and **thinking tokens are output tokens** for latency. Output volume is frequently the largest single share of TTLT.

| Lever ID | Anti-Pattern / Opportunity | Metric | Tradeoff Class | Concrete Fix |
|---|---|---|---|---|
| `L3-output-shape` | Free-form essays or multi-paragraph narration when the consumer only needs a terse verdict, structured fields, or 2-line answer | TTLT | Loop / Arch | Specify the exact concise output shape (often cuts both visible tokens *and* thinking tokens dramatically). When deep reasoning + brief output are both needed, decouple them with Structured Outputs + explicit thinking/effort level |
| `L3-structured-outputs` | Prompting `"output ONLY valid JSON"` + regex fence-stripping + parse-retry loops (adds preamble tokens and extra retry round-trips) | TTLT, p99 | Clear Win | Use native Structured Outputs (`response_schema`/`response_format` on Gemini; `output_config.format` on Claude). Keep schemas **stable** so compiled grammar caches stay warm |
| `L3-remove-cot-scaffold` | Prompting `<scratchpad>` / `<thinking>` / `"think step by step"` on modern native-thinking models | TTLT | Clear Win | Remove visible CoT scaffolds that duplicate internal thinking; tune reasoning depth natively via `thinking_level` / `effort` |
| `L3-no-commentary` | Agent emitting unread multi-sentence narration between tool calls in headless/automated loops | TTLT | Quality-Gated | Test asking for no inter-tool text when nobody reads it—**eval on every target model** because commentary can aid tracking on long-horizon tasks |
| `L3-thinking-depth` | Hardcoded `high`/`xhigh`/`max` thinking depth (or omitted `thinking_level` on models whose default is `high`) on routine workloads | TTFT, TTLT | Quality-Gated | Step down thinking depth (`high → medium → low`) on evals until accuracy moves; vary depth per turn/route rather than paying max reasoning everywhere |

### Group L4 — Model Tiering & Serving Speed

Change the model or thinking mode **after** fixing the loop, cache, and output shape, because downsizing lowers the intelligence ceiling.

| Lever ID | Anti-Pattern / Opportunity | Metric | Tradeoff Class | Concrete Fix |
|---|---|---|---|---|
| `L4-route-by-difficulty` | Sending every request—including trivial routing, extraction, or classification—to the slowest frontier model | TTFT, TTLT, Cost | Quality-Gated | Route simple tasks to faster tiers (Gemini 4 Hydrogen/Argon, 3.8 Flash, 3.5 Flash-Lite, or zero-output-token Gemini Decision 1; Claude Sonnet 5.5 or Haiku 5.5) and escalate hard cases |
| `L4-fast-serving-tier` | Workload genuinely requires frontier intelligence (`claude-opus-5-5` / Gemini 4) and decode dominates TTLT | TTLT (OTPS) | Cost-for-Speed | Evaluate Claude fast mode (`speed: "fast"`, ~2.5× OTPS at 2× token price) or Gemini Priority inference tier when seconds justify spend |
| `L4-disable-upfront-thinking` | Real-time/voice first-turn TTFT blocked by multi-second up-front thinking | p90 TTFT | Quality-Gated | Evaluate Claude Sonnet 5.5 `thinking: {"type": "between_tools"}`, Haiku 5.5 `thinking: {"type": "disabled"}`, or Gemini Flash-Lite `thinking_level: "minimal"` / Gemini 4 `thinking_level: "low"` — **strictly eval-gated** (can drop accuracy 20+ pts on hard reasoning) |
| `L4-retired-or-flex` | Retired older model IDs, deprecated `thinking_budget`/`budget_tokens`, or Flex/Batch tiers on latency-critical synchronous paths | TTFT, TTLT | Clear Win | Upgrade retired models and legacy thinking parameters; reserve Flex/Batch tiers strictly for non-interactive async jobs |

### Group L5 — Limiting the Longest Task (`p99` Tail Latency)

Levers `L1`–`L4` improve p50/p90; **only `L5` bounds p99** caused by stalled calls, runaway loops, or retry storms. Always pair a **Stop** (enforced externally by code/API) with a **Signal** (visible to the model so it wraps up cleanly before the hard cutoff):

| Dimension | Hard Stop (External) | Pacing Signal (Model-Visible) | Calibration Rule |
|---|---|---|---|
| **Tokens** | `max_tokens` / `max_output_tokens` | API task budget (Claude `task_budget`) | Set `max_tokens` high enough that healthy thinking + answer never clip; catch `MAX_TOKENS` as an error |
| **Calls** | Turn cap (`TURN_CAP`) in loop code | Append last-call wrap-up notice on turn `TURN_CAP - 1` | Set above healthy p99 call count so normal tasks never trip it |
| **Seconds** | Per-request timeout + overall task deadline watchdog | Append-only elapsed-time clock (`elapsed Xs / Ys`) on newest user turn | Leave earlier turn clocks untouched so prefix cache stays valid; keep `max_retries` bounded and never stack outer retry loops on top of SDK retries |

### Group L6 — Perceived Latency & Streaming UX

| Lever ID | Anti-Pattern / Opportunity | Metric | Tradeoff Class | Concrete Fix |
|---|---|---|---|---|
| `L6-stream-responses` | Blocking `create()` / `generate_content()` on user-facing endpoints | Perceived TTFT | Clear Win | Switch to `messages.stream()` / `generate_content_stream()` / `interactions.create(..., stream=True)` |
| `L6-incremental-tools` | Waiting for the entire multi-tool assistant message to finish streaming before starting tool 1 | TTLT | Clear Win | Dispatch each complete tool call as soon as its block finishes streaming (and use `eager_input_streaming` on Claude where partial args help) |
| `L6-thinking-visibility` | Streaming with thinking enabled while hiding thinking display (`display: "omitted"` default on Claude; no `thinking_summaries` on Gemini) → 10–30s blank screen | Perceived TTFT | Clear Win | Enable Claude `display: "summarized"` or `"updates"`, or Gemini `thinking_summaries: "auto"` / `include_thoughts=True`, plus UI tool-execution status lines (`"Searching..."`) |

---

## 4. Safe Hill-Climbing Order

When multiple bottlenecks exist, recommend pulling levers in this order:
1. **Clear Wins first** (`L1` caching/prefix hygiene, `L6` streaming + thinking visibility, `L2` parallelizing independent calls, `L5` safe timeouts/turn caps).
2. **Loop & Output Architecture** (`L2` prefetch, bigger pages, code/PTC offload, server-side state, background compaction; `L3` concise output shape & stable Structured Outputs).
3. **Thinking Depth & Per-Turn Effort** (`L3` stepping down `thinking_level`/`effort`, mid-conversation effort escalation).
4. **Model Tiering & Serving Speed** (`L4` routing, fast mode / Priority tier, subagent tiering, `between_tools` / `minimal` thinking—always eval-gated against quality bar and OTPS paradox).
