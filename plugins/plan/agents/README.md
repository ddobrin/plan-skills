# Plan Swarm Agents (Antigravity CLI Version)

A swarm of role-based agents, deliberative panels, and adversarial validation gates that drive a feature, bug fix, or refactor through a disciplined **spec → plan → execute → audit → commit** lifecycle.

This directory is an **Antigravity-format (`agy`)** version of the planning swarm that lives alongside the plugin skills at [`plugins/plan/`](../README.md). 
Both copies are maintained: identical roles provided for both harnesses.

These agents are designed to be used together. A single orchestrator (`supervisor`) dispatches the role agents in sequence, stops for human approval at defined gates, and treats files in `plans/` — not chat messages — as the single source of truth, including each milestone's declared state in `plans/active_milestones/{moniker}/state.json`. Independent *validator* agents slot in at the boundary between each phase to attack the artifact (spec, plan, or diff) through three lens-partitioned skeptics before the next phase consumes it.

The swarm's structure is declared in [`graph.json`](../graph.json): the lifecycle diagram below is generated from it, and `lib/graph/graph.py validate-agents` checks every agent in this directory against it. See [Graph Engineering Invariants](#graph-engineering-invariants).

---

## The Two Families

| Family | Agents | Purpose |
|---|---|---|
| **Swarm roles** | `supervisor`, `product-owner` (or `visual-product-owner`), `architect` (or `visual-architect`), `engineer`, `auditor`, `visual-implementation-recap` | Perform the lifecycle — discover, spec, plan, build, verify, and recap the result. `supervisor` is the sole committer and the only writer of `state.json`. *(Note: `simplifier` is not a separate agent in this port; its tasks are performed inline via the `simplifier` skill or handled by the engineer.)* |
| **Adversarial validators** | `spec-validator`, `plan-validator`, `implementation-validator` | Attack each artifact at its phase boundary with an independent, lens-partitioned 3-skeptic panel (three different prompts and reading assignments); keep only findings confirmed by a 2-of-3 majority, and triage every single-vote finding. |
| **Deliberative panels** | `spec-deliberator`, `plan-deliberator` | Improve a drafted artifact via delegates holding deliberately disjoint context (stakeholder bundles for specs, codebase/intent/delivery territories for plans) who deliberate to consensus — the generative counterpart to the validators. Refuses to deliberate when the asymmetry test fails. |

---

## The Lifecycle

> The diagram below is generated from [`graph.json`](../graph.json). Edit that file and
> run `python3 lib/graph/graph.py sync` from the plugin root; do not hand-edit the block.

<!-- BEGIN GENERATED: lifecycle (python3 lib/graph/graph.py sync) -->
<!-- graph_version: plan-swarm@2.1 — edit graph.json, then run sync. -->

```text
 IDEA
  |
  v  Phase 0   research -- plans/research/*.md
  |
  v  Phase 1   product-owner -- spec.md · 00-ROADMAP.md
  |            +- (optional) spec-deliberator -- 3 delegates · disjoint bundles
  |            === GATE spec-validator [3-lens majority gate: internal-consistency · missing-requirement · malicious-compliance]
  |                 -> plans/active_milestones/{moniker}/adversarial-reviews/spec-validation.md
  |
  v  Phase 2   architect -- plan.md · parallel groups
  |            +- (optional) plan-deliberator -- intent · codebase · delivery
  |            === GATE plan-validator [3-lens majority gate: sequencing · ground-truth · blast-radius]
  |                 -> plans/active_milestones/{moniker}/adversarial-reviews/plan-validation.md
  |
  v  Phase 3  *** HUMAN REVIEW GATE *** -- user types "approve"
  |
  v  Phase 4   engineer × N -- ≤ 4 concurrent · disjoint files
  |               fan-out over execution group tasks, max 4 concurrent, files-disjoint
  |            +- (optional) simplifier -- zero behavioral change
  |
  v  Phase 4   auditor -- AUDIT_[Plan_Name].md
  |            === GATE implementation-validator [3-lens majority gate: claim-vs-reality · failure-paths · blast-radius]
  |                 -> plans/active_milestones/{moniker}/adversarial-reviews/implementation-validation.md
  |            +- (optional) visual-implementation-recap -- visual-recap.html
  |
  v  Phase 4  *** COMMIT GATE *** -- green audit + explicit "yes"
  |
  v  Phase 5  release · tag -- product-owner marks Shipped

 feedback edges (cycles):
   spec-validator -> product-owner   when: confirmed findings — fold in tightenings
   plan-validator -> architect   when: confirmed findings — apply fixes · first_domino
   auditor -> engineer   when: code failure — fix the failing task
   auditor -> architect   when: plan failure — step is impossible
   implementation-validator -> engineer   when: confirmed defects — fix at calibrated severity
   commit-gate -> engineer   when: more groups remain — next execution group
```

