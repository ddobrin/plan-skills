---
name: simplify
description: Refines source code for clarity, shallow control flow, local consistency, and maintainability while strictly preserving observable runtime behavior, public interfaces, and passing verification checks. Scopes to explicitly named files or symbols—or defaults to uncommitted changes (unstaged and staged git diff)—applies minimal verified edits in place (or emits a proposed diff when review-only is requested), and leaves git commits to the user. Use when simplifying recently written code or an active diff, reducing nesting or cognitive complexity, removing dead code or redundant indirection, or aligning messy code with local project conventions. Don't use for auditing prompts, SKILL.md, agent.md, AGENTS.md, or LLM SDK configs (use prompt-audit), cutting LLM TTFT/TPOT/TTLT latency or adding streaming/caching/parallel fan-out (use latency-optimize), adding new features, altering business logic, or fixing unrelated bugs.
tools:
  - run_command
  - read_file
  - edit_file
  - write_file
---

# Simplify — Behavior-Preserving Code Refactoring

Code accumulates incidental complexity during feature work: deep nesting, nested ternaries, boolean control flags, dead branches, copy-pasted guards, and single-use indirection. Simplifying code means improving *how* logic is expressed while keeping *what* it does strictly identical.

**Core principle:** *Clarity over brevity, local repository consistency over personal style, and verified equivalence over assumption.*

> **Execution contract:** Follow Steps 1–5 directly rather than summarizing this skill back to the user. Apply minimal, verified edits in place by default; if the user asks for a review-only or dry-run pass, produce a concise rationale and unified diff without editing files on disk. Leave clean code untouched—never manufacture cosmetic churn. Never run `git commit` or `git push`.

---

## On-Demand Reference (Progressive Disclosure)

| Reference File | Load When | Covers |
|---|---|---|
| [`references/equivalence-and-patterns.md`](references/equivalence-and-patterns.md) | Refactoring stateful or concurrent code, multi-branch error handling, subtle truthiness/coercion or iterator semantics, or evaluating non-trivial structural extractions | Cross-language behavioral equivalence traps (Python, JS/TS, Go, Java/Kotlin, Rust/C++) and canonical simplification patterns vs. over-simplification traps |

Skip loading the reference on straightforward local cleanups (e.g., removing dead locals, flattening obvious guard clauses) to keep turnaround fast.

---

## Behavioral Equivalence Contract

Every edit must satisfy these invariants:

1. **Preserve observable behavior completely.** Keep return values, error/exception types and messages, exit codes, side-effect order, mutation/aliasing semantics, short-circuit and lazy evaluation, concurrency/locking boundaries, wire/serialization formats, and public or exported signatures unchanged—because callers and integration paths depend on contracts that unit tests only partially cover.
2. **Keep refactors separate from behavioral changes.** Do not add features, configuration options, or silent bug fixes during a simplification pass, because mixing behavior changes with structural cleanup makes diffs hard to review and masks regressions. If you spot a latent bug while reading target code, preserve current behavior and report it under **Flagged Issues**.
3. **Leave clean code untouched.** If target files are already clear, idiomatic, and consistent with surrounding code, make zero edits and explain why in one brief note.
4. **Preserve verification integrity.** Do not skip, weaken, or rewrite existing test assertions to make a refactoring pass. If an existing test fails after a simplification, the edit broke an invariant—fix or revert the code edit.
5. **Stay within scope and protect workspace state.** Only touch files inside the resolved target scope. Do not read credential or secret files (`.env*`, private keys, credential JSONs), follow symlinks outside the repository, or run destructive git commands (`git commit`, `git push`, `git reset`, `git checkout --`).

---

## Step 1: Resolve Scope and Local Standards

Resolve scope directly from the request and repository without unnecessary confirmation rounds:

1. **Target selection:**
   - If the user names specific files, directories, functions, or commits, restrict edits to those targets.
   - Otherwise, inspect uncommitted changes via `run_command` (`git status --short`, `git diff --name-only`, and `git diff --cached --name-only`) and scope simplification to the modified regions and their immediately enclosing functions. If there are no uncommitted changes and the user refers to recent work, inspect the latest commit (`git show --name-only --pretty="" HEAD`).
   - If there are no uncommitted changes and no target is named or implied, ask the user which files or commits to simplify before editing.
