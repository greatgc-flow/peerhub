# #1401 · Explain and inspect a withheld reply

## Incident and remaining evidence

`chars=0` is the length delivered on failure. It does not establish that Codex returned no text.
#1410 (`b8e08000`) fixes a likely cause. A Codex error item before the first `turn.started` no longer counts as turn activity.
The earlier parser could treat that notice plus the real start as two turns and withhold a good reply.
The local #1410 regression passed. The incident's stdout has not been seen, so the cause is unconfirmed.

1. First read the known terminal ask in the original store and caller scope. Replay with the same peer, stream,
   request ID and execution options. Select `--json` for output. A matching terminal replay starts no provider.
   `CliRuntimeTarget._deliver_turn` already stores `empty_response` and `unknown_event_types`.
   `_read_delivery_result` returns them on replay. `peerhub monitor open PROMPT_ID --json` also lists unknown types.
   Interpret `empty_response` for a withheld reply using the stored terminal evidence rule in PR A.
2. After 0.47.21, the incident session will make one confirmation ask in the same environment. Keep the home,
   store, executable selection, workspace and ask options. This confirmation does not depend on PR A.
3. If that ask still fails, capture one authorized turn's raw stdout in the failing environment. Use the executable
   from `registry.resolve_binary` and the actual `CxSpec.argv` from the ask (`--json -` with the same prompt on stdin).
   Keep stdout separate from stderr. Keep the capture private. Feed its bytes to `parse_provider_events` offline.
   `on_provider_result` can save raw stdout from the actual ask before scratch cleanup if capture is untruncated.
   `tools/event_shape_probe.py --evidence DIR` saves sanitized ask and store evidence from its own scratch
   workspace and DB. It does not capture the raw event stream for this check. Make a sanitized fixture from the bytes.

Cx `reply_incomplete` here needs exit 0, a final `turn.completed` after the latest activity, a completed item,
and no fatal `error` or `turn.failed`. A parser exception, conflicting thread or turn IDs, or missing completion
fails earlier. A classified retry notice can be progress. Reasoning summaries, known tool-only output, and
error items alone can be empty with complete proof. A native session downgrade applies only to resumed asks.
The 256 KiB event cap or reply-buffer eviction is unlikely for a one-word answer. Check sizes in the capture.
`cx.standard` pins the model via `-m`. User config can still set the provider, instructions, hooks and features.
Plain `codex exec` uses a different launch. Stopping the older daemon did not clear the failure.

| Case | What can explain it | Deciding check |
| --- | --- | --- |
| No selected text | Commentary only, unknown phase, invalid item ID, open reply item | Inspect completed-message phases, IDs and item lifecycle in the captured turn. |
| Text withheld | Non-JSON stdout, unknown event or item, repeated turn or completion | Read stored unknown names first. Inspect raw line prefixes and count starts and completions. |
| Either | Damaged JSON or an open item alongside another completed item | Parse the raw bytes and inspect starts, updates and completions by ID. |

A wrapper line, BOM or terminal title before the first event can still trip the non-JSON check.
`registry.resolve_binary` can leave a `codex.cmd` wrapper in place if it cannot find the real binary.
That is a separate hypothesis. The review's fake runs found `empty_response=true` for commentary only,
neither field for a stray line plus final OK, and `unknown_event_types=["item:hook"]` for an unknown item plus OK.

## PR A · Explain the reason

Record a fixed reason where `IncrementalEventParser` detects a gap. Derive the primary reason from the same loss
decisions. Keep all proof conditions and exceptions. Use the parser that supplied the settled text.
Add `ProviderSpec.reply_proof_uses_item_lifecycle`, default false. `CxSpec` sets it true.
cc proves its reply from a terminal result record, so it does not opt in. A cc successful result can still have
`stop_reason=max_tokens`. Preserve that loss check and use `detail_unavailable` for its incomplete reply in A.
Only `IncrementalEventParser` reads the field to gate reason recording (`R-adapter-boundary`). Runtime and CLI
use the parser code and its stored projection. Stream-mode validation keeps its path.

