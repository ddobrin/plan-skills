---
name: teamwork-trajectory
description: Compiles an interactive dark-mode HTML trajectory dashboard (.agents/trajectory.html) for multi-agent /teamwork and invoke_subagent runs from AGY live telemetry (with legacy .agents/ fallback). Use when visualizing subagent trees, turn/round timing, and parallelism speedup. Don't use for native /swarm board runs (use swarm-trajectory), /boost runs (use boost-trajectory), or run_workflow scripts (use workflow-trajectory).
tools:
  - run_command
  - read_file
  - write_file
---

# Teamwork Trajectory Skill

Compiles a self-contained, interactive HTML trajectory and timing dashboard for multi-agent AGY runs.

## Triggers
Activate this skill when the user asks to:
- "generate trajectory", "visualize teamwork", "trace agents", "update trajectory dashboard"
- "agent timing", "wall clock trajectory", "subagent timeline"

## How It Works
`generator.py` reads **AGY live telemetry** first (falling back to legacy `.agents/<role>/BRIEFING.md` and `handoff.md` directories if no AGY multi-agent run matches):
1. Queries `~/.gemini/antigravity-cli/conversation_summaries.db` (or `$AGY_DATA_DIR`) for the current workspace and auto-selects the newest non-`/boost` multi-agent subagent run (falling back to `/boost` runs if no other multi-agent run exists). Passing any subagent ID or unique prefix to `-c` resolves upward to its root conversation.
2. Walks the full parent → child → grandchild `invoke_subagent` tree and parses each conversation's `brain/<id>/.system_generated/logs/transcript_full.jsonl` (falling back to `transcript.jsonl`).
3. Segments each agent's transcript into active execution turns (excluding human pauses and system notices) to compute:
   - **Wall-clock start / end** (local clock + UTC ISO timestamps)
   - **Active wall-clock time** (merged active intervals) vs. **Cumulative subagent time**
   - **Parallelism speedup**, sibling concurrency, and **worker/leaf peak concurrency**
   - **Resolved models** per agent (from planner responses, explicit model args, user settings changes, or parent inheritance)
   - **Gantt / Waterfall views** toggling between **Compressed Pauses** and **True Wall-Clock**
   - **Agent status, step/tool/token counts, summaries, and created/modified file links**
4. Writes the self-contained HTML dashboard to `.agents/trajectory.html` (auto-creating `.agents/` if absent), with synchronized phase + search filtering across the Gantt waterfall and timeline cards, separate parallel wave containers, and clickable transcript links (`transcript_full.jsonl` or `transcript.jsonl`).

## Usage
Run `generator.py` from the target project workspace via `run_command`:

```bash
# Auto-select latest multi-agent AGY run in the current workspace
python3 ~/.gemini/config/plugins/viewers/skills/teamwork-trajectory/generator.py

# List matching AGY runs for the current workspace
python3 ~/.gemini/config/plugins/viewers/skills/teamwork-trajectory/generator.py --list

# Render a specific conversation ID (full UUID or unique prefix) to a custom path
python3 ~/.gemini/config/plugins/viewers/skills/teamwork-trajectory/generator.py -c <conv-id> -o .agents/trajectory.html
```

If invoked inside the `plan-skills` repository itself, you can also run `python3 plugins/viewers/skills/teamwork-trajectory/generator.py`.
