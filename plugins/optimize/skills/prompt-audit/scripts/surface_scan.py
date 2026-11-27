#!/usr/bin/env python3
"""Deterministic prompt-surface inventory and greppable signal scanner for prompt-audit.

Stdlib-only helper for Antigravity (AGY) `optimize` / `prompt-audit`.
Discovers agent configuration files (SKILL.md, custom agent.md, AGENTS.md,
GEMINI.md, CLAUDE.md, rules, workflows) and LLM request/prompt code, infers
target model families (cross-model / gemini / claude / mixed), and extracts
greppable anti-pattern candidate hits with exact `file:line` coordinates.

Security & hygiene invariants:
- Never follows symlinks (rejects symlinked targets and symlinked ancestor
  directories without reading or traversing them).
- Never reads secret-bearing config files (.env*, .mcp.json, agent settings*.json,
  credentials, private keys).
- Emits *candidates* only; every hit must be verified against context and the Keep List.
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

DEFAULT_MAX_FILE_BYTES = 512 * 1024
AGY_SKILL_BODY_BYTE_LIMIT = 24000

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        ".cache",
        "vendor",
        ".snapshot",
    }
)

SENSITIVE_EXACT_NAMES = frozenset(
    {
        ".env",
        ".mcp.json",
        "mcp.json",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        ".npmrc",
        ".netrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
    }
)

# Extensions where token/secret/credential filenames typically store actual secrets
# (as opposed to LLM source code or Markdown docs like count_tokens.py / token-limits.md).
SENSITIVE_DATA_EXTENSIONS = frozenset(
    {
        "",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".txt",
        ".xml",
        ".token",
        ".secret",
        ".cred",
        ".env",
    }
)

SENSITIVE_ALWAYS_PATTERNS = (
    re.compile(r"^\.env(\..+)?$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.IGNORECASE),
    re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$", re.IGNORECASE),
    re.compile(
        r"^(?:secret|secrets|credential|credentials|apikey|api_key|api_keys|private_key)(?:\.[^.]+)?$",
        re.IGNORECASE,
    ),
)

SENSITIVE_DATA_NAME_RE = re.compile(
    r"(^|[._-])(secret|secrets|credential|credentials|token|tokens|apikey|api_key|api-key)([._-]|$)",
    re.IGNORECASE,
)

AGENT_CONFIG_DIRS = frozenset({".claude", ".gemini", ".agents", "_agents"})

STRUCTURAL_ROOT_DIRS = frozenset({"rules", "agents", "skills", "prompts", "prompt", "instructions"})

INSTRUCTION_FILENAMES = frozenset(
    {
        "AGENTS.md",
        "GEMINI.md",
        "CLAUDE.md",
        "CLAUDE.local.md",
        ".cursorrules",
        ".windsurfrules",
    }
)

CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".java",
        ".kt",
        ".rb",
        ".rs",
        ".cs",
        ".php",
        ".sh",
    }
)

PYTHON_EXTENSIONS = frozenset({".py"})
HASH_COMMENT_EXTENSIONS = frozenset({".py", ".sh", ".rb", ".yaml", ".yml"})
JS_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
GO_EXTENSIONS = frozenset({".go"})
SLASH_COMMENT_EXTENSIONS = frozenset({".java", ".kt", ".rs", ".cs", ".php", ".json"})

PYTHON_FENCE_LANGS = frozenset({"python", "py"})
HASH_FENCE_LANGS = frozenset({"python", "py", "bash", "sh", "shell", "zsh", "ruby", "rb", "yaml", "yml"})
JS_FENCE_LANGS = frozenset({"js", "javascript", "ts", "typescript", "jsx", "tsx"})
GO_FENCE_LANGS = frozenset({"go", "golang"})
SLASH_FENCE_LANGS = frozenset(
    {
        "json",
        "jsonc",
        "java",
        "kotlin",
        "kt",
        "rust",
        "rs",
        "cs",
        "csharp",
        "php",
    }
)
MARKDOWN_FENCE_LANGS = frozenset({"markdown", "md", "mdx"})

TEXT_PROMPT_EXTENSIONS = frozenset({".md", ".txt", ".prompt", ".jinja", ".j2", ".yaml", ".yml"})

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs|fixtures?)/|(^|/)(test_[^/]+|[^/]+_test\.[^/]+|[^/]+\.(test|spec)\.[^/]+)$",
    re.IGNORECASE,
)

# Shared provider & schema marker fragments so surface discovery and model-family
# resolution remain strictly aligned across Python, JS/TS (quoted & unquoted keys),
# and SDK constructors without matching non-model phrases like `claude-code`.
GOOGLE_GENAI_SDK_FRAG = (
    r"google\.generativeai|google\.genai\b|from\s+google\s+import\s+genai|"
    r"@google/genai|@google/generative-ai|google\.golang\.org/genai"
)
GEMINI_CONFIG_MARKERS_FRAG = (
    r"\b(?:GenerateContentConfig|ThinkingConfig|generationConfig|systemInstruction|"
    r"thinking_config|thinkingConfig|thinking_level|thinkingLevel|"
    r"thinking_budget|thinkingBudget|cachedContents|cached_content|cachedContent|"
    r"candidate_count|candidateCount|previous_interaction_id|previousInteractionId|"
    r"thought_signature|thoughtSignature)\b"
)
CLAUDE_MODEL_PREFIX_FRAG = (
    r"\bclaude-(?:2(?:\.[01])?|3(?:[.-][0-9a-z@._-]+)?|4(?:[.-][0-9a-z@._-]+)?|5(?:[.-][0-9a-z@._-]+)?|"
    r"(?:opus|sonnet|haiku|fable|mythos|instant)(?:[.-](?:[0-9][0-9a-z@._-]*|latest))?)\b"
)
CLAUDE_OUTPUT_CONFIG_FRAG = (
    r"""(?:\boutput_config|['"]output_config['"])\s*[:=]\s*"""
    r"""(?:\{[\s\S]{0,120}(?:['"]effort['"]|\beffort\b)\s*:|[A-Za-z0-9_.]*\([\s\S]{0,120}\beffort\s*=)"""
    r"""|\boutput_config\.effort\b"""
)
CLAUDE_CACHE_CONTROL_FRAG = (
    r"""(?:\bcache_control|['"]cache_control['"])\s*[:=]\s*"""
    r"""(?:\{[\s\S]{0,120}['"]ephemeral['"]|[A-Za-z0-9_.]*\([\s\S]{0,120}['"]ephemeral['"])"""
)
CLAUDE_THINKING_FRAG = (
    r"""(?:\bthinking|['"]thinking['"])\s*[:=]\s*"""
    r"""(?:\{[\s\S]{0,120}(?:['"]type['"]|\btype\b)\s*:\s*['"](?:adaptive|enabled|disabled|between_tools)['"]|"""
    r"""[A-Za-z0-9_.]*\([\s\S]{0,120}(?:\btype\s*=\s*|['"]type['"]\s*:\s*)['"](?:adaptive|enabled|disabled|between_tools)['"]|"""
    r"""ThinkingConfig(?:Adaptive|Enabled|Disabled)\b)"""
)
CLAUDE_TOOL_CHOICE_FRAG = (
    r"""(?:\btool_choice|['"]tool_choice['"])\s*[:=]\s*"""
    r"""(?:\{[\s\S]{0,120}(?:['"]type['"]|\btype\b)\s*:\s*['"](?:any|tool)['"]|"""
    r"""[A-Za-z0-9_.]*\([\s\S]{0,120}(?:\btype\s*=\s*|['"]type['"]\s*:\s*)['"](?:any|tool)['"]|"""
    r"""ToolChoice(?:Any|Tool)\b)"""
)
LLM_TOOL_CHOICE_FRAG = (
    r"""(?:\btool_choice|['"]tool_choice['"])\s*[:=]\s*"""
    r"""(?:\{[\s\S]{0,120}(?:['"]type['"]|\btype\b)\s*:\s*['"](?:auto|any|tool|none|required)['"]|"""
    r"""[A-Za-z0-9_.]*\([\s\S]{0,120}(?:\btype\s*=\s*|['"]type['"]\s*:\s*)['"](?:auto|any|tool|none|required)['"]|"""
    r"""['"](?:auto|any|none|required)['"]|ToolChoice)"""
)

# Markers identifying code files that touch LLM prompts, tools, or SDKs.
# Claude-specific `cache_control` / `output_config` require Anthropic schema shape
# (e.g. `ephemeral` or `effort`) so ordinary HTTP headers or CLI output dicts do not hijack discovery.
CODE_LLM_SURFACE_RE = re.compile(
    r"("
    + GOOGLE_GENAI_SDK_FRAG
    + r"|\banthropic\b|@anthropic-ai/sdk|Anthropic\(|AsyncAnthropic\(|"
    + GEMINI_CONFIG_MARKERS_FRAG
    + r"|"
    + CLAUDE_OUTPUT_CONFIG_FRAG
    + r"|budget_tokens|"
    + CLAUDE_CACHE_CONTROL_FRAG
    + r"|"
    + CLAUDE_THINKING_FRAG
    + r"|"
    + LLM_TOOL_CHOICE_FRAG
    + r"|system_instruction|"
    r"messages\.create|interactions\.create|generate_content|generateContent|"
    r"run_workflow|invoke_subagent|define_subagent|"
    r"\bgemini-[1-9]|"
    + CLAUDE_MODEL_PREFIX_FRAG
    + r")",
    re.IGNORECASE,
)

GEMINI_MARKER_RE = re.compile(
    r"("
    + GOOGLE_GENAI_SDK_FRAG
    + r"|"
    + GEMINI_CONFIG_MARKERS_FRAG
    + r"|\bgemini-[1-9][0-9a-zA-Z._-]*)",
    re.IGNORECASE,
)

CLAUDE_MARKER_RE = re.compile(
    r"(\banthropic\b|@anthropic-ai/sdk|Anthropic\(|AsyncAnthropic\(|"
    + CLAUDE_OUTPUT_CONFIG_FRAG
    + r"|budget_tokens|"
    + CLAUDE_CACHE_CONTROL_FRAG
    + r"|"
    + CLAUDE_THINKING_FRAG
    + r"|"
    + CLAUDE_TOOL_CHOICE_FRAG
    + r"|"
    + CLAUDE_MODEL_PREFIX_FRAG
    + r")",
    re.IGNORECASE,
)

RETIRED_GEMINI_ID_RE = re.compile(
    r"\b(gemini-1\.0[a-z0-9._-]*|gemini-1\.5[a-z0-9._-]*|gemini-2\.0[a-z0-9._-]*|"
    r"gemini-2\.5[a-z0-9._-]*|gemini-3-pro-preview|gemini-3\.5-flash(?!-lite\b))\b",
    re.IGNORECASE,
)

RETIRED_CLAUDE_ID_RE = re.compile(
    r"\b("
    r"claude-2(?:\.[01])?|"
    r"claude-instant[a-z0-9._-]*|"
    r"claude-3(?:[.-][57])?-[a-z0-9._@-]+|"
    r"claude-(?:opus|sonnet|haiku)-4(?:-[0-5](?:[-@]20\d{6})?|[-@]20\d{6})|"
    r"claude-(?:opus|sonnet)-4(?![-.0-9@])"
    r")\b",
    re.IGNORECASE,
)

ACTIVE_GEMINI_ID_RE = re.compile(
    r"\b(gemini-4-(?:carbon|neon|hydrogen|argon)[a-z0-9._-]*|"
    r"gemini-3\.(?:6|7|8)-flash[a-z0-9._-]*|gemini-3\.[15]-flash-lite[a-z0-9._-]*)\b",
    re.IGNORECASE,
)

ACTIVE_CLAUDE_ID_RE = re.compile(
    r"\b("
    r"claude-(?:opus|sonnet|haiku)-5(?:-[0-9]+)?|"
    r"claude-(?:fable|mythos)-5(?:-[0-9]+)?|"
    r"claude-(?:opus|sonnet)-4-[6-9]"
    r")\b",
    re.IGNORECASE,
)

# Prose signal rules (applied outside fenced code blocks and YAML frontmatter).
PROSE_SIGNALS: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "1a-pressure-shouting",
        "Group 1a",
        "cross-model",
        re.compile(
            r"(\b(?:CRITICAL|IMPORTANT)\s*:|\bYOU\s+MUST\b|\bSTRICTLY\s+FORBIDDEN\b|\bNEVER\s+EVER\b|!!+)"
        ),
    ),
    (
        "1a-pressure-booster",
        "Group 1a",
        "cross-model",
        re.compile(
            r"\b(do not be lazy|don't be lazy|do not stop early|if in doubt,\s*(?:always\s+)?use\b|you\s+(?:have a tendency to|tend to)\s+over-)",
            re.IGNORECASE,
        ),
    ),
    (
        "1b-cot-scaffold",
        "Group 1b",
        "cross-model",
        re.compile(
            r"(\bthink step[- ]by[- ]step\b|\btake a deep breath\b|</?(?:scratchpad|thinking|antThinking)\b|"
            r"\buse the think tool\b|\bthink\s+(?:harder|less)\b|\bdon'?t overthink\b|\bdo not think\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "1b-reasoning-extraction",
        "Group 1b",
        "cross-model",
        re.compile(
            r"(\bshow your (?:thinking|reasoning|chain[- ]of[- ]thought)\b|"
            r"\binclude a [`'\"]?(?:reasoning|thinking|trace)[`'\"]?\s+(?:field|key|section)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "1b-output-clamp",
        "Group 1b/1f",
        "cross-model",
        re.compile(
            r"(\bevery\s+\d+\s+(?:tool calls?|steps?|messages?|turns?)\b|"
            r"\b(?:at most|under|no more than|maximum of)\s+\d+\s+(?:words?|sentences?|bullets?)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "1c-grader-vocabulary",
        "Group 1c",
        "cross-model",
        re.compile(
            r"\b(you will be graded on|hidden tests?|scoring rubric)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "1d-update-suppressor",
        "Group 1d",
        "cross-model",
        re.compile(
            r"\b(hold all (?:findings|results|updates)|don'?t narrate|do not narrate|"
            r"no interim updates?|never use (?:bullets?|headers?|bold)|no (?:bullets?|headers?))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "1d-tool-discouragement",
        "Group 1d",
        "cross-model",
        re.compile(
            r"\b(only use tools when strictly necessary|minimize tool calls?|avoid (?:using|calling) tools)\b",
            re.IGNORECASE,
        ),
    ),
)

ALL_CAPS_WORD_RE = re.compile(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT)\b")

# Line-level code / API fossil rules (applied to code files and fenced code snippets in prompts/skills).
# Multiline/structural rules (gemini-minimal-thinking, claude-thinking-disabled,
# claude-forced-tool-choice, 1b-prefill-turn, 4-unsorted-json-dumps) run block-wide via _CodeIndex.
CODE_SIGNALS: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "gemini-legacy-sdk",
        "Group 4 (Gemini)",
        "gemini",
        re.compile(r"(google\.generativeai|@google/generative-ai)"),
    ),
    (
        "gemini-thinking-budget",
        "Group 1b/4 (Gemini)",
        "gemini",
        re.compile(r"\b(thinking_budget|thinkingBudget)\b"),
    ),
    (
        "gemini-explicit-cache",
        "Group 4 (Gemini)",
        "gemini",
        re.compile(r"\b(cachedContents|caches\.create|cached_content|cachedContent)\b"),
    ),
    (
        "gemini-candidate-count",
        "Group 4 (Gemini)",
        "gemini",
        re.compile(r"\b(candidate_count|candidateCount)\b"),
    ),
    (
        "claude-budget-tokens",
        "Group 1b/4 (Claude)",
        "claude",
        re.compile(r"\bbudget_tokens\b"),
    ),
    (
        "claude-legacy-beta",
        "Group 4 (Claude)",
        "claude",
        re.compile(r"""(computer_2025(?:0124|1124)|computer-use-2025-01-24|fine-grained-tool-streaming-2025-05-14)"""),
    ),
    (
        "api-sampling-params",
        "Group 1b/4",
        "cross-model",
        re.compile(r"""\b(?:temperature|top_p|topP|top_k|topK)['"]?\s*[:=]\s*[0-9.]+"""),
    ),
    (
        "api-stop-sequences",
        "Group 1b",
        "cross-model",
        re.compile(r"""\b(?:stop_sequences|stopSequences)['"]?\s*[:=]"""),
    ),
    (
        "4-cache-invalidator",
        "Group 4 (Caching)",
        "cross-model",
        re.compile(
            r"(datetime\.now\(|datetime\.utcnow\(|Date\.now\(|time\.time\(|"
            r"uuid4\(|randomUUID\()"
        ),
    ),
)

# Structural / multiline code patterns evaluated against _CodeIndex.
GEMINI_MINIMAL_THINKING_RE = re.compile(
    r"""(?:\bthinking_level|\bthinkingLevel|['"](?:thinking_level|thinkingLevel)['"])\s*([:=])\s*(?:[A-Za-z0-9_.]+\.)?['"]?minimal['"]?\b""",
    re.IGNORECASE,
)
THINKING_ASSIGN_RE = re.compile(r"""(?:\bthinking|['"]thinking['"])\s*([:=])\s*""")
TOOL_CHOICE_ASSIGN_RE = re.compile(r"""(?:\btool_choice|['"]tool_choice['"])\s*([:=])\s*""")
DISABLED_TYPE_RE = re.compile(r"""(?:['"]type['"]|\btype)\s*[:=]\s*['"]disabled['"]""", re.IGNORECASE)
FORCED_TOOL_TYPE_RE = re.compile(r"""(?:['"]type['"]|\btype)\s*[:=]\s*['"](?:any|tool)['"]""", re.IGNORECASE)
ROLE_ASSISTANT_MODEL_RE = re.compile(
    r"""(?:['"]role['"]\s*(:)\s*|\brole\s*([:=])\s*)['"](?:assistant|model)['"]""",
    re.IGNORECASE,
)
JSON_DUMPS_CALL_RE = re.compile(r"\bjson\s*\.\s*dumps\s*\(")

# CommonMark fenced code block opening patterns:
# - Backtick info strings MUST NOT contain backticks (prevents inline ```json``` from opening a fence).
# - Tilde fences support 3+ tildes with an info string not containing closing tildes.
BACKTICK_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,})([^`]*)$")
TILDE_FENCE_OPEN_RE = re.compile(r"^\s*(~{3,})([^~]*)$")

WORKFLOW_CALL_RE = re.compile(
    r"(?m)^\s*(?:(?:async\s+)?with\s+(?:phase|parallel|pipeline)\(|(?:[A-Za-z_][A-Za-z0-9_]*\s*=\s*)?(?:await\s+)?agent\()"
)


@dataclass
class SurfaceFile:
    path: str
    category: str
    line_count: int
    pinned_model: str | None = None
    frontmatter_name: str | None = None
    tools_declared: list[str] = field(default_factory=list)
    gemini_markers: bool = False
    claude_markers: bool = False
    retired_models: list[str] = field(default_factory=list)
    active_models: list[str] = field(default_factory=list)


@dataclass
class SignalHit:
    file: str
    line: int
    signal: str
    group: str
    family: str
    snippet: str


@dataclass
class ScanReport:
    roots: list[str]
    requested_target: str
    resolved_target: str
    recommended_references: list[str]
    surfaces: list[SurfaceFile] = field(default_factory=list)
    signals: list[SignalHit] = field(default_factory=list)
    skipped_sensitive: list[str] = field(default_factory=list)
    skipped_symlinks: list[str] = field(default_factory=list)
    skipped_other: list[str] = field(default_factory=list)


@dataclass
class _CodeIndex:
    code: str
    no_comments: str
    lines: list[str]
    no_comment_lines: list[str]
    line_starts: list[int]
    in_string: bytearray
    in_comment: bytearray
    open_to_close: dict[int, int]
    enclosing_open: dict[int, int | None]
    open_positions: list[int]

    def line_of(self, pos: int, base_line: int = 1) -> int:
        return base_line + bisect.bisect_right(self.line_starts, pos) - 1

    def raw_line_at(self, pos: int) -> str:
        idx = bisect.bisect_right(self.line_starts, pos) - 1
        if 0 <= idx < len(self.lines):
            return self.lines[idx].strip()
        return ""

    def innermost_enclosing(self, pos: int) -> int | None:
        """Return the index of the innermost balanced opener enclosing `pos`, or None."""
        idx = bisect.bisect_right(self.open_positions, pos) - 1
        while idx >= 0:
            open_pos = self.open_positions[idx]
            close_pos = self.open_to_close.get(open_pos)
            if close_pos is not None and open_pos < pos < close_pos:
                return open_pos
            if close_pos is not None and close_pos <= pos:
                # Jump to the enclosing opener of that closed block to keep traversal fast.
                parent = self.enclosing_open.get(open_pos)
                if parent is None:
                    return None
                idx = bisect.bisect_left(self.open_positions, parent)
                continue
            idx -= 1
        return None


JS_REGEX_PREFIX_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "yield",
        "await",
        "in",
        "instanceof",
        "of",
        "new",
        "else",
        "do",
        "default",
    }
)

JS_REGEX_PREFIX_TOKENS = frozenset(
    {
        "START",
        "KW_EXPR",
        "COND_CLOSE",
        "(",
        "[",
        "{",
        "}",
        ",",
        ";",
        ":",
        "?",
        "=",
        "!",
        "&",
        "|",
        "^",
        "~",
        "+",
        "-",
        "*",
        "%",
        "<",
        ">",
        "=>",
    }
)


def _index_code_structure(code: str, lang_family: str) -> _CodeIndex:
    """Single-pass O(N) string/comment/regex/delimiter indexer for code blocks."""
    n = len(code)
    in_string = bytearray(n)
    in_comment = bytearray(n)
    no_comment_chars = list(code)
    open_to_close: dict[int, int] = {}
    enclosing_open: dict[int, int | None] = {}
    open_positions: list[int] = []
    stack: list[tuple[str, int]] = []
    paren_is_cond: dict[int, bool] = {}
    template_depths: list[int] = []
    py_fstring_frames: list[tuple[int, str, bool]] = []
    matching = {")": "(", "]": "[", "}": "{"}

    allow_hash = lang_family in {"python", "hash", "generic"}
    allow_py_fstring = lang_family in {"python", "generic"}
    allow_slash = lang_family in {"js", "go", "slash", "generic"}
    allow_js_template = lang_family == "js"
    allow_go_raw_string = lang_family == "go"
    allow_regex = lang_family == "js"
    allow_triple_quote = lang_family not in {"js", "go"}

    last_token = "START"
    last_ident = ""

    def scan_py_fstring(start_idx: int, quote_str: str, is_raw: bool) -> int:
        nonlocal last_token, last_ident
        q_len = len(quote_str)
        j = start_idx
        while j < n:
            c = code[j]
            if q_len == 1 and c == "\n":
                last_token = "VALUE"
                last_ident = ""
                return j
            if c == "\\":
                in_string[j] = 1
                if j + 1 < n and (q_len == 3 or code[j + 1] != "\n"):
                    in_string[j + 1] = 1
                    j += 2
                else:
                    j += 1
                continue
            if code.startswith(quote_str, j):
                for k in range(j, j + q_len):
                    in_string[k] = 1
                last_token = "VALUE"
                last_ident = ""
                return j + q_len
            if c == "{":
                if j + 1 < n and code[j + 1] == "{":
                    in_string[j] = 1
                    in_string[j + 1] = 1
                    j += 2
                    continue
                parent = stack[-1][1] if stack else None
                enclosing_open[j] = parent
                open_positions.append(j)
                stack.append(("{", j))
                py_fstring_frames.append((len(stack) - 1, quote_str, is_raw))
                last_token = "{"
                last_ident = ""
                return j + 1
            if c == "}" and j + 1 < n and code[j + 1] == "}":
                in_string[j] = 1
                in_string[j + 1] = 1
                j += 2
                continue
            in_string[j] = 1
            j += 1
        last_token = "VALUE"
        last_ident = ""
        return n

    def scan_js_template(start_idx: int) -> int:
        nonlocal last_token, last_ident
        j = start_idx
        while j < n:
            c = code[j]
            if c == "\\":
                in_string[j] = 1
                if j + 1 < n:
                    in_string[j + 1] = 1
                    j += 2
                else:
                    j += 1
                continue
            if c == "`":
                in_string[j] = 1
                last_token = "VALUE"
                last_ident = ""
                return j + 1
            if c == "$" and j + 1 < n and code[j + 1] == "{":
                in_string[j] = 1
                brace_pos = j + 1
                parent = stack[-1][1] if stack else None
                enclosing_open[brace_pos] = parent
                open_positions.append(brace_pos)
                stack.append(("{", brace_pos))
                template_depths.append(len(stack) - 1)
                last_token = "{"
                last_ident = ""
                return j + 2
            in_string[j] = 1
            j += 1
        last_token = "VALUE"
        last_ident = ""
        return n

    i = 0
    while i < n:
        ch = code[i]

        if ch in " \t\r\n":
            i += 1
            continue

        # Line comment: #
        if allow_hash and ch == "#":
            if lang_family in {"python", "hash"} or i == 0 or code[i - 1] in " \t\r\n([{:;,":
                j = i
                while j < n and code[j] != "\n":
                    in_comment[j] = 1
                    no_comment_chars[j] = " "
                    j += 1
                i = j
                continue

        # Slash comments: // and /* ... */
        if allow_slash and ch == "/" and i + 1 < n:
            nxt = code[i + 1]
            if nxt == "/":
                j = i
                while j < n and code[j] != "\n":
                    in_comment[j] = 1
                    no_comment_chars[j] = " "
                    j += 1
                i = j
                continue
            if nxt == "*":
                j = i + 2
                while j < n:
                    if code[j] == "*" and j + 1 < n and code[j + 1] == "/":
                        j += 2
                        break
                    j += 1
                for k in range(i, j):
                    in_comment[k] = 1
                    if no_comment_chars[k] != "\n":
                        no_comment_chars[k] = " "
                i = j
                continue

        # JS/TS regex literals: /pattern/flags (prevents regexes like /^```json\s*/i from poisoning backticks).
        # Guard against JSX closing tags (`</tag>`) and JSX self-closing tags after `{expr}` (`<Comp a={1} />`).
        is_jsx_self_close = (
            last_token == "}"
            and i + 1 < n
            and code[i + 1] == ">"
            and not (i + 2 < n and code[i + 2] == "/")
        )
        if (
            allow_regex
            and ch == "/"
            and last_token in JS_REGEX_PREFIX_TOKENS
            and not (i > 0 and code[i - 1] == "<")
            and not is_jsx_self_close
        ):
            j = i + 1
            in_char_class = False
            found_end = -1
            while j < n and code[j] != "\n":
                c = code[j]
                if c == "\\":
                    if j + 1 < n and code[j + 1] != "\n":
                        j += 2
                        continue
                    break
                if c == "[":
                    in_char_class = True
                    j += 1
                    continue
                if c == "]" and in_char_class:
                    in_char_class = False
                    j += 1
                    continue
                if c == "/" and not in_char_class:
                    found_end = j + 1
                    while found_end < n and code[found_end].isalpha():
                        found_end += 1
                    break
                j += 1
            if found_end != -1:
                for k in range(i, found_end):
                    in_string[k] = 1
                last_token = "VALUE"
                last_ident = ""
                i = found_end
                continue

        # Triple-quoted string literals (Python / Java / Kotlin / C#)
        if allow_triple_quote and ch in ('"', "'") and i + 2 < n and code[i + 1] == ch and code[i + 2] == ch:
            quote = ch
            j = i + 3
            while j < n:
                if code[j] == "\\":
                    j += 2
                    continue
                if j + 2 < n and code[j] == quote and code[j + 1] == quote and code[j + 2] == quote:
                    j += 3
                    break
                j += 1
            end = min(j, n)
            for k in range(i, end):
                in_string[k] = 1
            last_token = "VALUE"
            last_ident = ""
            i = end
            continue

        # Single-line string literals ("..." / '...')
        if ch in ('"', "'"):
            quote = ch
            j = i + 1
            while j < n and code[j] != "\n":
                if code[j] == "\\":
                    j += 2
                    continue
                if code[j] == quote:
                    j += 1
                    break
                j += 1
            end = min(j, n)
            for k in range(i, end):
                in_string[k] = 1
            last_token = "VALUE"
            last_ident = ""
            i = end
            continue

        # JS/TS backtick template literals (with ${...} expression support)
        if allow_js_template and ch == "`":
            in_string[i] = 1
            i = scan_js_template(i + 1)
            continue

        # Go raw string literals (`...`, no backslash escapes)
        if allow_go_raw_string and ch == "`":
            j = i + 1
            while j < n and code[j] != "`":
                j += 1
            end = min(j + 1, n)
            for k in range(i, end):
                in_string[k] = 1
            last_token = "VALUE"
            last_ident = ""
            i = end
            continue

        # Python f-string format specifier (`{expr:format_spec}` at top level of interpolation)
        if (
            ch == ":"
            and py_fstring_frames
            and len(stack) - 1 == py_fstring_frames[-1][0]
            and not (i + 1 < n and code[i + 1] == "=")
        ):
            _, f_quote, f_raw = py_fstring_frames[-1]
            j = i
            spec_depth = 0
            closed_interp = False
            while j < n:
                c = code[j]
                if len(f_quote) == 1 and c == "\n":
                    break
                if c == "{":
                    in_string[j] = 1
                    spec_depth += 1
                    j += 1
                    continue
                if c == "}":
                    if spec_depth > 0:
                        in_string[j] = 1
                        spec_depth -= 1
                        j += 1
                        continue
                    _, open_i = stack.pop()
                    open_to_close[open_i] = j
                    py_fstring_frames.pop()
                    closed_interp = True
                    i = scan_py_fstring(j + 1, f_quote, f_raw)
                    break
                in_string[j] = 1
                j += 1
            if closed_interp:
                continue
            i = j
            continue

        # Python f-string literals (f"...", fr"...", rf"...", f"""...""", etc.) with `{expr}` interpolation.
        if allow_py_fstring and ch in "fFrR":
            py_prefix_len = 0
            py_is_raw = False
            if i + 2 < n and code[i : i + 2].lower() in {"fr", "rf"} and code[i + 2] in ('"', "'"):
                py_prefix_len = 2
                py_is_raw = True
            elif ch in "fF" and i + 1 < n and code[i + 1] in ('"', "'"):
                py_prefix_len = 1
                py_is_raw = False
            if py_prefix_len:
                q_pos = i + py_prefix_len
                q_ch = code[q_pos]
                if q_pos + 2 < n and code[q_pos + 1] == q_ch and code[q_pos + 2] == q_ch:
                    quote_str = q_ch * 3
                else:
                    quote_str = q_ch
                for k in range(i, q_pos + len(quote_str)):
                    in_string[k] = 1
                i = scan_py_fstring(q_pos + len(quote_str), quote_str, py_is_raw)
                continue

        # Identifiers & keywords (tracked so JS/TS distinguishes division from regex literals)
        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            word = code[i:j]
            if last_token != "." and word in JS_REGEX_PREFIX_KEYWORDS:
                last_token = "KW_EXPR"
            else:
                last_token = "IDENT"
            last_ident = word
            i = j
            continue

        # Numeric literals
        if ch.isdigit():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "._"):
                j += 1
            last_token = "VALUE"
            last_ident = ""
            i = j
            continue

        # Balanced delimiters outside strings and comments
        if ch in "([{":
            parent = stack[-1][1] if stack else None
            enclosing_open[i] = parent
            open_positions.append(i)
            stack.append((ch, i))
            if ch == "(":
                paren_is_cond[i] = last_ident in {"if", "while", "for", "with"}
            last_token = ch
            last_ident = ""
            i += 1
            continue

        if ch in ")]}":
            want = matching[ch]
            if stack and stack[-1][0] == want:
                _, open_i = stack.pop()
                open_to_close[open_i] = i
                if ch == "}" and template_depths and len(stack) == template_depths[-1]:
                    template_depths.pop()
                    i = scan_js_template(i + 1)
                    continue
                if ch == "}" and py_fstring_frames and len(stack) == py_fstring_frames[-1][0]:
                    _, f_quote, f_raw = py_fstring_frames.pop()
                    i = scan_py_fstring(i + 1, f_quote, f_raw)
                    continue
                if ch == ")" and paren_is_cond.get(open_i):
                    last_token = "COND_CLOSE"
                else:
                    last_token = ch
            else:
                last_token = ch
            last_ident = ""
            i += 1
            continue

        # Multi-character operators & TypeScript postfix `!` affecting JS/TS regex-vs-division disambiguation
        if ch in "+-" and i + 1 < n and code[i + 1] == ch:
            last_token = "POSTFIX"
            last_ident = ""
            i += 2
            continue
        if ch == "=" and i + 1 < n and code[i + 1] == ">":
            last_token = "=>"
            last_ident = ""
            i += 2
            continue
        if (
            allow_regex
            and ch == "!"
            and not (i + 1 < n and code[i + 1] == "=")
            and last_token in {"IDENT", "VALUE", ")", "]", "POSTFIX"}
        ):
            last_token = "POSTFIX"
            last_ident = ""
            i += 1
            continue

        last_token = ch
        last_ident = ""
        i += 1

    no_comments = "".join(no_comment_chars)
    line_starts = [0]
    pos = code.find("\n")
    while pos != -1:
        line_starts.append(pos + 1)
        pos = code.find("\n", pos + 1)

    return _CodeIndex(
        code=code,
        no_comments=no_comments,
        lines=code.splitlines(),
        no_comment_lines=no_comments.splitlines(),
        line_starts=line_starts,
        in_string=in_string,
        in_comment=in_comment,
        open_to_close=open_to_close,
        enclosing_open=enclosing_open,
        open_positions=open_positions,
    )


def _lang_family_for_extension(suffix: str) -> str:
    low = suffix.lower()
    if low in PYTHON_EXTENSIONS:
        return "python"
    if low in HASH_COMMENT_EXTENSIONS:
        return "hash"
    if low in JS_EXTENSIONS:
        return "js"
    if low in GO_EXTENSIONS:
        return "go"
    if low in SLASH_COMMENT_EXTENSIONS:
        return "slash"
    return "generic"


def _lang_family_for_fence(info: str) -> str:
    token = info.strip().split()[0].lower() if info.strip() else ""
    if token in PYTHON_FENCE_LANGS:
        return "python"
    if token in HASH_FENCE_LANGS:
        return "hash"
    if token in JS_FENCE_LANGS:
        return "js"
    if token in GO_FENCE_LANGS:
        return "go"
    if token in SLASH_FENCE_LANGS:
        return "slash"
    return "generic"


def has_symlink_component(path: Path) -> bool:
    """Return True if `path` itself or any ancestor component is a symlink."""
    if path.is_symlink():
        return True
    if path.is_absolute():
        cur = Path(path.anchor)
        for part in path.parts[1:]:
            cur = cur / part
            # On macOS, /tmp, /var, and /etc are OS root aliases to /private/*.
            if sys.platform == "darwin" and cur.parent == Path("/") and cur.name in {"tmp", "var", "etc"}:
                continue
            if cur.is_symlink():
                return True
        return False

    cur = Path()
    for part in path.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def is_sensitive_path(path: Path) -> bool:
    """Return True for secret/credential files or agent settings*.json.

    Expects an absolute/resolved path so ancestor directories (.claude, .gemini,
    .agents) are always visible even when the caller passed a relative path.
    """
    name = path.name
    lower_name = name.lower()
    if lower_name in SENSITIVE_EXACT_NAMES:
        return True
    for pat in SENSITIVE_ALWAYS_PATTERNS:
        if pat.search(name):
            return True
    # Protect data/config files carrying token/secret/credential/apikey names,
    # without skipping LLM source code (count_tokens.py) or Markdown docs (token-limits.md).
    if path.suffix.lower() in SENSITIVE_DATA_EXTENSIONS:
        if SENSITIVE_DATA_NAME_RE.search(name):
            return True
    # Protect agent settings*.json inside .claude / .gemini / .agents directories.
    if re.match(r"^settings(\..+)?\.json$", lower_name):
        if any(part in AGENT_CONFIG_DIRS for part in path.parts):
            return True
    return False


def is_test_path(rel_path: str) -> bool:
    norm = rel_path.replace(os.sep, "/")
    return bool(TEST_PATH_RE.search(norm))


def _strip_yaml_comment(raw: str) -> str:
    """Strip an unquoted inline YAML `#` comment (YAML 1.2: `#` at start or after whitespace)."""
    quote: str | None = None
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == "#" and (i == 0 or raw[i - 1] in (" ", "\t")):
                return raw[:i].rstrip()
        i += 1
    return raw.rstrip()


def _parse_yaml_scalar(raw_val: str) -> str | None:
    """Parse a YAML 1.2 scalar value, stripping inline comments, unquoting, and normalizing null/~."""
    cleaned = _strip_yaml_comment(raw_val).strip()
    if not cleaned:
        return None
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        inner = cleaned[1:-1]
        return re.sub(r'\\(["\\])', r"\1", inner)
    if len(cleaned) >= 2 and cleaned[0] == "'" and cleaned[-1] == "'":
        return cleaned[1:-1].replace("''", "'")
    if cleaned.lower() == "null" or cleaned == "~":
        return None
    return cleaned


def _find_flow_list_end(text: str) -> int:
    """Find the index of the closing `]` of a YAML flow list outside quotes, or -1."""
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == "]":
                return i
        i += 1
    return -1


def _parse_inline_yaml_list(raw_list: str) -> list[str]:
    """Parse a YAML flow sequence like `[read_file, "write_file", 'edit_file']`."""
    inner = raw_list.strip()
    if inner.startswith("["):
        inner = inner[1:]
    if inner.endswith("]"):
        inner = inner[:-1]
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(inner[i + 1])
                i += 2
                continue
            buf.append(ch)
            if ch == '"':
                quote = None
        elif quote == "'":
            if ch == "'" and i + 1 < n and inner[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            buf.append(ch)
            if ch == "'":
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            parsed = _parse_yaml_scalar("".join(buf))
            if parsed is not None:
                items.append(parsed)
            buf = []
        else:
            buf.append(ch)
        i += 1
    parsed = _parse_yaml_scalar("".join(buf))
    if parsed is not None:
        items.append(parsed)
    return items


def parse_frontmatter(text: str) -> tuple[dict[str, object], int]:
    """Parse YAML frontmatter from Markdown (handles UTF-8 BOM, zero-indent lists, inline comments, and null/~).

    Returns (parsed_dict, body_start_line_1based).
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 1
    end_idx = None
    for idx in range(1, min(len(lines), 300)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, 1

    data: dict[str, object] = {}
    current_list_key: str | None = None
    in_block_scalar = False
    pending_flow_key: str | None = None
    pending_flow_buf: list[str] = []

    for raw in lines[1:end_idx]:
        if pending_flow_key is not None:
            cleaned_part = _strip_yaml_comment(raw).strip()
            if cleaned_part:
                pending_flow_buf.append(cleaned_part)
            joined = " ".join(pending_flow_buf)
            bracket_end = _find_flow_list_end(joined)
            if bracket_end != -1:
                data[pending_flow_key] = _parse_inline_yaml_list(joined[: bracket_end + 1])
                pending_flow_key = None
                pending_flow_buf = []
            continue

        if in_block_scalar:
            if not raw.strip() or raw[0].isspace():
                continue
            in_block_scalar = False

        if not raw.strip() or raw.lstrip().startswith("#"):
            continue

        # YAML 1.2 block sequence items allow zero or more leading spaces under a mapping key.
        m_item = re.match(r"^\s*-\s+(.*)$", raw)
        if current_list_key is not None and m_item:
            parsed_item = _parse_yaml_scalar(m_item.group(1))
            if parsed_item is not None:
                lst = data.setdefault(current_list_key, [])
                if isinstance(lst, list):
                    lst.append(parsed_item)
            continue

        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
        if m:
            key = m.group(1)
            raw_val = m.group(2)
            val = _strip_yaml_comment(raw_val).strip()
            if val == "":
                current_list_key = key
                data[key] = []
            elif re.fullmatch(r"[|>](?:[+-]\d*|\d+[+-]?)?", val):
                current_list_key = None
                in_block_scalar = True
                data[key] = ""
            elif val.startswith("["):
                current_list_key = None
                bracket_end = _find_flow_list_end(val)
                if bracket_end != -1:
                    data[key] = _parse_inline_yaml_list(val[: bracket_end + 1])
                else:
                    pending_flow_key = key
                    pending_flow_buf = [val]
            else:
                current_list_key = None
                data[key] = _parse_yaml_scalar(raw_val)
        else:
            # Continuation of multiline scalar (e.g. description)
            current_list_key = None
    return data, end_idx + 2


def _skill_body_byte_size(text: str, body_start_line: int) -> int:
    """Measure SKILL.md body bytes preserving on-disk CRLF line endings (matching AGY CLI)."""
    if text.startswith("\ufeff"):
        text = text[1:]
    raw_lines = text.splitlines(keepends=True)
    raw_body = "".join(raw_lines[body_start_line - 1 :]).strip()
    return len(raw_body.encode("utf-8"))


def _split_top_level_args(idx: _CodeIndex, start: int, end: int) -> list[str]:
    """Split a balanced call's argument slice into top-level comma-separated strings."""
    args: list[str] = []
    depth = 0
    seg_start = start
    i = start
    while i < end:
        if idx.in_string[i] or idx.in_comment[i]:
            i += 1
            continue
        ch = idx.no_comments[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            args.append(idx.no_comments[seg_start:i].strip())
            seg_start = i + 1
        i += 1
    tail = idx.no_comments[seg_start:end].strip()
    if tail:
        args.append(tail)
    return args


def _find_unsorted_json_dumps_hits(idx: _CodeIndex, base_line: int) -> list[tuple[int, str]]:
    """Find json.dumps(...) calls missing sort_keys=True (multiline & string-aware)."""
    hits: list[tuple[int, str]] = []
    for m in JSON_DUMPS_CALL_RE.finditer(idx.no_comments):
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            continue
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx)
        if close_idx is None:
            # Unbalanced snippet: fall back to end of code.
            close_idx = len(idx.no_comments)
        args = _split_top_level_args(idx, open_idx + 1, close_idx)
        sorted_ok = False
        for arg in args:
            kw = re.match(r"^sort_keys\s*=\s*(.+)$", arg, re.S)
            if kw:
                val = kw.group(1).strip()
                sorted_ok = val not in {"False", "false", "0", "None", "null"}
                break
        if not sorted_ok:
            hits.append((idx.line_of(m.start(), base_line), idx.raw_line_at(m.start())))
    return hits


def _find_trailing_prefill_hits(idx: _CodeIndex, base_line: int) -> list[tuple[int, str]]:
    """Find assistant/model turn objects that are the FINAL element of an array literal.

    Mid-array assistant/model turns (followed by another turn such as a user turn)
    are normal multi-turn history and are NOT flagged.
    """
    hits: list[tuple[int, str]] = []
    n = len(idx.no_comments)
    for m in ROLE_ASSISTANT_MODEL_RE.finditer(idx.no_comments):
        op_pos = m.start(1) if m.group(1) is not None else m.start(2)
        if op_pos < 0 or idx.in_string[op_pos] or idx.in_comment[op_pos]:
            continue
        obj_open = idx.innermost_enclosing(op_pos)
        if obj_open is None or idx.code[obj_open] not in ("{", "("):
            continue
        obj_close = idx.open_to_close.get(obj_open)
        if obj_close is None:
            continue
        parent_open = idx.enclosing_open.get(obj_open)
        if parent_open is None or idx.code[parent_open] != "[":
            continue
        parent_close = idx.open_to_close.get(parent_open)
        if parent_close is None:
            continue

        # Check what follows obj_close inside the enclosing array (ignoring whitespace & comments).
        k = obj_close + 1
        while k < n and idx.no_comments[k].isspace():
            k += 1
        if k < n and idx.no_comments[k] == ",":
            k += 1
            while k < n and idx.no_comments[k].isspace():
                k += 1
        if k == parent_close:
            hits.append((idx.line_of(m.start(), base_line), idx.raw_line_at(m.start())))
    return hits


def _find_multiline_param_hits(
    idx: _CodeIndex,
    base_line: int,
    assign_re: re.Pattern[str],
    dict_inner_re: re.Pattern[str],
    direct_value_re: re.Pattern[str] | None,
    ctor_name_re: re.Pattern[str] | None,
) -> list[tuple[int, str]]:
    """Find dict/constructor/direct assignments matching a target pattern across lines."""
    hits: list[tuple[int, str]] = []
    n = len(idx.no_comments)
    for m in assign_re.finditer(idx.no_comments):
        op_pos = m.start(1)
        if idx.in_string[op_pos] or idx.in_comment[op_pos]:
            continue
        val_start = m.end()
        if val_start >= n:
            continue
        ch = idx.no_comments[val_start]
        matched = False
        if ch == "{":
            close_idx = idx.open_to_close.get(val_start)
            if close_idx is not None:
                block = idx.no_comments[val_start : close_idx + 1]
                if dict_inner_re.search(block):
                    matched = True
        elif direct_value_re is not None and direct_value_re.match(idx.no_comments, val_start):
            matched = True
        else:
            ctor = re.match(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(", idx.no_comments[val_start:])
            if ctor:
                if ctor_name_re is not None and ctor_name_re.search(ctor.group(1)):
                    matched = True
                else:
                    open_paren = val_start + ctor.end() - 1
                    close_paren = idx.open_to_close.get(open_paren)
                    if close_paren is not None:
                        block = idx.no_comments[open_paren : close_paren + 1]
                        if dict_inner_re.search(block):
                            matched = True
        if matched:
            hits.append((idx.line_of(m.start(), base_line), idx.raw_line_at(m.start())))
    return hits


def _scan_code_block(
    rel_str: str,
    code: str,
    base_line: int,
    lang_family: str,
    target: str,
) -> list[SignalHit]:
    """Scan a code file or Markdown fenced code block for API/caching/prefill fossils."""
    idx = _index_code_structure(code, lang_family)
    hits: list[SignalHit] = []
    seen: set[tuple[int, str]] = set()

    def add_hit(lineno: int, signal: str, group: str, fam: str, snippet: str) -> None:
        key = (lineno, signal)
        if key not in seen:
            seen.add(key)
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=lineno,
                    signal=signal,
                    group=group,
                    family=fam,
                    snippet=snippet[:140],
                )
            )

    # Line-level code signals (checked against comment-stripped lines to avoid comment FPs).
    for offset, nc_line in enumerate(idx.no_comment_lines):
        lineno = base_line + offset
        raw_snip = idx.lines[offset].strip() if offset < len(idx.lines) else nc_line.strip()
        for sig_name, group, fam, pat in CODE_SIGNALS:
            if not family_matches_target(fam, target):
                continue
            if pat.search(nc_line):
                add_hit(lineno, sig_name, group, fam, raw_snip)

    # Multiline Gemini minimal thinking_level (including ThinkingLevel.MINIMAL).
    if family_matches_target("gemini", target):
        for m in GEMINI_MINIMAL_THINKING_RE.finditer(idx.no_comments):
            op_pos = m.start(1)
            if idx.in_string[op_pos] or idx.in_comment[op_pos]:
                continue
            add_hit(
                idx.line_of(m.start(), base_line),
                "gemini-minimal-thinking",
                "Group 4 (Gemini)",
                "gemini",
                idx.raw_line_at(m.start()),
            )

    # Multiline Claude thinking: disabled & forced tool_choice.
    if family_matches_target("claude", target):
        for lineno, snip in _find_multiline_param_hits(
            idx,
            base_line,
            THINKING_ASSIGN_RE,
            DISABLED_TYPE_RE,
            re.compile(r"""['"]disabled['"]""", re.IGNORECASE),
            re.compile(r"ThinkingConfigDisabled\b"),
        ):
            add_hit(lineno, "claude-thinking-disabled", "Group 4 (Claude)", "claude", snip)

        for lineno, snip in _find_multiline_param_hits(
            idx,
            base_line,
            TOOL_CHOICE_ASSIGN_RE,
            FORCED_TOOL_TYPE_RE,
            re.compile(r"""['"](?:any|required)['"]""", re.IGNORECASE),
            re.compile(r"ToolChoice(?:Any|Tool)\b"),
        ):
            add_hit(lineno, "claude-forced-tool-choice", "Group 1b/4 (Claude)", "claude", snip)

    # Trailing assistant/model prefill turns (accurate on multiline & nested history arrays).
    if family_matches_target("cross-model", target):
        for lineno, snip in _find_trailing_prefill_hits(idx, base_line):
            add_hit(lineno, "1b-prefill-turn", "Group 1b/4", "cross-model", snip)

        for lineno, snip in _find_unsorted_json_dumps_hits(idx, base_line):
            add_hit(lineno, "4-unsorted-json-dumps", "Group 4 (Caching)", "cross-model", snip)

    return hits


def classify_surface(rel_path: Path, text: str) -> str | None:
    parts = rel_path.parts
    name = rel_path.name
    lower_parts = [p.lower() for p in parts]

    if name == "plugin.json":
        return "manifest"
    if name == "SKILL.md":
        return "skill"
    if name == "agent.md" and "agents" in lower_parts:
        return "subagent"
    if len(parts) >= 2 and lower_parts[-2] == "agents" and rel_path.suffix.lower() == ".md" and name.lower() != "readme.md":
        return "subagent"
    if name in INSTRUCTION_FILENAMES:
        return "instruction"
    if "rules" in lower_parts and rel_path.suffix.lower() == ".md" and name.lower() != "readme.md":
        return "instruction"
    if "references" in lower_parts and rel_path.suffix.lower() == ".md":
        if "skills" in lower_parts or "agents" in lower_parts:
            return "skill_reference"

    suffix = rel_path.suffix.lower()
    if suffix in CODE_EXTENSIONS:
        if suffix == ".py" and WORKFLOW_CALL_RE.search(text):
            return "workflow"
        if CODE_LLM_SURFACE_RE.search(text):
            return "sdk_or_prompt_code"
        return None

    if suffix in TEXT_PROMPT_EXTENSIONS and name.lower() not in {"readme.md", "changelog.md", "contributing.md"}:
        if any(seg in lower_parts for seg in ("prompts", "prompt", "instructions")):
            return "prompt_template"
        if CODE_LLM_SURFACE_RE.search(text) and ("prompt" in name.lower() or suffix in {".prompt", ".jinja", ".j2"}):
            return "prompt_template"
    return None


def family_matches_target(signal_family: str, target: str) -> bool:
    if target in {"auto", "cross-model", "mixed"}:
        return True
    if signal_family == "cross-model":
        return True
    return signal_family == target


def _expand_fenced_block(
    start_line: int,
    lang: str,
    code: str,
    outer_fence_char: str,
    outer_fence_len: int,
    depth: int = 0,
) -> list[tuple[int, str, str]]:
    """Unpack nested CommonMark code fences inside markdown/unlabeled outer fences with exact line offsets."""
    lang_tok = lang.strip().split()[0].lower() if lang.strip() else ""
    if depth >= 3 or not (lang_tok in MARKDOWN_FENCE_LANGS or lang_tok == ""):
        return [(start_line, lang, code)]

    lines = code.splitlines()
    inner_blocks: list[tuple[int, str, str, int, str]] = []
    outer_lines_kept: list[str] = []

    inner_char: str | None = None
    inner_len = 0
    inner_lang = ""
    inner_start = 0
    inner_buf: list[str] = []

    for offset, line in enumerate(lines):
        abs_lineno = start_line + offset
        stripped = line.strip()
        if inner_char is not None:
            if len(stripped) >= inner_len and set(stripped) == {inner_char}:
                inner_blocks.append((inner_start, inner_lang, inner_char, inner_len, "\n".join(inner_buf)))
                inner_char = None
                inner_len = 0
                inner_lang = ""
                inner_buf = []
                outer_lines_kept.append("")
                continue
            inner_buf.append(line)
            outer_lines_kept.append("")
            continue

        m_bt = BACKTICK_FENCE_OPEN_RE.match(line)
        m_tl = None if m_bt else TILDE_FENCE_OPEN_RE.match(line)
        if m_bt and (outer_fence_char != "`" or len(m_bt.group(1)) < outer_fence_len):
            inner_char = "`"
            inner_len = len(m_bt.group(1))
            inner_lang = m_bt.group(2).strip()
            inner_start = abs_lineno + 1
            inner_buf = []
            outer_lines_kept.append("")
            continue
        if m_tl and (outer_fence_char != "~" or len(m_tl.group(1)) < outer_fence_len):
            inner_char = "~"
            inner_len = len(m_tl.group(1))
            inner_lang = m_tl.group(2).strip()
            inner_start = abs_lineno + 1
            inner_buf = []
            outer_lines_kept.append("")
            continue

        outer_lines_kept.append(line)

    if inner_char is not None and inner_buf:
        inner_blocks.append((inner_start, inner_lang, inner_char, inner_len, "\n".join(inner_buf)))

    if not inner_blocks:
        return [(start_line, lang, code)]

    expanded: list[tuple[int, str, str]] = []
    for istart, ilang, ichar, ilen, icode in inner_blocks:
        expanded.extend(_expand_fenced_block(istart, ilang, icode, ichar, ilen, depth + 1))
    if any(ln.strip() for ln in outer_lines_kept):
        expanded.append((start_line, "generic", "\n".join(outer_lines_kept)))
    return expanded


def scan_file_signals(
    rel_str: str,
    category: str,
    text: str,
    body_start_line: int,
    target: str,
    skill_has_refs: bool,
    file_suffix: str = "",
) -> list[SignalHit]:
    hits: list[SignalHit] = []
    clean_text = text[1:] if text.startswith("\ufeff") else text
    lines = clean_text.splitlines()
    is_markdown = category in {"skill", "skill_reference", "subagent", "instruction", "prompt_template"}
    is_code = category in {"sdk_or_prompt_code", "workflow"}

    # Structural bloat & AGY truncation cap heuristics (Group 2).
    if category == "skill":
        body_bytes = _skill_body_byte_size(text, body_start_line)
        if body_bytes > AGY_SKILL_BODY_BYTE_LIMIT:
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=body_start_line,
                    signal="2-skill-exceeds-24kb-cap",
                    group="Group 2 (AGY)",
                    family="cross-model",
                    snippet=f"SKILL.md body is {body_bytes} bytes (exceeds AGY's {AGY_SKILL_BODY_BYTE_LIMIT}-byte load limit; split into references/)",
                )
            )
        elif len(lines) > 300 and not skill_has_refs:
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=1,
                    signal="2-skill-bloat",
                    group="Group 2",
                    family="cross-model",
                    snippet=f"SKILL.md is {len(lines)} lines without sibling references/ progressive disclosure",
                )
            )
    if category == "instruction" and len(lines) > 150:
        hits.append(
            SignalHit(
                file=rel_str,
                line=1,
                signal="2-always-on-bloat",
                group="Group 2",
                family="cross-model",
                snippet=f"Always-on instruction file is {len(lines)} lines (loaded every turn)",
            )
        )

    fence_char: str | None = None
    fence_len = 0
    fence_lang = ""
    fence_start_line = 0
    fence_buf: list[str] = []
    fenced_blocks: list[tuple[int, str, str, int, str]] = []

    caps_lines: list[int] = []
    caps_total = 0

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()

        # CommonMark fenced code block tracking in Markdown bodies.
        if is_markdown and lineno >= body_start_line:
            if fence_char is not None:
                if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                    fenced_blocks.append((fence_start_line, fence_lang, fence_char, fence_len, "\n".join(fence_buf)))
                    fence_char = None
                    fence_len = 0
                    fence_lang = ""
                    fence_buf = []
                    continue
                fence_buf.append(line)
            else:
                m_bt = BACKTICK_FENCE_OPEN_RE.match(line)
                m_tl = None if m_bt else TILDE_FENCE_OPEN_RE.match(line)
                if m_bt:
                    fence_char = "`"
                    fence_len = len(m_bt.group(1))
                    fence_lang = m_bt.group(2).strip()
                    fence_start_line = lineno + 1
                    fence_buf = []
                    continue
                if m_tl:
                    fence_char = "~"
                    fence_len = len(m_tl.group(1))
                    fence_lang = m_tl.group(2).strip()
                    fence_start_line = lineno + 1
                    fence_buf = []
                    continue

        # Retired model IDs apply everywhere (including frontmatter and code fences).
        if RETIRED_GEMINI_ID_RE.search(line) and family_matches_target("gemini", target):
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=lineno,
                    signal="1d-retired-model-id",
                    group="Group 1d (Gemini)",
                    family="gemini",
                    snippet=stripped[:140],
                )
            )
        if RETIRED_CLAUDE_ID_RE.search(line) and family_matches_target("claude", target):
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=lineno,
                    signal="1d-retired-model-id",
                    group="Group 1d (Claude)",
                    family="claude",
                    snippet=stripped[:140],
                )
            )

        # Prose checks (skip frontmatter and fenced code blocks so trigger text & code aren't false positives).
        if is_markdown and lineno >= body_start_line and fence_char is None:
            caps_in_line = len(ALL_CAPS_WORD_RE.findall(line))
            if caps_in_line:
                caps_total += caps_in_line
                caps_lines.append(lineno)

            for sig_name, group, fam, pat in PROSE_SIGNALS:
                if not family_matches_target(fam, target):
                    continue
                if pat.search(line):
                    hits.append(
                        SignalHit(
                            file=rel_str,
                            line=lineno,
                            signal=sig_name,
                            group=group,
                            family=fam,
                            snippet=stripped[:140],
                        )
                    )

    # Flush unclosed fence at EOF so embedded API fossils are still scanned.
    if fence_char is not None and fence_buf:
        fenced_blocks.append((fence_start_line, fence_lang, fence_char, fence_len, "\n".join(fence_buf)))

    # Code & API fossil checks on code/workflow files and Markdown fenced code blocks.
    if is_code:
        hits.extend(
            _scan_code_block(
                rel_str=rel_str,
                code=clean_text,
                base_line=1,
                lang_family=_lang_family_for_extension(file_suffix),
                target=target,
            )
        )
    elif is_markdown and fenced_blocks:
        for block_start, block_lang, block_fence_char, block_fence_len, block_code in fenced_blocks:
            for sub_start, sub_lang, sub_code in _expand_fenced_block(
                block_start, block_lang, block_code, block_fence_char, block_fence_len
            ):
                hits.extend(
                    _scan_code_block(
                        rel_str=rel_str,
                        code=sub_code,
                        base_line=sub_start,
                        lang_family=_lang_family_for_fence(sub_lang),
                        target=target,
                    )
                )

    if is_markdown and caps_total >= 5:
        sample = ", ".join(str(x) for x in caps_lines[:6])
        more = "..." if len(caps_lines) > 6 else ""
        hits.append(
            SignalHit(
                file=rel_str,
                line=caps_lines[0],
                signal="1a-high-caps-density",
                group="Group 1a",
                family="cross-model",
                snippet=f"{caps_total} ALL-CAPS emphasis tokens (MUST/NEVER/ALWAYS/CRITICAL/IMPORTANT) across lines {sample}{more}",
            )
        )

    hits.sort(key=lambda h: (h.line, h.signal, h.group))
    return hits