<!-- END GENERATED: lifecycle -->

`supervisor` (the PM) orchestrates every node above: it dispatches each role, holds both
human gates, and is the only node that commits. `simplifier` appears in the graph as a
skill; there is no separate `simplifier` agent.

---

## Directory Layout

Antigravity discovers agents as **directories**, each named after the agent and containing a single `agent.md` (whose body acts as the system prompt). A flat file (like `architect.md`) directly in the agents folder is ignored; the directory structure below is strictly required.

```
plugins/plan/agents/
├── README.md                           # This guide
├── supervisor/agent.md                 # Orchestrator, state.json owner & sole committer (paired with starter skill)
├── product-owner/agent.md              # Socratic spec writer
├── visual-product-owner/               # Self-contained visual spec generator
│   ├── agent.md
│   ├── assets/template.html
│   └── references/
│       ├── component-catalog.md
│       └── exemplar.md
├── architect/agent.md                  # Implementation planner
├── visual-architect/                   # Self-contained visual plan generator
│   ├── agent.md
│   ├── assets/template.html
│   └── references/
│       ├── component-catalog.md
│       └── exemplar.md
├── engineer/agent.md                   # TDD builder
├── auditor/agent.md                    # Quality control / Verifier
├── visual-implementation-recap/        # Self-contained visual recap generator
│   ├── agent.md
│   ├── assets/template.html
│   └── references/
│       ├── component-catalog.md
│       └── exemplar.md
├── spec-deliberator/agent.md           # Spec consensus panel (asymmetry-gated)
├── plan-deliberator/agent.md           # Plan consensus panel (asymmetry-gated)
├── spec-validator/agent.md             # 3-lens spec security/correctness gate
├── plan-validator/agent.md             # 3-lens plan feasibility gate (ground truth + first domino)
└── implementation-validator/agent.md   # 3-lens diff review / calibration gate
```

> [!NOTE]
> The three **visual** agents (`visual-product-owner`, `visual-architect`, and `visual-implementation-recap`) are completely self-contained. They bundle their respective HTML `template.html` and reference files (`component-catalog.md` and `exemplar.md`) inside their own directories. This eliminates any dependency on the `plugins/plan/skills/` paths when installed standalone, allowing them to resolve paths relatively within their own installation directories.

---

## The Milestone State Machine (`state.json`)

Every active milestone carries `plans/active_milestones/{moniker}/state.json`. It is the
run's declared record of **where it is**.

**The anti-pattern it removes.** Inferring the phase by listing a milestone directory and
checking which files (`context.md`, `spec.md`, `plan.md`) happen to exist re-derives state
nobody recorded. It cannot tell a node that passed from one that failed or was skipped: a
validator that ran and failed leaves `plan.md` on disk exactly as a passing one does.

**Writer contract.**
- `supervisor` is the **only writer**. Every other agent reads it; validators and
  deliberators report their tallies and the supervisor records them. The supervisor also
  owns single-vote triage: it writes each decision into the panel's review.
- It is created when the milestone is opened and updated at every phase transition, every
  gate decision, and every node completion. Phase 0 (research) runs before a milestone
  exists, so there is no file yet and no `"phase": "0"`.
- Any `status` may also be `unknown` when it cannot be established honestly, and `skipped`
  always carries a `reason`.
