"""Unit tests for latency-optimize's deterministic latency_scan pre-scanner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import latency_scan  # noqa: E402


class LatencyScanTest(unittest.TestCase):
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
        self._write("project/.env.production", "ANTHROPIC_API_KEY=sk-ant-123\n")
        self._write("project/.env_local", "GEMINI_API_KEY=secret_local\n")
        self._write("project/.env-prod", "ANTHROPIC_API_KEY=secret_prod\n")
        self._write("project/.envrc", "export GEMINI_API_KEY=secret_envrc\n")
        self._write("project/.mcp.json", '{"servers": {"x": {"env": {"TOKEN": "abc"}}}}\n')
        self._write("project/.claude/settings.local.json", '{"apiKey": "nope"}\n')
        self._write("project/.claude/settings-local.json", '{"apiKey": "nope2"}\n')
        self._write("project/.gemini/settings.json", '{"apiKey": "nope"}\n')
        self._write("project/.gemini/settings_prod.json", '{"apiKey": "nope3"}\n')
        self._write("project/.agents/settings-dev.json", '{"apiKey": "nope4"}\n')
        self._write("project/config/auth_token.json", '{"token": "secret"}\n')
        self._write("project/gcp_private_key.json", '{"private_key": "secret_gcp"}\n')
        self._write("project/id_ed25519", "PRIVATE KEY\n")
        self._write("project/id_rsa_prod", "PRIVATE KEY PROD\n")
        self._write("project/.ssh/config", "Host *\n")
        self._write("project/secrets.py", 'API_KEY = "secret"\n')
        self._write(
            "project/skills/demo/SKILL.md",
            "---\nname: demo\ndescription: Clean skill.\n---\n# Demo\nPlain instructions.\n",
        )

        outside = self.root / "outside.py"
        outside.write_text("import anthropic\nclient = anthropic.Anthropic()\n", encoding="utf-8")
        os.symlink(outside, self.root / "project/leaked.py")

        opened_paths: list[Path] = []
        orig_read = latency_scan._read_regular_file_bytes

        def spy_read(fpath: Path, max_bytes: int):
            opened_paths.append(fpath.resolve())
            return orig_read(fpath, max_bytes)

        with mock.patch.object(latency_scan, "_read_regular_file_bytes", side_effect=spy_read):
            report = latency_scan.run_scan([str(self.root / "project")])

        self.assertEqual([s.path for s in report.surfaces], ["skills/demo/SKILL.md"])
        self.assertEqual(len(report.skipped_sensitive), 17)
        self.assertEqual(len(report.skipped_symlinks), 1)
        self.assertEqual(report.signals, [])
        self.assertEqual(opened_paths, [(self.root / "project/skills/demo/SKILL.md").resolve()])

    def test_explicit_secret_cli_never_leaks_and_fifo_never_hangs(self) -> None:
        script = SCRIPTS_DIR / "latency_scan.py"
        secret_specs = [
            ("proj/.gemini/settings_prod.json", '{"apiKey": "SECRET_GEMINI_TOKEN", "model": "gemini-2.5-pro"}\n', "SECRET_GEMINI_TOKEN"),
            ("proj/.claude/settings-local.json", '{"apiKey": "SECRET_CLAUDE_TOKEN"}\n', "SECRET_CLAUDE_TOKEN"),
            ("proj/.env_local", "GEMINI_API_KEY=SECRET_ENV_LOCAL\n", "SECRET_ENV_LOCAL"),
            ("proj/gcp_private_key.json", '{"private_key": "SECRET_GCP_KEY"}\n', "SECRET_GCP_KEY"),
        ]
        for rel, content, secret_val in secret_specs:
            p = self._write(rel, content)
            proc = subprocess.run(
                [sys.executable, str(script), str(p), "--format", "json"],
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["surfaces"], [], rel)
            self.assertEqual(len(parsed["skipped_sensitive"]), 1, rel)
            self.assertNotIn(secret_val, proc.stdout)

        # Named pipes (FIFOs) both inside a directory and as explicit CLI arg must never hang.
        fifo_dir = self.root / "fifo_proj"
        fifo_dir.mkdir()
        fifo_path = fifo_dir / "pipe.py"
        os.mkfifo(fifo_path)
        proc_dir = subprocess.run(
            [sys.executable, str(script), str(fifo_dir), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=True,
        )
        parsed_dir = json.loads(proc_dir.stdout)
        self.assertEqual(parsed_dir["surfaces"], [])
        self.assertTrue(any("non-regular file" in item for item in parsed_dir["skipped_other"]))

        proc_exp = subprocess.run(
            [sys.executable, str(script), str(fifo_path), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=True,
        )
        parsed_exp = json.loads(proc_exp.stdout)
        self.assertEqual(parsed_exp["surfaces"], [])
        self.assertTrue(any("non-regular file" in item for item in parsed_exp["skipped_other"]))

    def test_relative_agent_settings_and_symlinked_or_broken_ancestors_blocked(self) -> None:
        agent_dir = self.root / "proj1" / ".agents"
        agent_dir.mkdir(parents=True)
        (agent_dir / "settings.json").write_text('{"apiKey": "secret", "model": "gemini-2.5-pro"}\n', encoding="utf-8")
        script = SCRIPTS_DIR / "latency_scan.py"
        proc = subprocess.run(
            [sys.executable, str(script), "settings.json", "--format", "json"],
            cwd=str(agent_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["surfaces"], [])
        self.assertEqual(len(parsed["skipped_sensitive"]), 1)

        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / "app.py").write_text("import anthropic\nc = anthropic.Anthropic()\n", encoding="utf-8")
        proj2 = self.root / "proj2"
        proj2.mkdir()
        os.symlink(outside, proj2 / "linked_dir")

        rep = latency_scan.run_scan([str(proj2 / "linked_dir" / "app.py")])
        self.assertEqual(rep.surfaces, [])
        self.assertEqual(len(rep.skipped_symlinks), 1)

        os.symlink(self.root / "missing_target", proj2 / "broken_link")
        broken_rep = latency_scan.run_scan([str(proj2 / "broken_link" / "x.py")])
        self.assertEqual(broken_rep.surfaces, [])
        self.assertEqual(len(broken_rep.skipped_symlinks), 1)

    def test_legitimate_token_named_code_files_still_scanned(self) -> None:
        self._write(
            "app/token_latency.py",
            'from google import genai\nclient = genai.Client()\n'
            'resp = client.models.generate_content(model="gemini-4-hydrogen", contents="hi")\n',
        )
        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual([s.path for s in report.surfaces], ["app/token_latency.py"])
        self.assertEqual(report.skipped_sensitive, [])
        self.assertIn("L6-non-streaming-call", {h.signal for h in report.signals})

    def test_gemini_latency_signals_and_implicit_high_thinking_default(self) -> None:
        self._write(
            "app/gemini_service.py",
            """import datetime
import json
from google import genai

MODEL = "gemini-4-hydrogen"
client = genai.Client()

