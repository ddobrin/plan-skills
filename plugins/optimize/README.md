# `optimize` Plugin Skills

Prompt, skill, and custom subagent auditing and model-upgrade optimization skills for **Google Antigravity CLI (AGY CLI)**.

## Credits & Attribution

- **Original concept & framing:** Lance Martin — [`x.com/RLanceMartin/status/2095170001175199771`](https://x.com/RLanceMartin/status/2095170001175199771)
- **Open-source foundation adapted for multi-model AGY:** Anthropic [`skills/claude-api/shared/prompt-audit.md`](https://github.com/anthropics/skills/blob/main/skills/claude-api/shared/prompt-audit.md)

---

## Design Decision: One Unified Skill + Lazy-Loaded Model Profiles

Antigravity (`agy`) natively supports both **Google Gemini** and **Anthropic Claude** models across sessions. Rather than shipping separate per-model skills (`prompt-audit-gemini`, `prompt-audit-claude`), `optimize` ships **one unified `prompt-audit` skill** backed by modular, on-demand reference files under `references/`:

| Concern | Unified `prompt-audit` + `references/` | Separate Per-Model Skills |
|---|---|---|
| **Core methodology** | Single source of truth (Steps 0–7, provenance, deletion rule, Group 2 repo/conflict checks, Group 3 tool contracts, Keep List, diff & verify rules) | ~80% duplicated across skills; drifts quickly |
| **Cross-model AGY surfaces** | Natively audits unpinned `SKILL.md`, `agent.md`, `AGENTS.md`, and `rules/` in **`cross-model`** mode so changes work cleanly on *both* Gemini and Claude | Each skill only sees one vendor and can introduce changes that break the other family |
| **Mixed repositories** | Audits each surface against its resolved target (`cross-model`, `gemini`, `claude`, or per-file `mixed`) in one pass | Requires running and reconciling multiple separate audits |
| **Discovery & token cost** | One `/prompt-audit` entry in AGY's skill catalog; only the needed `references/*.md` file(s) load after Step 0 resolves the target | Clutters discovery with competing skills and fragments triggering |
| **Extensibility** | Supporting a new model generation or provider adds or updates one file under `references/` | Requires cloning and maintaining another full skill |

---

## Included Skills

### `prompt-audit` — Multi-Model Prompt, Skill, and Subagent Auditor
Non-interactively audits skills (`SKILL.md`), custom subagents (`agents/*/agent.md`), instruction files (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `rules/*.md`), workflow scripts, tool descriptions, and Gemini/Claude SDK request code to find and remove dated prompting patterns, stale repo facts, instruction conflicts, and model-upgrade fossils.

- **Always produces two deliverables:**
  1. **Confidence-ranked Audit Report** (stated assumptions, prompt surface inventory, executive summary, High → Medium → Low findings with `file:line`, quoted evidence, pattern ID, target-grounded rationale, and concrete action).
  2. **Selective Proposed Diff** (one finding per hunk, High/Medium actionable items only; never applies edits unless the user explicitly asks).
- **Four automatic target modes (Step 0):**
  - `cross-model` *(default for unpinned AGY skills, rules, and custom subagents)* — flags universal anti-patterns plus hazards that degrade either Gemini 4 / 3.8 Flash or Claude 5.5.
  - `gemini` — loads [`references/google-gemini.md`](./skills/prompt-audit/references/google-gemini.md) (Gemini 4 Carbon/Neon/Hydrogen/Argon & Gemini 3.x API fossils, `thinking_level`, sampling params, explicit vs. implicit caching, `max_output_tokens`, thought signatures, behavioral shifts).
  - `claude` — loads [`references/anthropic-claude.md`](./skills/prompt-audit/references/anthropic-claude.md) (Claude 4.6–5.5 API `400`s, adaptive thinking + `effort`, preserved thinking, prefill/forced-tool removal, `reasoning_extraction` refusal risks, caching silent invalidators, behavioral shifts).
  - `mixed` — audits each file against its own pinned model or SDK provider while loading all needed references.
- **Keep List discipline:** Protects domain context, fragile-operation scripts, tool contract detail, demonstrated prohibitions, calibrated trigger descriptions, and working redundancy—an audit on a clean surface proposes an empty diff.
- **Optional deterministic pre-scanner (`scripts/surface_scan.py`):** Stdlib-only Python helper that builds the prompt surface inventory (strictly skipping secrets and symlinks), auto-resolves the target mode, and surfaces greppable anti-pattern candidates with `file:line` coordinates.
- **Triggers:** `"/prompt-audit"`, `"audit prompts"`, `"remove dated prompting patterns"`, `"upgrade skills for Gemini 4 / Claude 5.5"`, `"review custom subagents"`, `"check for stale instructions or prompt cruft"`.

---

## Directory Layout

```text
plugins/optimize/
├── plugin.json                                     # Antigravity plugin manifest
├── README.md                                       # This guide
└── skills/
    └── prompt-audit/
        ├── SKILL.md                                # Lean 8-step audit engine, Keep List & contracts (<24 KB)
        ├── references/
        │   ├── universal-patterns.md               # Complete Group 1–4 universal anti-pattern catalog
        │   ├── google-gemini.md                    # Gemini 3.x / 4 API & prompting audit profile
        │   ├── anthropic-claude.md                 # Claude 4.6–5.5 API, caching & prompting profile
        │   └── agy-surfaces.md                     # AGY surfaces, 24 KB load cap & cross-model portability
        ├── scripts/
        │   └── surface_scan.py                     # Optional stdlib-only inventory & signal scanner
        └── tests/
            └── test_surface_scan.py                # Unit test suite for surface_scan.py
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

### 2. Install as a Loose Skill (Optional)
`prompt-audit` is self-contained inside its folder. Always copy the **entire directory** (`cp -R`) so `references/` and `scripts/` remain aligned next to `SKILL.md`:

```bash
# Global loose install
mkdir -p "$HOME/.gemini/config/skills"
rm -rf "$HOME/.gemini/config/skills/prompt-audit"
cp -R plugins/optimize/skills/prompt-audit "$HOME/.gemini/config/skills/prompt-audit"

# Or project-scoped loose install
mkdir -p ".agents/skills"
rm -rf ".agents/skills/prompt-audit"
cp -R plugins/optimize/skills/prompt-audit ".agents/skills/prompt-audit"
```

---

## Usage

### Interactive / Autonomous in AGY
Invoke `/prompt-audit` directly or in natural language:

- **Cross-model audit of AGY skills & subagents:**
  `Run /prompt-audit on plugins/plan to find dated prompting patterns, stale paths, and instruction conflicts.`
- **Targeting a Gemini 4 upgrade:**
  `Run /prompt-audit targeting gemini-4-carbon across src/llm/ and agents/.`
- **Targeting a Claude 5.5 upgrade:**
  `Run /prompt-audit targeting claude-opus-5-5 on our prompts and tool schemas.`
- **Apply safe fixes directly:**
  `Run /prompt-audit on .agents/ and apply the high-confidence cleanup fixes.` *(Low-confidence `flag` items and Group 2 contradicted-fact/conflict edits remain proposed-only for confirmation.)*

### Optional Pre-Scanner CLI
Run the deterministic pre-scanner directly from any repository root:

```bash
# Auto-detect surfaces, target model family, and greppable candidate hits (Markdown)
python3 ~/.gemini/config/plugins/optimize/skills/prompt-audit/scripts/surface_scan.py .

# Scope to a specific plugin or directory with JSON output
python3 plugins/optimize/skills/prompt-audit/scripts/surface_scan.py plugins/plan --format json

# Filter signals for a single model family
python3 plugins/optimize/skills/prompt-audit/scripts/surface_scan.py src/ --target gemini
```

---

## Tests

Run the `prompt-audit` pre-scanner test suite from the repository root:

```bash
python3 -B -m unittest discover -s plugins/optimize/skills/prompt-audit/tests -v
```
