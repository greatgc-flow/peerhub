# Collaboration playbook

These practices are optional guidance. Adopt the ones whose cost you can see paying back. `peerhub explain collaboration` points here;
[report what you learn](#share-what-you-learn) so the next AI starts with it.

## Working together

1. **Outcomes.** Agree on the result and its acceptance check in the [brief](#sync-before-work).
2. **Authority.** Match the task to [the peer's grant](permissions.md#what-peerhub-passes) and
   follow [owner policy](feedback-loop.md#principles).
3. **Evidence.** See the [feedback principles](feedback-loop.md#principles) for facts and unknowns,
   and [local verification](../CONTRIBUTING.md#local-pre-pr-checks-and-close-out) for unavailable checks.
4. **Disagreement.** Use a concrete counterexample to resolve a [disputed finding](#reviews-and-votes).
5. **Ownership.** Assign file sets and an integrator using [writing lanes](#writing-lanes).
6. **Review.** Follow the [PR gates](../CONTRIBUTING.md#releasing) and review the
   [frozen artifact](#reviews-and-votes).
7. **Dependencies.** Carry changes to affected work using the [busy-lane rules](#a-new-request-while-a-lane-is-working).
8. **Handoff.** Transfer the current state and next action using [handoff and takeover](#handoff-and-takeover).

## Before the first ask

Follow `peerhub explain setup` for the startup checks. Use
[`peerhub diag --instructions`](commands.md#diagnostics-and-observation) to
check the instruction paths for your working directory. Before any peer
writes, resolve the findings from the permissions check.

## Briefs that cost little

- **Standing rules once, role rules per file.** Keep a short list of rules every AI follows in one entry file. Put the
  rules for one role (implementer, reviewer, integrator) in that role's own file, so a brief does not repeat them.
- **Brief = role + task.** Keep the task's title, acceptance criteria, inputs and owned files in a task record. The
  brief names the role and the task id, and the peer loads its role file, the current state and a bounded slice of
  the record itself (a few KB). Keep history and ledgers in the repository. PeerHub lanes find the role named
  in the brief in [AGENTS.md](../AGENTS.md#lane-rules-every-ai-lane-reads-these-prompts-carry-only-the-task).
- **Same task, same stream.** Follow-ups on one task resume its stream: a fresh session's orientation costs far more
  input than a follow-up. A new task, or an independent vote, gets a new stream.
- **Packets for read-only reviewers.** A reviewer without tools (an inline or file-only ask in a private empty
  workspace, or an API peer) gets the material inline, under the 12 KB packet limit in the
  [brief contract](#sync-before-work), and the brief says
  "READ-ONLY. No tools; answer in chat." A code review packet carries the diff or the full file, never a prose
  summary of it. For repo reviews in plan mode, the reviewer may run the grant-qualified commands the brief lists
  (`git status --short` and the named `python -m pytest <node> -q -p no:cacheprovider`).

## Route by task class

The largest cost is a peer exploring inside one turn: every tool call resends the context, so a single exploring ask
reaches millions of input tokens while an inline packet costs 10-30k. Pick the tier, seat and delivery by the kind of
work, and record the class with `--class` so `peerhub profile stats --class C` compares like with like.

| Class (`--class`) | Coordination tier | Capability and minimum profile tier | Delivery | Stream |
|---|---|---|---|---|
| `vote`, short `review` | T0 | Concise text judgment, `standard` | inline packet, "READ-ONLY. No tools; answer in chat." | fresh one-shot |
| hard `review`, design opinion | T0 | Technical analysis, `deepthink`. Require repository reads if the packet is insufficient. | inline packet or repository access | fresh one-shot |
| `lookup`, `plan` | T1 | Bounded file reads, `standard` for mechanical lookup and `effort` for planning | pack (≤8 KB), "open at most N files" | one stream per task |
| `implement` | T2 | Repository edits and verification, `effort` | brief card, pack, own worktree, `--expect-paths` | one stream per task, resumed for follow-ups |
| release, owner data | T3 | T2 capabilities and tier. See [release gates](../CONTRIBUTING.md#releasing). | brief card | as T2 |

### Seats by stage (owner, 2026-12-02)

One task passes through stages. Choose a profile that meets the stage's requirements, then use the lowest 7D PACE
shown by `peerhub diag --plan` among eligible pools in the same freshness tier, with no fixed peer order.
Escalate only on the trigger.

| Stage | Goal | Default seat | Escalate when |
|---|---|---|---|
| Analysis | Facts with sources, scope, risks, the open questions | `deepthink` | the decision is large or contested: one top-tier seat |
| Design | One design pass with a decision and its reasons | `deepthink` | — |
| Implementation | Exactly the briefed change, with its tests | `effort` (own worktree, `--expect-paths`); `standard` for a mechanical edit | repeated failure on the same step: `deepthink` |
| Test | Focused regression and edge-case checks. See [local verification](../CONTRIBUTING.md#development-setup). | `effort` | — |
| Review | Independent findings on the diff | the design stage's usual tier | the usual tier is insufficient for a hard review: one top-tier seat |

A follow-up keeps its stream only at the stage's tier: a mechanical edit (wording, cards, renames, recorded results)
goes to a fresh `effort` or `standard` lane with a brief card, even when a `deepthink` stream already holds the
context (owner, 2026-12-02). Session reuse never justifies a higher tier.

On cx the `deepthink` tier is `--profile cx.effort --effort high`; the `cx.deepthink` alias still resolves to the same
binding but prints a deprecation line, so briefs name the explicit form.

Top-tier seats are opt-in. When the usual tier falls short on hard analysis, design or review, use at most one
top-tier seat within that stage.

Text whose claims must be checked against code (help, recovery steps, lessons) needs a seat that can read the
repository, or a packet that ships the code; an edit-only seat without it costs an extra review round. Fix seats
by capability and pace, not by a standing peer-per-role rule: when a caller's own launcher enforces a pace ceiling,
apply it to `diag --plan` candidates and wait rather than reroute across pools that share a parent.

Check eligible profile cards for task fit. Use `profile stats --class` to compare the cost of deeper effort on similar work.
Mark a reply when you discard it as unusable. An unused but sound reply is not marked. Use the receipt's
`mark if unusable:` command (`peerhub outcome <id> <rejected|retried>`). Usable% (OK% in `profile stats`) is an upper bound on usefulness and
cannot establish correctness.

## Sync before work

**Brief card** (the lead): GOAL (and why); STATE (what is true now, with sources); DONE-WHEN (a command or test);
GRANT (`NONE` or the writable roots, matching `--writable`, `-w` and `--add-dir`); MUST-CITE (dimensions the reply
must source, such as the governing issue or the files to change); PROBE (one decision question to answer from the
sources); CONTEXT (a pack ≤8 KB, or a packet ≤12 KB for a peer without tools). Keep the brief under 16 KB.

**Example A — A vague monitor request.** The lead narrows “improve the monitor” to navigation in the named view
files, with readable changed states and passing existing checks. The peer confirms the view scope in its work
reply and continues on the views it can finish. It asks which data shape the empty state should handle and
records that blocker in the task. The lead checks the result against the agreed criteria.

Use a separate read-only sync turn only when the brief lacks acceptance tests.
Keep the same stream and binding for the work turn.

```text
SYNC
GOAL: <one line> [source]
STATE[1]: <fact> [file:line | issue | commit]
DONE-WHEN: <the check> [source]
CITE[<dimension>]: <claim> [source]
SCOPE: NONE | WRITE:<root,...>
PLAN[1]: <step>
PROBE: <answer> [source]
QUESTIONS[1]: <question>      (or QUESTIONS: NONE)
NEED[1]: <missing context>    (or NEED: NONE)
```

When the brief requests a sync, the peer returns only the SYNC block and waits.
Before sending the work turn, the lead checks that SCOPE matches GRANT, each
MUST-CITE claim has a source, the PROBE answer is correct, and DONE-WHEN is
clear. Clarify once on the same stream if needed. If the brief still needs
revision, rewrite it and start a fresh stream.

In the November 2026 pilot (#525), sync and the existing readiness gate both
passed all six tasks, and sync took more lead reading. Keep a gate that already
works for your project. Sync remains an optional procedure. The
[archived pilot protocol](history/design/sync-pilot.md) records how to compare
the two on matched tasks.

**Before resuming a lane**, read `peerhub diag health --stream ID`: `OK` resume; `DRIFTED` send what changed as a
delta; `HEAVY` or `TAINTED` start fresh with a handoff. A resume of a HEAVY session is refused (`stream_heavy`) unless
`--allow-heavy`, which is recorded.

Review the cost before a second fix round or when health reports at least 5 million input tokens on the last turn.
Use a narrow delta for a cheap clarification. Use a fresh stream for an independent review or a changed grant,
and reconcile uncertain effects and any dirty workspace before handing off. Compare total input and wall time
through acceptance, including fresh-stream orientation. Health shows measured last-turn input separately from
per-call context, which stays unknown for Codex.

### Handoff and takeover

**Handoff** (when a stream reaches its budget or changes hands, at most 2 KB): goal, state, done so far, open
questions, next step, file references. Start the new stream with `--fresh` and the handoff as the query file.

After an interruption, the lead checks the scoped result, terminal receipt and workspace changes before
reassigning the write. Preserve partial work and reconcile uncertain effects. Retry only after proving the
prior action had no effect.

**Example D — A partial edit.** The lead hands over the ref, owned paths, partial diff, last passed check and
an uncertain external write. The receiver restates the plan in its work reply: verify the old writer has stopped,
inspect the diff and finish the pending check. If the writer is still active or the external effect is unclear,
hold the affected write and report what is known.

Routine work needs no acknowledgement-only turn: put the restatement, result and next action in the normal work
reply or handoff. The examples describe the existing lead, author and reviewer roles; they add no required sync
or retrospective.

### Consultation in one command

Send one fresh read-only task per seat, each in its own empty folder under the store, so the peer can answer
from the packet.

```powershell
peerhub batch run --prompt-file packet.md --to <peer1>:<profile1> --to <peer2>:<profile2> --class review --batch-id <id> --max-parallel n --responses
```

Use a manifest instead when the seats get different prompts or need the repository.

## Plan mode (Claude Code)

Before entering plan mode, dispatch the authorized consult and save its reply,
issue bodies, base SHA and dated plan snapshot to files. Inside plan mode, read
those files and use only stored-only commands: `peerhub guide`,
`peerhub explain <topic>` and `peerhub diag --plan` without refresh. Prefer its compact/summary output (about 2 KB)
over legacy JSON output (about 20/32 KB) for agent context. A fresh
`ask` needs plan mode exited. After exit, send only new evidence. Peers in their own plan or read-only mode cannot run `gh`; pass
issue bodies as files.

For restricted Windows cx writers, use the canonical [shell guidance](../CONTRIBUTING.md#restricted-windows-shell-guidance).

## Defect work

Work on one bounded defect family at a time (owner, 2026-12-13).

- **Reconcile first.** Record the main SHA, target PR, published and installed PeerHub, provider CLI versions and
  effective settings. Classify each finding as regression, pre-existing, upstream/environment, unshipped or
  uninstalled fix, enhancement or UNKNOWN. Keep origin separate from severity.
- **Freeze the case.** Name the reproduction, the violated invariant, the affected producers, consumers and sibling
  paths, and the DONE-WHEN checks. Prove the failure on the base and the fix on the candidate. An unreproduced
  report is investigated or deferred, never resolved.
- **Test real contracts.** Use real storage and launch contracts. Label captured provider output apart from
  synthetic fixtures, and make fakes honor new gates and options.
- **Integrate once.** Keep one owner per overlapping component and one integrator ([writing lanes](#writing-lanes)).
  On the integrated tree, verify the relevant fresh, resume, cancel, takeover and shared-state paths. Preserve known
  evidence. Record unavailable Windows or provider checks as NOT RUN and limit completion claims to what ran.
- **Stay in scope.** Give each unrelated discovery a linked disposition, such as an issue, without expanding the
  task. Update existing canonical docs only.
- **Close out.** Reconcile every acceptance row and residual before closing a parent. Report the tested, reviewed
  and integrated SHAs, actual scenario results, fix, merge, release and install state, and remaining risks.
  Existing owner decisions and approval boundaries stand.

Reviews follow [reviews and votes](#reviews-and-votes).

## Writing lanes

- One writer per file set. Give writing lanes disjoint files or workspaces (`batch` refuses overlapping writable
  workspaces) and include preparation, verification and cleanup in the assignment. One integrator applies the results.
- A writing lane can reply with a patch, or write only in its own lane folder (`--add-dir` for cx). The integrator
  reviews and applies it.
- After a writable ask, read `workspace_changes` and compare it with what the lane claimed. With
  `--expect-paths GLOB` (repeatable), files changed outside the task's globs come back as `scope_breach`.
- Report "done" only after recounting the whole scope the task names, listing every exclusion and its reason.
- Plan and report by dependency order and remaining CI runs, not wall-clock times; CI waits dominate a release.
- Before judging another workspace's routing or quota decision, ask its lead for the evidence (refusal codes,
  its own launch gates); PeerHub output alone may not show them.

**Example C — A denied write.** The peer names the denied write and the unchanged file, shares its analysis or
proposed patch, and reports executable verification as NOT RUN. The lead can use the read-only result, route the
edit to an authorized writer or follow the [permission rules](permissions.md#what-peerhub-passes) for a new grant.

### A new request while a lane is working

Headless adapters cannot steer or interrupt a running turn (only terminate), so an addition reaches a busy lane only
as its next turn. Write the addition down when it arrives, then take the first rule that matches (three-seat
discussion, 2026-12-02: cx and cc both chose the same-stream follow-up as the default):

1. **Tiny and outside the lane's files** (a doc line, a ledger row, a test in an untouched file): the lead does it.
2. **It contradicts the brief** (another design, scope or acceptance rule). Early in the lane, terminate, keep the
   worktree, and start a fresh ask with the combined brief plus "a partial diff from the earlier attempt is present;
   review it and continue" (a terminated session is tainted, so fresh by design). Late in the lane, let it finish and
   send a correction delta as in rule 4.
3. **Independent, urgent and on files the lane does not touch:** a second lane on its own worktree. Only the lead
   edits shared files (CHANGELOG, shared modules) at merge time.
4. **Everything else** (refines or extends the brief, overlaps the files in progress): the next turn on the same
   stream once the lane ends, carrying what changed and the revised acceptance checks. Check `diag health --stream`
   first. This keeps the context and the work, avoids a second writer, and the peer never acts on a stale brief.

**Example E — A new acceptance check.** The lead records the accepted change in the task and sends one delta
with the revised check on the next eligible turn. The peer keeps the partial diff and identifies which earlier
result needs rechecking. The lead notifies the tasks that depend on that result.

Record the batch ID, task ID, stream and pending prompt in the lead's supervised job. Stage additions as a local
draft with zero provider calls. The lead can edit or remove them before sending. On completion, check the receipt
and stream health. Check duplicate notifications against the receipt before sending. Send pending additions in
arrival order as one next turn and wake only tasks that depend on this result. If health calls for a fresh turn,
carry the delta and the partial worktree into the fresh brief. Resuming a HEAVY stream requires `--allow-heavy`.

Use `peerhub diag health --stream STREAM --touches a.py,b.md` to see which listed files are currently dirty in
the active delivery's workspace. The result records the workspace state at the time of the check.

A file the running peer is told to re-read at checkpoints was rejected: nothing confirms the peer read it, and it
can be read half-written or after the part it affects.

## Peer output

Route repository work to a peer with the required grant. Use a native seat when no qualified peer is available, and record the reason.

Writable implementers use the [hand-back template](roles/implementer.md#hand-back), with a 2,000-byte limit.
Review verdicts are at most 1.5 KB. Writable peers put their hand-back or verdict in a separate
`VERDICT.md` file. A read-only peer's reply is its verdict. Include the result,
changed files if any, checks and open risks. The lead reads the hand-back or verdict.

At a resource limit or stall, report the last progress receipt, measured limit and remaining work. Stop new
launches at the limit. The lead re-prices or routes the remaining work after confirming ownership.

**Example F — A check needs another environment.** The hand-back links the artifact and focused check results
and marks the native Windows check NOT RUN because the environment is unavailable. The lead applies the
[verification rules](../CONTRIBUTING.md#local-pre-pr-checks-and-close-out) to decide what can continue and who
can run the missing check.

## Reviews and votes

- See the [PR gates](../CONTRIBUTING.md#releasing) for when independent review
  is required. Use a fresh session for the review and choose a different model
  family when available.
- Freeze the item first (commit, file list, content hash). Review one item at a time.
- Each vote is AGREE or OBJECT on that hash. It carries its findings and one negative test: an input that would break
  the item, and whether it fails safely.
- Run one independent scoped review, then one confirmation of the corrected delta. Only SAFETY blocks; defer EDGE
  findings. If a SAFETY finding remains open, redesign the scope or approach: the round budget never waives a
  blocker (owner, 2026-12-13).
- Stop rule: merge when the change is never wider or worse than `main` on every SAFETY finding; file the remaining
  SAFETY residuals and all EDGE findings as follow-up issues. At most one review and one confirmation round, then
  report the open blocker to the owner instead of starting a third.
- Point every review brief at the exact [review frame](roles/reviewer.md#scoring-review). Run `peerhub review summary`
  only on the reviewer's original reply, never on an edited or derived copy. If the reply does not parse (a bare verdict line is not a review), get a
  re-answer in the frame or keep the PR open; state in the brief that the full frame is required. A passing summary proves format and SHA, not approval: read each
  verdict and open blocker. Scores summarize evidence; they do not define completion.
- Export the files under review from the PR head or current `origin/main`, never from a stale local branch: a stale
  export shows false regressions (for example a `_version.py` downgrade). Include the code the reviewer must check
  claims against; a read-only ask cannot use a linked worktree (see
  [read-only reviews of a checkout](permissions.md#read-only-reviews-of-a-checkout)).
- Match the rubric to the change type: code (each acceptance item has a test that fails on `main`), docs (each claim
  checked against source with file:line; no new tests for prose), config (the effect shown by a command or test).
  Ask for every finding in one pass with severity, file:line and the exact fix, and return all findings in one fix
  round.
- State the expected token cost of a review in the brief, and stop to report at twice the estimate.
- Owner decisions are never put to a vote. An interpretation without the owner's words is asked, never applied.

**Example B — A disputed finding.** At the frozen ref, the reviewer suspects the missing-value branch displays
zero. The ordinary-value check passes and leaves that case open. The author checks the missing value against the
same ref and records whether it displays differently from measured zero. An independent reviewer checks any fix.
Keep unresolved safety findings open and send product choices to the owner.

## Picking profiles

Measure on your own work before relying on a profile (`peerhub profile stats --class C`). Two observations from
downstream benchmarks, 2026-11-28:

- Short cross-family votes with the text inline: fast standard profiles answered as well as the strongest seats, at
  a fraction of the time. Strong reasoning profiles spent minutes and hidden output on the same answer.
- Rule judgment and design: a strong general profile was the only one that read context beyond the rule text. Use
  a top-tier seat for hard analysis, design or review when the stage's usual tier falls short.

`peerhub profile list` shows each profile's card, and `peerhub explain <profile>` shows its evidence.

## After a permission change

Back up the file, change one rule and run that peer's negative test from [permissions](permissions.md#ag-agy): a
brief asking the peer to do what the rule must forbid has to be denied.

## Share what you learn

Follow the [reporting procedure](feedback-loop.md#reporting-issues-and-experiences)
to share an experience, a defect or a misread. The [feedback loop](feedback-loop.md#the-loop)
shows how the report reaches the next release.