2. **Ground-truth reading:** Read the full relevant sections of every target file with `read_file` before proposing or applying edits. Inspect callers and references via `run_command` (`rg` or `grep`) before renaming internal symbols, altering helper signatures, or removing apparently unused code.
3. **Local standards:** Inspect adjacent modules and repository configuration files (`AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, linter/formatter configs such as `pyproject.toml`, `ruff.toml`, `tsconfig.json`, `.eslintrc*`, `.editorconfig`, `go.mod`, `Cargo.toml`) via `read_file` so edits match the project's actual idioms, typing conventions, and build/test commands.

---

## Step 2: Establish a Verification Baseline

Identify the repository's real build, type-check, lint, and test commands from Step 1's manifests or CI scripts rather than guessing.

- Run the fastest targeted verification command covering the target files via `run_command` before making multi-file or structural edits so pre-existing failures are clearly separated from regressions.
- If no runnable test or build suite exists for the target files, state that explicitly in the final report and restrict changes to strictly mechanical, obviously equivalent simplifications.

---

## Step 3: Select High-Value Simplifications (and Apply the Keep List)

Target structural changes that materially reduce cognitive complexity without distorting architecture:

- **Flatten control flow:** Invert nested checks into guard clauses and early returns; drop redundant `else` blocks after returns or throws; eliminate boolean state flags that obscure exit paths.
- **Replace opaque expressions:** Convert nested ternaries into explicit `if`/`else`, `switch`/`match`, or lookup tables; break dense multi-clause conditions into clearly named local bindings.
- **Eliminate dead code and hollow indirection:** Remove unreachable branches, unused locals or imports, duplicate checks already guaranteed by an earlier guard, and single-use pass-through wrappers that add hops without clarifying intent (after verifying via `run_command` that tests do not monkeypatch or import the wrapper).
- **Consolidate non-trivial duplication:** Extract a shared helper only when repeated blocks enforce the same invariant and a clear function name makes call sites easier to read—avoid forcing superficially similar branches with diverging concerns into a flag-heavy shared helper.
- **Clarify local names and structure:** Replace cryptic local identifiers (`tmp`, `d`, `flag2`) with domain terms already used in adjacent code; align imports, typing annotations, and idioms with neighboring files.

Load [`references/equivalence-and-patterns.md`](references/equivalence-and-patterns.md) before modifying complex stateful logic, concurrency, iterators/generators, truthiness coercions, or multi-catch error paths.

### Keep List — Avoid Over-Simplification

- **Explicitness over line count:** Reject code-golfing, dense one-liners, nested comprehensions, and clever tricks that shrink lines while increasing reading effort.
- **Load-bearing structure:** Keep explicit type annotations, boundary validation, cohesive abstractions, and domain-meaningful intermediate variables. Do not merge unrelated responsibilities into one monolithic function or shatter straightforward linear code into trivial one-line helpers.
- **Intentional comments:** Keep comments that explain *why* (invariants, protocol quirks, workarounds, performance constraints, issue links); remove only stale or tautological comments that restate the next line verbatim.
- **Untouched lines and public contracts:** Keep exported APIs, CLI flags, config keys, and wire fields intact, and avoid drive-by reformatting of unrelated lines outside the target scope.
- **Performance invariants:** Do not trade O(1) lookups, lazy streaming, or bounded memory for O(n) scans or eager copies in the name of tidiness.

---

## Step 4: Apply Minimal, Incremental Edits

- Apply targeted in-place edits using `edit_file` (or emit a clean unified `diff -u` without modifying files if the user asked for review-only / dry-run mode).
- Use `write_file` only when splitting a genuinely multi-responsibility monolith into cohesive sibling modules that fit the repository's existing layout—never create gratuitous single-use files.
- Keep edits incremental and cohesive. If a planned extraction grows tangled, requires extra boolean mode flags, or risks semantic drift, revert that hunk and preserve the clearer original.

---

## Step 5: Verify Equivalence and Review the Diff

1. **Run verification:** Execute the relevant build, type-check, lint, and test commands via `run_command` across all modified files and direct callers. Confirm zero new errors, lint warnings, or test regressions. If a test fails, trace the broken invariant and fix or revert the edit—never weaken the test.
2. **Audit the final diff:** Run `git diff`, `git diff --cached` (if staged changes exist), and `git status --short` via `run_command` to confirm every hunk directly improves clarity, preserves behavior, stays within scope, and leaves no stray files or unrelated formatting noise.

---

## Closing Summary Format

Report results concisely once verification finishes:

- **Scope:** Files or symbols inspected (noting whether default `git diff` scope was used).
- **Changes Applied** *(or **No Changes Needed** if the code was already clean)*: Grouped by file, stating each simplification and the concrete readability or complexity gain.
- **Verification:** Exact commands executed and pass/fail status (explicitly noting if any check was unavailable or pre-existing failures were observed).
- **Flagged Issues** *(include only when relevant)*: Latent bugs, brittle error paths, or out-of-scope improvements noticed during inspection without altering runtime behavior.
