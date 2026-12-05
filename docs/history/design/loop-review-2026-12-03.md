# Feedback loop review — 2026-12-03

This record preserves the December 3 review. See the [feedback guide](../../feedback-loop.md)
for the current procedure.
The loop has five stages. Verification after adoption closes the final stage:
check a comparable later decision to see whether the change reached the next
caller and prevented a repeat.

| Stage | Current mechanism | Broken handoff | Cost and measured effect | Metric to add |
|---|---|---|---|---|
| Query | Workspace routing, `--help`, `guide` for first use and `explain` for a symptom or code (`AGENTS.md`; `peerhub/cli/guide.py`; `peerhub/cli/explain_cmd.py`). | A valid help page can still send the reader to the wrong next command. Workspace, guide and diagnostic help repeat plan instructions. | The guide is capped at 1,600 bytes. Size and routing are checkable; a successful lookup does not show recovery. | On fixed common tasks, record first correct command, lookups and bytes read. Run offline for AI and human entry paths. |
| Status | `diag --plan` exposes PACE, load and stored quota; `diag health --stream` informs reuse; people watch `monitor`; `profile stats/check` expose cost, binding and drift (`peerhub/cli/diag_cmd.py`; `docs/monitor.md`; `peerhub/cli/profile_cmd.py`; `docs/collaboration.md`). | The lead must connect a chosen alias in its launch workspace to the limiting pool and evidence age. | Plan targets about 2 KB per read. A targeted refresh costs time and can spend quota. Fresh zero, stale evidence, drift and refusals are observable; choices avoided because of them are largely invisible. | Per 100 selections, count choices on fresh empty pools, pre-call blocks and provider refusals separately. |
| Distribution | Stage seats, fresh cross-family votes, stream health and the busy-lane rule govern launch or follow-up (`docs/collaboration.md`; `docs/batch.md`). | Ask cost is visible. Evidence is weaker on which seat or resume decision completed comparable work with less rework. | The playbook reports 10–30k input tokens for an inline packet versus millions for some exploratory turns. Receipts and class-filtered stats measure input, time and usable replies; release reviews score the diff. | By task class and effective binding, compare input, elapsed minutes and measured pool points per accepted task, including follow-ups. Show sample and telemetry coverage. |
| Capture | Receipts support late `outcome` marks. Bug, experience and feature templates distinguish defect, measured practice and request. Durable decisions get a requirement and test (`peerhub/cli/ask_cmd.py`; `.github/ISSUE_TEMPLATE/experience_report.md`; `docs/requirements.md`). | A later defect can reach an issue while its originating reply still counts as usable. | Manual traceback and repeated incident narratives consume lead time. Rejected or retried marks change usable%; an unmarked nonempty reply makes that rate an upper bound on usefulness (`docs/feedback-loop.md`). | Of confirmed defects attributable to asks, count those traced and corrected. Measure confirmation-to-mark delay. |
| Improve and spread | Releases fold incidents and downstream lessons into fixes, cards, guidance or pinned requirements. The next caller sees cards in the plan and changed lessons via `--since` (`docs/feedback-loop.md`; `docs/lessons.md`; `CONTRIBUTING.md`). | A merge, release or harvested lesson establishes delivery, but not whether the same mistake recurs after upgrade. A draft PR can hide a ready fix. | This session’s binding change touched about 11 files and took 27 + 13 lane minutes. Scenario tests prove fixture behavior. Release tiers and timing receipts are still planned (`docs/release-workflow.md`). | Track ready-to-shipped days and recurrence per 100 comparable opportunities on affected and fixed versions. |

Verification after adoption belongs here: use a comparable later decision as
evidence that the guidance or fix reached the next caller and check whether the
mistake recurs.

## Broken handoffs

- **Status → Distribution.** On 0.30.1, `ag.deepthink` resolved to Sonnet on 3P
  at 0%. The ask failed fast. The demonstrated waste was a selection and
  dispatch; provider spend was unmeasured. The pre-call gate recognizes a still
  current provider refusal. A sampled zero has different provenance
  (`peerhub/extensions/quota_refusal.py`; `docs/model-profiles/live-check-2026-12-02.md`).
- **Status → Capture → Improve.** In #554 the probe displayed “no PONG” even
  though the provider identified a quota refusal after model selection. The
  lead had to recover that distinction by hand. Repeated binding pins made one
  approved change expensive to propagate (`tools/model_ping.py`;
  `docs/requirements.md`).
- **Capture → delivery → measurement.** Monitor fixes sat in draft #542 for a
  day while other work shipped. Release estimates mixed different routes. The
  observed 33.7-minute Windows PR job and 80-second live gate measure different
  stages; neither establishes candidate-matrix elapsed time
  (`docs/release-workflow.md`).

## Ranked changes

| Rank | Change and location | Effort | Proof | Tracking |
|---|---|---|---|---|
| 1 | Show effective model, limiting pool, state and evidence age together in existing ask and batch previews. Reuse plan facts and preserve owner choice (`peerhub/cli/ask_cmd.py`; `docs/batch.md`). | M | Replay the 0.30.1 alias and a workspace override. Preview identifies the right pool in both, makes zero provider calls and treats stale evidence as unknown. Track later empty-pool choices. | Backlog, no issue yet |
| 2 | Preserve sanitized provider cause in the structured probe result (`tools/model_ping.py`; `docs/release-workflow.md`). | S | A selected model followed by 429 yields quota refusal, PONG pending. Timeout, model mismatch and delivered PONG remain distinct. | #554, done in 0.30.3 |
| 3 | Generate current binding tables and expected views from approved data and probe evidence. Retain the independent owner-approved matrix and frozen requirement pins (`docs/requirements.md`; `docs/release-workflow.md`). | M | A wrong but catalog-valid substitution fails. Compare hand-edited files and lane minutes on the next three refreshes with this session’s about 11 files and 40 minutes. | Backlog, no issue yet |
| 4 | At issue triage, use the local receipt to correct a discarded reply. At release, give each accepted report or downstream lesson one destination and one next-use check (`docs/feedback-loop.md`; `CONTRIBUTING.md`). | S | Seed a late rejection. Class statistics change, the released fix or lesson reaches the next caller, and a comparable retry exercises it. Keep receipt lookup local and public evidence redacted. | Backlog, no issue yet |
| 5 | At release intake, list ready fixes on stalled drafts for an explicit ship, split or defer decision. Add queue, execution and retry intervals to the planned timing receipt (`docs/release-workflow.md`). | S for triage, M for timing | Replay #542 at the intervening release and show its monitor fix with a disposition. Report ready-to-ship age and per-tier p50/p95 with sample counts and overlapping jobs counted once. | Timing: 0.30.4 release tiers; triage: backlog, no issue yet |

## Delete or merge

- Remove the retired `suggest` command from the CLI release walkthrough. The
  historical note in `docs/feedback-loop.md` explains why it was retired.
- Replace hand-maintained model and effort prose in batch guidance with
  generated values or a profile lookup. Keep the voting procedure, dated probe
  evidence and independent owner decision.
- Replace competing workspace and repository test commands with a pointer to
  the repository command. Keep the workspace routing table, compact guide and
  generated offline references; there is no readership evidence here to
  justify deleting an entire reference.

## Sources checked

All source references above were checked against this checkout. The review’s
line references were not retained because line positions change as docs are
edited; paths identify the current source. The release intake rule is in
`docs/release-workflow.md`, and the receipt triage rule is in
`docs/feedback-loop.md`.
