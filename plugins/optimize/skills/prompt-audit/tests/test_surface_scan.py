"""Unit tests for prompt-audit's deterministic surface_scan helper."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import surface_scan  # noqa: E402


class SurfaceScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_skips_sensitive_files_and_symlinks(self) -> None:
        self._write("project/.env", "GEMINI_API_KEY=secret123\n")
        self._write("project/.mcp.json", '{"servers": {"x": {"env": {"TOKEN": "abc"}}}}\n')
        self._write("project/.claude/settings.local.json", '{"apiKey": "nope"}\n')
        self._write("project/config/auth_token.json", '{"token": "secret"}\n')
        self._write("project/config/token.txt", "ghp_secret\n")
        self._write("project/.github_token", "ghp_secret\n")
        self._write("project/secrets.py", 'API_KEY = "secret"\n')
        self._write(
            "project/skills/demo/SKILL.md",
            "---\nname: demo\ndescription: Clean skill.\n---\n# Demo\nPlain instructions.\n",
        )

        outside = self.root / "outside.md"
        outside.write_text("CRITICAL: YOU MUST NEVER DO THIS!!\n", encoding="utf-8")
        link_path = self.root / "project/skills/demo/symlink.md"
        os.symlink(outside, link_path)

        report = surface_scan.run_scan([str(self.root / "project")])

        surface_paths = [s.path for s in report.surfaces]
        self.assertEqual(surface_paths, ["skills/demo/SKILL.md"])
        self.assertGreaterEqual(len(report.skipped_sensitive), 7)
        self.assertEqual(len(report.skipped_symlinks), 1)
        self.assertEqual(report.signals, [])

    def test_relative_agent_settings_and_symlinked_ancestor_blocked(self) -> None:
        claude_dir = self.root / "proj1" / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "settings.json").write_text(
            '{"env": {"ANTHROPIC_API_KEY": "sk-secret"}, "model": "claude-3-5-sonnet-20241022"}\n',
            encoding="utf-8",
        )
        script = SCRIPTS_DIR / "surface_scan.py"
        proc = subprocess.run(
            [sys.executable, str(script), "settings.json", "--format", "json"],
            cwd=str(claude_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["surfaces"], [])
        self.assertEqual(len(parsed["skipped_sensitive"]), 1)

        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / "leaked.md").write_text("CRITICAL: YOU MUST NEVER LEAK!!\n", encoding="utf-8")
        proj2 = self.root / "proj2"
        proj2.mkdir()
        os.symlink(outside, proj2 / "linked_dir")

        report = surface_scan.run_scan([str(proj2 / "linked_dir" / "leaked.md")])
        self.assertEqual(report.surfaces, [])
        self.assertEqual(len(report.skipped_symlinks), 1)

        # Broken symlink passed directly must also be recorded, not raise FileNotFoundError.
        os.symlink(self.root / "does_not_exist", proj2 / "broken_link")
        broken_report = surface_scan.run_scan([str(proj2 / "broken_link" / "x.md")])
        self.assertEqual(broken_report.surfaces, [])
        self.assertEqual(len(broken_report.skipped_symlinks), 1)

    def test_legitimate_llm_token_files_are_scanned(self) -> None:
        self._write(
            "app/count_tokens.py",
            'import anthropic\nclient = anthropic.Anthropic()\n'
            'client.messages.count_tokens(model="claude-3-5-sonnet-20241022", tool_choice={"type": "any"})\n',
        )
        self._write(
            "app/token_accounting.py",
            'import google.generativeai as genai\ncfg = {"thinking_budget": 1024, "temperature": 0.2}\n',
        )
        self._write(
            "agents/token-auditor.md",
            "---\nname: token-auditor\ndescription: Audits token budgets.\n---\nCRITICAL: YOU MUST NEVER FAIL!!\n",
        )
        self._write(
            "rules/token-limits.md",
            "# Token Limits\nCRITICAL: YOU MUST ALWAYS CAP OUTPUT!!\n",
        )

        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(len(report.surfaces), 4)
        self.assertEqual(report.skipped_sensitive, [])

    def test_ancestor_directory_does_not_pollute_classification_or_target(self) -> None:
        proj = self.root / "rules" / "my-gemini-app"
        self._write(
            "rules/my-gemini-app/app/client.py",
            'from google import genai\nMODEL = "gemini-4-hydrogen"\n',
        )
        self._write(
            "rules/my-gemini-app/docs/architecture.md",
            "# Architecture\n" + ("Plain architecture note.\n" * 160),
        )

        report = surface_scan.run_scan([str(proj)])
        self.assertEqual(report.resolved_target, "gemini")
        self.assertEqual([s.path for s in report.surfaces], ["app/client.py"])
        self.assertEqual(report.signals, [])

        # Scanning a structural `rules` directory directly still classifies its markdown files.
        self._write("repo/rules/style.md", "# Style\nKeep code readable.\n")
        rules_report = surface_scan.run_scan([str(self.root / "repo" / "rules")])
        self.assertEqual(len(rules_report.surfaces), 1)
        self.assertEqual(rules_report.surfaces[0].category, "instruction")

    def test_overlapping_path_roots_are_deduplicated(self) -> None:
        skill = self._write(
            "proj/skills/demo/SKILL.md",
            "---\nname: demo\ndescription: Demo.\n---\nCRITICAL: YOU MUST CHECK!!\n",
        )
        report = surface_scan.run_scan([str(self.root / "proj"), str(skill)])
        self.assertEqual(len(report.surfaces), 1)
        self.assertEqual(len(report.signals), 1)

    def test_cross_model_default_for_unpinned_agy_skill(self) -> None:
        self._write(
            "skills/reviewer/SKILL.md",
            """---
