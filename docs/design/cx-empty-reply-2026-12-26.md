# Issue #1401 — Explain and inspect an incomplete cx reply

## Decision and acceptance

- Keep the reply proof. Record what the parser saw at the point where it decides that the reply is incomplete.
  The reason must survive the terminal commit and same-request replay. A completed final reply must still deliver.
- Keep exit 1, `class=response_output_failed`, `cause=reply_incomplete`, and compact `chars=0`.
  State what was expected and what was found. Use the same reason in text, compact, summary, JSON, final-only and receipt-only.
- Both `peerhub explain` codes must resolve in text and JSON. Explain how to inspect the original prompt ID in its store.
- `peerhub show ask PROMPT_ID --full --json` must return the scoped failure, including when the reply record
  is missing. Return 3 for a held result, with a null response. Verified success stays exit 0; foreign IDs stay unknown.
- Make the diagnostic and read changes independently of a live reproduction. Repair any proven provider incompatibility
  at the parsing boundary with a fixture for its actual event shape.

## Cause and evidence

- `peerhub/extensions/adapters/cx.py:636–671` requests JSONL on stdout and sends the prompt over stdin.
  PeerHub expects a completed `agent_message` for the same turn, followed by `turn.completed`.
  It prefers a final phase and accepts unphased text as fallback. Commentary and analysis are progress
  (`peerhub/extensions/adapters/common.py:183–194`, `peerhub/extensions/adapters/event_parser.py:569–618,636–665`).
  There is no reply file involved in capture. `--response-out` is written later.
- A turn with only commentary satisfies the terminal checks but selects zero reply text and sets answer loss.
  A turn with final text plus an open reply item or an unknown event also sets answer loss.
  The predicates collapse to one boolean (`event_parser.py:161–167,478–541`, same directory).
  `peerhub/extensions/adapters/cli_runtime.py:1187–1192,1220–1235` uses the full or incremental parser,
  writes the proof flag and carries some event names, but drops the specific loss reason.
- `peerhub/extensions/ask.py:163–175` omits the body. `peerhub/cli/ask_cmd.py:1133–1177,1197–1199`
  prints a generic failure and the size of the delivered reply, zero on failure. This size says nothing about captured bytes.
  A nonzero provider exit or missing terminal event takes a different path (`cli_runtime.py:1177–1206`, same directory).
- The ledger commits terminal JSON before appending a response and acknowledging the offset
  (`peerhub/extensions/bridge_ledger.py:1225–1247,1354–1408`). `show ask` requires an acknowledged,
  proved response in its query. A withheld response fails that query and becomes `unknown_id`
  (`peerhub/cli/job_views.py:101–137,225–255`). This can happen even when all rows exist.
- Ran guarded fake cx through the CLI with an empty config home, scratch `CODEX_HOME` and `PEERHUB_DB`,
  and a writable fixture. The stub asserted the child environment and `--json -`. A commentary-only completion
  returned exit 1 and the reported codes. SQLite had a terminal, acked delivery with a response pointer
  and false proof. `show ask` returned `unknown_id`; `result` returned held. Compact replay showed `chars=0`
  with no new model starts. Changing only the scratch home with identical bytes, then only the store, reproduced it.
  A final `OK` control with both variables set delivered and both readers returned it. Both missing explain codes
  returned exit 2. The existing `unknown_id` entry returned 0.
- Ran parser controls. Final text with an open item or unknown event was nonempty but unproved.
  A known tool-only completion was empty with no answer loss. A turn with no completed item raised a parse error.
- Known from the report: stopping the older managed daemon did not clear the failure.
  `PEERHUB_DB` selects the store (`peerhub/cli/store_select.py:135–142`).
  The adapter inherits the prepared home and resolves its own executable (`cli_runtime.py:240–252,364–370,782–783`,
  adapter directory; `peerhub/extensions/adapters/registry.py:17–28`). Plain `codex exec` is not the same launch.
  The live event shape and the roles of the home, store, and selected executable are unknown.

