#!/usr/bin/env python3
"""Deterministic latency-surface inventory and anti-pattern pre-scanner for latency-optimize.

Stdlib-only helper for Antigravity (AGY) `optimize` / `latency-optimize`.
Discovers LLM application code (Google Gemini 1P and Anthropic Claude 3P) and
Antigravity surfaces (SKILL.md, custom agent.md subagents, AGENTS.md/GEMINI.md/
CLAUDE.md, rules, run_workflow scripts), resolves target provider mode
(cross-model / gemini / claude / mixed), and surfaces greppable & AST-backed
latency candidate hits across Lever Groups L1-L6 with exact `file:line` coordinates.

Security & hygiene invariants:
- Never follows symlinks (rejects symlinked targets, symlinked entries, and
  symlinked ancestor directories without reading or traversing them).
- Never reads non-regular files (FIFOs, sockets, device files).
- Never reads secret-bearing config files (.env*, .mcp.json, agent settings*.json,
  credentials, private keys, secret/token data files).
- Never modifies files on disk and never makes network or paid API calls.
- Emits *candidates* only; verify every hit against context, reference modules,
  and the Do-Not-Regress Guardrails before reporting or proposing diffs.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import json
import os
import re
import stat
import sys
import tokenize
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

DEFAULT_MAX_FILE_BYTES = 512 * 1024
AGY_SKILL_BODY_BYTE_LIMIT = 24000
ALWAYS_ON_LINE_LIMIT = 150
ALWAYS_ON_BYTE_LIMIT = 8000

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
        ".claude.json",
        ".mcp.json",
        "mcp.json",
        "mcp_config.json",
        "mcp-config.json",
        "mcp_servers.json",
        "mcp-servers.json",
        "credentials.json",
        "application_default_credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "auth.json",
        "oauth.json",
        "cookies.txt",
        "kubeconfig",
        ".npmrc",
        ".netrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
    }
)

BACKUP_SUFFIXES = frozenset(
    {
        ".bak",
        ".backup",
        ".orig",
        ".old",
        ".tmp",
        ".save",
        ".swp",
        ".dist",
        ".local",
    }
)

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
        ".key",
        ".pem",
    }
)

SENSITIVE_ALWAYS_PATTERNS = (
    re.compile(r"^\.env", re.IGNORECASE),
    re.compile(r"\.(?:env|secret|cred|token)$", re.IGNORECASE),
    re.compile(r"^\.?mcp(?:[._-][a-z0-9_-]+)*\.(?:json|ya?ml|toml)$", re.IGNORECASE),
    re.compile(r"\.(?:pem|key|p12|pfx|jks|keystore|kdbx|ppk|pkcs8|cer|crt|der|asc|gpg|pgp)$", re.IGNORECASE),
    re.compile(r"^id_(?:rsa|dsa|ecdsa|ed25519)(?:[._-].*)?$", re.IGNORECASE),
    re.compile(
        r"^(?:secret|secrets|credential|credentials|apikey|api_key|api_keys|private_key|private-key|privatekey)(?:\.[^.]+)?$",
        re.IGNORECASE,
    ),
)

SENSITIVE_MULTI_SUFFIX_ENV_RE = re.compile(
    r"\.(?:env|secret|cred|token)(?:\.[a-z0-9_-]+)+$",
    re.IGNORECASE,
)

SENSITIVE_DATA_TOKENS = frozenset(
    {
        "secret",
        "secrets",
        "credential",
        "credentials",
        "creds",
        "cred",
        "token",
        "tokens",
        "apikey",
        "apikeys",
        "privkey",
        "privatekey",
        "keyfile",
        "keystore",
        "password",
        "passwd",
        "passphrase",
        "oauth",
        "htpasswd",
        "kubeconfig",
        "jwt",
        "bearer",
        "adminsdk",
    }
)

SENSITIVE_KEY_MODIFIERS = frozenset(
    {
        "api",
        "private",
        "priv",
        "secret",
        "signing",
        "auth",
        "access",
        "master",
        "client",
        "service",
        "account",
        "gcp",
        "google",
        "gemini",
        "vertex",
        "anthropic",
        "claude",
        "aws",
        "azure",
        "ssh",
        "tls",
        "ssl",
        "rsa",
        "ecdsa",
        "ed25519",
        "hmac",
        "jwt",
        "bearer",
        "encrypt",
        "encryption",
        "decrypt",
        "session",
        "admin",
        "prod",
        "production",
        "live",
        "oauth",
        "cloud",
    }
)

SENSITIVE_DATA_BIGRAMS = frozenset(
    {
        ("service", "account"),
        ("api", "key"),
        ("api", "keys"),
        ("private", "key"),
        ("private", "keys"),
        ("access", "key"),
        ("access", "keys"),
        ("client", "secret"),
        ("auth", "config"),
    }
)

AGENT_CONFIG_SECRET_NAME_RE = re.compile(
    r"^(?:settings.*|.*mcp.*|(?:auth|oauth|cred|creds|credentials|token|tokens|secret|secrets).*)\.(?:json|ya?ml|toml)$",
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
SLASH_FENCE_LANGS = frozenset({"json", "jsonc", "java", "kotlin", "kt", "rust", "rs", "cs", "csharp", "php"})
MARKDOWN_FENCE_LANGS = frozenset({"markdown", "md", "mdx"})
TEXT_PROMPT_EXTENSIONS = frozenset({".md", ".txt", ".prompt", ".jinja", ".j2", ".yaml", ".yml"})

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs|fixtures?)/|(^|/)(test_[^/]+|[^/]+_test\.[^/]+|[^/]+\.(test|spec)\.[^/]+)$",
    re.IGNORECASE,
)

# Provider & schema marker fragments (1P Google Gemini & 3P Anthropic Claude only).
GOOGLE_GENAI_SDK_FRAG = (
    r"google\.generativeai|google\.genai\b|from\s+google\s+import\s+genai|"
    r"@google/genai|@google/generative-ai|google\.golang\.org/genai|GoogleGenAI\("
)
GEMINI_CONFIG_MARKERS_FRAG = (
    r"\b(?:GenerateContentConfig|ThinkingConfig|generationConfig|systemInstruction|"
    r"thinking_config|thinkingConfig|thinking_level|thinkingLevel|"
    r"thinking_budget|thinkingBudget|thinking_summaries|thinkingSummaries|"
    r"cachedContents|cached_content|cachedContent|previous_interaction_id|previousInteractionId|"
    r"thought_signature|thoughtSignature|media_resolution|mediaResolution|"
    r"generate_content_stream|generateContentStream|decisions\.create)\b"
)
CLAUDE_SDK_FRAG = (
    r"\banthropic\b|@anthropic-ai/(?:sdk|vertex-sdk|bedrock-sdk)|"
    r"\b(?:Async)?Anthropic(?:Vertex|Bedrock)?\("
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

CODE_LLM_SURFACE_RE = re.compile(
    r"("
    + GOOGLE_GENAI_SDK_FRAG
    + r"|"
    + CLAUDE_SDK_FRAG
    + r"|"
    + GEMINI_CONFIG_MARKERS_FRAG
    + r"|"
    + CLAUDE_OUTPUT_CONFIG_FRAG
    + r"|budget_tokens|"
    + CLAUDE_CACHE_CONTROL_FRAG
    + r"|"
    + CLAUDE_THINKING_FRAG
    + r"|system_instruction|messages\.create|messages\.stream|interactions\.create|"
    r"generate_content|generateContent|run_workflow|invoke_subagent|define_subagent|"
    r"\bgemini-(?:[1-9]|decision-1)|"
    + CLAUDE_MODEL_PREFIX_FRAG
    + r")",
    re.IGNORECASE,
)

GEMINI_MARKER_RE = re.compile(
    r"("
    + GOOGLE_GENAI_SDK_FRAG
    + r"|"
    + GEMINI_CONFIG_MARKERS_FRAG
    + r"|\bgemini-(?:[1-9][0-9a-zA-Z._-]*|decision-1))",
    re.IGNORECASE,
)

CLAUDE_MARKER_RE = re.compile(
    r"("
    + CLAUDE_SDK_FRAG
    + r"|"
    + CLAUDE_OUTPUT_CONFIG_FRAG
    + r"|budget_tokens|"
    + CLAUDE_CACHE_CONTROL_FRAG
    + r"|"
    + CLAUDE_THINKING_FRAG
    + r"|messages\.create|messages\.stream|"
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
    r"gemini-3\.(?:6|7|8)-flash[a-z0-9._-]*|gemini-3\.[15]-flash-lite[a-z0-9._-]*|"
    r"gemini-3\.8-live[a-z0-9._-]*|gemini-decision-1)\b",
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

FLAGSHIP_GEMINI_RE = re.compile(r"\bgemini-4-carbon\b", re.IGNORECASE)
FLAGSHIP_CLAUDE_RE = re.compile(r"\bclaude-opus-5(?:-5)?\b", re.IGNORECASE)
HIGH_DEFAULT_GEMINI_RE = re.compile(r"\bgemini-4-(?:neon|hydrogen)\b", re.IGNORECASE)

# Canonical AGY run_workflow markers: `phase(...)`, `await parallel(items, fn)`,
# `await pipeline(items, fn)`, `await agent(...)`, `v = agent(...)`, `await call_tool(...)`,
# `await trajectory(...)`, plus defensive support for legacy `with phase/parallel/pipeline(...)`.
WORKFLOW_DIRECT_CALL_RE = re.compile(
    r"(?:"
    r"\bawait\s+(?:parallel|pipeline|agent|call_tool|trajectory)\s*\("
    r"|^\s*(?:async\s+)?with\s+(?:phase|parallel|pipeline)\s*\("
    r"|^\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*=\s*)?agent\s*\("
    r")",
    re.MULTILINE,
)
WORKFLOW_PHASE_CALL_RE = re.compile(r"(?m)^\s*phase\s*\(")
WORKFLOW_PRIMITIVE_CALL_RE = re.compile(r"\b(?:agent|parallel|pipeline|call_tool|trajectory)\s*\(")

BACKTICK_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,})([^`]*)$")
TILDE_FENCE_OPEN_RE = re.compile(r"^\s*(~{3,})([^~]*)$")

# Prose signals (outside frontmatter and code fences).
PROSE_SIGNALS: tuple[tuple[str, str, str, str, str, re.Pattern[str]], ...] = (
    (
        "L3-verbose-cot-scaffold",
        "L3 Output/Thinking",
        "TTLT",
        "Clear Win",
        "cross-model",
        re.compile(
            r"(\bthink step[- ]by[- ]step\b|</?(?:scratchpad|thinking|antThinking)\b|"
            r"\bshow your (?:detailed )?(?:thinking|reasoning|chain[- ]of[- ]thought)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "L2-subagent-serial-dispatch-prose",
        "L2 Loop/AGY",
        "TTLT",
        "Loop/Arch",
        "cross-model",
        re.compile(
            r"\b(?:dispatch|spawn|run|invoke)\b[^\n.]{0,80}\b(?:one at a time|sequentially|one by one)\b|"
            r"\bwait for each (?:subagent|agent|worker) (?:to finish |to complete )?before (?:spawning|dispatching|starting) the next\b",
            re.IGNORECASE,
        ),
    ),
)

# Code signals with anchor group indices whose start position MUST be outside strings & comments.
CODE_SIGNALS: tuple[tuple[str, str, str, str, str, re.Pattern[str], tuple[int, ...]], ...] = (
    (
        "L1-cache-invalidator",
        "L1 Input/Cache",
        "TTFT / Cost",
        "Clear Win",
        "cross-model",
        re.compile(r"\b(?:datetime\s*\.\s*(?:now|utcnow)|Date\s*\.\s*now|time\s*\.\s*time|uuid4|randomUUID)\s*\("),
        (0,),
    ),
    (
        "L1-gemini-explicit-cache",
        "L1 Input/Cache",
        "TTFT / Error",
        "Clear Win",
        "gemini",
        re.compile(
            r"""(?:\b(caches\s*\.\s*create|cachedContents|cached_content|cachedContent)\b|['"](?:cached_content|cachedContent)['"]\s*([:=]))"""
        ),
        (1, 2),
    ),
    (
        "L4-legacy-thinking-budget",
        "L4 Model/Speed",
        "TTFT / Error",
        "Clear Win",
        "gemini",
        re.compile(
            r"""(?:\b(thinking_budget|thinkingBudget)\b|['"](?:thinking_budget|thinkingBudget)['"]\s*([:=]))"""
        ),
        (1, 2),
    ),
    (
        "L4-legacy-thinking-budget",
        "L4 Model/Speed",
        "TTFT / Error",
        "Clear Win",
        "claude",
        re.compile(r"""(?:\b(budget_tokens)\b|['"]budget_tokens['"]\s*([:=]))"""),
        (1, 2),
    ),
    (
        "L3-prefill-or-stop-json",
        "L3 Output/Thinking",
        "TTLT / p99",
        "Clear Win",
        "cross-model",
        re.compile(r"""(?:\b(?:stop_sequences|stopSequences)|['"](?:stop_sequences|stopSequences)['"])\s*([:=])"""),
        (1,),
    ),
    (
        "L3-high-thinking-effort",
        "L3 Output/Thinking",
        "TTFT / TTLT",
        "Quality-Gated",
        "gemini",
        re.compile(
            r"""(?:\b(?:thinking_level|thinkingLevel)|['"](?:thinking_level|thinkingLevel)['"])\s*([:=])\s*(?:[A-Za-z0-9_.]+\.(?:HIGH|XHIGH|high|xhigh)\b|['"](?:high|xhigh)['"])""",
            re.IGNORECASE,
        ),
        (1,),
    ),
    (
        "L3-high-thinking-effort",
        "L3 Output/Thinking",
        "TTFT / TTLT",
        "Quality-Gated",
        "claude",
        re.compile(
            r"""(?:\beffort|['"]effort['"])\s*([:=])\s*['"](?:high|xhigh|max)['"]""",
            re.IGNORECASE,
        ),
        (1,),
    ),
    (
        "L4-flex-tier-check",
        "L4 Model/Speed",
        "TTFT / p99",
        "Clear Win",
        "gemini",
        re.compile(
            r"""(?:\b(?:service_tier|serviceTier)|['"](?:service_tier|serviceTier)['"])\s*([:=])\s*['"]flex['"]""",
            re.IGNORECASE,
        ),
        (1,),
    ),
    (
        "L6-omitted-thinking-display",
        "L6 Streaming/UX",
        "Perceived TTFT",
        "Clear Win",
        "claude",
        re.compile(r"""(?:\bdisplay|['"]display['"])\s*([:=])\s*['"]omitted['"]""", re.IGNORECASE),
        (1,),
    ),
    (
        "L6-omitted-thinking-display",
        "L6 Streaming/UX",
        "Perceived TTFT",
        "Clear Win",
        "gemini",
        re.compile(
            r"""(?:\b(?:thinking_summaries|thinkingSummaries)|['"](?:thinking_summaries|thinkingSummaries)['"])\s*([:=])\s*['"]none['"]""",
            re.IGNORECASE,
        ),
        (1,),
    ),
)

