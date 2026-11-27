# Antigravity (AGY) Surfaces & Cross-Model Portability Reference

Load this reference whenever Step 0's scope includes Antigravity (`agy`) plugins, skills, custom subagents, rules, workflows, or workspace instruction files (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`).

AGY sessions switch seamlessly between **Google Gemini** (e.g., Gemini 4 Carbon / Neon / Hydrogen / Argon, Gemini 3.8 Flash) and **Anthropic Claude** (e.g., Claude Opus 5.5, Sonnet 5.5, Haiku 5.5). Unless a skill or subagent explicitly pins a single model, every instruction file is a **cross-model artifact**.

---

## 1. AGY Prompt Surface Map (Step 1 Inventory)

| Surface | Standard Locations | Loaded When | Primary Audit Focus |
|---|---|---|---|
| **Plugin Manifest** | `plugin.json` (root or `.antigravity-plugin/`) | Plugin discovery | Valid schema keys (`name`, `displayName`, `description`, `version`, `suggestedPrompts`, etc.); no stale descriptions or unrecognized keys (`agy plugin validate --strict`) |
| **Skills** | `skills/<kebab-name>/SKILL.md` + `references/`, `scripts/` | Frontmatter always in catalog; body on activation (AGY loads first **24,000 bytes** of `SKILL.md`) | Frontmatter `name` matches folder; `description` uses crisp intent categories + `"Use when..."` / `"Don't use for..."` without query-list sprawl; body stays comfortably under 24,000 bytes by delegating heavy reference tables to `references/`; no duplicated prose between `SKILL.md` and `references/` |
| **Custom Subagents** | `agents/<name>/agent.md` or `agents/<name>.md` | On `/agents` selection or `invoke_subagent` | Tool allowlist matches actual instructions (no prose referencing undeclared tools); clear role/mission/verification contract; no redundant duplicate specialist agents |
| **Always-On / Scoped Rules** | `AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `rules/*.md`, `.agents/rules/*.md` | Every turn (or directory-local) | Keep ultra-lean (every token is paid on every turn); move long workflows into skills; enforce hard order/safety gates with hooks or linters instead of prose walls; zero conflicts with skills or peer instruction files |
| **Workflow Scripts** | `run_workflow` Python scripts + sibling `workflow.json` | On workflow invocation | Check hardcoded retired model strings in `agent(model=...)`; verify parallel write agents don't collide on `workspace="inherit"`; move deterministic routing/tallying steps out of `agent()` into Python |
| **MCP / Tool Schemas** | Tool declarations in code or MCP server definitions *(never read `.mcp.json` secrets/env blocks)* | Every request when attached | Group 3 contract accuracy: 3–4+ sentences, parameter semantics, caveats, no behavioral steering or worked examples |

---

## 2. Cross-Model Portability Rules (Default for Unpinned AGY Skills & Subagents)

When Target Mode is **`cross-model`**, flag any instruction that works on only one model family—or actively degrades *either* modern Gemini or modern Claude:

| Cross-Model Hazard | Why It Breaks Portability | Confidence | Fix |
|---|---|---|---|
| **Requesting visible Chain-of-Thought or `"reasoning"` / `"trace"` JSON fields** | Redundant on Gemini 3/4 (wastes output budget); triggers `reasoning_extraction` refusal risk on Claude 5.x | High | `remove` reasoning-reproduction fields; ask for concise user-facing rationale only when end users actually need an explanation |
| **ALL-CAPS shouting walls (`CRITICAL: YOU MUST NEVER...`) in skill/agent bodies** | Causes over-triggering and literal rigidity on Claude 4.7–5.5; triggers over-analysis on Gemini 3/4 | High | `rewrite` to plain declarative imperatives with the technical `"because"` reason |
| **Output-length clamps (`"at most 100 words"`) or update suppressors (`"don't narrate"`, `"hold all findings"`)** | Causes terse/clipped answers on Gemini 3/4 and silent/under-narrated tool loops on Claude 5.5 | High | `remove` numeric caps and suppressors; express qualitative audience/detail expectations instead |
| **Tool-use discouragement (`"minimize tool calls"`, `"only read files if strictly needed"`)** | Claude Sonnet 5.5 obeys literally and skips ground-truth checks; Gemini agents skip verification reads | High | `remove`; replace with positive verification criteria (`"read the file before editing or making claims about it"`) |
| **Provider-specific API/harness hacks leaked into model-agnostic skills** | E.g., hardcoding Claude-only `<antThinking>` tags, Claude-only beta flags, Gemini-only `thinking_level` prose hints, or referencing a single vendor (`"You are Claude..."` / `"You are Gemini..."`) inside a shared AGY skill | High | `rewrite` to provider-neutral behavioral instructions, or move provider-specific mechanics into clearly gated `references/<provider>.md` modules |
| **Hardcoded retired model IDs in subagent frontmatter or workflow scripts** | Pins subagents to deprecated or shut-down models (`gemini-2.5-*`, `gemini-3-pro-preview`, `gemini-3.5-flash`, `claude-3-5-*`, `claude-3-7-*`) | High | `rewrite` to current target model ID or omit `model:` so the agent inherits the session model unless a specific tier is required |
| **Rigid step-by-step choreography for open-ended reasoning tasks** | Degrades autonomous planning on both Gemini 4 and Claude 5.5 | Medium | `rewrite` into goal, constraints, inputs/outputs, and verification criteria; preserve numbered steps only for genuinely fragile sequences |
| **Mixing XML and Markdown delimiters erratically inside one prompt** | Confuses boundary parsing on Gemini 3/4 and bloats structural noise on Claude | Medium | `rewrite` to consistent Markdown headings (preferred for AGY skills/agents) or consistent XML tags |

---

## 3. AGY Subagent & Skill Hygiene Checks (Group 2 & Group 4)

Run these checks explicitly whenever auditing a plugin or `.agents/` directory:

1. **AGY 24 KB `SKILL.md` Truncation Cap (High Confidence):** AGY's loader truncates `SKILL.md` bodies past **24,000 bytes** (`agy plugin validate --strict` flags this as a warning/failure). Any `SKILL.md` body approaching or exceeding 24,000 bytes silently drops its trailing sections at runtime—split reference catalogs into `references/*.md` loaded on demand.
2. **Tool-Name Drift (High Confidence):** Compare every tool name mentioned in a skill or `agent.md` body against its YAML frontmatter `tools:` list (if declared) and current AGY tool names. Flag stale tool names (e.g., referencing tools not in the allowlist, or legacy tool names when the rest of the plugin uses `read_file`/`write_file`/`edit_file`/`run_command`). *(Note: do not flag a plugin's intentional legacy tool convention unless contradicted within the same file or plugin manifest.)*
3. **Skill Body vs. Reference File Duplication (Medium / High Confidence):** If a skill ships `references/` files, `SKILL.md` should stay a crisp workflow/routing index pointing to each reference with a clear *"Load when..."* condition—not copy-paste the same rule tables into both `SKILL.md` and `references/`.
4. **Subagent Roster Deduplication (High Confidence):** Inspect all `agents/*/agent.md` files together. When two subagents declare the same tools and near-identical system prompts differing only in a single domain label, output path, or filter parameter, propose a concrete roster diff folding them into one parameterized agent.
5. **Prose Gates vs. Deterministic Enforcement (Medium Confidence):** In `AGENTS.md` / `rules/` / `SKILL.md`, flag mechanical checks written as long prose checklists (file-naming checks, JSON schema validation, grep checks, `"never run git push"`) that are better enforced by a script, linter, or `PreToolUse` hook.
6. **Cross-File Precedence Check (Group 2):** Compare root `AGENTS.md` / `GEMINI.md` / `CLAUDE.md` against `rules/*.md`, `skills/*/SKILL.md`, and `agents/*/agent.md`. Intentional specialization (a narrower agent brief or path-scoped rule) is an override, not a conflict. Contradictory global rules on the same behavior are a Group 2 conflict—resolve via `git blame` direction or `flag` if ambiguous or safety-weakening.