## Design

1. In `IncrementalEventParser`, derive `answer_loss` and its primary reason from the same decision.
   Replace the generic gap bit at its setters with a fixed reason; retain existing loss conditions and exceptions.
   Keep the highest-priority reason seen for the selected answer, regardless of chunking or repeated events.
   Use the parser that supplied the settled answer. Ignore stderr and display truncation for reply proof.
   Attach `reply_issue` only on incomplete replies. Leave non-cx providers' parsing and existing tool-only behavior intact.
2. Keep the enum and messages beside the shared reply proof in `peerhub/_reply_completeness.py`.
   Save the code in existing terminal JSON before materialization (`bridge_claims.py:39–41`, extension directory).
   Copy only valid enum values in `_read_delivery_result`. The fresh settled path also uses this reader (`ask.py:2207–2217`).
   If native session validation forces a previously complete proof false, record `session_unverified` at that downgrade
   (`peerhub/extensions/bridge_ledger.py:1198–1207`) and preserve any existing parser reason. Keep it outside the proof version, reply metadata and `error`.
   Render a fixed `reply_issue_message` from the validated code; never persist that message.
   Missing, malformed or unsupported codes produce `detail_unavailable`. Preserve stronger lifecycle and workspace refusals.
3. In `run_ask`, apply it only to `reply_incomplete` attributed to the requested prompt. Add `reply_issue` and
   `reply_issue_message` to full and final-only JSON, and emit the message on stderr in plain mode.
   Add `reply_issue=CODE reply_issue_message="MESSAGE"` to compact and summary stdout, with the existing value quoting.
   Receipt-only keeps the code and existing prompt evidence reference and report-only action within 1,000 bytes.
   It can omit the sentence. Keep stdout framing, omission, exit and existing response-file behavior.
4. Use the existing `_read_verified` read-only snapshot in `peerhub/cli/job_views.py`. On a verified miss for
   `show ask`, select the latest exact prompt/stream delivery by sequence before filtering its outcome.
   Gate on the prompt's current workspace generation and `MINE` from the same invocation caller lookup.
   Require a committed terminal result with explicit JSON boolean false proof, no error, and no unresolved
   lifecycle or workspace hold. Guard JSON extraction and select only the code and required scope fields.
   Never join a response for this branch. After the existing generation recheck, return exit 3 with
   `{"requested_record_id":"PROMPT_ID","status":"held","reason":"reply_incomplete","reply_issue":"CODE","reply_issue_message":"MESSAGE","response":null}`.
   Keep `result`, aliases, and verified `show ask` on their current path. Reply IDs remain unknown to `show ask`.
5. An ack or response append failure after the terminal commit leaves the diagnosis readable.
   Before that commit, a live or interrupted attempt with no terminal proof still returns the existing unknown result.
   A malformed result is unknown; an old valid false proof with no code returns `detail_unavailable`.
   A later active attempt masks an older failure. No retries, writes, backfill, provider calls or store scans at read time.
   Use the receipt's store and original caller identity. A different store, caller or generation must never disclose the row.

## Exact messages

For cx reasons below, prefix the sentence with `Expected a completed agent message on provider stdout (JSONL).`
Use the order in this list when several parser findings apply. Only the selected answer buffer can cause an eviction reason.

- `turn_unattributed` — `The captured events could not be assigned to one completed turn.`
- `capture_gap` — `A reply event exceeded the capture limit or reply text was evicted.`
- `unsupported_event` — `An unsupported event or item left a gap in the reply.`
- `invalid_record` — `The stream contained a malformed record or the parser did not finish.`
- `invalid_reply_item` — `A reply item had invalid or conflicting phase, identity or text.`
- `open_reply_item` — `A reply item started but did not complete.`
- `commentary_only` — `Only commentary or analysis was found; there was no completed reply text.`
- `session_unverified` — `The reply could not be verified against the recorded session.` No prefix.
- `detail_unavailable` — `No complete reply was verified. The specific cause is unavailable.` No prefix.

