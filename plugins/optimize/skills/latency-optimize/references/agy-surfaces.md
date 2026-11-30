# Antigravity (AGY) Surfaces Latency Optimization Reference

Load this reference whenever Step 0's scope includes Antigravity (`agy`) plugins, skills (`SKILL.md`), custom subagents (`agents/*/agent.md`), always-on instruction files (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `rules/*.md`), `run_workflow` scripts, or MCP/tool catalogs.

In AGY, latency is dominated by **four multiplicative levers**: (1) always-on context prefix size & cache stability, (2) agent loop round-trips & tool overhead, (3) subagent concurrency vs. serial execution, and (4) model tiering across orchestrators vs. workers.

---

## 1. AGY Surface Latency Map

| Surface | Loaded / Executed When | Primary Latency Failure Modes | High-Leverage Fixes |
|---|---|---|---|
| **Always-On Rules** (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `rules/*.md`, `.agents/rules/*.md`) | Injected into prefix on **every single turn** | Bloated multi-hundred-line files (>150 lines / >8 KB) inflate prefill tokens on every turn; embedding dynamic/volatile content busts prefix caching | Keep ultra-lean; move rare workflows into on-demand skills; enforce mechanical checks with scripts/hooks instead of prose walls; keep content static across turns |
| **Skills** (`skills/*/SKILL.md` + `references/`, `scripts/`) | Frontmatter always in catalog; body on activation (first **24,000 bytes** loaded) | Oversized `SKILL.md` loads bulky reference tables on every trigger (or silently truncates at 24 KB); prose tells the agent to run deterministic checks via LLM inspection instead of a fast helper script; verbose `<scratchpad>` / CoT mandates bloat output decode | Keep `SKILL.md` as a crisp workflow router (<18–20 KB); split heavy tables into on-demand `references/*.md` loaded conditionally; bundle fast stdlib-only scripts (`scripts/*.py`) for deterministic scanning/counting/validation |
| **Custom Subagents** (`agents/*/agent.md`, `agents/*.md`) | Spawned via `/agents` or `invoke_subagent` | Pinning heavyweight frontier models (`gemini-4-carbon`, `claude-opus-5-5`) on narrow lookup, search, linting, or extraction subagents; overly broad `tools:` catalogs inflating per-turn schema tokens; serializing independent subagent dispatches | Match subagent `model:` tier to task difficulty (or omit `model:` when session inheritance is intended); narrow `tools:` to only what the role uses; design prompts for clean single-pass parallel fan-out |
| **Workflow Scripts** (`run_workflow` Python scripts + `workflow.json`) | Executed as orchestrated multi-agent pipelines | Sequential `await agent(...)` calls or `for` loops over independent items instead of `await parallel(items, fn)`; `await parallel(items, fn)` fanning out N workers with omitted/`None`/`"inherit"` `model=` (burning flagship latency/cost on trivial workers); running deterministic JSON parsing, filtering, or tallying inside `agent()` instead of plain Python; launching parallel workers cold on a huge shared context | Organize stages with `phase("Name")` and fan out independent items with `await parallel(items, lambda item: agent(...))` (using `workspace="branch"`/`"share"` or strictly disjoint target files for edits); assign fast models (`"flash"`, `"flash_lite"`, `gemini-4-hydrogen`, `gemini-3.8-flash`, `claude-sonnet-5-5`, `claude-haiku-5-5`) to narrow workers; use plain Python for deterministic glue/routing/scoring; constrain worker output via `schema=` |
| **MCP & Tool Catalogs** | Attached to model context every turn | 30+ always-loaded tools bloating turn-0 prefix; chatty tools returning megabytes of unfiltered JSON/logs that blow up next-turn prefill and force extra turns | Prune unused tools per subagent; return compact filtered/paginated payloads with larger sensible page sizes when paging is required; prefer single composite read/search commands over 10 micro-tool round-trips |

---

## 2. AGY-Specific Latency Patterns & Fixes

### A. Parallel Fan-Out vs. Serial Execution (`L2`)
1. **Parallel `invoke_subagent` in one turn:**
   - Whenever a skill or orchestrator `agent.md` dispatches independent investigators, reviewers, validators, or file-disjoint engineers, instruct dispatching them **in parallel in a single turn** (e.g., 3 lens-partitioned skeptics, or up to 4 file-disjoint `engineer` workers) rather than *"dispatch agent 1, wait for its result, then dispatch agent 2"*.
   - **Guardrail:** Never parallelize tasks with data dependencies or overlapping file writes on a shared workspace.
