# Universal Prompt, Skill, Tool, and Architecture Anti-Patterns

Load this reference during **Step 4** for every audit regardless of target model family. Pair it with [`google-gemini.md`](google-gemini.md), [`anthropic-claude.md`](anthropic-claude.md), and/or [`agy-surfaces.md`](agy-surfaces.md) as selected in Step 0.

---

## Group 1 — Dated Prompt Text

### 1a. Pressure Language & Literal Hedging
Older, less steerable models needed emphatic forcefulness; modern reasoning models follow system prompts closely and literally. Inflated emphasis triggers over-application and rigidity, while hedges on real requirements are read literally as optionality.

| Before (dated) | After (current models) |
|---|---|
| `CRITICAL: You MUST use this tool when...` | `Use this tool when...` |
| `IMPORTANT: NEVER do X` (stacked across a prompt) | State the real constraints plainly with the reason (*because...*) |
| `If in doubt, use [tool]` / `Default to [tool]` | *(delete, or)* `Use [tool] when it improves X` |
| `Be thorough. Do not be lazy. Do not stop early.` | *(delete—current reasoning models are proactive by default)* |
| `Try to include a summary if possible` *(when required)* | `Include a summary.` |
| `You have a tendency to over-X, so don't be too verbose` | State the target behavior directly: `Match response length to task complexity.` |

When several rules are each stamped `CRITICAL`/`IMPORTANT`, emphasis loses signal and makes outputs defensive. Reserve emphasis for a single tested, demonstrably underweighted requirement.

**Signals:** density of ALL-CAPS `MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT`; `!!`; caps emphasis without an adjacent reason; `try to|if possible|ideally` attached to actual requirements; `you (tend to|often|sometimes)` trait claims; `don't be too [adjective]`.

### 1b. Scaffolds Replaced by Native Model / API Capabilities
Swap scaffolds for the native capability rather than polishing their prose. In coding-agent config files (`SKILL.md`, `agent.md`, `AGENTS.md`), the author does not write HTTP request code: still `remove` or `rewrite` the prose scaffold, propose a frontmatter field only where the agent schema supports it, and otherwise note that agent/model settings control it. Never propose SDK request-code edits inside a Markdown skill file.

| Scaffold in Prompt or Request Code | Universal Replacement (see provider refs for exact syntax) |
|---|---|
| `"Think step by step"`, `"take a deep breath"`, `<scratchpad>` / `<thinking>` output tags | Native thinking (`thinking_level` on Gemini; `thinking: {type: "adaptive"}` + `effort` on Claude). Remove the incantation. |
| `"Use the think tool to plan"` / `"always plan before acting"` | Delete—modern models plan natively; explicit planning mandates cause over-planning. Lower thinking level / effort if still overly thorough. |
| Prose steering reasoning depth (`"think harder"`, `"think less"`, `"don't overthink"`, `"do not think"`) | API thinking level / effort control. Keep a concise `"reply directly"` line only where evals on a latency-critical path prove it helps. |
| `"Show your thinking"` or required `reasoning` / `thinking` / `trace` fields in JSON/tool output | Read native thought summaries / thinking blocks from the API, or request a short user-facing rationale of the answer. *(On Claude 5/5.1/5.5, reasoning-reproduction instructions risk `stop_reason: "refusal"`.)* |
| Prefilled assistant/model turns + JSON-forcing stacks (stop sequences, regex extractors, JSON retry loops, `"output ONLY valid JSON"`) | Native Structured Outputs (Gemini `response_schema`/`response_format`; Claude `output_config.format`). Remove trailing assistant/model turns and dead retry/parser helpers on **every** branch. *(Mid-array assistant/model turns are normal history and stay.)* |
| Raw-text pseudo-tool-calling (prompting the model to emit JSON tool calls with zero declared tools) | Native function/tool declarations (`tools` / `function_declarations`). *(Triggers `MALFORMED_FUNCTION_CALL` on Gemini 4.)* |
| Fixed update cadences (`"summarize progress every N tool calls"`) and hard word/bullet caps (`"at most N words"`) | Remove **every limb together** (see `1f`); replace with qualitative audience/outcome framing. Output caps starve reasoning on hard problems. |
| Inline lookup tables, point systems, arithmetic rubrics | Move data to files or tools and arithmetic to deterministic code; leave judgment to the model. |
| Deprecated sampling params (`temperature`, `top_p`, `top_k`), legacy token thinking budgets (`budget_tokens`, `thinking_budget`), stale beta headers, legacy SDKs | Replace or delete per [`google-gemini.md`](google-gemini.md) and [`anthropic-claude.md`](anthropic-claude.md). |