JSON_DUMPS_CALL_RE = re.compile(r"\bjson\s*\.\s*dumps\s*\(")
ROLE_ASSISTANT_MODEL_RE = re.compile(
    r"""(?:['"]role['"]\s*(:)\s*|\brole\s*([:=])\s*)['"](?:assistant|model)['"]""",
    re.IGNORECASE,
)
CLAUDE_CREATE_CALL_RE = re.compile(r"\bmessages\s*\.\s*create\s*\(")
CLAUDE_STREAM_CALL_RE = re.compile(r"\bmessages\s*\.\s*stream\s*\(")
GEMINI_GENERATE_NONSTREAM_RE = re.compile(r"\b(?:models\s*\.\s*generate_content|generateContent)\s*\(")
GEMINI_GENERATE_STREAM_RE = re.compile(r"\b(?:models\s*\.\s*generate_content_stream|generateContentStream)\s*\(")
GEMINI_INTERACTIONS_CALL_RE = re.compile(r"\binteractions\s*\.\s*create\s*\(")
CLIENT_CTOR_CALL_RE = re.compile(
    r"(?:\b(?:Async)?Anthropic(?:Vertex|Bedrock)?|\bgenai\s*\.\s*Client|\bGoogleGenAI)\s*\("
)
MAX_TOKENS_ASSIGN_RE = re.compile(
    r"""(?:\bmax_tokens|\bmax_output_tokens|\bmaxOutputTokens|['"](?:max_tokens|max_output_tokens|maxOutputTokens)['"])\s*([:=])\s*(\d[\d_]*)\b"""
)
STREAM_TRUE_RE = re.compile(r"""(?:\bstream|['"]stream['"])\s*([:=])\s*(?:True|true)\b""")
BACKGROUND_TRUE_RE = re.compile(r"""(?:\bbackground|['"]background['"])\s*([:=])\s*(?:True|true)\b""")
MAX_TOKENS_ZERO_RE = re.compile(r"""(?:\bmax_tokens|['"]max_tokens['"])\s*([:=])\s*0\b""")
EXPLICIT_TIMEOUT_RE = re.compile(
    r"""(?:\b(?:timeout|request_timeout|requestTimeout)|['"](?:timeout|request_timeout|requestTimeout)['"])\s*([:=])\s*(?!None\b|null\b|undefined\b)"""
)
THINKING_LEVEL_ASSIGN_RE = re.compile(
    r"""(?:\b(?:thinking_level|thinkingLevel)|['"](?:thinking_level|thinkingLevel)['"])\s*([:=])"""
)
THINKING_DISABLED_OR_MIN_RE = re.compile(
    r"""(?:['"]type['"]|\btype)\s*([:=])\s*['"]disabled['"]|"""
    r"""(?:\bthinking_level|\bthinkingLevel|['"](?:thinking_level|thinkingLevel)['"])\s*([:=])\s*(?:[A-Za-z0-9_.]+\.MINIMAL\b|['"]minimal['"])|"""
    r"""\b(ThinkingConfigDisabled)\b""",
    re.IGNORECASE,
)
CLAUDE_ADAPTIVE_THINKING_RE = re.compile(
    r"""(?:['"]type['"]|\btype)\s*([:=])\s*['"]adaptive['"]|\b(ThinkingConfigAdaptive)\b""",
    re.IGNORECASE,
)
CLAUDE_VISIBLE_DISPLAY_RE = re.compile(
    r"""(?:\bdisplay|['"]display['"])\s*([:=])\s*['"](?:summarized|updates)['"]""",
    re.IGNORECASE,
)
CLAUDE_EXPLICIT_OMITTED_DISPLAY_RE = re.compile(
    r"""(?:\bdisplay|['"]display['"])\s*([:=])\s*['"]omitted['"]""",
    re.IGNORECASE,
)
CACHE_CONTROL_CODE_RE = re.compile(r"""(?:\b(cache_control)\b|['"]cache_control['"]\s*([:=]))""")
CACHE_WORTHY_CLAUDE_CONTEXT_RE = re.compile(
    r"""(?:\bsystem\s*[:=]|\btools\s*[:=]|['"](?:system|tools)['"]\s*:|\bwhile\b|\bfor\b|history\.append|messages\.append)"""
)
MODEL_LITERAL_ARG_RE = re.compile(r"""(?:\bmodel|['"]model['"])\s*([:=])\s*['"]([^'"\n]+)['"]""")
MODEL_VAR_ARG_RE = re.compile(r"""(?:\bmodel|['"]model['"])\s*([:=])\s*([A-Za-z_$][A-Za-z0-9_$]*)\b""")
CONFIG_VAR_ARG_RE = re.compile(
    r"""(?:\b(?:config|generation_config|generationConfig|thinking_config|thinkingConfig|thinking|http_options|httpOptions|http_client|httpClient|client_options|clientOptions|timeout|request_timeout|requestTimeout|system|tools|messages|cache_control|options|params|kwargs|req|request|payload)|['"](?:config|generation_config|generationConfig|thinking_config|thinkingConfig|thinking|http_options|httpOptions|http_client|httpClient|client_options|clientOptions|timeout|request_timeout|requestTimeout|system|tools|messages|cache_control|options|params|kwargs|req|request|payload)['"])\s*([:=])\s*([A-Za-z_$][A-Za-z0-9_$]*)\b"""
)
SPREAD_VAR_RE = re.compile(r"""(?:\*\*|\.\.\.)([A-Za-z_$][A-Za-z0-9_$]*)\b""")
VAR_ASSIGN_RE = re.compile(
    r"(?m)^([ \t]*)(?:(?:export\s+)?(?:(?:public|private|protected|readonly|static)\s+)*(?:const|let|var)\s+|(?:(?:public|private|protected|readonly|static)\s+)+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::\s*[^=\n;]+)?(?:=|:=)(?![=>])"
)
JS_FOR_LOOP_RE = re.compile(r"\bfor\s*(?:await\s*)?\(")
JS_WHILE_TRUE_RE = re.compile(r"\bwhile\s*\(\s*true\s*\)")
JS_LLM_CALL_RE = re.compile(
    r"\b(?:messages\.(?:create|stream)|models\.generateContent(?:Stream)?|interactions\.create|decisions\.create)\s*\("
)
JS_CONCURRENCY_HINT_RE = re.compile(
    r"\b(?:Promise\.(?:all|allSettled|race)|parallel)\b"
)
JS_BOUND_IDENT_RE = re.compile(
    r"(?:^|_)(?:max_?turns?|maxTurns|turn_?cap|turnCap|turns?|max_?steps?|maxSteps|steps?|"
    r"max_?calls?|maxCalls|call_?count|callCount|max_?iter\w*|maxIter\w*|iters?|iterations?|"
    r"max_?retries|maxRetries|retries|max_?attempts?|maxAttempts?|attempts?|"
    r"deadline|time_?limit|timeLimit|elapsed|budget|remaining|expired|timed_?out|timedOut|aborted)(?:_|$)",
    re.IGNORECASE,
)
JS_CLOCK_CALL_RE = re.compile(r"\b(?:Date\s*\.\s*now|performance\s*\.\s*now)\s*\(")
HISTORY_MUTATION_RE = re.compile(r"\b(?:messages|history|conversation|chat_history)\s*\.\s*(?:append|extend|push)\s*\(")
PLAIN_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
NULLISH_LITERAL_RE = re.compile(r"^(?:None|null|undefined)$")
TIMEOUT_PROP_KEYS = frozenset({"timeout", "request_timeout", "requestTimeout"})
REF_PROP_KEYS = frozenset(
    {
        "config",
        "generation_config",
        "generationConfig",
        "thinking_config",
        "thinkingConfig",
        "thinking",
        "http_options",
        "httpOptions",
        "http_client",
        "httpClient",
        "client_options",
        "clientOptions",
        "timeout",
        "request_timeout",
        "requestTimeout",
        "system",
        "tools",
        "messages",
        "cache_control",
        "options",
        "params",
        "kwargs",
        "req",
        "request",
        "payload",
    }
)
JS_NON_FUNC_KEYWORDS = frozenset({"if", "for", "while", "switch", "with", "else", "do", "try", "finally", "return", "throw"})

PY_CONCURRENCY_TAIL_NAMES = frozenset(
    {
        "gather",
        "create_task",
        "ensure_future",
        "start_soon",
        "parallel",
        "ThreadPoolExecutor",
        "ProcessPoolExecutor",
        "TaskGroup",
        "create_task_group",
        "starmap",
        "apply_async",
        "map_async",
        "as_completed",
    }
)
PY_EXECUTOR_CTX_NAMES = frozenset(
    {
        "parallel",
        "ThreadPoolExecutor",
        "ProcessPoolExecutor",
        "TaskGroup",
        "create_task_group",
        "Pool",
        "ThreadPool",
    }
)
PY_DEADLINE_CTX_NAMES = frozenset({"timeout", "timeout_at", "fail_after", "move_on_after"})
PY_EXECUTOR_VAR_HINTS = frozenset(
    {"executor", "pool", "ex", "tp", "pp", "tpe", "ppe", "thread_pool", "process_pool", "worker_pool"}
)
PY_BOUND_IDENT_RE = re.compile(
    r"(?:^|_)(?:max_?turns?|turn_?cap|max_?steps?|max_?calls?|max_?iter\w*|max_?retries|max_?attempts?|"
    r"turns?|steps?|attempts?|deadline|time_?limit|elapsed|budget|remaining|expired|timed_?out)(?:_|$)",
    re.IGNORECASE,
)


@dataclass
class SurfaceFile:
    path: str
    category: str
    line_count: int
    byte_size: int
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
    metric: str
    tradeoff: str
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
    code_only: str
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
        idx = bisect.bisect_right(self.open_positions, pos) - 1
        while idx >= 0:
            open_pos = self.open_positions[idx]
            close_pos = self.open_to_close.get(open_pos)
            if close_pos is not None and open_pos < pos < close_pos:
                return open_pos
            if close_pos is not None and close_pos <= pos:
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

        if allow_hash and ch == "#":
            if lang_family in {"python", "hash"} or i == 0 or code[i - 1] in " \t\r\n([{:;,":
                j = i
                while j < n and code[j] != "\n":
                    in_comment[j] = 1
                    no_comment_chars[j] = " "
                    j += 1
                i = j
                continue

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

        if allow_js_template and ch == "`":
            in_string[i] = 1
            i = scan_js_template(i + 1)
            continue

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
                quote_str = q_ch * 3 if (q_pos + 2 < n and code[q_pos + 1] == q_ch and code[q_pos + 2] == q_ch) else q_ch
                for k in range(i, q_pos + len(quote_str)):
                    in_string[k] = 1
                i = scan_py_fstring(q_pos + len(quote_str), quote_str, py_is_raw)
                continue

        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            word = code[i:j]
            last_token = "KW_EXPR" if (last_token != "." and word in JS_REGEX_PREFIX_KEYWORDS) else "IDENT"
            last_ident = word
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "._"):
                j += 1
            last_token = "VALUE"
            last_ident = ""
            i = j
            continue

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
                last_token = "COND_CLOSE" if (ch == ")" and paren_is_cond.get(open_i)) else ch
            else:
                last_token = ch
            last_ident = ""
            i += 1
            continue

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
    code_only = "".join(
        " " if ((in_string[k] or in_comment[k]) and ch != "\n") else ch
        for k, ch in enumerate(code)
    )
    line_starts = [0]
    pos = code.find("\n")
    while pos != -1:
        line_starts.append(pos + 1)
        pos = code.find("\n", pos + 1)

    return _CodeIndex(
        code=code,
        no_comments=no_comments,
        code_only=code_only,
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


SENSITIVE_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", "secrets", ".secrets", "credentials", ".credentials"})


def _split_name_tokens(text: str) -> list[str]:
    """Split camelCase, PascalCase, snake_case, kebab-case, and dot-separated names into lowercase tokens."""
    expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return [tok.lower() for tok in re.split(r"[^A-Za-z0-9]+", expanded) if tok]


def _peel_backup_suffixes(name: str) -> str:
    """Strip trailing backup/override suffixes (e.g. `.bak`, `.local`, `.orig`) to expose underlying secret filenames."""
    cur = name
    for _ in range(3):
        dot = cur.rfind(".")
        if dot <= 0:
            break
        ext = cur[dot:].lower()
        if ext in BACKUP_SUFFIXES:
            cur = cur[:dot]
        else:
            break
    return cur


def _is_sensitive_filename(name: str, in_agent_dir: bool) -> bool:
    lower_name = name.lower()
    if lower_name in SENSITIVE_EXACT_NAMES:
        return True
    for pat in SENSITIVE_ALWAYS_PATTERNS:
        if pat.search(name):
            return True
    if in_agent_dir and AGENT_CONFIG_SECRET_NAME_RE.match(lower_name):
        return True
    dot = name.rfind(".")
    suffix = name[dot:].lower() if dot > 0 else ""
    if suffix not in CODE_EXTENSIONS and suffix != ".md":
        if SENSITIVE_MULTI_SUFFIX_ENV_RE.search(name):
            return True
    if suffix in SENSITIVE_DATA_EXTENSIONS:
        stem = name[: -len(suffix)] if suffix else name
        tokens = _split_name_tokens(stem)
        if any(tok in SENSITIVE_DATA_TOKENS for tok in tokens):
            return True
        for i in range(len(tokens) - 1):
            if (tokens[i], tokens[i + 1]) in SENSITIVE_DATA_BIGRAMS:
                return True
        if tokens and ("key" in tokens or "keys" in tokens):
            if len(tokens) == 1 or tokens[-1] in {"key", "keys"}:
                return True
            for i, tok in enumerate(tokens):
                if tok in {"key", "keys"}:
                    prev_tok = tokens[i - 1] if i > 0 else ""
                    next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
                    if prev_tok in SENSITIVE_KEY_MODIFIERS or next_tok in SENSITIVE_KEY_MODIFIERS:
                        return True
    return False


def is_sensitive_path(path: Path) -> bool:
    """Return True for secret/credential/key files, .env*, MCP configs, or agent settings*.json."""
    if any(part.lower() in SENSITIVE_DIRS for part in path.parts[:-1]):
        return True
    in_agent_dir = any(part in AGENT_CONFIG_DIRS for part in path.parts[:-1])
    name = path.name
    if _is_sensitive_filename(name, in_agent_dir):
        return True
    peeled = _peel_backup_suffixes(name)
    if peeled != name and _is_sensitive_filename(peeled, in_agent_dir):
        return True
    return False


def is_test_path(rel_path: str) -> bool:
    norm = rel_path.replace(os.sep, "/")
    return bool(TEST_PATH_RE.search(norm))


def _read_regular_file_bytes(fpath: Path, max_file_bytes: int) -> tuple[bytes | None, str | None]:
    """Read a regular file safely without following symlinks or blocking on FIFOs/devices."""
    try:
        st = os.lstat(fpath)
    except OSError:
        return None, "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return None, "symlink"
    if not stat.S_ISREG(st.st_mode):
        return None, "non-regular file"
    if st.st_size > max_file_bytes:
        return None, f">{max_file_bytes} bytes"

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(fpath, flags)
    except OSError:
        return None, "unreadable"
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None, "non-regular file"
        if fst.st_size > max_file_bytes:
            return None, f">{max_file_bytes} bytes"
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_file_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_file_bytes:
                return None, f">{max_file_bytes} bytes"
            chunks.append(chunk)
        return b"".join(chunks), None
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)


def _strip_yaml_comment(raw: str) -> str:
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
    cleaned = _strip_yaml_comment(raw_val).strip()
    if not cleaned:
        return None
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        return re.sub(r'\\(["\\])', r"\1", cleaned[1:-1])
    if len(cleaned) >= 2 and cleaned[0] == "'" and cleaned[-1] == "'":
        return cleaned[1:-1].replace("''", "'")
    if cleaned.lower() == "null" or cleaned == "~":
        return None
    return cleaned


def _find_flow_list_end(text: str) -> int:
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


