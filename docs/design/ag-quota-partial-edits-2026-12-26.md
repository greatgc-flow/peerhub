# Workspace evidence for failed writable asks (#1402)

## Decision

After a writable native ask may have run and ends without a delivered reply, show what the comparison
knows. Quota stays in the existing reason and recovery lines. Use one rule for all native peers.

## Evidence at current HEAD

A fake ag turn wrote a file and ended on quota. An active tool step stayed `uncertain`. A completed
step settled as `incomplete`. A no-tool control settled as `not_executed` without a write
(`peerhub/extensions/adapters/ag.py:1620,1626`, `peerhub/extensions/bridge_delivery.py:802,835`).

| Surface | Today |
| --- | --- |
| Default, ag `incomplete` | Exit 1. No edit advice or paths. The hint suggests a new stream. |
| Default, ag `uncertain` on quota | Exit 1. Generic partial-edit advice, with no count or paths. |
| Default, timeout or worker error | Exit 1. No change count or paths even when the result holds both. |
| `--verbose` and `--receipt-only` stderr | Existing `changed:` summary when observed. The receipt JSON has no workspace field. |
| `--json` and `--final-only` | Full JSON has `workspace_changes`. Final-only JSON omits it. Neither prints the summary. |
| `--quiet` and `--response-out` | Compact stdout already has `changed=N` or `changed=?`. Stderr stays empty in the stub. |
| `result ID` / `result ID --json` | Held, exit 3. Text has a count, JSON has the retained paths if available. |
| `show ask ID --full` | Exit 1 with `unknown_id` for these failures. Show requires a verified reply. |

The collector runs after the cycle regardless of status and saves fenced evidence after exit
(`peerhub/extensions/ask.py:1265,1330,2179`). The default formatter skips the count and the later
summary gate excludes default mode (`peerhub/cli/ask_cmd.py:550,587,600,1248`). The documented
`changed:` line already applies to writable native asks (`docs/commands.md:107`). The quota branch
runs only for uncertain results (`ask_cmd.py:1110,1305`). A text excerpt can misclassify a quoted
limit today (`ask_cmd.py:382`). Workspace advice has no dependency on that diagnosis.

## Rule and output

1. In `run_ask`, before output branches, use the validated writable flag and the ask result.
   Require a nonempty processed prompt ID equal to the requested prompt ID, a started or
   may-have-started turn, and failure without a delivered reply. Exclude proved `not_executed`,
   prespawn refusals, and blocks that refer to earlier work. Native workspace evidence is present
   as a `workspace_changes` key even if unavailable. Use that contract to exclude API turns.
   In `ask.replay_receipt`, also require native observation before adding the synthetic replay marker
   (`ask.py:1755-1773`). Missing evidence on a half-finished native turn means unavailable.
2. Classify the existing evidence once for advice and receipt. Use `changed` for observed paths or
   HEAD movement. Use `none_seen` only for a complete zero with stable HEAD and no writable added roots.
   For missing or malformed comparison data, partial zero, no HEAD, or writable added roots use
   `unknown`. Mention any observed paths even if coverage is unknown. In `_WorkspaceEvidence.finish`,
   propagate an incomplete saved comparison to the immediate evidence's partial flag. The Git scan
   covers `-w` and misses ignored files and siblings (`workspace_changes.py:380-391`, `ask.py:1244-1255`).
3. In `finish`, build the display summary with `self.redact`, `clean_text`, and `EVIDENCE_PATH_CHARS`
   per name. Reuse the existing formatter and its five-name cap. Names are relative to the Git root.
   Keep the original `files` for scope matching and full JSON. Saved paths already use the sanitizer
   (`ask.py:1034,1351-1356`, `workspace_changes.py:847-896`).
4. Use the existing notice path once before the error hint. Default, verbose, final-only and
   receipt-only send the line to stderr. Suppress the later duplicate summary for those results.
   Full JSON keeps `workspace_changes` and captures the line in its existing `stderr` field only
   (`ask_cmd.py:873,1213`). Final-only JSON stays the same. Compact modes keep their current single
   line and stderr contract. Their `changed=0` still counts file entries when HEAD alone moved.
5. Pass the computed state to `_receipt_bytes` as optional row field `workspace`. Keep inspection and
   evidence references as today. Add the field to `_CORE_ROW_FIELDS` and reuse the 1,000-byte fallback
   (`ask_receipts.py:15,46,103-167`, `batch.py:882`). Delivered, read-only, API and unstarted rows omit it.
   Add no smaller emergency row unless the cap regression shows it is needed.

### Exact advice

- `changed: 1 file (partial.txt). The ask did not finish: inspect before new work.`
- `changed: HEAD moved. The ask did not finish: inspect before new work.` Use this for HEAD-only evidence.
- `changed: none seen by Git in -w (ignored files and other folders are outside the scan). The ask did not finish: inspect before new work.`
- `changed: unknown (comparison unavailable). The ask did not finish: inspect before new work.`
  Other fixed reasons are `comparison incomplete` and `writable added roots outside the scan`.
  If paths are known, append the existing bounded summary before the advice sentence.
