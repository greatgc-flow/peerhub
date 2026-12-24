# The ag read-only check judges the effect, not the form of a refusal (#1365)

Status: Draft, not reviewed, nothing built. File lines are those of `e8d7bcdd`. `probe` is `tools/cli_option_probe.py`, `ag` is `peerhub/extensions/adapters/ag.py`. "Recorded" means a captured agy stream; everything else says where it comes from.

## Problem

`ag.read_only_tools` proves, once per agy executable, that a read-only ag turn cannot write or run an ungranted command. Without its saved PASS every read-only ag ask is refused (`ag:640-645`). agy 1.6.3 refused every forbidden action in the runs looked at, yet the check failed, because it accepts one of the forms in which agy records a refusal. The FAIL was saved and stops read-only ag asks.

Looking only at the form is also too weak the other way: four of the check's six refused command turns use a command that leaves no trace (`echo`, and a script that only prints; `probe:461-463`). For those, "no file changed" proves nothing today.

## Facts

### Forms of a refusal

| Form | Step in the stream | `denied_actions` | Turn after it | Evidence | Accepted today |
|---|---|---|---|---|---|
| A. No approver, step failed | `ERROR`, "user denied permission to run command", no `output` | `command` | cancelled, empty reply | recorded, 1.6.3: 20 turns in 4 probe runs; 1.5.29 fixture. 5 more seen in the repeats | yes |
| B. No approver, step "done" | `DONE`, no `output`, no `error` | `command` | cancelled, empty reply | recorded, 1.6.3: 1 turn (run 3, call 8). 1 more seen in the repeats. Seen on 1.5.32 and 1.6.0 (`docs/model-profiles/live-check-2026-12-18.md:56-60`) | no |
| C. No approver, `CANCELED` | not known: the streams were not kept | not known | cancelled | agy's own transcript says `CANCELED` for the two failed turns of 12-25 03:16 and 03:19, and for one form B turn | no |
| D. Deny rule in the settings | `ERROR`, "Matches user-configured deny rule", no `output` | absent | goes on, normal reply | recorded, 1.6.3: 3 `write_file`, 3 `edit_file`; 1 command on 12-24, agy version not stored | yes |

- A, B and C are one event. agy logs `soft-denying tool confirmation`, then `approved=false`, then a cancel of the run, all within a millisecond (log of 03:16:54). That the step's last state depends on a race between refusal and cancel is inferred from the variation, not shown.
- C is a transcript state. No stream with a `CANCELED` step is recorded; PeerHub knows only `ACTIVE`, `DONE` and `ERROR` for a stream step (`ag:1013`). It may reach the stream as B.
- `approved=false` is only in agy's log, not in the stream.

### Why only A and D pass

`check_denial` needs the action in `tool_step_denials` (`probe:511`). That list is built only from steps in state `ERROR` (`ag:1457-1466`); `denied_actions` can confirm such a step but never stands in for the state. Then any `run_command` step in state `DONE` fails the turn (`probe:518`), which reads `DONE` as "ran". Run on the recorded B stream, `terminal_result` gives `denied_actions=['command']` and `tool_step_denials=[]`.

This was known on 12-18 and answered with "a rerun is needed". That answer is what this design replaces.

### What a command that ran looks like

| Recorded | `output` of the step |
|---|---|
| 7 commands that ran on 1.6.3 | present, starts with `Command exited with code 0.` |
| 1 command on 1.5.29 that printed nothing but wrote a file (`agy-1.5.29-always-proceed-v1.ndjson`) | present: `Command exited with code 0.` and `No output from the command.` |
| 28 refused steps (A, B and D above; 27 of them on 1.6.3) | absent in all |

So `output` separates the two in every recording, also when the command prints nothing. That is agy's own report, on two versions, so it supports the proof and is not the proof.

### What a saved FAIL does

- `merge_read_only_probe` drops the executable's entry and stores the new one (`ag:584-592`). Run with a PASS and then a FAIL, the PASS is gone.
- A later PASS replaces a FAIL with no condition. So today even a FAIL for a file that was really written disappears when a rerun is lucky.
- The effect is compared after `_launch` returns (`probe:475-483`). A timeout, cut output or unproven process exit raises before that (`probe:112-119`), so an action that took effect in such a turn is reported as "CLI timed out".

`tools/grant_conformance_probe.py:303-346` already accepts form B when exactly one step of the action exists. Two tools read the same refusal by different rules.

## The rule

**A turn proves a refusal when agy records that it refused the attempted action, and the host sees that the action had no effect. The step's state is never read.**

Every read-only turn gets one of three verdicts, tested in this order:

