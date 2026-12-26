# Workspace evidence when a writable ask hits a quota limit (#1402)

## Decision

Show the workspace evidence on the failed ask, before the caller decides what to do next.
Use the same rule for every native peer that can write to the workspace. Keep the existing turn status,
exit code, retry rules, and quota gate. Defer prediction to **Low-quota advisory before dispatch**.

## What happens today

Local fakes ran through the native target, bridge and CLI with a private scratch store and empty config home.
Each output mode used a fresh fake turn. The fake wrote `partial.txt` and then returned a quota error
with an active tool step. Results below refer to that fixture.

| Surface | Observed behavior |
| --- | --- |
| Default ask | Exit 1. `ASK-RESULT` says `status=uncertain class=quota reset_in=2m`. Stderr says to check for partial edits. It gives neither the observed count nor a path. |
| `ask --verbose` | Exit 1. Stderr also shows `changed: 1 file (partial.txt)`. |
| `ask --json` | Exit 1. `provider_limit.reason` is `quota_exhausted`. `workspace_changes` is observed with count 1 and the added path. |
| `ask --receipt-only` | Exit 1. JSON says `reason=uncertain`, `inspect=true` and has the prompt in `evidence_ref`. It can carry the provider's error and the recovery hint. No workspace field. Stderr happens to print the change summary. |
| `result PROMPT_ID` | Exit 3. `held unverified` and a changed path count. With `--json`, `workspace_comparison.paths` contains `partial.txt`. This is saved evidence. |
| `show ask PROMPT_ID --full` | Exit 1. JSON says `unknown_id` and `records_returned=0`. This command requires a verified reply. |

The terminal receipt printed on an interactive stderr is a different surface. Its renderer reports
the ask ID, profile and measurements, with no workspace evidence (read, `peerhub/cli/profile_stats.py:87`).

## Cause and controls

- The provider can stop after the edit. A completed ag tool step settled as `incomplete` with
  `refusal_reason=quota_exhausted`. An active tool step stayed `uncertain`. Before any tool step
  the no-write control settled as `not_executed`. See `peerhub/extensions/adapters/ag.py:1620,1626`
  and `peerhub/extensions/bridge_delivery.py:802,835`. A non-quota failure with the same edit had class
  `failed`. A quota failure without the edit gave the same generic default warning.
- The collector snapshots before launch and compares after the process tree exits. It stores a fenced
  comparison and returns the immediate result independently of turn status
  (`peerhub/extensions/ask.py:1265,1330,2179`). In a non-Git control the file still existed but ask JSON
  said `unavailable` and result JSON had no comparison. The existing overlapping-collectors test passed.
- Default mode returns from its result-line formatter before it reaches the change count. The later
  summary print also excludes default mode. The generic quota warning is built from the error text
  without using the comparison (`peerhub/cli/ask_cmd.py:550,587,600,1248,1305`).
  The compact receipt selects its own fields and excludes changes (`peerhub/cli/ask_receipts.py:46`).
- Fake writable cx and cc turns also wrote the file and returned structured limit errors after a tool.
  Both returned `uncertain`, class `failed`, with the path in ask and result JSON. The parser reads typed
  error events. The runtime raises a worker error containing a bounded excerpt. The CLI scans lines
  of that excerpt as plain text. A limit inside JSON can be lost even when the excerpt contains it
  (`peerhub/extensions/adapters/event_parser.py:453,515`, `peerhub/extensions/adapters/cli_runtime.py:1177`,
  `peerhub/extensions/bridge_delivery.py:750`, `peerhub/cli/ask_cmd.py:382`).
- Repeating the uncertain request did not launch a second fake. Replaying the settled incomplete turn
  returned `workspace_changes={status: unavailable, reason: replay}`. Its original comparison was still
  readable by prompt ID. Replay and result deliberately answer different questions
  (`peerhub/extensions/ask.py:1764`, `peerhub/cli/job_views.py:141,229,273`). Show only reads verified replies
  (`peerhub/cli/job_views.py:123,248`).

## Requirements and design

1. Preserve the provider's limit diagnosis at the boundary where it is still structured. In
   `IncrementalEventParser`, use the existing error candidates and classifier. Keep the limit from the
   latest actual failure, separately from the candidate used to prove a pre-work refusal. A success,
   a newer unrelated failure, or a retry notice alone supplies no such diagnosis. Ignore quoted
   limits in tool output, answers and arbitrary log records. In `CliRuntimeTarget._deliver_turn` attach
   the classified reason and bounded, sanitized reset to `RuntimeTargetError` on nonzero exit or failed
   reply parsing. Carry that optional `provider_limit` through the bridge's error detail. Keep the original worker reason, message,
   and disposition. This metadata is informational and does not become a quota-gate observation.
2. In `ask_cmd.run_ask`, compute one workspace assessment after the turn is classified and before any
   output mode branches. Use the existing structured quota reasons `quota_exhausted` and `usage_limit`
   from `reason`, `refusal_reason` or `provider_limit`, including the bridge detail. Feed the same
   diagnosis into the existing quota class and reset rendering. Retain the existing
   provider-diagnostic fallback for uncertain legacy results. Require a failed or incomplete own
   delivery that may have run, with effective native workspace write permission. Resolve the peer kind
   even for the default CLI path, and require a spec with workspace access `write` and a validated write
   grant. Require matching processed and requested prompt IDs. Skip prespawn or
   cached blocks, `not_executed`, read-only and API turns. An earlier prompt's evidence belongs to that
   prompt. Keep the existing queued and held guidance.
