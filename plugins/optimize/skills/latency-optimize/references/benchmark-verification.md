# TTFT / TPOT / E2E Benchmark & Quality-Gate Verification Plan

Load this reference during **Step 7** to construct a concrete, workload-specific verification plan. **Never fire live paid API benchmarks automatically** unless the user explicitly asks to execute them—deliver the exact harness design, eval criteria, and hill-climb matrix for the user to run.

---

## 1. Golden Rule: Quality Floor Before Speed

Some of the fastest configurations fail badly on accuracy (e.g., disabling thinking can drop accuracy by 20+ points on rule-heavy workflows, or a smaller model can miss subtle edge cases). Before shipping any latency optimization:

1. **Freeze a representative eval set** spanning the workload's real task distribution (easy, medium, and hard cases—not a single toy prompt).
2. **Declare the hard quality floor up front** (e.g., `>= 95%` exact-match / task-success rate, `0` malformed tool/JSON errors, `0` safety/policy regressions).
3. **Declare the primary latency metric & percentile** matching how users feel the wait:
   - Real-time / voice / autocomplete → **p90 TTFT** (specifically `TTFT-text`, time to first visible non-thinking token).
   - Interactive chat / coding agent → **p50 & p90 TTLT (E2E)** + **perceived TTFT** (time to first streamed thought/status/text).
   - Synchronous backend gate / router → **p95 & p99 TTLT**.
   - Multi-agent workflow / batch → **wall-clock makespan** and **cost per task**.
4. **Reject any setting below the quality floor**, regardless of how fast it is. Among settings clearing the quality floor, pick the fastest within the cost budget.

---

## 2. Exact Instrumentation Specification

Measure every request and task using monotonic clocks (`time.perf_counter()` in Python; `performance.now()` in JS/TS) and keep **retry backoff outside single-call model timing** (while recording total E2E time including retries separately so tail impact stays visible):

| Metric | How to Measure | Why It Matters |
|---|---|---|
| `ttft_first_event_s` | `t_first_delta - t_send` (any streamed event: thought summary, tool delta, or text) | Measures **perceived** responsiveness in streaming UIs |
| `ttft_text_s` | `t_first_text_delta - t_send` (first visible answer text token) | Measures true voice/real-time TTFT; exposes hidden up-front thinking delay |
| `call_ttlt_s` | `t_stream_complete - t_send` | Full single-call wait |
| `task_ttlt_s` (E2E) | `t_task_done - t_task_start` (includes all model calls, tool waits, compaction, retries) | What the user or upstream caller actually waits for |
| `otps` & `tpot_ms` | Fit per-call `call_ttlt_s ≈ a + b × total_output_tokens` across calls (where `total_output_tokens = thinking + visible + tool_args`); `OTPS = 1 / b`, `TPOT = 1000 × b`, intercept `a ≈ TTFT + network` | Cleanly separates fixed per-call overhead (`calls × a`) from decode time (`tokens × b`)—instantly reveals whether to fix round-trips or output speed |
| `calls_per_task` | Count of LLM API calls per completed task | Tracks round-trip reduction (`L2`) |
| `cache_hit_ratio` | Claude: `cache_read_input_tokens / (input_tokens + cache_creation_input_tokens + cache_read_input_tokens)`. Gemini: `usage.total_cached_tokens / usage.total_input_tokens` (Interactions) or `usage_metadata.cached_content_token_count / prompt_token_count` (`generateContent`) | Confirms prefix caching is actually hitting (a drop to 0% immediately signals a prefix invalidator) |
| `stop_reason` / `finish_reason` | Count `max_tokens`/`MAX_TOKENS`, `refusal`, timeouts, and turn-cap hits | Ensures `L5` tail caps catch only genuine runaways (`0%` false trips on healthy eval tasks) |

### Minimal Reference Timing Wrapper (Adapt to Target SDK)