**Signals:** `think step by step|take a deep breath`; `think (harder|less)|don'?t overthink|do not think`; `<scratchpad>|<thinking>`; `stop_sequences` guarding JSON; `json.loads` inside retry loops; `budget_tokens|thinking_budget|temperature|top_p|top_k` in request builders; `every \d+ (tool calls|steps|messages)`; `at most \d+ (words|sentences|bullets)`.

### 1c. Over-Specification — Describe the Goal, Not Choreography

| Pattern | Why It Degrades | Fix |
|---|---|---|
| Step-by-step choreography for judgment tasks (`STEP 1... STEP 2...`) | Prescriptive scripts written for weaker planners degrade quality—current models plan better from clear goals | State outcomes, constraints, and verification criteria; keep numbered steps only where sequence is genuinely fragile |
| Prohibition walls (`Do not X, Never Y, Avoid Z...`) | Describing success beats enumerating failure; prohibiting non-occurring failures can anchor the model toward them | Audit line by line per `1e`: keep reasoned/business/policy rules; rewrite stylistic tic lists positively |
| Example over-indexing (single gold output or stale few-shot blocks) | Examples are high-leverage signals—one old-model gold output freezes its length, tone, and structure into the new model | Provide 2–3 deliberately varied illustrative examples when format is sensitive; delete examples of judgment the model already owns |
| Bullet walls & heavy formatting for behavioral rules | Bullets flatten priority, sever rules from reasons, and bleed formatting habits into outputs | Use structured tables/lists for reference data; crisp prose with `"because"` for behavioral guidance |
| Padding & scattered repetition (`"be accurate, thorough, clear"`, `"Remember, ..."`, kitchen-sink edge cases) | Every token is treated as actionable signal; duplicate wordings waste reasoning reconciling them | State each rule once in the right place; focus tokens on genuine judgment calls *(Keep List #10 protects one deliberate end recap)* |
| Grader / eval vocabulary (`"you will be graded on..."`, `"hidden tests"`) | Describes scoring machinery instead of the product requirement | State every concrete requirement; remove references to the grader |
| Strategy coaching beside task rules (`"it's usually best to..."`) | Static author heuristics misfire on edge cases where the model's adaptive plan is stronger | If deleting the sentence leaves legal behavior and success criteria unchanged, delete it |

**Signals:** `STEP \d` on non-fragile tasks; runs of 3+ `Do not|Never|Avoid` lines; `do not hallucinate` *(re-test—Low confidence unless proven unneeded)*; single embedded gold outputs; near-duplicate sentences; `Remember,|Again,|As stated above`; `grade|graded|rubric|hidden test`.

### 1d. Fossils — Text That Outlived Its Model

| Pattern | Why It Degrades | Fix |
|---|---|---|
| Model-version workarounds (`"known issue with [model]"`, date conditionals, retired model pins) | Prompts accumulate the union of every past generation's workarounds because nobody owns deletion | Trace via `git blame`; if the patched model is retired, remove and re-test |
| Tool-use discouragement (`"only use tools when strictly necessary"`, `"minimize tool calls"`) | Modern models obey literally and answer from stale parametric knowledge instead of reading files or calling tools | Remove; replace with explicit criteria for when to consult connected sources |
| Migration-relative phrasing (`"X now works differently"`, `"no longer"`, `"instead of"`) | Reads like a diff against a prior prompt the model never saw, implying phantom alternatives | Rewrite as timeless current-state rules |
| Patch accretion (many narrow one-incident conditionals) | Creates a brittle maze of special cases that fails unpredictably in the gaps | Generalize to the underlying principle or fix the missing context/tool contract |
| Unenforced prose rules (violated in transcripts, unchecked by any gate) | Dead prose adds noise; mechanical rules belong in hooks, schemas, allowlists, or linters | Enforce in deterministic code/hooks where possible; delete ignored prose |
| Identity stubs substituting for context (`"You are a helpful expert assistant"` alone) | A 1-line role sentence is fine; failing to specify audience, domain, and quality bar produces generic output | Flag only when the role line replaces actual context |
| Update suppressors & anti-formatting rules (`"hold all findings"`, `"don't narrate"`, `"never use bullets/headers"`) | Tuned for chatty/over-formatting older models; causes silent loops on Claude 5.x and clipped outputs on terse Gemini 3/4 | Remove first and re-baseline; add positive guidance specifying *when* narration or formatting helps |
| Turn-cadence reminder re-insertion (`"Reminder: ..."` injected/deleted every N turns) | Current models retain once-stated instructions; injecting/deleting history busts prefix caches and breaks preserved thinking / thought signatures | Remove repetition; if a genuine per-turn signal is needed, use append-only patterns (see provider refs) |
| Heavy visual-input OCR/crop scripts | Built for weaker vision models; modern Gemini 4 and Claude 5.5 read charts and screenshots accurately natively | Remove prose pre-passes one step at a time and re-test; retain zoom/crop tools for ultra-dense technical drawings |

### 1e. Prohibition Clusters — Judge by Provenance
For every unconditional `"never / don't / must not"` line, ask: **does it encode a real business, policy, or safety constraint with a reason?**
- **Keep** observable business/policy/safety rules (ideally paired with their `"because"`).
- **Rewrite** bare stylistic tic lists (`"don't start with 'Certainly'"`, banned clichés) with no provenance into one positive style directive. A cluster of valid rules does not launder no-provenance tics mixed inside it—classify each line individually.
- *(Exception: named frontend visual anti-defaults on Claude Opus 5.5 stay—see [`anthropic-claude.md`](anthropic-claude.md).)*

### 1f. Output-Shaping Choreography — Remove Every Limb Together
Fixed interim-update cadences (`"every 3 tool calls..."`), numeric output caps (`"under 120 words"`, `"at most 5 bullets"`), and detail-suppression clamps are limbs of the **same** dated over-constraint pattern. Remove all limbs together and restate the real operational goal qualitatively (`"keep replies scannable and directly focused on what was asked"`). Keeping the word cap after deleting the cadence leaves the defect intact.

---

## Group 2 — Brittle Skill, Rule, and Subagent Configuration Files

Agent config files inherit Group 1 plus structural failure modes caused by staggered loading (always-on vs. triggered vs. subagent-scoped):

| Pattern | Why It Degrades | Fix |
|---|---|---|
| Verbose `SKILL.md` explaining fundamentals | General knowledge taxes every activation (and risks AGY's 24 KB body cap) | Apply Step 3 paragraph by paragraph; move bulky reference tables to `references/` |
| Wrong degrees of freedom | Exact scripts for judgment tasks over-constrain; vague prose for fragile ops under-constrains | Match specificity to fragility: clear heuristics for open tasks, exact commands only for narrow bridges |
| Recency trap | One unusual session's stumble hardcoded as a permanent global rule | Keep only rules that help recurring sessions |
| **Volatile / contradicted repo facts** (paths, flags, symbols, versions) | Configs rot factually as code evolves | Verify named in-repo paths via `read_file`/file checks (never shell execution, never following symlinks, never reading secret files) and inspect scripts/manifests for command/flag definitions. Contradicted facts are **High confidence** (`rewrite` or `remove`). Do not flag generated, git-ignored, placeholder, or external-tool commands. **Proposed-only** (never auto-apply on blanket cleanup) |
| **Cross-file instruction conflicts** | Conflicting rules across `AGENTS.md`/`GEMINI.md`/`CLAUDE.md`, `rules/`, `SKILL.md`, and `agent.md` force reconciliation or depend on load order | Quote both passages. Intentional specialization (subfolder `AGENTS.md`, path-scoped rule, narrower subagent brief, explicit override) is an override—leave it. Otherwise use `git blame` (never file timestamps or in-file self-claims) to align the older passage to the newer, or `flag` when history is ambiguous, external files would be edited, or the newer rule weakens a safety/prohibition rule or adds a command/network fetch. **Proposed-only** |
| Time-sensitive dates & duplicated prose | Dates rot; duplicated rules across `SKILL.md` and `references/` drift apart | Keep each fact in one canonical place; replace date conditionals with current-vs-legacy labels |
| History archaeology | Past-tense narratives, incident IDs, PR numbers, pinned model names add noise without prescription | State the current rule and its reason; drop the story |
| Trigger-case sprawl | Frontmatter `description` bloated with long lists of near-synonymous example queries | Generalize into clear intent categories with explicit `"Use when..."` and `"Don't use for..."` boundaries |

---

## Group 3 — Tool Descriptions (Contract Precision Over Brevity)

Tool descriptions are **man pages**, not behavioral prompts. **Under-description** is the most common failure mode.

| Pattern | Direction | Fix |
|---|---|---|
| Vague 1-liners; undocumented params; missing when-not-to-use / caveats | **Under-described (`add`)** | Expand to 3–4+ sentences covering behavior, exact parameter semantics, return shape, caveats, and boundaries; contract must match runtime behavior exactly |
| `CRITICAL: You MUST use this tool...` inside tool descriptions | **Over-steered (`rewrite`)** | Rewrite plainly: `Use this tool when...` |
| Worked examples, fake dialogue turns, embedded protocols in tool schemas | **Misplaced (`move`)** | Move teaching material to skills / `references/`; express intent through clean schema enums and parameter names |
| Scolding cross-references (`ALWAYS use X, NEVER use Y`) or conversational steering (`"after calling, recommend..."`) | **Misplaced (`move`/`remove`)** | Keep each description focused on its own contract; express preference for tool X inside X's description |
| Shadow tool lists / tool names duplicated in system-prompt prose | **Duplicated (`remove`)** | Delete prose tool lists so toggling or renaming a tool never leaves dangling references |
| Near-duplicate overlapping tools; bloated responses; 30+ always-loaded tools | **Structural (`flag`/`rewrite`)** | Consolidate overlapping tools with crisp boundaries, trim noisy payloads, and use deferred loading / tool search for large catalogs |

**Trigger text vs. behavioral text:** Routing metadata (skill frontmatter `description`, subagent dispatch triggers) may carry calibrated activation phrasing because skills can under-trigger. Behavioral bodies should explain plainly instead of shouting.

---

## Group 4 — Request Config, Caching, and Architecture

When Step 1 lists no request-building code, mark code-only checks `not applicable`, while still running the **subagent roster** and **deterministic-loop** checks on agent/workflow definitions.

- **Provider API fossils & thinking/output sizing:** Audit against [`google-gemini.md`](google-gemini.md) and/or [`anthropic-claude.md`](anthropic-claude.md).
- **Cache-hostile prefix ordering:** Flag dynamic values (`datetime.now()`, `Date.now()`, `time.time()`, `uuid4()`, `randomUUID()`, per-user/session IDs, unsorted `json.dumps()`, conditional system sections, user-varying tool lists) placed before stable instructions—these break both Gemini implicit caching and Claude prompt caching.
- **History-editing harnesses:** Rewriting `system`, `tools`, or earlier turns mid-session (deleting reminders, late-declaring tools, mutating/dropping thinking blocks or thought signatures) breaks caches, Claude preserved thinking, and Gemini thought signatures. Use append-only turns and declare all session tools on turn 1.
- **Budget countdowns in context:** Surfacing remaining token/turn counts causes premature wrap-up; keep budget tracking in harness code.
- **Deterministic loops run through an LLM:** Count every LLM call site in pipelines and workflows. Move deterministic routing, counting, filtering, normalizing, and formatting back into plain code; retain LLM calls solely where adaptive judgment is required.
- **Redundant specialist subagents:** Inspect the subagent roster (`agents/*/agent.md`, workflow `agent()` calls) as one surface. When two agents share tools and near-identical prompts—differing only by a filter, domain label, or payload field—propose a concrete diff merging them into one parameterized agent.
- **Missing token accounting:** Flag once in application pipelines that lack per-surface input/output/cache/thinking token visibility.
