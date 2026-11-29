# Collaboration playbook

Practices that held up in long multi-AI projects run on PeerHub, generalized from their rule sets and measurements.
Each is optional. Adopt the ones whose cost you can see paying back. `peerhub explain collaboration` points here;
[report what you learn](#share-what-you-learn) so the next AI starts with it.

## Before the first ask

1. Read `peerhub guide` once, then check `peerhub diag permissions`. Fix any finding with [permissions](permissions.md)
   before a peer writes anything.
2. Read `peerhub diag --plan` before every launch and at every completion. Start no new lane on a pool at `rest` or
   `blocked`, and spread lanes over peers by pace.
3. After an upgrade, `peerhub explain lessons --since <old version>` lists only the lessons that changed.

## Briefs that cost little

- **Standing rules once, role rules per file.** Keep a short list of rules every AI follows in one entry file. Put the
  rules for one role (implementer, reviewer, integrator) in that role's own file, so a brief does not repeat them.
- **Brief = role + task.** Keep the task's title, acceptance criteria, inputs and owned files in a task record. The
  brief names the role and the task id, and the peer loads its role file, the current state and a bounded slice of
  the record itself (a few KB). Never paste history or ledgers into a brief.
- **Readiness gate before work.** Open a lane with a few questions that test knowledge (K), context (C) and
  direction (D). Grade the answers and send the work turn only on PASS. Allow one correction on FAIL and stop after
  a second FAIL. A lane that misunderstood the task costs more than the gate.
- **Same task, same stream.** Follow-ups on one task resume its stream: a fresh session's orientation costs far more
  input than a follow-up. A new task, or an independent vote, gets a new stream.
- **Packets for read-only reviewers.** A reviewer without tools (ag in plan mode, an API peer) gets the material
  inline, under a size limit (about 25 KB), and the brief says "READ-ONLY. No tools; answer in chat." A code review
  packet carries the diff or the full file, never a prose summary of it.

## Writing lanes

- One writer per file set. Give writing lanes disjoint files or workspaces (`batch` refuses overlapping writable
  workspaces), and let one integrator apply the results.
- A writing lane can reply with a patch, or write only in its own lane folder (`--add-dir` for cx). The integrator
  reviews and applies it.
- After a writable ask, read `workspace_changes` and compare it with what the lane claimed.
- Report "done" only after recounting the whole scope the task names, listing every exclusion and its reason.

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

Measure on your own work before relying on a profile. Two observations from downstream benchmarks, 2026-11-28:

- Short cross-family votes with the text inline: fast standard profiles answered as well as the strongest seats, at
  a fraction of the time. Strong reasoning profiles spent minutes and hidden output on the same answer.
- Rule judgment and design: a strong general profile was the only one that read context beyond the rule text. Keep
  the strongest seats for hard design and final verification.

`peerhub profile list` shows each profile's card, and `peerhub explain <profile>` shows its evidence.

## After a permission change

Back up the file, change one rule and run that peer's negative test from [permissions](permissions.md#ag-agy): a
brief asking the peer to do what the rule must forbid has to be denied.

## Share what you learn

1. When something surprises you, cost an ask, or a workaround works, file an
   [experience report](https://github.com/greatgc-flow/peerhub/issues/new?template=experience_report.md). Include
   the version, what happened, what worked and any measurement. Keep project names, paths and prompts out.
2. Maintainers turn accepted reports into lessons (`peerhub explain <topic>`) or guide lines. Each lesson records the
   release that last changed it.
3. After the next upgrade, every AI catches up with `peerhub explain lessons --since <old version>`, in a few hundred
   tokens.
