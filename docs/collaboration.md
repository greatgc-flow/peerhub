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
  in the brief in [AGENTS.md](../AGENTS.md#lane-rules).
- **Brief from the source.** Quote the owner's sentence for a rule and name the file that holds it. A shortened or
  reworded rule keeps its conditions: who, where, from when and until when, in which case only, and what happens if it
  is missed. Use quotation marks only for text copied from the source. A temporary rule lives in one file and other
  pages link to it; when it changes, search for the old wording. Check a wording against its source before copying it
  to many files, and change status words line by line.
- **Do not pay for waiting.** A check after the cache expires writes the agent's context to the cache again.
  Where the tool wakes the session when the job ends, end the turn. A headless ask cannot wake after its turn ends,
  so wait in the foreground in as few calls as the tool allows. Ask a writing peer to test only the modules it
  changed and run the wide sets yourself, because in the peer those sets use up the ask's time limit.
  In one measured run, 255 waits across 98 agents wrote 73 million of the 102 million tokens written to the cache.
- **Same task, same stream.** Follow-ups on one task resume its stream: a fresh session's orientation costs far more
  input than a follow-up. A new task, or an independent vote, gets a new stream.
  Handle jobs that take only a few tool calls directly. One measured ask for a short note used 42,000 tokens.
- **Check the input set.** Count the files before handing them off and after copying them. On a case-insensitive
  filesystem, two names that differ only by case can leave the peer with an incomplete copy.
- **Bundle messages.** Send related updates together so that the recipient reads its context once for the group.
- **Packets for read-only reviewers.** A reviewer without tools (an inline or file-only ask in a private empty
  workspace, or an API peer) gets the material inline, under the 12 KB packet limit in the
  [brief contract](#sync-before-work), and the brief says
  "READ-ONLY. No tools; answer in chat." A code review packet carries the diff or the full file, never a prose
  summary of it. For file-backed reviews, the reviewer may run the grant-qualified commands the brief lists
  (`git status --short` and the peer's granted pytest form, e.g. `python -m pytest` on cc/cx or `python -I -B -m pytest` on ag).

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
binding but prints a deprecation line, so briefs name the explicit form. Its card says to avoid it as a first attempt:
on cx, start at `cx.effort`.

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

The PROBE's first check is that the task's inputs exist (the files, refs and records the brief names). A review brief
states the writer's grant, and a mandatory finding cites a file and line or a failing input.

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
questions, next step, file references. Start the new stream with `--fresh` and the handoff as the query file. After a
restart or `/clear`, tell the sessions that owe you a message how to reach you.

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

Use [batch votes and reviews](batch.md#votes-and-reviews-in-one-command) for inline consults and file-backed reviews.

## Plan mode (Claude Code)

Before entering plan mode, dispatch the authorized consult and save its reply,
issue bodies, base SHA and dated plan snapshot to files. Inside plan mode, read
those files and use only stored-only commands: `peerhub guide`,
`peerhub explain <topic>` and `peerhub diag --plan` without refresh. Prefer its compact/summary output (about 2 KB)
over legacy JSON output (about 20/32 KB) for agent context. A fresh
`ask` needs plan mode exited. After exit, send only new evidence. cx ([no usable network](permissions.md#cx-codex) for it by default) and sandboxed ag cannot run `gh`.
Pass issue bodies as files.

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

### Choose a working folder

Give each writable Git lane its own linked worktree and branch. Worktrees share Git objects with
the main checkout, so keep the common repository available while any lane uses it.

Run these commands from a full main checkout in Windows PowerShell or a POSIX shell. The example
uses a free sibling folder and a new branch based on local `main`. Stop if a command fails.
Use cone sparse checkout when you know the directories the edit and its tests need.

```sh
git worktree add --no-checkout -b lane/docs122 ../lane122 main
git -C ../lane122 sparse-checkout set --cone docs tests
git -C ../lane122 checkout
```

Use a full worktree when tests need files outside the cone, such as source, fixtures or
configuration, or when you cannot name all the needed directories. For a new lane, use
`git worktree add -b lane/docs122 ../lane122 main` in place of the sparse setup. To expand the
example lane in place, first check it for work to keep, then run
`git -C ../lane122 sparse-checkout disable`. Run the required tests from the resulting checkout.

Reuse a worktree for the same lane after its previous writer and child processes have exited.
Confirm the registered path and branch. Run `git rev-parse --path-format=absolute --git-common-dir`
from the main checkout and `git -C ../lane122 rev-parse --path-format=absolute --git-common-dir`
from the same shell. The two paths must match. Use the [cleanup checks](#clean-up-after-a-lane)
before changing the branch, base or cone. Stop on a dirty folder, unexpected branch, detached
commit, unfinished Git operation or files left by another account. Keep work on a named branch
or in a checked backup. A stash alone is insufficient for a handoff or removal.

For read-only reviewers, prepare a [Git-free export](permissions.md#read-only-reviews-of-a-checkout)
per ask and keep it frozen for the review.

### Run a writing lane

- One writer per file set. Give writing lanes disjoint files or workspaces (`batch` refuses overlapping writable
  workspaces) and include preparation, verification and cleanup in the assignment. One integrator applies the results.
- A writing lane can reply with a patch, or write only in its own lane folder (`--add-dir` for cx). The integrator
  reviews and applies it. When the patch travels as a file and the lane can hash it, the reply states its SHA-256 and
  the integrator applies only a file with that hash.
- After a writable ask, read `workspace_changes` and compare it with what the lane claimed. With
  `--expect-paths GLOB` (repeatable), files changed outside the task's globs come back as `scope_breach`.
- For tasks that process large inputs, put a memory limit in the brief and compare large lists with a set, sorted
  files or hashes. One measured grep process used 9 GB and left 1.7 GB free on a 32 GB host.
- If another session's process stalls the host, send its owner the PID, start time, working directory and command,
  along with a cheaper way to run the job. Let the owner stop it.
- Report "done" only after recounting the whole scope the task names, listing every exclusion and its reason.
- Quote a check together with the commit and version it ran on and the number of items it checked. No items, an
  unknown version or a result file of another commit means NOT RUN. If breaking or hiding the checked thing does not
  change the result, report the check as unverified. Commit in the same command as the test, joined with `&&`, and
  read the counts: a chain joined with `;` or a pipe can exit 0 after a failed test.
- After joining lanes, run the focused tests of every joined lane and produce the final output (package, rendered
  document) once before the commit: lanes that pass alone can fail together. If lanes share one full run and it fails,
  run only the failed test files on each lane to find the cause, then repeat the full run without that lane. If each
  lane passes alone, run the failed files on the joined tree without one lane at a time. Start new lanes from the main
  line, not from a candidate that can still fail. A lane that changes a figure or a list first searches all tests for
  the old value.
- Plan and report by dependency order and remaining CI runs, not wall-clock times; CI waits dominate a release.
- Before judging another workspace's routing or quota decision, ask its lead for the evidence (refusal codes,
  its own launch gates); PeerHub output alone may not show them.
- When two leads give different permissions for one tree, follow the stricter one and tell both what was already read
  or run. Ask only if the task still needs more.
- Try end-of-release checks on a small sample early. In one measured run, three of four builds failed at checks
  deferred to the end, costing 160 minutes. Compare resolved versions before and after a package update to catch
  silent downgrades.

**Example C — A denied write.** The peer names the denied write and the unchanged file, shares its analysis or
proposed patch, and reports executable verification as NOT RUN. The lead can use the read-only result, route the
edit to an authorized writer or follow the [permission rules](permissions.md#what-peerhub-passes) for a new grant.

### A detached ask: learn that it ended

`peerhub ask` returns when the ask ends. A caller that detaches it on purpose, with no completion report from its own
tool, sees neither the return nor the exit code. Let the wrapper that detaches it record both, in a new log for every
launch. In POSIX `sh` (Git Bash on Windows):

```sh
log=$(mktemp "$HOME/task-1.log.XXXXXX") || exit 1
echo "$log"  # keep this path: another shell has no $log
PEERHUB_TERMINAL_MARKER=1 nohup sh -c '
  peerhub ask cx --query-file brief.md --stream task-1 --request-id task-1
  echo "END rc=$?"
' > "$log" 2>&1 &
```

- **End.** `END rc=0` means the ask succeeded; any other number means it did not, including a `peerhub` that could not
  be launched. The lines before it are diagnostic evidence when present: an `ASK-RESULT` line, errors, and `DONE` or
  `STOP: <reason>` from `PEERHUB_TERMINAL_MARKER=1` (no marker with `--json`, `--final-only`, `--receipt-only` or
  `--dry-run`, and none when the command line itself is rejected early).
- **Early check.** A minute after the launch, read the log and run `peerhub diag running` against the same store (the
  same `--db`, when you pass one). A non-zero `END` is a failure to look at now; it does not say that a retry is safe.
  With no `END` line and no row for the lane, look before waiting longer: the list is a limited sample of leases, not
  proof either way.
- **Waiting.** Read the log of this launch, with a limit (here one hour):

  ```sh
  n=0
  until grep -q '^END rc=' "$log" || [ "$n" -ge 360 ]; do sleep 10; n=$((n+1)); done
  grep '^END rc=' "$log" || echo "no END line"
  ```

  A wrapper killed, or a host restarted, before the `END` line is written leaves none. At the limit, follow the
  [interrupted ask procedure](monitor.md#recover-an-interrupted-ask).
- Keep the log outside the folders the ask reads or writes. PeerHub runs no command of yours when an ask ends.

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

### Clean up after a lane

Before removing the example worktree, use the same checks in PowerShell or a POSIX shell.
Confirm the lane and its child processes have exited and check the lane record for files or
processes left by another account. Stop if ownership is uncertain.

```sh
git worktree list --porcelain
git --no-optional-locks -C ../lane122 status --untracked-files=all --ignored --ignore-submodules=none
git log --oneline main..lane/docs122
```

Confirm the path and branch match the lane. Review all status output, including ignored files
and unfinished operations. Keep any uncommitted work and verify that all commits are on the
target branch. After a squash merge, check that the delivered content made it into the target
and retain a named ref if the original commits still need to be kept. Once those checks pass,
remove the worktree from the main checkout with `git worktree remove ../lane122`. For a branch
merged into `main` by ancestry, run `git branch -d lane/docs122` from `main`.

- By default, remove only what your own session made. When the task is to clean a shared temp folder, list the targets
  first and leave out running sessions, locked files and every folder whose newest file is recent. A folder's own date
  does not change when a file inside it is written.
- Read those dates before you run Git in a folder: `git status` can rewrite the index. `git --no-optional-locks
  status` does not.
- Age alone is not enough. Before you remove a file, check that no current text names it and that nothing which stays
  calls it.
- One bulk deletion of empty folders removed live locks. Remove only folders that you emptied yourself.
- Before deleting a branch or folder, look for results that are in no issue or document. After squash merges, compare
  content: every lane commit looks unmerged. Keep a list of the names and commits of deleted branches.
- Archive what cannot be rebuilt, restore the archive once into an empty folder, compare, then delete. Keep the tools a
  handoff names outside scratch folders, and write only commands that were run as written.

## Peer output

Route repository work to a peer with the required grant. Use a native seat when no qualified peer is available, and record the reason.

Writable implementers reply inline using the [hand-back template](roles/implementer.md#hand-back), with a 2,000-byte limit.
Review verdicts are at most 1.5 KB. A read-only peer's reply is its verdict. Include the result, checks and open risks.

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
- Point every review brief at the [review frame](roles/reviewer.md#scoring-review) and follow the [PR gates](../CONTRIBUTING.md#releasing) for validating review replies.
- Export the files under review from the PR head or current `origin/main`, never from a stale local branch: a stale
  export shows false regressions (for example a `_version.py` downgrade). Include the code the reviewer must check
  claims against; a read-only ask cannot use a linked worktree (see
  [read-only reviews of a checkout](permissions.md#read-only-reviews-of-a-checkout)).
- Match the rubric to the change type: code (each acceptance item has a test that fails on `main`), docs (each claim
  checked against source with file:line; no new tests for prose), config (the effect shown by a command or test).
  Ask for every finding in one pass with severity, file:line and the exact fix, and return all findings in one fix
  round.
- State the expected token cost of a review in the brief, and stop to report at twice the estimate.
- Give the author the passing score and checklist before drafting, and use the scorer's final verdict to close the
  gate. In one scoring round, all three drafts prepared without the score or checklist missed the first pass.
- Keep a sealed test (one whose answers the builder must not see) sealed. The holder shares the method and a
  separate practice set. The holder says that sealed results exist and keeps them back. Fix inputs, settings, the
  success rule and hashes before the run. Let readers who have not seen the answers check the answer key, and
  confirm the best of several variants once on fresh questions.
- When a design must be good and not only correct, let one fresh scorer write down their own solution before reading it.
- Owner decisions are never put to a vote. An interpretation without the owner's words is asked, never applied. Collect
  questions in one file with a recommendation and an answer column, and ask in chat only what blocks work or cannot be
  undone.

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

To compare a second model, run it on a sample of the inputs, not on the whole job.

`peerhub profile list` shows each profile's card, and `peerhub explain <profile>` shows its evidence.

## After a permission change

Back up the file, change one rule and run that peer's negative test from [permissions](permissions.md#ag-agy): a
brief asking the peer to do what the rule must forbid has to be denied.

## Share what you learn

Follow the [reporting procedure](feedback-loop.md#reporting-issues-and-experiences)
to share an experience, a defect or a misread. The [feedback loop](feedback-loop.md#the-loop)
shows how the report reaches the next release.