- A field that cannot be filled honestly is left absent — `"status": "unknown"` is
  legitimate; a fabricated `"passed"` is not.
- A skipped gate or node is recorded as `"status": "skipped"` with an explicit `"reason"`.

**Shape.**
```json
{
  "graph_version": "plan-swarm@2.1",
  "run_id": "ms_{moniker}_{4-hex}",
  "moniker": "{moniker}",
  "phase": "1 | 1.gate | 2 | 2.gate | 3 | 4 | 4.gate | 5",
  "updated": "ISO-8601 UTC timestamp",

  "gates": [
    { "id": "plan-approval", "state": "not-reached | pending | approved | rejected" },
    { "id": "commit", "state": "not-reached | pending | approved | rejected" }
  ],

  "nodes": {
    "research": { "status": "pending | running | done | failed", "artifact": "context.md" },
    "product-owner": { "status": "pending | running | done | failed", "artifact": "spec.md" },
    "spec-deliberator": { "status": "pending | running | done | skipped", "reason": "asymmetry test failed — context was mergeable" },
    "spec-validator": {
      "status": "pending | running | passed | findings | skipped | failed",
      "report": "adversarial-reviews/spec-validation.md",
      "lenses": ["internal-consistency", "missing-requirement", "malicious-compliance"],
      "confirmed": 0, "single_vote": 0, "cross_lens": 0, "single_vote_triaged": true
    },
    "architect": { "status": "pending | running | done | failed", "artifact": "plan.md" },
    "plan-deliberator": { "status": "pending | running | done | skipped", "reason": "asymmetry test failed — context was mergeable" },
    "plan-validator": {
      "status": "pending | running | passed | findings | skipped | failed",
      "report": "adversarial-reviews/plan-validation.md",
      "lenses": ["sequencing", "ground-truth", "blast-radius"],
      "confirmed": 0, "single_vote": 0, "cross_lens": 0,
      "first_domino": null, "single_vote_triaged": true
    }
  },

  "groups": [
    {
      "id": "1",
      "tasks": { "1.A": "done", "1.B": "done" },
      "audit": "not-reached | passed | failed",
      "audit_rounds": 1,
      "implementation_validation": {
        "status": "pending | running | passed | findings | skipped | failed",
        "report": "adversarial-reviews/implementation-validation.md",
        "lenses": ["claim-vs-reality", "failure-paths", "blast-radius"],
        "confirmed": 0, "single_vote": 0, "cross_lens": 0, "single_vote_triaged": true
      },
      "committed": "git_commit_sha"
    }
  ]
}
```

Field semantics and a worked snapshot: [`lib/graph/STATE.md`](../lib/graph/STATE.md).

---

## Graph Engineering Invariants

These are the invariants the agents in this directory are written to. `python3
lib/graph/graph.py validate-agents` (run from the plugin root) checks the
machine-checkable core of them: the thirteen agents and their self-containment, each
validator's declared lenses and per-lens prompt sections with no copy-the-prompt dispatch,
the auditor's commit prohibition, the supervisor as sole committer managing `state.json`,
and each deliberator's asymmetry test and refusal. The rest is prompt-level discipline.

### 1. Sole-committer invariant
- **`supervisor` is the sole committer in the swarm.** `auditor`, `engineer`, `architect`
  and every other role have no commit authority, and each says so.
- `git commit` runs **only** after (1) a green audit report (`AUDIT_[Plan_Name].md` is
  PASS) and a clean implementation validation, and (2) explicit user approval ("yes")
  obtained in a conversational turn. Only the supervisor has that turn.

### 2. Lens-partitioned panels (no correlated skeptics)
From `graph.json`: *"Every `panel` node declares `n` lenses and the same number of entries
in `panel.lenses`; identical prompts are a defect, not a configuration."* Dispatching one
prompt to three skeptics on one model produces correlated errors and false corroboration.
Each validator therefore partitions its attack surface across three lenses with distinct
reading assignments:

| Agent | Lens 1 | Lens 2 | Lens 3 |
|---|---|---|---|
| `spec-validator` (Phase 1 gate) | `internal-consistency` — reads the spec against itself, twice. Owns `ambiguity`, `contradiction`. | `missing-requirement` — reads the context report, roadmap and external constraints first. Owns `missing-requirement`. | `malicious-compliance` — reads the acceptance criteria alone, to game them. Owns `malicious-compliance`, `untestable`. |
| `plan-validator` (Phase 2 gate) | `sequencing` — reads the plan's steps in order before opening source. Owns `ordering`. | `ground-truth` — opens every source file the plan names; **must cite `file:line`**. Owns `false-assumption`. | `blast-radius` — reads callers, tests, CI and migration tooling. Owns `unverifiable`, `no-rollback`, `missing-migration`, `hidden-coupling`. |
| `implementation-validator` (Phase 4 gate) | `claim-vs-reality` — reads the change description, then the diff claim by claim. Owns `claim-mismatch`. | `failure-paths` — reads error branches, guards, timeouts and tests. Owns `failure-path`, `edge-case`. | `blast-radius` — reads the files the diff does *not* touch. Owns `concurrency`, `resource`, `regression`. |

- **Asymmetry test (every run):** name one finding only that lens could reach. If a lens
  has nothing of its own to read, merge it and run two.
- **Cross-lens corroboration:** the orchestrator records which lenses agreed; two lenses
  reaching one finding from different evidence ranks above same-lens repetition.
- **Single-vote triage:** a finding only one lens raised goes to **Single-Vote Findings
  (triage required)** and gets an explicit decision — never silently dropped.

### 3. Deliberator preconditions and bounded relay
- **Mandatory asymmetry precondition.** Before convening delegates: for `spec-deliberator`,
  name ≥1 concrete fact each delegate holds that the others do not; for `plan-deliberator`,
  name ≥1 question about the plan that only that territory can answer.
- **Mandatory refusal rule.** If the asymmetry test fails — the context fits in one prompt
  or can be merged — the deliberator **refuses**: it stops, convenes nobody, and the
  supervisor records the node as `skipped` (`reason: "asymmetry test failed — context was
  mergeable"`) and has the artifact revised centrally. Centralized revision beats
  deliberation whenever merging is possible.
- **Bounded verbatim relay.** Delegates cannot talk directly; the orchestrator relays the
  transcript **verbatim, never paraphrased**. Hard cap: **4 rounds**.
- **Earned acceptance.** Every `"accept"` carries an `acceptance_basis` — what was verified
  against the bundle or territory, or what argument changed the delegate's mind.

### 4. Self-containment
Each agent directory must work when copied out of the plugin and installed loose: no
`${CLAUDE_PLUGIN_ROOT}`, no dependency on `plugins/plan/skills/` or `plugins/plan/lib/`, and
the three visual agents bundle their own `assets/template.html` and `references/`.

---

## Agent Reference

### Swarm Roles

#### 1. `supervisor` (paired with `starter`) — The Project Manager
The Project Manager and Guardian of the Protocol. **Does no development directly**; it runs the state machine, dispatching the other agents in the correct order and enforcing the lifecycle phases.
- **Owns:** Protocol enforcement, artifact management, the milestone's `state.json`, the validator gates, human gating, and the git protocol (sole committer in the swarm).
- **Key Rules:** Never codes directly (delegates to `engineer`); passes *file paths*, not verbal summaries; **reads the phase from `state.json`**, never from which files exist; never skips a gate silently; **must stop for user approval** after planning and before execution; never commits broken or unapproved code.
- **Triggers:** "be the supervisor", "orchestrate this end to end", "run the swarm", "drive this from idea to commit", or resuming a milestone in `plans/active_milestones/`.

#### 2. `product-owner` — The Socratic Spec Writer
Translates raw, ambiguous human ideas into rigorous, testable specifications, and owns the master roadmap.
- **Produces:** `plans/active_milestones/{moniker}/spec.md` (utilizing Gherkin `Given/When/Then` acceptance criteria) and updates `plans/00-ROADMAP.md`.
- **The "Grill Loop":** Interrogates the user (≤3 Socratic questions at a time) about edge cases, limits, error states, and UX until ambiguity is resolved. No clear acceptance criteria → not a spec.
- **Constraints:** Writes no code and no architecture — defines *what* and *why*, never *how*; never guesses an unspecified edge case.