name: reviewer
description: CRITICAL: Always activate when reviewing PRs.
---
# Reviewer

CRITICAL: You MUST check every file!!
Think step by step inside <scratchpad> tags.
Do not be lazy. Hold all findings for the final response.
Only use tools when strictly necessary.
Summarize progress every 3 tool calls and keep replies under 120 words.
""",
        )

        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "cross-model")
        self.assertIn("references/google-gemini.md", report.recommended_references)
        self.assertIn("references/anthropic-claude.md", report.recommended_references)
        self.assertIn("references/agy-surfaces.md", report.recommended_references)

        signal_names = {h.signal for h in report.signals}
        self.assertIn("1a-pressure-shouting", signal_names)
        self.assertIn("1a-pressure-booster", signal_names)
        self.assertIn("1b-cot-scaffold", signal_names)
        self.assertIn("1b-output-clamp", signal_names)
        self.assertIn("1d-update-suppressor", signal_names)
        self.assertIn("1d-tool-discouragement", signal_names)
        # Ensure frontmatter description line (line 3) was NOT flagged as shouting (trigger-vs-behavior split).
        self.assertFalse(any(h.line == 3 for h in report.signals))

    def test_gemini_code_fossils_and_target_resolution(self) -> None:
        self._write(
            "app/client.py",
            """import datetime
import json
import google.generativeai as genai

MODEL = "gemini-2.5-pro"

def call(data):
    now = datetime.now()
    payload = json.dumps(data)
    cfg = {
        "thinking_budget": 4096,
        "thinking_level": "minimal",
        "temperature": 0.2,
        "candidate_count": 2,
        "cached_content": "cachedContents/abc",
    }
    return now, payload, cfg
""",
        )

        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "gemini")
        self.assertEqual(
            report.recommended_references,
            ["references/universal-patterns.md", "references/google-gemini.md"],
        )

        signals = {h.signal for h in report.signals}
        self.assertIn("gemini-legacy-sdk", signals)
        self.assertIn("1d-retired-model-id", signals)
        self.assertIn("gemini-thinking-budget", signals)
        self.assertIn("gemini-minimal-thinking", signals)
        self.assertIn("api-sampling-params", signals)
        self.assertIn("gemini-candidate-count", signals)
        self.assertIn("gemini-explicit-cache", signals)
        self.assertIn("4-cache-invalidator", signals)
        self.assertIn("4-unsorted-json-dumps", signals)

    def test_claude_code_fossils_multiline_and_model_registry(self) -> None:
        self._write(
            "app/claude_runner.py",
            """import anthropic

client = anthropic.Anthropic()

RETIRED = [
    "claude-sonnet-4-20250514",
    "claude-opus-4-1-20250805",
    "claude-sonnet-4-5",
    "claude-opus-4-5-20251101",
    "claude-haiku-4-5-20251001",
    "claude-haiku-4-5@20251001",
]
ACTIVE = ["claude-fable-5-2", "claude-opus-4-6", "claude-opus-5-5"]

def run():
    return client.messages.create(
        model="claude-3-5-sonnet-20241022",
        temperature=0.0,
        thinking={
            "type": "disabled",
        },
        tool_choice={
            "type": "any",
        },
        stop_sequences=["```"],
        messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "{"}],
    )
