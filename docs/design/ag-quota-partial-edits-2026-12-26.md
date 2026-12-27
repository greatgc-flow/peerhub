# Workspace evidence for failed writable asks (#1402)

Design score: 93 of 100 after two reviews (66, 86) and four edits.

## Decision

After a writable native ask may have run and ends without a delivered reply, show what the comparison
knows. Quota stays in the existing reason and recovery lines. Use one rule for all native peers.

## Evidence at current HEAD

The ag quota fake stayed `uncertain` with an active step and settled as `incomplete` after a completed step. The no-tool control wrote nothing and settled as `not_executed`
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

The collector saves fenced evidence after exit regardless of status (`peerhub/extensions/ask.py:1265,1330,2179`). The default formatter skips the count and the later
summary gate excludes default mode (`peerhub/cli/ask_cmd.py:550,587,600,1248`). The documented
`changed:` line already applies to writable native asks (`docs/commands.md:107`). The quota branch
runs only for uncertain results (`ask_cmd.py:1110,1305`). A text excerpt can misclassify a quoted
limit today (`ask_cmd.py:382`). Workspace advice has no dependency on that diagnosis.

## Rule and output

1. In `run_ask`, before output branches, require the validated writable flag, matching nonempty
   processed and requested prompt IDs, certainty other than `NOT_STARTED`, and a status other
   than `delivered`, `recovered_terminal`, `not_executed` and `blocked_uncertain`.
   Use the `workspace_changes` key (including unavailable evidence) to identify native results.
   In `ask.replay_receipt`, add the replay marker to every writable ask, also with an injected CLI runtime (`ask.py:1755-1773`).
   It keeps `scope_breach` "unavailable" for `--expect-paths`.
   When host-check retries run under one ask, merge all turns' observed paths, retain any moved HEAD
   or partial flag, and require complete comparisons for every turn that started. A missing comparison
   makes the merged result partial and prevents a reported zero. Apply the advice and receipt
   to a failed final turn even if it was `not_executed`. Each retained turn still has its own evidence.
2. Classify once for advice and receipt. Order is `changed` when any path or a moved HEAD was seen,
   else `unknown`, else `none_seen`. Unknown covers missing, malformed, partial or incomplete comparison,
   replay, missing HEAD and writable added roots that resolve outside the resolved workspace. With `changed`, append ` (not everything was compared)`
   to the summary for incomplete coverage. `finish` adds `comparison_complete` (the saved value) to the
   immediate evidence. Only the new advice and receipt field read it. `partial` and `scope_breach` stay
   as they are. Git scans `-w` and misses ignored files and siblings (`workspace_changes.py:380-391`, `ask.py:1244-1255`).
3. In `finish`, build the display summary with `self.redact`, `clean_text`, and `EVIDENCE_PATH_CHARS`
   per name. Reuse the existing formatter and its five-name cap. Names are relative to the Git root.
   Keep the original `files` for scope and full JSON (`ask.py:1034,1351-1356`, `workspace_changes.py:847-896`).
4. Use the existing notice path once before the error hint. Default, verbose, final-only and
   receipt-only send the line to stderr. Suppress the later duplicate summary for those results.
   Full JSON keeps `workspace_changes` and captures the line in its existing `stderr` field only
   (`ask_cmd.py:873,1213`). Final-only JSON stays the same. Compact modes keep their current single
   line and stderr contract. With complete coverage, their `changed=0` still counts file entries when HEAD alone moved.
5. Pass the computed state as an optional argument to `_receipt_bytes` for the row field `workspace`. Keep inspection and
   evidence references as today. Add the field to `_CORE_ROW_FIELDS` and reuse the 1,000-byte fallback
   (`ask_receipts.py:15,46,103-167`, `batch.py:882`). Omit the field for delivered, read-only, API and entirely unstarted asks. Add a smaller fallback only if the cap test requires it.

### Exact advice

- `changed: 1 file (partial.txt). The ask gave no reply: inspect before new work.`
- `changed: HEAD moved. The ask gave no reply: inspect before new work.` Use this for HEAD-only evidence.
- `changed: none seen by Git in -w (ignored files and other folders are outside the scan). The ask gave no reply: inspect before new work.`
- `changed: unknown (comparison unavailable). The ask gave no reply: inspect before new work.`
  Other fixed reasons are `comparison incomplete` and `writable added roots outside the scan`.
- Settled replay prints `changed: not compared again (replay). The ask gave no reply: inspect before new work.`

