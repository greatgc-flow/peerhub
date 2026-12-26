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

The Wanted separation is met for policy 13. Older FAILs still have an unknown kind.
Saving on detection and serializing checks are also in place.
A later PASS can still erase a breach. An exact clear and retained history are missing.
Ask admission is independent of the check lock. The shipped probe gives recovery a CLI entry point.
[Probe command, lines 15–38](../../peerhub/cli/probe_cmd.py#L15) · [Old-version behavior, lines 296–300](../adapters/ag.md#read-only-probe-pass)

## Keep the breach outside the rolling results

A saved breach stays active until a deliberate clear names its ID and a full PASS covers its scope.
Keep the breach history at `ag.read_only_breaches` in `launch-option-probes.json`.
The history and the rolling results use the same file lock and atomic replacement.
Leave the merge, ranking, 32-row cap and mirror rules for rolling results as they are.
This keeps every ordinary eviction the same, even when all 32 slots hold breaches.

At the existing save-on-detection point, give each breach a unique ID even if its time and evidence repeat.
Keep its policy, fingerprint, digest and size when known, time and evidence.
Save the history entry and the normal FAIL in one write. A save failure keeps the existing failure report.
A normal rerun can save PASS and report the active IDs and continued refusal. It leaves their blocks in force.

When the history is absent, read both raw copies of the saved rows, including retained `previous_fail`.
Use the structured policy-13 FAIL status. Give each distinct saved record a stable ID from its fingerprint and saved fields.
Count an identical mirror once. Preserve two different breaches even when they name one fingerprint.
An ordinary ask or diag can show these IDs from the file as read.
The first updated read-only ag check saves them before merging. It leaves an empty history if there were none.
A policy-12 or earlier FAIL remains an ordinary file-specific block. A full PASS on that file can replace it.
Those rows mix breaches with harmless failures. Use neither quoted evidence nor a blanket permanent block to classify them.
An unreadable results file or malformed history refuses read-only ag and makes its probe writes fail.
A missing results file means first use.

## Gate and recovery

Use active records alongside the normal blocks in `ag.read_only_check`, which also serves diag.
A digest blocks all its byte-identical copies. Without a digest, the block applies to its fingerprint.
Include history sizes in the hash check. If a digest has no usable size, verify content before admitting an ask.
Proof covered by an active record gives no admission or fallback. Active records count in the existing fallback time check.
Different bytes can still use their own PASS. Their PASS can support unconfirmed fallback if it is eligible and newer.
An unfinished or inconclusive check adds no history. A harmless timeout needs only the ordinary retry.

Use `peerhub probe --live --only ag.read_only_tools --clear-breach ID --reason "reviewed the effect"`.
Allow multiple `--clear-breach` flags on this one check. Require a nonblank reason and active IDs in scope.
The refusal and diag show applicable IDs. The history shows the evidence for each ID.
The command avoids a hand edit of two cache copies and records the reason and proof under the lock.
It starts the full check only after validating the exact IDs under the existing check lock.
A byte-identical copy can supply proof for a digest. A file-specific record needs that fingerprint.
Only after a full PASS, reread and revalidate those IDs under the result lock.
In the same atomic save as that PASS, append a clear event for each named ID with time, reason and proof.
Keep the original records. An unnamed breach stays active even if it has the same fingerprint or time.
If the check is interrupted, is inconclusive, sees a breach or cannot commit, no clear is recorded.
A breach during the recovery check gets its own ID, and another check cannot run while recovery holds the lock.

## Boundaries

Admission uses the snapshot read at the turn's last gate. A turn admitted just before a check can still start.
Each later turn checks again. A saved unfinished check blocks its bytes as today.
[cli_runtime.py 388–395, 740–742, 973–989](../../peerhub/extensions/adapters/cli_runtime.py#L740) · [launch_probe.py 1242–1264](../../peerhub/extensions/launch_probe.py#L1242)

Older readers ignore the history. An older policy-13 reader can use a rolling PASS despite an active record.
A policy-12 reader needs its own PASS. Older writers can replace or strip the rolling rows.
The old read-modify-write path keeps the sibling history. A breach saved by an old check after import remains cache-only.
Use separate config homes when mixing versions. The durable rule applies to updated readers and writers.
Policy 13 stays because the full proof is unchanged.

## Tests first

| Input | Expected | Fails on main |
| --- | --- | --- |
| Observed effect or possible breach, then a perfect run on the same file or identical copy | PASS is saved. Both copies are refused and the original ID remains. | Yes |
| Active ID and a reason, then a full PASS | Named block ends with proof. The original record and reason remain. | Yes |
| Clear names A, then B is saved before recovery locks, or is observed during recovery | A can clear only after a full PASS. B survives in both orders. | Yes |
| Clear with unknown ID, wrong scope or blank reason | No launch or clear. | Yes |
| Recovery is inconclusive, interrupted or cannot save its PASS and clear together | No clear is recorded. The original ID still blocks. | Yes |
| Killed, harmless timeout or inconclusive check, then full PASS | No active record. Normal admission recovers. | No |
| Old-policy FAIL and perfect check of identical copy, then of the original | The copy cannot clear the file-specific block. The original can. | No |
| Mirror and map disagree, including two different policy-13 FAILs for one fingerprint | Every distinct breach has an ID. An exact duplicate counts once. | Yes |
| A full table of blockers, then a new save | Same 32 cache rows as main. The evicted breach still blocks its bytes. | Yes |
| Active breach whose bytes later pass in the cache, then a changed executable | The blocked proof cannot support fallback. Other bytes with their own PASS can still run. | Yes |
| Ask pauses after the gate, then a check saves UNFINISHED | The admitted turn may start. The next turn is refused. | No |
| An old reader or writer uses the shared file after a normal rerun | The old reader can use its own policy's PASS. A normal old write preserves the history used by the updated gate. | Yes for the updated gate |

**Changed files for implementation** — `peerhub/extensions/adapters/ag.py`, `peerhub/extensions/launch_probe.py`,
`peerhub/cli/probe_cmd.py` and `peerhub/_probe_args.py`. Update the `probe.txt` CLI help snapshot.
Add cases in `test_ag_read_only_probe.py`, `test_cli_option_probe.py` and `test_ag_probe_gate.py`.
**Documents for implementation** — Update `docs/adapters/ag.md`, `docs/requirements.md` and a changelog fragment.
**Open** — Ask/check serialization would hold or cancel admitted work. Leave that race documented.
Old-version enforcement needs separate config homes. Effects never saved cannot be recovered here.
A record with no testable matching executable stays active. History grows with recorded breaches and clears.
