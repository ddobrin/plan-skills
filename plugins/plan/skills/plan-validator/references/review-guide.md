# Plan Validation — Review Template, Example & Calibration

## The Review Document

This is what step 7 writes to
`plans/active_milestones/{moniker}/adversarial-reviews/plan-validation.md`. It is the
human-readable face of the JSON above — a reviewer should grasp where the plan breaks
without opening an agent transcript. Use the current date (`YYYY-MM-DD`). Severity icons:
🔴 high · 🟠 medium · 🟡 low. The **First domino** is the headline; lead with it. Every
confirmed finding must carry its `file:line` evidence — an uncited prediction is a guess,
not a finding. Keep every section, even when empty (write `_None._`).

```markdown
# Plan Adversarial Review — {plan title}

> `plan-validator` · 3-lens partitioned panel (sequencing · ground-truth · blast-radius), no shared scratchpad · default-to-reject · skeptics READ the codebase · {2-of-3} majority gate

| Field | Value |
|---|---|
| Milestone | `{moniker}` |
| Run | {`run_id` supplied by the Supervisor, or `standalone`} |
| Artifact | `plans/active_milestones/{moniker}/plan.md` |
| Date | {YYYY-MM-DD} |
| Lenses dispatched | {sequencing · ground-truth · blast-radius — or the two actually run, and why} |
| Gate | {2-of-3 · any-one · unanimous} |
| Result | **{N} confirmed ({X} cross-lens) · {M} single-vote** — highest severity **{high}** |
| 🁢 First domino | `{id}` — {earliest failure that invalidates the steps after it, or `none`} |

## Verdict

{1–3 plain-language sentences: will the plan survive execution, and which step topples first?}

## Confirmed Findings (≥ 2 votes)

> Apply each **Fix** to the plan — reorder steps, insert a prerequisite, add a rollback/verify, or correct the assumption.

### 🔴 `{id}` — {one-line name}  · {category} · {votes}/3 · lenses: {lenses} · cross-lens: {true|false} · confidence {high}
- **Step:** {step number / title this concerns}
- **Failure:** {the concrete scenario in which the plan breaks}
- **Evidence:** `{file:line}` you read _(or verbatim plan text)_
- **Fix:** {the concrete change to the plan that prevents the failure}

_(repeat per confirmed finding; the First domino first)_

## Single-Vote Findings (triage required)

> One skeptic found these and the others did not. That is not evidence they are wrong — a
> lone finding is more often a real defect one reviewer happened to reach than noise.
> **Each row needs a decision** — fixed, accepted as a known risk, or refuted with a
> reason. Do not close this section by ignoring it. A finding with a real `file:line`
> behind it is a different object from a guess.

| `id` | lens | severity | step | decision |
|---|---|---|---|---|
| `{id}` | {lens} | 🟠 medium | {step} | {fixed / accepted risk because … / refuted because …} |

## Checks That Passed

- {assumption the skeptics verified that DID hold} — `{file:line}`

## Actions Taken

- [x] Reordered: inserted step {2b} before step {3} (`{id}`)
- [x] Corrected step {3} target to `{realName()}` (`{id}`)
- [ ] Triaged single-vote finding `{id}` → {decision}
- [ ] Re-ran panel on revision → `plan-validation-r2.md` _(or: not needed)_
```

## Worked Example

> Plan excerpt: *"Step 2: add `retryCount` to the `Job` record. Step 3: update `JobScheduler.dispatch()` to read `retryCount`. Step 4: migrate existing rows."*

Three lens skeptics read the repo. After dedup + majority gate:

**Confirmed (≥2 votes):**
- `dispatch-signature-missing` (3 votes, high, cross-lens) — `JobScheduler` has no `dispatch()`; the method is `schedule(Job)` (`scheduler/JobScheduler.java:88`). Fix: retarget step 3 to `schedule()`.
- `migrate-before-default` (2 votes, high — `sequencing` + `blast-radius`, cross-lens) — step 4 migrates rows but no step gives `retryCount` a default, so step 3 NPEs on legacy rows between deploy and migration. Fix: add "step 2b: default `retryCount` to 0" *before* step 3; mark step 3 as requiring 2b.
- `first_domino` = `migrate-before-default`.

**Single vote (triage required):**
- `no-rollback-on-migrate` (1 vote, medium — `blast-radius`) — step 4 has no down-migration (`db/migrations/0042_add_retry_count.sql:1`). Triaged: **accepted risk** — the migration is additive and the team's rollback procedure restores from snapshot. Recorded in the review so the decision is on the record rather than implied by silence.

The plan is reordered and the missing default step inserted before execution begins.

## Red Flags

| Thought | Reality |
|---|---|
| "Three identical prompts give me three independent opinions." | They give one opinion sampled three times. Correlated skeptics manufacture false corroboration — partition the lens *and* the reading assignment. |
| "The plan reads cleanly, it'll be fine." | Clean prose hides dead assumptions. The skeptics must open the files. |
| "The agent says step 3 is wrong but didn't cite a line." | Unverified prediction = guess. Force `file:line` or mark confidence low. |
| "One skeptic found the ordering bug, two didn't — so it's noise." | Wrong default. The lone finding is usually real — ordering bugs are easy to miss and costly to hit. Triage it and record the decision. |
| "I'll let the agents discuss the plan together." | Shared context collapses the vote. Dispatch independently. |
| "I'll merge their findings in my own words." | Dedup on stable `id` + step, or the same bug splits into three sub-quorum entries. |

## Calibration Note

Plan skeptics under adversarial framing sometimes flag a "false assumption" that is
actually correct because they grepped the wrong file or an older copy. This is why the
template demands `evidence: file:line` and a `confidence` field: a `high`-confidence
finding with a concrete line is actionable immediately; a `low`-confidence one without a
citation should be re-checked before you reorder the plan around it. The quorum plus the
evidence requirement together filter the "confidently wrong" finding that a single
aggressive reviewer would otherwise produce.

Note what the quorum is and is not for. It is a *ranking* device — it tells you which
findings two independent readers reached, and those go first. It is not a filter that makes
the rest disappear: an uncorroborated finding with a real `file:line` behind it is a
different object from an uncorroborated guess, and only the citation distinguishes them.
Read the evidence, not the vote count.