Never take another snapshot on replay. A blocked repeat keeps its old hint. In the `incomplete`
explain entry (`recovery.py:783`), say `For a writable ag ask, inspect the workspace before starting a new stream.`

## Limits and rollout

Only registered PeerHub writers on the same checkout invalidate overlapping comparisons. Paths can include external edits.
A failed comparison write or unconfirmed process exit stays unknown. If the CLI dies before printing,
only the committed evidence is recoverable. No rollback, live precheck, schema change or new retry.
Default callers get one more stderr line on a matching failure. The default line, exit code and
`--quiet` stay the same. Merged output includes the new line.
Land after `fix/ag-probe-early-notice`. Keep its `read_only_check` branch and core receipt field in
`run_ask` / `_print_ask_result` and `_receipt_bytes` / `_CORE_ROW_FIELDS`. Writable advice does not
use that field. Budget about 40 product lines plus tests in `ask_cmd.py`, `ask_receipts.py`, `ask.py` /
`workspace_changes.py` and the explain entry. Update `docs/commands.md`, `docs/requirements.md`, `docs/adapters/ag.md`
and affected explain goldens.
**Workspace advice for batch and follow-up turns** covers their separate envelopes (`batch.py:676,994,1018`,
`followup_cmd.py:416-429`), `docs/batch.md` and pointing a replay to its saved comparison for callers who may read it.
Keep **Low-quota advisory before dispatch** separate. A cached estimate cannot tell which files changed.

## Tests first

1. `test_ask_refusal_output.py::test_failed_writable_ask_shows_changes`: ag incomplete before the hint,
   timeout, worker error and `denied_empty` with one edit. First three red in stubs, last red by reading.
   Final-only advice was red in stubs. Own-ID `blocked_uncertain`, read-only, API, earlier-record and
   `not_executed` are controls by reading. The no-tool control was also run.
2. Same file, `test_failed_writable_ask_comparison_coverage`: ignored file and sibling give scoped zero.
   Unborn HEAD and added roots outside the workspace with zero give unknown. An inside root still allows scoped zero.
   With paths or moved HEAD, changed takes priority even with outside roots or incomplete coverage.
   `test_workspace_summary_bounds_redacted_names` covers each summary surface and raw full JSON `files`.
   New assertions are red by reading. Old coverage behavior was seen in review probes.
3. `test_compact_ask.py::test_workspace_receipt_preserves_scope_and_cap`: delivered unborn HEAD with
   matching `--expect-paths` stays `observed_clean` and `inspect=false` (review control passed).
   Receipt field under long Unicode diagnostics is red by reading. Compact count and empty stderr passed in stubs.
4. `test_ask_refusal_output.py::test_failed_writable_replay_advice`: exact replay line is red by reading.
   No relaunch passed in fakes. The existing overlap control in `test_stall_evidence.py` passed.
   `test_cli_recovery.py::test_incomplete_explain_inspect_first` is red by reading. Build evidence, output, then docs.
5. `test_ask_refusal_output.py::test_host_check_retry_workspace_evidence` covers prior edits followed by
   timeout or an unstarted retry, a complete no-edit control, a missing comparison, and combined
   paths and flags. The receipt and full JSON carry the same workspace assessment.

## Review resolution and open points

| Finding | Answer |
| --- | --- |
| B1, B2, M1 | Generic workspace rule. Quota diagnosis and its false alarms move to the issue below. |
| M2–M4 | Incomplete first, scoped zero, HEAD-only text and an explicit replay line. |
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

### #1422 review reconciliations

With main's text classifier and quota gate, both a leading terminal summary and a later quoted line produced the
same usage-limit diagnosis and 30-minute reset in a local replay. The gate now uses structured adapter evidence for
uncertain deliveries.

- `test_a_quota_refusal_blocks_the_pool_until_its_reset` on main expects an unstructured error alone to close the pool. The gate now requires adapter evidence or a settled refusal with a reset.
- After an ag tool step, a quota phrase on a later terminal line may be quoted tool output. The stream remains uncertain and the phrase cannot close the pool.
- With no ag terminal, a limit on the first stderr line can close the pool even on exit zero. Settlement still needs proof that the turn ended or never ran.
- Read-only verdicts retain their reason and recovery advice. An accepted `incomplete` ag turn retains its structured limit on both the initial ask and replay.

The ag quota group passed 53 tests. The scoped pre-PR run passed Pyright and 19 tests, and the final retry
passed seven tests including the skip and NOW gates. Retrying main's blocked cases against the Git-free package
gave 75 passes, the expected text-only quota assertion failure, and two Windows SQLite teardown errors.