```python
import time

def timed_call(stream_factory, deadline: float | None = None):
    """Separates first-event TTFT, first-text TTFT, and full call TTLT."""
    t0 = time.perf_counter()
    if deadline is not None and t0 >= deadline:
        raise TimeoutError("Task deadline exceeded before model call")
    marks: dict[str, float] = {}
    for event_kind, _chunk in stream_factory(timeout=None if deadline is None else deadline - t0):
        now = time.perf_counter() - t0
        marks.setdefault("first_event_s", now)
        if event_kind == "text":
            marks.setdefault("first_text_s", now)
    marks["ttlt_s"] = time.perf_counter() - t0
    return marks
```

---

## 3. Staged Hill-Climb Experiment Matrix

Never run an unbounded Cartesian sweep over every lever—group changes into four disciplined stages:

| Stage | Levers Tested | Pass Criterion |
|---|---|---|
| **Stage 0: Baseline** | Current production config (unmodified) across `>= 3` repeated trials | Establish baseline accuracy, p50/p90/p99 TTFT & TTLT, OTPS, calls/task, cache hit %, and $/task |
| **Stage A: Clear Wins Bundle** | Prefix caching + cache-stability fixes (`L1`), streaming + thinking/tool progress UX (`L6`), parallelizing independent read-only calls (`L2`), safe tail timeouts/turn caps (`L5`), Structured Outputs replacing JSON-retry loops (`L3`) | Keep as **new baseline** once accuracy holds and latency/cost improve or stay flat |
| **Stage B: Loop & Output Architecture** | Prefetch, bigger pages, server-side conversation state (`previous_interaction_id` / Message Threads), background compaction, code/PTC offload, concise output shape (`L2`/`L3`) | Keep levers that improve the target metric (watch TTFT vs. TTLT trade-offs!) without regressing accuracy |
| **Stage C: Quality-Gated & Cost-for-Speed Sweep** | Step down `thinking_level` / `effort` (plus mid-conversation per-turn effort), test model tiers (Gemini 4 Hydrogen/Argon / 3.8 Flash / Flash-Lite / Decision 1; Claude Sonnet 5.5 / Haiku 5.5), test fast serving tiers (Claude `speed: "fast"`, Gemini Priority), test `between_tools` / `disabled` where supported | Shortlist only arms clearing the quality floor; compare **Pareto frontier** of `(target latency, cost/task)` |
| **Stage D: Tail-Latency (`p99`) Audit** | Replay recorded sweep traces against proposed `TURN_CAP`, `TIME_LIMIT`, and `max_tokens` thresholds | Verify healthy-task trip rate is `~0%` and forced-cutoff fallback UX degrades gracefully |

---

## 4. Statistical Rigor & Variance Controls

LLM serving latency is noisy (traffic load, time of day, region, cache state, and run-to-run variance can shift p90 by 1–2+ seconds on identical prompts):

1. **Repeat trials (`>= 3` rounds per arm; `>= 5` for single-prompt micro-benchmarks):** Never judge a lever from one run. Interleave or randomize arm order across rounds to reduce time-of-day drift.
2. **Paired bootstrap significance test (`p < 0.05`):** When comparing candidate arm $B$ against baseline $A$ on the same eval tasks, resample task IDs with replacement (e.g., 2,000–10,000 bootstrap draws) and compute the confidence interval for $\Delta \text{p50}$, $\Delta \text{p90}$, and $\Delta \text{accuracy}$. Only claim a win when the difference is statistically significant (`p < 0.05`).
3. **Separate cold vs. warm cache measurements:** Report turn-1 cold TTFT separately from warm-cache subsequent turns so pre-warming and caching effects are not muddled.
4. **Control external confounders:** Note provider endpoint (direct API vs. Vertex AI / Bedrock), region, network RTT, and real vs. mocked tool latency—real downstream tool waits often dominate synthetic benchmarks and open different `L2` parallelization wins.
5. **Re-benchmark on model or traffic shifts:** Latency profiles, OTPS, default thinking levels, and serving tiers evolve across releases; re-run the Stage 0–C eval whenever adopting a new Gemini or Claude model or when task mix shifts.
