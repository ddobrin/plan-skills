# `optimize` Plugin Skills

Multi-model prompt, skill, subagent, LLM latency, and code simplification skills for **Google Antigravity CLI (AGY CLI)** across **Google Gemini (1P)** and **Anthropic Claude (3P)** models.

## Credits & Attribution

- **`prompt-audit` concept & framing:** Lance Martin — [`x.com/RLanceMartin/status/2095170001175199771`](https://x.com/RLanceMartin/status/2095170001175199771)
- **`prompt-audit` open-source foundation adapted for multi-model AGY:** Anthropic [`skills/claude-api/shared/prompt-audit.md`](https://github.com/anthropics/skills/blob/main/skills/claude-api/shared/prompt-audit.md)
- **`latency-optimize` methodology adapted for 1P Gemini, 3P Claude & AGY surfaces:** Anthropic [`claude-cookbooks/latency_optimization/latency_optimization.ipynb`](https://github.com/anthropics/claude-cookbooks/blob/main/latency_optimization/latency_optimization.ipynb) and Google Gemini API documentation ([`aistudio.google.com/docs/latest-model`](https://aistudio.google.com/docs/latest-model))
- **`simplify` lineage:** Adapted and modernized from `plugins/plan/skills/simplifier` for standalone cross-model use in AGY across 1P Gemini and 3P Claude sessions

---

## Choosing Between `prompt-audit`, `latency-optimize`, and `simplify`

The three skills in `optimize` are complementary and non-overlapping—use them together or independently depending on the bottleneck:

| Dimension | `prompt-audit` | `latency-optimize` | `simplify` |
|---|---|---|---|
| **Primary goal** | **Model-and-project fit** — remove dated prompting cruft, stale repo facts, instruction conflicts, and breaking API fossils | **Actual & perceived speed** — diagnose and cut TTFT, TPOT/OTPS, E2E TTLT, tail latency (`p99`), and blank-screen wait | **Code clarity & maintainability** — reduce cognitive complexity, nesting, and redundant indirection with strict behavioral preservation |
| **Core question** | *"Does every instruction still fit the current model and match repo reality?"* | *"Where do wall-clock seconds go (`calls × TTFT + tokens / OTPS + overhead`), and what clears the quality floor fastest?"* | *"Can this code be expressed more clearly and idiomatically with identical observable behavior and passing checks?"* |
| **Default mode** | Audit-first, propose-only diff | Audit-first, propose-only diff + benchmark plan | Applies minimal verified edits in place (or propose-only diff when asked); never commits |
| **Primary levers** | Pressure-language cleanup, CoT scaffold removal, repo-fact verification, cross-file conflict resolution, tool-contract precision, API `400` fossil fixes | Prefix caching & pre-warming, server-side state (Interactions API / Message Threads), prefetch & bigger pages, parallel tool/subagent fan-out, background compaction, structured/compact outputs, thinking/effort tuning, model tiering & fast modes, paired `p99` stops+signals, streaming & thinking-progress UX | Guard clauses / early returns, eliminating nested ternaries & control-flow flags, removing dead code & hollow wrappers, cohesive helper extraction, local style & typing alignment, equivalence verification |
| **Deliverables** | Confidence-ranked Audit Report + Selective Unified Proposed Diff | Ranked Latency Audit Report + Selective Unified Proposed Diff + TTFT/TPOT/E2E Benchmark & Quality-Gate Verification Plan | Verified in-place edits (or dry-run diff) + Scope, Changes, Verification & Flagged Issues summary |
| **Optional pre-scanner** | `skills/prompt-audit/scripts/surface_scan.py` | `skills/latency-optimize/scripts/latency_scan.py` | None (uses `git diff` and the repository's native linters, type-checkers, and test runners) |

---

## Design Decision: Unified Multi-Model Skills + Lazy-Loaded Model Profiles

Antigravity (`agy`) natively supports both **Google Gemini (1P)** and **Anthropic Claude (3P)** models across sessions. Rather than shipping fragmented per-vendor skills (`*-gemini`, `*-claude`), each skill in `optimize` uses **one unified workflow engine (`SKILL.md`, comfortably under AGY's 24,000-byte load cap)** backed by modular, on-demand reference files under `references/`:

| Concern | Unified Skill + `references/` | Separate Per-Model Skills |
|---|---|---|
| **Core methodology** | Single source of truth for workflow steps, guardrails, and deliverable contracts | ~80% duplicated across skills; drifts quickly |
| **Cross-model AGY surfaces** | Natively audits unpinned `SKILL.md`, `agent.md`, `AGENTS.md`, `rules/`, and `run_workflow` scripts in **`cross-model`** mode so changes work cleanly on *both* Gemini and Claude | Each skill only sees one vendor and can introduce changes that degrade the other family |
| **Mixed repositories** | Audits each surface against its resolved target (`cross-model`, `gemini`, `claude`, or per-file `mixed`) in one pass | Requires running and reconciling multiple separate audits |
| **Discovery & token cost** | Crisp skill catalog entries; only the needed `references/*.md` file(s) load after Step 0 resolves the target | Clutters discovery with competing skills and fragments triggering |
| **Extensibility** | Supporting a new model generation updates one file under `references/` | Requires cloning and maintaining another full skill |

---

## Included Skills

### 1. `prompt-audit` — Multi-Model Prompt, Skill, and Subagent Auditor
Non-interactively audits skills (`SKILL.md`), custom subagents (`agents/*/agent.md`), instruction files (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `rules/*.md`), workflow scripts, tool descriptions, and Gemini/Claude SDK request code to find and remove dated prompting patterns, stale repo facts, instruction conflicts, and model-upgrade fossils.

- **Always produces two deliverables:**
  1. **Confidence-ranked Audit Report** (stated assumptions, prompt surface inventory, executive summary, High → Medium → Low findings with `file:line`, quoted evidence, pattern ID, target-grounded rationale, and concrete action).
  2. **Selective Proposed Diff** (one finding per hunk, High/Medium actionable items only; never applies edits unless the user explicitly asks).
- **Four automatic target modes (Step 0):** `cross-model` *(default for unpinned AGY surfaces)*, `gemini` ([`references/google-gemini.md`](./skills/prompt-audit/references/google-gemini.md)), `claude` ([`references/anthropic-claude.md`](./skills/prompt-audit/references/anthropic-claude.md)), and `mixed`.
- **Keep List discipline:** Protects domain context, fragile-operation scripts, tool contract detail, demonstrated prohibitions, calibrated trigger descriptions, and working redundancy—an audit on a clean surface proposes an empty diff.
- **Optional pre-scanner (`scripts/surface_scan.py`):** Stdlib-only Python helper (no symlinks, strict secret exclusions) that builds the prompt surface inventory, resolves the target mode, and surfaces greppable anti-pattern candidates with `file:line` coordinates.
- **Triggers:** `"/prompt-audit"`, `"audit prompts"`, `"remove dated prompting patterns"`, `"upgrade skills for Gemini 4 / Claude 5.5"`, `"review custom subagents"`, `"check for stale instructions or prompt cruft"`.

### 2. `latency-optimize` — 1P Gemini, 3P Claude & Antigravity Latency Auditor
Non-interactively audits LLM application code (Google Gemini 1P and Anthropic Claude 3P API/SDK calls) and Antigravity surfaces (always-on rules, `SKILL.md`, custom `agent.md` subagents, `run_workflow` scripts) to diagnose where wall-clock time goes (`TTLT ≈ calls × TTFT + (thinking + output) ÷ OTPS + overhead`) and eliminate TTFT, TPOT/OTPS, E2E TTLT, `p99` tail-latency, and perceived-wait bottlenecks.

- **Audit-first & propose-only by default — always produces three deliverables:**
  1. **Ranked Latency Audit Report** (inferred workload latency profile, surface & call-site inventory, critical-path equation breakdown, and findings ranked by **Clear Wins → Loop/Architecture Wins → Cost-for-Speed Tradeoffs → Quality-Gated Tradeoffs** with `file:line`, quoted evidence, lever ID `L1`–`L6`, affected metric, tradeoff class, confidence, and action).
  2. **Selective Unified Proposed Diff** (one finding per hunk covering High/Medium Clear Wins and self-contained Loop/Arch fixes; keeps unproven quality-risking model/thinking downgrades out of the automatic diff; never edits files on disk unless explicitly asked).
  3. **TTFT / TPOT / E2E Benchmark & Quality-Gate Verification Plan** (eval dataset & accuracy floor first, monotonic `perf_counter` instrumentation separating `TTFT-thinking`, `TTFT-text`, `TTLT`, `OTPS`, and cache hit %, staged hill-climb matrix, and paired bootstrap significance testing at `p < 0.05` — never fires live paid API calls unless explicitly asked).
- **Provider & surface profiles (Step 0 progressive disclosure):**
  - `gemini` — loads [`references/google-gemini.md`](./skills/latency-optimize/references/google-gemini.md) (Gemini 4 Carbon/Neon/Argon/Hydrogen & 3.8 Flash / 3.5 Flash-Lite / zero-output-token `gemini-decision-1`, catching Neon/Hydrogen's implicit `high` `thinking_level` default, Interactions API `previous_interaction_id`, implicit caching `>= 4,096` tokens + `2,050`-token turn delta, `thinking_summaries: "auto"` / `include_thoughts=True`, Priority vs. Standard vs. Flex tiers, `media_resolution`).
  - `claude` — loads [`references/anthropic-claude.md`](./skills/latency-optimize/references/anthropic-claude.md) (Opus/Sonnet/Haiku 5.5 OTPS & the OTPS paradox, fast mode `speed: "fast"`, adaptive thinking + `output_config.effort` + cache-safe mid-conversation per-turn effort, Sonnet 5.5 `between_tools` & Haiku 5.5 `thinking: disabled`, prompt caching & `max_tokens: 0` pre-warming, Message Threads, background compaction, Programmatic Tool Calling, `eager_input_streaming`, `display: "summarized"`/`"updates"`, task budgets).
  - `agy` — loads [`references/agy-surfaces.md`](./skills/latency-optimize/references/agy-surfaces.md) (always-on rule token tax, 24 KB `SKILL.md` cap, subagent model tiering, parallel `invoke_subagent` fan-out, `run_workflow` `phase(...)` + `await parallel(items, fn)` vs. serial `agent()` calls & default/inherited-model fan-out tax, deterministic Python offloading, cache-warm staggering).
- **Optional pre-scanner (`scripts/latency_scan.py`):** Stdlib-only Python helper (no symlinks, strict secret exclusions, AST-backed Python/`run_workflow` data-dependency & loop checks, JS/TS/Go/Markdown lexer) that inventories latency surfaces and surfaces `L1`–`L6` candidate hits with exact `file:line` coordinates.
- **Triggers:** `"/latency-optimize"`, `"optimize latency"`, `"reduce TTFT / TTLT / p90 / p99"`, `"why is this agent or workflow slow"`, `"add streaming, caching, prefetch, or parallel fan-out"`, `"tune thinking_level / effort / fast mode"`, `"design a latency benchmark plan"`.

### 3. `simplify` — Behavior-Preserving Code Refactoring
Refines source code for clarity, shallow control flow, local consistency, and long-term maintainability while strictly preserving observable runtime behavior, public interfaces, and passing verification checks across 1P Gemini and 3P Claude sessions.

- **Default scope & execution:** Targets explicitly named files/symbols or defaults to uncommitted changes (unstaged and staged `git diff`). Applies minimal, verified edits in place by default (or emits a proposed unified diff when asked for a review-only / dry-run pass), leaves clean code untouched, and never runs `git commit` or `git push`.
- **Behavioral equivalence & Keep List discipline:** Preserves return values, error types/messages, side-effect order, mutation/aliasing, lazy evaluation, concurrency boundaries, public APIs, and performance invariants. Separates refactoring from feature work or silent bug fixes (reporting latent bugs under **Flagged Issues**), and never weakens or skips tests to make a refactor pass.
- **On-demand equivalence reference ([`references/equivalence-and-patterns.md`](./skills/simplify/references/equivalence-and-patterns.md)):** Loaded selectively for stateful, concurrent, error-heavy, or language-subtle refactors—covering cross-language traps (Python, JS/TS, Go, Java/Kotlin, Rust/C++) and canonical simplification patterns vs. over-simplification traps without adding latency to simple cleanups.
- **Triggers:** `"/simplify"`, `"simplify code"`, `"clean up this diff"`, `"refactor for clarity"`, `"reduce nesting or cognitive complexity"`, `"remove dead code or redundant abstractions"`.

---

## Directory Layout

```text
plugins/optimize/
├── plugin.json                                     # Antigravity plugin manifest
├── README.md                                       # This guide
└── skills/
    ├── prompt-audit/
    │   ├── SKILL.md                                # Lean 8-step prompt audit engine, Keep List & contracts (<24 KB)
    │   ├── references/
    │   │   ├── universal-patterns.md               # Complete Group 1–4 universal anti-pattern catalog
    │   │   ├── google-gemini.md                    # Gemini 3.x / 4 API & prompting audit profile
    │   │   ├── anthropic-claude.md                 # Claude 4.6–5.5 API, caching & prompting profile
    │   │   └── agy-surfaces.md                     # AGY surfaces, 24 KB load cap & cross-model portability
    │   ├── scripts/
    │   │   └── surface_scan.py                     # Optional stdlib-only inventory & prompt signal scanner
    │   └── tests/
    │       └── test_surface_scan.py                # Unit test suite for surface_scan.py
    ├── latency-optimize/
    │   ├── SKILL.md                                # Lean 8-step latency audit engine, guardrails & contracts (<24 KB)
    │   ├── references/
    │   │   ├── latency-fundamentals.md             # Latency equation, L1–L6 lever catalog, OTPS paradox, Stop+Signal p99
    │   │   ├── google-gemini.md                    # 1P Gemini 4 / 3.x / Decision 1 latency & streaming profile
    │   │   ├── anthropic-claude.md                 # 3P Claude 5.5 / 4.6+ latency, fast mode, caching & threads profile
    │   │   ├── agy-surfaces.md                     # AGY rules, skills, subagent tiering & run_workflow parallelism
    │   │   └── benchmark-verification.md           # Eval-first quality gate, instrumentation, hill-climb & bootstrap stats
    │   ├── scripts/
    │   │   └── latency_scan.py                     # Optional stdlib-only AST + lexer latency pre-scanner
    │   └── tests/
    │       └── test_latency_scan.py                # Unit test suite for latency_scan.py
    └── simplify/
        ├── SKILL.md                                # Lean 5-step behavior-preserving refactoring engine & Keep List (<24 KB)
        └── references/
            └── equivalence-and-patterns.md         # On-demand cross-language equivalence traps & refactoring patterns
```

---

## Installation

### 1. Install as an AGY Plugin (Recommended)

#### From a Local Clone / Folder
From the repository root:

```bash
agy plugin validate ./plugins/optimize
agy plugin install ./plugins/optimize
agy plugin list
```

To refresh an already-installed copy after pulling or editing files:

```bash
agy plugin uninstall optimize && agy plugin install ./plugins/optimize
```

#### From the GitHub Repository
Clone the repository and install the `optimize` plugin directory:

```bash
git clone https://github.com/ddobrin/plan-skills.git
cd plan-skills
agy plugin validate ./plugins/optimize
agy plugin install ./plugins/optimize
```

### 2. Install as Loose Skills (Optional)
All three skills (`prompt-audit`, `latency-optimize`, and `simplify`) are self-contained inside their folders. Always copy the **entire directory** (`cp -R`) so `references/` and optional `scripts/` remain aligned next to `SKILL.md`:

```bash
# Global loose install
mkdir -p "$HOME/.gemini/config/skills"
for s in prompt-audit latency-optimize simplify; do
  rm -rf "$HOME/.gemini/config/skills/$s"
  cp -R "plugins/optimize/skills/$s" "$HOME/.gemini/config/skills/$s"
done

# Or project-scoped loose install
mkdir -p ".agents/skills"
for s in prompt-audit latency-optimize simplify; do
  rm -rf ".agents/skills/$s"
  cp -R "plugins/optimize/skills/$s" ".agents/skills/$s"
done
```

---

## Usage

### Interactive / Autonomous in AGY

#### `prompt-audit`
- **Cross-model audit of AGY skills & subagents:**
  `Run /prompt-audit on plugins/plan to find dated prompting patterns, stale paths, and instruction conflicts.`
- **Targeting a Gemini 4 or Claude 5.5 upgrade:**
  `Run /prompt-audit targeting gemini-4-carbon across src/llm/ and agents/.`
  `Run /prompt-audit targeting claude-opus-5-5 on our prompts and tool schemas.`
- **Apply safe fixes directly:**
  `Run /prompt-audit on .agents/ and apply the high-confidence cleanup fixes.` *(Low-confidence `flag` items and Group 2 contradicted-fact/conflict edits remain proposed-only for confirmation.)*

#### `latency-optimize`
- **Full-stack latency audit of LLM app code (1P Gemini & 3P Claude):**
  `Run /latency-optimize on src/agents/ to cut p90 TTFT and p50 TTLT across our Gemini and Claude endpoints.`
- **Antigravity workflow & subagent makespan audit:**
  `Run /latency-optimize on plugins/plan and workflows/ to find serial subagent bottlenecks, always-on token tax, and model-tiering wins.`
- **Targeted Gemini 4 / Claude 5.5 tuning & benchmark plan:**
  `Run /latency-optimize targeting claude-opus-5-5 on src/support_bot/ and design a quality-gated benchmark plan for caching, prefetch, effort, and fast mode.`
- **Apply zero-tradeoff Clear Wins only:**
  `Run /latency-optimize on src/llm/ and apply only the Clear Win fixes (streaming, cache stability, timeouts); keep model/effort changes proposed-only.`

#### `simplify`
- **Clean up your current uncommitted diff:**
  `Run /simplify on my current changes to flatten nesting, remove redundant helpers, and verify tests pass.`
- **Refactor a specific file or module for clarity:**
  `Run /simplify on src/billing/reconciler.py to reduce cognitive complexity while preserving exact behavior.`
- **Dry-run / review-only suggestions:**
  `Run /simplify on src/parser/ in review-only mode and propose a unified diff without editing files.`

### Optional Pre-Scanner CLIs
Run either deterministic pre-scanner directly from any repository root (read-only, never touches secrets or symlinks):

```bash
# Prompt-audit pre-scanner
python3 plugins/optimize/skills/prompt-audit/scripts/surface_scan.py . --format markdown
python3 plugins/optimize/skills/prompt-audit/scripts/surface_scan.py src/ --target gemini --format json

# Latency-optimize pre-scanner
python3 plugins/optimize/skills/latency-optimize/scripts/latency_scan.py . --format markdown
python3 plugins/optimize/skills/latency-optimize/scripts/latency_scan.py src/ --target claude --format json
```

---

## Tests

Run both pre-scanner test suites from the repository root:

```bash
python3 -B -m unittest discover -s plugins/optimize/skills/prompt-audit/tests -v
python3 -B -m unittest discover -s plugins/optimize/skills/latency-optimize/tests -v
```
