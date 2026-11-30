# Google Gemini (1P) Latency Optimization Reference

Load this reference whenever Step 0 resolves the target to **Gemini**, **cross-model**, or **mixed** (with Gemini surfaces). Ground all 1P Gemini latency recommendations in the documented model lineup and `google-genai` / Interactions API capabilities below.

- **Public documentation:** `https://aistudio.google.com/docs/latest-model`, `https://aistudio.google.com/docs/thinking`, `https://aistudio.google.com/docs/caching`, `https://aistudio.google.com/docs/interactions`, `https://aistudio.google.com/docs/models/gemini-decision-1`.

---

## 1. Gemini Model Tiering & Thinking Defaults (Late 2026)

Pick the lightest tier and lowest `thinking_level` that clears the workload's quality bar. **Pay close attention to defaults**—omitting `thinking_level` on Gemini 4 Neon or Hydrogen silently incurs `high` thinking latency!

| Model ID | Latency / Role Profile | Supported `thinking_level` | Default `thinking_level` | Best Latency Fit |
|---|---|---|---|---|
| `gemini-decision-1` | **Zero output tokens** — single prefill pass via Decisions API (`client.decisions.create`) returning calibrated probabilities for up to 1,000 yes/no (`noul`), `choice`, or rubric questions over up to 262K input tokens | N/A (prefill-only) | N/A | **Fastest possible** request routing, policy/safety gates, tool selection, rubric scoring, and live classification (eliminates decode latency completely) |
| `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` | Ultra-high-throughput, lowest-latency generative tier | `minimal`, `low`, `medium`, `high` | `minimal` | High-volume extraction, simple formatting, ultra-low-TTFT UX, and parallel worker fan-out |
| `gemini-3.8-flash` / `gemini-3.6-flash` | Fast multimodal & agentic Flash tier (1M in / 64K out) | `low`, `medium`, `high` *(no `minimal` on 3.8 Flash)* | `medium` | Low-latency chat, retrieval synthesis, fast subagents |
| `gemini-4-hydrogen` | Fast, cost-efficient everyday coding & agentic model (1M unified window); built to pair with Carbon/Neon as parallel worker/verifier | `low`, `medium`, `high`, `xhigh` | **`high`** *(latency trap if omitted!)* | Everyday coding, interactive agents, parallel worker/verifier subagents — **explicitly test `medium` or `low`** to cut latency |
| `gemini-4-argon` | Efficient Gemini 4 frontier reasoning (faster responses and lower token spend per turn than Carbon at same per-token pricing) | `low`, `medium`, `high` | `medium` | Drop-in latency reduction for workloads currently pinned to `gemini-4-carbon` that do not require Carbon's deepest search |
| `gemini-4-neon` | Frontier intelligence with fast E2E task completion across complex SWE, knowledge work, and science | `low`, `medium`, `high`, `xhigh` | **`high`** *(latency trap if omitted!)* | Complex frontier tasks needing faster E2E completion than Carbon — **explicitly test `medium`** before accepting default `high` |
| `gemini-4-carbon` | Deliberate deepest frontier reasoning (spends more thinking tokens per turn) | `low`, `medium`, `high` | `medium` | Hardest reasoning/planning only; avoid on interactive low-TTFT routes or routine parallel subagents |
| `gemini-3.8-live` / `gemini-3.8-live-extended-thinking` | Real-time low-latency bidirectional audio/multimodal Live API | Model-specific | — | Voice and real-time audio/video dialogue (beats turn-based STT → LLM → TTS pipelines) |

**Retired / slower models to flag (`L4-retired-slower-model`, High):** `gemini-1.0-*`, `gemini-1.5-*`, `gemini-2.0-*`, `gemini-2.5-*` (when migrating to Gemini 3/4), `gemini-3-pro-preview` (shut down), `gemini-3.5-flash` (deprecated, auto-routed to `gemini-3.6-flash`).

---

## 2. Gemini 1P Latency Levers & API Patterns

### L1 — Input, Implicit Caching & Interactions API Server State
1. **Implicit caching only on Gemini 4 (automatic, `>= 4,096` tokens, 95% cache read discount):**
   - **Never** use explicit caching (`cachedContents` / `caches.create` / `cached_content`) on Gemini 4 or the Interactions API—it errors and wastes setup latency.
   - Keep `system_instruction`, tool declarations, and large static reference blocks **byte-identical at the prefix**. Move timestamps, UUIDs, user IDs, and unsorted dicts (`json.dumps` without `sort_keys=True`) into the newest user turn.
   - **Multi-turn agent-loop nuance on Gemini 4:** Implicit caching caches the full previous request when the new request adds at least **2,050 tokens** (model output + thought + function results); for smaller additions, Gemini re-processes the last 2,050 tokens at standard input rate. Measure actual hits via `usage.total_cached_tokens` (Interactions API) or `usage_metadata.cached_content_token_count` (`generateContent`).
2. **Use the Interactions API (`client.interactions.create`) with `previous_interaction_id` for multi-turn / heavy-media loops:**
   - Recommended GA interface for Gemini 4 and agents: keeps conversation history server-side (analogous to Claude Message Threads), avoids re-uploading multi-MB images/PDFs/tool histories every turn, yields higher implicit cache hit rates, and removes manual `thought_signature` plumbing.
   - Opt into stateless behavior (`store=False`) only when compliance prohibits server-side state.