#### 3. `visual-product-owner` — The Visual Spec Writer
A **drop-in alternative to `product-owner`** for specs that benefit from a human-optimized visual review surface (such as UX-heavy or acceptance-criteria-dense work). Runs the identical Grill Loop and writes the same `spec.md`, then renders that spec as a self-contained, browsable HTML document.
- **Produces:** Same `spec.md` and `00-ROADMAP.md` update **plus** `plans/active_milestones/{moniker}/visual-spec.html`.
- **The Visual File:** A single, zero-build HTML page (opens via `file://`) with eight spec-native surfaces — overview, user-story cards, color-coded Given/When/Then acceptance criteria, user-flow diagrams, edge-cases/constraints, wireframes/prototype, open questions, and author comments.
- **Constraints:** Same as `product-owner` plus: must always emit `spec.md` (which remains the source of truth); self-contained single HTML file; the visual shows *what & why* only (no code or file maps).

#### 4. `architect` — The Chief Planner
Reads the spec, investigates the codebase, and produces a detailed, micro-stepped implementation plan. **Read-only on source code.**
- **Produces:** `plans/active_milestones/{moniker}/plan.md` (and optionally `data-model.md` / `api-contracts.md`).
- **Plan Structure:** Tasks grouped into **parallel execution groups** (tasks in a group must touch independent files); every task includes a test/"characterize behavior" step before any refactor — *"if there is no test, there is no refactoring."*
- **Constraints:** Never edits source files; never commits; verification steps must name exact terminal commands, not generic instructions like "ensure it works".

#### 5. `visual-architect` — The Visual Planner
A **drop-in alternative to `architect`** for plans that deserve a human-optimized review surface. Does the identical planning work, then renders the plan as a self-contained, browsable HTML document.
- **Produces:** Same `plan.md` **plus** `plans/active_milestones/{moniker}/visual-plan.html`.
- **The Visual File:** A single, zero-build HTML page (opens via `file://`) with nine surfaces — overview, architecture diagrams, file map, annotated code, OpenAPI-style API cards, schema map, wireframes/prototype, open questions, and author comments.
- **Constraints:** Same as `architect` plus: must always still emit `plan.md`; self-contained single file; comments are static author callouts, not a live system.

#### 6. `engineer` — The Expert Builder
Implements the plan exactly, one atomic step at a time, under strict Test-Driven Development (TDD).
- **Doctrine:** No untested changes; Red → Green → Refactor; characterization tests + seams for legacy code; incrementalism, deep modules, DRY, fail-fast, and Boy Scout rule.
- **Tracks Progress:** Checks off todos directly in `plan.md`; uses `git mv` to preserve file history.
- **Constraints:** Strict scope — no unrequested refactors or features; no plan → no code; never hands off a broken build; never commits.

#### 7. `auditor` — The Quality Gatekeeper
Skeptically verifies the engineer's work against the plan with evidence, and acts as the gate before any commit.
- **Verifies:** Evidence-based static checks (cites `file:lines`), dynamic build + test runs, and **anti-shortcut detection** (hunts for `TODO`/`FIXME`/placeholders, deferred-work comments, skipped or gutted tests, fake/hardcoded implementations).
- **Produces:** A formal report at `plans/audit/AUDIT_[Plan_Name].md` (written to a git-ignored directory).
- **Constraints:** Never fixes code (reports findings, hands fixes back to the engineer); no new capability without tests = automatic FAIL; **never runs `git commit`** (the Supervisor (`supervisor` / `starter`) is the sole committer, and commits only on a **passing audit AND explicit user approval**).