| Setter in `event_parser.py` (all 18 plus derived checks) | Condition | Reason |
| --- | --- | --- |
| `_note_oversized` (213) | Unclassified oversized cx event | `capture_gap` |
| `feed` (260) | Nonempty feed after close | `invalid_record` |
| `_handle_line` (358) | Invalid UTF-8 and the replacement-decoded, stripped line starts with `{` | `invalid_record`. Keep the loss bit for all decode failures. Otherwise let 364 assign the code. |
| `_handle_line` (364) | Nonempty line does not start with `{` | `non_json_output` |
| `_handle_line` (374) | Damaged JSON, including duplicate keys outside the known-tool exception | `invalid_record` |
| `_handle_line` (378) | Decoded record is not an object | `invalid_record` (defensive, unreachable after the `{` check) |
| `_handle_event` (449) | cc terminal stop for length, context or refusal | Keep loss. No stored code. |
| `_handle_event` (503) | Unknown event type | `unsupported_event`. Keep any valid name. |
| `_handle_event` (508) | Item type missing or non-string | `invalid_reply_item` |
| `_handle_event` (513) | Unknown item type | `unsupported_event`. Keep `item:NAME`. |
| `_cx_reply_item` (579) | Unknown phase or invalid non-null ID | Phase gets `unsupported_event` and `phase:NAME`. Invalid ID gets `invalid_reply_item`. |
| `_cx_reply_item` (584) | Retired ID returns and cannot be checked | `invalid_reply_item` |
| `_cx_reply_item` (587) | Item tracking limit reached and retirement fails because no settled item exists or the retired set is full | `capture_gap` |
| `_cx_reply_item` (591) | Explicit phase conflicts with previous phase | `invalid_reply_item` |
| `_cx_reply_item` (600) | Completed ID reopens | `invalid_reply_item` |
| `_cx_reply_item` (603) | In-flight reply item without an ID | `invalid_reply_item` |
| `_cx_reply_item` (610) | Completed reply has non-string text | `invalid_reply_item` |
| `_cx_reply_item` (617) | Repeated completion for an item disagrees | `invalid_reply_item` |
| `answer_loss` | Lost turn attribution after parse succeeds | `turn_unattributed` |
| `answer_loss` | Eviction from selected reply buffer | `capture_gap` |
| `answer_loss` | Open reply item or progress with no selected text | `open_reply_item` or `commentary_only` |

Send `phase:NAME` through `_note_unknown_type` for unknown strings and `phase:non-string` for a non-string phase
classified as unknown. Keep the sorted, sanitized limits (eight names of up to 64 characters) and retain names
even if another reason wins.
Print the first match in the order below. Turn attribution wins over a stray line because a clean stream
with two turns would still fail. The order must give the same code for full and incremental parsing.
An unfinished parser is not a terminal reason. Parse errors take the runtime error path before proof is stored.

For parser codes, start with “Expected a complete reply on provider stdout.” Then use these sentences in order.

| Code | Sentence |
| --- | --- |
| `turn_unattributed` | The events could not be assigned to one completed turn. |
| `capture_gap` | A capture limit prevented PeerHub from verifying the whole reply. |
| `unsupported_event` | The stream used an unsupported event, item or phase. |
| `invalid_record` | The stream contained a damaged JSON event. |
| `non_json_output` | Provider stdout contained a line outside the JSON event stream. |
| `invalid_reply_item` | A reply item had missing, invalid or conflicting fields. |
| `open_reply_item` | A reply item started and did not complete. |
| `commentary_only` | The stream contained commentary or analysis without a final reply. |
| `detail_unavailable` | Use “No complete reply was verified. The specific cause is unavailable.” before the text finding. |

Use the same stored terminal payload for the third sentence on fresh reads and replay. When that payload has
`reply_complete=false`, use “No reply text was found.” for `empty_response=true`, or “Reply text was found and
withheld.” when the stored payload contains nonblank reply text and omits the flag. Otherwise use exactly
“Whether reply text was found is unavailable.” Read the evidence before record linking or omission changes it
(`ask.py:208-239`). A larger `--max-output-bytes` can help reply-buffer eviction. The per-event and item caps still apply.

