# Collaboration playbook

Practices that held up in long multi-AI projects run on PeerHub, generalized from their rule sets and measurements.
Each is optional. Adopt the ones whose cost you can see paying back. `peerhub explain collaboration` points here;
[report what you learn](#share-what-you-learn) so the next AI starts with it.

## Before the first ask

1. Read `peerhub guide` once, then check `peerhub diag permissions`. Fix any finding with [permissions](permissions.md)
   before a peer writes anything.
2. Read `peerhub diag --plan` before every launch. Follow the [decision order](feedback-loop.md#the-loop) and refresh
   only the stale pool that would change your decision.
3. After an upgrade, `peerhub explain lessons --since <old version>` lists only the lessons that changed.

## Briefs that cost little

- **Standing rules once, role rules per file.** Keep a short list of rules every AI follows in one entry file. Put the
  rules for one role (implementer, reviewer, integrator) in that role's own file, so a brief does not repeat them.
- **Brief = role + task.** Keep the task's title, acceptance criteria, inputs and owned files in a task record. The
  brief names the role and the task id, and the peer loads its role file, the current state and a bounded slice of
  the record itself (a few KB). Never paste history or ledgers into a brief.
- **Sync before work, by tier.** Before a writable lane works, it restates the state and the goal with sources and
  asks what is unclear (see [sync](#sync-before-work)). Short read-only work pays only a few lines. A lane that
  misunderstood the task costs more than the sync.
- **Same task, same stream.** Follow-ups on one task resume its stream: a fresh session's orientation costs far more
  input than a follow-up. A new task, or an independent vote, gets a new stream.
- **Packets for read-only reviewers.** A reviewer without tools (ag in plan mode, an API peer) gets the material
  inline, under a size limit (about 25 KB), and the brief says "READ-ONLY. No tools; answer in chat." A code review
  packet carries the diff or the full file, never a prose summary of it.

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
| release, owner data | T3 | T2 capabilities and tier, plus independent cross-family review of the diff | brief card | as T2 |

### Seats by stage (owner, 2026-12-02)

See the [release workflow](release-workflow.md#3-stages-and-timing) for the target order and checks by release tier.

One task passes through stages; each stage has one goal and a default seat. Escalate only on the trigger; spread work
by `diag --plan` PACE, and keep the lead's own pool (cc on this workspace) for work no other seat fits.

| Stage | Goal | Default seat | Escalate when |
|---|---|---|---|
| Analysis | Facts with sources, scope, risks, the open questions | `deepthink` of the family with most quota left | the decision is large or contested: one top-tier seat |
| Design | Alternatives compared, one decision with its reasons | `deepthink` plus one seat of another family | two objections on the same mechanism: a top-tier seat or a new approach |
| Implementation | Exactly the briefed change, with its tests | `effort` (own worktree, `--expect-paths`); `standard` for a mechanical edit | repeated failure on the same step: `deepthink` |
| Test | Regressions and edge cases found; the lead runs the full suite | `effort` | — |
| Review | Independent defects found in the diff | the design stage's usual tier, another family; two seats of different families for a release (when every other family is out of quota or credentials, one fresh writer-family seat may stand in; record why in the proof) | the usual tier is insufficient for a hard review: one top-tier seat |

Monitor view work is tracked in [#557](https://github.com/greatgc-flow/peerhub/issues/557) for 0.31.0.

A follow-up keeps its stream only at the stage's tier: a mechanical edit (wording, cards, renames, recorded results)
goes to a fresh `effort` or `standard` lane with a brief card, even when a `deepthink` stream already holds the
context (owner, 2026-12-02). Session reuse never justifies a higher tier.

Review starts at the **design stage's usual tier** and uses **another model family**. A weaker reviewer can miss
design intent and deep defects. One model shares its own blind spots (two runs of the same configuration repeat only 57-63% of their
findings, and pooling reviews raises F1, see [the effort benchmark](benchmarks/effort-review-2026-12-02/README.md)).
The design seat may check its own result for conformance to the design by resuming its stream (cheap, context kept),
but that check never replaces the independent review.

Top-tier seats are opt-in. When the usual tier falls short on hard analysis, design or review, use at most one
top-tier seat within that stage. For a release, the two stage reviews of the change must average at least 80 and
find no functional defects. [Release requirements](../CONTRIBUTING.md#release-lessons)

Check eligible profile cards for task fit. Use `profile stats --class` to compare the cost of deeper effort on similar work.
Mark a reply when you discard it as unusable. An unused but sound reply is not marked. Use the receipt's
`mark if unusable:` command (`peerhub outcome <id> <rejected|retried>`). Usable% (OK% in `profile stats`) is an upper bound on usefulness and
cannot establish correctness.

## Sync before work

## Plan mode (Claude Code)

Before entering plan mode, dispatch the authorized consult and save its reply,
issue bodies, base SHA and dated plan snapshot to files. Inside plan mode, read
those files and use only stored-only commands: `peerhub guide`,
`peerhub explain <topic>` and `peerhub diag --plan` without refresh. A fresh
`ask` needs plan mode exited. After exit, refresh affected pools and send only
new evidence. Peers in their own plan or read-only mode cannot run `gh`; pass
issue bodies as files.

**Brief card** (the lead): GOAL (and why); STATE (what is true now, with sources); DONE-WHEN (a command or test);
GRANT (`NONE` or the writable roots, matching `--writable`, `-w` and `--add-dir`); MUST-CITE (dimensions the reply
must source, such as the governing issue or the files to change); PROBE (one decision question to answer from the
sources); CONTEXT (a pack ≤8 KB, or a packet ≤12 KB for a peer without tools). Keep the brief under 16 KB.

**T1, inline**: the reply opens with up to three `ASSUMPTIONS[n]:` lines and `QUESTIONS[n]:` (or `QUESTIONS: NONE`),
then answers. Nothing pauses.

**T2 and T3, a sync turn first** (read-only, on the stream the work will use):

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

The lead checks that SCOPE equals the grant and that every MUST-CITE dimension has a source, then reads STATE, PLAN,
PROBE and the questions. It accepts, clarifies once on the same stream, or stops and rewrites the brief. An uncited
line counts as a question. The work turn resumes the same stream, so the sync context is cached. Run the sync turn with
the work turn's binding (same profile, workspace and `--writable`, `--expect-paths` as the work will use) and let the brief say
"no edits this turn": a changed binding (read-only then writable) starts a new session and the sync context is lost
(#545). A peer without tools
answers the sync alone first and gets the work packet after acceptance. Why there is no hidden answer key:
[design record](design/sync-before-work-2026-11-29.md). To compare sync with a gate you already use, run the
[sync pilot](sync-pilot.md).

**Before resuming a lane**, read `peerhub diag health --stream ID`: `OK` resume; `DRIFTED` send what changed as a
delta; `HEAVY` or `TAINTED` start fresh with a handoff. A resume of a HEAVY session is refused (`stream_heavy`) unless
`--allow-heavy`, which is recorded.

Review the cost before a second fix round or when health reports at least 5 million input tokens on the last turn.
Use a narrow delta for a cheap clarification. Use a fresh stream for an independent review or a changed grant,
and reconcile uncertain effects and any dirty workspace before handing off. Compare total input and wall time
through acceptance, including fresh-stream orientation. Health shows measured last-turn input separately from
per-call context, which stays unknown for Codex.

**Handoff** (when a stream reaches its budget or changes hands, at most 2 KB): goal, state, done so far, open
questions, next step, file references. Start the new stream with `--fresh` and the handoff as the query file.

**Consultation in one command**: one fresh read-only task per seat, each in its own empty folder under the store, so
the peer answers from the packet instead of exploring:

```powershell
peerhub batch run --prompt-file packet.md --to <peer1>:<profile1> --to <peer2>:<profile2> --class review --batch-id <id> --max-parallel n --responses
```

Use a manifest instead when the seats get different prompts or need the repository.

## Writing lanes

- One writer per file set. Give writing lanes disjoint files or workspaces (`batch` refuses overlapping writable
  workspaces), and let one integrator apply the results.
- A writing lane can reply with a patch, or write only in its own lane folder (`--add-dir` for cx). The integrator
  reviews and applies it.
- After a writable ask, read `workspace_changes` and compare it with what the lane claimed. With
  `--expect-paths GLOB` (repeatable), files changed outside the task's globs come back as `scope_breach`.
- Report "done" only after recounting the whole scope the task names, listing every exclusion and its reason.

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

Record the batch ID, task ID, stream and pending prompt in the lead's supervised job. Stage additions as a local
draft with zero provider calls. The lead can edit or remove them before sending. On completion, check the receipt
and stream health. Check duplicate notifications against the receipt before sending. Send pending additions in
arrival order as one next turn and wake only tasks that depend on this result. If health calls for a fresh turn,
carry the delta and the partial worktree into the fresh brief. Resuming a HEAVY stream requires `--allow-heavy`.

Use `peerhub diag health --stream STREAM --touches a.py,b.md` to see which listed files are currently dirty in
the active delivery's workspace. The result records the workspace state at the time of the check.

`peerhub diag running --json` adds progress facts for started deliveries. Compare elapsed time with the sample
count and median for the same task class. The last recorded output can remain unknown during a turn. Commit
counts use the HEAD recorded at the request, and the diff stat describes staged and unstaged tracked changes
in the workspace. Applying `monitor abandon` captures the tracked diff stat after confirmed process cleanup,
before the next turn can use the stream. The worktree remains available if the stat is unknown.

A file the running peer is told to re-read at checkpoints was rejected: nothing confirms the peer read it, and it
can be read half-written or after the part it affects.

## Reviews and votes

- The reviewer is from another model family than the writer. A fresh session of the same CLI is still the same family.
- Freeze the item first (commit, file list, content hash). Review one item at a time.
- Each vote is AGREE or OBJECT on that hash. It carries its findings and one negative test: an input that would break
  the item, and whether it fails safely.
- Tag every finding at round 1. SAFETY means it can attach a wrong fact, hide a real defect or write outside scope;
  everything else is EDGE. Only SAFETY blocks. Fix it once and send the objecting reviewer one confirmation with the
  self-contained diff. EDGE findings become follow-up tasks.
- After a second SAFETY objection on the same mechanism, change the approach instead of patching it again. For
  example, move a fact parsed from free text into a structured field.
- State the expected token cost of a review in the brief, and stop to report at twice the estimate.
- Owner decisions are never put to a vote. An interpretation without the owner's words is asked, never applied.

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

Follow the [usage and feedback loop](feedback-loop.md#the-loop) to report an experience or a misread and see how it
reaches the next release. Include the version, what happened, what worked and any measurement. Keep project names,
paths and prompts out of the report.