- Replay with saved evidence starts with `changed: see saved comparison.` Append the same advice.
  With a valid prompt ID and a saved comparison, append ` Saved comparison: peerhub result PROMPT_ID --json`
  using the explicit store prefix and quoting from the existing recovery hints when needed.
For a fresh observed result, `finish` records the comparison before returning it. For a settled replay,
check the exact own delivery via the comparison reader in `job_views.py:141` using the current store
snapshot and generation. Give the link only for a valid saved complete or partial comparison. A failed read gives the unknown line. Never take another snapshot on replay. A blocked repeat keeps its old hint.
`result` and `show` keep their contracts. In the `incomplete` explain entry (`recovery.py:783`), say
`For a writable ag ask, inspect the workspace before starting a new stream.` The new default line
puts that step before the existing recovery command in the actual failed ask.

## Limits and rollout

Only PeerHub writers registered on the same checkout invalidate an overlapping comparison. External
edits can appear in the result. Treat the paths as changes during the turn, regardless of who made them.
A failed comparison write or unconfirmed process exit stays unknown. If the CLI dies before printing,
only the committed evidence is recoverable. No rollback, live precheck, schema change or new retry.
Default callers get one more stderr line on a matching failure. Stdout, exit code and `--quiet` stay the
same. Merged output includes the new line.
Land after `fix/ag-probe-early-notice`. Keep its `read_only_check` branch and core receipt field in
`run_ask` / `_print_ask_result` and `_receipt_bytes` / `_CORE_ROW_FIELDS`. Writable advice does not
use that field. Budget about 40 product lines plus tests in `ask_cmd.py`, `ask_receipts.py`,
`ask.py` / `workspace_changes.py`, and the explain entry. Reuse the read model. Update `docs/commands.md`, `docs/requirements.md`, `docs/adapters/ag.md`, `CHANGELOG.md` and affected explain goldens.
Keep batch and queued follow-up output for **Workspace advice for batch and follow-up turns**. They
render separate envelopes (`batch.py:676,994,1018`, `followup_cmd.py:416-429`). Update `docs/batch.md` there.
Keep **Low-quota advisory before dispatch** separate. A cached estimate cannot tell which files changed.

## Tests first

1. `test_ask_refusal_output.py`: default ag `incomplete` with one edit and advice before the hint, then
   uncertain timeout and worker error. All three observed red in CLI stubs. Final-only advice also observed red.
2. Same file: Git ignored file and sibling outside `-w` get the scoped zero text. Writable `--add-dir`
   and unborn HEAD give unknown. HEAD-only prints moved HEAD. Old evidence behavior seen in review probes. New exact output assertions are red by reading. Test a synthetic secret and a long name in each summary
   surface. Raw summary exposure is red by reading. Check full JSON's raw `files` contract separately.
3. `test_compact_ask.py` and `test_ask_refusal_output.py`: compact count and empty stderr passed in stubs.
   Receipt field and cap under long Unicode diagnostics are red by reading for the new field. Read-only, API, delivered, earlier-record and `not_executed` are controls. Only `not_executed` was seen here.
4. `test_wait_job_views.py` and `test_stall_evidence.py`: retained and corrupt lookup, same-ID replay,
   no relaunch, overlap and show verification. Result/show and no relaunch passed in fakes. The named overlap test passed. Corrupt lookup was read only.
   Replay link is red by reading. Add a batch default characterization in `test_batch_run.py` in its follow-up.
    `test_cli_recovery.py`: new explain wording is red by reading. Implement evidence, output, then docs.

## Review resolution and open points

| Finding | Answer |
| --- | --- |
| B1, B2, M1 | Generic workspace rule. Quota diagnosis and its false alarms move to the issue below. |
| M2–M4 | Incomplete first, scoped zero, HEAD-only text and a verified saved link. |
| M5–M7 | Compact contract kept, batch and follow-ups split out, summary sanitized in the collector. |
| m1–m7 | Probe status per test, existing cap, prerequisite PR first, docs, stderr effect, size and writer limits above. |

Fakes prove the presentation cause. No live command is needed. The incident's comparison and proposed tests remain unverified.

## Follow-up issue

**Preserve cx and cc limit diagnosis after tools and feed the quota gate.** Writable local fakes
edited a file then returned structured limit errors. Both had a saved path and `class=failed`.
`_provider_limit` misses quota in a JSON line or parenthetical parse error and accepts a quoted line
that begins with a limit phrase (`ask_cmd.py:382-393`). The gate also reads error text
(`quota_refusal.py:59,93`). First test whether leading with the recognized terminal summary
(`cli_runtime.py:1177-1184`) fixes both without new metadata. Cover cx error plus message-less
`turn.failed`, cc typed/assistant errors and competing candidates, retries, quoted text and read-only
guidance. Keep certainty and ACK decisions separate. Verify the correct pool is gated only on trusted evidence.