- In `_deliver_turn`, put `reply_issue` in existing terminal JSON under the digest for incomplete parser proof.
  Keep proof version 4. Repeat callbacks with the same payload stay duplicates. Store only the code and existing
  evidence fields. `_read_delivery_result` uses the terminal field for fresh and replayed asks. Allowlist the code.
  Old false-proof rows with unknown names resolve to `unsupported_event` on read. Other missing or invalid
  codes resolve to `detail_unavailable`. That covers a resumed native-session downgrade. No backfill.
  Older PeerHub ignores the extra field through its fixed key list and can still read version 4 proof.
- In `ask_cmd.run_ask`, keep exit 1, `class=response_output_failed` and `cause=reply_incomplete` for the attributed failure.
  Full and final-only JSON carry `response_output_error`, `reply_issue` and nonempty `unknown_event_types`.
  Add those keys to `_print_final_result`'s allowlist. Default, compact and summary text put the message and
  any safe names on stderr, including in compact mode. `_print_ask_result` adds `reply_issue=CODE` to compact
  and summary stdout. Compact keeps `chars=0`. Omit `reply_issue` on success. For `reply_missing`, say the
  requested reply record is missing and append “Whether reply text was found is unavailable.”
- In `_receipt_bytes` and `_CORE_ROW_FIELDS`, keep the code with the prompt evidence reference and report-only
  action through the 1,000-byte fallback. The receipt carries `reply_issue`, `evidence_ref` and `next_action`,
  without the message or names. Point receipt readers to `peerhub monitor open PROMPT_ID` using `evidence_ref`.
  Put this pointer in the `reply_incomplete` explain entry; the receipt gets no new field for it.
- Add text and JSON guidance for `response_output_failed` (the requested output could not be delivered, including
  file writes) and `reply_incomplete` (the proof could not verify the reply). List the reasons and text findings
  in the latter. “Inspect with `peerhub result PROMPT_ID` or replay the original request with `--json` in the
  original scope. Neither returns the withheld text.” For `non_json_output`, fix the stdout wrapper before asking
  again. For `unsupported_event`, check the provider CLI version first. Keep report-only as a new turn on the
  retained stream, with its own request ID, to ask about prior work. A file-write failure with a verified reply
  can use the same request ID and a writable destination.
- Correct the replay promise in `peerhub explain unknown-event-types` (`R-unknown-event-types`) and the `a8`
  text in `explain monitor-states`. Update `peerhub/config_data/lessons.toml:27,102`, `docs/lessons.md:184,267`,
  `tests/golden/cli/explain/{monitor-states,unknown-event-types}.txt` and `docs/monitor.md:371`. In
  `docs/commands.md:118`, qualify historical replay as the legacy `unverified` case (`ask_cmd.py:1141-1150`)
  and state that `incomplete` stays withheld. Update `test_unknown_event_types.py:72` and clarify the inspection
  recipe in `R-alert-reply-spike`. Keep the exact replay safety phrases in `test_safety_wording.py:36` while
  stating that replay exposes only diagnostics for incomplete replies.

**A acceptance.** New and old incomplete asks give the same diagnosis on fresh read and replay where evidence
matches. A receipt preserves the code. Both explain entries resolve. Exit codes, valid replies, proof, body
omission and response-file behavior pass the controls. Batch rows, follow-up lines, MCP and monitor alert `a8`
logic are outside this change. `a8` currently reads only `$.reason` and is a later consumer.

## PR B · Read the held prompt

Keep the verified `show ask` query unchanged (`job_views.py:113-124`, `aliases=False`). Only when it returns no
row, use the same `_read_verified` snapshot for a prompt-only held lookup. Use an explicit `held_prompt` parameter
to enable the LEFT JOIN independently of result aliases. Select the latest exact prompt attempt before testing
held eligibility or caller ownership. Apply the `MINE` gate and both workspace generation checks. Project only
safe code and scope fields for a held row. Reuse the reason resolver in `result` text and JSON. Keep reads bounded.

**B acceptance.** `peerhub show ask PROMPT_ID --full --json` exits 3 with `status=held`, `reason=reply_incomplete`,
`reply_issue` and `response=null` for a committed TERMINAL result with explicit false proof. It works without
a response row or ack. Guard JSON and rule out errors and unresolved lifecycle or workspace holds. Never print
the held body. Verified replies still exit 0. Foreign or unknown callers, reply IDs, active attempts, malformed
or missing proof, and quota failures stay `unknown_id`. A true proof with missing append or ack also stays
`unknown_id` in `show ask`. `result` can still hold it. Document the polling change from exit 1 to 3 for eligible
prompts. Update `register_show_parser` help and its golden, `docs/commands.md`, `explain unknown_id` and changelog.