2. **Parallel `run_workflow` fan-out (`await parallel(items, fn)`):**
   - Audit every `run_workflow` script (staged via `phase("Name")`) for consecutive independent `await agent(...)` calls or `for item in items: await agent(...)` loops.
   - Replace independent sequential awaits with `await parallel(items, lambda item: agent(...))` (or a named helper function passed to `parallel(items, worker_fn)`), reserving `await pipeline(items, fn)` for genuinely sequential multi-stage pipelines.
   - **Flag `workspace="inherit"` write collisions:** Never suggest moving file-editing workers into `await parallel(items, fn)` on `workspace="inherit"` unless their target paths are strictly disjoint—otherwise specify `workspace="branch"` or `workspace="share"`.

### B. Subagent Model Tiering (`L4`)
Audit `agents/*/agent.md` frontmatter `model:` fields and `run_workflow` `agent(model=...)` calls across the full roster:

| Subagent / Worker Role | Recommended 1P Gemini Tier | Recommended 3P Claude Tier | Rationale |
|---|---|---|---|
| **Read-only search / fact lookup / triage / extraction / log scan** | `gemini-3.8-flash`, `gemini-3.5-flash-lite`, or `gemini-4-hydrogen` (`low`/`medium`) | `claude-haiku-5-5` or `claude-sonnet-5-5` (`low`) | Bounded reasoning; parallel fan-out + fast OTPS cuts wall-clock dramatically |
| **Everyday implementation / scoped edits / test writing / verification** | `gemini-4-hydrogen` or `gemini-4-argon` | `claude-sonnet-5-5` | High speed + strong tool/code accuracy; avoids deliberate-tier decode drag |
| **Deep architecture / hard debugging / adversarial synthesis / complex planning** | `gemini-4-carbon` or `gemini-4-neon` | `claude-opus-5-5` (optionally `speed: "fast"` in API apps) | Worth the extra reasoning latency to avoid wrong plans and costly rework cycles |

- **Watch inherited-model fan-out in `run_workflow`:** Because `agent(..., model=None)` defaults to inheriting the parent session's model (same as `model="inherit"`), if the parent runs on `gemini-4-carbon` or `claude-opus-5-5` and `await parallel(items, lambda f: agent(...))` spawns 8 parallel lookup workers without an explicit fast `model=` (e.g., `model="flash"`, `"flash_lite"`, or a fast tier ID), all 8 pay flagship latency and cost. Flag heavy fan-out on default/inherited models as a **Quality-Gated / Cost-for-Speed** tiering candidate unless the workers truly require frontier reasoning.
- **Keep portable skills unpinned unless role-specific:** Do not hardcode a single vendor's model ID into a shared cross-model `SKILL.md` or general-purpose `agent.md` when the plugin supports both 1P Gemini and 3P Claude sessions—instead recommend tier guidance or configurable workflow arguments (`args.get("worker_model", ...)`).

### C. Eliminating Unnecessary Tool Round-Trips in Skills & Subagents (`L2`)
- **Batch read-only discovery:** Skills that instruct *"first run `ls`, then read file A, then check git status, then read file B"* sequentially force 4+ model TTFT cycles. Instead, instruct batching independent `read_file` calls in parallel and combining lightweight read-only shell discovery checks into a single bounded `run_command`.
- **Deterministic helper scripts (`scripts/*.py`):** When a skill needs to scan a directory, parse JSON/YAML, validate schemas, compute diffstats, or extract regex signals across 50 files, doing it turn-by-turn via the LLM burns 10–30 round-trips. Offloading deterministic pre-work to a fast stdlib-only script collapses 20 turns into **1 tool call**.
- **Constrained subagent return schemas:** In `run_workflow`, pass `schema=...` on `agent(...)` (or specify a crisp structured return contract in `agent.md`) so worker outputs stay compact and don't bloat the parent orchestrator's context or waste decode tokens on verbose prose recaps.

### D. Prefix Cache Stability & Shared-Context Fan-Out (`L1`)
- **Static top-of-file ordering:** In `AGENTS.md`, `rules/*.md`, and custom `agent.md`, keep static invariants and role contracts stable; never instruct harnesses to dynamically rewrite or re-inject rolling reminders into system instructions every turn.
- **Avoid cold-cache stampedes on parallel subagents:** When an orchestrator or workflow spawns multiple subagents that all load the same huge document/spec (>50K tokens), launching all N at the exact same millisecond causes N cold prefill reads. Recommend either passing each subagent only the targeted slice it needs, or staggering/pre-warming when sharing one massive prefix.

### E. Measuring AGY Workflow & Swarm Latency
When a workspace uses `plugins/viewers` (`workflow-trajectory`, `swarm-trajectory`, `teamwork-trajectory`), recommend inspecting post-run telemetry in Step 7 (span vs. cumulative active time, peak concurrency, speedup factor, per-worker `input` / `output` / `cache_read` tokens, and cache-hit %) to confirm that proposed changes actually improved wall-clock makespan rather than merely shifting tokens around.