def handle(items):
    now = datetime.now()
    payload = json.dumps({"ts": str(now)})
    out = []
    for item in items:
        resp = client.models.generate_content(
            model=MODEL,
            contents=item,
            config={"max_output_tokens": 1024, "cached_content": "cachedContents/old", "service_tier": "flex"},
        )
        out.append(resp.text)
    return payload, out
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "gemini")
        self.assertEqual(
            report.recommended_references,
            [
                "references/latency-fundamentals.md",
                "references/google-gemini.md",
                "references/benchmark-verification.md",
            ],
        )

        sigs = {h.signal for h in report.signals}
        self.assertIn("L1-cache-invalidator", sigs)
        self.assertIn("L1-unsorted-json-dumps", sigs)
        self.assertIn("L1-gemini-explicit-cache", sigs)
        self.assertIn("L2-sequential-llm-loop", sigs)
        self.assertIn("L3-gemini-implicit-high-thinking", sigs)
        self.assertIn("L4-flex-tier-check", sigs)
        self.assertIn("L5-missing-client-timeout", sigs)
        self.assertIn("L5-low-max-tokens-truncation", sigs)
        self.assertIn("L6-non-streaming-call", sigs)

    def test_gemini_implicit_high_thinking_on_streaming_and_per_call_isolation(self) -> None:
        self._write(
            "app/gemini_routes.py",
            """from google import genai
from google.genai import types

client = genai.Client(http_options={"timeout": 30_000})
GOOD_CFG = types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_level="low"))

def route_argon(q: str):
    return client.interactions.create(
        model="gemini-4-argon",
        input=q,
        stream=True,
    )

def route_good_hydrogen(q: str):
    return client.models.generate_content_stream(
        model="gemini-4-hydrogen",
        contents=q,
        config=GOOD_CFG,
    )

def route_buggy_neon(q: str):
    return client.interactions.create(
        model="gemini-4-neon",
        input=q,
        stream=True,
    )

def route_buggy_stream(q: str):
    return client.models.generate_content_stream(
        model="gemini-4-hydrogen",
        contents=q,
    )
""",
        )
        self._write(
            "src/stream_neon.ts",
            'import { GoogleGenAI } from "@google/genai";\n'
            "const ai = new GoogleGenAI({ httpOptions: { timeout: 25000 } });\n"
            "export const ask = (p: string) =>\n"
            '  ai.models.generateContentStream({ model: "gemini-4-neon", contents: p });\n',
        )

        report = latency_scan.run_scan([str(self.root)])
        py_hits = [(h.signal, h.line) for h in report.signals if h.file.endswith("gemini_routes.py")]
        ts_hits = [(h.signal, h.line) for h in report.signals if h.file.endswith("stream_neon.ts")]
        # Only route_buggy_neon (line 22) and route_buggy_stream (line 29) should fire; never route_argon or route_good_hydrogen.
        self.assertEqual(py_hits, [("L3-gemini-implicit-high-thinking", 22), ("L3-gemini-implicit-high-thinking", 29)])
        self.assertEqual(ts_hits, [("L3-gemini-implicit-high-thinking", 4)])

    def test_clean_modern_gemini_interactions_api_has_zero_signals(self) -> None:
        self._write(
            "app/fast_gemini.py",
            """import json
from google import genai

client = genai.Client(http_options={"timeout": 30_000})

def make_decision(text: str):
    return client.decisions.create(
        model="gemini-decision-1",
        input=text,
        questions={"route": {"type": "choice", "criteria": {"fast": "simple", "deep": "hard"}}},
    )

async def stream_turn(prev_id: str, data: dict):
    body = json.dumps(data, sort_keys=True)
    stream = client.interactions.create(
        model="gemini-4-hydrogen",
        previous_interaction_id=prev_id,
        input=body,
        generation_config={
            "thinking_level": "medium",
            "thinking_summaries": "auto",
            "max_output_tokens": 32768,
        },
        stream=True,
    )
    return stream
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "gemini")
        self.assertEqual(len(report.surfaces), 1)
        self.assertIn("gemini-decision-1", report.surfaces[0].active_models)
        self.assertIn("gemini-4-hydrogen", report.surfaces[0].active_models)
        self.assertEqual(report.signals, [])

    def test_js_google_genai_stream_vs_blocking_and_timeout(self) -> None:
        self._write(
            "src/gemini_stream.ts",
            'import { GoogleGenAI } from "@google/genai";\n'
            "const ai = new GoogleGenAI({ httpOptions: { timeout: 25000 } });\n"
            "export async function run(prompt: string) {\n"
            "  return ai.models.generateContentStream({\n"
            '    model: "gemini-4-argon",\n'
            "    contents: prompt,\n"
            "  });\n"
            "}\n",
        )
        self._write(
            "src/gemini_blocking.ts",
            'import { GoogleGenAI } from "@google/genai";\n'
            "const ai = new GoogleGenAI({});\n"
            "export async function run(prompt: string) {\n"
            "  return ai.models.generateContent({\n"
            '    model: "gemini-4-neon",\n'
            "    contents: prompt,\n"
            "  });\n"
            "}\n",
        )

        report = latency_scan.run_scan([str(self.root)])
        stream_sigs = [h for h in report.signals if h.file.endswith("gemini_stream.ts")]
        block_sigs = {h.signal for h in report.signals if h.file.endswith("gemini_blocking.ts")}
        self.assertEqual(stream_sigs, [])
        self.assertIn("L6-non-streaming-call", block_sigs)
        self.assertIn("L5-missing-client-timeout", block_sigs)
        self.assertIn("L3-gemini-implicit-high-thinking", block_sigs)

    def test_claude_latency_signals_unbounded_loop_and_missing_cache(self) -> None:
        self._write(
            "app/claude_agent.py",
            """import anthropic

client = anthropic.Anthropic()

def run_agent(system_prompt, history):
    while True:
        resp = client.messages.create(
            model="claude-opus-5-5",
            max_tokens=2048,
            system=system_prompt,
            thinking={"type": "adaptive", "display": "omitted"},
            output_config={"effort": "high"},
            messages=history,
        )
        if resp.stop_reason == "end_turn":
            return resp
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "claude")
        self.assertEqual(
            report.recommended_references,
            [
                "references/latency-fundamentals.md",
                "references/anthropic-claude.md",
                "references/benchmark-verification.md",
            ],
        )

        sigs = {h.signal for h in report.signals}
        self.assertIn("L1-claude-missing-cache-control", sigs)
        self.assertIn("L2-unbounded-agent-loop", sigs)
        self.assertIn("L3-high-thinking-effort", sigs)
        self.assertIn("L5-missing-client-timeout", sigs)
        self.assertIn("L5-low-max-tokens-truncation", sigs)
        self.assertIn("L6-non-streaming-call", sigs)
        self.assertIn("L6-omitted-thinking-display", sigs)

    def test_claude_streaming_display_on_create_stream_true_and_per_call_isolation(self) -> None:
        self._write(
            "app/stream_routes.py",
            """import anthropic

client = anthropic.Anthropic(timeout=30.0)

def good(system_prompt, prompt):
    with client.messages.stream(
        model="claude-sonnet-5-5",
        max_tokens=16384,
        system=system_prompt,
        cache_control={"type": "ephemeral"},
        thinking={"type": "adaptive", "display": "summarized"},
        messages=[{"role": "user", "content": prompt}],
    ) as s:
        return s.get_final_message()

def blank_stream(system_prompt, prompt):
    with client.messages.stream(
        model="claude-opus-5-5",
        max_tokens=16384,
        system=system_prompt,
        cache_control={"type": "ephemeral"},
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": prompt}],
    ) as s:
        return s.get_final_message()

def blank_create_stream(system_prompt, prompt):
    return client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=16384,
        stream=True,
        system=system_prompt,
        cache_control={"type": "ephemeral"},
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": prompt}],
    )
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        hits = [(h.signal, h.line) for h in report.signals]
        self.assertEqual(
            hits,
            [("L6-omitted-thinking-display", 17), ("L6-omitted-thinking-display", 28)],
        )

    def test_client_timeout_requires_real_timeout_and_covers_vertex_claude(self) -> None:
        self._write(
            "app/no_timeout_http_opts.py",
            """from google import genai

client = genai.Client(http_options={"api_version": "v1alpha"})

def ask(q: str):
    return client.interactions.create(
        model="gemini-4-argon",
        input=q,
        generation_config={"thinking_level": "medium"},
        stream=True,
    )
""",
        )
        self._write(
            "app/vertex_claude_no_timeout.py",
            """from anthropic import AnthropicVertex

client = AnthropicVertex(project_id="demo-proj", region="us-east5")

def ask(sys_p: str, q: str):
    return client.messages.stream(
        model="claude-sonnet-5-5",
        max_tokens=16384,
        system=sys_p,
        cache_control={"type": "ephemeral"},
        thinking={"type": "adaptive", "display": "summarized"},
        messages=[{"role": "user", "content": q}],
    )
""",
        )
        self._write(
            "app/vertex_claude_with_opts.py",
            """from google import genai
from google.genai import types

opts = types.HttpOptions(timeout=30_000, api_version="v1alpha")
client = genai.Client(http_options=opts)

def ask(q: str):
    return client.interactions.create(
        model="gemini-4-argon",
        input=q,
        generation_config={"thinking_level": "medium"},
        stream=True,
    )
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        by_file = {}
        for h in report.signals:
            by_file.setdefault(Path(h.file).name, []).append(h.signal)
        self.assertEqual(by_file.get("no_timeout_http_opts.py"), ["L5-missing-client-timeout"])
        self.assertEqual(by_file.get("vertex_claude_no_timeout.py"), ["L5-missing-client-timeout"])
        self.assertEqual(by_file.get("vertex_claude_with_opts.py"), None)

    def test_clean_claude_prewarm_streaming_and_bounded_loop_have_zero_signals(self) -> None:
        self._write(
            "app/fast_claude.py",
            """import anthropic

client = anthropic.Anthropic(timeout=45.0, max_retries=0)
TURN_CAP = 12

def prewarm(system_prompt: str):
    return client.messages.create(
        model="claude-opus-5-5",
        max_tokens=0,
        system=[{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": "warmup"}],
    )

def run_bounded(system_prompt: str, history: list):
    turns = 0
    while True:
        if turns >= TURN_CAP:
            break
        turns += 1
        with client.messages.stream(
            model="claude-sonnet-5-5",
            max_tokens=16384,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": "medium"},
            cache_control={"type": "ephemeral"},
            system=system_prompt,
            messages=history,
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "end_turn":
            return msg
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "claude")
        self.assertEqual(report.signals, [])

    def test_low_max_tokens_ignored_when_thinking_disabled_or_minimal(self) -> None:
        self._write(
            "app/fast_extract.py",
            """import anthropic

client = anthropic.Anthropic(timeout=15.0)

def classify(text: str):
    return client.messages.create(
        model="claude-haiku-5-5",
        max_tokens=128,
        stream=True,
        cache_control={"type": "ephemeral"},
        thinking={"type": "disabled"},
        messages=[{"role": "user", "content": text}],
    )
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.signals, [])

    def test_python_ast_map_match_case_unbounded_per_call_timeout_and_nested_def(self) -> None:
        self._write(
            "app/loop_cases.py",
            """import asyncio
import anthropic
from google import genai

g_client = genai.Client(http_options={"timeout": 30_000})
c_client = anthropic.Anthropic(timeout=30.0)

def map_inside_seq_loop(items):
    out = []
    for item in items:
        tags = list(map(str.strip, item["tags"]))
        out.append(g_client.models.generate_content_stream(model="gemini-4-argon", contents=",".join(tags)))
    return out

def match_case_loops(mode: str, items: list[str], sys_p: str):
    match mode:
        case "batch":
            for item in items:
                c_client.messages.stream(
                    model="claude-haiku-5-5",
                    max_tokens=8192,
                    system=sys_p,
                    cache_control={"type": "ephemeral"},
                    messages=[{"role": "user", "content": item}],
                )
        case "agent":
            while True:
                # TODO: add max_turns later
                with c_client.messages.stream(
                    model="claude-sonnet-5-5",
                    max_tokens=16384,
                    timeout=30.0,
                    system=sys_p,
                    cache_control={"type": "ephemeral"},
                    thinking={"type": "adaptive", "display": "summarized"},
                    messages=[{"role": "user", "content": "go"}],
                ) as s:
                    msg = s.get_final_message()
                if msg.stop_reason == "end_turn":
                    return msg

async def nested_def_gather_not_flagged(items):
    tasks = []
    for item in items:
        async def job(x=item):
            return g_client.interactions.create(
                model="gemini-4-argon",
                input=x,
                generation_config={"thinking_level": "medium"},
                stream=True,
            )
        tasks.append(job())
    return await asyncio.gather(*tasks)

async def deadline_ctx_bounds_while_true(sys_p: str):
    async with asyncio.timeout(60.0):
        while True:
            msg = c_client.messages.stream(
                model="claude-haiku-5-5",
                max_tokens=8192,
                system=sys_p,
                cache_control={"type": "ephemeral"},
                messages=[{"role": "user", "content": "hi"}],
            )
            if msg == "done":
                return msg
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        hits = [(h.signal, h.line) for h in report.signals]
        self.assertEqual(
            hits,
            [
                ("L2-sequential-llm-loop", 10),
                ("L2-sequential-llm-loop", 18),
                ("L2-unbounded-agent-loop", 27),
            ],
        )

    def test_docstrings_and_plain_strings_do_not_trigger_code_signals_but_fstring_expr_does(self) -> None:
        self._write(
            "app/clean_docstrings.py",
            '''"""Service module.
Note: we migrated off thinking_budget, cached_content, gemini-2.5-pro, and datetime.now() in prefixes.
We avoid setting thinking_level="high" or display="omitted" on interactive routes.
"""
from google import genai

client = genai.Client(http_options={"timeout": 30_000})
HELP_MSG = "Do not use datetime.now() or uuid4() in system prompts."

def ask(q: str):
    return client.interactions.create(
        model="gemini-4-argon",
        input=q,
        generation_config={"thinking_level": "medium", "thinking_summaries": "auto"},
        stream=True,
    )
''',
        )
        self._write(
            "app/fstring_invalidator.py",
            """import datetime
from google import genai

client = genai.Client(http_options={"timeout": 30_000})

def ask(q: str):
    sys_p = f"Current timestamp: {datetime.now().isoformat()}"
    return client.interactions.create(
        model="gemini-4-argon",
        input=sys_p + q,
        generation_config={"thinking_level": "medium", "thinking_summaries": "auto"},
        stream=True,
    )
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        doc_hits = [h for h in report.signals if h.file.endswith("clean_docstrings.py")]
        fstr_hits = [h.signal for h in report.signals if h.file.endswith("fstring_invalidator.py")]
        self.assertEqual(doc_hits, [])
        self.assertEqual(fstr_hits, ["L1-cache-invalidator"])

    def test_agy_canonical_run_workflow_discovery_serial_agents_and_inherit_fanout(self) -> None:
        # Canonical AGY parallel-only workflow (no standalone top-level await agent).
        self._write(
            "workflows/scan_only.py",
            """phase("Scan")
results = await parallel(
    args.get("files", ["a.py", "b.py"]),
    lambda p: agent(f"Scan {p}", role=f"Scan {p}", type_name="research"),
)
""",
        )
        # Canonical AGY workflow with future import, serial independent agents, helper-fn parallel fan-out, and flagship pin.
        self._write(
            "workflows/review.py",
            """from __future__ import annotations

def scan_worker(path: str):
    return agent(f"Scan {path}", role=f"Scan {path}", model="inherit")

phase("independent_serial")
a = await agent("Check A", role="check_a")
b = await agent("Check B", role="check_b")
c = await agent("Check C", role="check_c")

phase("fanout")
for res in await parallel(["x.py", "y.py"], scan_worker):
    print(res)

phase("heavy")
fin = await agent(f"Synthesize {a} {b}", role="judge", model="gemini-4-carbon")
""",
        )
        # Genuine data-dependent pipeline (review depends on draft) must NOT trigger L2-workflow-serial-agents.
        self._write(
            "workflows/pipeline_dep.py",
            """phase("draft_then_review")
draft = await agent("Draft spec", role="author", model="gemini-4-hydrogen")
review = await agent(f"Review {draft}", role="reviewer", model="gemini-4-argon")
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        surface_cats = {Path(s.path).name: s.category for s in report.surfaces}
        self.assertEqual(surface_cats["scan_only.py"], "workflow")
        self.assertEqual(surface_cats["review.py"], "workflow")
        self.assertEqual(surface_cats["pipeline_dep.py"], "workflow")

        scan_sigs = {h.signal for h in report.signals if h.file.endswith("scan_only.py")}
        review_sigs = {h.signal for h in report.signals if h.file.endswith("review.py")}
        dep_sigs = [h for h in report.signals if h.file.endswith("pipeline_dep.py")]

        self.assertEqual(scan_sigs, {"L2-workflow-heavy-inherit-fanout"})
        self.assertIn("L2-workflow-serial-agents", review_sigs)
        self.assertIn("L2-workflow-heavy-inherit-fanout", review_sigs)
        self.assertIn("L4-flagship-model-pin", review_sigs)
        self.assertEqual(dep_sigs, [])

    def test_clean_canonical_parallel_workflow_with_tiered_workers_has_zero_signals(self) -> None:
        self._write(
            "workflows/fast_review.py",
            """# Previously used gemini-4-carbon here; now tiered
phase("Scan")
results = await parallel(
    ["a.py", "b.py"],
    lambda p: agent(f"Scan {p}", role=f"Scan {p}", type_name="research", model="flash_lite"),
)

phase("Synthesize")
summary = await agent(f"Merge {results}", role="synth", model="gemini-4-argon")
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.surfaces[0].category, "workflow")
        self.assertEqual(report.signals, [])

    def test_agy_surfaces_always_on_tax_24kb_cap_subagent_pin_line_and_serial_prose(self) -> None:
        self._write("AGENTS.md", "# Always-On Rules\n" + ("Detailed policy line explaining repo setup.\n" * 165))
        self._write(
            "agents/lookup/agent.md",
            "---\nname: lookup\ndescription: Fast file lookup.\nmodel: claude-opus-5-5\ntools: [read_file]\n---\n"
            "# Lookup\nDispatch subagents one at a time and wait for each subagent before spawning the next.\n"
            "Think step by step inside <scratchpad> tags.\n",
        )
        crlf_path = self.root / "skills" / "heavy" / "SKILL.md"
        crlf_path.parent.mkdir(parents=True, exist_ok=True)
        body_crlf = "\r\n".join(["Context paragraph line for skill body size test!"] * 510) + "\r\n"
        crlf_path.write_bytes(
            (f"\ufeff---\r\nname: heavy\r\ndescription: Heavy skill.\r\n---\r\n{body_crlf}").encode("utf-8")
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "mixed")
        self.assertIn("references/agy-surfaces.md", report.recommended_references)
        self.assertIn("references/anthropic-claude.md", report.recommended_references)

        sigs = {h.signal for h in report.signals}
        self.assertIn("L1-always-on-token-tax", sigs)
        self.assertIn("L1-skill-exceeds-24kb-cap", sigs)
        self.assertIn("L4-flagship-model-pin", sigs)
        self.assertIn("L2-subagent-serial-dispatch-prose", sigs)
        self.assertIn("L3-verbose-cot-scaffold", sigs)

        # Verify exact frontmatter line number (line 4 is `model: claude-opus-5-5`).
        pin_hit = next(h for h in report.signals if h.signal == "L4-flagship-model-pin")
        self.assertEqual(pin_hit.line, 4)

    def test_typescript_loops_comments_ignored_and_regex_safety(self) -> None:
        self._write(
            "src/runner.ts",
            'import Anthropic from "@anthropic-ai/sdk";\n'
            "const client = new Anthropic();\n"
            "// Upgraded from claude-3-5-sonnet-20241022 and gemini-2.5-pro\n"
            'const fenceRe = /^```json\\s*/i;\n'
            "export async function batch(items: string[]) {\n"
            "  for (const item of items) {\n"
            "    await client.messages.create({\n"
            '      model: "claude-sonnet-5-5",\n'
            "      max_tokens: 1024,\n"
            "      messages: [{ role: 'user', content: item.replace(fenceRe, '') }],\n"
            "    });\n"
            "  }\n"
            "}\n",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "claude")
        sigs = {h.signal for h in report.signals}
        self.assertNotIn("L4-retired-slower-model", sigs)
        self.assertIn("L2-sequential-llm-loop", sigs)
        self.assertIn("L6-non-streaming-call", sigs)
        self.assertIn("L1-claude-missing-cache-control", sigs)
        self.assertIn("L5-missing-client-timeout", sigs)
        self.assertIn("L5-low-max-tokens-truncation", sigs)

    def test_async_coroutine_collection_loop_not_flagged_as_sequential(self) -> None:
        self._write(
            "app/async_gather_coros.py",
            """import asyncio
import anthropic

client = anthropic.AsyncAnthropic(timeout=30.0)

async def run_all(items, system_prompt):
    coros = []
    for item in items:
        coros.append(
            client.messages.create(
                model="claude-haiku-5-5",
                max_tokens=8192,
                stream=True,
                system=system_prompt,
                cache_control={"type": "ephemeral"},
                messages=[{"role": "user", "content": item}],
            )
        )
    return await asyncio.gather(*coros)
""",
        )
        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.signals, [])

    def test_concurrent_python_and_js_loops_not_flagged(self) -> None:
        self._write(
            "app/concurrent_py.py",
            """import asyncio
from google import genai

client = genai.Client(http_options={"timeout": 30_000})

async def run_all(items):
    async def one(x):
        return client.interactions.create(
            model="gemini-4-hydrogen",
            input=x,
            generation_config={"thinking_level": "low"},
            stream=True,
        )
    tasks = [one(item) for item in items]
    return await asyncio.gather(*tasks)
""",
        )
        self._write(
            "app/concurrent_ts.ts",
            'import Anthropic from "@anthropic-ai/sdk";\n'
            "const client = new Anthropic({ timeout: 30000 });\n"
            "export async function runAll(items: string[]) {\n"
            "  for (const chunk of [items]) {\n"
            "    await Promise.all(chunk.map((x) => client.messages.stream({\n"
            '      model: "claude-haiku-5-5",\n'
            "      max_tokens: 8192,\n"
            '      cache_control: { type: "ephemeral" },\n'
            '      messages: [{ role: "user", content: x }],\n'
            "    })));\n"
            "  }\n"
            "}\n",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "mixed")
        self.assertFalse(any(h.signal == "L2-sequential-llm-loop" for h in report.signals))

    def test_retired_models_and_legacy_thinking_budgets(self) -> None:
        self._write(
            "app/legacy.py",
            """import anthropic
from google import genai

c1 = anthropic.Anthropic(timeout=30)
c2 = genai.Client(http_options={"timeout": 30_000})

def old_calls():
    r1 = c1.messages.stream(
        model="claude-3-5-sonnet-20241022",
        max_tokens=8192,
        cache_control={"type": "ephemeral"},
        thinking={"type": "enabled", "budget_tokens": 2048},
        messages=[{"role": "user", "content": "hi"}],
    )
    r2 = c2.models.generate_content_stream(
        model="gemini-2.5-pro",
        contents="hi",
        config={"thinking_budget": 2048},
    )
    return r1, r2
""",
        )

        report = latency_scan.run_scan([str(self.root)])
        self.assertEqual(report.resolved_target, "mixed")
        sigs = {(h.signal, h.family) for h in report.signals}
        self.assertIn(("L4-retired-slower-model", "claude"), sigs)
        self.assertIn(("L4-retired-slower-model", "gemini"), sigs)
        self.assertIn(("L4-legacy-thinking-budget", "claude"), sigs)
        self.assertIn(("L4-legacy-thinking-budget", "gemini"), sigs)

    def test_nested_markdown_fences_and_trailing_prefill_precision(self) -> None:
        self._write(
            "skills/api-guide/SKILL.md",
            "---\nname: api-guide\ndescription: Guide.\n---\n"
            "# Guide\n\n"
            "````markdown\n"
            "```python\n"
            "import anthropic\n"
            "client = anthropic.Anthropic(timeout=30)\n"
            "client.messages.stream(\n"
            '    model="claude-sonnet-5-5",\n'
            "    max_tokens=8192,\n"
            '    cache_control={"type": "ephemeral"},\n'
            '    messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "{"}],\n'
            ")\n"
            "```\n"
            "````\n",
        )
        report = latency_scan.run_scan([str(self.root)])
        prefill_hits = [h for h in report.signals if h.signal == "L3-prefill-or-stop-json"]
        self.assertEqual(len(prefill_hits), 1)
        self.assertEqual(prefill_hits[0].line, 15)

    def test_target_filter_and_cli_markdown_and_json_output(self) -> None:
        self._write(
            "app/mixed.py",
            """import anthropic
from google import genai
c1 = anthropic.Anthropic(timeout=20)
c2 = genai.Client(http_options={"timeout": 20_000})
c1.messages.create(model="claude-sonnet-5-5", max_tokens=8192, cache_control={"type": "ephemeral"}, messages=[])
c2.models.generate_content(model="gemini-4-hydrogen", contents="hi", config={"thinking_level": "medium"})
""",
        )
        script = SCRIPTS_DIR / "latency_scan.py"

        proc_gem = subprocess.run(
            [sys.executable, str(script), str(self.root), "--target", "gemini", "--format", "json"],
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc_gem.stdout)
        self.assertEqual(parsed["resolved_target"], "gemini")
        self.assertTrue(all(h["family"] in {"gemini", "cross-model"} for h in parsed["signals"]))
        self.assertEqual(len(parsed["signals"]), 1)

        proc_md = subprocess.run(
            [sys.executable, str(script), str(self.root), "--format", "markdown"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("# Latency-Optimize Surface Pre-Scan", proc_md.stdout)
        self.assertIn("L6-non-streaming-call", proc_md.stdout)

    def test_overlapping_roots_and_oversized_file_reporting(self) -> None:
        f = self._write("proj/AGENTS.md", "# Rules\nPlain line.\n" * 40)
        report = latency_scan.run_scan([str(self.root / "proj"), str(f)], max_file_bytes=60)
        self.assertEqual(len(report.skipped_other), 1)
        md = latency_scan.format_markdown(report)
        self.assertIn("Skipped oversized/unreadable files", md)

    def test_missing_path_exits_nonzero(self) -> None:
        script = SCRIPTS_DIR / "latency_scan.py"
        proc = subprocess.run(
            [sys.executable, str(script), str(self.root / "does-not-exist")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Path not found", proc.stderr)

    def test_skips_camelcase_keys_suffix_env_and_agent_mcp_configs_without_leaking(self) -> None:
        secret_tok = "sk-ant-LIVE-SUPER-SECRET-987654321"
        secret_files = {
            "proj/serviceAccountKey.json": f'{{"type":"service_account","private_key":"{secret_tok}","model":"gemini-2.5-pro"}}\n',
            "proj/gcpPrivateKey.json": f'{{"private_key":"{secret_tok}"}}\n',
            "proj/anthropicApiKey.json": f'{{"apiKey":"{secret_tok}"}}\n',
            "proj/gcp_key.json": f'{{"private_key":"{secret_tok}","model":"gemini-2.5-pro"}}\n',
            "proj/prod.env": f"ANTHROPIC_API_KEY={secret_tok}\n",
            "proj/demo-firebase-adminsdk-abc.json": f'{{"private_key":"{secret_tok}"}}\n',
            "proj/.gemini/mcp_config.json": f'{{"mcpServers":{{"x":{{"env":{{"API_KEY":"{secret_tok}"}}}}}}}}\n',
            "proj/.claude/mcp_servers.json": f'{{"mcpServers":{{"y":{{"env":{{"API_KEY":"{secret_tok}"}}}}}}}}\n',
        }
        for rel, body in secret_files.items():
            self._write(rel, body)
        # Non-secret files that must NOT be skipped.
        self._write("proj/plugin.json", '{"name": "demo"}\n')
        self._write("proj/keymap.json", '{"bindings": {}}\n')
        self._write(
            "proj/mcp_server.py",
            'from google import genai\nc = genai.Client(http_options={"timeout": 30_000})\n'
            'r = c.models.generate_content_stream(model="gemini-4-argon", contents="hi")\n',
        )

        read_paths: list[str] = []
        orig_read = latency_scan._read_regular_file_bytes

        def spy_read(fpath: Path, max_bytes: int):
            read_paths.append(fpath.relative_to(self.root / "proj").as_posix())
            return orig_read(fpath, max_bytes)

        with mock.patch.object(latency_scan, "_read_regular_file_bytes", side_effect=spy_read):
            rep = latency_scan.run_scan([str(self.root / "proj")])

        self.assertEqual(len(rep.skipped_sensitive), len(secret_files))
        for rel in secret_files:
            short = rel.removeprefix("proj/")
            self.assertNotIn(short, read_paths)
        self.assertIn("plugin.json", read_paths)
        self.assertIn("mcp_server.py", read_paths)
        self.assertEqual(sorted(s.path for s in rep.surfaces), ["mcp_server.py", "plugin.json"])

        # Explicit CLI scans on secret/MCP files must never read or echo secrets.
        script = SCRIPTS_DIR / "latency_scan.py"
        for rel in ("proj/serviceAccountKey.json", "proj/.gemini/mcp_config.json", "proj/gcp_key.json", "proj/prod.env"):
            proc = subprocess.run(
                [sys.executable, "-B", str(script), str(self.root / rel), "--format", "json"],
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(data["surfaces"], [], rel)
            self.assertEqual(len(data["skipped_sensitive"]), 1, rel)
            self.assertNotIn(secret_tok, proc.stdout, rel)

    def test_utf8_multibyte_docstrings_preserve_exact_line_and_column_offsets(self) -> None:
        self._write(
            "app/jp_docstring.py",
            '"""レイテンシ最適化クライアント — 呼び出しタイムアウトとモデル設定を確認する。"""\n'
            'MODEL = "gemini-2.5-pro"\n'
            "from google import genai\n"
            'client = genai.Client(http_options={"timeout": 30_000})\n'
            'res = client.models.generate_content_stream(model=MODEL, contents="hi")\n',
        )
        self._write(
            "app/same_line_utf8.py",
            '"""注意: gemini-2.0-flash は非推奨 → 移行済み。"""; MODEL = "gemini-2.5-pro"\n'
            "from google import genai\n"
            'client = genai.Client(http_options={"timeout": 30_000})\n'
            'res = client.models.generate_content_stream(model=MODEL, contents="hi")\n',
        )
        rep = latency_scan.run_scan([str(self.root)])
        by_name = {Path(s.path).name: s for s in rep.surfaces}
        self.assertEqual(by_name["jp_docstring.py"].retired_models, ["gemini-2.5-pro"])
        self.assertEqual(by_name["same_line_utf8.py"].retired_models, ["gemini-2.5-pro"])
        hits = {(Path(h.file).name, h.signal, h.line) for h in rep.signals}
        self.assertIn(("jp_docstring.py", "L4-retired-slower-model", 2), hits)
        self.assertIn(("same_line_utf8.py", "L4-retired-slower-model", 1), hits)

    def test_python_and_ts_scope_isolation_no_kwarg_poisoning_or_method_bleed(self) -> None:
        self._write(
            "app/py_scope.py",
            """from google import genai
from google.genai import types

client = genai.Client(http_options={"timeout": 30_000})

def run_kwarg_isolation(config, model: str):
    r1 = client.models.generate_content_stream(
        model="gemini-4-neon",
        contents="first",
        config=types.GenerateContentConfig(thinking_level="low"),
    )
    # Call 2 uses opaque param `config` on neon -> MUST fire L3.
    r2 = client.models.generate_content_stream(
        model="gemini-4-neon",
        contents="second",
        config=config,
    )
    # Call 3 uses dynamic param `model` -> MUST NOT inherit Call 1's neon kwarg.
    r3 = client.models.generate_content_stream(
        model=model,
        contents="third",
    )
    return r1, r2, r3

def local_cfg_good(q: str):
    cfg = types.GenerateContentConfig(thinking_level="low")
    return client.models.generate_content_stream(model="gemini-4-neon", contents=q, config=cfg)

def sibling_route_bad(q: str, cfg=None):
    return client.models.generate_content_stream(model="gemini-4-neon", contents=q, config=cfg)

def init_clients(http_options):
    c1 = genai.Client(api_key="a", http_options={"timeout": 30_000})
    c2 = genai.Client(api_key="b", http_options=http_options)
    return c1, c2
""",
        )
        self._write(
            "app/ts_methods.ts",
            """import { GoogleGenAI } from "@google/genai";

export class GeminiSvc {
  ai = new GoogleGenAI({ httpOptions: { timeout: 30000 } });

  async fastRoute() {
    const config = { thinkingLevel: "low" };
    return this.ai.models.generateContentStream({ model: "gemini-4-neon", contents: "a", config: config });
  }

  async buggyRoute(config: any) {
    return this.ai.models.generateContentStream({ model: "gemini-4-neon", contents: "b", config: config });
  }
}
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        py_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("py_scope.py")]
        ts_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("ts_methods.ts")]
        self.assertEqual(
            py_hits,
            [
                ("L3-gemini-implicit-high-thinking", 13),
                ("L3-gemini-implicit-high-thinking", 30),
                ("L5-missing-client-timeout", 34),
            ],
        )
        self.assertEqual(ts_hits, [("L3-gemini-implicit-high-thinking", 12)])

    def test_claude_per_call_cache_control_ignores_prompt_strings_and_other_providers(self) -> None:
        self._write(
            "app/oneshot.py",
            """import anthropic

client = anthropic.Anthropic(timeout=30.0)

def summarize():
    with client.messages.stream(
        model="claude-haiku-5-5",
        max_tokens=16000,
        messages=[{"role": "user", "content": "Summarize this paragraph for a tweet."}],
    ) as s:
        return "".join(s.text_stream)
""",
        )
        self._write(
            "app/two_calls.py",
            """import anthropic

client = anthropic.Anthropic(timeout=30.0)
CACHED_SYS = [{"type": "text", "text": "Static rules", "cache_control": {"type": "ephemeral"}}]

def cached_via_var(q: str):
    with client.messages.stream(
        model="claude-sonnet-5-5",
        max_tokens=16000,
        system=CACHED_SYS,
        messages=[{"role": "user", "content": q}],
    ) as s:
        return "".join(s.text_stream)

def uncached_heavy(q: str, tools: list):
    with client.messages.stream(
        model="claude-opus-5-5",
        max_tokens=16000,
        system="Large system prompt.",
        tools=tools,
        messages=[{"role": "user", "content": q}],
    ) as s:
        return "".join(s.text_stream)
""",
        )
        self._write(
            "app/mixed_providers.py",
            """from google import genai
from google.genai import types
import anthropic

g = genai.Client(http_options={"timeout": 30_000})
a = anthropic.Anthropic(timeout=30.0)

def gem(q: str, tools: list):
    return g.models.generate_content_stream(model="gemini-4-argon", contents=q, config=types.GenerateContentConfig(tools=tools))

def claude_ping():
    with a.messages.stream(model="claude-haiku-5-5", max_tokens=16000, messages=[{"role": "user", "content": "hi"}]) as s:
        return "".join(s.text_stream)
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        hits = [(Path(h.file).name, h.signal, h.line) for h in rep.signals]
        self.assertEqual(hits, [("two_calls.py", "L1-claude-missing-cache-control", 16)])

    def test_unbounded_loops_js_strings_sync_in_async_and_decisions_create(self) -> None:
        self._write(
            "app/py_loops.py",
            """import asyncio
import anthropic
from google import genai

a_client = anthropic.Anthropic(timeout=30.0)
g_client = genai.Client(http_options={"timeout": 30_000})

def unbounded_len_and_status(messages, tools):
    while True:
        with a_client.messages.stream(
            model="claude-sonnet-5-5",
            max_tokens=16000,
            cache_control={"type": "ephemeral"},
            tools=tools,
            messages=messages,
        ) as s:
            resp = s.get_final_message()
        if resp.status_code != 200:
            raise RuntimeError("bad status")
        tool_calls = [b for b in resp.content if b.type == "tool_use"]
        if len(tool_calls) == 0:
            break

async def sync_in_async_loop(items):
    results = []
    for item in items:
        resp = g_client.models.generate_content_stream(model="gemini-4-argon", contents=item)
        results.append(resp)
    return results

async def aio_gathered_ok(items):
    tasks = []
    for item in items:
        tasks.append(g_client.aio.models.generate_content_stream(model="gemini-4-argon", contents=item))
    return await asyncio.gather(*tasks)

def route_decisions(items):
    out = []
    for item in items:
        out.append(g_client.decisions.create(model="gemini-decision-1", input=item, questions=[]))
    return out
""",
        )
        self._write(
            "app/ts_loops.ts",
            """import Anthropic from "@anthropic-ai/sdk";

const client = new Anthropic({ timeout: 30000 });

export async function runAgent(messages: any[], tools: any[]) {
  while (true) {
    const stream = client.messages.stream({
      model: "claude-sonnet-5-5",
      max_tokens: 16000,
      cache_control: { type: "ephemeral" },
      tools,
      messages,
    });
    const resp = await stream.finalMessage();
    if (resp.content.length > 0) {
      console.log("blocks");
    }
    if (resp.stop_reason !== "tool_use") break;
  }
}

export function docsOnly(items: string[]) {
  for (const item of items) {
    console.log("client.messages.create({ model: 'claude-haiku-5-5' })");
  }
  while (true) {
    return "never call client.messages.create() in unbounded loops";
  }
}

export async function stringSuppressAttempt(items: string[]) {
  for (const item of items) {
    await client.messages.stream({
      model: "claude-haiku-5-5",
      max_tokens: 16000,
      cache_control: { type: "ephemeral" },
      messages: [{ role: "user", content: "TODO: use Promise.all " + item }],
    });
  }
}
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        py_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("py_loops.py")]
        ts_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("ts_loops.ts")]
        self.assertEqual(
            py_hits,
            [
                ("L2-unbounded-agent-loop", 9),
                ("L2-sequential-llm-loop", 26),
                ("L2-sequential-llm-loop", 39),
            ],
        )
        self.assertEqual(
            ts_hits,
            [
                ("L2-unbounded-agent-loop", 6),
                ("L2-sequential-llm-loop", 32),
            ],
        )

    def test_js_shorthand_props_nested_workflow_helper_multiline_future_and_l5_vars(self) -> None:
        self._write(
            "src/shorthand.ts",
            """import { GoogleGenAI } from "@google/genai";
import Anthropic from "@anthropic-ai/sdk";

const httpOptions = { timeout: 30000 };
const ai = new GoogleGenAI({ apiKey: "x", httpOptions });
const timeout = 30000;
const claude = new Anthropic({ apiKey: "x", timeout });

export async function runAll(messages: any[]) {
  const config = { thinkingLevel: "low" };
  await ai.models.generateContentStream({ model: "gemini-4-neon", contents: "hi", config });

  const model = "gemini-4-neon";
  await ai.models.generateContentStream({ model, contents: "hi" });

  const thinking = { type: "adaptive" };
  claude.messages.stream({ model: "claude-opus-5-5", max_tokens: 16000, cache_control: { type: "ephemeral" }, thinking, messages });
}
""",
        )
        self._write(
            "workflows/nested_helper.py",
            """async def run_audit(files: list[str]):
    phase("Parallel Scan")

    async def check_one(f: str):
        return await agent(f"Audit {f}")

    return await parallel(files, check_one)
""",
        )
        self._write(
            "workflows/multiline_future.py",
            """from __future__ import (
    annotations,
)

phase("Audit")
a = await agent("Check API", model="flash")
b = await agent("Check UI", model="flash")
""",
        )
        self._write(
            "app/l5_vars.py",
            """import httpx
import anthropic

http_client = httpx.Client(timeout=30.0)
client = anthropic.Anthropic(http_client=http_client)
no_think = {"type": "disabled"}

def classify(text: str):
    with client.messages.stream(
        model="claude-haiku-5-5",
        max_tokens=256,
        thinking=no_think,
        messages=[{"role": "user", "content": text}],
    ) as s:
        return "".join(s.text_stream)
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        by_file: dict[str, list[tuple[str, int]]] = {}
        for h in rep.signals:
            by_file.setdefault(Path(h.file).name, []).append((h.signal, h.line))
        self.assertEqual(
            by_file.get("shorthand.ts"),
            [("L3-gemini-implicit-high-thinking", 14), ("L6-omitted-thinking-display", 17)],
        )
        self.assertEqual(by_file.get("nested_helper.py"), [("L2-workflow-heavy-inherit-fanout", 7)])
        self.assertEqual(by_file.get("multiline_future.py"), [("L2-workflow-serial-agents", 6)])
        self.assertIsNone(by_file.get("l5_vars.py"))

    def test_extra_secret_dirs_multisuffix_env_mcp_claude_json_and_backup_keys(self) -> None:
        secret_tok = "sk-ant-BACKUP-SECRET-777"
        extra_secrets = {
            "proj/secrets/runtime.json": f'{{"apiKey":"{secret_tok}"}}\n',
            "proj/.secrets/dev.yaml": f"key: {secret_tok}\n",
            "proj/credentials/gcp.json": f'{{"private_key":"{secret_tok}"}}\n',
            "proj/.credentials/prod.json": f'{{"private_key":"{secret_tok}"}}\n',
            "proj/app.env.local": f"GEMINI_API_KEY={secret_tok}\n",
            "proj/prod.env.backup": f"ANTHROPIC_API_KEY={secret_tok}\n",
            "proj/mcp.local.json": f'{{"mcpServers":{{"a":{{"env":{{"K":"{secret_tok}"}}}}}}}}\n',
            "proj/mcp_servers_prod.json": f'{{"mcpServers":{{"b":{{"env":{{"K":"{secret_tok}"}}}}}}}}\n',
            "proj/.claude.json": f'{{"oauthAccount":{{"token":"{secret_tok}"}}}}\n',
            "proj/serviceAccountKey.json.bak": f'{{"private_key":"{secret_tok}"}}\n',
        }
        for rel, body in extra_secrets.items():
            self._write(rel, body)
        self._write("proj/plugin.json", '{"name": "ok"}\n')

        read_paths: list[str] = []
        orig_read = latency_scan._read_regular_file_bytes

        def spy_read(fpath: Path, max_bytes: int):
            read_paths.append(fpath.relative_to(self.root / "proj").as_posix())
            return orig_read(fpath, max_bytes)

        with mock.patch.object(latency_scan, "_read_regular_file_bytes", side_effect=spy_read):
            rep = latency_scan.run_scan([str(self.root / "proj")])

        self.assertEqual(len(rep.skipped_sensitive), len(extra_secrets))
        self.assertEqual(read_paths, ["plugin.json"])

        script = SCRIPTS_DIR / "latency_scan.py"
        for rel in ("proj/secrets/runtime.json", "proj/app.env.local", "proj/mcp_servers_prod.json", "proj/.claude.json", "proj/serviceAccountKey.json.bak"):
            proc = subprocess.run(
                [sys.executable, "-B", str(script), str(self.root / rel), "--format", "json"],
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["surfaces"], [], rel)
            self.assertEqual(len(parsed["skipped_sensitive"]), 1, rel)
            self.assertNotIn(secret_tok, proc.stdout, rel)

    def test_js_positional_options_object_variables_resolved(self) -> None:
        self._write(
            "src/positional_opts.ts",
            """import Anthropic from "@anthropic-ai/sdk";
import { GoogleGenAI } from "@google/genai";

const clientOpts = { apiKey: "x", timeout: 30000 };
const claude = new Anthropic(clientOpts);

const geminiOpts = { apiKey: "y", httpOptions: { timeout: 25000 } };
const ai = new GoogleGenAI(geminiOpts);

export async function runClean(messages: any[]) {
  const geminiGood = { model: "gemini-4-neon", contents: "hi", config: { thinkingLevel: "low" } };
  await ai.models.generateContentStream(geminiGood);

  const claudeGood = {
    model: "claude-opus-5-5",
    max_tokens: 16000,
    stream: true,
    system: "Large system prompt",
    cache_control: { type: "ephemeral" },
    thinking: { type: "adaptive", display: "summarized" },
    messages,
  };
  await claude.messages.create(claudeGood);
}

export async function runBuggy(messages: any[]) {
  const geminiBad = { model: "gemini-4-neon", contents: "hi" };
  await ai.models.generateContentStream(geminiBad);

  const claudeBad = {
    model: "claude-opus-5-5",
    max_tokens: 16000,
    stream: true,
    system: "Large system prompt",
    thinking: { type: "adaptive" },
    messages,
  };
  await claude.messages.create(claudeBad);
}
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        hits = [(h.signal, h.line) for h in rep.signals]
        self.assertEqual(
            hits,
            [
                ("L3-gemini-implicit-high-thinking", 28),
                ("L1-claude-missing-cache-control", 38),
                ("L6-omitted-thinking-display", 38),
            ],
        )

    def test_advanced_ts_and_python_scoping_arrows_ternary_class_and_destructuring(self) -> None:
        self._write(
            "src/ts_advanced_scope.ts",
            """import { GoogleGenAI } from "@google/genai";

const ai = new GoogleGenAI({ httpOptions: { timeout: 30000 } });
const config = { thinkingLevel: "low" };

export const annotatedArrow = async (config: Record<string, unknown>): Promise<void> => {
  await ai.models.generateContentStream({ model: "gemini-4-neon", contents: "a", config });
};

export const exprArrow = (config: any) =>
  ai.models.generateContentStream({ model: "gemini-4-neon", contents: "b", config });

export function ternaryLiteral(flag: boolean) {
  const req = flag ? buildFast(config) : { model: "gemini-4-neon", contents: "c", config };
  return ai.models.generateContentStream(req);
}

export function destructuredShadow(req: any) {
  const { config } = req;
  return ai.models.generateContentStream({ model: "gemini-4-neon", contents: "d", config });
}

export class Service {
  config = { thinkingLevel: "low" };

  async methodWithShadowedOuter(req: any) {
    const { config: localCfg } = req;
    return ai.models.generateContentStream({ model: "gemini-4-neon", contents: "e", config: localCfg });
  }
}

export class ClassLeakCheck {
  otherCfg = { thinkingLevel: "low" };

  async bad() {
    return ai.models.generateContentStream({ model: "gemini-4-neon", contents: "f", config: otherCfg });
  }
}
""",
        )
        self._write(
            "app/py_advanced_scope.py",
            """from google import genai
from google.genai import types

client = genai.Client(http_options={"timeout": 30_000})
config = types.GenerateContentConfig(thinking_level="low")

class Svc:
    cls_cfg = types.GenerateContentConfig(thinking_level="low")

    def bad_class_attr(self):
        return client.models.generate_content_stream(model="gemini-4-neon", contents="a", config=cls_cfg)

def loop_shadow(configs):
    for config in configs:
        client.models.generate_content_stream(model="gemini-4-neon", contents="b", config=config)

def with_shadow(ctx_mgr):
    with ctx_mgr() as config:
        return client.models.generate_content_stream(model="gemini-4-neon", contents="c", config=config)

def unpack_shadow(pair_fn):
    _, config = pair_fn()
    return client.models.generate_content_stream(model="gemini-4-neon", contents="d", config=config)
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        ts_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("ts_advanced_scope.ts")]
        py_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("py_advanced_scope.py")]
        # Line 14 ternary uses module `config` (has thinkingLevel) -> NOT flagged!
        # Lines 7, 11, 20, 28, 36 all have opaque/unresolvable config -> MUST fire L3.
        self.assertEqual(
            ts_hits,
            [
                ("L3-gemini-implicit-high-thinking", 7),
                ("L3-gemini-implicit-high-thinking", 11),
                ("L3-gemini-implicit-high-thinking", 20),
                ("L3-gemini-implicit-high-thinking", 28),
                ("L3-gemini-implicit-high-thinking", 36),
            ],
        )
        self.assertEqual(
            py_hits,
            [
                ("L3-gemini-implicit-high-thinking", 11),
                ("L2-sequential-llm-loop", 14),
                ("L3-gemini-implicit-high-thinking", 15),
                ("L3-gemini-implicit-high-thinking", 19),
                ("L3-gemini-implicit-high-thinking", 23),
            ],
        )

    def test_nested_shorthands_sdk_enums_top_level_cache_and_null_cache_control(self) -> None:
        self._write(
            "src/nested_shorthands.ts",
            """import Anthropic from "@anthropic-ai/sdk";
import { GoogleGenAI } from "@google/genai";

const ai = new GoogleGenAI({ httpOptions: { timeout: 30000 } });
const claude = new Anthropic({ timeout: 30000 });

export async function runClean(messages: any[], system: string, tools: any[]) {
  const thinkingLevel = "low";
  await ai.models.generateContentStream({
    model: "gemini-4-neon",
    contents: "hi",
    config: { thinkingConfig: { thinkingLevel } },
  });

  const display = "summarized";
  const useStream = true;
  await claude.messages.create({
    model: "claude-opus-5-5",
    max_tokens: 16000,
    stream: useStream,
    cache_control: { type: "ephemeral" },
    thinking: { type: "adaptive", display },
    messages,
  });

  const spreadReq = { model: "claude-opus-5-5", max_tokens: 16000, system, tools, messages };
  await claude.messages.stream({ ...spreadReq });

  await claude.messages.stream({
    model: "claude-sonnet-5-5",
    max_tokens: 16000,
    system,
    cache_control: null,
    messages,
  });
}
""",
        )
        self._write(
            "app/enums_and_toplevel.py",
            """import anthropic
from anthropic.types import ThinkingConfigDisabled
from google import genai
from google.genai import types

g = genai.Client(http_options={"timeout": 30_000})
a = anthropic.Anthropic(timeout=30.0)

# Official SDK enum & class suppress L5-low-max-tokens-truncation.
r1 = g.models.generate_content_stream(
    model="gemini-3.5-flash-lite",
    contents="classify",
    config=types.GenerateContentConfig(
        max_output_tokens=256,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
    ),
)

use_stream = True
disp = "summarized"
r2 = a.messages.create(
    model="claude-haiku-5-5",
    max_tokens=256,
    stream=use_stream,
    thinking=ThinkingConfigDisabled(),
    messages=[{"role": "user", "content": "one-shot"}],
)

r3 = a.messages.create(
    model="claude-opus-5-5",
    max_tokens=16000,
    stream=use_stream,
    thinking={"type": "adaptive", "display": disp},
    messages=[{"role": "user", "content": "one-shot"}],
)

# cache_control=None must NOT suppress L1-claude-missing-cache-control.
r4 = a.messages.stream(
    model="claude-sonnet-5-5",
    max_tokens=16000,
    system="Static prompt",
    cache_control=None,
    messages=[{"role": "user", "content": "hi"}],
)

# Unrelated function mutating history must NOT poison top-level one-shot calls r2/r3.
def unrelated_chat(history: list):
    history.append({"role": "user", "content": "next"})
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        ts_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("nested_shorthands.ts")]
        py_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("enums_and_toplevel.py")]
        self.assertEqual(
            ts_hits,
            [
                ("L1-claude-missing-cache-control", 27),
                ("L1-claude-missing-cache-control", 29),
            ],
        )
        self.assertEqual(py_hits, [("L1-claude-missing-cache-control", 38)])

    def test_l2_non_numeric_accum_inner_break_scoped_async_client_and_js_promise_fanout(self) -> None:
        self._write(
            "app/py_l2_edges.py",
            """import asyncio
import anthropic

def non_numeric_and_inner_break(messages, tools):
    c = anthropic.Anthropic(timeout=30.0)
    output = ""
    while True:
        with c.messages.stream(
            model="claude-sonnet-5-5",
            max_tokens=16000,
            cache_control={"type": "ephemeral"},
            tools=tools,
            messages=messages,
        ) as s:
            resp = s.get_final_message()
        output += resp.text
        for step in range(5):
            if step >= 3:
                break
        if output != "":
            return output

class AsyncSvc:
    def __init__(self):
        self.client = anthropic.AsyncAnthropic(timeout=30.0)

    async def fanout_ok(self, items):
        tasks = []
        for item in items:
            tasks.append(
                self.client.messages.create(
                    model="claude-haiku-5-5",
                    max_tokens=16000,
                    stream=True,
                    cache_control={"type": "ephemeral"},
                    messages=[{"role": "user", "content": item}],
                )
            )
        return await asyncio.gather(*tasks)

async def sync_client_collision_still_flagged(items):
    client = anthropic.Anthropic(timeout=30.0)
    tasks = []
    for item in items:
        tasks.append(
            client.messages.create(
                model="claude-haiku-5-5",
                max_tokens=16000,
                stream=True,
                cache_control={"type": "ephemeral"},
                messages=[{"role": "user", "content": item}],
            )
        )
    return await asyncio.gather(*tasks)

async def other_async_fn(items):
    client = anthropic.AsyncAnthropic(timeout=30.0)
    tasks = []
    for item in items:
        tasks.append(
            client.messages.create(
                model="claude-haiku-5-5",
                max_tokens=16000,
                stream=True,
                cache_control={"type": "ephemeral"},
                messages=[{"role": "user", "content": item}],
            )
        )
    return await asyncio.gather(*tasks)
""",
        )
        self._write(
            "src/ts_l2_edges.ts",
            """import Anthropic from "@anthropic-ai/sdk";

const client = new Anthropic({ timeout: 30000 });

export async function jsPromiseFanoutOk(items: string[]) {
  const promises = [];
  for (const item of items) {
    promises.push(
      client.messages.stream({
        model: "claude-haiku-5-5",
        max_tokens: 16000,
        cache_control: { type: "ephemeral" },
        messages: [{ role: "user", content: item }],
      })
    );
  }
  return await Promise.all(promises);
}

export async function jsPushAwaitStillSequential(items: string[]) {
  const promises = [];
  for (const item of items) {
    promises.push(
      await client.messages.stream({
        model: "claude-haiku-5-5",
        max_tokens: 16000,
        cache_control: { type: "ephemeral" },
        messages: [{ role: "user", content: item }],
      })
    );
  }
  return await Promise.all(promises);
}

export async function jsUnboundedAccumAndInnerBreak(messages: any[], tools: any[]) {
  let out = "";
  while (true) {
    const stream = client.messages.stream({
      model: "claude-sonnet-5-5",
      max_tokens: 16000,
      cache_control: { type: "ephemeral" },
      tools,
      messages,
    });
    const resp = await stream.finalMessage();
    out += resp.id;
    for (let step = 0; step < 5; step++) {
      if (step >= 3) break;
    }
    if (out !== "") {
      console.log(out);
    }
  }
}
""",
        )
        rep = latency_scan.run_scan([str(self.root)])
        py_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("py_l2_edges.py")]
        ts_hits = [(h.signal, h.line) for h in rep.signals if h.file.endswith("ts_l2_edges.ts")]
        self.assertEqual(
            py_hits,
            [
                ("L2-unbounded-agent-loop", 7),
                ("L2-sequential-llm-loop", 44),
            ],
        )
        self.assertEqual(
            ts_hits,
            [
                ("L2-sequential-llm-loop", 22),
                ("L2-unbounded-agent-loop", 37),
            ],
        )


if __name__ == "__main__":
    unittest.main()