Explain meanings: `response_output_failed`: “PeerHub could not deliver the reply to the requested output.”
`reply_incomplete`: “PeerHub withheld the reply because its completeness could not be verified.”
Explain why: the first can be a missing, incomplete or unattributed reply, or a file-write error.
The second can be a missing or unfinished reply message or a gap in capture or proof.
For both, recover with `peerhub show ask PROMPT_ID --full --json` using the original store and caller.
Include the fixed reply issue code and message list in `explain reply_incomplete`.
For incomplete replies, keep the existing same-stream, new-request-ID report-only action. Avoid re-running prior work.
For a file-write error, use the same request ID and a writable output destination.

## Tests first, order and scope

1. Add to `test_tool_output_capture.py`: the fake plus both env controls and the final control above;
   run fresh and replay across plain/compact/summary/full/final/receipt. Reason assertions fail today (fake run for
   full/compact; other modes by reading `ask_cmd.py:664–678,1206–1218` and `ask_receipts.py:46–65,93–145`).
   Assert exit, no withheld body, existing destination untouched, no second launch and receipt byte cap.
   Stub quota refresh as well as the provider; `--probe-quota` alone does not disable automatic quota subprocesses.
2. Add parser cases to `test_output_cap.py`: open/conflicting item, malformed and unknown event, evicted answer,
   full vs incremental, duplicate completion and known oversized tool. Assert native downgrade is distinct from parser loss.
   New codes fail today by inspection;
   proof parity is a control. Then implement parser/runtime and CLI projection.
3. Extend `test_wait_job_views.py`: held with and without response/ack, old proof, malformed result,
   latest attempt, foreign reader and generation race. Held fails today (fake); isolation is a control
   by reading existing cases. Implement scoped view. Add text/JSON checks in `test_cli_recovery.py` (both fail today, ran CLI).
4. Update registry `peerhub/cli/recovery.py`, generated `docs/guidance-reference.md`, `docs/commands.md`,
   requirements and changelog. About 150 product lines plus focused tests and docs.
   In shared files touch only `run_ask`, `_print_ask_result`, `_print_final_result`, and `_receipt_bytes`.
   Coordinate these edits with the other lane. No schema change or edits to ag, diag or binary probes.

Rejected: scraping stderr, Codex session files, or the shared store as an alternate reply channel; promoting progress to
a reply; accepting any available body; resetting the daemon, clearing either variable or pinning an executable.
These either lose attribution, expose text, or change an input whose role is unproven.

## Remaining evidence and live decision

Risk: changing completeness accidentally while splitting the boolean, or exposing an earlier attempt's data.
Use proof parity and exact-scope tests. No live incident turn, real configuration or version comparison ran.
The writable fake bypassed host preflight/reaper and blocked auxiliary subprocesses in the successful checks.
An earlier fixture attempt allowed an automatic quota probe; network activity was not measured. Its model turn used the stub.
The named existing show test hit a Windows `platform.node()` subprocess guard; the scoped fake used a fixed caller fixture.

After the diagnostic patch, run one authorized live command from the failing environment, with its home and
executable intact and `PEERHUB_DB` pointed at a private scratch store outside the empty workspace:
`peerhub ask cx -w EMPTY_WORKSPACE --fresh --stream ISSUE1401_UNIQUE --request-id ONE --json "Reply with OK."`
`commentary_only` means stdout provided progress without final text. `open_reply_item` or `turn_unattributed`
means lifecycle/identity proof failed. `unsupported_event` or `invalid_reply_item` identifies a shape to fixture.
`invalid_record` or `capture_gap` identifies parsing or capture loss. `session_unverified` identifies a native
session proof failure after parsing. `detail_unavailable` leaves the cause open. A different error identifies a different failing stage. `OK` means it did not recur.
One run distinguishes those stages, not the independent influence of the environment inputs. Follow-up:
**#1401 provider input isolation** varies home, DB and executable one at a time only if the failure recurs.
