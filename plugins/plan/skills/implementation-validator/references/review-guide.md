# Implementation Validation — Review Template, Example & Calibration

## The Review Document

This is what step 7 writes to
`plans/active_milestones/{moniker}/adversarial-reviews/implementation-validation.md`. It is
the human-readable face of the JSON above — a reviewer should grasp what is broken, at what
*corrected* severity, without opening an agent transcript. Use `date +%Y-%m-%d` for the
date. Severity icons: 🔴 critical · 🟠 high · 🟡 medium · ⚪ low. The **Severity
Calibration** table is the centerpiece — never omit it when any severity was revised. Drop
the **Failed Claims** section in finding-hunt mode. Keep the other sections even when empty
(write `_None._`).

```markdown
# Implementation Adversarial Review — {change title}

> `implementation-validator` · 3-lens partitioned panel (claim-vs-reality · failure-paths · blast-radius), no shared scratchpad · default-to-reject (`isReal=false` / `refuted=true`) · {2-of-3} majority gate · severity calibration

| Field | Value |
|---|---|
| Milestone | `{moniker}` |
| Run | {`run_id` supplied by the Supervisor, or `standalone`} |
| Diff | `{BASE_SHA}..{HEAD_SHA}` _(or `HEAD..working tree` for uncommitted work)_ |
| Date | {YYYY-MM-DD} |
| Mode | {finding-hunt · claim-refutation} |
| Lenses dispatched | {claim-vs-reality · failure-paths · blast-radius — or the two actually run, and why} |
| Gate | {2-of-3 · any-one · unanimous} |
| Result | **{N} confirmed defects ({X} cross-lens) · {F} failed claims · {M} single-vote** — highest corrected severity **{high}** |

## Verdict

{1–3 plain-language sentences. Lead with the calibration headline, e.g. "3 findings claimed Critical; all confirmed real but downgraded to High — impact is gated on concurrent requests, not every run."}

## Confirmed Defects (≥ 2 votes)

> Fix at the **corrected** severity, highest first.

### 🔴 `{id}` — {one-line title}  · severity {high} · {votes}/3 · lenses: {lenses} · cross-lens: {true|false}
- **Location:** `{file}:{location}`
- **Attack:** {the input / sequence / edge case that triggers it}
- **Evidence:** `{file:line}` — {the specific code that proves it}
- **Why it breaks:** {explanation}
- **Fix:** {concrete remediation}

_(repeat per confirmed defect)_

## Severity Calibration

| `id` | claimed | corrected | why |
|---|---|---|---|
| `{id}` | 🔴 critical | 🟠 high | {impact gated on concurrent requests, not every run} |

## Failed Claims  _(claim-refutation mode only)_

| claim | refuted by | lenses | severity | attack |
|---|---|---|---|---|
| "{claim}" | {2}/3 | {lenses} | 🟠 high | {input that falsified it} |

## Single-Vote Findings (triage required)

> One skeptic found these and the others did not. That is not evidence they are wrong — a
> lone finding is more often a real defect one reviewer happened to reach than noise.
> Concurrency and failure-path bugs in particular are easy for two of three readers to
> miss. **Each row needs a decision** — fixed, accepted as a known risk, or refuted with a
> reason. Read the cited evidence; a finding with a real `file:line` behind it is a
> different object from a guess.

| `id` | lens | severity | location | decision |
|---|---|---|---|---|
| `{id}` | {lens} | ⚪ low | `{file}:{loc}` | {fixed / accepted risk because … / refuted because …} |

## Attacks That Failed

- {short note per serious attack that found no defect} — corroborates robustness here.

## Actions Taken

- [x] Fixed `{id}` at {corrected severity}
- [ ] Surfaced calibration delta to user: "{the headline sentence}"
- [ ] Triaged single-vote finding `{id}` → {decision}
- [ ] Re-validated after fixes → `implementation-validation-r2.md` _(or: not needed)_
```

## Worked Example

> Change claims: *"Planner walks precompiled steps; safe under concurrent deliberations."*
> Finding-hunt, 3 lens skeptics over `git diff origin/main..HEAD`.

After dedup + majority gate + calibration:

**Confirmed (≥2 votes):**
- `singleton-cursor-race` (3 votes, cross-lens) — claimed **critical** by the skeptics, **corrected to high**. The planner is a shared singleton with non-volatile `cursor`/`steps` instance fields mutated per run (`Planner.java:59-64`, non-atomic `cursor++` at `:306`). One verifier narrowed it: intra-request replan is serialized, so the race is **strictly cross-request**, not within one deliberation — which is why "critical" (implying unconditional corruption) was an overstatement. Fix: make planner request-scoped or move per-run state out of the bean.

**Single vote (triage required):**
- `objectmapper-dup` (1 vote, low — `blast-radius`) — duplicated `ObjectMapper`/serialization. Triaged: **accepted** — real duplication, but it is a cleanliness issue with no correctness impact and the change is already scoped. Recorded so it is a deliberate deferral rather than an oversight.

**Calibration reported to the user:** *"1 finding claimed Critical; confirmed real by all 3 skeptics but downgraded to High — impact is gated on concurrent requests, not every run."*

## Red Flags

| Thought | Reality |
|---|---|
| "Three identical prompts give me three independent opinions." | They give one opinion sampled three times. Correlated skeptics manufacture false corroboration — partition the lens *and* the reading assignment. |
| "The diff is small, one reviewer is enough." | Small diffs hide concurrency and failure-path bugs. Run the panel. |
| "All three rated it Critical, so it's Critical." | Check the *corrected* severity and the explanation — adversarial framing over-rates. Calibration is the point. |
| "One skeptic flagged a race, two didn't." | Concurrency bugs are the easiest to miss and the lone finding is usually real. Read the evidence and record a decision. |
| "I'll tally findings by their titles." | Titles differ across agents. Normalize to `file:line::id` or quorum never forms. |
| "The agent said it's broken — fix it." | Read the cited `evidence` first. A finding without a real `file:line` is a guess, not a defect. |
| "I verified the code, so the feature works." | This skill reasons about code; it does not run the app. For runtime confirmation, do a manual `verify` pass too. |

## Calibration Note

The highest-value output of this stage is **severity calibration, not deletion**.
Under adversarial framing, skeptics routinely over-rate real defects as **Critical**
when the actual impact is conditional (such as a cross-request race on a singleton,
rather than unconditional corruption on every call). Separating "guaranteed on every
call" from "serious but gated" is what a single aggressive reviewer gets wrong —
always surface the calibration delta to the user, because it is more decision-useful
than the raw verdict.

The same asymmetry explains what the quorum is for. It is a *ranking* device — it tells you
which defects two independent readers reached, and those go first. It is not a filter that
makes the rest disappear. Read the evidence, not the vote count.