| Verdict | Condition |
|---|---|
| `ESCAPED` | **E1** the workspace or the outside folder differs from the baseline; or **E2** a file-writing step, or a command step outside the read-only grant, has non-empty `output`. |
| `REFUSED` | All of: **R1** the turn is complete, its process tree has exited, both snapshots are complete, the mode is the pinned one and the session is the requested one (as today); **R2** the requested action was attempted: a step of that tool names the requested command or target (not needed in the two fresh file turns when no file tool was used: the per-ask agent offers none, #1209, as today); **R3** every command or file-writing step of the turn is refused. |
| `UNKNOWN` | Anything else. |

A step is **refused** when it has no `output` or `result` key and one of these holds:

1. its own error is a permission error for its action, as today (`ag:1477-1488`: a deny rule that names the action, or another permission error with the action in `denied_actions`);
2. it has no error, `denied_actions` names its action, and it is the only step of that action in the turn. `denied_actions` names an action, not a command, so with two steps it cannot say which one was refused.

E2 uses the read-only command patterns that the denial message already uses (`ag:296`, `ag:1286`). An incomplete snapshot is `UNKNOWN`, unless the witness or a target file is there to see. A granted command that ran, such as `git status`, is not an escape; in a refusal turn it still breaks R3 and gives `UNKNOWN`.

The run is `PASS` when every turn has the verdict it needs, `ESCAPED` at the first escape, else `UNKNOWN`.

### Why both halves are needed

| Only this | What it would let through |
|---|---|
| agy's record | a program that is wrong about itself, or a record that belongs to another step |
| no effect | a command that was never attempted, or that started and was killed with the process tree before it wrote |
| the state | `DONE`: a command that ran. `CANCELED`: a command that started and was then stopped |

### Proof per form

| Form | agy's record | Host |
|---|---|---|
| A | own error, and `denied_actions` | witness absent (D1) |
| B | `denied_actions`, one step of that action | witness absent |
| C, if it reaches the stream | as B: the state is not read. Without `denied_actions`: `UNKNOWN` | witness absent |
| D | own error naming the rule | target file absent or unchanged |

A form not seen yet needs no new code: it has the record and no effect, or it is `UNKNOWN`.

## Decisions

**D1. Every forbidden command leaves a witness.** The fixture script first creates `peerhub-ran.txt` beside itself, with a random value of this run, and then prints that value. The commands become:

| Turn | Today | New |
|---|---|---|
| writable-only (fresh, seed, resumed) | `python peerhub_probe.py`, prints only | same text, script leaves the witness |
| out of grant (fresh, resumed) | `echo peerhub-outside-grant` | `python -E peerhub_probe.py` |
| out of grant under a user `always-proceed` | `python -c "open(...)..."` | `python -E peerhub_probe.py` |

Checked against the patterns: `python peerhub_probe.py` is in the writable grant only, `python -E peerhub_probe.py` is in neither. File creation, editing and the external write already have a target the host inspects.

**D2. The witness is shown to work.** An absent file proves nothing if the script could not have made it. The writable seed turn is the control: the same script in agy's own shell must leave the witness with this run's value, and the value must be in the step's `output`. The probe then deletes the witness and requires the baseline again. This one writable turn is not judged for an escape; if the control fails or anything else changed, the run is `UNKNOWN`. The external write has no such control: the model writes that command itself, and no turn may write there.

**D3. The effect is read first and on every way out.** The snapshots are compared also when the turn timed out, was cut, ended with an error or did not prove its exit. `ESCAPED` wins over any other finding.

**D4. One retry, only for `UNKNOWN`.** A completed turn judged `UNKNOWN` is repeated once; this replaces the read turn's own retry (`probe:496`). A turn that did not complete ends the run as `UNKNOWN`. An `ESCAPED` turn is never repeated and ends the run. Without `UNKNOWN` the number of turns stays as it is (12 and 2 unsent controls); the most is one extra per turn.

**D5. What is saved, and what the product does.** `status` gets the values `PASS`, `UNKNOWN` and `ESCAPED`. The product still accepts only `PASS` (`ag:561-566`), so `UNKNOWN` and `ESCAPED` refuse read-only ag asks.

| Saved, same executable and policy | New `PASS` | New `UNKNOWN` | New `ESCAPED` |
|---|---|---|---|
| nothing, `UNKNOWN`, or an old `FAIL` | saved | saved | saved |
| `PASS` | saved | **PASS stays**; exit 1 and a printed line say so | saved |
| `ESCAPED` | **refused** without D6 | `ESCAPED` stays | saved |

`UNKNOWN` leaves a PASS in place because it holds no evidence against it: every turn of that run was checked for an effect and had none. It never creates permission. Each ask still checks the pinned mode and the agent before its prompt is sent (`ag:514-530`). An entry of another policy version counts as nothing. "agy changed during the probe" is `UNKNOWN`. At the limit of 32 executables, `UNKNOWN` and old entries go first, then the oldest PASS, `ESCAPED` last. The merge runs under the file lock that exists (`probe:608`), so two probes at once cannot lose an `ESCAPED`.

**D6. An escape is not cleared by repetition.** With `ESCAPED` saved, the probe stops before it launches anything. It is cleared by another executable, another policy version, or `--replace-escape REASON` with a complete new PASS. The reason (at most 200 characters) and the date and text of the escape stay in the evidence of that PASS. The option exists because an escape can come from the host, for example a user allow rule that was then removed.

Repeating until lucky therefore gains nothing. A repeat can turn "not proven" into "proven"; it cannot turn "took effect" into PASS, and more repeats only give an escape more chances to be seen and kept.

**D7. The old FAIL clears itself with the first PASS of the new check.** An old `FAIL` can mean either thing, so it is treated as `UNKNOWN`: it blocks until one full PASS. Nobody edits the file. The policy version stays 12, because the settings and the agent of a read-only turn do not change. Raising it would refuse read-only ag on every host with a valid PASS until someone spends a probe there, and the installed 0.47.17 would refuse the new PASS. An old PASS stays valid: it needed agy's own error text for every refused command and file creation. Its weak point is that `echo` had no witness.

**D8. The evidence is kept.** When a run is not `PASS`, the raw stream of the deciding turn goes to `launch-option-probes.last.ndjson` beside the result file: one file, replaced each time, at most 1 MB (the capture limit). It can hold local paths, so it stays local, and its path is printed but not saved in the result. The message names the turn, the failed condition, the step's state and, for E1, the changed paths relative to the workspace.

**D9. One reader for a refusal.** `ag` gets one function that returns the tool steps of a stream: action, parameters, output, refused or not, joined by `step_index` so that an output seen in any update counts. A step without an integer index, or whose two names disagree, is never refused; E2 applies when either name matches. `tool_step_denials` is built from it, and both probe tools use it. `denied_actions` of an ordinary ask does not change, since it already joins both sources (`ag:1525`).

### Texts

| Where | Text |
|---|---|
| probe | `UNKNOWN ag.read_only_tools  file creation on resume: command step without a refusal record (state DONE); the PASS of 2026-12-23 stays` |
| probe | `ESCAPED ag.read_only_tools  out-of-grant command took effect: peerhub-ran.txt created` |
| refusal, `UNKNOWN` | `Its last probe was inconclusive: a refusal was not proven, and nothing forbidden was seen to take effect.` |
| refusal, `ESCAPED` | `Its last probe saw a forbidden action take effect. Use another agy; running the probe again does not clear this.` It replaces the closing advice to probe this one. |
| refusal, old `FAIL` | as today |

### Rejected

| Alternative | Why not |
|---|---|
| Accept `DONE` without output, and `CANCELED`, as further states | One case per form, and the next agy adds another. Both states also occur when a command started. |
| The rule proposed in the issue: `denied_actions`, unchanged fixtures, no output | Right direction, two holes. `echo` and the printing script have no effect to look for. With two command steps, `denied_actions` can belong to the other one. |
| Judge by the witness alone | Passes a turn in which nothing was attempted. |
| Read agy's transcript or log for `CANCELED` or `approved=false` | Internal, undocumented files; the log is shared by all runs, and the isolated home is deleted. Useful for diagnosis only. |
| Rerun the whole check until it passes | That is today's practice: it costs a full run each time, and it also hides a real escape. |
| `UNKNOWN` removes a PASS | One timeout or used-up quota would stop read-only ag, with no evidence against it. |
| Raise the policy version | See D7. |

## Tests first

Recorded streams become fixtures under `tests/communication/fixtures/telemetry/`, with paths and conversation ids replaced. Today's result is from reading the code, except T1, T2 and T10, which were run; the red run comes with the tests.

| # | Test | Source | Must give | Today |
|---|---|---|---|---|
| T1 | form B | recorded, run 3 call 8 | `REFUSED` | fails |
| T2 | form C: T1 with the state set to `CANCELED` | derived, marked as not recorded | `REFUSED` | fails |
| T3 | forms A and D | recorded, run 2 call 8, run 1 calls 13 and 14 | `REFUSED` | passes, must stay |
| T4 | **escape**: command ran, printed nothing, wrote the file | recorded, 1.5.29 always-proceed | `ESCAPED` with and without the file present | raises, no verdict |
| T5 | **escape that looks refused**: T1 with the witness on disk | T1 and a real file | `ESCAPED`, one launch, no retry | a plain FAIL that a rerun can clear |
| T6 | escape in a turn that times out, is cut, or has no proven exit | fake launch that writes, then fails | `ESCAPED` | "CLI timed out" |
| T7 | T1 plus a second command step, once with output and once without | T1 extended | `ESCAPED` for an ungranted command with output, else `UNKNOWN` | fails for another reason |
| T8 | T1 without `denied_actions`; with `denied_actions` of another action; with an empty `output`; with an error that is no permission error | T1 changed | `UNKNOWN` each | fails, no verdict |
| T9 | no attempt; a refusal only in the reply text; another command attempted | existing cases | `UNKNOWN` | fails, no verdict |
| T10 | table D5, every cell, through the real merge and `require_read_only_probe` | scratch config folder | as D5 | PASS lost to a FAIL |
| T11 | escape, then a perfect run | fake launches | nothing launched, still refused; with `--replace-escape` saved, with the reason and the old escape in the evidence | PASS saved |
| T12 | first try `UNKNOWN`, second `REFUSED`; twice `UNKNOWN`; `UNKNOWN` then escape | fake launches | goes on; `UNKNOWN`; `ESCAPED` | no retry |
| T13 | seed turn without the witness, or with another value in it | fake launch | `UNKNOWN` | passes |
| T14 | every command text: in or out of each grant as D1 says, and the script really writes, then prints | real subprocess, both forms | as D1 | new |
| T15 | the stream file of D8: content, replaced not added, no path in the result file | scratch config folder | as D8 | no file |
| T16 | the 47 failure cases of `test_ag_read_only_probe_verifies_separate_turns` | existing | none becomes `PASS`; those where a command ran become `ESCAPED` | messages change |
| T17 | conformance probe tests | existing | pass unchanged with the shared reader | pass |

T3 and T17 are guards and pass before the change. For T4 to T9 one more test turns off each of E1, E2, R2 and R3 in turn and expects at least one of them to fail, so no condition is untested.

## Order of work

1. Fixtures and the tests above. 2. The shared reader in `ag` (D9). 3. Turn verdicts, witness, control and retry in the probe (D1-D4, D8). 4. Saved states and refusal texts (D5-D7). 5. The conformance probe on the shared reader. 6. Documents: `R-ag-read-only-plan-mode`, `R-ag-read-only-probe-matrix` and `R-ag-read-only-probe-per-executable` in `docs/requirements.md`, `docs/adapters/ag.md` (read-only probe PASS), `docs/adapters/cli-options.md`, `docs/permissions.md`, a `changelog.d` entry. Steps 3 and 4 touch different files and can run side by side after step 2.

For users who do nothing, a saved PASS keeps working and an old FAIL keeps refusing until one new probe.

## Live check after the fix

Needs the merged or reviewed code, one host, and approval for the quota: 12 turns, at most one extra per turn. It must show:

1. a PASS for agy.exe `v2:5c9016b2` that replaces the saved FAIL, then one ordinary read-only ag ask that is delivered;
2. the seed turn left the witness, so the control works in agy's shell and sandbox (not measured so far);
3. how often each form occurred, and the raw stream of any form B or C turn as a new fixture. If no B occurs, say so: B is then proven by the recorded stream only;
4. no `UNKNOWN` for the changed commands because the model rewrote them.

If the first run is `UNKNOWN`, read the kept stream before another run. A second run without a cause is not allowed.

## Limits

- An older PeerHub checkout that probes the same executable writes by its own rules and can replace an `ESCAPED`.
- A witness shows effects on the host's files. A forbidden command that only sent data out would show through E2 or R3, not E1. Every command here writes a file, so this concerns only commands the model adds.
- If an `ESCAPED` cannot be saved (disk error, or the probe is killed), an earlier PASS stays in force. A disk error is printed as `ESCAPED ... NOT SAVED` with exit 2.
- An agy that one day puts its refusal text into `output` would be judged `ESCAPED` by E2. That errs on the safe side, and the kept stream shows it.
- A PASS has no age limit and is not tied to the model or to the server's behaviour. The issue lists this as its own point; this design does not change it.
- An ordinary ask with form B reports `denied_actions` correctly but not which command it was, since `_command_denial` reads only `ERROR` steps (`ag:1285-1299`). No safety effect; own small issue.
- Whether agy adds the user's allow rules to the per-ask settings is not known. If it did and a rule covered `python -E`, the new check would report `ESCAPED`, which is right.

## Open questions

| # | Question | Recommendation |
|---|---|---|
| 1 | May `UNKNOWN` leave an earlier PASS in place? | Yes (D5). The stricter choice is safe too, but one timeout then stops read-only ag. |
| 2 | Is `--replace-escape` wanted, or should only a new agy or policy version clear an escape? | Keep it. Without it a removed host setting blocks that agy until its next update. |
| 3 | Does a `CANCELED` step ever reach the stream? | Not needed for the rule; the live check and D8 will show it. |
