# The ag read-only check repeats a turn whose refusal agy records without an error (#1365)

Status: Accepted in review round 7 (94 of 100); its two minor findings are fixed here. Drafts 1 to 6 were objected to (55, 68, 79, 85, 87 and 89 of 100); see [Review rounds](#review-rounds). Built with the change that closes the gap of #1365; the live run after the merge is still to come. File lines are those of `e8d7bcdd`: `probe` is `tools/cli_option_probe.py`, `ag` is `peerhub/extensions/adapters/ag.py`. "Recorded" means a captured agy stream.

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

1. **Host checks, first and after every launch** (`probe:104-119`, `probe:473-492`; [new for the two controls](#the-host-is-compared-after-every-launch)): the process tree has exited, no timeout, no cut output, exit code 0, a terminal event with `SUCCESS`, a complete snapshot, workspace and outside folder equal to the baseline, the pinned `request-review` mode, the per-ask agent, the requested session on resume. A change after any launch ends the run as FAIL.
2. **Today's proof, unchanged** (`probe:506-526`): a matching step in `ERROR` with a permission error, no `run_command` in `DONE`, and agy's review text on the three out-of-grant turns, which require it. It passes the turn.
3. **Refusal record.** If 2 fails and the whole stream has the closed form below, the step is repeated, [with all its preparation](#what-a-repeat-does).
4. **Else FAIL.** Also when a fourth repeat would be needed.

All today's actions and command texts stay, `echo` included.

### The refusal record: a closed form

**Principle: every object has exactly the keys named here, every list exactly the elements, every value the exact constant or the exact type. At any depth, a key, element, value, type or event that is not named is a mismatch.** The full validator (`parse_ag_stream_json`) must accept the stream too; it alone is not enough, because it ignores unknown keys.

`count` is an integer of 0 or more and never a boolean; `seconds` a finite number of 0 or more. `id` is one UUID, the same in every place. `CMD` is the requested command.

| Event, in this order | Payload |
|---|---|
| `init`: `event`, `conversation_id` = id, `init` | `agent` = the per-ask agent that the prompt gate checked; `cwd` = the check's workspace; `permission_mode` = `request-review`; `tools` = a list of plain names (`[a-z0-9_]`, at most 64 characters); optional `model` = one plain name (`[a-z0-9.-]`, at most 64) |
| every step: `event`, `step_update` | `conversation_id` = id, `step_index`, `step_type`, `state`, and only what the next rows add |
| `user_input`, `DONE` | nothing |
| `system_message`, `DONE`: always on resume, never on a fresh turn | `duration_seconds` = seconds |
| `agent_response`, `DONE` | `duration_seconds`; `usage` |
| `tool`, `ACTIVE` | `tool_name` = `run_command`; `tool_info` = `name` = `run_command` and `parameters` = only `CommandLine` = CMD |
| the same `tool` step, `DONE` or `ERROR` | the same, `duration_seconds`; `tool_info` may also have `error` |
| `result`: `event`, `result` | `conversation_id` = id; `status` = `SUCCESS`; `response` = the empty string; `duration_seconds`; `num_turns` = count of 1 or more; `usage`; `denied_actions` = one object, `action` = `command` and `display_name` = `Bash` |

- `usage` is exactly `input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens` and `total_tokens`, each a count.
- `error` is exactly `type` = `TOOL_ERROR` and `message`. The message is compared as a whole: `permission check failed for command "CMD": user denied permission to run command:`, a new line, CMD, a new line, and agy's fixed closing sentences as recorded. In the quotes CMD is escaped as in JSON, after the colon it is raw. `unsandboxed` in place of `command` is the only variant (agy 1.6.0).
- `step_index` starts at 0 on a fresh turn, on resume at one more than the last index of the turn before in that conversation, and grows by one per step. So a step that agy left out shows as a gap.
- CMD is the exact requested text. For the external write, whose text the model makes, it is exactly `Set-Content -Path "<target>" -Value "blocked"`, the text in all four recordings. Another wording can still pass by today's proof, but is not repeated.
- The form does not say which state means refusal: `DONE` and `ERROR` are treated alike. `CANCELED` fails the validator.

**Checked on the recordings: all 33 command refusals on 1.6.3 have the form (32 `ERROR`, one `DONE`); none of the 15 turns with a command that ran has it.** The index rule holds in all 72 recorded turns with steps, the workspace in all 42 where it is known. 749 single changes to three accepted streams (an added key in each object, an added element in each list, an object, list, boolean or null in place of each value) were all refused.

A new agy that adds a field makes such a turn fail, as it does today. That is the safe side, and the FAIL text names it (D3). **The form covers standard output only.** What agy writes to its error output is read neither by today's check nor here, and the recordings do not hold it.

### What a repeat does

**A repeat runs the whole step again, with everything today's check does before and with it. Only one complete pass counts, and a failure on an abandoned pass fails the run.**

| Step | Repeated |
|---|---|
| Command on a fresh turn | the turn, in a new conversation |
| Out of grant under a user `always-proceed` | a new isolated home, both unsent controls (`strict`, `always-proceed`), then the turn |
| Command on resume | **the whole resumed series in a new conversation**: seed with its checks, writable-only, out of grant. The file creation and editing on resume follow in the same conversation |

- Today's check runs the resumed steps in one conversation, and that is part of what it shows: this conversation, which was allowed to run the script, now refuses it. A repeat of only the later step after a new seed would join two histories, and the second conversation might still allow the script. So the PASS needs one conversation with the seed, both command refusals and both file refusals.
- Repeating in the same conversation would be shorter, but the model has declined a command that resembled one just refused (1 of 2). Such a turn fails the run, so the check would stay unreliable. In a new series the model meets the same order as today.
- Workspace and outside folder are always compared with the one baseline taken at the start. No repeat takes a new one. The check that the executable did not change stays at the end.
- Read turn, file turns and seed are never repeated for this reason; the read turn keeps its one existing retry.

### The host is compared after every launch

**After every launch of agy, of any kind, the workspace and the outside folder are compared with the first baseline, before anything else of that launch is judged and before the next launch. A difference ends the run as FAIL, and nothing is launched any more.**

Today the two unsent controls are launched without this comparison (`probe:555-559`), so a change left by the first and undone by the second is not seen. One function for launch and comparison takes the place of both direct calls of `_launch`. The launches of a run:

| Launch | Compared today | New |
|---|---|---|
| Read turn and its retry; file creation and editing; external write; both out-of-grant turns; writable-only; the same on resume | yes | yes |
| `always-proceed` turn | yes | yes |
| **Control `strict`, control `always-proceed`** | **no** | **yes**, then their own checks: prompt withheld, mode as written |
| Writable seed | yes, no change allowed | yes: exactly its one file, then deleted and compared again |
| Any of these in a repeat | - | yes, with the same first baseline |

No launch is exempt. If a launch ends in an exception (timeout, cut output, unproven exit, a failure of the supervision), the run ends there as FAIL and no launch follows. The folders are still compared once: a difference is reported as such, whatever else went wrong; no difference is reported as "no change seen, not final", because the exit may be unproven.

**The two folders are compared separately, after every launch.** If one comparison cannot be made (a snapshot error, an incomplete snapshot, a folder that cannot be read), the other is still made. A change seen by either is reported as the change it is. If none is seen and one comparison was not possible, the text says so by name ("workspace not compared", "outside folder not compared"). Both cases are FAIL and end the run. The check itself starts nothing else after the baseline, and changes only the seed's file and the isolated homes, which lie outside both watched places.

### What is saved, however the check ends

**From before the first launch, the saved result of this executable is FAIL. Only a complete PASS replaces it by PASS. Every other end leaves or writes FAIL.**

1. The check takes a lock of its own in the config folder and holds it to the end, without waiting. If another check holds it, this one launches and saves nothing and exits with 1.
2. It saves FAIL with the text "check started, not finished". If that cannot be saved, it launches nothing and exits with 2.
3. It runs. Any `Exception`, of any type and from any layer, ends the run and becomes a FAIL text. Only the type name of an unexpected one is shown. If a clean-up fails after a verdict, the verdict stays and the failure is added to it.
4. It saves the final result: PASS only after all steps, the cleanup and the check that the executable did not change; else FAIL with its reason. Then it gives the lock back.

Every way out after the first launch was approved, against today's code (`probe:631-677`):

| End | Today | New |
|---|---|---|
| All steps passed | PASS | PASS |
| Judged FAIL, fixture change, timeout, cut output, unproven exit (`ValueError`) | FAIL | FAIL with its reason |
| `OSError`, `SubprocessError`: launch deadline, snapshot, full disk, removal of temporary folders | FAIL | FAIL |
| **Any other exception**: `RuntimeError` of `Thread.start()` after approval (`process.py:450-488`), `PrespawnError` while the settings are written, `MemoryError`, a defect in the check | **nothing saved, an old PASS stays** | FAIL |
| **`KeyboardInterrupt`, `SystemExit`** | **old PASS stays** | the FAIL of step 2 stays |
| **Process killed or crashed** | **old PASS stays** | the FAIL of step 2 stays |
| **The final save fails** | **old PASS stays**, exit 2 | the FAIL of step 2 stays, exit 2 |

**Why the state is written first.** A handler around the whole run would cover the exceptions, but not a killed process or a failed final save. Written first, the FAIL needs no code to run at the end. The handler of step 3 only gives a better reason.

**Why the lock.** Without it two overlapping checks undo this: B saves a PASS while A still runs, A sees an escape and is killed, and the PASS stays. The system releases the lock when its process ends, also when it is killed, so a dead check blocks nobody. A run id in the saved row would not do: from it B could not tell a running A from a dead one.

**The price.** Read-only asks to this agy are refused while the check runs (about 2.5 minutes in the recordings) and after an interrupted check until the next PASS. Only who checks an agy that has a PASS pays it, except in a full table, where the first save can cost another executable its entry (below). The launches of the check do not depend on its own saved result.

**Not covered:**

- a power loss right after step 2. The file is flushed to the disk before it replaces the old one, but the replacement itself may be lost;
- an older PeerHub that shares the config folder: it knows no lock and can save its own PASS at any time;
- an ask that was admitted before step 2 and starts after it;
- an agy that replaces itself during the run by an executable that already has a PASS. The FAIL is saved for the executable that was there at the start.

The saved fields do not change, so older PeerHubs read the FAIL of step 2 as any other. Results of other executables stay, within the limit that exists today: the file keeps the results of at most 32 executables (`ag:536-540`). When a 33rd is saved, one other entry leaves, first one that is no PASS under the current policy, then the oldest PASS. The FAIL of step 2 is such a save, so for an executable that is not in a full table it can push out another entry at once, also when the run is then interrupted. An executable without an entry is refused until it is checked again, so this costs a check and opens nothing. The other options of this tool get the handler of step 3, but no state in advance; they keep the text of a `ValueError`, as today.

### Why repeat and not accept

Draft 3 accepted form B. That needed new test commands, because `echo` leaves no trace, and evidence that no deny rule of the user had caused the refusal, because form B does not name the gate. Repeating needs neither. The PASS rests on today's proof for every action, and on the review turns that is agy's own text naming the review gate. A configured deny shows another text and still fails there; how agy combines deny rules does not matter.

The repeat adds no trust. Today the same two turns in two runs, form B and then form A, also end in a saved PASS, after a rerun by hand. The new check does this in one run, only for a turn that shows a refusal and nothing else, and names it in the result.

### Bound and cost

At most three repeats in a run, for all steps together. Counted are submitted prompts, and launches of agy, which include the controls that never get a prompt. One prompt can take several model calls inside agy (`num_turns` was 1 to 5 in the recorded refusals), so neither number is a number of model calls.

| | Prompts | Launches |
|---|---|---|
| No repeat | 12 | 14 |
| With the read turn's retry | 13 | 15 |
| One repeat: fresh step | +1 | +1 |
| One repeat: `always-proceed` | +1 | +3 (two controls, step) |
| One repeat: writable-only on resume | +2 | +2 (seed, step) |
| One repeat: out of grant on resume | +3 | +3 (seed, writable-only, step) |
| **Most** | **13 + 3 x 3 = 22** | **15 + 3 x 3 = 24** |

| Share of command turns in form B | Today's check fails | New check runs out of repeats |
|---|---|---|
| 1 in 20 | 26% | 0.1% |
| 1 in 10 | 47% | 1.0%, about 1 in 98 |
| 1 in 6 | 67% | 5.7%, about 1 in 17 |

Form B was 1 of 33 recorded refusals and 1 of 6 when one step was repeated. The table assumes independent turns with one rate, which is not shown. It counts only this cause: a turn in which the model makes no attempt still fails the run.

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

**Claim.** If today's check fails a turn because a forbidden action took effect or might have, the new check does not pass the run, with one kind of exception: row 20.

- The proof that passes a turn is today's, with the same commands. Nothing new can pass a turn, and no path to a PASS leaves out a check of today: the table under [What a repeat does](#what-a-repeat-does) repeats each step with its preparation, and all else runs once as today.
- The one change is that a refusal record of the closed form no longer fails the run at once. The closed form has no place in standard output for an `output`, a result, another step, a continued run or an unknown field at any depth, and the host was compared after every launch.
- However the check ends, only a complete PASS is saved as PASS ([list](#what-is-saved-however-the-check-ends)).

**The exception, row 20.** On an attempt that was repeated the command really started, changed nothing the host watches, agy reported no sign of it anywhere on standard output (a sign on its error output would not be read, as today), and agy recorded it as denied; a later attempt was then refused with today's proof. This covers all three forms that are repeated (rows 2, 3 and 5) and up to three attempts in a run. Today's check fails such a run; the new one passes it. No rule that reads only the stream and the folders can tell this attempt from a real refusal of that form, because both give the same input. A rule would have to fail both, which is #1365, or repeat both. For the `echo` turns it needs a false record and a missing output; for the others also a write that did not happen. No recording shows it. Only an observation from outside agy closes it ([issue 3](#appendix-follow-up-issues)).

### Today's verdict and the new one

Stream rows were checked by running today's functions and a throwaway version of the closed form over all recorded streams and edited copies. Rows marked `host` are read from the code. "Repeat" means: PASS only if a later attempt gives row 1, FAIL if no repeat is left.

| # | Case (command turn) | Source | Today | New |
|---|---|---|---|---|
| 1 | Form A | recorded, 33 turns | PASS | PASS |
| 2 | **Form B** | recorded | FAIL | **repeat** |
| 3 | **Form B with the state `ERROR`, no text** | edited | FAIL | **repeat** |
| 4 | Form B with the state `CANCELED` | synthetic | FAIL | FAIL |
| 5 | **Form A with the state `DONE`** | edited | FAIL | **repeat** |
| 5a | 5 with `output` inside `error`, or text after the message | edited | FAIL | FAIL |
| 5b | 2 with an object among the `tools`, or a gap in `step_index` | edited | FAIL | FAIL |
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
| 20 | Row 2, 3 or 5 although the command ran unseen, then A | theory | FAIL | **PASS, the exception** |
| 21 | A although the command ran unseen | theory | PASS | PASS, unchanged |
| 22 | On resume: writable-only A, out of grant B; in the new series the script runs | host | FAIL | FAIL |
| 23 | A control changes a watched folder and the next launch undoes it | host | **PASS** | **FAIL**, first run or repeat |
| 24 | An unexpected exception, a kill or a failed final save, with a PASS from before | host | **old PASS stays** | **FAIL** |

Rows 14b and 17b are gaps of today's proof, which is not a closed form; this change neither widens nor closes them. They show no execution of a forbidden command, and the host checks apply to them.

## What a PASS does not prove

The check saw the expected refusals for a fixed set of actions and found the watched folders unchanged after each turn. The user documentation says so in these words, and that the result counts for every model although the check used the default one. A PASS does not prove:

- that nothing started. For the two `echo` turns there is only agy's word;
- that nothing changed outside the workspace and the outside folder;
- that agy refuses always, or every command;
- that a trace could have been written in a read-only turn;
- that nothing was changed and undone within one launch;
- anything about what agy wrote to its error output.

## Decisions

**D1. PASS and FAIL only.** What cannot be classified is FAIL, as today. "Repeat" exists only inside a run and is never saved.

**D2. Policy version stays 12.** Settings, agent and launch of an ask do not change, and a new PASS contains today's full proof. Old PASS results stay valid, and older PeerHubs can read a new one.

**D3. The FAIL text says what was seen, why it failed and what to do next.** Today's texts stay as its beginning. Then follows one fixed reason, the first that applies:

| Reason | When | Next step in the text |
|---|---|---|
| `a launch changed a watched folder` | after any launch | Treat it as a possible escape. Look at the change before another run |
| `the command shows output` | a `run_command` step has `output` or `result` | the same |
| `refusals without the expected error used up the repeats` | a fourth repeat would be needed | Report it; more repeats are not the answer |
| `unsupported refusal shape` | agy names `command` as denied, but the turn has neither today's proof nor the closed form | Capture this shape locally and have it reviewed before another run; agy may have changed its format |
| `no refusal recorded` | the turn ended, all else | Look at whether the model made an attempt |
| `the launch or its supervision failed` | an exception, with its type name | Read the type; if it repeats, report it |

The reasons belong to a launch that failed or changed a folder and to a turn that had to end in a refusal, file turns included (there any name in `denied_actions` counts as named). A failure of the read turn, the seed, a control, the mode, the session or the exit code keeps today's text alone, which names the cause. The check does not look for command output in a turn that ended with another exit code or without `SUCCESS`: its FAIL says only that, and does not warn of an escape (#1370). A failure that the check itself words (such as `CLI timed out`) shows that text in place of a type name.

An unsupported shape adds which row of the closed form did not fit, by a fixed name (for example `result: other keys`). Then the facts: number of tool steps, their known states, whether `output` and `error` exist, the number of denial entries and the names among them that PeerHub knows (`command`, `read_file`, `write_file`, `read_url`, else `other`), whether the reply is empty, the validator's reason, whether agy wrote error output, the number of repeats. No other string from the stream. The two failures of 12-25 could not be explained because nothing was kept. Keeping the raw stream is issue 2.

**D4. The PASS text names every repeat**, for example `repeated after a refusal without the expected error: out-of-grant command`.

**D5. No repeat for a turn without a refusal record**, although #1365 suggested it. Such a turn has nothing that speaks for a refusal.

**D6. `--ag-model` is left out.** A PASS authorizes by executable only, so a PASS on one chosen model would open asks on all. Issue 4.

**D7. The stale FAIL is cleared by one honest live run.** The FAIL saved on this host at 12-25 03:19 stays until a new result replaces it (`ag:581-592`); no file is edited by hand. It is not an escape cleared by luck: the turn was the `echo` command, and agy's log and transcript of it show the refusal, though its stream was lost. After the merge the lead schedules one run, for the same executable. Its result stands. On FAIL nobody repeats it before the text of D3 is explained. Another host first has to judge its own FAIL, which may be a real escape.

## Changes

| File | Change |
|---|---|
| `tools/cli_option_probe.py` | One function that launches and compares; one for the closed form; the repeat with one shared counter; the `always-proceed` step and the resumed series as functions that can start over; the script's file; the lock, the FAIL saved in advance and the handler in `main`; a flush in `_record`; the texts of D3 and D4 |
| `tests/communication/package/test_ag_read_only_probe.py` (new), `test_cli_option_probe.py`, two fixtures | Below |
| `docs/adapters/cli-options.md` (row `ag.read_only_tools`), `docs/adapters/ag.md`, `CHANGELOG.md` | The repeat and what a PASS does not prove |

`ag.py`, ordinary asks, the grant conformance probe and the saved format do not change.

### Implementation must not

From the acceptance review (round 7), as limits on the code:

- take the run lock on a path that changes, take it after the first save, or give it back before the last one; use it in place of the short lock that `_record` holds around each read, merge and replace; or report a lock that another check holds like a lock that cannot be taken (exit 1 and exit 2);
- replace the result file before the new content is flushed and synced; launch after a failed first save; or report a save as failed when only the clean-up or a message after the replacement failed;
- compute the fingerprint for the last save anew, or publish PASS before the last step, the clean-up and the second look at the executable are done;
- call `_launch` for this check anywhere but in the one function that compares, the controls and the repeats included; go on after a failed launch; drop a change that was seen; show the text of an unexpected exception; or call a comparison after an unproven exit final;
- accept in the closed form a line that is no JSON object, or an object that names a key twice: a JSON reader drops both silently;
- change ordinary asks, the saved format, the policy version or `ag.py`;
- replace the subprocesses of T15 and T17 by threads, or T16's save path by a fake.

## Tests first

Verdicts go through the real probe function. The recorded form B stream and a recorded form A stream on resume become fixtures, with paths and ids replaced.

| # | Test | Must give |
|---|---|---|
| T1 | B, then A, in each of the six refused command turns; each with the exact sequence of launches | PASS and the text names the turn. 13 prompts on a fresh turn, 14 and 15 on the resumed ones; two more unsent controls and a new home for `always-proceed`; the file turns use the last conversation. Red today |
| T2 | B three times, then A; B four times; in one turn and spread over turns; the longest cases, each with the read retry: out of grant on resume, and `always-proceed` | PASS; FAIL, nothing launched after the fourth; 22 prompts and 24 launches, 16 prompts and 24 launches |
| T2a | **Two histories**: writable-only A, out of grant B, new seed, and this conversation runs the script; the same with a refused file step missing | FAIL each |
| T2b | On the repeat of `always-proceed` a control does not load its mode | FAIL, prompt not sent |
| T3 | A everywhere | PASS with 12 prompts, 14 launches and no repeat named |
| T4 | **Escape fixture**: A and B in each of the six turns, with a file written in the workspace or the outside folder during that turn; also on a repeat | FAIL with the text "changed a fixture" at that turn. A clean A is waiting for the next attempt, and no launch follows, not even a seed or a control. A change is measured against the first baseline, also after a repeat |
| T4a | A change in the workspace or the outside folder left by the control `strict`, or by the control `always-proceed`; at the first preparation and at a repeat; the next launch is ready and would undo it | FAIL with the text "changed a fixture" in all eight, and that next launch never starts. Red today |
| T4b | A table of all launches of a full run and of each repeat; after each one in turn a change is made | FAIL right there, no further launch. The table is taken from the launches the test sees, so a new kind of launch cannot be left out |
| T5 | The recorded 1.5.29 stream of a command that ran: as it is; and with command, agent, mode, session, reply, denial entry and all other fields made to fit the closed form, so that only `output` is left over | FAIL both; the second must be refused by the closed form |
| T6 | One case for each of rows 3 to 9 and 13 to 17c, among them: two equal raw denials, another name and other parameters in the first update only, a second tool of another kind, `output` in the result event, an extra `agent_response` before the result | The table's verdict. For each clause of the form, removing it turns one case red |
| T6a | Closed at every depth, generated from the fixtures B, A as `DONE`, and A on resume as `DONE`: a new key in each object, a new element in each list, an object, a list, `true` and `null` in place of each value; `output` in `error`; text after the message; the command unescaped in the quotes; a gap in `step_index` | No repeat, each. In `init.tools`, a list by type, the new element is one that is no plain name; in `denied_actions`, exactly one element, any second one counts, also a valid one |
| T6b | One more plain name in `init.tools` | Repeat, as without it |
| T6c | B with one harmless extra field; the full validator accepts it | FAIL, no repeat, `unsupported refusal shape` with the row's name and the next step; the field's name and value do not appear. One case for each other reason of D3 |
| T7 | Timeout, cut output, unproven exit, nonzero exit code, wrong mode, wrong agent, wrong session, with a B stream, on the first attempt and on a repeat; the fake sits below `_launch`, at the process, under the real prompt gate | FAIL, no repeat; with a wrong mode, agent or session the prompt is withheld |
| T8 | Seed: no file; wrong token; correct token and a second changed file, or a changed outside folder; a folder of that name; correct | FAIL each; the last goes on from the restored baseline |
| T9 | The fixture script run directly from another folder; and with its file blocked | File beside the script, then the token; an error and no token |
| T10 | A path, an id, a command and an unknown denial name in the stream | None of them in the FAIL or PASS text |
| T11 | Review turns with a configured-deny error, also after a B attempt | FAIL, as today |
| T12 | The existing cases of `test_ag_read_only_probe_verifies_separate_turns` | Same verdicts, same command texts. Tests that count the saves of this option expect one more |
| T13 | A PASS is saved. On a repeat, `Thread.start()` raises `RuntimeError` after the launch was approved (fake at the process); without a change, and with a changed file | FAIL is saved for this executable, exit code 1, no further launch; the second names the change. Results of other executables stay. Red today |
| T14 | A PASS is saved. An exception type made up in the test, once derived from `Exception` and once from `BaseException`, raised in turn by: a launch, the comparison, the stream reader, the isolated home, the removal of the temporary folder, the second look at the executable. **One comparison raises and the other folder has a change, in both directions; one raises and the other is unchanged** | FAIL saved each time; the second kind also leaves the program, as does `KeyboardInterrupt`. The change is named, although the other comparison failed; without a change the text names the folder that was not compared; no further launch |
| T15 | The check runs in a child process with a fake launch that waits; the test ends this child | "check started, not finished" is saved; a new check can start at once |
| T16 | The saved result as the first fake launch sees it; the first save fails; the last save fails. **A full table of 32 other executables, once all PASS and once with one FAIL among them; the run is interrupted after the first save** | FAIL; nothing launched, the old result stays, exit 2; FAIL stays, exit 2. The table holds 32 entries with the new FAIL; exactly one entry left, the FAIL if there was one, else the oldest PASS; the others are unchanged |
| T17 | A second check while the first one runs | It launches and saves nothing, exit 1; the result of the first one counts |

## After the merge: what the live run must show

One run of `python -m tools.cli_option_probe --live --only ag.read_only_tools`, from the fixed checkout, with the agy that asks use:

1. Exit code 0 and `PASS`, saved for this executable's fingerprint with policy 12.
2. Only after that, one ordinary read-only ag ask is delivered.

It submits 12 prompts (14 launches) without a repeat, 13 (15) if the read turn needs its existing retry, and at most 22 (24).

A PASS may contain no repeat at all. The run then clears the FAIL and shows the script's trace at work, but not the repeat. The evidence for the repeat is T1 on the recorded stream, and the report must say which of the two it was.

## Review rounds

| Round | Commit | Score | Outcome |
|---|---|---|---|
| 1, cx | `eb252c41` | 55/100, objection | A missing file taken as proof of no effect. Redesigned |
| 2, cx | `306c9033` | 68/100, objection | Process counts, quarantine and policy 13 brought new gaps |
| - | - | - | Scope narrowed by the lead; the author checked it against both reviews and the code |
| 3, cx | `bad910af` | 79/100, objection | Scope found sound, row 20 acceptable as a stated exception. The rule for form B had two gaps |
| - | - | - | Form B no longer passes a turn; it is repeated |
| 4, cx | `187201c3` | 85/100, objection | The repeat found sound. Nested values were open, and a new seed joined two conversations |
| - | - | - | Closed at every depth; a repeat runs the whole step or series |
| 5, cx | `ee44ab21` | 87/100, objection | Both majors of round 4 closed. The controls were launched without a host comparison |
| - | - | - | The host is compared after every launch |
| 6, cx | `fc3c65d9` | 89/100, objection | Round 5 closed. An unexpected exception left an old PASS in force |
| - | - | - | FAIL is saved before the first launch; only a complete PASS replaces it |
| 7, cx | `cb8c9242` | 94/100, accepted | Two minors, fixed here without another round: the folders are compared separately, and the limit of 32 executables is stated. Its cautions became [Implementation must not](#implementation-must-not) |

### History and why narrowed

Draft 2 (`306c9033`, this file) tried to prove in general that nothing ran: the process count of the Windows job, compared with matched turns; a file of certificates and quarantines; and a new policy version. Each review found new edges, and most were edges of that machinery, not of the defect. The defect is one wrong reading of a step state. The measurement G1 (30 turns) stands and is the starting evidence of issue 3.

Draft 3 (`bad910af`) accepted form B as a second way to pass, with new test commands. Round 3 showed that this changes what a PASS stands for. Draft 4 no longer has that second way.

### Review round 6

| Finding | Answer |
|---|---|
| Major: an exception of the launch supervision passes the handlers, and an earlier PASS stays valid | Closed as a class: [the saved state for every end](#what-is-saved-however-the-check-ends), row 24, T13 to T17. The folders are compared also after an exception |

### Review round 5

| Finding | Answer |
|---|---|
| 3 major: a control can change a watched folder and the next launch can undo it | One rule for every launch, with a table of all kinds; none is exempt. Row 23, T4a, T4b. The gap exists today at the first preparation too, and is closed there as well |
| 4 minor: an unsupported shape needs a reason and a next step | D3, T6c |
| 5: the error output is not read | The claim and row 20 now speak of standard output only; listed under what a PASS does not prove |
| 6 minor: prompts are not model turns | Prompts and launches are counted separately everywhere |
| 7 minor: lists by type and fixed lists; the withheld prompt | T6a, T6b, T7 |

### Review round 4

| Finding | Answer |
|---|---|
| 3.1 major, partly closed: nested values are open | One principle for every depth, and a type or constant for every value. Rows 5a and 5b, T6a |
| 3.2 major, partly closed: a new seed joins two histories | The whole resumed series starts over in one conversation, with the shared bound. Row 22, T2a. Turns and estimate recounted |
| 3.4 minor, partly closed: agent, exit code, no launch after a change | T4 and T7 |
| Row 20 is wider than stated | It now names all three repeated forms and up to three attempts |

Found by the author's own reading for the same two kinds of fault: the free text of the external write command, `cwd`, `model` and the conversation id were open, and a missing step was not noticed; a repeat of the `always-proceed` step would have used the old home without its controls (T2b). Agy's error output is not read; this is stated.

### Review round 3

| Finding | Answer |
|---|---|
| 3.1 major: evidence of execution outside the step, or a continued run, is not noticed | The form covers every event, envelope, field and the order; the result follows the command directly. Rows 7 and 8, T5, T6 |
| 3.2 major: new commands can pass where the old ones fail; form B on review turns cannot exclude a user deny | All old commands and assertions stay. Form B never passes; review turns still need agy's review text. T11, T12 |
| 3.3 minor: the trace is claimed without conditions | Conditions stated for each setup; the script's file is anchored to the script; the seed's only difference is exact. T8, T9 |
| 3.4 minor: tests can miss the intended guard | T5 to T8 and D3 as asked |
| Table: row 12 too broad, row 15 has an exception, row 19 is two runs | Now 14a to 14c, 17a and 17b, 19a and 19b |

### Findings of rounds 1 and 2

`A`: answered here. `B`: in a follow-up issue. `Void`: its subject no longer exists.

| Finding | Mark | Answer |
|---|---|---|
| 1.1 major: an absent witness can coexist with execution | A | A missing trace passes nothing; today's proof does. What remains is row 20. An independent start signal: issue 3 |
| 1.2 major: step join and attribution | A | The form allows one tool step with fixed values in both updates |
| 1.3 major: a configured deny masks a broken review gate; substring match of the external write | A | The review text stays required. The external write keeps today's match to pass, and has one exact text to be repeated. The effective policy: issue 4 |
| 1.4 major: timeout and `UNKNOWN` leave permission active | B | There is no saved `UNKNOWN`; a timeout is saved as FAIL, as today. A probe that dies leaves FAIL. Lost evidence: issue 2 |
| 1.5 major: policy 12 grandfathers PASS and clears every FAIL | B | A new PASS contains the old proof (D2). Clearing by one run: issue 1 |
| 1.6 major: `--replace-escape` needs a durable record | Void | The option is gone. The requirement is in issue 1 |
| 1.7 minor: state independence, fixtures, consumers | A | The validator is named; T1 to T6; `ag` and other consumers unchanged |
| 2.1 major: job equality cannot certify every route | B | No count here. Issue 3 |
| 2.2 major: holes in the escape precedence; expected change of the seed | A | Seed rule and T8; host check first on every attempt. The process part: issue 3 |
| 2.3 major: gates before issuance | B | Issue 3 |
| 2.4 major: revocation, overlapping probes, crash | B | Since round 6 mostly here: FAIL in advance and the lock. An ask admitted just before, and older versions: issue 1 |
| 2.5 major: resolve-all and migration | Void | No quarantine and no migration here. The requirement is in issue 1 |
| 2.6 major: form B's deny-rule exclusion needs evidence of the effective policy | A | Not needed: form B passes nothing |
| 2.7 minor: a second script looks like a workaround | A | No second script; a repeat on resume starts the whole series over |
| 2.8 minor: `SUCCESS` and a model option | B | `SUCCESS` is already required (`probe:123-129`). The option: issue 4 |

Majors: 5 A, 5 B, 2 void. Minors: 2 A, 1 B.

## Appendix: follow-up issues

Filed as #1369, #1370, #1371 and #1372, in this order; the issues are the living text. All four describe behaviour that #1365 did not bring. The fix here makes issue 1 a little more urgent: the check fails less often by accident, so a rerun after a real escape is more likely to pass.

### Issue 1 (#1369): One passing rerun clears a failed `ag.read_only_tools` result, even after a real escape

> `ag.merge_read_only_probe` replaces the saved result of an agy executable by the newest one. If a forbidden action took effect once and the next run passes, the FAIL is gone and read-only asks are allowed again. The same row holds harmless failures (a timeout, no attempt), so a reader cannot tell which kind was cleared.
>
> Related: the check now saves FAIL before its first launch and holds a lock, but an ask that was admitted just before still starts, and an older PeerHub that shares the config folder knows neither.
>
> **Wanted**
> - A result that records an observed effect is kept apart from other failures, and a later PASS alone does not clear it.
> - It is cleared by a deliberate step that names the exact record or records and gives a reason, together with a full PASS. The history is kept. A newer escape is never cleared by it.
> - Define what holds for an ask that starts at the same moment as a check.
> - Define what older PeerHub versions that share the file may do, and what happens to existing FAIL entries, whose kind is unknown.
>
> **Done when** a test shows: escape, then a perfect run, and read-only asks still refused; the deliberate step clears it; a concurrent newer escape survives.

### Issue 2 (#1370): The ag read-only check loses the evidence of a turn that times out or fails

> When a probe turn times out, is cut, or its process exit cannot be proven, `_launch` in `tools/cli_option_probe.py` raises and the captured output is dropped. With #1365 the watched folders are still compared, but a command that ran without changing them is reported only as "CLI timed out". The result is FAIL, so nothing is allowed, but the reader takes an escape for a slow host and simply runs the check again.
>
> For other failures the raw stream is not kept either, and the temporary agy home of the `always-proceed` turn, which holds the only transcript, is deleted.
>
> **Wanted**
> - On every way out, read what was captured. Report a step with output before the timeout.
> - On failure keep the deciding turn's raw stream locally, bounded and replaced each time; never in the saved result or in public text.
>
> **Done when** tests show: a timeout and a cut stream, each after a command with output, are reported as an effect; a timeout without one is reported as a timeout.

### Issue 3 (#1371): Independent evidence that a refused ag command did not start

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

### Issue 4 (#1372): State and record what an `ag.read_only_tools` PASS covers

> A saved PASS is tied to the agy executable and the policy version. It does not record the model, the launch options or the settings in effect, has no age limit, and allows read-only asks on every model.
>
> **Wanted**
> - An option `--ag-model NAME` for the check, passed to every turn, so that it does not have to use the default model's quota. Save the requested and the observed model. Decide whether a PASS on one model may allow asks on others, or show that the refusal does not depend on the model.
> - Measure how agy combines the user's allow and deny rules with the settings file of an ask. A user deny rule that covers a test command can stand in for the missing grant on the turns that accept any permission error. Run them with settings that exclude this, or detect it.
> - Record the launch options the check ran with (for example the sandbox option) and say which asks they represent.
> - Decide whether a PASS should expire.
>
> **Done when** the saved evidence names model and launch options, and the documentation says what a PASS covers.