3. **Right-size multimodal inputs with `media_resolution`:**
   - Gemini 3/4 supports `media_resolution` (`low`, `medium`, `high`, `ultra_high`). Defaulting to `high`/`ultra_high` on routine thumbnails, UI screenshots, or multi-page PDFs bloats prefill tokens and TTFT—step down resolution wherever OCR/detail evals hold.

### L2 — Loop Efficiency & Parallelism
- **Parallel tool execution:** Gemini can emit multiple `functionCall` parts in a single turn; execute independent calls concurrently (`asyncio.gather` / `ThreadPoolExecutor` / `Promise.all`) and return all `FunctionResponse` parts together (preserving `call_id`, `name`, and—in stateless `generateContent`—exact per-part `thought_signature`s verbatim).
- **Prefetch & bigger pages:** Inject deterministic turn-1 lookups into the initial user prompt and widen paginated tool results to eliminate whole `TTFT` cycles.
- **Zero-output-token routing with `gemini-decision-1`:** Replace LLM-as-router / LLM-as-guardrail calls that currently emit JSON/text classifications with `client.decisions.create(model="gemini-decision-1", ...)`—evaluates up to 1,000 typed questions in a single prefill pass with zero decode time.

### L3 — Output & Thinking Control
1. **Replace deprecated `thinking_budget` with `thinking_level` (`High`):**
   - `thinking_budget` returns HTTP `400` on Gemini 4 (and combining `thinking_budget` + `thinking_level` returns `400` on Gemini 3.x).
   - `thinking_level: "minimal"` returns HTTP `400` on Gemini 4 and Gemini 3.8 Flash (valid only on Flash-Lite / earlier 3.x Flash). Use `"low"` as the fastest Gemini 4 / 3.8 Flash setting.
2. **Catch implicit `high` defaults on `gemini-4-neon` and `gemini-4-hydrogen` (`Medium/High`):**
   - Because both models default to `thinking_level: "high"`, any latency-sensitive caller that omits `thinking_level` pays `high`-depth thinking latency. Always test `thinking_level: "medium"` and `"low"` on evals.
3. **Structured Outputs (`response_format` in Interactions API / `response_schema` + `response_mime_type` in `generateContent`):**
   - Eliminates JSON preambles, regex fence-stripping, and parse-retry loops. Keep schemas stable across calls.
4. **Never clamp `max_output_tokens` low to save latency (`Do-Not-Regress`):**
   - Thinking tokens share `max_output_tokens`. Caps like `<= 4096` or `8192` cause mid-thought `MAX_TOKENS` truncation with empty text and forced retries. Set at least `32768` (`65536` for coding/agentic; use `background=True` or SDK `automatic_continuation=True` for >64K long decode) and control latency via `thinking_level` and concise output shape.

### L4 — Serving Tiers (Priority vs. Standard vs. Flex)
- **Standard vs. Priority inference:** On paid Gemini API / Vertex AI (Priority Pay-as-you-go or Provisioned Throughput), Priority tier reduces queueing and tail latency at higher token rates (`Cost-for-Speed` tradeoff when seconds matter).
- **Flex / Batch tiers:** Lower cost with higher latency—flag immediately if configured on a synchronous user-facing route; use strictly for offline/async workloads.

### L5 — Tail Latency & Timeouts
- **Client timeouts & deep reasoning:** Always configure explicit per-request HTTP timeouts (`http_options={"timeout": ...}`) and task-level deadlines matched to route type—short interactive routes need tight deadlines + fallback, whereas `gemini-4-carbon` at `high` thinking needs streaming or `background=True` (long-running server-side execution) rather than a 30s synchronous HTTP call that times out and retries endlessly.
- **Avoid double retries:** Do not wrap the `google-genai` client's built-in retry logic in an unbounded outer retry loop.

### L6 — Streaming & Perceived Latency UX
- **Always stream user-facing calls:**
  - Interactions API: `client.interactions.create(..., stream=True)`
  - Legacy `generateContent`: `client.models.generate_content_stream(...)` (never blocking `generate_content` on interactive UIs)
- **Eliminate blank screens during thinking:**
  - Interactions API: set `generation_config={"thinking_level": "medium", "thinking_summaries": "auto"}` with `stream=True` and render `event.delta.type == "thought_summary"` as progress while `event.delta.type == "text"` streams the final answer.
  - Legacy `generateContent`: set `ThinkingConfig(thinking_level="medium", include_thoughts=True)` and stream `part.thought` chunks to a collapsible status area.

```python
# Interactions API: stateful, streamed, medium thinking, visible thought progress
stream = client.interactions.create(
    model="gemini-4-hydrogen",
    previous_interaction_id=prev_id,  # server-side state, avoids re-uploading history/media
    input=user_turn,
    generation_config={
        "thinking_level": "medium",   # overrides Hydrogen's default "high"
        "thinking_summaries": "auto", # puts progress on screen during thinking
    },
    stream=True,
)
```