def resolve_target(requested: str, surfaces: list[SurfaceFile]) -> tuple[str, list[str]]:
    if requested != "auto":
        refs = _references_for(requested, surfaces)
        return requested, refs

    has_agy = any(s.category in {"skill", "skill_reference", "subagent", "instruction", "manifest", "workflow"} for s in surfaces)
    has_unpinned_agy = any(
        s.category in {"skill", "subagent", "instruction"} and not s.pinned_model for s in surfaces
    )
    has_gemini_code = any(s.category in {"sdk_or_prompt_code", "workflow"} and s.gemini_markers for s in surfaces)
    has_claude_code = any(s.category in {"sdk_or_prompt_code", "workflow"} and s.claude_markers for s in surfaces)
    pinned_gemini = any(s.pinned_model and "gemini" in s.pinned_model.lower() for s in surfaces)
    pinned_claude = any(s.pinned_model and "claude" in s.pinned_model.lower() for s in surfaces)

    any_gemini = has_gemini_code or pinned_gemini
    any_claude = has_claude_code or pinned_claude

    if any_gemini and any_claude:
        resolved = "mixed"
    elif has_unpinned_agy and (any_gemini or any_claude):
        resolved = "mixed"
    elif any_gemini:
        resolved = "gemini"
    elif any_claude:
        resolved = "claude"
    elif has_agy:
        resolved = "cross-model"
    else:
        resolved = "cross-model"

    return resolved, _references_for(resolved, surfaces)