def parse_frontmatter(text: str) -> tuple[dict[str, object], dict[str, int], int]:
    """Parse YAML frontmatter from Markdown.

    Returns (parsed_dict, key_lines_1based, body_start_line_1based).
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, {}, 1
    end_idx = None
    for idx in range(1, min(len(lines), 300)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, {}, 1

    data: dict[str, object] = {}
    key_lines: dict[str, int] = {}
    current_list_key: str | None = None
    in_block_scalar = False
    pending_flow_key: str | None = None
    pending_flow_buf: list[str] = []

    for lineno, raw in enumerate(lines[1:end_idx], start=2):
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
            key_lines[key] = lineno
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
            current_list_key = None
    return data, key_lines, end_idx + 2


def _skill_body_byte_size(text: str, body_start_line: int) -> int:
    if text.startswith("\ufeff"):
        text = text[1:]
    raw_lines = text.splitlines(keepends=True)
    raw_body = "".join(raw_lines[body_start_line - 1 :]).strip()
    return len(raw_body.encode("utf-8"))


def _split_top_level_args(idx: _CodeIndex, start: int, end: int) -> list[str]:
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


def _match_anchor_is_code(idx: _CodeIndex, m: re.Match[str], groups: tuple[int, ...], offset: int = 0) -> bool:
    for g in groups:
        if m.group(g) is not None:
            pos = offset + m.start(g)
            if 0 <= pos < len(idx.in_string) and not idx.in_string[pos] and not idx.in_comment[pos]:
                return True
    return False


def _span_matches_code(
    idx: _CodeIndex,
    pat: re.Pattern[str],
    start: int,
    end: int,
    anchor_groups: tuple[int, ...] = (1,),
) -> bool:
    seg = idx.no_comments[start:end]
    for m in pat.finditer(seg):
        if _match_anchor_is_code(idx, m, anchor_groups, offset=start):
            return True
    return False


def _find_unsorted_json_dumps_hits(idx: _CodeIndex, base_line: int) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for m in JSON_DUMPS_CALL_RE.finditer(idx.no_comments):
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            continue
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx, len(idx.no_comments))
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


def _wrap_for_top_level_async(code: str) -> tuple[str, list[int]]:
    """Wrap script lines inside an `async def` preserving 1-based line shift (-1).

    Returns `(wrapped_code, added_indent_per_orig_line)` where each entry is the
    number of ASCII spaces prepended to that original 1-based line.
    """
    lines = code.splitlines(keepends=True)
    if not lines:
        return "async def __agy_workflow__():\n    pass\n", []

    no_indent_lines: set[int] = set()
    future_first_lines: set[int] = set()
    future_cont_lines: set[int] = set()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
        for tok in tokens:
            if tok.type == tokenize.STRING and tok.start[0] < tok.end[0]:
                for ln in range(tok.start[0] + 1, tok.end[0] + 1):
                    no_indent_lines.add(ln)
        # Detect single-line and multiline `from __future__ import (...)` statements.
        i = 0
        n_tok = len(tokens)
        while i + 2 < n_tok:
            t0, t1, t2 = tokens[i], tokens[i + 1], tokens[i + 2]
            if (
                t0.type == tokenize.NAME
                and t0.string == "from"
                and t1.type == tokenize.NAME
                and t1.string == "__future__"
                and t2.type == tokenize.NAME
                and t2.string == "import"
            ):
                start_ln = t0.start[0]
                end_ln = t2.end[0]
                j = i + 3
                while j < n_tok and tokens[j].type not in {tokenize.NEWLINE, tokenize.ENDMARKER}:
                    if tokens[j].type not in {tokenize.NL, tokenize.COMMENT}:
                        end_ln = max(end_ln, tokens[j].end[0])
                    j += 1
                future_first_lines.add(start_ln)
                for ln in range(start_ln + 1, end_ln + 1):
                    future_cont_lines.add(ln)
                i = j + 1
                continue
            i += 1
    except (tokenize.TokenError, IndentationError):
        pass

    out = ["async def __agy_workflow__():\n"]
    added_indents: list[int] = []
    for idx_ln, line in enumerate(lines, start=1):
        if idx_ln in future_first_lines:
            out.append("    pass\n")
            added_indents.append(0)
        elif idx_ln in future_cont_lines:
            out.append("\n")
            added_indents.append(0)
        elif idx_ln in no_indent_lines or not line.strip():
            out.append(line if line.endswith("\n") else line + "\n")
            added_indents.append(0)
        elif re.match(r"^\s*from\s+__future__\s+import\b", line):
            out.append("    pass\n")
            added_indents.append(0)
        else:
            out.append("    " + (line if line.endswith("\n") else line + "\n"))
            added_indents.append(4)
    return "".join(out), added_indents


def _parse_python_ast_tolerant(code: str) -> tuple[ast.Module | None, int, list[int]]:
    """Parse Python code, transparently handling AGY `run_workflow` top-level `await`/`async`."""
    try:
        return ast.parse(code), 0, []
    except SyntaxError:
        if "await" not in code and "async " not in code:
            return None, 0, []
        wrapped, added_indents = _wrap_for_top_level_async(code)
        try:
            return ast.parse(wrapped), -1, added_indents
        except SyntaxError:
            return None, 0, []


def _utf8_col_to_char_col(line_str: str, byte_col: int) -> int:
    """Convert a Python AST UTF-8 byte column offset to a Unicode `str` char index on `line_str`."""
    if byte_col <= 0:
        return 0
    line_bytes = line_str.encode("utf-8")
    if byte_col >= len(line_bytes):
        return len(line_str)
    return len(line_bytes[:byte_col].decode("utf-8", errors="replace"))


def _ast_pos_to_char_offset(
    lineno: int,
    byte_col: int,
    idx: _CodeIndex,
    line_shift: int,
    added_indents: list[int],
) -> int:
    """Map an AST `(lineno, utf8_byte_col)` to an exact character offset in `idx.code`."""
    adj = lineno + line_shift
    num_lines = len(idx.line_starts)
    if adj < 1:
        return 0
    if adj > num_lines:
        return len(idx.code)
    orig_line = idx.lines[adj - 1] if (adj - 1) < len(idx.lines) else ""
    indent_sub = added_indents[adj - 1] if (line_shift == -1 and 0 <= adj - 1 < len(added_indents)) else 0
    char_col = _utf8_col_to_char_col(orig_line, max(0, byte_col - indent_sub))
    return min(len(idx.code), idx.line_starts[adj - 1] + char_col)


def _ast_node_char_span(
    node: ast.AST,
    idx: _CodeIndex,
    line_shift: int,
    added_indents: list[int],
) -> tuple[int, int] | None:
    lineno = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    if lineno is None or col is None or end_lineno is None or end_col is None:
        return None
    s_off = _ast_pos_to_char_offset(lineno, col, idx, line_shift, added_indents)
    e_off = _ast_pos_to_char_offset(end_lineno, end_col, idx, line_shift, added_indents)
    return (s_off, max(s_off, e_off))


def _mask_python_docstrings(
    code: str,
    idx: _CodeIndex,
    parsed: tuple[ast.Module | None, int, list[int]] | None = None,
) -> str:
    """Return a copy of `idx.no_comments` with Python docstring literals replaced by spaces."""
    tree, line_shift, added_indents = parsed if parsed is not None else _parse_python_ast_tolerant(code)
    if tree is None:
        return idx.no_comments
    chars = list(idx.no_comments)
    n = len(chars)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.body:
                continue
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                span = _ast_node_char_span(first, idx, line_shift, added_indents)
                if span is None:
                    continue
                s_off, e_off = span
                for k in range(max(0, s_off), min(n, e_off)):
                    if chars[k] != "\n":
                        chars[k] = " "
    return "".join(chars)


@dataclass
class _Scope:
    start: int
    end: int
    is_function: bool = False
    is_class: bool = False
    params: frozenset[str] = frozenset()
    parent: _Scope | None = None
    children: list[_Scope] = field(default_factory=list)
    assigns: dict[str, list[tuple[int, int, int]]] = field(default_factory=dict)


class _ScopeResolver:
    """Lexical scope & variable resolver for Python (AST-backed) and JS/TS (brace/param tree)."""

    def __init__(self, root: _Scope) -> None:
        self.root = root

    def innermost_scope(self, pos: int) -> _Scope:
        cur = self.root
        while True:
            nxt: _Scope | None = None
            for child in cur.children:
                if child.start <= pos <= child.end:
                    nxt = child
                    break
            if nxt is None:
                return cur
            cur = nxt

    def enclosing_function_scope(self, pos: int) -> _Scope:
        cur: _Scope | None = self.innermost_scope(pos)
        while cur is not None:
            if cur.is_function:
                return cur
            cur = cur.parent
        return self.root

    def enclosing_function_span(self, pos: int) -> tuple[int, int]:
        sc = self.enclosing_function_scope(pos)
        return sc.start, sc.end

    def own_function_ranges(self, pos: int) -> list[tuple[int, int]]:
        """Return character spans belonging to the enclosing function (or module top level), excluding nested defs/classes."""
        fn = self.enclosing_function_scope(pos)
        excluded: list[tuple[int, int]] = []

        def collect_nested(sc: _Scope) -> None:
            for ch in sc.children:
                if ch.is_function or ch.is_class:
                    excluded.append((ch.start, ch.end))
                else:
                    collect_nested(ch)

        collect_nested(fn)
        if not excluded:
            return [(fn.start, fn.end)]
        excluded.sort()
        ranges: list[tuple[int, int]] = []
        cursor = fn.start
        for es, ee in excluded:
            if es > cursor:
                ranges.append((cursor, min(es, fn.end)))
            cursor = max(cursor, ee)
        if cursor < fn.end:
            ranges.append((cursor, fn.end))
        return ranges

    def resolve(self, var_name: str, call_pos: int) -> tuple[int, int] | None:
        cur: _Scope | None = self.innermost_scope(call_pos)
        passed_function = False
        while cur is not None:
            # Python and JS/TS class-body fields are not bare lexical variables inside methods.
            if not (cur.is_class and passed_function):
                cands = cur.assigns.get(var_name)
                if cands:
                    for pos, rs, re_ in reversed(cands):
                        if pos < call_pos:
                            if rs < 0:
                                return None
                            return rs, re_
                if var_name in cur.params:
                    return None
                if cur.parent is None and cands:
                    # Module-level constant declared later in file.
                    if cands[0][1] < 0:
                        return None
                    return cands[0][1], cands[0][2]
            if cur.is_function:
                passed_function = True
            cur = cur.parent
        return None


def _python_arg_names(args: ast.arguments) -> frozenset[str]:
    names: set[str] = set()
    for a in (*getattr(args, "posonlyargs", ()), *args.args, *args.kwonlyargs):
        names.add(a.arg)
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return frozenset(names)


def _build_python_scope_resolver(
    idx: _CodeIndex,
    tree: ast.Module,
    line_shift: int,
    added_indents: list[int],
) -> _ScopeResolver:
    root = _Scope(start=0, end=len(idx.code), is_function=False)

    def record_opaque_target(scope: _Scope, target: ast.AST) -> None:
        for sub in ast.walk(target):
            if isinstance(sub, ast.Name):
                t_span = _ast_node_char_span(sub, idx, line_shift, added_indents)
                if t_span is not None:
                    scope.assigns.setdefault(sub.id, []).append((t_span[0], -1, -1))

    def record_assign(scope: _Scope, target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, ast.Name):
            t_span = _ast_node_char_span(target, idx, line_shift, added_indents)
            v_span = _ast_node_char_span(value, idx, line_shift, added_indents)
            if t_span is not None and v_span is not None:
                scope.assigns.setdefault(target.id, []).append((t_span[0], v_span[0], v_span[1]))
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            if (
                isinstance(value, (ast.Tuple, ast.List))
                and len(target.elts) == len(value.elts)
                and not any(isinstance(el, ast.Starred) for el in target.elts)
                and not any(isinstance(el, ast.Starred) for el in value.elts)
            ):
                for t_el, v_el in zip(target.elts, value.elts):
                    record_assign(scope, t_el, v_el)
                return
            record_opaque_target(scope, target)

    def populate_scope(nodes: Iterable[ast.AST], scope: _Scope) -> None:
        stack: list[ast.AST] = list(reversed(list(nodes)))
        while stack:
            child = stack.pop()
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = _ast_node_char_span(child, idx, line_shift, added_indents)
                if span is not None:
                    child_scope = _Scope(
                        start=span[0],
                        end=span[1],
                        is_function=True,
                        params=_python_arg_names(child.args),
                        parent=scope,
                    )
                    scope.children.append(child_scope)
                    populate_scope(child.body, child_scope)
                continue
            if isinstance(child, ast.ClassDef):
                span = _ast_node_char_span(child, idx, line_shift, added_indents)
                if span is not None:
                    child_scope = _Scope(
                        start=span[0],
                        end=span[1],
                        is_function=False,
                        is_class=True,
                        parent=scope,
                    )
                    scope.children.append(child_scope)
                    populate_scope(child.body, child_scope)
                continue
            if isinstance(child, ast.Lambda):
                span = _ast_node_char_span(child, idx, line_shift, added_indents)
                if span is not None:
                    child_scope = _Scope(
                        start=span[0],
                        end=span[1],
                        is_function=True,
                        params=_python_arg_names(child.args),
                        parent=scope,
                    )
                    scope.children.append(child_scope)
                    populate_scope([child.body], child_scope)
                continue
            if isinstance(child, ast.ExceptHandler):
                span = _ast_node_char_span(child, idx, line_shift, added_indents)
                if span is not None and child.name:
                    child_scope = _Scope(
                        start=span[0],
                        end=span[1],
                        is_function=False,
                        params=frozenset({child.name}),
                        parent=scope,
                    )
                    scope.children.append(child_scope)
                    populate_scope(child.body, child_scope)
                    continue
            if isinstance(child, ast.Assign):
                for tgt in child.targets:
                    record_assign(scope, tgt, child.value)
            elif isinstance(child, ast.AnnAssign) and child.value is not None:
                record_assign(scope, child.target, child.value)
            elif isinstance(child, ast.NamedExpr):
                record_assign(scope, child.target, child.value)
            elif isinstance(child, (ast.For, ast.AsyncFor)):
                record_opaque_target(scope, child.target)
            elif isinstance(child, (ast.With, ast.AsyncWith)):
                for item in child.items:
                    if item.optional_vars is not None:
                        record_opaque_target(scope, item.optional_vars)
            for grand in reversed(list(ast.iter_child_nodes(child))):
                stack.append(grand)

    top_nodes: list[ast.AST]
    if line_shift == -1 and len(tree.body) == 1 and isinstance(tree.body[0], ast.AsyncFunctionDef):
        top_nodes = list(tree.body[0].body)
    else:
        top_nodes = list(tree.body)
    populate_scope(top_nodes, root)

    def sort_scopes(sc: _Scope) -> None:
        sc.children.sort(key=lambda c: c.start)
        for vlist in sc.assigns.values():
            vlist.sort(key=lambda item: item[0])
        for c in sc.children:
            sort_scopes(c)

    sort_scopes(root)
    return _ScopeResolver(root)


def _extract_js_destructured_bindings(raw_pattern: str) -> list[tuple[str, str | None]]:
    """Extract `(local_name, source_prop_key_or_None)` bindings from JS/TS `{ ... }` or `[ ... ]` patterns."""
    pat = raw_pattern.strip()
    if len(pat) < 2 or pat[0] not in "{[":
        return []
    is_obj = pat[0] == "{"
    inner = pat[1:-1]
    parts: list[str] = []
    depth = 0
    cur_start = 0
    for i, ch in enumerate(inner):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(inner[cur_start:i])
            cur_start = i + 1
    parts.append(inner[cur_start:])

    out: list[tuple[str, str | None]] = []
    for part in parts:
        p = part.strip()
        if not p:
            continue
        if p.startswith("..."):
            ident = p[3:].strip()
            if PLAIN_IDENT_RE.match(ident):
                out.append((ident, None))
            continue
        # Strip default value `= ...` at depth 0.
        d = 0
        eq_i = -1
        for i, ch in enumerate(p):
            if ch in "([{<":
                d += 1
            elif ch in ")]}>":
                d = max(0, d - 1)
            elif d == 0 and ch == "=":
                eq_i = i
                break
        if eq_i != -1:
            p = p[:eq_i].strip()
        if not p:
            continue
        if is_obj:
            # Find top-level `:` separating property key and target binding.
            d = 0
            col_i = -1
            for i, ch in enumerate(p):
                if ch in "([{<":
                    d += 1
                elif ch in ")]}>":
                    d = max(0, d - 1)
                elif d == 0 and ch == ":":
                    col_i = i
                    break
            if col_i != -1:
                prop_key = _unquote_prop_key(p[:col_i])
                rhs = p[col_i + 1 :].strip()
                if PLAIN_IDENT_RE.match(rhs):
                    out.append((rhs, prop_key or None))
                elif rhs.startswith("{") or rhs.startswith("["):
                    out.extend((nm, None) for nm, _ in _extract_js_destructured_bindings(rhs))
            elif PLAIN_IDENT_RE.match(p):
                out.append((p, p))
        else:
            if PLAIN_IDENT_RE.match(p):
                out.append((p, None))
            elif p.startswith("{") or p.startswith("["):
                out.extend((nm, None) for nm, _ in _extract_js_destructured_bindings(p))
    return out


def _extract_js_param_names(idx: _CodeIndex, start: int, end: int) -> frozenset[str]:
    """Extract parameter identifiers from a JS/TS parameter list `(start, end)`."""
    names: set[str] = set()
    seg = idx.code_only[start:end]
    parts: list[str] = []
    depth = 0
    cur_start = 0
    for i, ch in enumerate(seg):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(seg[cur_start:i])
            cur_start = i + 1
    parts.append(seg[cur_start:])

    for part in parts:
        p = part.strip()
        if not p:
            continue
        p = re.sub(r"^(?:(?:public|private|protected|readonly)\s+)+", "", p)
        if p.startswith("..."):
            p = p[3:].strip()
        d = 0
        cut = len(p)
        for i, ch in enumerate(p):
            if ch in "([{<":
                d += 1
            elif ch in ")]}>":
                d = max(0, d - 1)
            elif d == 0 and ch in ":=":
                cut = i
                break
        lhs = p[:cut].strip().rstrip("?").strip()
        if PLAIN_IDENT_RE.match(lhs):
            names.add(lhs)
        elif lhs.startswith("{") or lhs.startswith("["):
            for nm, _ in _extract_js_destructured_bindings(lhs):
                names.add(nm)
    return frozenset(names)


def _find_paren_close_before_optional_ts_return_type(
    code: str,
    p: int,
    require_nonempty_type: bool = True,
) -> int | None:
    """Return index of `)` immediately at `p`, or before a non-empty TS return type `: ReturnType` ending at `p`."""
    if p < 0:
        return None
    if code[p] == ")":
        return p
    k = p
    angle_d = 0
    paren_d = 0
    brack_d = 0
    brace_d = 0
    while k >= 0:
        c = code[k]
        if c == ">":
            if k > 0 and code[k - 1] == "=" and angle_d == 0 and paren_d == 0 and brack_d == 0 and brace_d == 0:
                break
            angle_d += 1
        elif c == "<" and angle_d > 0:
            angle_d -= 1
        elif c == ")":
            paren_d += 1
        elif c == "(" and paren_d > 0:
            paren_d -= 1
        elif c == "]":
            brack_d += 1
        elif c == "[" and brack_d > 0:
            brack_d -= 1
        elif c == "}":
            brace_d += 1
        elif c == "{" and brace_d > 0:
            brace_d -= 1
        elif angle_d == 0 and paren_d == 0 and brack_d == 0 and brace_d == 0:
            if c == ":":
                # A TS return type `: RetType` must have non-empty type tokens (`k < p`); bare `): {` is a ternary.
                if require_nonempty_type and k == p:
                    return None
                q = k - 1
                while q >= 0 and code[q].isspace():
                    q -= 1
                if q >= 0 and code[q] == ")":
                    return q
                return None
            if c in ";{}=":
                return None
        k -= 1
    return None


def _extract_js_arrow_params(
    idx: _CodeIndex,
    arrow_pos: int,
    close_to_open: dict[int, int],
) -> frozenset[str]:
    """Extract parameter names before `=>` at `arrow_pos` (handles `(...) =>`, `(...): Ret =>`, and `ident =>`)."""
    code = idx.code_only
    q = arrow_pos - 1
    while q >= 0 and code[q].isspace():
        q -= 1
    if q < 0:
        return frozenset()
    paren_close = _find_paren_close_before_optional_ts_return_type(code, q, require_nonempty_type=True)
    if paren_close is not None:
        paren_open = close_to_open.get(paren_close)
        if paren_open is not None:
            return _extract_js_param_names(idx, paren_open + 1, paren_close)
        return frozenset()
    if code[q].isalnum() or code[q] in "_$":
        s = q
        while s >= 0 and (code[s].isalnum() or code[s] in "_$"):
            s -= 1
        ident = code[s + 1 : q + 1]
        if PLAIN_IDENT_RE.match(ident):
            return frozenset({ident})
    return frozenset()


def _extract_js_for_header_vars(idx: _CodeIndex, paren_open: int, paren_close: int) -> frozenset[str]:
    """Extract loop variable bindings from `for (const x of ...)` / `for (const { x } of ...)` / `for (let i = 0; ...)`."""
    seg = idx.code_only[paren_open + 1 : paren_close].strip()
    m = re.match(r"^(?:const|let|var)\s+(.+)", seg, re.S)
    if not m:
        return frozenset()
    rest = m.group(1).strip()
    if rest.startswith("{") or rest.startswith("["):
        open_ch = rest[0]
        close_ch = "}" if open_ch == "{" else "]"
        d = 0
        for i, ch in enumerate(rest):
            if ch == open_ch:
                d += 1
            elif ch == close_ch:
                d -= 1
                if d == 0:
                    return frozenset(nm for nm, _ in _extract_js_destructured_bindings(rest[: i + 1]))
        return frozenset()
    im = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\b", rest)
    return frozenset({im.group(1)}) if im else frozenset()


def _is_js_class_block_header(code: str, p: int) -> bool:
    """Return True if `{` immediately after `p` opens a JS/TS `class ... {` body."""
    # Walk backward over class name, generic params `<...>`, `extends ...`, `implements ...` until statement boundary.
    k = p
    angle_d = 0
    paren_d = 0
    while k >= 0:
        c = code[k]
        if c == ">":
            angle_d += 1
        elif c == "<" and angle_d > 0:
            angle_d -= 1
        elif c == ")":
            paren_d += 1
        elif c == "(" and paren_d > 0:
            paren_d -= 1
        elif angle_d == 0 and paren_d == 0:
            if c in ";{}=":
                break
            if c.isalnum() or c in "_$":
                s = k
                while s >= 0 and (code[s].isalnum() or code[s] in "_$"):
                    s -= 1
                word = code[s + 1 : k + 1]
                prev_non_ws = s
                while prev_non_ws >= 0 and code[prev_non_ws].isspace():
                    prev_non_ws -= 1
                if word == "class" and (prev_non_ws < 0 or code[prev_non_ws] != "."):
                    return True
                k = s
                continue
        k -= 1
    return False


def _detect_js_block_header(
    idx: _CodeIndex,
    brace_open: int,
    close_to_open: dict[int, int],
) -> tuple[bool, bool, frozenset[str]]:
    """Return `(is_function_body, is_class_body, param_names)` for a `{` block in JS/TS."""
    code = idx.code_only
    p = brace_open - 1
    while p >= 0 and code[p].isspace():
        p -= 1
    if p < 0:
        return False, False, frozenset()

    # Arrow function: `(...) [: RetType] => {` or `ident => {`
    if p >= 1 and code[p - 1 : p + 1] == "=>":
        return True, False, _extract_js_arrow_params(idx, p - 1, close_to_open)

    # Class declaration/expression: `class [Name] [extends ...] [implements ...] {`
    if _is_js_class_block_header(code, p):
        return False, True, frozenset()

    # Function, method, `catch`, or `for` header: `name(...) [: ReturnType] {`
    paren_close = _find_paren_close_before_optional_ts_return_type(code, p, require_nonempty_type=True)
    if paren_close is None:
        return False, False, frozenset()
    paren_open = close_to_open.get(paren_close)
    if paren_open is None:
        return False, False, frozenset()

    # Skip optional TS generic params `<T>` immediately before `(`.
    w_end = paren_open - 1
    while w_end >= 0 and code[w_end].isspace():
        w_end -= 1
    if w_end >= 0 and code[w_end] == ">":
        depth = 1
        k = w_end - 1
        while k >= 0 and depth > 0:
            if code[k] == ">":
                depth += 1
            elif code[k] == "<":
                depth -= 1
            k -= 1
        w_end = k
        while w_end >= 0 and code[w_end].isspace():
            w_end -= 1

    w_start = w_end
    while w_start >= 0 and (code[w_start].isalnum() or code[w_start] in "_$"):
        w_start -= 1
    word = code[w_start + 1 : w_end + 1]
    if word == "catch":
        return False, False, _extract_js_param_names(idx, paren_open + 1, paren_close)
    if word == "for" or (word == "await" and code[: max(0, w_start + 1)].rstrip().endswith("for")):
        return False, False, _extract_js_for_header_vars(idx, paren_open, paren_close)
    if word in JS_NON_FUNC_KEYWORDS:
        return False, False, frozenset()
    return True, False, _extract_js_param_names(idx, paren_open + 1, paren_close)


def _find_js_arrow_expr_end(idx: _CodeIndex, start: int) -> int:
    """Find the end offset of a JS/TS expression-body arrow function starting at `start`."""
    code = idx.code_only
    n = len(code)
    i = start
    while i < n:
        ch = code[i]
        if ch in "([{":
            cl = idx.open_to_close.get(i)
            if cl is not None and cl > i:
                i = cl + 1
                continue
        if ch in ";,)]}":
            return i
        if ch == "\n":
            j = i + 1
            while j < n and code[j] in " \t":
                j += 1
            if j < n and code[j] in ".?:+-*/&|":
                i = j
                continue
            return i
        i += 1
    return n


JS_DESTRUCT_DECL_RE = re.compile(r"\b(?:const|let|var)\s*([{\[])")


def _build_lexical_scope_resolver(idx: _CodeIndex, lang_family: str) -> _ScopeResolver:
    """Build lexical brace/arrow/param scope resolver for JS/TS (and non-AST fallback)."""
    n = len(idx.code)
    root = _Scope(start=0, end=n, is_function=False)
    close_to_open = {v: k for k, v in idx.open_to_close.items()}

    if lang_family == "js":
        raw_scopes: list[tuple[int, int, bool, bool, frozenset[str]]] = []
        for open_pos in idx.open_positions:
            if idx.code[open_pos] != "{":
                continue
            close_pos = idx.open_to_close.get(open_pos)
            if close_pos is None:
                continue
            is_fn, is_cls, params = _detect_js_block_header(idx, open_pos, close_to_open)
            raw_scopes.append((open_pos, close_pos, is_fn, is_cls, params))

        # Expression-body arrow functions: `(config: any) => expr` / `config => expr`.
        code_only = idx.code_only
        pos = code_only.find("=>")
        while pos != -1:
            j = pos + 2
            while j < n and code_only[j].isspace():
                j += 1
            if j < n and code_only[j] != "{":
                expr_end = _find_js_arrow_expr_end(idx, j)
                if expr_end > j:
                    params = _extract_js_arrow_params(idx, pos, close_to_open)
                    raw_scopes.append((j, expr_end, True, False, params))
            pos = code_only.find("=>", pos + 2)

        raw_scopes.sort(key=lambda item: (item[0], -item[1]))
        scope_stack: list[_Scope] = [root]
        for s_start, s_end, is_fn, is_cls, params in raw_scopes:
            while len(scope_stack) > 1 and not (scope_stack[-1].start <= s_start and s_end <= scope_stack[-1].end):
                scope_stack.pop()
            parent = scope_stack[-1]
            # Avoid duplicate identical-span scopes.
            if parent.start == s_start and parent.end == s_end:
                continue
            sc = _Scope(start=s_start, end=s_end, is_function=is_fn, is_class=is_cls, params=params, parent=parent)
            parent.children.append(sc)
            scope_stack.append(sc)

    resolver = _ScopeResolver(root)

    for m in VAR_ASSIGN_RE.finditer(idx.code_only):
        name_pos = m.start(2)
        if idx.in_string[name_pos] or idx.in_comment[name_pos]:
            continue
        enc = idx.innermost_enclosing(name_pos)
        if lang_family == "python":
            if enc is not None:
                continue
        else:
            if enc is not None and idx.code[enc] != "{":
                continue
        var_name = m.group(2)
        rhs_start = m.end()
        i = rhs_start
        while i < n and idx.no_comments[i] in " \t":
            i += 1
        if i < n and idx.no_comments[i] == "\n":
            j = i + 1
            while j < n and idx.no_comments[j] in " \t":
                j += 1
            if j < n and idx.no_comments[j] in "([{":
                i = j
        while i < n:
            if idx.in_string[i] or idx.in_comment[i]:
                i += 1
                continue
            ch = idx.no_comments[i]
            if ch in "([{":
                close_i = idx.open_to_close.get(i)
                if close_i is not None and close_i > i:
                    i = close_i + 1
                    continue
            if ch in "\n;":
                break
            i += 1
        target_scope = resolver.innermost_scope(name_pos)
        target_scope.assigns.setdefault(var_name, []).append((name_pos, rhs_start, i))

    # JS/TS destructuring declarations: `const { config } = req;`, `const [cfg] = arr;`.
    if lang_family == "js":
        for dm in JS_DESTRUCT_DECL_RE.finditer(idx.code_only):
            pat_open = dm.start(1)
            enc = idx.innermost_enclosing(dm.start())
            if enc is not None and idx.code[enc] != "{":
                continue
            pat_close = idx.open_to_close.get(pat_open)
            if pat_close is None:
                continue
            # Find `=` after optional TS type annotation `: ...`.
            k = pat_close + 1
            depth = 0
            eq_pos = -1
            while k < n:
                c = idx.code_only[k]
                if c in "([{<":
                    depth += 1
                elif c in ")]}>":
                    depth = max(0, depth - 1)
                elif depth == 0:
                    if c == "=" and (k + 1 >= n or idx.code_only[k + 1] not in "=>"):
                        eq_pos = k
                        break
                    if c in ";\n":
                        break
                k += 1
            if eq_pos == -1:
                continue
            rhs_start = eq_pos + 1
            r_end = rhs_start
            while r_end < n:
                if idx.in_string[r_end] or idx.in_comment[r_end]:
                    r_end += 1
                    continue
                ch = idx.no_comments[r_end]
                if ch in "([{":
                    cl = idx.open_to_close.get(r_end)
                    if cl is not None and cl > r_end:
                        r_end = cl + 1
                        continue
                if ch in "\n;":
                    break
                r_end += 1
            rhs_ident = idx.code_only[rhs_start:r_end].strip()
            src_bindings: dict[str, list[tuple[int, int, str | None]]] = {}
            if PLAIN_IDENT_RE.match(rhs_ident):
                res = resolver.resolve(rhs_ident, dm.start())
                if res is not None:
                    ts, te = res
                    while ts < te and idx.no_comments[ts].isspace():
                        ts += 1
                    while te > ts and idx.no_comments[te - 1].isspace():
                        te -= 1
                    if ts < n and idx.code[ts] == "{" and idx.open_to_close.get(ts) == te - 1:
                        src_bindings, _ = _extract_object_bindings(idx, ts, te - 1, lang_family)
            target_scope = resolver.innermost_scope(dm.start())
            for local_name, prop_key in _extract_js_destructured_bindings(idx.code_only[pat_open : pat_close + 1]):
                if prop_key and prop_key in src_bindings:
                    vs, ve, sh = src_bindings[prop_key][-1]
                    if sh is not None:
                        sh_res = resolver.resolve(sh, dm.start())
                        if sh_res is not None:
                            target_scope.assigns.setdefault(local_name, []).append((dm.start(), sh_res[0], sh_res[1]))
                            continue
                    target_scope.assigns.setdefault(local_name, []).append((dm.start(), vs, ve))
                else:
                    target_scope.assigns.setdefault(local_name, []).append((dm.start(), -1, -1))

    def sort_all(sc: _Scope) -> None:
        for vlist in sc.assigns.values():
            vlist.sort(key=lambda item: item[0])
        for c in sc.children:
            sort_all(c)

    sort_all(root)
    return resolver


def _split_top_level_spans(idx: _CodeIndex, start: int, end: int) -> list[tuple[int, int]]:
    """Split `(start, end)` by depth-0 commas outside strings/comments into trimmed `(s, e)` spans."""
    spans: list[tuple[int, int]] = []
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
            s, e = seg_start, i
            while s < e and idx.no_comments[s].isspace():
                s += 1
            while e > s and idx.no_comments[e - 1].isspace():
                e -= 1
            if s < e:
                spans.append((s, e))
            seg_start = i + 1
        i += 1
    s, e = seg_start, end
    while s < e and idx.no_comments[s].isspace():
        s += 1
    while e > s and idx.no_comments[e - 1].isspace():
        e -= 1
    if s < e:
        spans.append((s, e))
    return spans


def _unquote_prop_key(raw_key: str) -> str:
    k = raw_key.strip()
    if len(k) >= 2 and k[0] == k[-1] and k[0] in ("'", '"'):
        return k[1:-1]
    return k


def _extract_object_bindings(
    idx: _CodeIndex,
    brace_open: int,
    brace_close: int,
    lang_family: str,
) -> tuple[dict[str, list[tuple[int, int, str | None]]], list[str]]:
    """Extract `{ key: val, "key": val, shorthand, ...spread }` entries from an object/dict literal."""
    bindings: dict[str, list[tuple[int, int, str | None]]] = {}
    spreads: list[str] = []
    for s, e in _split_top_level_spans(idx, brace_open + 1, brace_close):
        seg_code = idx.code_only[s:e].strip()
        if seg_code.startswith("...") or seg_code.startswith("**"):
            prefix_len = 3 if seg_code.startswith("...") else 2
            ident = seg_code[prefix_len:].strip()
            if PLAIN_IDENT_RE.match(ident):
                spreads.append(ident)
            continue
        # Find top-level `:` outside strings/comments.
        depth = 0
        colon_pos = -1
        for k in range(s, e):
            if idx.in_string[k] or idx.in_comment[k]:
                continue
            ch = idx.no_comments[k]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                colon_pos = k
                break
        if colon_pos != -1:
            key = _unquote_prop_key(idx.no_comments[s:colon_pos])
            vs, ve = colon_pos + 1, e
            while vs < ve and idx.no_comments[vs].isspace():
                vs += 1
            while ve > vs and idx.no_comments[ve - 1].isspace():
                ve -= 1
            if key and vs < ve:
                bindings.setdefault(key, []).append((vs, ve, None))
        elif lang_family == "js" and PLAIN_IDENT_RE.match(seg_code):
            # ES6 object shorthand property: `{ model, config, thinking, timeout, httpOptions }`.
            bindings.setdefault(seg_code, []).append((s, e, seg_code))
    return bindings, spreads


def _extract_call_bindings(
    idx: _CodeIndex,
    open_idx: int,
    close_idx: int,
    lang_family: str,
) -> tuple[dict[str, list[tuple[int, int, str | None]]], list[str]]:
    """Extract named args (`k=v`, `**spread`) and top-level object-literal props (`{ k: v, shorthand, ...spread }`)."""
    bindings: dict[str, list[tuple[int, int, str | None]]] = {}
    spreads: list[str] = []
    for s, e in _split_top_level_spans(idx, open_idx + 1, close_idx):
        seg_code = idx.code_only[s:e].strip()
        if seg_code.startswith("**") or seg_code.startswith("..."):
            prefix_len = 2 if seg_code.startswith("**") else 3
            ident = seg_code[prefix_len:].strip()
            if PLAIN_IDENT_RE.match(ident):
                spreads.append(ident)
            continue
        # Check top-level `=` (not `==`, `!=`, `<=`, `>=`, `=>`) for keyword argument.
        depth = 0
        eq_pos = -1
        for k in range(s, e):
            if idx.in_string[k] or idx.in_comment[k]:
                continue
            ch = idx.no_comments[k]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == "=" and depth == 0:
                prev_c = idx.no_comments[k - 1] if k > s else ""
                next_c = idx.no_comments[k + 1] if k + 1 < e else ""
                if prev_c not in "=!<>:" and next_c not in "=>":
                    eq_pos = k
                    break
        if eq_pos != -1:
            key = idx.no_comments[s:eq_pos].strip()
            vs, ve = eq_pos + 1, e
            while vs < ve and idx.no_comments[vs].isspace():
                vs += 1
            while ve > vs and idx.no_comments[ve - 1].isspace():
                ve -= 1
            if PLAIN_IDENT_RE.match(key) and vs < ve:
                bindings.setdefault(key, []).append((vs, ve, None))
        elif idx.code[s] == "{" and idx.open_to_close.get(s) == e - 1:
            ob, os_ = _extract_object_bindings(idx, s, e - 1, lang_family)
            for k, vals in ob.items():
                bindings.setdefault(k, []).extend(vals)
            spreads.extend(os_)
        elif lang_family == "js" and PLAIN_IDENT_RE.match(seg_code) and seg_code not in {"true", "false", "null", "undefined"}:
            # JS/TS bare positional options/request object variable: e.g. `new Anthropic(opts)`, `client.messages.create(req)`.
            spreads.append(seg_code)
    return bindings, spreads


def _is_workflow_script(text: str) -> bool:
    """Return True if a Python file uses AGY `run_workflow` primitives outside strings/comments."""
    idx = _index_code_structure(text, "python")
    for m in WORKFLOW_DIRECT_CALL_RE.finditer(idx.no_comments):
        pos = m.start()
        while pos < m.end() and idx.no_comments[pos].isspace():
            pos += 1
        if pos < len(idx.in_string) and not idx.in_string[pos] and not idx.in_comment[pos]:
            return True
    has_phase = False
    for m in WORKFLOW_PHASE_CALL_RE.finditer(idx.no_comments):
        pos = m.start()
        while pos < m.end() and idx.no_comments[pos].isspace():
            pos += 1
        if pos < len(idx.in_string) and not idx.in_string[pos] and not idx.in_comment[pos]:
            has_phase = True
            break
    if has_phase:
        for m in WORKFLOW_PRIMITIVE_CALL_RE.finditer(idx.no_comments):
            if not idx.in_string[m.start()] and not idx.in_comment[m.start()]:
                return True
    return False


def _dotted_call_name(func: ast.AST) -> str:
    parts: list[str] = []
    cur: ast.AST | None = func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def _iter_same_scope_nodes(root: ast.AST) -> Iterable[ast.AST]:
    """Yield AST descendants of `root` without entering nested function/class/lambda bodies."""
    stack: list[ast.AST] = [root]
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if child is not root and isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                continue
            stack.append(child)


def _is_llm_call_node(node: ast.Call) -> bool:
    name = _dotted_call_name(node.func)
    if not name:
        return False
    tail2 = ".".join(name.split(".")[-2:])
    if tail2 in {
        "messages.create",
        "messages.stream",
        "models.generate_content",
        "models.generate_content_stream",
        "interactions.create",
        "decisions.create",
    }:
        return True
    if name == "agent":
        return True
    return False


def _call_tail(node: ast.Call) -> str:
    cname = _dotted_call_name(node.func)
    return cname.rsplit(".", 1)[-1] if cname else ""


def _is_executor_context_expr(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Call):
        return _call_tail(expr) in PY_EXECUTOR_CTX_NAMES
    return False


def _is_deadline_context_expr(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Call):
        cname = _dotted_call_name(expr.func)
        tail = cname.rsplit(".", 1)[-1] if cname else ""
        if tail in PY_DEADLINE_CTX_NAMES:
            return True
    return False


def _node_has_concurrency_call(node: ast.AST, executor_vars: set[str]) -> bool:
    """Return True if `node` (within the same scope) uses real concurrency fan-out."""
    local_exec_vars = set(executor_vars)
    for sub in _iter_same_scope_nodes(node):
        if isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                if _is_executor_context_expr(item.context_expr):
                    if isinstance(item.optional_vars, ast.Name):
                        local_exec_vars.add(item.optional_vars.id)
                    return True
        elif isinstance(sub, ast.Call):
            cname = _dotted_call_name(sub.func)
            tail = cname.rsplit(".", 1)[-1] if cname else ""
            if tail in PY_CONCURRENCY_TAIL_NAMES:
                return True
            if cname in {"asyncio.wait", "concurrent.futures.wait", "futures.wait"}:
                return True
            # Only treat `.submit(...)` / `.map(...)` as concurrency when called on an
            # executor/pool attribute (NEVER Python's builtin `map(...)` or arbitrary objects).
            if isinstance(sub.func, ast.Attribute) and sub.func.attr in {"submit", "map"}:
                recv = sub.func.value
                if isinstance(recv, ast.Name) and (
                    recv.id in local_exec_vars or recv.id.lower() in PY_EXECUTOR_VAR_HINTS
                ):
                    return True
    return False


def _is_parallel_context(with_node: ast.With | ast.AsyncWith) -> bool:
    for item in with_node.items:
        if isinstance(item.context_expr, ast.Call):
            cname = _dotted_call_name(item.context_expr.func)
            if cname == "parallel" or cname.endswith(".parallel"):
                return True
    return False


def _extract_awaited_agent_call(stmt: ast.stmt) -> tuple[ast.Call | None, set[str], set[str]]:
    """Return (agent_call, assigned_var_names, referenced_var_names) if stmt is `[x =] await agent(...)`."""
    expr: ast.AST | None = None
    assigned: set[str] = set()
    if isinstance(stmt, ast.Expr):
        expr = stmt.value
    elif isinstance(stmt, ast.Assign):
        expr = stmt.value
        for tgt in stmt.targets:
            for sub in ast.walk(tgt):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    assigned.add(sub.id)
    elif isinstance(stmt, ast.AnnAssign):
        expr = stmt.value
        if isinstance(stmt.target, ast.Name):
            assigned.add(stmt.target.id)
    if isinstance(expr, ast.Await) and isinstance(expr.value, ast.Call):
        if _dotted_call_name(expr.value.func) == "agent":
            loaded = {
                sub.id
                for sub in ast.walk(expr.value)
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load)
            }
            return expr.value, assigned, loaded
    return None, set(), set()


def _agent_call_uses_inherit_or_omitted_model(call: ast.Call) -> bool:
    """Return True if `agent(...)` omits `model` or passes `model=None` / `model='inherit'`."""
    for kw in call.keywords:
        if kw.arg == "model":
            if isinstance(kw.value, ast.Constant) and kw.value.value in (None, "inherit"):
                return True
            return False
    # Signature: agent(prompt=None, schema=None, role=None, type_name="self", workspace="inherit", model=None)
    if len(call.args) >= 6:
        pos_model = call.args[5]
        if isinstance(pos_model, ast.Constant) and pos_model.value in (None, "inherit"):
            return True
        return False
    return True


def _branch_exits_loop(stmts: list[ast.stmt], allow_break: bool = True) -> bool:
    """Return True if `stmts` exits the enclosing `while True:` (nested loop `break` only exits the inner loop)."""
    stack: list[tuple[ast.AST, bool]] = [(st, allow_break) for st in stmts]
    while stack:
        node, can_break = stack.pop()
        if isinstance(node, (ast.Return, ast.Raise)):
            return True
        if isinstance(node, ast.Break) and can_break:
            return True
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            next_break = False if isinstance(child, (ast.For, ast.AsyncFor, ast.While)) else can_break
            stack.append((child, next_break))
    return False


PY_CLOCK_CALL_TAILS = frozenset({"monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns", "now", "utcnow"})
PY_NUMERIC_STEP_ATTR_HINTS = frozenset({"tokens", "output_tokens", "input_tokens", "total_tokens", "count", "steps", "turns", "size"})


def _is_numeric_step_expr(expr: ast.AST) -> bool:
    """Return True only when an `+` / `+=` RHS is plausibly a numeric increment (not string/list accumulation)."""
    if isinstance(expr, ast.Constant):
        return isinstance(expr.value, (int, float)) and not isinstance(expr.value, bool)
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.UAdd, ast.USub)):
        return _is_numeric_step_expr(expr.operand)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Div)):
        return _is_numeric_step_expr(expr.left) or _is_numeric_step_expr(expr.right)
    if isinstance(expr, ast.Call) and _call_tail(expr) == "len":
        return True
    if isinstance(expr, ast.Attribute) and expr.attr.lower() in PY_NUMERIC_STEP_ATTR_HINTS:
        return True
    return False


def _collect_mutated_loop_counters(loop_node: ast.While) -> set[str]:
    """Return variable names numerically incremented/decremented directly inside `loop_node` (not inside nested loops)."""
    counters: set[str] = set()
    stack: list[ast.AST] = list(loop_node.body)
    while stack:
        sub = stack.pop()
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.For, ast.AsyncFor, ast.While)):
            continue
        if isinstance(sub, ast.AugAssign):
            if isinstance(sub.target, ast.Name):
                if isinstance(sub.op, ast.Sub) or (isinstance(sub.op, ast.Add) and _is_numeric_step_expr(sub.value)):
                    counters.add(sub.target.id)
        elif isinstance(sub, ast.Assign) and isinstance(sub.value, ast.BinOp) and isinstance(sub.value.op, (ast.Add, ast.Sub)):
            for tgt in sub.targets:
                if not isinstance(tgt, ast.Name):
                    continue
                if isinstance(sub.value.left, ast.Name) and sub.value.left.id == tgt.id:
                    if isinstance(sub.value.op, ast.Sub) or _is_numeric_step_expr(sub.value.right):
                        counters.add(tgt.id)
                elif isinstance(sub.value.right, ast.Name) and sub.value.right.id == tgt.id:
                    if isinstance(sub.value.op, ast.Add) and _is_numeric_step_expr(sub.value.left):
                        counters.add(tgt.id)
        for child in ast.iter_child_nodes(sub):
            stack.append(child)
    return counters


def _compare_uses_nonempty_numeric_bound(cmp_node: ast.Compare, mutated_counters: set[str]) -> bool:
    """Return True if `cmp_node` compares a mutated numeric counter via ordering or numeric equality (not `!= ''`)."""
    elems = [cmp_node.left, *cmp_node.comparators]
    has_counter = any(
        isinstance(inner, ast.Name) and inner.id in mutated_counters
        for e in elems
        for inner in _iter_same_scope_nodes(e)
    )
    if not has_counter:
        return False
    # Reject comparisons against empty strings, None, or empty collections.
    for e in elems:
        if isinstance(e, ast.Constant) and (e.value is None or isinstance(e.value, (str, bytes, bool))):
            return False
        if isinstance(e, (ast.List, ast.Dict, ast.Tuple, ast.Set)) and not getattr(e, "elts", getattr(e, "keys", ())):
            return False
    if any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in cmp_node.ops):
        return True
    # Equality (`==` / `!=`) only counts when compared against a numeric constant or bound-named identifier.
    for e in elems:
        if isinstance(e, ast.Constant) and isinstance(e.value, (int, float)) and not isinstance(e.value, bool):
            return True
    return False


def _test_is_bound_guard(test: ast.AST, mutated_counters: set[str]) -> bool:
    """Return True if an exit-guarding `if` test enforces a turn/counter/deadline bound.

    Deliberately rejects non-bounding checks such as `len(tool_calls) == 0`,
    `len(calls) > 0`, `resp.status_code != 200`, `output != ""`, or `msg.stop_reason == 'end_turn'`.
    """
    for sub in _iter_same_scope_nodes(test):
        if isinstance(sub, ast.Call):
            tail = _call_tail(sub)
            if tail in PY_CLOCK_CALL_TAILS:
                return True
        elif isinstance(sub, ast.Name) and PY_BOUND_IDENT_RE.search(sub.id):
            return True
        elif isinstance(sub, ast.Attribute) and PY_BOUND_IDENT_RE.search(sub.attr):
            return True
        elif isinstance(sub, ast.Compare) and mutated_counters:
            if _compare_uses_nonempty_numeric_bound(sub, mutated_counters):
                return True
    return False


def _while_body_has_bound_guard(loop_node: ast.While, inside_deadline_ctx: bool) -> bool:
    """Pure AST check for turn-cap or deadline guards in a `while True:` loop."""
    if inside_deadline_ctx:
        return True
    mutated_counters = _collect_mutated_loop_counters(loop_node)
    stack: list[tuple[ast.AST, bool]] = [(st, False) for st in loop_node.body]
    while stack:
        sub, in_nested_loop = stack.pop()
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(sub, ast.If):
            allow_brk = not in_nested_loop
            if _branch_exits_loop(sub.body, allow_break=allow_brk) or _branch_exits_loop(sub.orelse, allow_break=allow_brk):
                if _test_is_bound_guard(sub.test, mutated_counters):
                    return True
        next_nested = in_nested_loop or isinstance(sub, (ast.For, ast.AsyncFor, ast.While))
        for child in ast.iter_child_nodes(sub):
            stack.append((child, next_nested))
    return False


def _client_kind_from_call(val: ast.AST | None) -> str | None:
    if not isinstance(val, ast.Call):
        return None
    cname = _dotted_call_name(val.func)
    tail = cname.rsplit(".", 1)[-1] if cname else ""
    if tail in {"AsyncAnthropic", "AsyncAnthropicVertex", "AsyncAnthropicBedrock"}:
        return "async"
    if tail in {"Anthropic", "AnthropicVertex", "AnthropicBedrock"} or cname.endswith("genai.Client") or tail == "Client":
        return "sync"
    return None


def _client_kind_from_annotation(ann: ast.AST | None) -> str | None:
    if ann is None:
        return None
    name = _dotted_call_name(ann) if isinstance(ann, (ast.Name, ast.Attribute)) else ""
    tail = name.rsplit(".", 1)[-1] if name else ""
    if tail in {"AsyncAnthropic", "AsyncAnthropicVertex", "AsyncAnthropicBedrock"}:
        return "async"
    if tail in {"Anthropic", "AnthropicVertex", "AnthropicBedrock"}:
        return "sync"
    return None


def _target_client_key(target: ast.AST) -> str | None:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in {"self", "cls"}:
        return f"{target.value.id}.{target.attr}"
    return None


def _collect_scope_client_kinds(stmts: list[ast.stmt], include_init_self: bool = False) -> dict[str, str]:
    """Collect client variable kinds (`'async'`|`'sync'`) for one lexical scope without cross-function collisions."""
    kinds: dict[str, str] = {}

    def scan_stmts(body: list[ast.stmt], self_only: bool = False) -> None:
        for st in body:
            for node in _iter_same_scope_nodes(st):
                if isinstance(node, ast.Assign):
                    kind = _client_kind_from_call(node.value)
                    if kind is None:
                        continue
                    for tgt in node.targets:
                        key = _target_client_key(tgt)
                        if key and (not self_only or key.startswith(("self.", "cls."))):
                            kinds[key] = kind
                elif isinstance(node, ast.AnnAssign):
                    key = _target_client_key(node.target)
                    if not key or (self_only and not key.startswith(("self.", "cls."))):
                        continue
                    kind = _client_kind_from_call(node.value) or _client_kind_from_annotation(node.annotation)
                    if kind is not None:
                        kinds[key] = kind

    scan_stmts(stmts, self_only=False)
    if include_init_self:
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name in {"__init__", "__post_init__"}:
                scan_stmts(st.body, self_only=True)
    return kinds


def _collect_param_client_kinds(args: ast.arguments) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for a in (*getattr(args, "posonlyargs", ()), *args.args, *args.kwonlyargs):
        kind = _client_kind_from_annotation(a.annotation)
        if kind is not None:
            kinds[a.arg] = kind
    return kinds


def _collect_gathered_list_vars(stmts: list[ast.stmt]) -> set[str]:
    """Collect variable names passed into `gather`/`wait`/`as_completed` in the same scope."""
    gathered: set[str] = set()
    for st in stmts:
        for sub in _iter_same_scope_nodes(st):
            if not isinstance(sub, ast.Call):
                continue
            cname = _dotted_call_name(sub.func)
            tail = cname.rsplit(".", 1)[-1] if cname else ""
            if tail in {"gather", "as_completed"} or cname in {"asyncio.wait", "concurrent.futures.wait", "futures.wait"}:
                for arg in sub.args:
                    node = arg.value if isinstance(arg, ast.Starred) else arg
                    if isinstance(node, ast.Name):
                        gathered.add(node.id)
    return gathered


def _call_can_return_coroutine(call: ast.Call, client_kinds: dict[str, str]) -> bool:
    """Return True if an un-awaited LLM call can genuinely return a coroutine rather than blocking synchronously."""
    cname = _dotted_call_name(call.func)
    if not cname:
        return False
    if cname == "agent":
        return True
    parts = cname.split(".")
    if "aio" in parts:
        return True
    tail2 = ".".join(parts[-2:])
    # Google GenAI Python SDK calls (`models.generate_content*`, `interactions.create`, `decisions.create`)
    # are synchronous unless invoked through `.aio.`.
    if tail2 in {"models.generate_content", "models.generate_content_stream", "interactions.create", "decisions.create"}:
        return False
    receiver = ".".join(parts[:-2]) if len(parts) >= 3 else parts[0]
    if receiver in client_kinds:
        return client_kinds[receiver] == "async"
    if parts[0] in client_kinds:
        return client_kinds[parts[0]] == "async"
    return "async" in receiver.lower()


def _find_blocking_llm_calls_in_loop(
    loop_node: ast.For | ast.AsyncFor,
    in_async_fn: bool,
    client_kinds: dict[str, str],
    gathered_list_vars: set[str],
) -> list[ast.Call]:
    """Return LLM calls executed directly in `loop_node` (excluding nested defs and genuinely queued coroutines)."""
    awaited_call_ids: set[int] = set()
    for sub in _iter_same_scope_nodes(loop_node):
        if isinstance(sub, ast.Await) and isinstance(sub.value, ast.Call):
            awaited_call_ids.add(id(sub.value))
        elif isinstance(sub, ast.AsyncWith):
            for item in sub.items:
                if isinstance(item.context_expr, ast.Call):
                    awaited_call_ids.add(id(item.context_expr))

    collected_coro_ids: set[int] = set()
    if in_async_fn and gathered_list_vars:
        assigned_coro_vars: dict[str, ast.Call] = {}
        appended_vars: set[str] = set()
        for sub in _iter_same_scope_nodes(loop_node):
            if isinstance(sub, ast.Assign) and isinstance(sub.value, ast.Call) and _is_llm_call_node(sub.value):
                for tgt in sub.targets:
                    if isinstance(tgt, ast.Name):
                        assigned_coro_vars[tgt.id] = sub.value
            elif (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in {"append", "extend"}
                and isinstance(sub.func.value, ast.Name)
                and sub.func.value.id in gathered_list_vars
            ):
                for arg in sub.args:
                    if isinstance(arg, ast.Call) and _is_llm_call_node(arg):
                        if _call_can_return_coroutine(arg, client_kinds):
                            collected_coro_ids.add(id(arg))
                    elif isinstance(arg, ast.Name):
                        appended_vars.add(arg.id)
        for vname in appended_vars:
            if vname in assigned_coro_vars:
                cnode = assigned_coro_vars[vname]
                if _call_can_return_coroutine(cnode, client_kinds):
                    collected_coro_ids.add(id(cnode))

    blocking: list[ast.Call] = []
    for sub in _iter_same_scope_nodes(loop_node):
        if isinstance(sub, ast.Call) and _is_llm_call_node(sub):
            if in_async_fn and id(sub) in collected_coro_ids and id(sub) not in awaited_call_ids:
                continue
            blocking.append(sub)
    return blocking


def _scan_python_ast_signals(
    rel_str: str,
    code: str,
    base_line: int,
    target: str,
    is_workflow: bool,
    parsed: tuple[ast.Module | None, int, list[int]] | None = None,
) -> list[SignalHit]:
    tree, line_shift, _added_indents = parsed if parsed is not None else _parse_python_ast_tolerant(code)
    if tree is None:
        return []
    lines = code.splitlines()
    hits: list[SignalHit] = []

    def raw_at(lineno: int) -> str:
        idx0 = lineno - 1
        return lines[idx0].strip()[:140] if 0 <= idx0 < len(lines) else ""

    def emit(raw_lineno: int, signal: str, group: str, metric: str, tradeoff: str, fam: str, msg: str | None = None) -> None:
        if not family_matches_target(fam, target):
            return
        adj_local = max(1, raw_lineno + line_shift)
        abs_line = base_line + adj_local - 1
        hits.append(
            SignalHit(
                file=rel_str,
                line=abs_line,
                signal=signal,
                group=group,
                metric=metric,
                tradeoff=tradeoff,
                family=fam,
                snippet=(msg or raw_at(adj_local))[:140],
            )
        )

    def _collect_worker_agent_calls(
        fn_node: ast.AST,
        helpers: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
        visited: set[str],
    ) -> list[ast.Call]:
        found: list[ast.Call] = []
        if isinstance(fn_node, ast.Lambda):
            for sub in ast.walk(fn_node.body):
                if isinstance(sub, ast.Call):
                    cname = _dotted_call_name(sub.func)
                    if cname == "agent":
                        found.append(sub)
                    elif cname in helpers and cname not in visited:
                        found.extend(_collect_worker_agent_calls(ast.Name(id=cname), helpers, visited | {cname}))
        elif isinstance(fn_node, ast.Name) and fn_node.id in helpers and fn_node.id not in visited:
            hdef = helpers[fn_node.id]
            for sub in ast.walk(hdef):
                if isinstance(sub, ast.Call):
                    cname = _dotted_call_name(sub.func)
                    if cname == "agent":
                        found.append(sub)
                    elif cname in helpers and cname not in visited:
                        found.extend(_collect_worker_agent_calls(ast.Name(id=cname), helpers, visited | {fn_node.id, cname}))
        return found

    def _check_parallel_calls_in_exprs(
        node: ast.AST,
        helpers: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    ) -> None:
        if not is_workflow:
            return
        for sub in _iter_same_scope_nodes(node):
            if not isinstance(sub, ast.Call):
                continue
            cname = _dotted_call_name(sub.func)
            if not (cname == "parallel" or cname.endswith(".parallel")):
                continue
            fn_arg: ast.AST | None = None
            if len(sub.args) >= 2:
                fn_arg = sub.args[1]
            else:
                for kw in sub.keywords:
                    if kw.arg in {"fn", "func", "worker", "callback"} or isinstance(kw.value, ast.Lambda):
                        fn_arg = kw.value
                        break
            if fn_arg is None:
                continue
            worker_agents = _collect_worker_agent_calls(fn_arg, helpers, set())
            if any(_agent_call_uses_inherit_or_omitted_model(c) for c in worker_agents):
                emit(
                    sub.lineno,
                    "L2-workflow-heavy-inherit-fanout",
                    "L2 Loop/AGY",
                    "TTLT / Cost",
                    "Quality-Gated",
                    "cross-model",
                    "`await parallel(...)` fans out `agent()` workers on inherited/default parent model; consider explicit fast `model=`",
                )

    try_types: tuple[type[ast.AST], ...] = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)
    match_type = getattr(ast, "Match", None)

    def visit_block(
        stmts: list[ast.stmt],
        inside_parallel: bool,
        in_async_fn: bool,
        executor_vars: set[str],
        inside_deadline_ctx: bool,
        helpers: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
        gathered_list_vars: set[str],
        client_kinds: dict[str, str],
    ) -> None:
        local_helpers = dict(helpers)
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local_helpers[st.name] = st
        local_clients = {**client_kinds, **_collect_scope_client_kinds(stmts)}

        indep_lines: list[int] = []
        prior_assigned: set[str] = set()

        def flush_indep() -> None:
            if is_workflow and not inside_parallel and len(indep_lines) >= 2:
                emit(
                    indep_lines[0],
                    "L2-workflow-serial-agents",
                    "L2 Loop/AGY",
                    "TTLT",
                    "Loop/Arch",
                    "cross-model",
                    f"{len(indep_lines)} consecutive data-independent `await agent(...)` calls — consider `await parallel(items, fn)`",
                )
            indep_lines.clear()
            prior_assigned.clear()

        for stmt in stmts:
            agent_call, assigned, loaded = _extract_awaited_agent_call(stmt)
            if agent_call is not None:
                if loaded & prior_assigned:
                    flush_indep()
                indep_lines.append(stmt.lineno)
                prior_assigned.update(assigned)
                continue
            flush_indep()

            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    _check_parallel_calls_in_exprs(item.context_expr, local_helpers)
                is_par = inside_parallel or _is_parallel_context(stmt)
                next_exec_vars = set(executor_vars)
                next_deadline = inside_deadline_ctx
                for item in stmt.items:
                    if _is_executor_context_expr(item.context_expr) and isinstance(item.optional_vars, ast.Name):
                        next_exec_vars.add(item.optional_vars.id)
                    if _is_deadline_context_expr(item.context_expr):
                        next_deadline = True
                if is_workflow and _is_parallel_context(stmt):
                    par_agent_calls = [
                        n
                        for n in _iter_same_scope_nodes(stmt)
                        if isinstance(n, ast.Call) and _dotted_call_name(n.func) == "agent"
                    ]
                    inherit_calls = [c for c in par_agent_calls if _agent_call_uses_inherit_or_omitted_model(c)]
                    has_loop_fanout = any(
                        isinstance(lp, (ast.For, ast.AsyncFor))
                        and any(
                            isinstance(n, ast.Call)
                            and _dotted_call_name(n.func) == "agent"
                            and _agent_call_uses_inherit_or_omitted_model(n)
                            for n in _iter_same_scope_nodes(lp)
                        )
                        for lp in _iter_same_scope_nodes(stmt)
                    )
                    if len(inherit_calls) >= 2 or has_loop_fanout:
                        emit(
                            stmt.lineno,
                            "L2-workflow-heavy-inherit-fanout",
                            "L2 Loop/AGY",
                            "TTLT / Cost",
                            "Quality-Gated",
                            "cross-model",
                            "Parallel workflow block fans out `agent()` workers on inherited/default parent model; consider explicit fast `model=`",
                        )
                visit_block(stmt.body, is_par, in_async_fn, next_exec_vars, next_deadline, local_helpers, gathered_list_vars, local_clients)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _check_parallel_calls_in_exprs(stmt.iter, local_helpers)
                if not inside_parallel and not _node_has_concurrency_call(stmt, executor_vars):
                    llm_calls = _find_blocking_llm_calls_in_loop(
                        stmt,
                        in_async_fn=in_async_fn,
                        client_kinds=local_clients,
                        gathered_list_vars=gathered_list_vars,
                    )
                    if llm_calls:
                        emit(
                            stmt.lineno,
                            "L2-sequential-llm-loop",
                            "L2 Loop/Parallel",
                            "TTLT",
                            "Clear Win",
                            "cross-model",
                            f"Sequential loop calls `{_dotted_call_name(llm_calls[0].func)}(...)` per iteration without concurrency",
                        )
                visit_block(stmt.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                visit_block(stmt.orelse, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
            elif isinstance(stmt, ast.While):
                _check_parallel_calls_in_exprs(stmt.test, local_helpers)
                is_while_true = isinstance(stmt.test, ast.Constant) and stmt.test.value is True
                if is_while_true:
                    llm_calls = [
                        n for n in _iter_same_scope_nodes(stmt) if isinstance(n, ast.Call) and _is_llm_call_node(n)
                    ]
                    if llm_calls and not _while_body_has_bound_guard(stmt, inside_deadline_ctx):
                        emit(
                            stmt.lineno,
                            "L2-unbounded-agent-loop",
                            "L2 Loop/Tail",
                            "p99 TTLT",
                            "Clear Win",
                            "cross-model",
                            "`while True:` loop invokes LLM with no visible turn cap or deadline guard",
                        )
                visit_block(stmt.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                visit_block(stmt.orelse, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
            elif isinstance(stmt, ast.AsyncFunctionDef):
                fn_gathered = _collect_gathered_list_vars(stmt.body)
                fn_clients = {**local_clients, **_collect_param_client_kinds(stmt.args)}
                visit_block(stmt.body, False, True, set(), False, local_helpers, fn_gathered, fn_clients)
            elif isinstance(stmt, ast.FunctionDef):
                fn_gathered = _collect_gathered_list_vars(stmt.body)
                fn_clients = {**local_clients, **_collect_param_client_kinds(stmt.args)}
                visit_block(stmt.body, False, False, set(), False, local_helpers, fn_gathered, fn_clients)
            elif isinstance(stmt, ast.ClassDef):
                cls_clients = {**local_clients, **_collect_scope_client_kinds(stmt.body, include_init_self=True)}
                visit_block(stmt.body, False, False, set(), False, local_helpers, set(), cls_clients)
            elif isinstance(stmt, ast.If):
                _check_parallel_calls_in_exprs(stmt.test, local_helpers)
                visit_block(stmt.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                visit_block(stmt.orelse, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
            elif isinstance(stmt, try_types):
                visit_block(stmt.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                for h in stmt.handlers:
                    visit_block(h.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                visit_block(stmt.orelse, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
                visit_block(stmt.finalbody, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
            elif match_type is not None and isinstance(stmt, match_type):
                for case in stmt.cases:
                    visit_block(case.body, inside_parallel, in_async_fn, executor_vars, inside_deadline_ctx, local_helpers, gathered_list_vars, local_clients)
            else:
                _check_parallel_calls_in_exprs(stmt, local_helpers)

        flush_indep()

    if line_shift == -1 and len(tree.body) == 1 and isinstance(tree.body[0], ast.AsyncFunctionDef):
        top_body = tree.body[0].body
        visit_block(top_body, False, True, set(), False, {}, _collect_gathered_list_vars(top_body), {})
    else:
        visit_block(tree.body, False, False, set(), False, {}, _collect_gathered_list_vars(tree.body), {})

    return hits


def _js_collect_nested_break_spans(idx: _CodeIndex, start: int, end: int) -> list[tuple[int, int]]:
    """Return `(open, close)` spans for nested `for`/`while`/`do`/`switch` blocks strictly inside `(start, end)`."""
    spans: list[tuple[int, int]] = []
    code = idx.code_only
    seg = code[start:end]
    n = len(code)
    for m in re.finditer(r"\b(?:for\s*(?:await\s*)?|while|switch)\s*\(", seg):
        paren_open = start + m.end() - 1
        paren_close = idx.open_to_close.get(paren_open)
        if paren_close is None or paren_close >= end:
            continue
        k = paren_close + 1
        while k < end and code[k].isspace():
            k += 1
        if k < end and code[k] == "{":
            b_close = idx.open_to_close.get(k)
            if b_close is not None and b_close <= end:
                spans.append((k, b_close))
    for m in re.finditer(r"\bdo\b\s*\{", seg):
        b_open = start + m.end() - 1
        b_close = idx.open_to_close.get(b_open)
        if b_close is not None and b_close <= end:
            spans.append((b_open, b_close))
    return spans


def _js_collect_loop_spans(idx: _CodeIndex) -> list[tuple[int, int]]:
    """Return `(body_open, body_close)` spans for JS/TS `for`, `while`, and `do` loops (code_only)."""
    spans: list[tuple[int, int]] = []
    code = idx.code_only
    n = len(code)
    for m in re.finditer(r"\b(?:for\s*(?:await\s*)?|while)\s*\(", code):
        paren_open = m.end() - 1
        paren_close = idx.open_to_close.get(paren_open)
        if paren_close is None:
            continue
        k = paren_close + 1
        while k < n and code[k].isspace():
            k += 1
        if k < n and code[k] == "{":
            b_close = idx.open_to_close.get(k)
            if b_close is not None:
                spans.append((k, b_close))
    for m in re.finditer(r"\bdo\b\s*\{", code):
        b_open = m.end() - 1
        b_close = idx.open_to_close.get(b_open)
        if b_close is not None:
            spans.append((b_open, b_close))
    return spans


def _js_while_body_has_bound_guard(idx: _CodeIndex, body_open: int, body_close: int) -> bool:
    """Check a JS/TS `while (true) { ... }` body (code_only) for an exit-guarding turn/counter/deadline bound."""
    code = idx.code_only
    body_code = code[body_open : body_close + 1]
    n = len(code)
    nested_break_spans = _js_collect_nested_break_spans(idx, body_open + 1, body_close)

    def _in_nested_break(pos: int) -> bool:
        return any(ns <= pos <= ne for ns, ne in nested_break_spans)

    # Collect variables numerically incremented/decremented directly inside this loop body
    # (excluding nested `for`/`while`/`switch` blocks and non-numeric `str += chunk` accumulation).
    mutated_counters: set[str] = set()
    for cm in re.finditer(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*(\+\+|--|\+=|-=)", body_code):
        abs_pos = body_open + cm.start(1)
        if _in_nested_break(abs_pos):
            continue
        enc = idx.innermost_enclosing(abs_pos)
        if enc is not None and idx.code[enc] == "(":
            continue
        op = cm.group(2)
        if op == "+=":
            rhs_after = code[body_open + cm.end() : body_close].lstrip()
            if not re.match(r"^(?:[+-]\s*)?\d", rhs_after):
                continue
        mutated_counters.add(cm.group(1))
    for cm in re.finditer(r"(?:\+\+|--)\s*([A-Za-z_$][A-Za-z0-9_$]*)\b", body_code):
        abs_pos = body_open + cm.start(1)
        if _in_nested_break(abs_pos):
            continue
        enc = idx.innermost_enclosing(abs_pos)
        if enc is not None and idx.code[enc] == "(":
            continue
        mutated_counters.add(cm.group(1))

    def _stmt_end(start: int) -> int:
        k = start
        while k < body_close and code[k].isspace():
            k += 1
        if k >= body_close:
            return k
        if code[k] == "{":
            return idx.open_to_close.get(k, body_close) + 1
        depth = 0
        while k < body_close:
            ch = code[k]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif depth == 0 and ch in ";\n":
                return k + 1
            k += 1
        return body_close

    def _branch_exits_outer_while(seg_start: int, seg_end: int, allow_break: bool) -> bool:
        seg = code[seg_start:seg_end]
        if re.search(r"\b(?:return|throw)\b", seg):
            return True
        if not allow_break:
            return False
        for bm in re.finditer(r"\bbreak\b", seg):
            abs_b = seg_start + bm.start()
            if not _in_nested_break(abs_b):
                return True
        return False

    for m in re.finditer(r"\bif\s*\(", body_code):
        if_abs = body_open + m.start()
        cond_open = body_open + m.end() - 1
        cond_close = idx.open_to_close.get(cond_open)
        if cond_close is None or cond_close > body_close:
            continue
        allow_brk = not _in_nested_break(if_abs)
        then_start = cond_close + 1
        then_end = _stmt_end(then_start)
        exits = _branch_exits_outer_while(then_start, then_end, allow_brk)
        if not exits:
            k = then_end
            while k < body_close and code[k].isspace():
                k += 1
            if code[k : k + 4] == "else" and (k + 4 >= n or not (code[k + 4].isalnum() or code[k + 4] in "_$")):
                else_end = _stmt_end(k + 4)
                exits = _branch_exits_outer_while(k + 4, else_end, allow_brk)
        if not exits:
            continue

        cond_code = code[cond_open + 1 : cond_close]
        if JS_CLOCK_CALL_RE.search(cond_code):
            return True
        idents = re.findall(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", cond_code)
        if any(JS_BOUND_IDENT_RE.search(ident) for ident in idents):
            return True
        if mutated_counters and any(ident in mutated_counters for ident in idents):
            if re.search(r"(?:<=?|>=?)", cond_code) or re.search(r"(?:===?|!==?)\s*\d|\d\s*(?:===?|!==?)", cond_code):
                return True
    return False


def _js_loop_is_promise_fanout(idx: _CodeIndex, body_open: int, body_close: int, fn_end: int) -> bool:
    """Return True if a JS/TS `for` loop collects un-awaited LLM call promises into an array awaited via `Promise.all*`."""
    code = idx.code_only
    after = code[body_close + 1 : fn_end]
    gathered_arrays = set(re.findall(r"\bPromise\s*\.\s*(?:all|allSettled|race)\s*\(\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\)", after))
    if not gathered_arrays:
        return False

    body = code[body_open : body_close + 1]
    llm_matches = list(JS_LLM_CALL_RE.finditer(body))
    if not llm_matches:
        return False

    # Collect variable names pushed into any gathered promise array.
    pushed_vars: set[str] = set()
    push_call_spans: list[tuple[int, int]] = []
    for arr in gathered_arrays:
        for pm in re.finditer(rf"\b{re.escape(arr)}\s*\.\s*push\s*\(", body):
            p_open = body_open + pm.end() - 1
            p_close = idx.open_to_close.get(p_open)
            if p_close is None or p_close > body_close:
                continue
            push_call_spans.append((p_open, p_close))
            for s, e in _split_top_level_spans(idx, p_open + 1, p_close):
                arg_code = code[s:e].strip()
                if PLAIN_IDENT_RE.match(arg_code):
                    pushed_vars.add(arg_code)

    for lm in llm_matches:
        abs_call = body_open + lm.start()
        # Walk left across receiver chain (`this.ai.models.`) to inspect preceding keyword/assignment.
        k = abs_call - 1
        while k >= body_open and (code[k].isalnum() or code[k] in "_$."):
            k -= 1
        while k >= body_open and code[k].isspace():
            k -= 1
        # If awaited directly inside the loop (even inside `promises.push(await ...)`), it is sequential!
        if k >= body_open + 4 and code[k - 4 : k + 1] == "await" and (
            k - 5 < body_open or not (code[k - 5].isalnum() or code[k - 5] in "_$")
        ):
            return False
        # Check if directly inside `<arr>.push(...)`.
        if any(ps < abs_call < pe for ps, pe in push_call_spans):
            continue
        # Otherwise check if assigned to a variable (`const p = ...`) that is pushed into `<arr>`.
        if k >= body_open and code[k] == "=" and (k == body_open or code[k - 1] not in "=!<>"):
            q = k - 1
            while q >= body_open and code[q].isspace():
                q -= 1
            s = q
            while s >= body_open and (code[s].isalnum() or code[s] in "_$"):
                s -= 1
            lhs = code[s + 1 : q + 1]
            if lhs in pushed_vars:
                continue
        return False
    return True


def _scan_code_block(
    rel_str: str,
    code: str,
    base_line: int,
    lang_family: str,
    target: str,
    is_workflow: bool = False,
) -> list[SignalHit]:
    idx = _index_code_structure(code, lang_family)
    parsed_py: tuple[ast.Module | None, int, list[int]] = (
        _parse_python_ast_tolerant(code) if lang_family == "python" else (None, 0, [])
    )
    py_tree, py_shift, py_indents = parsed_py
    no_doc_code = _mask_python_docstrings(code, idx, parsed=parsed_py) if lang_family == "python" else idx.no_comments
    if lang_family == "python" and py_tree is not None:
        resolver = _build_python_scope_resolver(idx, py_tree, py_shift, py_indents)
    else:
        resolver = _build_lexical_scope_resolver(idx, lang_family)

    # Collect loop character spans so per-call Claude cache checks know if a call executes in a loop.
    loop_spans: list[tuple[int, int]] = []
    if lang_family == "python" and py_tree is not None:
        for node in ast.walk(py_tree):
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                span = _ast_node_char_span(node, idx, py_shift, py_indents)
                if span is not None:
                    loop_spans.append(span)
    elif lang_family == "js":
        loop_spans = _js_collect_loop_spans(idx)

    hits: list[SignalHit] = []
    seen: set[tuple[int, str]] = set()

    def add_hit(lineno: int, signal: str, group: str, metric: str, tradeoff: str, fam: str, snippet: str) -> None:
        if not family_matches_target(fam, target):
            return
        key = (lineno, signal)
        if key not in seen:
            seen.add(key)
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=lineno,
                    signal=signal,
                    group=group,
                    metric=metric,
                    tradeoff=tradeoff,
                    family=fam,
                    snippet=snippet[:140],
                )
            )

    # 1. String/comment-safe code signals.
    for sig_name, group, metric, tradeoff, fam, pat, anchor_groups in CODE_SIGNALS:
        if not family_matches_target(fam, target):
            continue
        for m in pat.finditer(idx.no_comments):
            if _match_anchor_is_code(idx, m, anchor_groups):
                add_hit(idx.line_of(m.start(), base_line), sig_name, group, metric, tradeoff, fam, idx.raw_line_at(m.start()))

    # Retired & flagship model checks (comment-stripped and docstring-masked).
    for m in RETIRED_GEMINI_ID_RE.finditer(no_doc_code):
        add_hit(idx.line_of(m.start(), base_line), "L4-retired-slower-model", "L4 Model/Speed", "TTFT / TTLT", "Clear Win", "gemini", idx.raw_line_at(m.start()))
    for m in RETIRED_CLAUDE_ID_RE.finditer(no_doc_code):
        add_hit(idx.line_of(m.start(), base_line), "L4-retired-slower-model", "L4 Model/Speed", "TTFT / TTLT", "Clear Win", "claude", idx.raw_line_at(m.start()))
    if is_workflow:
        for m in FLAGSHIP_GEMINI_RE.finditer(no_doc_code):
            add_hit(idx.line_of(m.start(), base_line), "L4-flagship-model-pin", "L4 Model/Speed", "TTLT / Cost", "Quality-Gated", "gemini", idx.raw_line_at(m.start()))
        for m in FLAGSHIP_CLAUDE_RE.finditer(no_doc_code):
            add_hit(idx.line_of(m.start(), base_line), "L4-flagship-model-pin", "L4 Model/Speed", "TTLT / Cost", "Quality-Gated", "claude", idx.raw_line_at(m.start()))

    # 2. Unsorted json.dumps & trailing prefill turns.
    for lineno, snip in _find_unsorted_json_dumps_hits(idx, base_line):
        add_hit(lineno, "L1-unsorted-json-dumps", "L1 Input/Cache", "TTFT / Cost", "Clear Win", "cross-model", snip)
    for lineno, snip in _find_trailing_prefill_hits(idx, base_line):
        add_hit(lineno, "L3-prefill-or-stop-json", "L3 Output/Thinking", "TTLT / p99", "Clear Win", "cross-model", snip)

    # Helper to gather resolved spans referenced via kwargs, object properties, ES6 shorthands, and spreads.
    def _referenced_spans(start: int, end: int, call_pos: int, depth: int = 3) -> list[tuple[int, int]]:
        spans: list[tuple[int, int]] = [(start, end)]
        seen_vars: set[str] = set()
        queue: list[tuple[int, int, int]] = [(start, end, depth)]
        n_code = len(idx.code)
        while queue:
            s0, e0, rem = queue.pop(0)
            if rem <= 0 or s0 >= e0:
                continue
            var_names: list[str] = []

            # Trim whitespace around span to inspect call `(...)` or object `{...}` directly.
            ts, te = s0, e0
            while ts < te and idx.no_comments[ts].isspace():
                ts += 1
            while te > ts and idx.no_comments[te - 1].isspace():
                te -= 1

            if ts < n_code and idx.code[ts] == "(" and idx.open_to_close.get(ts) == te - 1:
                bmap, bspreads = _extract_call_bindings(idx, ts, te - 1, lang_family)
                for key, vals in bmap.items():
                    if key in REF_PROP_KEYS:
                        for vs, ve, sh in vals:
                            if sh is not None:
                                var_names.append(sh)
                            else:
                                ident = idx.code_only[vs:ve].strip()
                                if PLAIN_IDENT_RE.match(ident):
                                    var_names.append(ident)
                var_names.extend(bspreads)
            elif ts < n_code and idx.code[ts] == "{" and idx.open_to_close.get(ts) == te - 1:
                bmap, bspreads = _extract_object_bindings(idx, ts, te - 1, lang_family)
                for key, vals in bmap.items():
                    if key in REF_PROP_KEYS:
                        for vs, ve, sh in vals:
                            if sh is not None:
                                var_names.append(sh)
                            else:
                                ident = idx.code_only[vs:ve].strip()
                                if PLAIN_IDENT_RE.match(ident):
                                    var_names.append(ident)
                var_names.extend(bspreads)

            # Also inspect nested `key=var` / `key: var` / `**spread` / `...spread` inside the span.
            seg = idx.no_comments[s0:e0]
            for vm in CONFIG_VAR_ARG_RE.finditer(seg):
                if _match_anchor_is_code(idx, vm, (1,), offset=s0):
                    var_names.append(vm.group(2))
            for sm in SPREAD_VAR_RE.finditer(seg):
                if not idx.in_string[s0 + sm.start()] and not idx.in_comment[s0 + sm.start()]:
                    var_names.append(sm.group(1))

            # In JS/TS, also inspect nested `{ ... }` literals for shorthand properties like `{ httpOptions: { timeout } }`.
            if lang_family == "js":
                pos_i = bisect.bisect_left(idx.open_positions, s0)
                while pos_i < len(idx.open_positions) and idx.open_positions[pos_i] < e0:
                    op = idx.open_positions[pos_i]
                    pos_i += 1
                    if op == ts or idx.code[op] != "{":
                        continue
                    cl = idx.open_to_close.get(op)
                    if cl is not None and cl < e0:
                        nb, nsp = _extract_object_bindings(idx, op, cl, lang_family)
                        for key, vals in nb.items():
                            if key in REF_PROP_KEYS:
                                for _vs, _ve, sh in vals:
                                    if sh is not None:
                                        var_names.append(sh)
                        var_names.extend(nsp)

            for vname in var_names:
                if vname in seen_vars or vname in {"True", "False", "None", "true", "false", "null", "undefined"}:
                    continue
                seen_vars.add(vname)
                resolved = resolver.resolve(vname, call_pos)
                if resolved is not None:
                    spans.append(resolved)
                    queue.append((resolved[0], resolved[1], rem - 1))
        return spans

    def _binding_value_is_high_default_gemini(vs: int, ve: int, sh: str | None, call_pos: int) -> bool:
        if sh is not None:
            resolved = resolver.resolve(sh, call_pos)
            if resolved is not None:
                return bool(HIGH_DEFAULT_GEMINI_RE.search(idx.no_comments[resolved[0] : resolved[1]]))
            return False
        raw = idx.no_comments[vs:ve].strip()
        # Literal string check: `'gemini-4-neon'` / `"gemini-4-hydrogen"`.
        if len(raw) >= 2 and raw[0] in ("'", '"', "`") and raw[-1] == raw[0]:
            return bool(HIGH_DEFAULT_GEMINI_RE.search(raw[1:-1]))
        ident = idx.code_only[vs:ve].strip()
        if PLAIN_IDENT_RE.match(ident):
            resolved = resolver.resolve(ident, call_pos)
            if resolved is not None:
                return bool(HIGH_DEFAULT_GEMINI_RE.search(idx.no_comments[resolved[0] : resolved[1]]))
            return False
        return False

    def _iter_span_prop_values(
        spans: list[tuple[int, int]],
        prop_names: frozenset[str],
        call_pos: int,
    ) -> Iterable[str]:
        """Yield raw or resolved RHS strings for any `prop_name` binding (kwarg, object prop, or ES6 shorthand) in `spans`."""
        n_code = len(idx.code)
        for s0, e0 in spans:
            ts, te = s0, e0
            while ts < te and idx.no_comments[ts].isspace():
                ts += 1
            while te > ts and idx.no_comments[te - 1].isspace():
                te -= 1
            containers: list[tuple[str, int, int]] = []
            if ts < n_code and idx.code[ts] == "(" and idx.open_to_close.get(ts) == te - 1:
                containers.append(("call", ts, te - 1))
            pos_i = bisect.bisect_left(idx.open_positions, s0)
            while pos_i < len(idx.open_positions) and idx.open_positions[pos_i] < e0:
                op = idx.open_positions[pos_i]
                pos_i += 1
                if idx.code[op] == "{":
                    cl = idx.open_to_close.get(op)
                    if cl is not None and cl < e0:
                        containers.append(("obj", op, cl))
            for kind, c_open, c_close in containers:
                bmap, _ = (
                    _extract_call_bindings(idx, c_open, c_close, lang_family)
                    if kind == "call"
                    else _extract_object_bindings(idx, c_open, c_close, lang_family)
                )
                for pname in prop_names:
                    for vs, ve, sh in bmap.get(pname, ()):
                        if sh is not None:
                            res = resolver.resolve(sh, call_pos)
                            if res is not None:
                                yield idx.no_comments[res[0] : res[1]].strip()
                            else:
                                yield sh
                        else:
                            raw_v = idx.no_comments[vs:ve].strip()
                            ident = idx.code_only[vs:ve].strip()
                            if PLAIN_IDENT_RE.match(ident) and ident not in {"True", "False", "None", "true", "false", "null", "undefined"}:
                                res = resolver.resolve(ident, call_pos)
                                if res is not None:
                                    yield idx.no_comments[res[0] : res[1]].strip()
                                    continue
                            yield raw_v

    def _spans_have_truthy_bool(
        spans: list[tuple[int, int]],
        prop_names: frozenset[str],
        direct_re: re.Pattern[str],
        call_pos: int,
    ) -> bool:
        if any(_span_matches_code(idx, direct_re, s0, e0, (1,)) for s0, e0 in spans):
            return True
        for val_text in _iter_span_prop_values(spans, prop_names, call_pos):
            if val_text in {"True", "true"}:
                return True
        return False

    def _call_targets_high_default_gemini(open_idx: int, close_idx: int, call_pos: int) -> bool:
        bindings, spreads = _extract_call_bindings(idx, open_idx, close_idx, lang_family)
        if "model" in bindings:
            for vs, ve, sh in bindings["model"]:
                if _binding_value_is_high_default_gemini(vs, ve, sh, call_pos):
                    return True
            return False
        # Recursively check unpacked kwargs / positional JS options objects (`**req` / `...req` / `geminiReq`).
        seen_sp: set[str] = set()
        sp_queue: list[tuple[str, int]] = [(sp, 3) for sp in spreads]
        while sp_queue:
            sp, rem = sp_queue.pop(0)
            if rem <= 0 or sp in seen_sp:
                continue
            seen_sp.add(sp)
            resolved = resolver.resolve(sp, call_pos)
            if resolved is None:
                continue
            rseg = idx.no_comments[resolved[0] : resolved[1]]
            for ml in MODEL_LITERAL_ARG_RE.finditer(rseg):
                if _match_anchor_is_code(idx, ml, (1,), offset=resolved[0]):
                    return bool(HIGH_DEFAULT_GEMINI_RE.search(ml.group(2)))
            ts, te = resolved
            while ts < te and idx.no_comments[ts].isspace():
                ts += 1
            while te > ts and idx.no_comments[te - 1].isspace():
                te -= 1
            if ts < len(idx.code) and idx.code[ts] == "{" and idx.open_to_close.get(ts) == te - 1:
                sb, nested_sp = _extract_object_bindings(idx, ts, te - 1, lang_family)
                if "model" in sb:
                    for vs, ve, sh in sb["model"]:
                        if _binding_value_is_high_default_gemini(vs, ve, sh, call_pos):
                            return True
                    return False
                for nsp in nested_sp:
                    sp_queue.append((nsp, rem - 1))
        return False

    def _call_has_thinking_level(open_idx: int, close_idx: int, call_pos: int) -> bool:
        spans = _referenced_spans(open_idx, close_idx + 1, call_pos)
        for s0, e0 in spans:
            if _span_matches_code(idx, THINKING_LEVEL_ASSIGN_RE, s0, e0, (1,)):
                return True
        if lang_family == "js":
            for val_text in _iter_span_prop_values(spans, frozenset({"thinkingLevel", "thinking_level"}), call_pos):
                if val_text and not NULLISH_LITERAL_RE.match(val_text):
                    return True
        return False

    def _span_has_explicit_timeout(s0: int, e0: int, call_pos: int) -> bool:
        if _span_matches_code(idx, EXPLICIT_TIMEOUT_RE, s0, e0, (1,)):
            return True
        if lang_family == "js":
            pos_i = bisect.bisect_left(idx.open_positions, s0)
            while pos_i < len(idx.open_positions) and idx.open_positions[pos_i] < e0:
                op = idx.open_positions[pos_i]
                pos_i += 1
                if idx.code[op] != "{":
                    continue
                cl = idx.open_to_close.get(op)
                if cl is not None and cl < e0:
                    ob, _ = _extract_object_bindings(idx, op, cl, lang_family)
                    for tkey in TIMEOUT_PROP_KEYS:
                        for vs, ve, sh in ob.get(tkey, ()):
                            if sh is not None:
                                res = resolver.resolve(sh, call_pos)
                                if res is None or not NULLISH_LITERAL_RE.match(idx.code_only[res[0] : res[1]].strip()):
                                    return True
                            else:
                                raw_v = idx.code_only[vs:ve].strip()
                                if raw_v and not NULLISH_LITERAL_RE.match(raw_v):
                                    return True
        return False

    def _check_claude_streaming_display(open_idx: int, close_idx: int, call_pos: int, lineno: int) -> None:
        spans = _referenced_spans(open_idx, close_idx + 1, call_pos)
        has_adaptive = any(_span_matches_code(idx, CLAUDE_ADAPTIVE_THINKING_RE, s0, e0, (1, 2)) for s0, e0 in spans)
        if not has_adaptive:
            return
        has_visible = any(_span_matches_code(idx, CLAUDE_VISIBLE_DISPLAY_RE, s0, e0, (1,)) for s0, e0 in spans)
        has_explicit_omitted = any(
            _span_matches_code(idx, CLAUDE_EXPLICIT_OMITTED_DISPLAY_RE, s0, e0, (1,)) for s0, e0 in spans
        )
        if not has_visible and not has_explicit_omitted:
            for val_text in _iter_span_prop_values(spans, frozenset({"display"}), call_pos):
                if re.fullmatch(r"""['"](?:summarized|updates)['"]""", val_text, re.IGNORECASE):
                    has_visible = True
                    break
                if re.fullmatch(r"""['"]omitted['"]""", val_text, re.IGNORECASE):
                    has_explicit_omitted = True
                    break
        if not has_visible and not has_explicit_omitted:
            add_hit(
                lineno,
                "L6-omitted-thinking-display",
                "L6 Streaming/UX",
                "Perceived TTFT",
                "Clear Win",
                "claude",
                "Streaming Claude adaptive thinking without visible `display` ('summarized'|'updates') leaves UI blank during thinking",
            )

    def _has_non_null_cache_control(spans: list[tuple[int, int]], call_pos: int) -> bool:
        for val_text in _iter_span_prop_values(spans, frozenset({"cache_control"}), call_pos):
            if val_text and not NULLISH_LITERAL_RE.match(val_text):
                return True
        # Also catch nested `cache_control` inside array/dict literals (e.g. `system=[{"type": "text", "cache_control": ...}]`).
        for s0, e0 in spans:
            seg = idx.no_comments[s0:e0]
            for cm in CACHE_CONTROL_CODE_RE.finditer(seg):
                if not _match_anchor_is_code(idx, cm, (1, 2), offset=s0):
                    continue
                after = seg[cm.end() :].lstrip()
                if after.startswith((":", "=")):
                    after = after[1:].lstrip()
                val_tok = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\b", after)
                if val_tok:
                    word = val_tok.group(1)
                    if NULLISH_LITERAL_RE.match(word):
                        continue
                    res = resolver.resolve(word, call_pos)
                    if res is not None and NULLISH_LITERAL_RE.match(idx.code_only[res[0] : res[1]].strip()):
                        continue
                return True
        return False

    def _check_claude_cache_control(open_idx: int, close_idx: int, call_pos: int, lineno: int) -> None:
        bindings, spreads = _extract_call_bindings(idx, open_idx, close_idx, lang_family)
        spans = _referenced_spans(open_idx, close_idx + 1, call_pos)
        # 1. Check whether THIS call (or any referenced system/tools/messages/spread var) sets non-null cache_control.
        if _has_non_null_cache_control(spans, call_pos):
            return

        # 2. Check whether THIS call is cache-worthy (system/tools on this call or spread/options object, inside a loop, or history append in same function).
        cache_worthy = "system" in bindings or "tools" in bindings
        if not cache_worthy and (spreads or len(spans) > 1):
            for _val in _iter_span_prop_values(spans, frozenset({"system", "tools"}), call_pos):
                if _val and not NULLISH_LITERAL_RE.match(_val):
                    cache_worthy = True
                    break
        if not cache_worthy and any(ls <= call_pos <= le for ls, le in loop_spans):
            cache_worthy = True
        if not cache_worthy:
            for rs, re_ in resolver.own_function_ranges(call_pos):
                if HISTORY_MUTATION_RE.search(idx.code_only[rs:re_]):
                    cache_worthy = True
                    break

        if cache_worthy:
            add_hit(
                lineno,
                "L1-claude-missing-cache-control",
                "L1 Input/Cache",
                "TTFT / Cost",
                "Clear Win",
                "claude",
                "Claude messages call with system/tools/loop lacks `cache_control` prompt caching",
            )

    # 3. Claude calls: blocking non-streaming, streaming default-omitted display, & per-call missing cache_control.
    for m in CLAUDE_CREATE_CALL_RE.finditer(idx.no_comments):
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            continue
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx, min(len(idx.no_comments) - 1, open_idx + 600))
        lineno = idx.line_of(m.start(), base_line)
        snip = idx.raw_line_at(m.start())
        spans = _referenced_spans(open_idx, close_idx + 1, m.start())
        is_stream = _spans_have_truthy_bool(spans, frozenset({"stream"}), STREAM_TRUE_RE, m.start())
        is_prewarm = any(_span_matches_code(idx, MAX_TOKENS_ZERO_RE, s0, e0, (1,)) for s0, e0 in spans)
        if is_stream:
            _check_claude_streaming_display(open_idx, close_idx, m.start(), lineno)
        elif not is_prewarm:
            add_hit(lineno, "L6-non-streaming-call", "L6 Streaming/UX", "Perceived TTFT", "Clear Win", "claude", snip)
        _check_claude_cache_control(open_idx, close_idx, m.start(), lineno)

    for m in CLAUDE_STREAM_CALL_RE.finditer(idx.no_comments):
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            continue
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx, min(len(idx.no_comments) - 1, open_idx + 600))
        lineno = idx.line_of(m.start(), base_line)
        _check_claude_streaming_display(open_idx, close_idx, m.start(), lineno)
        _check_claude_cache_control(open_idx, close_idx, m.start(), lineno)

    # 4. Gemini calls: blocking non-streaming & per-call implicit high-thinking on Neon/Hydrogen.
    def _check_gemini_call(m: re.Match[str], is_stream_method: bool, is_interactions: bool) -> None:
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            return
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx, min(len(idx.no_comments) - 1, open_idx + 600))
        lineno = idx.line_of(m.start(), base_line)
        snip = idx.raw_line_at(m.start())
        if not is_stream_method:
            if is_interactions:
                spans = _referenced_spans(open_idx, close_idx + 1, m.start())
                is_stream = _spans_have_truthy_bool(spans, frozenset({"stream"}), STREAM_TRUE_RE, m.start())
                is_bg = _spans_have_truthy_bool(spans, frozenset({"background"}), BACKGROUND_TRUE_RE, m.start())
                if not is_stream and not is_bg:
                    add_hit(lineno, "L6-non-streaming-call", "L6 Streaming/UX", "Perceived TTFT", "Clear Win", "gemini", snip)
            else:
                add_hit(lineno, "L6-non-streaming-call", "L6 Streaming/UX", "Perceived TTFT", "Clear Win", "gemini", snip)
        if _call_targets_high_default_gemini(open_idx, close_idx, m.start()) and not _call_has_thinking_level(
            open_idx, close_idx, m.start()
        ):
            add_hit(
                lineno,
                "L3-gemini-implicit-high-thinking",
                "L3 Output/Thinking",
                "TTFT / TTLT",
                "Quality-Gated",
                "gemini",
                "Gemini 4 Neon/Hydrogen defaults to high thinking depth when thinking_level is omitted; verify medium/low",
            )

    for m in GEMINI_GENERATE_NONSTREAM_RE.finditer(idx.no_comments):
        _check_gemini_call(m, is_stream_method=False, is_interactions=False)
    for m in GEMINI_GENERATE_STREAM_RE.finditer(idx.no_comments):
        _check_gemini_call(m, is_stream_method=True, is_interactions=False)
    for m in GEMINI_INTERACTIONS_CALL_RE.finditer(idx.no_comments):
        _check_gemini_call(m, is_stream_method=False, is_interactions=True)

    # 5. Per-constructor SDK client timeout check (supports AnthropicVertex, http_client, positional opts, & ES6 shorthands).
    for m in CLIENT_CTOR_CALL_RE.finditer(idx.no_comments):
        if idx.in_string[m.start()] or idx.in_comment[m.start()]:
            continue
        open_idx = m.end() - 1
        close_idx = idx.open_to_close.get(open_idx, min(len(idx.no_comments) - 1, open_idx + 400))
        spans = _referenced_spans(open_idx, close_idx + 1, m.start())
        has_timeout = any(_span_has_explicit_timeout(s0, e0, m.start()) for s0, e0 in spans)
        if not has_timeout:
            bindings, _ = _extract_call_bindings(idx, open_idx, close_idx, lang_family)
            for tkey in TIMEOUT_PROP_KEYS:
                for vs, ve, sh in bindings.get(tkey, ()):
                    if sh is not None:
                        res = resolver.resolve(sh, m.start())
                        if res is None or not NULLISH_LITERAL_RE.match(idx.code_only[res[0] : res[1]].strip()):
                            has_timeout = True
                            break
                    else:
                        raw_v = idx.code_only[vs:ve].strip()
                        if raw_v and not NULLISH_LITERAL_RE.match(raw_v):
                            has_timeout = True
                            break
                if has_timeout:
                    break
        if not has_timeout:
            tail_window = idx.no_comments[close_idx + 1 : min(len(idx.no_comments), close_idx + 120)]
            wm = re.match(r"\s*\.\s*with_options\s*\(", tail_window)
            if wm:
                w_open = close_idx + 1 + wm.end() - 1
                w_close = idx.open_to_close.get(w_open, min(len(idx.no_comments) - 1, w_open + 200))
                w_spans = _referenced_spans(w_open, w_close + 1, m.start())
                if any(_span_has_explicit_timeout(s0, e0, m.start()) for s0, e0 in w_spans):
                    has_timeout = True
        if not has_timeout:
            add_hit(
                idx.line_of(m.start(), base_line),
                "L5-missing-client-timeout",
                "L5 Tail/p99",
                "p99",
                "Clear Win",
                "cross-model",
                idx.raw_line_at(m.start()),
            )

    # 6. Low max_tokens / max_output_tokens (1..4096) on thinking-capable calls (excludes 0 pre-warm & disabled/minimal thinking).
    for m in MAX_TOKENS_ASSIGN_RE.finditer(idx.no_comments):
        op_pos = m.start(1)
        if idx.in_string[op_pos] or idx.in_comment[op_pos]:
            continue
        val = int(m.group(2).replace("_", ""))
        if not (1 <= val <= 4096):
            continue
        enc = idx.innermost_enclosing(op_pos)
        if enc is not None and enc in idx.open_to_close:
            check_enc = enc
            parent_enc = idx.enclosing_open.get(enc)
            if idx.code[enc] == "{" and parent_enc is not None and idx.code[parent_enc] == "(" and parent_enc in idx.open_to_close:
                check_enc = parent_enc
            spans = _referenced_spans(check_enc, idx.open_to_close[check_enc] + 1, op_pos)
            if any(_span_matches_code(idx, THINKING_DISABLED_OR_MIN_RE, s0, e0, (1, 2, 3)) for s0, e0 in spans):
                continue
            if any(
                re.fullmatch(r"""(?:['"]minimal['"]|[A-Za-z0-9_.]+\.MINIMAL)""", tv, re.IGNORECASE)
                for tv in _iter_span_prop_values(spans, frozenset({"thinking_level", "thinkingLevel"}), op_pos)
            ):
                continue
        add_hit(
            idx.line_of(m.start(), base_line),
            "L5-low-max-tokens-truncation",
            "L5 Tail/p99",
            "p99 / Retries",
            "Clear Win",
            "cross-model",
            idx.raw_line_at(m.start()),
        )

    # 7. Python AST & JS/TS loop checks (string/comment-immune via AST / code_only).
    if lang_family == "python":
        for h in _scan_python_ast_signals(rel_str, code, base_line, target, is_workflow=is_workflow, parsed=parsed_py):
            add_hit(h.line, h.signal, h.group, h.metric, h.tradeoff, h.family, h.snippet)
    elif lang_family == "js":
        for m in JS_FOR_LOOP_RE.finditer(idx.code_only):
            paren_open = m.end() - 1
            paren_close = idx.open_to_close.get(paren_open)
            if paren_close is None:
                continue
            k = paren_close + 1
            while k < len(idx.code_only) and idx.code_only[k].isspace():
                k += 1
            if k < len(idx.code_only) and idx.code_only[k] == "{":
                body_close = idx.open_to_close.get(k)
                if body_close is not None:
                    body_code = idx.code_only[k : body_close + 1]
                    _, fn_end = resolver.enclosing_function_span(m.start())
                    if (
                        JS_LLM_CALL_RE.search(body_code)
                        and not JS_CONCURRENCY_HINT_RE.search(body_code)
                        and not _js_loop_is_promise_fanout(idx, k, body_close, fn_end)
                    ):
                        add_hit(
                            idx.line_of(m.start(), base_line),
                            "L2-sequential-llm-loop",
                            "L2 Loop/Parallel",
                            "TTLT",
                            "Clear Win",
                            "cross-model",
                            idx.raw_line_at(m.start()),
                        )
        for m in JS_WHILE_TRUE_RE.finditer(idx.code_only):
            k = m.end()
            while k < len(idx.code_only) and idx.code_only[k].isspace():
                k += 1
            if k < len(idx.code_only) and idx.code_only[k] == "{":
                body_close = idx.open_to_close.get(k)
                if body_close is not None:
                    body_code = idx.code_only[k : body_close + 1]
                    if JS_LLM_CALL_RE.search(body_code) and not _js_while_body_has_bound_guard(idx, k, body_close):
                        add_hit(
                            idx.line_of(m.start(), base_line),
                            "L2-unbounded-agent-loop",
                            "L2 Loop/Tail",
                            "p99 TTLT",
                            "Clear Win",
                            "cross-model",
                            idx.raw_line_at(m.start()),
                        )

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
        if suffix == ".py" and _is_workflow_script(text):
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
    byte_size: int,
    pinned_model: str | None,
    pinned_model_line: int,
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

    # AGY structural token-tax checks (L1).
    if category == "skill":
        body_bytes = _skill_body_byte_size(text, body_start_line)
        if body_bytes > AGY_SKILL_BODY_BYTE_LIMIT:
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=body_start_line,
                    signal="L1-skill-exceeds-24kb-cap",
                    group="L1 Input/AGY",
                    metric="TTFT / Truncation",
                    tradeoff="Clear Win",
                    family="cross-model",
                    snippet=f"SKILL.md body is {body_bytes} bytes (exceeds AGY's {AGY_SKILL_BODY_BYTE_LIMIT}-byte load cap; split into references/)",
                )
            )
        elif len(lines) > 300 and not skill_has_refs:
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=1,
                    signal="L1-skill-exceeds-24kb-cap",
                    group="L1 Input/AGY",
                    metric="TTFT",
                    tradeoff="Loop/Arch",
                    family="cross-model",
                    snippet=f"SKILL.md is {len(lines)} lines without sibling references/ progressive disclosure",
                )
            )

    if category == "instruction" and (len(lines) > ALWAYS_ON_LINE_LIMIT or byte_size > ALWAYS_ON_BYTE_LIMIT):
        hits.append(
            SignalHit(
                file=rel_str,
                line=1,
                signal="L1-always-on-token-tax",
                group="L1 Input/AGY",
                metric="TTFT / Cost",
                tradeoff="Clear Win",
                family="cross-model",
                snippet=f"Always-on instruction file is {len(lines)} lines / {byte_size} bytes (paid in prefill tokens every turn)",
            )
        )

    # Heavy flagship model pinned on subagent frontmatter (L4).
    if category == "subagent" and pinned_model:
        if FLAGSHIP_GEMINI_RE.search(pinned_model) and family_matches_target("gemini", target):
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=pinned_model_line,
                    signal="L4-flagship-model-pin",
                    group="L4 Model/Speed",
                    metric="TTLT / Cost",
                    tradeoff="Quality-Gated",
                    family="gemini",
                    snippet=f"Subagent pinned to deliberate flagship `{pinned_model}`; verify if `gemini-4-argon` or `gemini-4-hydrogen` suffices",
                )
            )
        elif FLAGSHIP_CLAUDE_RE.search(pinned_model) and family_matches_target("claude", target):
            hits.append(
                SignalHit(
                    file=rel_str,
                    line=pinned_model_line,
                    signal="L4-flagship-model-pin",
                    group="L4 Model/Speed",
                    metric="TTLT / Cost",
                    tradeoff="Quality-Gated",
                    family="claude",
                    snippet=f"Subagent pinned to flagship `{pinned_model}`; verify if `claude-sonnet-5-5` or `claude-haiku-5-5` suffices",
                )
            )

    fence_char: str | None = None
    fence_len = 0
    fence_lang = ""
    fence_start_line = 0
    fence_buf: list[str] = []
    fenced_blocks: list[tuple[int, str, str, int, str]] = []

    if is_markdown:
        for lineno, line in enumerate(lines, start=1):
            stripped = line.strip()

            if lineno >= body_start_line:
                if fence_char is not None:
                    if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                        fenced_blocks.append((fence_start_line, fence_lang, fence_char, fence_len, "\n".join(fence_buf)))
                        fence_char = None
                        fence_len = 0
                        fence_lang = ""
                        fence_buf = []
                        continue
                    fence_buf.append(line)
                    continue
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

            # Retired model IDs in frontmatter or Markdown prose outside code fences.
            if RETIRED_GEMINI_ID_RE.search(line) and family_matches_target("gemini", target):
                hits.append(
                    SignalHit(
                        file=rel_str,
                        line=lineno,
                        signal="L4-retired-slower-model",
                        group="L4 Model/Speed",
                        metric="TTFT / TTLT",
                        tradeoff="Clear Win",
                        family="gemini",
                        snippet=stripped[:140],
                    )
                )
            if RETIRED_CLAUDE_ID_RE.search(line) and family_matches_target("claude", target):
                hits.append(
                    SignalHit(
                        file=rel_str,
                        line=lineno,
                        signal="L4-retired-slower-model",
                        group="L4 Model/Speed",
                        metric="TTFT / TTLT",
                        tradeoff="Clear Win",
                        family="claude",
                        snippet=stripped[:140],
                    )
                )

            if lineno >= body_start_line and fence_char is None:
                for sig_name, group, metric, tradeoff, fam, pat in PROSE_SIGNALS:
                    if not family_matches_target(fam, target):
                        continue
                    if pat.search(line):
                        hits.append(
                            SignalHit(
                                file=rel_str,
                                line=lineno,
                                signal=sig_name,
                                group=group,
                                metric=metric,
                                tradeoff=tradeoff,
                                family=fam,
                                snippet=stripped[:140],
                            )
                        )

        if fence_char is not None and fence_buf:
            fenced_blocks.append((fence_start_line, fence_lang, fence_char, fence_len, "\n".join(fence_buf)))

    if is_code:
        hits.extend(
            _scan_code_block(
                rel_str=rel_str,
                code=clean_text,
                base_line=1,
                lang_family=_lang_family_for_extension(file_suffix),
                target=target,
                is_workflow=(category == "workflow"),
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
                        is_workflow=False,
                    )
                )

    hits.sort(key=lambda h: (h.line, h.signal, h.group))
    return hits


