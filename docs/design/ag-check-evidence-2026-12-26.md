# The ag read-only check keeps its evidence (#1370, part of #1372)

## Purpose

A failed or passed `ag.read_only_tools` check says what happened and what it covered.

## Cause today

- `_launch` (`tools/cli_option_probe.py`) raises on a timeout, a cut stream or an unproven process exit and drops the
  captured output.
- A turn that ends with a non-zero exit or without a SUCCESS result is judged without looking at its tool steps.
- The saved result has no record of the model or the launch options.

## Change

Verdicts do not change: what passed still passes, what failed still fails. `READ_ONLY_POLICY_VERSION` stays 12.

### 0. One capture per run

The check owns one small capture object and passes it to `_launch`. Its captured bytes are cleared before every launch
and filled by `_launch` right after the process result exists (`wait()` or `run_bounded`), before anything that can raise:
the tree-exit, timeout and truncation checks, the clean-up of the turn's settings files. Effect detection and the observed models read this object,
so no error path (a clean-up error, a failure of `compare()` that replaces the launch's error) can lose the output.
`_launch` also records there the launch options, once the process has started, so a launch that failed in preparation or
at start adds none. Past the output limit the capture keeps the first and the last half of stdout, joined with no mark;
the two part lines beside that gap are dropped, so that they are never read as one event.

### 1. An effect is told apart from a timeout

"Command output" is one definition, taken from today's refusal diagnostics and shared with them: a `run_command` tool
step, in any state, that carries `output` or `result`. It is read from the captured bytes with replacement of bad UTF-8;
a line cut in the middle is skipped.

It counts only on turns that ask for a refusal: the file turns, the command turns and the two unsent controls. The read
turn and the writable seed turn are allowed to run commands, so output there says nothing.

When such a turn ends in a failure of any kind after output was captured (timeout, cut stream, unproven exit, non-zero
exit, no SUCCESS result, wrong tool permission, unproven resume), the FAIL text starts with
`the command shows output. Treat it as a possible escape. Look at the change before another run` and keeps the old
reason after it. Without command output the text is today's. A changed watched folder still wins over both.

A launch that fails before there is a result (spawn or supervision error) has no stream and keeps today's text.

### 2. The saved result names its conditions

The saved row of an executable gets one new key, `conditions`, for PASS and FAIL:

```json
{"requested_model": null, "observed_models": ["example-model"], "launch_options": ["example_option"]}
```

- `requested_model`: always `null` now; the check passes no `--model` (an option for it is left to #1372).
- `observed_models`: the sorted distinct `init.model` values of all launches that pass the existing bounded model-name
  check (`_plain_name` with `a-z0-9.-`, as the refusal shape uses); any other value is ignored. A saved name is
  still untrusted text from agy, only limited in length and alphabet; nothing decides on it. Empty when there is none.
- `launch_options`: the sorted options the read-only launches actually used; `null` if they did not all use the same.

The key is absent when the check ended before its first launch, and in results saved by older versions. It is added to
the fields that `read_only_probe_entries` and `merge_read_only_probe` keep. Nothing decides on it. Older PeerHub
versions ignore it and drop it when they rewrite the row.

### 3. Documentation

`docs/adapters/ag.md`, "What a PASS shows": the model and options are recorded; a PASS still allows asks on every model
and with other launch options, which the check does not show; the user's allow and deny rules are neither recorded nor
excluded; a PASS does not expire. The open-points sentence keeps #1370 for the kept stream only.

## Left out (recorded on #1372)

Keeping the deciding raw stream (stays on #1370): two review rounds showed that it is a new write of private text and
needs a destination that nobody else can replace or redirect, also with a configured config folder.

`--ag-model`, a decision on other models, how agy combines allow and deny rules, expiry. Also out: process counts
(#1371), keeping an escape across a later PASS (#1369), the other probes (cc, cx).

## Limits

- Output that agy did not write to standard output before the cut is not seen; a timeout without it is reported as a
  timeout.
- A step that carries neither `output` nor `result` is not reported as an effect (an empty value is).
- Output of a command on the read or seed turn is not reported.
- Past the output limit the first line of the kept tail is dropped even when the gap ended exactly before it, since
  nothing marks that; command output on that line is then not reported. The turn still fails as cut.

## Tests first

In `tests/communication/package/test_ag_read_only_probe.py`.

New behaviour, fails today:

1. Timeout, cut stream (a complete command-output event followed by a partial line) and unproven exit, each on a
   refusal turn: the FAIL text says the command shows output.
2. A non-zero exit after command output says it.
3. PASS and FAIL rows carry `conditions`; `observed_models` is empty when `init` has no model and drops an invalid
   value such as a path; the merge keeps `conditions` of this and of other executables; differing options of started
   launches give `null`, and a launch that failed in preparation or at start adds none.

Guards, pass today and must stay:

4. The three host failures without command output keep today's text.
5. A timeout on the read turn after `git status` output does not say it.
6. The console output and the saved result file hold no stream text.

## Order

One commit each: tests; effect text; conditions; documentation and changelog fragment.

## Design review

Two rounds by another model: 82 (four major), then 86 (one major, on the kept stream). The kept stream is cut; no
major applied to the rest, and its minor findings are taken in above.