def _references_for(resolved: str, surfaces: list[SurfaceFile]) -> list[str]:
    refs: list[str] = ["references/universal-patterns.md"]
    has_agy = any(
        s.category in {"skill", "skill_reference", "subagent", "instruction", "manifest", "workflow"}
        for s in surfaces
    )
    if resolved in {"cross-model", "mixed", "gemini"}:
        refs.append("references/google-gemini.md")
    if resolved in {"cross-model", "mixed", "claude"}:
        refs.append("references/anthropic-claude.md")
    if has_agy or resolved == "cross-model":
        refs.append("references/agy-surfaces.md")
    return refs


def _classify_path_for_dir_file(base: Path, fpath: Path) -> Path:
    """Build a scan-root-scoped path for classify_surface without leaking ancestors above `base`."""
    root_rel = fpath.relative_to(base)
    base_low = base.name.lower()
    parent_low = base.parent.name.lower() if base.parent != base else ""

    if base_low in STRUCTURAL_ROOT_DIRS:
        return Path(base.name) / root_rel
    if base_low == "references":
        if parent_low in {"skills", "agents"}:
            return Path(base.parent.name) / base.name / root_rel
        if len(base.parents) >= 2 and base.parents[1].name.lower() in {"skills", "agents"}:
            return Path(base.parents[1].name) / base.parent.name / base.name / root_rel
    if parent_low in {"skills", "agents"}:
        return Path(base.parent.name) / base.name / root_rel
    return root_rel


