# A recorded ag read-only breach stays (#1369)

## What main does today

Policy 13 uses `FAIL` for a confirmed or possible breach. It saves it on detection.
A timeout without breach evidence is `INCONCLUSIVE`. An interrupted run can leave `UNFINISHED`.
A clean rerun can recover from either. A refusal turn with an active command and no proven denial can still be a breach.
[Probe save path, lines 1261–1305](../../peerhub/extensions/launch_probe.py#L1261) · [Gate design, sections 4.1–4.3](ag-read-only-gate-2026-12-26.md) · [Operator guide, lines 233–262](../adapters/ag.md#read-only-probe-pass)

| Path | What a complete PASS does today | Source |
| --- | --- | --- |
| Same fingerprint | Replaces any saved FAIL, including one from an older policy or without a digest. It also discards a FAIL carried in `previous_fail`. | [ag.py 633–657](../../peerhub/extensions/adapters/ag.py#L633) |
| Identical bytes, other fingerprint | Removes every matching policy-13 FAIL or UNFINISHED row with that digest. It restores any file-specific `previous_fail`. A FAIL without matching byte identity stays file-specific. | [ag.py 641–648](../../peerhub/extensions/adapters/ag.py#L641) |
| Changed bytes and fingerprint | Keeps the old breach unless it is evicted. The new bytes can pass in their own right. Their newer PASS can also support unconfirmed asks of other bytes. | [ag.py 641–648, 749–770](../../peerhub/extensions/adapters/ag.py#L749) |
| Full table | Every save keeps its own row and at most 31 others. FAIL and current blocking rows rank last for eviction, so a FAIL can still fall out once the table fills with blockers. | [ag.py 603–610, 663–668](../../peerhub/extensions/adapters/ag.py#L663) |
| Older PeerHub writing the same file | A policy-12 writer can replace its own fingerprint, evict other rows and strip their digest and nested evidence. Its gate requires its own policy for PASS. Writers from before the map can drop it entirely. | `2c7d687b` [ag.py 563–593](https://github.com/greatgc-flow/peerhub/blob/2c7d687b/peerhub/extensions/adapters/ag.py#L563) · `6c0e52ba^` tools/cli_option_probe.py 574–586 |
| Two saved copies of one row | The `binaries` map wins over the row's own fields for the same fingerprint. A conflicting breach in the mirror is ignored and can disappear on any merge. | [ag.py 613–630, 667–668](../../peerhub/extensions/adapters/ag.py#L613) |

Saving on detection and serializing checks are also in place.
A later PASS can still erase a breach. An exact clear and retained history are missing.
Ask admission is independent of the check lock. The shipped probe gives recovery a CLI entry point.
[Probe command, lines 15–38](../../peerhub/cli/probe_cmd.py#L15) · [Old-version behavior, lines 296–300](../adapters/ag.md#read-only-probe-pass)

## Keep the breach outside the rolling results

Keep records and clear events at `ag.read_only_breaches` in `launch-option-probes.json`.
Use the same file lock and atomic replacement for history and rolling results.
Keep the ordinary rolling merge, ranking, 32-row cap and mirror rules.

Every reader and writer uses one rule. Active records are uncleared history plus every
unrecorded ag read-only FAIL from policy 13 or later.
Check the raw map, mirror and retained `previous_fail`. Match on fingerprint, time and evidence.
Count a match once. Keep the known digest if a duplicate lacks it. Keep both records when known digests differ.
Two breaches on one fingerprint with the same evidence in the same second can share a match.
The error is on the safe side. The match stays active and blocks until a deliberate clear.
A cleared record cannot absorb a raw FAIL. Derive a stable ID for each unmatched row from its saved fields.
If that ID is in history, use the first unused numbered suffix. Readers report these IDs from the snapshot.
Before a merge or eviction, fold unmatched records into history. Save both together under the file lock.
At detection, give each breach a fresh ID even if its time and evidence repeat.
Keep its policy, fingerprint, time, evidence, and digest and size when known.
Save the new record and rolling FAIL together. If the save fails, keep the existing `BREACH NOT SAVED` report and the unfinished block.
Active records block under every later policy. A full clear proof must use the current policy.

A missing file gives no saved proof. A writer can create it. An absent history key gives empty history.
If an existing file cannot be read, or its JSON or history (records, clear events) is invalid, refuse read-only ag and
stop every label from writing it. The refusal and diag name the file.
After a read error they say to retry or repair access, because another program can hold the file for a moment.
Only for a file that was read and is invalid do they say to move it aside. This loses its history and cached proof.

Accepted limit. A policy-12 or earlier FAIL is an ordinary block on its file.
A full current PASS on that file replaces it. Version 0.47.22 ships this rule.
Policy 12 recorded refused commands as breaches. On 2026-12-26, such a record was proved false.
Those rows mix real breaches with harmless failures.
Classifying them by a phrase in evidence text would be a special case.

## Gate and recovery

Use active records alongside the normal blocks in `ag.read_only_check`, which also serves diag.
A digest blocks all its byte-identical copies. Without a digest, the block applies to its fingerprint.
Use record sizes to decide when to hash. A digest with no usable size requires a hash before admission.
Refuse if the required hash cannot be verified.
Exclude blocked proof from direct admission and fallback. An eligible fallback PASS must also be newer than every active breach.
An unfinished or inconclusive check adds no breach record. A harmless timeout needs only the ordinary retry.

Use `peerhub probe --live --only ag.read_only_tools --clear-breach ID --reason "what was reviewed"`.
The refusal, diag `command` and probe output give this full command with one `--clear-breach` per applicable ID and
`--reason ""`. An empty reason is refused before any launch, so the printed command does nothing until a person fills it in.
One helper in `ag.py` returns the applicable IDs and the command. The probe does not repeat the match.
The diag alert keeps the whole command (its action is exempt from the 200-character line limit). A compact ask receipt
cuts its cause at 200 characters, so there the text points to `peerhub diag` first.
A plain check under an active record launches nothing and saves nothing. It exits 1. In `--json`, it reports `FAIL`, `saved: false` and `command`.
Require `ag.read_only_tools` as the sole `--only` when clearing, in both the CLI and `launch_probe.main`. Reject a reason without a clear.
Under the check lock, validate the named active IDs and a nonblank reason before launching.
Report distinct errors for an unknown or inactive ID, wrong scope and blank reason.
A byte-identical copy can prove a digest. A file-specific record needs its fingerprint. A record with no testable match stays active.

After a full PASS, reread and revalidate those exact IDs under the result lock.
In one save, commit the PASS and append a clear event per named ID with time, reason and proof.
Remove any remaining raw FAIL for those IDs in the same save, including a retained `previous_fail`.
Keep the original records and all unnamed blocks. The check lock serializes checks.
Recovery records no clear if it is interrupted, is inconclusive, detects a breach or cannot commit.
If a committed recovery PASS leaves applicable IDs, exit 1. In `--json`, report `PASS`, `saved: true` and `command` for those IDs.
A committed PASS that lifts the block exits 0.

## Boundaries

Admission uses the snapshot read at the turn's last gate. A turn admitted just before a check can still start.
Each later turn checks again. A saved unfinished check blocks its bytes as today.
[cli_runtime.py 388–395, 740–742, 973–989](../../peerhub/extensions/adapters/cli_runtime.py#L740) · [launch_probe.py 1242–1264](../../peerhub/extensions/launch_probe.py#L1242)

Older readers ignore the history. An older policy-13 reader can use a rolling PASS despite an active record.
A policy-12 reader needs its own PASS. Older writers can replace or strip the rolling rows.
A 0.47.22 writer (policy 13 without history) keeps the sibling history. An older writer can still discard rolling evidence before an updated writer records it.
A writer without the locks can race an updated write.
Records belong to one config home. Keep the existing home for updated PeerHub and give the old version a new home.
Policy 13 stays because the full proof is unchanged.

## Tests first

| Input | Expected | Fails on main |
| --- | --- | --- |
| Observed effect or possible breach, then a plain check of the same file or identical copy | No launch or save. Both asks stay refused. Refusal, diag and probe give the full clear command with all applicable IDs. | Yes |
| Active ID and a reason, then a full PASS | Named block ends with proof. The original record and reason remain. | Yes |
| Clear names A, then B is saved before recovery locks, or is observed during recovery | A saved PASS clears A and leaves B blocking. Check exit 1 and the JSON command for B. When recovery detects B, both stay active. | Yes |
| The printed command run unedited (empty reason), or a clear with unknown ID, wrong scope or missing sole `--only` | Nothing is launched or cleared. Assert each specific error, then show a valid clear succeeds. | Yes for the specific errors and the valid clear |
| Recovery is inconclusive, interrupted or cannot save its PASS and clear together | No clear is recorded. The original ID still blocks. | Yes |
| Killed, harmless timeout or inconclusive check, then full PASS | No active record. Normal admission recovers. | No |
| Old-policy FAIL and perfect check of identical copy, then of the original | The copy cannot clear the file-specific block. The original can. | No |
| Mirror and map disagree, including two different policy-13 FAILs for one fingerprint | Distinct matches get distinct IDs. A duplicate counts once. | Yes |
| A full table of blockers, then a new save | Same 32 cache rows as main. The evicted breach still blocks its bytes. | Yes |
| Active breach whose bytes later pass in the cache, then a changed executable | The blocked proof cannot support fallback. Other bytes with their own PASS can still run. | Yes |
| Ask pauses after the gate, then a check saves UNFINISHED | The admitted turn may start. The next turn is refused. | No |
| An old reader or writer uses the shared file after a recovery PASS that leaves a block | The old reader can use its own policy's PASS. A 0.47.22 write preserves the history used by the updated gate. | Yes for the updated gate |
| Damaged file or malformed history, then a check of ag or `cc.restricted` | No label overwrites the file. The ag refusal and diag name it and explain the cost of moving it aside. | Yes |
| Read error on a good file (`PermissionError`), then the same | No label overwrites it. The text says retry or repair access and never to move the file. The next read works again. | Yes |
| Five active IDs on one executable | Diag shows the whole command. The compact receipt points to diag. | Yes |
| A 0.47.22 writer saves a FAIL after history already exists | The updated gate sees an ID at once. A write by another label retains it even if the rolling row is later replaced. | Yes |
| Policy bump with a recorded breach and an unrecorded policy-13 FAIL | Both still block and require a clear with current proof. | Yes |
| Save fails on breach detection | The probe reports `BREACH NOT SAVED`. Earlier history and the unfinished block survive. No clear is saved. | Yes for retained history and the clear |

Implementation files are `peerhub/extensions/adapters/ag.py`, `peerhub/extensions/adapters/profiles.py`,
`peerhub/extensions/launch_probe.py`, `peerhub/cli/probe_cmd.py`, `peerhub/cli/diag_cmd.py` and `peerhub/_probe_args.py`. Update the `probe.txt` CLI help snapshot.
Add cases in `test_ag_read_only_probe.py`, `test_cli_option_probe.py` and `test_ag_probe_gate.py`.
Update `docs/adapters/ag.md`, `docs/requirements.md` and a changelog fragment.
