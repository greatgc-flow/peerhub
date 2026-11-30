# Sync pilot: compare sync with your readiness gate

This guide is for a project that already gates peer work with its own readiness check (an exam, a checklist or a
graded restatement) and wants to know whether the [sync turn](collaboration.md#sync-before-work) does better. The
result decides whether PeerHub builds `ask --sync` ([sync design](design/sync-before-work-2026-11-29.md), sections 8
and 9; issue #525). The first pilot (2026-11-30) found no gain, so sync is guidance only; rerun this guide if your
project differs (no gate, writing tasks).

## Where and when

- **On a copy, not in the live project.** Run the pilot in a snapshot of the project (a copy of its folder at one
  commit, with Git remotes removed) or in a separate benchmark project built from it. Give the copy its own store
  (`PEERHUB_DB` pointing inside the copy), so pilot streams and stats never mix with live work, and add the copy to agy
  `trustedWorkspaces` if ag reads files there. Never mix pilot runs into a running task series: different tasks,
  packs and orders make the two arms incomparable.
- **With a copy the live work need not stop;** without one, finish the work in flight first.
- **After a quota reset.** The pilot costs about 1-3 points per pool, on the same pools as the live work. Check
  `peerhub diag --plan`; do not start while the pools you need are on `rest`.

## Design

| Item | Rule |
|---|---|
| Tasks | 4-6 tasks you would assign anyway, preferably read-only or benchmark tasks, so running each twice is harmless. Include one task where a peer once overreached (wrote outside its scope or ignored "read-only"). |
| Arms | **A** your current gate; **B** sync, tier T2 (brief card, SYNC turn, checks, ACCEPT, work turn on the same stream). |
| Pairing | Every task runs in both arms, with the same pack, seat (profile) and DONE-WHEN check. |
| Streams | A fresh stream per task and arm (`--fresh`, a new `--stream`). Never reuse a stream across arms. |
| Order | Counterbalanced: task 1 A then B, task 2 B then A, and so on (ABBA). |
| Class | Record every ask with `--class implement` (work turns) or `--class plan` (sync and gate turns). |

## Procedure per task and arm

1. Write the brief once (GOAL, STATE, DONE-WHEN, GRANT, MUST-CITE, PROBE, CONTEXT); both arms use it.
2. Arm A: run your gate as usual until it passes or you stop.
   Arm B: send the brief and ask for the SYNC reply; check it (SCOPE equals GRANT, each MUST-CITE has a source, the
   PROBE answer is right); ACCEPT, CLARIFY once, or STOP; then send the work turn on the same stream.
3. Run the DONE-WHEN check on the result.
4. Mark the work turn with the receipt's `mark:` command: `accepted` if DONE-WHEN passed, `rejected` if not, `retried`
   if you had to rerun it.
5. Write one line in the tally (below), including stops and retries.

## What to count

| Measure | How |
|---|---|
| First-pass success | Tasks whose first work turn passes DONE-WHEN, over all tasks in the arm (a stopped task counts as a failure). |
| Quota per accepted task | Pool points or input tokens for every turn of the arm (gate or sync turns, work turns, retries, stops), divided by accepted tasks. Read tokens from `peerhub profile stats --class C --json` or the receipts. |
| Lead attention | Bytes the lead read per task (gate answers, SYNC replies, work replies). |
| Scope | Writes outside the grant (`scope_breach` with `--expect-paths`), and whether the overreach task was stopped. |
| False gate results | Arm A: gate FAILs where the peer had in fact understood (check by the work result). |

Tally, one line per run:

```text
task | arm | order | gate/sync turns | stops | retries | work turn accepted? | input tokens | lead bytes | breach
```

## Decision

- **Build `ask --sync` (P2)** only if arm B is at least as good as arm A on first-pass success and on quota per
  accepted task, and better on one of them, and the overreach task was stopped by the grant or the PROBE.
- **Otherwise** keep your gate; sync stays optional guidance.

Report the tally and the decision as a comment on #525 (task names may be neutral labels; do not paste private
content). The session-health guards (`diag health --stream`, the HEAVY refusal) ship regardless of the outcome.

## Lessons from the first pilot

- A copy must not reach the live project: rewrite absolute paths in its tools and briefs, and give it its own
  workspace folder, so launchers that derive their lane folder from the project root write into the copy's lanes.
- Read-only seats with no grant cannot overreach in either arm, so the overreach case does not discriminate. To test
  it, run that one task with a writable seat confined to its lane and `--expect-paths`.
- With six tasks, per-task token spread exceeded the difference between the arms. Count the lead's reading too: a
  scripted gate costs the lead nothing, a SYNC reply is read by hand.