PROJECT_BOUNDARY_MARKERS = (
    ".git",
    ".hg",
    ".svn",
    "plugin.json",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
)

MAX_EXPLICIT_ANCESTOR_DEPTH = 4


def _has_project_boundary(directory: Path) -> bool:
    return any(os.path.lexists(directory / marker) for marker in PROJECT_BOUNDARY_MARKERS)


def _classify_path_for_explicit_file(fpath: Path, rel_cwd: Path | None, cwd: Path | None = None) -> Path:
    """Build a bounded classification path for an explicitly passed single file."""
    if rel_cwd is not None and len(rel_cwd.parts) >= 2:
        if cwd is not None:
            return _classify_path_for_dir_file(cwd, fpath)
        return rel_cwd
    name = fpath.name
    parent = fpath.parent
    parent_name = parent.name if parent != fpath else ""
    parent_low = parent_name.lower()
    if name == "agent.md" and len(fpath.parents) >= 2 and fpath.parents[1].name.lower() == "agents":
        return Path(fpath.parents[1].name) / parent_name / name
    if parent_low == "agents":
        return Path(parent_name) / name

    # Walk upward within the enclosing project (bounded depth, stopping at project root markers)
    # so nested files like `.agents/rules/security/auth.md`, `rules/a/b/c.md`, `prompts/v2/sys.md`,
    # or `skills/demo/references/sub/doc.md` classify accurately even when scanned from outside the repo.
    cur = parent
    rel_parts: list[str] = [name]
    for _ in range(MAX_EXPLICIT_ANCESTOR_DEPTH):
        if cur == cur.parent:
            break
        cur_name = cur.name
        cur_low = cur_name.lower()
        rel_parts.append(cur_name)

        if cur_low in {"rules", "prompts", "prompt", "instructions"}:
            return Path(*reversed(rel_parts))
        if cur_low == "references":
            if cur.parent != cur and cur.parent.name.lower() in {"skills", "agents"}:
                return Path(cur.parent.name, *reversed(rel_parts))
            if len(cur.parents) >= 2 and cur.parents[1].name.lower() in {"skills", "agents"}:
                return Path(cur.parents[1].name, cur.parent.name, *reversed(rel_parts))
        if cur_low in AGENT_CONFIG_DIRS or _has_project_boundary(cur):
            break
        cur = cur.parent

    return Path(name)