def _references_for(resolved: str, surfaces: list[SurfaceFile]) -> list[str]:
    refs: list[str] = ["references/latency-fundamentals.md"]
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
    refs.append("references/benchmark-verification.md")
    return refs


def resolve_target(requested: str, surfaces: list[SurfaceFile]) -> tuple[str, list[str]]:
    if requested != "auto":
        return requested, _references_for(requested, surfaces)

    has_agy = any(
        s.category in {"skill", "skill_reference", "subagent", "instruction", "manifest", "workflow"}
        for s in surfaces
    )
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


def _classify_path_for_dir_file(base: Path, fpath: Path) -> Path:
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
    cwd = Path.cwd().resolve()
    seen_symlinks: set[str] = set()
    seen_sensitive: set[str] = set()
    seen_non_regular: set[str] = set()

    def record_symlink(label: str) -> None:
        if label not in seen_symlinks:
            seen_symlinks.add(label)
            report.skipped_symlinks.append(label)

    def record_sensitive(canonical_key: str, label: str) -> None:
        if canonical_key not in seen_sensitive:
            seen_sensitive.add(canonical_key)
            report.skipped_sensitive.append(label)

    def record_non_regular(canonical_key: str, label: str) -> None:
        if canonical_key not in seen_non_regular:
            seen_non_regular.add(canonical_key)
            report.skipped_other.append(f"{label} (non-regular file)")

    for root in roots:
        if has_symlink_component(root):
            record_symlink(str(root))
            continue
        try:
            st = os.lstat(root)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Path not found: {root}") from exc
        except OSError:
            record_non_regular(str(root), str(root))
            continue

        if stat.S_ISLNK(st.st_mode):
            record_symlink(str(root))
            continue

        abs_root = root.resolve()
        if stat.S_ISREG(st.st_mode):
            if is_sensitive_path(abs_root) or is_sensitive_path(root):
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

        if not stat.S_ISDIR(st.st_mode):
            record_non_regular(str(abs_root), str(root))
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
                try:
                    fst = os.lstat(fpath)
                except OSError:
                    continue
                if stat.S_ISLNK(fst.st_mode):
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
                if not stat.S_ISREG(fst.st_mode):
                    record_non_regular(str(fpath), str(display_rel))
                    continue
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

    loaded: list[tuple[Path, str, str, str, int, str | None, int, int, bool, str]] = []
    seen_surface_files: set[Path] = set()
    seen_skipped_other: set[Path] = set()

    def record_skipped_other(canonical_path: Path, label: str) -> None:
        if canonical_path not in seen_skipped_other:
            seen_skipped_other.add(canonical_path)
            report.skipped_other.append(label)

    for fpath, rel, classify_rel, explicit in iter_candidate_files(roots, include_tests, report):
        if fpath in seen_surface_files:
            continue
        raw_bytes, skip_reason = _read_regular_file_bytes(fpath, max_file_bytes)
        if skip_reason is not None or raw_bytes is None:
            if skip_reason == "symlink":
                if str(fpath) not in report.skipped_symlinks:
                    report.skipped_symlinks.append(str(fpath))
            else:
                label = f"{rel} ({skip_reason})" if skip_reason and skip_reason != "unreadable" else str(rel)
                record_skipped_other(fpath, label)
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

        fm, key_lines, body_start = parse_frontmatter(text) if rel.suffix.lower() == ".md" else ({}, {}, 1)
        raw_model = fm.get("model")
        pinned = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
        pinned_line = key_lines.get("model", 1)
        raw_name = fm.get("name")
        fm_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        tools = [str(t) for t in fm.get("tools", [])] if isinstance(fm.get("tools"), list) else []

        clean_text = text[1:] if text.startswith("\ufeff") else text
        if category in {"sdk_or_prompt_code", "workflow"}:
            lang_fam = _lang_family_for_extension(fpath.suffix)
            cidx = _index_code_structure(clean_text, lang_fam)
            marker_text = _mask_python_docstrings(clean_text, cidx) if lang_fam == "python" else cidx.no_comments
        else:
            marker_text = clean_text

        retired = sorted(
            set(m.group(0) for m in RETIRED_GEMINI_ID_RE.finditer(marker_text))
            | set(m.group(0) for m in RETIRED_CLAUDE_ID_RE.finditer(marker_text))
        )
        active = sorted(
            set(m.group(0) for m in ACTIVE_GEMINI_ID_RE.finditer(marker_text))
            | set(m.group(0) for m in ACTIVE_CLAUDE_ID_RE.finditer(marker_text))
        )
        gemini_hit = bool(GEMINI_MARKER_RE.search(marker_text))
        claude_hit = bool(CLAUDE_MARKER_RE.search(marker_text))

        skill_has_refs = (
            category == "skill"
            and (fpath.parent / "references").is_dir()
            and not (fpath.parent / "references").is_symlink()
        )

        rel_str = rel.as_posix()
        report.surfaces.append(
            SurfaceFile(
                path=rel_str,
                category=category,
                line_count=len(clean_text.splitlines()),
                byte_size=len(raw_bytes),
                pinned_model=pinned,
                frontmatter_name=fm_name,
                tools_declared=tools,
                gemini_markers=gemini_hit,
                claude_markers=claude_hit,
                retired_models=retired,
                active_models=active,
            )
        )
        loaded.append(
            (fpath, rel_str, category, text, len(raw_bytes), pinned, pinned_line, body_start, skill_has_refs, fpath.suffix)
        )

    resolved, refs = resolve_target(target, report.surfaces)
    report.resolved_target = resolved
    report.recommended_references = refs

    for _fpath, rel_str, category, text, byte_size, pinned, pinned_line, body_start, skill_has_refs, suffix in loaded:
        report.signals.extend(
            scan_file_signals(
                rel_str=rel_str,
                category=category,
                text=text,
                byte_size=byte_size,
                pinned_model=pinned,
                pinned_model_line=pinned_line,
                body_start_line=body_start,
                target=resolved if target == "auto" else target,
                skill_has_refs=skill_has_refs,
                file_suffix=suffix,
            )
        )

    return report


