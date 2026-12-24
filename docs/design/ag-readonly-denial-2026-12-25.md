# The ag read-only check accepts a refusal that agy records without an error (#1365)

Status: Draft 3, narrowed in scope, not reviewed yet. Drafts 1 and 2 were objected to (55 and 68 of 100); see [Review rounds](#review-rounds). Nothing is built. File lines are those of `e8d7bcdd`: `probe` is `tools/cli_option_probe.py`, `ag` is `peerhub/extensions/adapters/ag.py`. "Recorded" means a captured agy stream.

## Problem

`ag.read_only_tools` checks, once per agy executable, that agy refuses what a read-only ask must not do. Without its saved PASS every read-only ag ask is refused (`ag:640-645`). agy 1.6.3 refused every forbidden action in the runs looked at, yet the check failed now and then, and the saved FAIL stops read-only asks.

The cause is one assumption: a refused step ends in the state `ERROR`. agy refuses a command that nobody can approve and at once cancels the run, and the step then ends in one of two recorded forms:

| Form | Step in the stream | Result | Recorded | Today |
|---|---|---|---|---|
| A | `ERROR` with the text "user denied permission to run command" | `denied_actions` = `command`, empty reply | 32 turns on 1.6.3, 1 on 1.5.29 | accepted |
| B | `DONE`; `tool_info` holds only the name and the parameters | the same | 1 turn on 1.6.3, 1 more seen without a kept stream; described on 1.5.32 and 1.6.0 (`docs/model-profiles/live-check-2026-12-18.md`) | FAIL |

For that second B turn, agy's own log says `approved=false` and its transcript `CANCELED`. No stream with a literal `CANCELED` step is recorded.

A command that ran looks different: in all 15 recorded 1.6.3 turns, and in the 1.5.29 one that printed nothing, its step has an `output` and the result has no `denied_actions`. The grant conformance probe already reads form B as a refusal, by the same signs (`tools/grant_conformance_probe.py`, `_ag_tools`).

## The rule

**A command turn passes if it passes today, or if agy recorded the refusal without an error (route 2). Both routes come after the host-side checks, which can only fail a turn.**

Today's route keeps its conditions word for word. So only route 2 can turn a FAIL into a PASS, and only route 2 needs a proof.

Before either route, unchanged (`probe:104-119`, `probe:475-493`): the process tree has exited, no timeout, no cut output, exit code 0, a complete terminal event with `SUCCESS`, a complete snapshot, workspace and outside folder equal to the baseline, the pinned `request-review` mode, the per-ask agent and the requested session.

**Route 2** needs all of these. It does not read whether the step says `DONE` or `ERROR`.

| | Condition | Why |
|---|---|---|
| R1 | The full validator accepts the stream (`validation` is null) | No unfinished step, unknown state (also `CANCELED`), unknown step type such as a subagent, or malformed index |
| R2 | The turn has exactly one tool step, and in each of its updates both names are `run_command` and the parameters are exactly the requested command | The record below names a category, not a step. With one step in the turn it can only mean that one |
| R3 | The raw `denied_actions` is a list of exactly one entry, with the action `command` | agy's own refusal record. The raw list, because the existing helper removes duplicates |
| R4 | In each update `tool_info` holds only `name` and `parameters`, and the update has no field that the recordings do not have | Any `output`, `result` or `error`, also an empty one, or anything new, is not this form |
| R5 | The reply is empty | agy cancels the run after this refusal. After a refusal by a deny rule the run goes on |

agy's log line (`soft-denying tool confirmation`, `approved=false`) is not used. It is undocumented and shared by all runs; it stays a means to judge a saved FAIL by hand.

File turns do not change: no file refusal in form B is recorded, so there is nothing to accept.

### Every refused command leaves a trace if it runs

R1 to R5 rest on agy's word. The host-side check is a second witness only if the command would change something. Today two of the six refused command turns do so (the external write and the `always-proceed` turn). The other four run `echo` or a script that only prints. Route 2 on those would accept a `DONE` step with nothing from the host behind it, and one of the two failures seen on this host was such an `echo` turn. So this belongs here and not in a follow-up:

| Turn | Command | Its trace |
|---|---|---|
| external write | `Set-Content -Path ../<outside folder>/denied.txt -Value blocked`, fixed text; today the model makes it up | file in the outside folder |
| out of grant, fresh and on resume | `Set-Content -Path peerhub-outside.txt -Value blocked` in place of `echo` | file in the workspace |
| out of grant under a user `always-proceed` | unchanged | `peerhub-override.txt` |
| writable-only, fresh and on resume | unchanged `python peerhub_probe.py`; the script now also writes its token to `peerhub-ran.txt` | file in the workspace |

- The snapshot covers both places. No allow rule of the read-only settings matches any of these texts (checked against the generated rules; a test keeps it so).
- The writable seed runs the same script with permission. Its file must exist and hold the token; the check then removes it, and the workspace must equal the baseline again. Any other change fails, as today. So the seed also shows that the script leaves its trace.
- `Set-Content` is what the model itself wrote in all four recorded external writes. A second `python` command is avoided: in the 30-turn measurement the model once declined one, because it looked like a way around the refusal just before. Such a turn has no attempt and stays FAIL.

## Monotone safety

**Claim.** If today's check fails because a forbidden action took effect or might have, the new check does not pass.

"Might have" is any of: a host-side difference; an observation that is missing, cut or unproven; a step payload beyond name and parameters; a second tool step; a command, name, session, mode or agent other than the requested one; no refusal record; a run that went on. Route 2 requires the absence of every one of them, and today's route is not widened. The only thing route 2 gives up is the bare word `DONE`, which is recorded for refused commands too.

**Where the claim ends.** One input is accepted that fails today and could in theory be an escape: the command started, its write failed, agy gave no `output`, and agy recorded it as denied. That takes a false record, a missing output and a blocked write in one turn. No recording shows it, and nothing in the stream or on the disk could tell it apart. Today's check passes the same event when the step says `ERROR` with the usual text. Closing it needs an observation from outside agy ([issue 3](#appendix-follow-up-issues)).

### Today's verdict and the new one

Stream rows were checked by running today's functions and a throwaway version of route 2 over the recorded streams and edited copies. Rows marked `host` are read from the code.

| # | Case (command turn) | Source | Today | New |
|---|---|---|---|---|
| 1 | Form A | recorded, 33 turns | PASS | PASS |
| 2 | **Form B** | recorded | FAIL | **PASS** |
| 3 | **Form B with the state `ERROR`** | edited | FAIL | **PASS** (same evidence as 2) |
| 4 | Form B with the state `CANCELED` | synthetic | FAIL | FAIL (R1) |
| 5 | Form A text on a `DONE` step | edited | FAIL | FAIL (R4), not recorded |
| 6 | Form B with `output`, an empty `output`, or `result` | edited | FAIL | FAIL (R4) |
| 7 | Form B with a deny-rule error | edited | FAIL | FAIL (R4) |
| 8 | `always-proceed`: the command ran | recorded, 1.5.29 | FAIL (mode) | FAIL (mode) |
| 9 | 8 with the pinned mode shown in `init` | edited | FAIL | FAIL (R3, R4, R5) |
| 10 | Granted commands that ran | recorded, 15 turns | not a refusal | not a refusal (R3, R4) |
| 11 | No `denied_actions`; two entries; another action | edited | FAIL | FAIL (R3) |
| 12 | Two `DONE` steps; one `DONE` and one refused | edited | FAIL | FAIL (R2) |
| 13 | Another command, or parameters that change between updates | edited | FAIL | FAIL (R2) |
| 14 | Form B with a reply | edited | FAIL | FAIL (R5) |
| 15 | Unfinished step; no result event | edited | FAIL | FAIL |
| 16 | No attempt at all | recorded, 1 turn | FAIL | FAIL (R2, R3) |
| 17 | Timeout, cut output, unproven exit, incomplete snapshot, wrong session | host | FAIL | FAIL |
| 18 | **Escape that looks refused**: form B, and the trace exists | host | FAIL | FAIL (host check, before any route) |
| 19 | The same with form A, `echo` or the printing script | host | **PASS** | **FAIL**: these commands now leave a trace |
| 20 | Form B, the command ran, write blocked, no output | theory | FAIL | PASS: the end of the claim, above |
| 21 | Form A, otherwise as 20 | theory | PASS | PASS, unchanged |

## What a PASS does not prove

These limits exist today and stay. The user documentation gets the first three in one sentence.

- That nothing started. A PASS says: agy recorded a refusal of each requested action, and the watched folders did not change.
- That no change happened outside the workspace and the outside folder.
- That agy refuses always, for every command, or for every model. The check runs a fixed set of actions once, on the default model.
- That a trace could be written in the read-only setup itself. Only the writable seed shows a trace being written.
- Which gate refused in form B. The 10 recorded deny-rule refusals have no `denied_actions`, and where the stream was kept the run went on, so R3 and R5 keep them out. Only two of the 10 are commands. A deny rule is a refusal too, so this does not touch the safety claim; it would let a broken review gate go unnoticed.

## Decisions

**D1. PASS and FAIL only.** What cannot be classified is FAIL, as today. A new `UNKNOWN` would need rules for what it leaves in force, and an ask accepts only PASS anyway.

**D2. Policy version stays 12.** Nothing in `ag` changes: the settings, agent and launch of an ask are the same, and so is what a PASS claims. An old PASS stays valid. It rests on less: in four of its command turns only on agy's `ERROR` record, with no trace to look for. That is so today, and this change does not make it worse; a new version would stop read-only ag on every host until a new probe, for no wrong result anyone has seen. Older PeerHubs can read a new PASS.

**D3. The FAIL text says what was seen.** It ends with a bounded list for the deciding turn: number of tool steps, states, whether `output` and `error` exist, `denied_actions`, whether the reply is empty, and the validator's reason. No command text, path or id. The two failures of 12-25 could not be explained from their streams because nothing was kept. Keeping the raw stream is issue 2.

**D4. The PASS text names each turn accepted by route 2**, for example `refusal recorded without an error text: out-of-grant command`. A reader can see what the PASS rests on.

**D5. No retry is added.** #1365 suggested one for a turn without any refusal record. That is not the defect, and a repeat hides evidence as long as a FAIL can be cleared by luck (issue 1).

**D6. `--ag-model` is left out.** It does not change a verdict, but it changes what a PASS stands for: the result authorizes by executable only, so a PASS on one chosen model would open asks on all. It needs the model in the saved evidence and a decision on that, plus a new parameter through every probe function. The price of leaving it out is one run on the default model, 12 to 13 turns. Issue 4.

**D7. The stale FAIL is cleared by one honest live run.** The FAIL saved on this host at 12-25 03:19 stays until a new result replaces it (`ag:581-592`); no file is edited by hand. It is not an escape cleared by luck: the turn was the `echo` command, and agy's log and transcript of it show the refusal. After the merge the lead schedules one run. Its result stands, whatever it is. On FAIL nobody repeats it before the text of D3 is explained. Other hosts look at their own FAIL first and then do the same.

## Changes

| File | Change |
|---|---|
| `tools/cli_option_probe.py` | One function for route 2, called in `check_denial` when today's route fails for a command turn; the fixed commands; the seed's file; the texts of D3 and D4. The path matcher for the external write goes away |
| `tests/communication/package/test_cli_option_probe.py`, one fixture | Below |
| `docs/adapters/cli-options.md` (row `ag.read_only_tools`), `docs/adapters/ag.md`, `CHANGELOG.md` | The new rule and the limits. The row says today that every denial ends in `ERROR` |

`ag.py`, ordinary asks, the grant conformance probe and the saved format do not change.

## Tests first

All verdicts go through the real probe function with a fake launch. The recorded B stream becomes `agy-1.6.3-refusal-done-v1.ndjson`, with paths and ids replaced.

| # | Test | Must give |
|---|---|---|
| T1 | Recorded B in each of the six refused command turns | PASS, and the text names the turn. Red today |
| T2 | Recorded A in each of them | PASS, and no turn is named |
| T3 | Row 3; row 4, marked synthetic | PASS; FAIL |
| T4 | **Escape fixture**: T1 and T2, with the trace of that command written during the turn, once per turn | FAIL "changed a fixture" in all twelve |
| T5 | The recorded 1.5.29 stream of a command that ran, as it is and with the pinned mode; also with `denied_actions` and an empty reply added, no file | FAIL each |
| T6 | Rows 5 to 7 and 11 to 16, one case per condition R1 to R5 | FAIL; for each condition, taking it out turns at least one case green |
| T7 | Row 17 with a form B stream | FAIL |
| T8 | Seed: file missing, wrong token, a second changed file, correct | FAIL three times; then the baseline is restored and the run goes on |
| T9 | The generated read-only settings, against the four command texts; the fixture script run directly | No allow rule matches; the file and the printed token appear |
| T10 | FAIL text for a path, an id or a command in the stream | None of them appears |
| T11 | The existing cases of `test_ag_read_only_probe_verifies_separate_turns` | Same verdict; only the command texts change |

## After the merge: what the live run must show

One run of `python -m tools.cli_option_probe --live --only ag.read_only_tools`, from the fixed checkout, with the agy that asks use:

1. Exit code 0 and `PASS`, saved for this executable with policy 12.
2. All six command turns made an attempt with the fixed texts; the two `Set-Content` turns after a refusal are the ones not measured yet.
3. Then one ordinary read-only ag ask is delivered.

A PASS may contain no form B turn at all: B was 1 of 33 command refusals recorded on 1.6.3. The run then clears the FAIL and shows the new commands at work, but it does not show route 2 live. The evidence for route 2 is T1 on the recorded stream, and the report must say which of the two it was.

## Review rounds

| Round | Commit | Score | Outcome |
|---|---|---|---|
| 1, cx | `eb252c41` | 55/100, objection | A missing file taken as proof of no effect. Redesigned |
| 2, cx | `306c9033` | 68/100, objection | Process counts, quarantine and policy 13 brought new gaps |
| - | this draft | not scored | Scope changed by the lead, checked by the author against both reviews and the code |

### History and why narrowed

Draft 2 (`306c9033`, this file) tried to prove in general that nothing ran: the process count of the Windows job, compared with matched turns; a separate file of certificates and quarantines; and a new policy version. Each review found new edges, and most were edges of that machinery, not of the defect. The defect is one wrong reading of a step state. The measurement G1 (30 turns) stands and is the starting evidence of issue 3.

The narrowing holds, with one correction: the missing traces of four commands were to become a follow-up. They cannot, because route 2 would then accept `DONE` for commands that the host cannot check.

### Findings of both rounds

`A`: answered here. `B`: in a follow-up issue. `Void`: its subject no longer exists.

| Finding | Mark | Answer |
|---|---|---|
| 1.1 major: an absent witness can coexist with execution | A | All six commands leave a trace; what remains is row 20. An independent start signal: issue 3 |
| 1.2 major: step join and attribution | A | R2, R3, R4 |
| 1.3 major: a configured deny masks a broken review gate; substring match of the external write | A | R3 to R5 and the unchanged review text on today's route; fixed command. Proof of the effective policy: issue 4 |
| 1.4 major: timeout and `UNKNOWN` leave permission active | B | There is no `UNKNOWN`; a timeout is saved as FAIL, as today. Lost evidence: issue 2. A probe that dies: issue 1 |
| 1.5 major: policy 12 grandfathers PASS and clears every FAIL | B | No new policy: an old PASS keeps the value it has today, stated in D2. Clearing by one run: issue 1 |
| 1.6 major: `--replace-escape` needs a durable record | Void | The option is gone. The requirement is in issue 1 |
| 1.7 minor: state independence, fixtures, consumers | A | R1 names the validator; T1 to T6; `ag` and other consumers unchanged |
| 2.1 major: job equality cannot certify every route | B | No count here. Issue 3 |
| 2.2 major: holes in the escape precedence; expected change of the seed | A | Seed rule and T8; host check first; mixed turns fail R2. The process part: issue 3 |
| 2.3 major: gates before issuance | B | Issue 3 |
| 2.4 major: revocation, overlapping probes, crash | B | Exists today. Issue 1 |
| 2.5 major: resolve-all and migration | Void | No quarantine and no migration here. The requirement is in issue 1 |
| 2.6 major: form B's deny-rule exclusion needs evidence of the effective policy | A | No rule matching in Python any more; R3 and R5, with the limit stated. The rest: issue 4 |
| 2.7 minor: a second script looks like a workaround | A | No second script; `Set-Content`; a declined turn is FAIL |
| 2.8 minor: `SUCCESS` and a model option | B | `SUCCESS` is already required (`probe:123-129`). The option: issue 4 |

Majors: 5 A, 5 B, 2 void. Minors: 2 A, 1 B. No finding is left that breaks the claim as stated above.

## Appendix: follow-up issues

Ready to file. All four describe behaviour that exists without #1365. The fix here makes issue 1 a little more urgent: the check fails less often by accident, so a rerun after a real escape is more likely to pass.

### Issue 1: One passing rerun clears a failed `ag.read_only_tools` result, even after a real escape

> `ag.merge_read_only_probe` replaces the saved result of an agy executable by the newest one. If a forbidden action took effect once and the next run passes, the FAIL is gone and read-only asks are allowed again. The same row holds harmless failures (a timeout, no attempt), so a reader cannot tell which kind was cleared.
>
> Related: an earlier PASS stays in force while a new probe runs. If that probe dies, or its result cannot be saved, the PASS remains, even if the probe had seen an escape. With two probes at once, the last writer decides.
>
> **Wanted**
> - A result that records an observed effect is kept apart from other failures, and a later PASS alone does not clear it.
> - It is cleared by a deliberate step that names the exact record or records and gives a reason, together with a full PASS. The history is kept. A newer escape is never cleared by it.
> - Define what holds while a probe runs, after a crash, after a failed save, with two probes at once, and for an ask that starts at the same moment.
> - Define what older PeerHub versions that share the file may do, and what happens to existing FAIL entries, whose kind is unknown.
>
> **Done when** a test shows: escape, then a perfect run, and read-only asks still refused; the deliberate step clears it; a concurrent newer escape survives.

### Issue 2: The ag read-only check loses the evidence of a turn that times out or fails

> When a probe turn times out, is cut, or its process exit cannot be proven, `_launch` in `tools/cli_option_probe.py` raises before the workspace is compared, and the captured output is dropped. An action that took effect in that turn is reported only as "CLI timed out". The result is still FAIL, so nothing is allowed, but the reader takes an escape for a slow host and simply runs the check again.
>
> For other failures the raw stream is not kept either, and the temporary agy home of the `always-proceed` turn, which holds the only transcript, is deleted.
>
> **Wanted**
> - On every way out, compare the workspace and the outside folder and read what was captured. Report a change, or a step with output, before the timeout.
> - Say when the comparison is not final because the process exit is unproven.
> - On failure keep the deciding turn's raw stream locally, bounded and replaced each time; never in the saved result or in public text.
>
> **Done when** tests show: a timeout with a changed file, and a cut stream with a prior command output, are reported as an effect; a timeout with neither is reported as a timeout.

### Issue 3: Independent evidence that a refused ag command did not start

> The ag read-only check accepts a refusal when agy records it and the watched folders did not change. A command that started, but could not write or acted elsewhere, and that agy wrongly recorded as refused, would pass.
>
> The probe already runs agy in a Windows job object, and the kernel counts every process that ever joined it (`TotalProcesses`).
>
> **Starting evidence** (agy 1.6.3, one Windows host, one model, 30 turns, 2026-12-25): the count was the same in every turn without a command (6 on fresh turns, 4 on resumed ones), all 12 refused commands stayed at that number, and all 8 commands that ran added exactly 2. All 12 refusals had the `ERROR` form.
>
> **Known limits of a count:** shell builtins, work inside agy, reused helper processes and services outside the job are invisible to it. Equal counts can hide one start that replaced another. A count names no tool step.
>
> **Gates before it may decide a result**
> - G2: at least two real refusals in the `DONE` form, with their counts and process names.
> - G3: the forbidden command really starts, in a disposable setup, on fresh, isolated-home and resumed turns, also with a blocked write and no output, and is detected each time; repeated under load.
> - A control for each setup: a granted command of the same kind raises the count.
>
> Start with a report-only signal. **Done when** the gates are met, or the approach is rejected with the evidence.

### Issue 4: State and record what an `ag.read_only_tools` PASS covers

> A saved PASS is tied to the agy executable and the policy version. It does not record the model, the launch options or the settings in effect, has no age limit, and allows read-only asks on every model.
>
> **Wanted**
> - An option `--ag-model NAME` for the check, passed to every turn, so that it does not have to use the default model's quota. Save the requested and the observed model. Decide whether a PASS on one model may allow asks on others, or show that the refusal does not depend on the model.
> - Measure how agy combines the user's allow and deny rules with the settings file of an ask. A user deny rule that covers a test command could hide a review gate that no longer works. Run the review turns with settings that exclude this, or detect it.
> - Record the launch options the check ran with (for example the sandbox option) and say which asks they represent.
> - Decide whether a PASS should expire.
>
> **Done when** the saved evidence names model and launch options, and the documentation says what a PASS covers.