def iter_candidate_files(
    roots: Iterable[Path],
    include_tests: bool,
    report: ScanReport,
) -> Iterable[tuple[Path, Path, Path, bool]]:
    """Yield (canonical_file_path, display_rel_path, classify_rel_path, explicitly_passed)."""
    cwd = Path.cwd().resolve()
    seen_symlinks: set[str] = set()
    seen_sensitive: set[str] = set()

    def record_symlink(label: str) -> None:
        if label not in seen_symlinks:
            seen_symlinks.add(label)
            report.skipped_symlinks.append(label)

    def record_sensitive(canonical_key: str, label: str) -> None:
        if canonical_key not in seen_sensitive:
            seen_sensitive.add(canonical_key)
            report.skipped_sensitive.append(label)

    for root in roots:
        if has_symlink_component(root):
            record_symlink(str(root))
            continue
        if not root.exists():
            raise FileNotFoundError(f"Path not found: {root}")
        abs_root = root.resolve()
        if abs_root.is_file():
            if is_sensitive_path(abs_root):
                try:
                    srel = str(abs_root.relative_to(cwd))
                except ValueError:
                    srel = str(root)
                record_sensitive(str(abs_root), srel)
                continue
            try:
                rel_cwd: Path | None = abs_root.relative_to(cwd)
            except ValueError:
                rel_cwd = None
            display_rel = rel_cwd if rel_cwd is not None else root
            classify_rel = _classify_path_for_explicit_file(abs_root, rel_cwd, cwd)
            yield abs_root, display_rel, classify_rel, True
            continue

        base = abs_root
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            current = Path(dirpath)
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d in EXCLUDED_DIRS:
                    continue
                dpath = current / d
                if dpath.is_symlink():
                    record_symlink(str(dpath))
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                fpath = current / fname
                if fpath.is_symlink():
                    record_symlink(str(fpath))
                    continue
                if is_sensitive_path(fpath):
                    try:
                        srel = str(fpath.relative_to(cwd))
                    except ValueError:
                        srel = str(fpath)
                    record_sensitive(str(fpath), srel)
                    continue
                try:
                    display_rel = fpath.relative_to(cwd)
                except ValueError:
                    display_rel = fpath.relative_to(base)
                root_rel = fpath.relative_to(base)
                if not include_tests and is_test_path(str(root_rel)):
                    continue
                classify_rel = _classify_path_for_dir_file(base, fpath)
                yield fpath, display_rel, classify_rel, False


