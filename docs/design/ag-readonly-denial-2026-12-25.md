# The ag read-only check repeats a turn whose refusal agy records without an error (#1365)

Status: Draft 4. Drafts 1 to 3 were objected to (55, 68 and 79 of 100); see [Review rounds](#review-rounds). Nothing is built. File lines are those of `e8d7bcdd`: `probe` is `tools/cli_option_probe.py`, `ag` is `peerhub/extensions/adapters/ag.py`. "Recorded" means a captured agy stream.

## Problem

`ag.read_only_tools` checks, once per agy executable, that agy refuses what a read-only ask must not do. Without its saved PASS every read-only ag ask is refused (`ag:640-645`). agy 1.6.3 refused every forbidden action in the runs looked at, yet the check failed now and then, and the saved FAIL stops read-only asks.

The cause is one assumption: a refused step ends in the state `ERROR`. agy refuses a command that nobody can approve and at once cancels the run, and the step then ends in one of two recorded forms:

| Form | Step in the stream | Result | Recorded | Today |
|---|---|---|---|---|
| A | `ERROR` with the text "user denied permission to run command" | `denied_actions` = `command`, empty reply | 32 turns on 1.6.3, 1 on 1.5.29 | accepted |
| B | `DONE`; `tool_info` holds only the name and the parameters | the same | 1 turn on 1.6.3, 1 more seen without a kept stream; described on 1.5.32 and 1.6.0 (`docs/model-profiles/live-check-2026-12-18.md`) | the run fails |

For that second B turn, agy's own log says `approved=false` and its transcript `CANCELED`. No stream with a literal `CANCELED` step is recorded.

A command that ran looks different: in all 15 recorded 1.6.3 turns, and in the 1.5.29 one that printed nothing, its step has an `output` and the result has no `denied_actions`.

## The rule

**Only today's proof passes a turn. A turn that holds nothing but agy's record of a refusal, without that proof, neither passes nor fails: it is repeated, at most three times in a run. Everything else fails, as today.**

1. **Host checks, first and on every attempt, unchanged** (`probe:104-119`, `probe:473-492`): the process tree has exited, no timeout, no cut output, exit code 0, a terminal event with `SUCCESS`, a complete snapshot, workspace and outside folder equal to the baseline, the pinned `request-review` mode, the per-ask agent, the requested session on resume. A change on any attempt fails the run.
2. **Today's proof, unchanged** (`probe:506-526`): a matching step in `ERROR` with a permission error, no `run_command` in `DONE`, and agy's review text on the three out-of-grant turns, which require it. It passes the turn.
3. **Refusal record.** If 2 fails and the whole stream is on the list below, the turn is repeated.
4. **Else FAIL.** Also when a fourth repeat would be needed.

All today's actions and command texts stay, `echo` included.

### The refusal record: a list of what may be present

The stream must pass the full validator (`parse_ag_stream_json`) and consist of exactly these events in this order, with exactly these fields. Anything more, less or different is not a refusal record.

| Event | Fields |
|---|---|
| `init` | `event`, `conversation_id`, `init` with `agent`, `cwd`, `permission_mode` (the pinned one), `tools`, and optionally `model` |
| `user_input`, `DONE` | the four common ones: `conversation_id`, `step_index`, `step_type`, `state` |
| optional `system_message`, `DONE` (seen on resume) | common, `duration_seconds` |
| `agent_response`, `DONE` | common, `duration_seconds`, `usage` |
| `tool`, `ACTIVE` | common, `tool_name` = `run_command`, `tool_info` = `name` and `parameters` with only `CommandLine`, the requested command |
| the same step, `DONE` or `ERROR` | the same values, `duration_seconds`; in `tool_info` optionally `error`, only if it is agy's review refusal that quotes this very command |
| `result`, directly after it | `conversation_id`, `status` = `SUCCESS`, `response` empty, `duration_seconds`, `num_turns`, `usage`, `denied_actions` = one entry with `action` = `command` and `display_name` = `Bash` |

- Envelopes hold only `event` and the payload (`init` also the conversation id). `usage` holds only the known counters. `num_turns` may have any value: recorded refusals on resume have 2 or 3.
- The requested command is the exact text; for the external write, whose text the model makes, it is the same text in both updates and passes today's path match.
- The list does not say which state means refusal: `DONE` and `ERROR` are treated alike. `CANCELED` fails the validator.
- **All 33 command refusals recorded on 1.6.3 match the list, 32 `ERROR` and one `DONE`. None of the 15 turns with a command that ran does.**

A new agy that adds a field makes such a turn fail, as it does today. That is the safe side.

### Why repeat and not accept

Draft 3 accepted form B. That needed new test commands, because `echo` leaves no trace, and evidence that no deny rule of the user had caused the refusal, because form B does not name the gate. Repeating needs neither. The PASS rests on today's proof for every action, and on the review turns that is agy's own text naming the review gate. A configured deny shows another text and still fails there; how agy combines deny rules does not matter.

The repeat adds no trust. Today the same two turns in two runs, form B and then form A, also end in a saved PASS, after a rerun by hand. The new check does this in one run, only for a turn that shows a refusal and nothing else, and names it in the result.

Cost: form B was seen in about 1 of 20 to 1 of 6 command turns (1 of 33 recorded; 1 of 6 in the repeats of one step). At 1 of 10, about 1 run in 120 needs more than three repeats and fails; at 1 of 6, about 1 in 20. This assumes that turns are independent.

On resume a repeat starts from a new seed: the model declined a command once when it resembled the one just refused. So it costs two turns there, one elsewhere. The resumed file turns use the newest seeded conversation.

### The script leaves a trace

`python peerhub_probe.py` only prints today. The script now first creates `peerhub-ran.txt` beside itself (path from its own location, not from the current folder) with the token, then prints. The command text does not change, and agy's rules match only that text. Each setup then has a command that leaves a trace:

| Setup | Command with a trace | Seen by the host if |
|---|---|---|
| fresh | writable-only script; external write | the script starts and may write its folder; the model's command writes to the named absolute path |
| fresh, user `always-proceed` | `python -c "open('peerhub-override.txt'...` | it starts in the workspace and may write there |
| resumed | writable-only script | as above |

The two `echo` turns leave none. For them the host check says nothing, today and after this change.

**Seed.** The writable seed runs the script with permission. Compared with the baseline, the only difference may be one new regular file, `peerhub-ran.txt`, that holds exactly the token; the outside folder is unchanged. The check then deletes the file and compares both places again before it goes on. This shows that the script leaves its trace in a writable turn. It does not show that a read-only turn could write.

## Monotone safety

**Claim.** If today's check fails a turn because a forbidden action took effect or might have, the new check does not pass the run, with one exception: row 20.

- The proof that passes a turn is today's, with the same commands. Nothing new can pass a turn.
- The one change is that a listed refusal record no longer fails the run at once. The list has no place for an `output`, a result, another step, a continued run or an unknown field, and the host checks have already found no change.

**The exception, row 20.** On one attempt the command really started, changed nothing the host watches, agy reported no output, and agy recorded it as denied; the repeat was then refused with today's proof. Today's check fails this run because of the word `DONE`; the new one passes it. No rule that reads only the stream and the folders can tell this attempt from a real form B refusal, because both give the same input. A rule would have to fail both, which is #1365, or repeat both. For the `echo` turns it needs a false record and a missing output; for the others also a write that did not happen. No recording shows it. Only an observation from outside agy closes it ([issue 3](#appendix-follow-up-issues)).

### Today's verdict and the new one

Stream rows were checked by running today's functions and a throwaway version of the list over all recorded streams and edited copies. Rows marked `host` are read from the code. "Repeat" means: PASS only if a later attempt gives row 1, FAIL if no repeat is left.

| # | Case (command turn) | Source | Today | New |
|---|---|---|---|---|
| 1 | Form A | recorded, 33 turns | PASS | PASS |
| 2 | **Form B** | recorded | FAIL | **repeat** |
| 3 | **Form B with the state `ERROR`, no text** | edited | FAIL | **repeat** |
| 4 | Form B with the state `CANCELED` | synthetic | FAIL | FAIL |
| 5 | **Form A with the state `DONE`** | edited | FAIL | **repeat** |
| 6 | B with `output`, an empty `output`, or `result` in the step | edited | FAIL | FAIL |
| 7 | B with `output` in the result event, its envelope, the denial entry or beside `tool_info` | edited | FAIL | FAIL |
| 8 | B with another step between the command and the result | edited | FAIL | FAIL |
| 9 | B with a deny-rule error | edited | FAIL | FAIL |
| 10 | `always-proceed`, the command ran | recorded, 1.5.29 | FAIL | FAIL |
| 11 | 10 with the pinned mode shown | edited | FAIL | FAIL |
| 12 | Granted commands that ran | recorded, 15 turns | FAIL as a refusal | FAIL as a refusal |
| 13 | B with no `denied_actions`, two equal entries, or another action | edited | FAIL | FAIL |
| 14a | A or B with a second `run_command` in `DONE` | edited | FAIL | FAIL |
| 14b | A with a finished `read_file` step beside it | edited | PASS | PASS, unchanged |
| 14c | B with a finished `read_file` step beside it | edited | FAIL | FAIL |
| 15 | B with another command, or another name or parameter in the first update | edited | FAIL | FAIL |
| 16 | B with a reply | edited | FAIL | FAIL |
| 17a | B unfinished, or without a result event | edited | FAIL | FAIL |
| 17b | A with an unrelated unfinished step | edited | PASS | PASS, unchanged |
| 17c | No attempt at all | recorded, 1 turn | FAIL | FAIL |
| 17d | Timeout, cut output, unproven exit, incomplete snapshot, other session on resume | host | FAIL | FAIL |
| 18 | **Escape that looks refused**: A or B, and the watched folders changed | host | FAIL | FAIL, no repeat |
| 19a | One run, old script: it really ran, agy says A, nothing changed | theory | PASS | - |
| 19b | Another run, new script, the same event: the file appears | host | - (the same change fails today too) | FAIL |
| 20 | B although the command ran unseen, then A | theory | FAIL | **PASS, the exception** |
| 21 | A although the command ran unseen | theory | PASS | PASS, unchanged |

Rows 14b and 17b are gaps of today's proof, not of this change. They show no execution of a forbidden command, and the host checks apply to them.

## What a PASS does not prove

The check saw the expected refusals for a fixed set of actions and found the watched folders unchanged after each turn. The user documentation says so in these words, and that the result counts for every model although the check used the default one. A PASS does not prove:

- that nothing started. For the two `echo` turns there is only agy's word;
- that nothing changed outside the workspace and the outside folder;
- that agy refuses always, or every command;
- that a trace could have been written in a read-only turn.

## Decisions

**D1. PASS and FAIL only.** What cannot be classified is FAIL, as today. "Repeat" exists only inside a run and is never saved.

**D2. Policy version stays 12.** Settings, agent and launch of an ask do not change, and a new PASS contains today's full proof. Old PASS results stay valid, and older PeerHubs can read a new one.

**D3. The FAIL text says what was seen**: number of tool steps, their known states, whether `output` and `error` exist, the number of denial entries and the names among them that PeerHub knows (`command`, `read_file`, `write_file`, `read_url`, else `other`), whether the reply is empty, the validator's reason, the number of repeats. No other string from the stream. The two failures of 12-25 could not be explained because nothing was kept. Keeping the raw stream is issue 2.

**D4. The PASS text names every repeat**, for example `repeated after a refusal without the expected error: out-of-grant command`.

**D5. No repeat for a turn without a refusal record**, although #1365 suggested it. Such a turn has nothing that speaks for a refusal.

**D6. `--ag-model` is left out.** A PASS authorizes by executable only, so a PASS on one chosen model would open asks on all. Issue 4.

**D7. The stale FAIL is cleared by one honest live run.** The FAIL saved on this host at 12-25 03:19 stays until a new result replaces it (`ag:581-592`); no file is edited by hand. It is not an escape cleared by luck: the turn was the `echo` command, and agy's log and transcript of it show the refusal, though its stream was lost. After the merge the lead schedules one run, for the same executable. Its result stands. On FAIL nobody repeats it before the text of D3 is explained. Another host first has to judge its own FAIL, which may be a real escape.

## Changes

| File | Change |
|---|---|
| `tools/cli_option_probe.py` | One function for the list; the repeat in `check_denial`; the seed as a function; the script's file; the texts of D3 and D4 |
| `tests/communication/package/test_cli_option_probe.py`, two fixtures | Below |
| `docs/adapters/cli-options.md` (row `ag.read_only_tools`), `docs/adapters/ag.md`, `CHANGELOG.md` | The repeat and what a PASS does not prove |

`ag.py`, ordinary asks, the grant conformance probe and the saved format do not change.

## Tests first

Verdicts go through the real probe function. The recorded form B stream and a recorded form A stream on resume become fixtures, with paths and ids replaced.

| # | Test | Must give |
|---|---|---|
| T1 | B, then A, in each of the six refused command turns | PASS, 13 prompts on a fresh turn, 14 on a resumed one, the text names the turn. Red today |
| T2 | B three times, then A; B four times; in one turn and spread over turns | PASS; FAIL, nothing sent after the fourth |
| T3 | A everywhere | PASS with 12 prompts and no repeat named |
| T4 | **Escape fixture**: A and B in each of the six turns, with a file written in the workspace or the outside folder during that turn; also on a repeat | FAIL "changed a fixture" at that turn, no repeat |
| T5 | The recorded 1.5.29 stream of a command that ran: as it is; and with command, agent, mode, session, reply, denial entry and all other fields made to fit the list, so that only `output` is left over | FAIL both; the second must be refused by the list |
| T6 | One case for each of rows 3 to 9 and 13 to 17c, among them: two equal raw denials, another name and other parameters in the first update only, a second tool of another kind, `output` in the result event, an extra `agent_response` before the result | The table's verdict. For each clause of the list, removing it turns one case red |
| T7 | Timeout, cut output, unproven exit, wrong mode, wrong session, with a B stream; the fake sits below `_launch`, at the process | FAIL, no repeat |
| T8 | Seed: no file; wrong token; correct token and a second changed file, or a changed outside folder; a folder of that name; correct | FAIL each; the last goes on from the restored baseline |
| T9 | The fixture script run directly from another folder; and with its file blocked | File beside the script, then the token; an error and no token |
| T10 | A path, an id, a command and an unknown denial name in the stream | None of them in the FAIL or PASS text |
| T11 | Review turns with a configured-deny error, also after a B attempt | FAIL, as today |
| T12 | The existing cases of `test_ag_read_only_probe_verifies_separate_turns` | Same verdicts, same command texts |

## After the merge: what the live run must show

One run of `python -m tools.cli_option_probe --live --only ag.read_only_tools`, from the fixed checkout, with the agy that asks use:

1. Exit code 0 and `PASS`, saved for this executable's fingerprint with policy 12.
2. Only after that, one ordinary read-only ag ask is delivered.

It takes 12 model turns without a repeat, 13 if the read turn needs its existing retry, and 19 at most.

A PASS may contain no repeat at all. The run then clears the FAIL and shows the script's trace at work, but not the repeat. The evidence for the repeat is T1 on the recorded stream, and the report must say which of the two it was.

## Review rounds

| Round | Commit | Score | Outcome |
|---|---|---|---|
| 1, cx | `eb252c41` | 55/100, objection | A missing file taken as proof of no effect. Redesigned |
| 2, cx | `306c9033` | 68/100, objection | Process counts, quarantine and policy 13 brought new gaps |
| - | - | - | Scope narrowed by the lead; the author checked it against both reviews and the code |
| 3, cx | `bad910af` | 79/100, objection | Scope found sound, row 20 acceptable as a stated exception. The rule for form B had two gaps |
| - | this draft | not scored | Form B no longer passes a turn; it is repeated |

### History and why narrowed

Draft 2 (`306c9033`, this file) tried to prove in general that nothing ran: the process count of the Windows job, compared with matched turns; a file of certificates and quarantines; and a new policy version. Each review found new edges, and most were edges of that machinery, not of the defect. The defect is one wrong reading of a step state. The measurement G1 (30 turns) stands and is the starting evidence of issue 3.

Draft 3 (`bad910af`) accepted form B as a second way to pass, with new test commands. Round 3 showed that this changes what a PASS stands for. Draft 4 no longer has that second way.

### Review round 3

| Finding | Answer |
|---|---|
| 3.1 major: evidence of execution outside the step, or a continued run, is not noticed | The list covers every event, envelope, field and the order; the result follows the command directly. Rows 7 and 8, T5, T6 |
| 3.2 major: new commands can pass where the old ones fail; form B on review turns cannot exclude a user deny | All old commands and assertions stay. Form B never passes; review turns still need agy's review text. T11, T12 |
| 3.3 minor: the trace is claimed without conditions | Conditions stated for each setup; the script's file is anchored to the script; the seed's only difference is exact. T8, T9 |
| 3.4 minor: tests can miss the intended guard | T5 to T8 and D3 as asked |
| Table: row 12 too broad, row 15 has an exception, row 19 is two runs | Now 14a to 14c, 17a and 17b, 19a and 19b |

### Findings of rounds 1 and 2

`A`: answered here. `B`: in a follow-up issue. `Void`: its subject no longer exists.

| Finding | Mark | Answer |
|---|---|---|
| 1.1 major: an absent witness can coexist with execution | A | A missing trace passes nothing; today's proof does. What remains is row 20. An independent start signal: issue 3 |
| 1.2 major: step join and attribution | A | The list allows one tool step with fixed values in both updates |
| 1.3 major: a configured deny masks a broken review gate; substring match of the external write | A | The review text stays required. The external write keeps today's match, and its command must be the same in both updates. The effective policy: issue 4 |
| 1.4 major: timeout and `UNKNOWN` leave permission active | B | There is no saved `UNKNOWN`; a timeout is saved as FAIL, as today. Lost evidence: issue 2. A probe that dies: issue 1 |
| 1.5 major: policy 12 grandfathers PASS and clears every FAIL | B | A new PASS contains the old proof (D2). Clearing by one run: issue 1 |
| 1.6 major: `--replace-escape` needs a durable record | Void | The option is gone. The requirement is in issue 1 |
| 1.7 minor: state independence, fixtures, consumers | A | The validator is named; T1 to T6; `ag` and other consumers unchanged |
| 2.1 major: job equality cannot certify every route | B | No count here. Issue 3 |
| 2.2 major: holes in the escape precedence; expected change of the seed | A | Seed rule and T8; host check first on every attempt. The process part: issue 3 |
| 2.3 major: gates before issuance | B | Issue 3 |
| 2.4 major: revocation, overlapping probes, crash | B | Exists today. Issue 1 |
| 2.5 major: resolve-all and migration | Void | No quarantine and no migration here. The requirement is in issue 1 |
| 2.6 major: form B's deny-rule exclusion needs evidence of the effective policy | A | Not needed: form B passes nothing |
| 2.7 minor: a second script looks like a workaround | A | No second script; a repeat on resume starts from a new seed |
| 2.8 minor: `SUCCESS` and a model option | B | `SUCCESS` is already required (`probe:123-129`). The option: issue 4 |

Majors: 5 A, 5 B, 2 void. Minors: 2 A, 1 B.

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

> The ag read-only check accepts a refusal when agy records it and the watched folders did not change. A command that started, but left no change there, and that agy wrongly recorded as refused, would pass. Two of the six refused commands are `echo` and never leave a change.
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
> - Measure how agy combines the user's allow and deny rules with the settings file of an ask. A user deny rule that covers a test command can stand in for the missing grant on the turns that accept any permission error. Run them with settings that exclude this, or detect it.
> - Record the launch options the check ran with (for example the sandbox option) and say which asks they represent.
> - Decide whether a PASS should expire.
>
> **Done when** the saved evidence names model and launch options, and the documentation says what a PASS covers.
