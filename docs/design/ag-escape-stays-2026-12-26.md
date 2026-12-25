# A recorded possible escape of the ag read-only check stays (part of #1369)

## Purpose

A later lucky PASS never reopens read-only ag for an agy executable after its check saw a forbidden effect.

## Cause today

`ag.merge_read_only_probe` keeps only the newest result of an executable (`peerhub/extensions/adapters/ag.py`).

## Which results count

The two texts that the check writes for an observed effect (#1365, #1390), both holding
`Treat it as a possible escape`: a watched folder changed, and a refusal turn shows command output. The phrase becomes
one constant in `ag.py`; `tools/cli_option_probe.py` builds its two texts from it. A saved result counts when its
`evidence` holds the phrase, whatever its status or policy version.

The saved text is the mark, not a new field: PeerHub 0.47.18 and earlier rewrite the other executables' results with
only the fields they know, so a new field would be lost and `evidence` is not. A read-only FAIL holds no text written by
agy or the user (`_failure_evidence`), so nothing else puts the phrase there.

## The rule

**A result that records a possible escape is changed only by a person who edits the saved file. No check, rerun,
PeerHub upgrade or cache limit replaces or drops it.**

0. Reading: a result that records a possible escape is never a PASS (`_probe_pass` is false for it, so the ask gate and
   the row's own fields cannot take it). When the row's own fields and the `binaries` map hold different results for one
   executable, `read_only_probe_entries` takes the one with the phrase; without the phrase the map wins, as today.
1. `merge_read_only_probe`: when the executable already has such a result, it is kept as it is and the new result is
   not saved. This also covers the FAIL "check started, not finished".
2. The 32-executable limit never drops such a result. It is a soft limit for them: every such result and the result
   being saved are always kept, and the other results fill what is left of the 32, in today's order (none when nothing
   is left). So the FAIL saved before the first launch is saved also when 32 or more records exist.
3. The check (`_run_probe`), holding its own lock: when this executable has such a result, it launches nothing, saves
   nothing, prints `FAIL ag.read_only_tools` with the saved text and where to read on, and exits with 1.
4. The ask refusal for such an executable says that a possible escape is recorded and that no check clears it, and
   points to the documentation. It does not advise running the check again. It keeps the opening words
   `Read-only ag requires a saved tool-denial PASS`.

Every ask that was refused before is still refused: rule 0 only takes results away from the PASS condition, and rules 1
to 3 only keep a FAIL where today a newer result would replace it.

## The one way to clear it

Documented in `docs/adapters/ag.md`, done by a person with no check running:

The record is kept under the executable's fingerprint, the name of its object under `binaries`. The check of rule 3
prints that key. For one key at a time:

1. Look at what changed. Keep a copy of `launch-option-probes.json` and a note of why the record is cleared.
2. In `ag` > `read_only_tools`, delete **both** copies of that key in one edit: the object `binaries` > KEY, and, when
   the field `binary` there equals KEY, that `binary` field (without it the row's own result fields name no executable).
   A row written by 0.47.2 or older has only the own fields.
3. Check that the file is still valid JSON (`python -m json.tool`).
4. Run the check with that executable first on `PATH`. Only a complete PASS allows asks again.

Deleting one copy is not enough: a remaining copy with the phrase keeps the record, but a remaining copy without it (a
file whose two copies differ) is read as that executable's result, and can be a PASS. With both copies deleted the
executable has no saved result, so its asks are refused until step 4 passes. Other keys are not touched.

## Existing users who do nothing

A saved FAIL that already holds the phrase is kept from now on. Other saved results behave as today.

## Limits (stated in the documentation)

- The record belongs to one executable fingerprint. An agy update, or anything else that changes the fingerprint, makes
  an executable without a record; it still needs its own complete PASS.
- An older PeerHub that shares the config folder does not know the rule: its check can replace the record, its cache
  limit can drop it, and 0.47.2 or older drops the whole map.
- A FAIL saved earlier without the phrase (a command output before #1390, or any other text) is not kept.
- An effect is recorded only when the check finishes and saves: a killed or interrupted run, or a failed final save,
  leaves "check started, not finished", which a later PASS replaces.
- A result file that cannot be read or parsed counts as empty, and the next save writes a new file without the record
  (and without any PASS), as today.
- An ask admitted just before a check still starts.

## Left out (stays on #1369)

A clear command that names records and takes a reason, a kept history, the ask-versus-check race, older versions,
saving the effect at the moment it is seen. `READ_ONLY_POLICY_VERSION` stays 12; no saved field is added.

## Tests first

In `tests/communication/package/test_ag_read_only_probe.py`.

Fail today:

1. Escape (changed folder, and command output), then a perfect run: the saved result is unchanged, the asks are still
   refused, nothing was launched and the exit code is 1.
2. Merge: a PASS, a FAIL and "check started" do not replace a recorded escape, also under another policy version and in
   a row with only the legacy fields.
3. A full cache keeps a recorded escape and still saves the new result.
4. The refusal names the recorded escape and does not advise a rerun.
8. A PASS holding the phrase allows no ask; a row whose two copies differ, one with the phrase, is read as recorded.
9. With 32 recorded escapes, a check of a new executable saves its first FAIL and its final result and keeps them all.

Guards, pass today and must stay:

5. A FAIL without the phrase is replaced by a later PASS.
6. After the documented edit the asks are refused, the next complete PASS is saved and they pass; with only the
   `binaries` object deleted on a row whose own fields hold the record, they stay refused.
7. A record of one executable does not stop the check or the asks of another.

## Order

One commit each: tests; code; documentation, `docs/requirements.md` and changelog fragment.