#### 8. `visual-implementation-recap` — The Visual Recap Generator
An **additive** renderer — **not** a drop-in replacement for any role, and never a substitute for the auditor. After the engineer implements `plan.md` and the auditor returns a green audit, it renders everything the milestone changed into a self-contained, browsable HTML document for the human commit gate.
- **Produces:** `plans/active_milestones/{moniker}/visual-recap.html` (purely additive).
- **The Visual File:** A single, zero-build HTML page (opens via `file://`) with nine recap surfaces — overview + metrics, tasks completed, a changed-files tree with diffstat, annotated diffs (the centerpiece), architecture, API & schema changes, before/after UI, the audit verdict with evidence, and author notes.
- **Grounded & Read-Only:** Every diff line, file, and stat is taken verbatim from the real `git diff` + `plan.md` + the audit report (`AUDIT_[Plan_Name].md`) — true by construction, never invented. Read-only on source; **never commits** (that stays the Supervisor's job after a passing audit and explicit user approval).

---

### Deliberative Panels

#### `spec-deliberator` — Spec Consensus Panel
Runs **after a spec is drafted, before `spec-validator`**, when the spec depends on knowledge siloed across stakeholders, docs, or repos.
- **Machinery:** Convene 3 delegates (product · engineering · ops/security by default), each seeded with a private context bundle passing the **asymmetry test** (name a fact only that delegate knows that could change the spec). If the test fails the agent **refuses to deliberate** and hands back to centralized revision. Sequential turns are relayed verbatim, same agents continued across rounds (`send_message` or full-transcript re-invocation), hard cap of 4 rounds. Acceptance must be earned — each accepting delegate states what it verified or what changed its mind.
- **Output:** Revised `spec.md` plus a deliberation record at `deliberations/spec-deliberation.md` (bundles, disclosures, edits with rationale, disputes, round log).

#### `plan-deliberator` — Plan Consensus Panel
Runs **after a plan is drafted, before `plan-validator`**, when the plan spans more territory — spec intent, multiple subsystems, the delivery pipeline — than one agent can deep-read at once.
- **Machinery:** Convene 3 delegates (intent · codebase · delivery by default), each deep-reading only its territory — after the same asymmetry test, with the same refusal when it fails. Every claim must cite its territory (`file:line`, spec clause, or CI command); sequential verbatim-relayed turns (`send_message` or full-transcript re-invocation), hard cap of 4 rounds.
- **Output:** Revised `plan.md` plus a deliberation record at `deliberations/plan-deliberation.md` — territories, cited disclosures, trade-offs decided, edits with rationale, disputes, round log.

---

### Adversarial Validators

All three share the same machinery: dispatch **3 lens-partitioned skeptic agents in parallel** (no shared scratchpad, one distinct prompt and reading assignment per lens), each framed to *break* the artifact with a **default-to-reject** posture, then keep only findings confirmed by a **2-of-3 majority**, record which lenses agreed, and send 1-vote findings to **Single-Vote Findings (triage required)** — never silently dropped. The lenses are listed under [Graph Engineering Invariants](#graph-engineering-invariants).

Every panel then writes a **human-readable Markdown report** to `plans/active_milestones/{moniker}/adversarial-reviews/{stage}-validation.md` — written on every run (even a clean pass), with re-runs preserved as `-r2`/`-r3` — so the verdict is browsable without opening an agent transcript.

#### `spec-validator` — Attack the Spec
Runs **after a spec is drafted, before a plan is written** — defects are cheapest to fix here.
- **Attack Surface:** Ambiguity, missing requirements (errors, empty/huge inputs, concurrency, auth, limits, units, time), contradictions, untestable acceptance criteria, and *malicious compliance* (the laziest implementation that passes every criterion yet is useless).
- **Output:** Confirmed findings each carry a `tightening` — a concrete reworded/added requirement to fold back into the spec.

#### `plan-validator` — Attack the Plan
Runs **after a plan is written, before execution**. Unlike spec skeptics, these **read the codebase** to check the plan's assumptions against reality.
- **Attack Surface:** Ordering/dependency bugs, false assumptions about existing code (a named function/field/signature that doesn't exist — *open the file and check*), unverifiable "verify" steps, missing rollback, missing migration/compat, hidden coupling.
- **Output:** Each finding cites `file:line` evidence and a `fix`; the panel names the **`first_domino`** — the earliest failure that invalidates later steps.

#### `implementation-validator` — Attack the Diff
Runs **after code is written, before merge**. Reasons about the code (it does *not* launch the app).
- **Two Modes:** *finding-hunt* (default — hunt the diff for defects) and *claim-refutation* (try to refute explicit acceptance claims).
- **Attack Surface:** Claim vs. reality, broken/swallowed failure paths, edge cases, concurrency races, resource/correctness, regressions.
- **Signature Output:** Severity calibration. The panel's most valuable product is *corrected severity* (e.g., three reviewers call a singleton race "Critical"; it's confirmed real but downgraded to "High" because impact is gated on concurrent requests). Always surface the calibration delta.

---

## How They Work Together

A typical end-to-end run:

1. **`supervisor`** receives the request and dispatches a codebase investigation → `plans/research/`. From the moment the milestone is opened it records every transition in `state.json`.
2. **`product-owner`** reads the context report, runs the Grill Loop, and writes `spec.md` + roadmap entry.
   - *(optional)* **`spec-deliberator`** convenes a delegate panel with disjoint context bundles to enrich the spec before it faces the gate.
3. **`spec-validator`** attacks the spec through three lenses (`internal-consistency` · `missing-requirement` · `malicious-compliance`); confirmed `tightening`s are folded back in by `product-owner`, and the single-vote tail is triaged.
4. **`architect`** investigates the code and writes `plan.md` with parallel groups.
   - *(optional)* **`plan-deliberator`** convenes a territory panel (intent · codebase · delivery) to reshape the plan and decide open trade-offs with cited evidence.
5. **`plan-validator`** attacks the plan against the real codebase through three lenses (`sequencing` · `ground-truth` · `blast-radius`); the `first_domino` and confirmed fixes are applied by `architect` (reorder steps, add prerequisites, correct assumptions).
6. **🛑 Human review gate** — the user reviews `spec.md` + `plan.md` and types "approve".
7. **`engineer`** implements each group under TDD; **`auditor`** verifies each group and writes an audit report. The engineer ⇄ auditor cycle is capped at 3 rounds per group.
8. **`implementation-validator`** attacks the diff before merge through three lenses (`claim-vs-reality` · `failure-paths` · `blast-radius`); confirmed defects (at calibrated severity) are fixed.
9. **🛑 Commit gate** — `visual-implementation-recap` renders `visual-recap.html` so the human can review every change at altitude; the **`supervisor`** commits only on a green audit **and** explicit user approval.
10. **`product-owner`** marks the milestone "Shipped" and activates the next.

---

## Installation in `agy`

Antigravity CLI discovered agents are installed either **as a plugin**, **globally**, or **workspace-locally**. Follow one of the methods below to make the plan swarm available on your system.

### Method 1: Install via `plugins/plan` (Recommended)
Because `plugins/plan` already bundles both `skills/` and `agents/` alongside `plugin.json`, you can install the entire plugin directly from the repository root:
```bash
agy plugin install ./plugins/plan
```

### Method 2: Loose Global Agents
Installing as loose global agents places the folders directly into the directory where `agy` discovers top-level "Available Agents". This is the best fit for selecting any role directly from `/agents` in any project.

From the repository root, run:
```bash
mkdir -p "$HOME/.gemini/config/agents"
for d in plugins/plan/agents/*/; do
  name=$(basename "$d")
  rm -rf "$HOME/.gemini/config/agents/$name"
  cp -R "plugins/plan/agents/$name" "$HOME/.gemini/config/agents/$name"
done
```

> [!IMPORTANT]
> Always copy the **entire directory** (`cp -R`), not just the `agent.md` file. The visual agents (`visual-architect`, `visual-product-owner`, and `visual-implementation-recap`) carry bundled directories (`assets/` and `references/`) alongside their `agent.md`. They resolve these assets relatively; if you only copy `agent.md`, the visual rendering steps will fail.

### Method 3: Project-Scoped (Workspace) Agents
To keep a project-scoped copy of the swarm instead of a global one, place the same tree under your workspace directory:
```bash
mkdir -p ".agents/agents"
for d in plugins/plan/agents/*/; do
  name=$(basename "$d")
  rm -rf ".agents/agents/$name"
  cp -R "plugins/plan/agents/$name" ".agents/agents/$name"
done
```

### Verifying the Agents
The graph tooling checks the agents against the declared topology and the invariants
above. From the repository root:
```bash
# The agents in this checkout
python3 plugins/plan/lib/graph/graph.py validate --agents-dir

# A loose global install (expects that directory to hold exactly the thirteen swarm
# agents; any other agent installed there is reported as unexpected)
python3 plugins/plan/lib/graph/graph.py validate-agents --agents-dir "$HOME/.gemini/config/agents"
```

---

## How the Antigravity Port Differs from Claude Code

To run cleanly under the Antigravity CLI harness, the original Claude Code skills underwent specific structural adaptations:

| Claude Code Plugin | Antigravity Port Adaptation |
|---|---|
| `model:` / `color:` / `tools:` frontmatter | `model:` and `color:` are dropped (model is chosen via `/model` or `invoke_subagent`); `tools:` is mapped to explicit Antigravity tool names (`view_file`, `write_to_file`, `replace_file_content`, `multi_replace_file_content`, `list_dir`, `find_by_name`, `grep_search`, `run_command`, `invoke_subagent`, `send_message`) alongside `mainAgent: true` and `subagent: true`. |
| `initialPrompt:` field | Folded into a leading `## On activation` body section in `agent.md`. |
| `<example>` / `<commentary>` in `description` | Stripped to reduce context noise. |
| `subagent_type: "general-purpose"` skeptic dispatch | Invokes subagent with `TypeName: "research"` for read-only skeptics/delegates (passing the diff in-prompt for `implementation-validator`, or registering a read-only skeptic via `define_subagent` if shell access is needed). |
| Named dispatch (supervisor → `architect`, etc.) | Invokes the same-named custom agent via `invoke_subagent(TypeName: "<role>")`, falling back to `define_subagent` if a custom agent is not registered (never un-overridden `TypeName: "self"`, which inherits `supervisor`'s activation prompt). |
| `SendMessage` across deliberation rounds | Continues the running delegate via `send_message` (`Recipient: "<conversationID>"`), or simulates a persistent channel by re-invoking the delegate each round with the **full verbatim transcript**. |
| `AskUserQuestion` tool | Prompts the user directly inline. |
| `${CLAUDE_PLUGIN_ROOT}/skills/<name>/assets/...` | Assets **bundled directly within each visual agent's subdirectory** (`assets/template.html` + `references/*.md`) and resolved relatively. |

---

## Usage

- **Discovery:** Run `agy`, open `/agents`, and confirm that the roles appear under **Available Agents**.
- **Execution:** Select the `supervisor` agent to drive an end-to-end milestone lifecycle, or select an individual agent (such as `plan-validator` or `auditor`) for a targeted, one-off task.
- **Interactive Slash Commands:** Encourage and utilize active slash commands to streamline your sessions:
  - Use `/plan` when a task requires deep step-by-step planning before any code is modified.
  - Use `/grill-me` to initiate an interactive alignment interview to resolve ambiguous requirements.
  - Use `/goal` for long-running or thorough executions (e.g., automated overnight builds).

---

## Open Risks & Considerations

- **Named Agent Dispatch:** Explicit custom-agent dispatch (e.g., `supervisor` calling `architect`) uses `invoke_subagent(TypeName: "<role>")` when the custom agents are registered; if unavailable, register the role via `define_subagent` rather than falling back to `TypeName: "self"` (which inherits the caller's system prompt).
- **Deliberators Across Rounds:** When continuing delegates via full-transcript re-invocation rather than `send_message`, delegates re-read their assigned scope each round. Keep territories narrow and respect the hard 4-round cap.
- **Asset Parity:** The bundled `assets/` and `references/` in `plugins/plan/agents/visual-*/` are byte-for-byte copies of those in `plugins/plan/skills/visual-*/`. If the skill templates are updated, keep the agent copies synchronized to prevent drift.