def format_markdown(report: ScanReport) -> str:
    out: list[str] = [
        "# Latency-Optimize Surface Pre-Scan",
        "",
        "> **Note:** Signal hits below are *unverified static candidates*. Inspect surrounding code/configs and verify every hit against the loaded reference modules and Do-Not-Regress Guardrails before reporting or proposing diffs.",
        "",
        "## Resolved Assumptions",
        f"- **Scanned roots:** `{', '.join(report.roots)}`",
        f"- **Resolved target mode:** `{report.resolved_target}` (requested: `{report.requested_target}`)",
        f"- **Recommended reference modules:** {', '.join(f'`{r}`' for r in report.recommended_references) or '_none_'}",
        f"- **Surfaces discovered:** {len(report.surfaces)}",
        f"- **Candidate latency signals:** {len(report.signals)}",
    ]
    if report.skipped_sensitive:
        out.append(f"- **Skipped sensitive files (never read):** {', '.join(f'`{p}`' for p in report.skipped_sensitive)}")
    if report.skipped_symlinks:
        out.append(f"- **Skipped symlinks (never traversed):** {', '.join(f'`{p}`' for p in report.skipped_symlinks)}")
    if report.skipped_other:
        out.append(f"- **Skipped oversized/unreadable files:** {', '.join(f'`{p}`' for p in report.skipped_other)}")

    out.extend(["", "## Latency Surface Inventory"])
    if not report.surfaces:
        out.append("_No LLM or AGY surfaces discovered._")
    else:
        out.append("| File | Category | Lines | Bytes | Pinned Model | Detected Models |")
        out.append("|---|---|---:|---:|---|---|")
        for s in report.surfaces:
            models = ", ".join([*(f"{m} (retired)" for m in s.retired_models), *s.active_models]) or "—"
            out.append(
                f"| `{s.path}` | `{s.category}` | {s.line_count} | {s.byte_size} | {s.pinned_model or '—'} | {models} |"
            )

    out.extend(["", "## Candidate Latency Signals"])
    if not report.signals:
        out.append("_No static latency anti-pattern signals detected._")
    else:
        out.append("| Location | Signal | Group | Metric | Tradeoff | Snippet |")
        out.append("|---|---|---|---|---|---|")
        for h in report.signals:
            safe_snip = h.snippet.replace("|", "\\|").replace("`", "'")
            out.append(
                f"| `{h.file}:{h.line}` | `{h.signal}` | {h.group} | {h.metric} | {h.tradeoff} | `{safe_snip}` |"
            )

    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inventory LLM/AGY latency surfaces and scan static anti-pattern candidates for latency-optimize."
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