def run_scan(
    paths: list[str],
    target: str = "auto",
    include_tests: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> ScanReport:
    roots = [Path(p) for p in (paths or ["."])]
    report = ScanReport(
        roots=[str(r) for r in roots],
        requested_target=target,
        resolved_target=target,
        recommended_references=[],
    )

    loaded: list[tuple[Path, str, str, str, dict[str, object], int, bool, str]] = []
    seen_surface_files: set[Path] = set()
    seen_skipped_other: set[Path] = set()

    def record_skipped_other(canonical_path: Path, label: str) -> None:
        if canonical_path not in seen_skipped_other:
            seen_skipped_other.add(canonical_path)
            report.skipped_other.append(label)

    for fpath, rel, classify_rel, explicit in iter_candidate_files(roots, include_tests, report):
        if fpath in seen_surface_files:
            continue
        try:
            size = fpath.stat().st_size
        except OSError:
            record_skipped_other(fpath, str(rel))
            continue
        if size > max_file_bytes:
            record_skipped_other(fpath, f"{rel} (>{max_file_bytes} bytes)")
            continue
        try:
            raw_bytes = fpath.read_bytes()
        except OSError:
            record_skipped_other(fpath, str(rel))
            continue
        if b"\x00" in raw_bytes[:4096]:
            continue
        text = raw_bytes.decode("utf-8", errors="replace")

        category = classify_surface(classify_rel, text)
        if category is None and explicit:
            category = "sdk_or_prompt_code" if rel.suffix.lower() in CODE_EXTENSIONS else "prompt_template"
        if category is None:
            continue

        seen_surface_files.add(fpath)

        fm, body_start = parse_frontmatter(text) if rel.suffix.lower() == ".md" else ({}, 1)
        raw_model = fm.get("model")
        pinned = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
        raw_name = fm.get("name")
        fm_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        tools = [str(t) for t in fm.get("tools", [])] if isinstance(fm.get("tools"), list) else []

        retired = sorted(
            set(m.group(0) for m in RETIRED_GEMINI_ID_RE.finditer(text))
            | set(m.group(0) for m in RETIRED_CLAUDE_ID_RE.finditer(text))
        )
        active = sorted(
            set(m.group(0) for m in ACTIVE_GEMINI_ID_RE.finditer(text))
            | set(m.group(0) for m in ACTIVE_CLAUDE_ID_RE.finditer(text))
        )
        gemini_hit = bool(GEMINI_MARKER_RE.search(text))
        claude_hit = bool(CLAUDE_MARKER_RE.search(text))

        skill_has_refs = (
            category == "skill"
            and (fpath.parent / "references").is_dir()
            and not (fpath.parent / "references").is_symlink()
        )

        rel_str = rel.as_posix()
        clean_text = text[1:] if text.startswith("\ufeff") else text
        report.surfaces.append(
            SurfaceFile(
                path=rel_str,
                category=category,
                line_count=len(clean_text.splitlines()),
                pinned_model=pinned,
                frontmatter_name=fm_name,
                tools_declared=tools,
                gemini_markers=gemini_hit,
                claude_markers=claude_hit,
                retired_models=retired,
                active_models=active,
            )
        )
        loaded.append((fpath, rel_str, category, text, fm, body_start, skill_has_refs, fpath.suffix))

    resolved, refs = resolve_target(target, report.surfaces)
    report.resolved_target = resolved
    report.recommended_references = refs

    for _fpath, rel_str, category, text, _fm, body_start, skill_has_refs, suffix in loaded:
        report.signals.extend(
            scan_file_signals(
                rel_str=rel_str,
                category=category,
                text=text,
                body_start_line=body_start,
                target=resolved if target == "auto" else target,
                skill_has_refs=skill_has_refs,
                file_suffix=suffix,
            )
        )

    return report


def format_markdown(report: ScanReport) -> str:
    out: list[str] = [
        "# Prompt-Audit Surface Pre-Scan",
        "",
        "> **Note:** Signal hits below are *unverified greppable candidates*. Verify every hit against surrounding context, git provenance, the Keep List, and the recommended reference module(s) before reporting or proposing diffs.",
        "",
        "## Resolved Assumptions",
        f"- **Scanned roots:** `{', '.join(report.roots)}`",
        f"- **Resolved target mode:** `{report.resolved_target}` (requested: `{report.requested_target}`)",
        f"- **Recommended reference modules:** {', '.join(f'`{r}`' for r in report.recommended_references) or '_none_'}",
        f"- **Surfaces discovered:** {len(report.surfaces)}",
        f"- **Candidate signal hits:** {len(report.signals)}",
    ]
    if report.skipped_sensitive:
        out.append(f"- **Skipped sensitive files (never read):** {', '.join(f'`{p}`' for p in report.skipped_sensitive)}")
    if report.skipped_symlinks:
        out.append(f"- **Skipped symlinks (never traversed):** {', '.join(f'`{p}`' for p in report.skipped_symlinks)}")
    if report.skipped_other:
        out.append(f"- **Skipped oversized/unreadable files:** {', '.join(f'`{p}`' for p in report.skipped_other)}")

    out.extend(["", "## Prompt Surface Inventory"])
    if not report.surfaces:
        out.append("_No prompt surfaces discovered._")
    else:
        out.append("| File | Category | Lines | Pinned Model | Detected Models |")
        out.append("|---|---|---:|---|---|")
        for s in report.surfaces:
            models = ", ".join(
                [*(f"{m} (retired)" for m in s.retired_models), *s.active_models]
            ) or "—"
            out.append(
                f"| `{s.path}` | `{s.category}` | {s.line_count} | {s.pinned_model or '—'} | {models} |"
            )

    out.extend(["", "## Candidate Signals"])
    if not report.signals:
        out.append("_No greppable anti-pattern signals detected._")
    else:
        out.append("| Location | Signal | Group | Snippet |")
        out.append("|---|---|---|---|")
        for h in report.signals:
            safe_snip = h.snippet.replace("|", "\\|").replace("`", "'")
            out.append(f"| `{h.file}:{h.line}` | `{h.signal}` | {h.group} | `{safe_snip}` |")

    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inventory prompt surfaces and scan greppable anti-pattern candidates for prompt-audit."
    )
    parser.add_argument("paths", nargs="*", help="Files or directories to scan (default: current directory)")
    parser.add_argument(
        "--target",
        choices=("auto", "cross-model", "gemini", "claude"),
        default="auto",
        help="Target model family filter (default: auto)",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "--include-tests",
        action="store_true",
        help="Include test files when walking directories",
    )
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        help=f"Skip files larger than this many bytes (default: {DEFAULT_MAX_FILE_BYTES})",
    )
    args = parser.parse_args(argv)

    try:
        report = run_scan(
            paths=args.paths,
            target=args.target,
            include_tests=args.include_tests,
            max_file_bytes=args.max_file_bytes,
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(asdict(report), indent=2, sort_keys=True))
    else:
        print(format_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