""",
        )

        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "claude")
        self.assertEqual(
            report.recommended_references,
            ["references/universal-patterns.md", "references/anthropic-claude.md"],
        )

        surf = report.surfaces[0]
        for mid in (
            "claude-3-5-sonnet-20241022",
            "claude-sonnet-4-20250514",
            "claude-opus-4-1-20250805",
            "claude-sonnet-4-5",
            "claude-opus-4-5-20251101",
            "claude-haiku-4-5-20251001",
            "claude-haiku-4-5@20251001",
        ):
            self.assertIn(mid, surf.retired_models)
        for mid in ("claude-fable-5-2", "claude-opus-4-6", "claude-opus-5-5"):
            self.assertIn(mid, surf.active_models)
            self.assertNotIn(mid, surf.retired_models)

        signals = {h.signal for h in report.signals}
        self.assertIn("1d-retired-model-id", signals)
        self.assertIn("claude-thinking-disabled", signals)
        self.assertIn("claude-forced-tool-choice", signals)
        self.assertIn("api-sampling-params", signals)
        self.assertIn("api-stop-sequences", signals)
        self.assertIn("1b-prefill-turn", signals)

    def test_prefill_distinguishes_mid_array_history_from_trailing_prefills(self) -> None:
        self._write(
            "valid_history.py",
            """from google import genai
import anthropic

contents = [
    {"role": "user", "parts": [{"text": "Hi"}]},
    {"role": "model", "parts": [{"text": "Hello, how can I help?"}]},
    {"role": "user", "parts": [{"text": "Explain caching."}]},
]
messages = [
    {"role": "user", "content": "Hi"},
    {"role": "assistant", "content": [{"type": "text", "text": "Sure!"}]},
    {"role": "user", "content": "Next question"},
]
messages.append({"role": "assistant", "content": "recorded reply"})
""",
        )
        self._write(
            "real_prefills.py",
            """import anthropic

m1 = [{"role": "user", "content": "Translate"}, {"role": "assistant", "content": "Translation:"}]
m2 = [
    {"role": "user", "content": "Return JSON"},
    {
        "role": "assistant",
        "content": "{",
    },
]
m3 = [
    {"parts": [{"text": "Hi"}], "role": "user"},
    {"parts": [{"text": "{"}], "role": "model"},
]
""",
        )

        report = surface_scan.run_scan([str(self.root)])
        valid_prefills = [h for h in report.signals if h.file.endswith("valid_history.py") and h.signal == "1b-prefill-turn"]
        real_prefills = [h for h in report.signals if h.file.endswith("real_prefills.py") and h.signal == "1b-prefill-turn"]
        self.assertEqual(valid_prefills, [])
        self.assertEqual(len(real_prefills), 3)

    def test_unsorted_json_dumps_multiline_string_paren_and_false(self) -> None:
        self._write(
            "json_cases.py",
            """import json