## Tests and merge order

| # | Input and test home | Expected | Today |
| --- | --- | --- | --- |
| A1 | Each reachable setter, combined findings, chunked/full, oversized known tool and #1410 notice (`test_output_cap.py` / `test_reply_audit.py`) | Table codes, names and priority. Same proof and text. cc stop still withholds. | New diagnostics fail. Proof parity controls. |
| A2 | Fake cx commentary, wrapper/BOM/damaged JSON plus OK, unknown item or phase, and valid OK (`test_tool_output_capture.py`). Include a localized wrapper line such as `b'Acc\xe8s refus\xe9\n'` ahead of a valid turn with final OK. | Fresh and same-ID replay across default, compact (`--quiet`), summary, full JSON, final-only and receipt. The non-UTF-8 wrapper case gives `non_json_output` even though final text was found. Correct text finding, no held body, no output-file overwrite, no second launch. Stub quota refresh. | Diagnostic assertions fail. Valid delivery and replay are controls. |
| A3 | Long stream and optional fields that force receipt fallback (`test_tool_output_capture.py` or receipt tests) | At most 1,000 bytes with code, prompt reference and report-only action. | Code assertion fails. |
| A4 | 0.47.x terminal rows with and without names (`test_unknown_event_types.py`). Include true stored proof that becomes incomplete because the reply row is absent or mismatched. | Derived code or fallback, without writes. The true-proof control uses the exact unavailable sentence. | Code and text assertions fail. |
| A5 | New terminal rows through the old fixed key list and proof reader | Extra field ignored. Version 4 verifies or holds just as before. | Mixed-version control. |
| A6 | Both new explain entries in text and JSON (`test_cli_recovery.py`), corrected lesson goldens and wording ratchet | Exit 0 and accurate inspection and next-step guidance. No promise to recover withheld text. | New entries and revised wording assertions fail. |
| B1 | `test_show_requires_reply_proof` in `test_wait_job_views.py`, with and without reply or ack | Reverse exit 1 to 3, null body, same code in `show ask` and `result`. | Fails. |
| B2 | Same file. True/no ack, malformed or missing proof, nonterminal quota, foreign/unknown caller, newer foreign attempt hiding older owned held attempt, generation race, verified and reply-ID cases. Seed an older verified attempt and a newer unfinished attempt for the same prompt. | No exposure on scope or proof failure. Verified success stays 0, including the older verified attempt. | Isolation and proof controls. |
| B3 | Show help golden and guide | Help and guide describe held exit 3. | Fails. |

Land the ag gate (agprobe 4.5) first, then A, agquota, and B. Rebase the affected `ProviderSpec` fields in
`common.py`, `ask.py` `_read_delivery_result` and the fresh/replay `ask` paths, `ask_cmd.py` `run_ask` / `_print_ask_result`,
and `ask_receipts.py` `_receipt_bytes` / `_CORE_ROW_FIELDS`. Leave the gate's `read_only_check` plumbing alone.
A and agquota both touch `IncrementalEventParser` and `_deliver_turn`. The quota lane also touches ask handling
and the receipt fallback. Its `quota_workspace` minimal row comes from a failed turn, so it needs no `reply_issue`.
Its cases lack TERMINAL false proof and keep `show ask` at `unknown_id`. B includes that control.

Estimated product lines for A (~145) include `event_parser.py` 42, `common.py` / `cx.py` 2, `cli_runtime.py` 5,
`_reply_completeness.py` 22, `ask.py` 10, `ask_cmd.py` 27, `ask_receipts.py` 5 and `recovery.py` 32.
Allow another ~30 changed lines for A's lesson, guide, golden and lesson-test corrections. B (~45) includes
`job_views.py` 41 and `recovery.py` 4. Both PRs update requirements, generated guidance as needed and history.
Keep proof strict. Do not scrape stderr, session files or the shared store for alternate reply text.