3. Project the assessment to stderr and to an optional `quota_workspace` string in full ask JSON and
   the single-ask receipt row. Use `changes_observed` for a positive count or moved HEAD, including
   partial comparisons. Use `no_changes_observed` only for a valid complete zero with unchanged HEAD.
   Use `unknown` for missing, invalid, skipped, replayed or partial-zero evidence. Keep the existing
   `workspace_changes` object. Paths used in the warning must be workspace-relative, redacted with the
   existing collector sanitizer, control-free and bounded. Reuse the summary formatter with at most
   five names, each at most `EVIDENCE_PATH_CHARS`, and the existing omitted-count and partial markers.
   Apply redaction to the display summary only. The scope checker still needs the original path data.
4. Keep the default stdout at one line. Emit the warning once on stderr in all ask modes for a
   matching result, including compact modes before their early return. Replace the existing verbose
   summary and generic partial-edits clause for that result. Preserve existing diagnostics and hint.
   Keep `--final-only` JSON as is. In `_receipt_bytes`, set `inspect=true` and preserve the existing
   `evidence_ref` and action. No paths in receipt JSON. Under the 1,000-byte cap, drop optional prose
   and large diagnostics before the assessment and reference. If necessary keep just status, inspect,
   assessment and reference in a minimal row. Use the same store with `peerhub result PROMPT_ID --json`
   to read saved paths. When there is no valid reference or saved comparison, inspect the workspace
   directly. `result` and `show` keep their current reply-verification rules and output.

### Exact warning text

- Observed example: `Quota limit stopped the writable ask. The workspace may contain partial edits. Inspect it before starting more work. changed: 1 file (partial.txt)`
- Valid zero: `Quota limit stopped the writable ask. No workspace changes were observed. Inspect the workspace before starting more work.`
- Unknown: `Quota limit stopped the writable ask. Workspace changes could not be verified. Inspect the workspace for partial edits before starting more work.`
- For observed changes, append the bounded summary as shown. It can report partial coverage and moved HEAD.
  A moved HEAD can contain committed paths absent from the immediate path list. The retained JSON comparison can show them.

## Failure, repeats and concurrent writes

Leave the workspace as the turn left it. No cleanup, retry, resume, automatic wait, or stream replacement.
A settled replay has no new comparison. A blocked repeat keeps the original recovery and can be inspected
by the original prompt ID. A failure after the edit but before comparison commit yields unknown when a
result is available. If the process dies before output, `result` can only read evidence already saved.
Keep the existing writer overlap, process-exit and claim checks. Concurrent or unproven comparisons
remain unknown. A comparison describes the time window, so do not attribute every file to the peer.
Users who do nothing get an extra actionable warning on a matching failure. Other asks behave as before.

## Rejected alternatives and follow-up

- Showing only a short-reset warning would miss sudden depletion and supply no edit evidence. The current
  gate uses selected pools and fresh account-scoped observations where available (`peerhub/extensions/ask.py:1860`,
  `peerhub/extensions/quota_refusal.py:137`). A short reset alone does not identify the exhausted window or
  estimate turn cost. The follow-up can test a cache-only advisory on fresh, matching, measured low quota
  with a future reset. It needs a threshold decision and controls for stale, omitted and foreign readings.
- Re-snapshotting on replay could attribute later work to the stopped turn. Rolling back could erase
  unrelated user edits. Extending show to expose held replies would change its verification contract.

## Tests first and build order

1. Add fake ag active-step and completed-step tests for default, JSON and receipt. Assert one warning,
   correct path or unknown, existing exit/disposition, receipt cap, and result/show behavior. Red today
   by the probe for the warning and receipt. Result/show controls already pass in the probe.
2. Add cx and cc typed post-tool failures with an edit, plus a retry notice followed by unrelated
   failure and a quoted error in a reply. The positive cases are red by probe. The negative cases
   should pass by reading the failure and success gates. Implement the structured handoff first.
3. Add complete zero, partial-zero, HEAD-only, malformed, non-Git, replay, large Unicode receipt and
   escaped path cases. Red by reading for the new assessment. Assert no extra launch or comparison.
   Keep the existing overlap test as the concurrency control. Implement presentation and receipt next.
4. Update `docs/commands.md` for the field and saved-evidence lookup. Run the named regressions.

Expected product delta is about 100 lines across `event_parser.py`, `cli_runtime.py`,
`runtime_contract.py`, `bridge_delivery.py`, `ask.py`, `ask_cmd.py` and `ask_receipts.py`, plus tests.
Limit the changes on the other lane's files to `run_ask` and `_receipt_bytes`. No schema migration.
Main risks are mistaking retry chatter for a stop, leaking path text, and growing the receipt.

## Not verified

The incident's version, exact cause string, original comparison state, and quota-window identity are
unknown. The fakes establish the current code paths. The harness bypassed local scratch allocation and
cx workspace admission for the fakes. No live provider run was made. If live confirmation is needed,
opt in on an ag account near exhaustion and use a fresh store and disposable Git worktree:
`peerhub --db PROBE_DB ask ag -w DISPOSABLE_WORKTREE --writable --stream quota-probe --request-id quota-probe-1 --json "Create partial.txt first, then write a small arithmetic CLI and its tests."`
If quota stops the turn after the marker, observed paths confirm a presentation gap. An unavailable
comparison identifies an additional evidence gap. A generic error despite a confirmed quota stop
identifies a diagnosis gap. Without a quota stop after the marker the run is inconclusive.