from google import genai
MODEL = "gemini-4-hydrogen"
a = json.dumps(
    {"x": 1},
    indent=2,
    sort_keys=True,
)
b = json.dumps({"label": "item)"}, sort_keys=True)
c = json.dumps({"x": 1}, sort_keys=False)
d = json.dumps({"sort_keys": True})
""",
        )
        report = surface_scan.run_scan([str(self.root)])
        dump_lines = [h.line for h in report.signals if h.signal == "4-unsorted-json-dumps"]
        self.assertEqual(dump_lines, [10, 11])

    def test_markdown_fences_and_embedded_code_signals(self) -> None:
        self._write(
            "skills/api-helper/SKILL.md",
            "---\nname: api-helper\ndescription: Helper.\n---\n"
            "# API Helper\n\n"
            "```python\n"
            "import google.generativeai as genai\n"
            'cfg = {"thinking_budget": 2048, "temperature": 0.2}\n'
            "```\n",
        )
        self._write(
            "skills/inline-ticks/SKILL.md",
            "---\nname: inline-ticks\ndescription: Inline backticks.\n---\n"
            "# Inline\n\n"
            "```json``` formatting is preferred.\n\n"
            "CRITICAL: YOU MUST NEVER SKIP THIS!!\n",
        )
        self._write(
            "skills/tilde-fence/SKILL.md",
            "---\nname: tilde-fence\ndescription: Tilde fence.\n---\n"
            "# Tilde\n\n"
            "~~~text\n"
            "CRITICAL: YOU MUST NEVER DO THIS!!\n"
            "~~~\n",
        )

        report = surface_scan.run_scan([str(self.root)])
        api_sigs = {h.signal for h in report.signals if "api-helper" in h.file}
        self.assertIn("gemini-legacy-sdk", api_sigs)
        self.assertIn("gemini-thinking-budget", api_sigs)
        self.assertIn("api-sampling-params", api_sigs)

        inline_sigs = {h.signal for h in report.signals if "inline-ticks" in h.file}
        self.assertIn("1a-pressure-shouting", inline_sigs)

        tilde_sigs = [h.signal for h in report.signals if "tilde-fence" in h.file]
        self.assertEqual(tilde_sigs, [])

    def test_generic_http_cache_control_and_output_config_do_not_hijack_target(self) -> None:
        self._write(
            "gemini_client.py",
            'from google import genai\nMODEL = "gemini-4-hydrogen"\n',
        )
        self._write(
            "http_views.py",
            'def health(resp):\n'
            '    resp.headers["cache_control"] = "no-store"\n'
            '    output_config = {"format": "csv"}\n'
            '    return resp, output_config\n',
        )
        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "gemini")
        self.assertEqual([s.path for s in report.surfaces], ["gemini_client.py"])

        # Real Anthropic ephemeral cache_control / effort output_config ARE still detected.
        self._write(
            "claude_payload.py",
            'REQ = {"cache_control": {"type": "ephemeral"}, "output_config": {"effort": "high"}}\n',
        )
        report2 = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report2.resolved_target, "mixed")
        claude_surf = next(s for s in report2.surfaces if s.path == "claude_payload.py")
        self.assertTrue(claude_surf.claude_markers)

    def test_frontmatter_inline_lists_bom_and_crlf_24kb_cap(self) -> None:
        self._write(
            "skills/inline-tools/SKILL.md",
            "---\nname: inline-tools\ndescription: Inline list.\ntools: [read_file, write_file]\n---\n# Body\nOk.\n",
        )
        self._write(
            "skills/bom-skill/SKILL.md",
            "\ufeff---\nname: bom-skill\ndescription: CRITICAL: Always trigger.\nmodel: gemini-2.5-pro\n---\n# Body\nPlain text.\n",
        )
        crlf_path = self.root / "skills" / "crlf-skill" / "SKILL.md"
        crlf_path.parent.mkdir(parents=True, exist_ok=True)
        body_crlf = "\r\n".join(["Plain context line for domain audit behaviors!"] * 510) + "\r\n"
        crlf_path.write_bytes(
            (f"---\r\nname: crlf-skill\r\ndescription: CRLF cap test.\r\n---\r\n{body_crlf}").encode("utf-8")
        )

        report = surface_scan.run_scan([str(self.root)])
        inline_surf = next(s for s in report.surfaces if "inline-tools" in s.path)
        self.assertEqual(inline_surf.tools_declared, ["read_file", "write_file"])

        bom_surf = next(s for s in report.surfaces if "bom-skill" in s.path)
        self.assertEqual(bom_surf.pinned_model, "gemini-2.5-pro")
        bom_shouting = [h for h in report.signals if "bom-skill" in h.file and h.signal == "1a-pressure-shouting"]
        self.assertEqual(bom_shouting, [])

        crlf_cap = [h for h in report.signals if "crlf-skill" in h.file and h.signal == "2-skill-exceeds-24kb-cap"]
        self.assertEqual(len(crlf_cap), 1)
        self.assertIn("24478 bytes", crlf_cap[0].snippet)

    def test_mixed_repo_and_clean_modern_files(self) -> None:
        self._write(
            "agents/helper/agent.md",
            """---
name: helper
description: Audits SQL migrations for backwards compatibility.
model: gemini-4-hydrogen
tools:
  - read_file
---
# SQL Migration Helper

Inspect the migration diff and verify that new columns are nullable or carry a default.
Explain any rollback risks clearly.
""",
        )
        self._write(
            "app/claude_service.py",
            """import json
import anthropic

MODEL = "claude-opus-5-5"

def serialize(obj):
    return json.dumps(obj, sort_keys=True)
""",
        )

        report = surface_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "mixed")
        self.assertEqual(report.signals, [])
        self.assertEqual(len(report.surfaces), 2)
        agent_surface = next(s for s in report.surfaces if s.category == "subagent")
        self.assertEqual(agent_surface.pinned_model, "gemini-4-hydrogen")
        self.assertEqual(agent_surface.tools_declared, ["read_file"])

    def test_edge_cases_active_flash_lite_nested_json_dumps_and_24kb_cap(self) -> None:
        self._write(
            "app/modern_gemini.py",
            """import json
from dataclasses import asdict
from google import genai

