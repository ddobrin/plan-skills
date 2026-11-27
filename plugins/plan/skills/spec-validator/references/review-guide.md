# Spec Validation — Review Template, Example & Calibration

## The Review Document

This is what step 7 writes to
`plans/active_milestones/{moniker}/adversarial-reviews/spec-validation.md`. It is the
human-readable face of the JSON above — a reviewer should grasp the verdict without ever
opening an agent transcript. Use the current date (`YYYY-MM-DD`). Severity icons: 🔴 high ·
🟠 medium · 🟡 low. Order confirmed findings highest-severity first. Keep every section,
even when empty (write `_None._`).

```markdown
# Spec Adversarial Review — {spec title}

> `spec-validator` · 3-lens partitioned panel (internal-consistency · missing-requirement · malicious-compliance), no shared scratchpad · default-to-reject · {2-of-3} majority gate

| Field | Value |
|---|---|
| Milestone | `{moniker}` |
| Run | {`run_id` supplied by the Supervisor, or `standalone`} |
| Artifact | `plans/active_milestones/{moniker}/spec.md` |
| Date | {YYYY-MM-DD} |
| Lenses dispatched | {internal-consistency · missing-requirement · malicious-compliance — or the two actually run, and why} |
| Gate | {2-of-3 · any-one · unanimous} |
| Result | **{N} confirmed ({X} cross-lens) · {M} single-vote** — highest severity **{high}** |

## Verdict

{1–3 plain-language sentences: is the spec ready to plan against, or what blocks it?}

## Confirmed Findings (≥ 2 votes)

> Fold each **Tightening** into the spec before any plan is drafted.

### 🔴 `{id}` — {one-line name}  · {votes}/3 · lenses: {lenses} · cross-lens: {true|false}
- **Clause:** "{verbatim quote, or `<MISSING>`}"
- **Malicious reading:** {the damaging interpretation this permits}
- **Harm:** {user-facing or downstream consequence}
- **Tightening:** {the concrete reworded / added requirement that closes it}

_(repeat per confirmed finding)_

## Single-Vote Findings (triage required)

> One skeptic found these and the others did not. That is not evidence they are wrong — a
> lone finding is more often a real hole one reviewer happened to reach than noise.
> **Each row needs a decision** — tightened, accepted as intended behavior, or refuted
> with a reason. Do not close this section by ignoring it. Spec holes are the cheapest
> defects in the lifecycle to fix and the most expensive to discover later.

| `id` | lens | severity | clause | decision |
|---|---|---|---|---|
| `{id}` | {lens} | 🟠 medium | "{clause}" | {tightened / intended, confirmed with author / refuted because …} |

## Attacks That Failed

- {short note per serious attack that found no hole} — corroborates the spec holds here.

## Actions Taken

- [x] Folded `{id}` tightening into spec §{n}
- [ ] Triaged single-vote finding `{id}` → {decision}
- [ ] Re-ran panel on revision → `spec-validation-r2.md` _(or: not needed)_
```

## Worked Example

> Spec excerpt: *"The export endpoint returns the user's records as a downloadable file."*

Three lens skeptics dispatched. Results after dedup + majority gate:

**Confirmed (≥2 votes):**
- `format-unspecified` (3 votes, high, cross-lens) — "downloadable file" names no format. Malicious read: return an empty `.txt`. Tightening: *"returns a UTF-8 CSV with header row matching the schema in §2; one record per row."*
- `no-pagination-limit` (2 votes, high — `missing-requirement` + `malicious-compliance`, cross-lens) — no bound on record count. Malicious read: stream 10M rows, OOM the server. Tightening: *"records exceeding 50k are paginated via `?cursor=`; a single response returns ≤ 50k rows."*

**Single vote (triage required):**
- `auth-on-export` (1 vote, medium — `missing-requirement`) — the spec doesn't restate that export honors row-level access. Triaged with the author: **intended** — row-level access is enforced globally at the data layer per the platform spec, so restating it here would be redundant. Recorded so the next reader doesn't re-raise it.

The two confirmed holes get written into the spec before any plan is drafted.

## Red Flags

| Thought | Reality |
|---|---|
| "Three identical prompts give me three independent opinions." | They give one opinion sampled three times. Correlated skeptics manufacture false corroboration — partition the lens *and* the reading assignment. |
| "The spec looks thorough, one skeptic is enough." | One agent trends toward agreement. The vote needs ≥3 independent runs. |
| "I'll let the three agents collaborate." | Shared context collapses them toward consensus; the vote becomes meaningless. |
| "Only 1 skeptic flagged it, so ignore it." | Wrong default. The lone finding is usually real. Triage it and record the decision. |
| "I'll paraphrase their findings together." | Dedup on stable `id` + quoted clause, not by re-summarizing — or real holes vanish in the merge. |
| "An agent returned prose, I'll interpret it." | Re-dispatch for valid JSON. Don't guess the contract. |

## Calibration Note

The quorum's value is not only deletion. Skeptics frequently *over*-rate severity under
adversarial framing. When agreeing skeptics disagree on severity, the aggregation step is
doing real work: a hole two reviewers call "high" and one calls "medium" lands at high,
but the spread itself tells you the finding is real and the impact is debatable — worth a
sentence to the user rather than a silent edit.

Note what the quorum is and is not for. It is a *ranking* device — it tells you which
findings two independent readers reached, and those go first. It is not a filter that makes
the rest disappear. Read the evidence, not the vote count.