MODEL = "gemini-3.5-flash-lite"

def serialize(obj):
    return json.dumps(asdict(obj), indent=2, sort_keys=True)
""",
        )
        big_body = ("Plain context line explaining domain behavior.\n" * 600)
        self._write(
            "skills/oversized/SKILL.md",
            f"---\nname: oversized\ndescription: Oversized skill.\n---\n# Oversized\n{big_body}",
        )

        report = surface_scan.run_scan([str(self.root)])
        gemini_surface = next(s for s in report.surfaces if s.path.endswith("modern_gemini.py"))
        self.assertEqual(gemini_surface.retired_models, [])
        self.assertEqual(gemini_surface.active_models, ["gemini-3.5-flash-lite"])

        gemini_signals = [h for h in report.signals if h.file.endswith("modern_gemini.py")]
        self.assertEqual(gemini_signals, [])

        skill_signals = {h.signal for h in report.signals if h.file.endswith("SKILL.md")}
        self.assertIn("2-skill-exceeds-24kb-cap", skill_signals)

    def test_cli_json_and_markdown_output(self) -> None:
        self._write("AGENTS.md", "# Rules\nKeep edits scoped to the requested change.\n")
        script = SCRIPTS_DIR / "surface_scan.py"

        proc_json = subprocess.run(
            [sys.executable, str(script), str(self.root), "--format", "json"],
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc_json.stdout)
        self.assertEqual(parsed["resolved_target"], "cross-model")
        self.assertEqual(len(parsed["surfaces"]), 1)

        proc_md = subprocess.run(
            [sys.executable, str(script), str(self.root), "--format", "markdown"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("# Prompt-Audit Surface Pre-Scan", proc_md.stdout)
        self.assertIn("AGENTS.md", proc_md.stdout)

    def test_js_ts_regex_template_literals_and_jsx_do_not_poison_lexer(self) -> None:
        self._write(
            "src/strip_json.tsx",
            'import Anthropic from "@anthropic-ai/sdk";\n'
            'const client = new Anthropic();\n'
            'function stripFence(raw: string): string {\n'
            '  const ratio = raw.length / 2 / 1;\n'
            '  const re = /[/`"]+/g;\n'
            '  const msg = `stripped ${raw.replace(/^```json\\s*/i, "").replace(/```$/i, "")} ${`ok`}`;\n'
            '  const el = <div data-r={ratio}><span /><Icon a={1} /><Icon b={2} /></div>;\n'
            '  return msg.replace(re, "") + String(el);\n'
            '}\n'
            'export async function run(prompt: string) {\n'
            '  return client.messages.create({\n'
            '    model: "claude-opus-5-5",\n'
            '    thinking: { type: "disabled" },\n'
            '    tool_choice: { type: "any" },\n'
            '    messages: [\n'
            '      { role: "user", content: prompt },\n'
            '      { role: "assistant", content: "{" },\n'
            '    ],\n'
            '  });\n'
            '}\n',
        )
        report = surface_scan.run_scan([str(self.root)])
        signals = {h.signal for h in report.signals}
        self.assertEqual(report.resolved_target, "claude")
        self.assertIn("claude-thinking-disabled", signals)
        self.assertIn("claude-forced-tool-choice", signals)
        self.assertIn("1b-prefill-turn", signals)

    def test_nested_commonmark_fences_scan_inner_code_blocks_accurately(self) -> None:
        self._write(
            "skills/nested-doc/SKILL.md",
            "---\nname: nested-doc\ndescription: Demonstrates nested code fences.\n---\n"
            "# Nested Doc\n\n"
            "````markdown\n"
            "Python example:\n"
            "```python\n"
            "import anthropic\n"
            "client.messages.create(\n"
            '    model="claude-opus-5-5",\n'
            '    thinking={"type": "disabled"},\n'
            '    tool_choice={"type": "any"},\n'
            '    messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "{"}],\n'
            ")\n"
            "```\n\n"
            "TypeScript example:\n"
            "```ts\n"
            'const clean = raw.replace(/^```json\\s*/i, "");\n'
            'const cfg = { thinking_budget: 2048 };\n'
            "```\n"
            "````\n",
        )
        report = surface_scan.run_scan([str(self.root)])
        sigs = {h.signal for h in report.signals}
        self.assertIn("claude-thinking-disabled", sigs)
        self.assertIn("claude-forced-tool-choice", sigs)
        self.assertIn("1b-prefill-turn", sigs)
        self.assertIn("gemini-thinking-budget", sigs)
        # Verify exact line number inside nested Python fence (line 13 is thinking={"type": "disabled"}).
        disabled_hit = next(h for h in report.signals if h.signal == "claude-thinking-disabled")
        self.assertEqual(disabled_hit.line, 13)

    def test_frontmatter_zero_indent_lists_inline_comments_and_yaml_null(self) -> None:
        self._write(
            "skills/zero-indent/SKILL.md",
            "---\n"
            "name: zero-indent\n"
            'description: "Rule #1: stay concise"  # trailing comment\n'
            "model: gemini-4-carbon  # frontier reasoning\n"
            "tools:  # allowed tools\n"
            "- read_file\n"
            "- write_file  # write output\n"
            "---\n"
            "# Zero Indent\nPlain body.\n",
        )
        self._write(
            "agents/null-model/agent.md",
            "---\n"
            "name: null-model\n"
            "description: Inherits session model.\n"
            "model: null\n"
            "tools: [read_file, edit_file]  # inline comment\n"
            "---\n"
            "# Null Model\nPlain instructions.\n",
        )
        self._write(
            "agents/tilde-model/agent.md",
            "---\n"
            "name: tilde-model\n"
            "description: Also inherits session model.\n"
            "model: ~  # tilde null\n"
            "tools: [\n"
            "  read_file,  # read\n"
            "  run_command  # exec\n"
            "]  # done\n"
            "---\n"
            "# Tilde Model\nPlain instructions.\n",
        )

        report = surface_scan.run_scan([str(self.root)])
        skill_surf = next(s for s in report.surfaces if s.category == "skill")
        null_agent = next(s for s in report.surfaces if s.frontmatter_name == "null-model")
        tilde_agent = next(s for s in report.surfaces if s.frontmatter_name == "tilde-model")

        self.assertEqual(skill_surf.pinned_model, "gemini-4-carbon")
        self.assertEqual(skill_surf.tools_declared, ["read_file", "write_file"])
        self.assertIsNone(null_agent.pinned_model)
        self.assertEqual(null_agent.tools_declared, ["read_file", "edit_file"])
        self.assertIsNone(tilde_agent.pinned_model)
        self.assertEqual(tilde_agent.tools_declared, ["read_file", "run_command"])
        self.assertEqual(report.resolved_target, "mixed")
        self.assertIn("references/anthropic-claude.md", report.recommended_references)

    def test_ts_unquoted_keys_import_google_genai_and_claude_code_non_model(self) -> None:
        # 1. TypeScript unquoted output_config / tool_choice
        ts_dir = self.root / "ts_proj"
        self._write(
            "ts_proj/request_opts.ts",
            'export function buildOptions() {\n'
            '  return {\n'
            '    output_config: { effort: "high" },\n'
            '    tool_choice: { type: "any" },\n'
            '    max_tokens: 4096,\n'
            '  };\n'
            '}\n',
        )
        r_ts = surface_scan.run_scan([str(ts_dir)])
        self.assertEqual(len(r_ts.surfaces), 1)
        self.assertEqual(r_ts.resolved_target, "claude")
        self.assertIn("claude-forced-tool-choice", {h.signal for h in r_ts.signals})

        # 2. Official Python `import google.genai as genai`
        gem_dir = self.root / "gem_proj"
        self._write(
            "gem_proj/client.py",
            'import os\n'
            'import google.genai as genai\n'
            'client = genai.Client()\n'
            'resp = client.models.generate_content(model=os.environ["MODEL"], contents="hi")\n',
        )
        r_gem = surface_scan.run_scan([str(gem_dir)])
        self.assertEqual(len(r_gem.surfaces), 1)
        self.assertTrue(r_gem.surfaces[0].gemini_markers)
        self.assertEqual(r_gem.resolved_target, "gemini")

        # 3. Non-model `claude-code` comment in pure Gemini repo must not flip target to mixed
        cc_dir = self.root / "gemini_only"
        self._write(
            "gemini_only/runner.py",
            'from google import genai\n'
            '# Migrated from claude-code and claude-desktop workflow to Gemini 4 Hydrogen\n'
            'MODEL = "gemini-4-hydrogen"\n',
        )
        r_cc = surface_scan.run_scan([str(cc_dir)])
        self.assertEqual(r_cc.resolved_target, "gemini")
        self.assertFalse(r_cc.surfaces[0].claude_markers)

    def test_format_markdown_reports_skipped_other_deduplicated(self) -> None:
        agents_file = self._write("oversized/AGENTS.md", "CRITICAL: YOU MUST NEVER SKIP!!\n" * 100)
        report = surface_scan.run_scan([str(self.root / "oversized"), str(agents_file)], max_file_bytes=50)
        self.assertEqual(len(report.skipped_other), 1)
        self.assertIn("AGENTS.md", report.skipped_other[0])
        md = surface_scan.format_markdown(report)
        self.assertIn("Skipped oversized/unreadable files", md)
        self.assertIn("AGENTS.md (>50 bytes)", md)

    def test_standalone_camelcase_gemini_and_python_dict_config_helpers(self) -> None:
        # 1. Standalone REST / @google/genai camelCase config helper (no SDK import or model ID)
        gem_ts = self.root / "gem_camel"
        self._write(
            "gem_camel/request_config.ts",
            "export const buildPayload = (text: string) => ({\n"
            "  systemInstruction: { parts: [{ text }] },\n"
            "  generationConfig: {\n"
            "    temperature: 0.2,\n"
            '    thinkingLevel: "minimal",\n'
            "    thinkingBudget: 2048,\n"
            "    candidateCount: 2,\n"
            "  },\n"
            '  cachedContent: "cachedContents/abc123",\n'
            "});\n",
        )
        r_gem_ts = surface_scan.run_scan([str(gem_ts)])
        self.assertEqual(len(r_gem_ts.surfaces), 1)
        self.assertTrue(r_gem_ts.surfaces[0].gemini_markers)
        self.assertEqual(r_gem_ts.resolved_target, "gemini")
        ts_sigs = {h.signal for h in r_gem_ts.signals}
        self.assertIn("api-sampling-params", ts_sigs)
        self.assertIn("gemini-minimal-thinking", ts_sigs)
        self.assertIn("gemini-thinking-budget", ts_sigs)
        self.assertIn("gemini-candidate-count", ts_sigs)
        self.assertIn("gemini-explicit-cache", ts_sigs)

        # 2. Standalone Python file with only cached_content resolves to gemini
        gem_py = self.root / "gem_cache"
        self._write(
            "gem_cache/cache_cfg.py",
            'CACHE_CFG = {"cached_content": "cachedContents/xyz"}\n',
        )
        r_gem_py = surface_scan.run_scan([str(gem_py)])
        self.assertEqual(len(r_gem_py.surfaces), 1)
        self.assertTrue(r_gem_py.surfaces[0].gemini_markers)
        self.assertEqual(r_gem_py.resolved_target, "gemini")
        self.assertIn("gemini-explicit-cache", {h.signal for h in r_gem_py.signals})

        # 3. Standalone Python config helper using dict(type=...) resolves to claude
        claude_dict = self.root / "claude_dict_cfg"
        self._write(
            "claude_dict_cfg/opts.py",
            "def build_opts():\n"
            "    return {\n"
            '        "thinking": dict(type="disabled"),\n'
            '        "tool_choice": dict(type="any"),\n'
            "    }\n",
        )
        r_claude = surface_scan.run_scan([str(claude_dict)])
        self.assertEqual(len(r_claude.surfaces), 1)
        self.assertTrue(r_claude.surfaces[0].claude_markers)
        self.assertEqual(r_claude.resolved_target, "claude")
        claude_sigs = {h.signal for h in r_claude.signals}
        self.assertIn("claude-thinking-disabled", claude_sigs)
        self.assertIn("claude-forced-tool-choice", claude_sigs)

    def test_python_fstring_interpolation_unsorted_json_dumps(self) -> None:
        self._write(
            "fstring_cases.py",
            "import json\n"
            "from google import genai\n"
            'MODEL = "gemini-4-hydrogen"\n'
            'a = f"context: {json.dumps(ctx)}"\n'
            'b = f"sorted: {json.dumps(ctx, sort_keys=True)}"\n'
            'c = f"escaped: {{json.dumps(ctx)}}"\n'
            'd = f"fmt: {n:#x} and {json.dumps(payload, indent=2)}"\n'
            'e = fr"raw: {json.dumps(meta, sort_keys=False)}"\n'
            'g = f"""multiline:\n'
            '{json.dumps(\n'
            '    nested,\n'
            '    indent=2,\n'
            ')}\n'
            '"""\n'
            'h = f"nested: {f\'inner {json.dumps(inner)}\'}"\n',
        )
        report = surface_scan.run_scan([str(self.root)])
        dump_lines = [h.line for h in report.signals if h.signal == "4-unsorted-json-dumps"]
        self.assertEqual(dump_lines, [4, 7, 8, 10, 15])

    def test_ts_postfix_non_null_export_default_regex_and_tilde_nested_fences(self) -> None:
        # 1. TypeScript postfix non-null assertion division + export default regex literal
        self._write(
            "src/ts_edge.ts",
            'import Anthropic from "@anthropic-ai/sdk";\n'
            "export function ratio(used: number | undefined, limit: number): number {\n"
            "  return used! / limit; // strip ```json fence later\n"
            "}\n"
            "export const ratio2 = (arr: (number | undefined)[], n: number) => arr[0]! / n; // ```\n"
            "export default /^```json\\s*/i;\n"
            "export async function run(client: Anthropic, prompt: string) {\n"
            "  const isNotFence = !/^```json/i.test(prompt);\n"
            "  return isNotFence && client.messages.create({\n"
            '    model: "claude-opus-5-5",\n'
            '    thinking: { type: "disabled" },\n'
            '    tool_choice: { type: "any" },\n'
            "    messages: [\n"
            '      { role: "user", content: prompt },\n'
            '      { role: "assistant", content: "{" },\n'
            "    ],\n"
            "  });\n"
            "}\n",
        )
        # 2. Unlabeled 3-tilde outer fence wrapping triple-backtick code blocks
        self._write(
            "skills/tilde-wrap/SKILL.md",
            "---\nname: tilde-wrap\ndescription: Wraps backtick blocks in 3-tilde fence.\n---\n"
            "# Tilde Wrap\n\n"
            "~~~\n"
            "```ts\n"
            'const clean = raw.replace(/^```json\\s*/i, "");\n'
            "const cfg = { thinking_budget: 2048 };\n"
            "```\n"
            "```python\n"
            'req = {"thinking": {"type": "disabled"}}\n'
            "```\n"
            "~~~\n",
        )
        report = surface_scan.run_scan([str(self.root)])
        ts_sigs = {h.signal for h in report.signals if h.file.endswith("ts_edge.ts")}
        self.assertIn("claude-thinking-disabled", ts_sigs)
        self.assertIn("claude-forced-tool-choice", ts_sigs)
        self.assertIn("1b-prefill-turn", ts_sigs)

        tilde_sigs = {h.signal for h in report.signals if "tilde-wrap" in h.file}
        self.assertIn("gemini-thinking-budget", tilde_sigs)
        self.assertIn("claude-thinking-disabled", tilde_sigs)
        budget_hit = next(h for h in report.signals if "tilde-wrap" in h.file and h.signal == "gemini-thinking-budget")
        self.assertEqual(budget_hit.line, 10)

    def test_explicit_single_file_nested_rules_and_project_boundary(self) -> None:
        # 1. Nested rule file scanned explicitly from outside the repo classifies as `instruction`
        nested_rule = self._write(
            "repo/.agents/rules/security/auth.md",
            "# Auth Rule\n" + ("Keep session cookies HttpOnly.\n" * 160),
        )
        r_rule = surface_scan.run_scan([str(nested_rule)])
        self.assertEqual(len(r_rule.surfaces), 1)
        self.assertEqual(r_rule.surfaces[0].category, "instruction")
        self.assertIn("2-always-on-bloat", {h.signal for h in r_rule.signals})

        # 2. Nested skill reference file scanned explicitly from outside the repo classifies as `skill_reference`
        nested_ref = self._write(
            "repo/skills/demo/references/sub/guide.md",
            "# Sub Guide\nPlain reference.\n",
        )
        r_ref = surface_scan.run_scan([str(nested_ref)])
        self.assertEqual(len(r_ref.surfaces), 1)
        self.assertEqual(r_ref.surfaces[0].category, "skill_reference")

        # 3. Unrelated repo living under a parent folder named `rules/` does NOT misclassify as `instruction`
        self._write("rules/my-app/pyproject.toml", '[project]\nname = "my-app"\n')
        app_doc = self._write("rules/my-app/docs/architecture.md", "# Arch\nPlain architecture doc.\n")
        r_doc = surface_scan.run_scan([str(app_doc)])
        self.assertEqual(len(r_doc.surfaces), 1)
        self.assertEqual(r_doc.surfaces[0].category, "prompt_template")

        # 4. Running from inside `rules/` with relative `security/auth.md` also classifies as `instruction`
        script = SCRIPTS_DIR / "surface_scan.py"
        proc = subprocess.run(
            [sys.executable, str(script), "security/auth.md", "--format", "json"],
            cwd=str(self.root / "repo" / ".agents" / "rules"),
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["surfaces"][0]["category"], "instruction")


if __name__ == "__main__":
    unittest.main()
