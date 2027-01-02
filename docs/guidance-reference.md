# PeerHub Guidance & Session Reference

Reference documentation for PeerHub CLI outcome status codes, recovery guidance, and session lifecycle states.

## Execution Result Statuses

The table below maps actual result statuses (`result["status"]` returned by `peerhub ask`) to CLI exit codes, associated guidance codes, and safe recovery actions derived from `RESULT_STATUS_REGISTRY`.

| Status | Exit Code | Guidance Code | Meaning | Safe Action |
|---|---|---|---|---|
| `abandoned` | 1 | `abandoned` | An operator closed a STARTED ask with a recorded cause. | Review the closure and workspace evidence before continuing. |
| `ag_sandbox_bypass` | 1 | `ag_sandbox_bypass` | A read-only ag ask ran a command outside agy's sandbox (BypassSandbox); the reply is withheld. | Inspect what the commands in ag_sandbox_bypass could have touched outside the workspace, use workspace_changes for the workspace, then rerun in a new stream. |
| `ag_subagent_unverified` | 1 | `ag_subagent_unverified` | A read-only ag ask under --sandbox is in a conversation that ran a subagent (in this ask or an earlier one) whose commands PeerHub cannot check for a sandbox bypass; the reply is withheld. | Use workspace_changes for the workspace, treat effects outside it as unknown, then rerun in a new stream with a prompt that does not delegate. |
| `blocked_uncertain` | 1 | `ask_blocked_uncertain` | New request on this stream is blocked because an earlier record on the stream ended in an uncertain state. | Run `peerhub diag health --stream STREAM_ID` for the scoped preview of a stranded STARTED ask. |
| `cancelled` | 1 | `abandoned (operator closure)` | The queued prompt was cancelled before invocation. | Review the queue decision recorded against the abandoned ask. |
| `delivered` | 0 | (none) | Request executed successfully and terminal response was committed to the stream. | None required. Continue subsequent turns on the same stream to reuse the active session. |
| `denied_empty` | 1 | `ask_denied_empty` | Turn ended (certainty TERMINAL) with an empty response after the provider denied tool action(s); not a usable answer and task effects are unverified. | Treat the reply as unusable. For ag, check denied_actions and ag_command_denial for the tool and any available command details (causes: `peerhub explain ag-recipe`). Do not resume the stream: start a new stream with the needed content inlined via --query-file, and verify the workspace. |
| `denied_partial` | 1 | `ask_denied_empty` | The ag ask ended with a tool denial and no reply. | Check denied_actions, ag_command_denial and workspace_changes before retrying in a new stream. |
| `failed_not_started` | 1 | `ask_read_only_refused / ask_prompt_too_large / ask_launch_failed / ask_delivery_failed` | Provider execution failed before starting (prompt limit, missing executable, OS spawn rejection or pre-spawn policy check). | For ask_read_only_refused, review a copy of the needed files outside any Git repository. For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id. For launch and delivery failures, inspect peer adapter availability and PATH configuration via `peerhub diag health`. A later ask on the stream closes a prompt that never started; follow what that error says: a queued follow-up batch or a detached run's prompt is not sent again as a new ask. |
| `incomplete` | 1 | `incomplete` | An API peer (ca, oa, ga) reply ended for a reason other than the token limit (for example a refusal), a provider usage limit ended an ag turn after tool steps (refusal_reason names the limit), or Codex repeatedly failed to start sandboxed commands during a verified read-only ask; the ask is not delivered, and any text is in partial_response. | Read the reason in the error message; for cx_sandbox_start_failed follow its advice, the stream stays usable; otherwise rephrase, or use another profile or peer, on a new stream. Do not count the partial text as a reply. |
| `not_executed` | 1 | `ask_refusal` | Provider explicitly refused execution before performing tool calls (e.g. quota exhausted, auth failure, invalid model). | Inspect quota pools and reset times via `peerhub diag quota` or verify profile configuration via `peerhub profile list`. |
| `pending_earlier_record` | 1 | `context-dependent` | Cycle processed an earlier record on the stream rather than this prompt. Meaning and guidance depend on processed_status (earlier may have delivered, refused, failed, or ended uncertain). | Inspect processed_status: if earlier delivered, retry this queued prompt with the same request-id, prompt, binding and selector; check quota/health if refused/failed; if uncertain, follow the exits the error names or abandon the stream. A queued prompt is kept only until another ask arrives on the stream. |
| `recovered_terminal` | 0 | (none) | Prior idempotent execution or replayed terminal response recovered. | None required. Prior committed result recovered. |
| `session_unavailable` | 2 | `ask_selector_error` | Session selector or handle validation failed before invocation could begin. | List valid sessions via `peerhub session list` or pass `--fresh` to allocate a fresh session, with a new request-id: a later ask on the stream closes this unstarted prompt. Only the unchanged request can reuse the request-id, before another ask arrives. |
| `truncated` | 1 | `truncated` | An API peer (ca, oa, ga) reply was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered, and the partial text is in partial_response. | Ask again on a new stream with a narrower question or a request for a shorter answer; a ca, oa or ga stream takes one ask only. |
| `uncertain` | 1 | `ask_uncertain` | Request started execution but ended without terminal certainty (timeout or abort). | Inspect stream health via `peerhub diag health --stream STREAM_ID`. Do not retry or pass `--fresh` on this stream; abandon stream. |
| `workspace_changed` | 1 | `ask_reply_withheld` | The workspace changed during a read-only ask and PeerHub withheld the reply. | Check the changed paths and keep logs and reply files outside the workspace and added roots. |
| `workspace_check_unavailable` | 1 | `ask_reply_withheld` | PeerHub could not verify the workspace after a read-only ask and withheld the reply. | Review the workspace check and keep logs and reply files outside the workspace and added roots. |

### `pending_earlier_record` Case Matrix

When `peerhub ask` processes an earlier record instead of the requested prompt, it returns `pending_earlier_record` with exit 1. This does not by itself mean earlier work remains unfinished or uncertain: `processed_status` reports what happened to that earlier record during this cycle. The requested prompt remains queued only until another ask arrives on the stream, which closes it if it never started. Behind an uncertain earlier record a new request's prompt is normally not stored (`prompt_stored: false`). Guidance and safe recovery depend on that earlier outcome:

| Earlier `processed_status` | Guidance Code | Meaning | Safe Action |
|---|---|---|---|
| `delivered / recovered_terminal` | (none) | Earlier record delivered successfully; prompt was queued behind it and remains unexecuted in this cycle. | Retry peerhub ask on the same stream with the same request-id, prompt, binding and selector before sending another ask there (that ask would close this unstarted prompt); compatible retained sessions can be reused. |
| `truncated / incomplete` | (none) | Earlier record was settled without a complete reply; this prompt did not run. | The earlier turn is settled without a complete reply. Send the same request ID again before any other ask on this stream. |
| `paused / cancelled / would_run_earlier` | `(none) / ask_blocked_uncertain` | The stream is paused, the earlier record was cancelled, or (dry run only) the ask would settle or run a record without an ask key first. | Follow the error message; resume a paused stream, then send the same request ID again before any other ask on this stream. A pause behind a turn that may have run keeps ask_blocked_uncertain; inspect the workspace before resuming. |
| `not_executed` | `ask_refusal` | Earlier record was refused by the provider (quota, auth, invalid model). | Inspect quota via peerhub diag quota or verify profile configuration. |
| `failed_not_started` | `ask_read_only_refused / ask_prompt_too_large / ask_launch_failed / ask_delivery_failed` | Earlier record failed before execution started (prompt limit, missing executable or pre-spawn policy check). | For ask_read_only_refused, review a copy of the needed files outside any Git repository. For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id. For launch and delivery failures, inspect provider binary and PATH configuration via peerhub diag health. |
| `workspace_changed / workspace_check_unavailable` | `ask_reply_withheld` | The provider ran for the earlier record. PeerHub withheld its reply after the workspace check. | Check the changed paths and keep logs and reply files outside the workspace and added roots before asking again. |
| `uncertain / blocked_uncertain` | `ask_blocked_uncertain` | Earlier record ended in an uncertain state, blocking further progress on this stream; a new request's prompt is normally not stored (prompt_stored: false). Behind a retry of an uncertain ask that failed or has not started, the error says the prompt is queued. | Follow the exits the error names (a retry of that request ID, or a new stream; a control.cancel does not release it); otherwise inspect the earlier ask via peerhub diag health --stream STREAM_ID and review its recovery action. |

## Guidance Registry & Outcome Codes

The table below is generated from the PeerHub guidance registry (`peerhub/cli/recovery.py`). A guidance code can cover several CLI exit codes; use the context lists below to interpret the actual process exit. Context-dependent explain JSON contains `exits` without a scalar `exit_code`.

| Outcome Code | Exit Code | Meaning | Safe Recovery Action | Avoid |
|---|---|---|---|---|
| `abandoned` | 1 | An operator closed the stranded ask and recorded the queue decision. | `peerhub monitor abandon --stream STREAM_ID --ask RECORD_ID` (Read the workspace evidence, queued prompts and any recorded closure) | Do not apply before inspecting the evidence. Do not use closure as permission to retry the abandoned delivery. |
| `account_invalid` | 1 | Account binding or launch validation failed before provider execution. | `peerhub account show --peer PEER_ID --show-root` (Inspect the binding and correct the reported validation problem) | Do not overwrite or reuse a binding for another login; bind a new peer and root. |
| `ag_sandbox_bypass` | 1 | agy ran a granted command outside its sandbox (BypassSandbox) during a read-only ask; the reply is withheld. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID` (Rerun the question on a new stream after checking what the named commands could have touched outside the workspace) | Do not treat the withheld reply as a sandboxed answer, and do not resume this stream. |
| `ag_subagent_unverified` | 1 | agy ran a subagent in a read-only ask's conversation under --sandbox (in this ask or an earlier one); PeerHub cannot check its commands for a sandbox bypass, so the reply is withheld. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID` (Rerun the question on a new stream with a prompt that asks agy to work without subagents) | Do not treat the withheld reply as a sandboxed answer, and do not resume this stream. |
| `ancestry_unbounded` | 0 | A queued follow-up holds: more than 64 turns separate its anchor from the newest turn. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `ask_blocked_uncertain` | 1 | New request on this stream is blocked because an earlier record on the stream ended in an uncertain state. | `peerhub diag health --stream STREAM_ID` (Inspect the blocked stream and review uncommitted evidence) | Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. For the stranded STARTED ask, review the closure preview before deciding how to continue. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds for new work (long reviews: 1800 or more). |
| `ask_cas_conflict` | 3 | A compare-and-swap revision check failed. | `peerhub diag health --stream STREAM_ID` (Inspect current stream state before retrying the original request) | Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first. |
| `ask_claim_held` | 1 | A concurrent ask operation or active lease currently holds the delivery claim for this peer and stream. | `peerhub diag health --stream STREAM_ID` (Inspect store connectivity and stream activity (note: diag health checks store and stream records, not active in-memory leases or claims)) | Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs. |
| `ask_delivery_failed` | 1 or 4 (context-dependent) | Adapter invocation failed before execution started or failed critically during delivery. | `peerhub diag health` (Inspect peer adapter status and diagnostic health) | Do not loop blind retries or pass --fresh without verifying adapter flags and availability. After a proven pre-spawn failure, retry the unchanged request with the same request-id before another ask arrives on the stream; any later ask closes a prompt that never started, so a corrected prompt or binding takes a new request-id. Uncertain execution still requires stopping that stream. |
| `ask_denied_empty` | 1 | The turn ended with an empty response after the provider denied tool action(s); this is not a usable answer. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID` (Start a new stream and inline the needed content via --query-file (say "no tools"); do not resume this stream) | Do not resume this stream (a resumed turn may fabricate paths), and do not treat the empty response as a completed answer or assume the denied action ran. |
| `ask_downstream_unavailable` | 2 | The requested downstream stream is unavailable for this ask. | `peerhub diag health --stream STREAM_ID` (Inspect the predecessor and its suggested downstream stream) | Do not schedule a downstream continuation while the predecessor is active or unverified. |
| `ask_idempotency_conflict` | 2 | An idempotency key was reused with conflicting request data. | `peerhub record read --stream STREAM_ID` (Inspect the original request and reuse its prompt, binding, and session selector for a retry) | Do not change request IDs to bypass a conflict or retry uncertain execution blindly. |
| `ask_launch_failed` | 1 | Provider CLI executable could not be found or failed to spawn before execution started. | `peerhub diag health` (Inspect peer adapter availability and PATH configuration) | Do not loop retries or pass --fresh until the provider CLI executable is installed and reachable on PATH. |
| `ask_not_found` | 1 | The ask ID does not exist in the selected store. | `peerhub monitor --snapshot` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `ask_prompt_too_large` | 1 | The prompt exceeds the provider inline byte limit; no provider process started. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --request-id NEW_REQUEST_ID` (split the prompt into parts under the limit (one ask each); for an ag argv limit (old agy or PEERHUB_AG_TRANSPORT=argv), send it to a stdin peer permitted by this workspace instead (1,000,000-byte maximum) on a separate stream, since a stream belongs to one peer; if the prompt itself is under the limit, catch-up history pushed it over, so start a new --stream; a changed prompt needs a new request-id) | Do not retry an unchanged over-limit prompt or reuse its request-id for a changed prompt. |
| `ask_read_only_refused` | 1 | The read-only ask was refused before the provider ran. | `peerhub ask PEER -w COPY --query-file BRIEF.md` (Review a copy of the needed files in a folder outside any Git repository) | Do not include unrelated files in the review copy. |
| `ask_refusal` | 1 | The provider explicitly refused execution before performing any tool calls (task outcome NOT_EXECUTED). | `peerhub diag quota` (Inspect provider quota pools and reset times) | Do not blindly retry the prompt with a new request ID without resolving the quota, auth, or model configuration issue. |
| `ask_reply_withheld` | 1 | PeerHub withheld the reply because the read-only workspace changed or could not be verified. | `peerhub ask PEER -w COPY --query-file BRIEF.md` (Check the changed paths; keep logs and reply files outside -w and every --add-dir, then ask again) | Do not let other processes write to the workspace during the read-only ask. |
| `ask_schema_version_error` | 6 | The selected store uses an unsupported schema version. | `peerhub --version` (Check the installed version and use a PeerHub version compatible with this store) | Do not edit schema version metadata or downgrade the store to bypass this check. |
| `ask_selector_error` | 1 or 2 (context-dependent) | Session selector or handle validation failed before invocation could begin. | `peerhub session list` (List available valid sessions and check session handles) | Do not invent session handles, do not combine --fresh with --session, and do not retry without correcting the session selector. |
| `ask_stream_peer_mismatch` | 2 | The target stream is already bound to a different ask target peer. | `peerhub stream list` (Inspect existing streams and select or create a stream for this peer) | Do not mix multiple target peers on the same ask stream or force --fresh to override stream peer binding. |
| `ask_uncertain` | 1 | Request started execution on the peer adapter but ended without terminal certainty (e.g. timeout or abort). | `peerhub diag health --stream STREAM_ID` (Inspect stream health and check for uncommitted or partial activity) | Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. Continuing work on this stream is blocked to prevent split-brain execution; start a new stream for subsequent work. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds (long reviews: 1800 or more). |
| `ask_unexpected_failure` | 1 | An unclassified or unexpected error occurred during ask dispatch. | `peerhub diag health` (Inspect diagnostic evidence and stream state) | Do not retry destructive actions or invent unverified recovery commands. |
| `binding_changed` | 0 | A queued follow-up holds: a turn since its anchor ran under another peer binding. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `cas_conflict` | 3 | The offset revision changed before the update. | `peerhub offset get --peer PEER --stream STREAM` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `cx_sandbox_start_failed` | 1 | Codex repeatedly failed to start sandboxed commands near the end of a Windows ask. | `peerhub diag health --stream STREAM_ID` (Inspect the affected stream and check for a hold. Follow the cause-specific advice in the ask error.) | Do not treat the partial reply as a delivered answer, retry during a Win32 1909 lockout, or resubmit writable work before checking the workspace. |
| `delivered_outside_reservation` | 0 | Another ask delivered a batch prompt outside the batch's own invocation. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically. |
| `delivery_failed` | 1 | The command failed before returning a usable result. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `diag_unavailable` | 4 or 5 (context-dependent) | Diagnostic evidence is unavailable or incomplete. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `dispatch_excluded` | 2 | Owner policy excluded the resolved adapter kind before dispatch. | `peerhub diag --plan` (Choose an eligible peer) | Do not switch profiles of the same peer to try to bypass its dispatch exclusion. |
| `download_refused` | 1 or 2 (context-dependent) | peerhub download refused before it contacted a server, or a file in its result failed. Refusals: unsupported_platform (saving works on Windows only), roots (download-roots.toml in the PeerHub config folder is missing, unsafe or invalid. The owner writes version = 1 and roots = ['D:\Refs'] in it. When other accounts can change it or a folder above it, the message lists up to three paths and three accounts per path, with separate counts for any omitted accounts and paths. Remove that right, or set PEERHUB_CONFIG_HOME to a folder that no other account can change), folder (DIR exists, is not a plain local path, is not below a listed root, or is in a Git checkout, the store or the config folder), request (the reply has no list in the right form), host (the list needs a host that --host does not name). Reasons of a file: address (no public address), connect, tls, status (the HTTP status is not 200), redirect (to a host that --host does not name, or more than 5), too_large (100 MiB per file, 500 MiB together, counting body bytes after transfer decoding), timeout (5 minutes per file, 15 together, 30 s without data), incomplete, encoding, html (an HTML signature in the first 1 KiB of a file whose name does not end in .html), write. | `peerhub download ID` (Read the full URLs, including any signed queries) | Do not name a host only because the list has it, and do not run a saved file. |
| `exclusive_root_refused` | 1 or 2 (context-dependent) | An ask with --exclusive-writable-root DIR could not promise that the peer writes only in DIR. Reasons: unsupported_peer (only Windows cx), not_writable, workspace_differs, add_dir, keep_rules (PEERHUB_CX_KEEP_RULES=1), checks_unavailable (--expect-paths, --host-check), path (not a folder on a local drive with access control lists, a drive root, holds the temp folder, or has a link), git (DIR is a checkout or inside one), protected_path (the store, config, peer home, PeerHub or peer program), local_settings (DIR/.peerhub or DIR/.codex), system_config (ProgramData/OpenAI/Codex), hard_link, scan, and at delivery proof_failed. A clone made with git clone --local can share object files through hard links. For a clone inside DIR, use git clone --shared SOURCE DIR/REPO. The clone reads objects from SOURCE, which must stay readable and keep the objects the clone uses. | `peerhub ask cx --writable --exclusive-writable-root DIR --dry-run --stream NEW_STREAM_ID --query-file BRIEF.md` (Fix what the message names, then run every static check without starting anything) | Do not drop the option to get past a refusal when the caller relies on the single writable folder. |
| `followup_unavailable` | 5 | The follow-up command could not load the queue extension. | `peerhub --version` (Identify the active installation and use one with the follow-up queue extension.) | Do not change the run worker switch to try to fix a missing queue extension. |
| `frontier_unrelated` | 0 | The queue's dispatch frontier is not an ancestor of the newest turn, so the stream holds. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `generation_changed` | 0 | A queued follow-up holds: a turn since its anchor ran in another workspace generation. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `host_check` | 0 or 2 (context-dependent) | A host check (`peerhub ask cx --writable --host-check ID`, Windows) was refused before the ask, or after the cx turn it was skipped, refused, failed or uncertain (ask JSON host_check). Refusals: unsupported_platform, not_cx, not_writable, expect_paths_required, single_ask_only, allowlist_missing, allowlist_invalid, allowlist_unsafe, not_approved, allowlist_changed, unknown_check, repo_mismatch, program_unsafe, program_in_writable_root, git_dir_writable, add_dir_contains_workspace, slot_invalid, base_unverified, host_check_running, lock_unavailable. Skips: peer_not_delivered, peer_tree_not_exited, host_check_busy, cx_ask_live, lock_unavailable, tree_unverified, tree_link, exec_config_changed, tree_changed_outside_expected, untracked_outside_expected, scratch_unsafe, spawn_failed, deadline, replay. | `peerhub host-check verify ID -w WORKSPACE --host-check-arg NAME=VALUE` (Run every static check of the entry for the workspace without running it) | Do not copy slot values from a peer reply, widen --expect-paths to pass the tree gate, or move an interpreter into the workspace. A skipped or uncertain check is not a pass. |
| `idempotency_conflict` | 2 | The request conflicts with an existing idempotency key. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `incomplete` | 1 | The reply of an API peer (ca, oa, ga) ended for a reason other than the token limit, or a provider usage limit ended an ag turn after tool steps; the ask is not delivered. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE` (Read the reason, then rephrase or use another profile or peer on a new stream) | Do not count the partial text as a reply (for example as a vote), and do not ask again on the same stream. |
| `invalid_arguments` | 2 | The command arguments were rejected. | `peerhub guide` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `invalid_manifest` | 1 | Batch validation failed before any worker was launched. | `peerhub batch run tasks.json --batch-id BATCH_ID --max-parallel 1 --dry-run` (Correct the reported validation error and validate the manifest) | Do not change the batch identifier to bypass an uncertain earlier execution. |
| `invalid_session_cursor` | 2 | Monitor could not read the requested session page in the selected scope. | `peerhub monitor --snapshot --json` (Get a fresh snapshot without a page cursor and use a cursor from that snapshot if available.) | Do not reuse a cursor after the store, the session scope or the PeerHub version changes. |
| `invalid_web_grant` | 2 | The requested web grant was refused before launch. | `peerhub explain invalid_web_grant` (Omit --web for edits or API asks. For research, use --web without --writable on cx, cc or ag.) | Do not combine --web and --writable in the same ask. |
| `legacy_import_claimed` | 0 | An imported legacy follow-up holds: the old store had already claimed it. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically. |
| `legacy_import_unknown_state` | 0 | An imported legacy follow-up holds: the old store recorded an unknown state. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically. |
| `legacy_import_unproven` | 0 | An imported legacy follow-up holds: the old store recorded no caller, binding or anchor proof. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit imported rows; owner reconciliation keeps the original auditable. |
| `monitor_efficiency_unavailable` | 1 | The actor reference could not be resolved in the current monitor sample. | `peerhub monitor --snapshot --expand` (Copy the actor reference from the expanded snapshot for monitor inspect-efficiency) | Do not reuse a reference from a different store or an older snapshot. |
| `peer_changes` | 0 | Queued follow-ups for this peer wait behind an earlier entry queued for another peer. | `peerhub run work` (Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory) | Do not cancel the other peer's entry to jump the queue; run the drain again. |
| `peer_not_found` | 1 | The selected peer does not exist in this store, or ask was given a peer with no adapter (register it with --adapter). | `peerhub peer list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `predecessor_uncertain` | 0 | A queued follow-up holds because a turn on the stream ended uncertain or unclean. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `predecessor_unproven` | 0 | A queued follow-up holds: no recorded turn lineage links its anchor to the newest turn. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `predecessor_unrelated` | 0 | A queued follow-up holds: its anchor is not an ancestor of the newest turn. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `probe_unavailable` | 5 | PeerHub could not load its launch probe extension. No provider CLI was started. | `peerhub probe --live --only ag.read_only_tools` (Retry the read-only ag check. For a different check, use its name from peerhub probe --help.) | Do not treat a prior saved result as evidence that the requested check would pass now. |
| `profile_check_failed` | 1 | A model, effort, fallback or installed CLI version disagrees with the profile configuration. | `peerhub profile check --json` (Read the failing profile and evidence) | Do not change the observed version or card evidence without a fresh check. |
| `profile_config_error` | 1 | The model profile configuration contains invalid TOML. Correct the models.toml syntax and retry. | `peerhub profile list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `prompt_appended_unreserved` | 0 | A claimed follow-up batch holds: its prompt was stored but no invocation was reserved. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically. |
| `prompt_too_large` | 0 | A queued follow-up holds because its prompt exceeds the 65,536-byte batch limit. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not raise the follow-up batch limit locally. |
| `queued_worker_unavailable` | 0 | The follow-up is durably queued and has not been delivered. | `peerhub run work` (Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory) | Do not resend the prompt with ask while the entry is open; cancel it first. |
| `quota_blocked` | 2 | The provider refused this profile's quota pool and its reset has not passed, so the ask was refused before any provider call. | `peerhub diag --plan` (Pick a profile on a pool that is not blocked, or read when this one resets) | Do not retry the same profile before the reset; it spends nothing but delays the work. |
| `quota_exhausted` | 1 | The provider reported that the ask's quota or credits were exhausted. | `peerhub diag quota` (Check recorded quota and resets. For API peers, check credits and spending limits in the provider account.) | Do not resubmit against the same limit while quota or credits are exhausted. |
| `read_dir_refused` | 1 or 2 (context-dependent) | An ask with --read-dir DIR was refused before a peer started. Reasons: unsupported_peer (only cc, on Windows), not_writable (a read-only ask uses --add-dir), path (not an existing, readable folder in the plain form below), overlap (DIR contains or lies in the workspace, an --add-dir folder, or a temp, store or settings folder), version (a Claude Code version below 2.1.357, including prereleases of 2.1.357, or an unknown version; found at delivery only). | `peerhub ask cc --writable --read-dir DIR --dry-run --query-file BRIEF.md` (Fix what the message names, then check the options without starting anything; the Claude Code version is checked at delivery) | Do not switch to --add-dir under --writable to get past a refusal: it also opens DIR to edits. |
| `read_only_workspace_contains_store` | 2 | A read-only ask was refused because its workspace contains the active PeerHub store. | `peerhub --db OUTSIDE_STORE ask PEER_ID -w WORKSPACE --query-file BRIEF.md` (Select a store outside the workspace with global --db / PEERHUB_DB) | Do not run a read-only ask with the active store inside its workspace. |
| `reply_incomplete` | 1 | PeerHub could not verify the completeness of the reply and withheld it. | `peerhub result PROMPT_ID` (Inspect with peerhub result PROMPT_ID or replay the original request with --json in the original scope. Neither returns the withheld text.) | Do not use replay to try to retrieve the withheld reply. |
| `request_rejected` | 2 | An ask to an API peer (ca, oa, ga) was refused before anything was stored or sent. | `peerhub explain PROFILE` (Correct the command named in the message: a ca/oa/ga profile or a valid --model, no --effort, no --writable, a new stream for a new ask) | Do not retry the same command unchanged; nothing was sent, so no provider work needs recovery. |
| `response_output_failed` | 1 | PeerHub could not deliver the requested output. | `peerhub explain reply_incomplete` (Check the cause before sending another ask. For cause=reply_incomplete, read the reply proof diagnostics.) | Do not send another ask before identifying why output failed. |
| `review_sha_unverified` | 2 | A scoring review lacks a Reviewed-SHA line that matches the expected head. | `peerhub review summary --expect-sha SHA PATH` (Verify a saved review against the current PR head) | Do not reuse a prior review after the PR head changes. |
| `run_ack_rejected` | 2 | The run inbox acknowledgement was rejected. | `peerhub run inbox --json` (Read the inbox and use a cursor from a settled row you have processed.) | Do not acknowledge a cursor that does not come from a settled inbox row. |
| `run_await_rejected` | 2 | The run completion wait was rejected. | `peerhub run inbox --json` (Read the current inbox. Use a timeout from 0 to 30 seconds and a cursor from this scope, or omit --after.) | Do not reuse cursors from another caller or store generation. |
| `run_caller_unidentified` | 2 | PeerHub could not identify the caller for a detached run command. | `peerhub explain caller-ownership` (Use a detectable session or owner identity and keep it consistent across run commands.) | Do not rely on a caller label alone to authorize access to runs or the inbox. |
| `run_disabled` | 2 | Detached run commands are disabled in this process. | `peerhub run inbox --json` (Check the inbox after enabling the run worker.) | Do not enable detached runs before the operator approves them. |
| `run_generation_missing` | 2 | PeerHub could not read a nonempty workspace generation for the selected store. | `peerhub --db PATH diag health` (Verify the selected store and ask its operator to check the generation file if the path is correct.) | Do not alter the store's generation metadata or invent a replacement value. |
| `run_inbox_rejected` | 2 | The run inbox command failed validation while reading or acknowledging rows. | `peerhub run inbox --json` (Read the inbox without automatic acknowledgement and check the original error message. Confirm that acknowledgement succeeded before marking rows as acknowledged.) | Do not treat rows as acknowledged before acknowledgement succeeds. |
| `run_submit_rejected` | 2 | The run submission was rejected before a run ID was returned. | `peerhub run submit STREAM --request-key KEY --ask-json ASK_JSON` (Correct the JSON before submitting. For a committed submission, use its original stream, snapshot and key.) | Do not reuse an existing request key for a different submission. |
| `run_unavailable` | 5 | The detached run command could not load its required extensions. | `peerhub --version` (Identify the active installation and use one with the caller and run worker extensions.) | Do not change the run worker switch to try to fix a missing extension. |
| `schema_version_error` | 6 | The selected store uses an unsupported schema version. | `peerhub guide` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `scope_changed` | 1 | The workspace generation changed during a result read. | `peerhub --db PATH diag health` (Verify the intended store and repeat the read once its workspace generation is stable.) | Do not repeat a write to recover from a scope change during a read. |
| `session_not_found` | 1 | The selected retained session does not exist. | `peerhub session list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `started_unreconciled` | 0 | A claimed follow-up batch holds: its invocation was reserved but no verified reply exists. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically. |
| `storage_busy` | 4 | A locked or changing store stopped the command: any command without its own per-row or in-report status, except store retarget (store_retarget_failed). Retry after the lock clears; inspect the stream before replaying provider work. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `storage_corrupt` | 4 | The selected store could not complete a storage operation. | `peerhub diag integrity` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `store_missing` | 5 | The selected database does not exist. | `peerhub explain store-missing` (Pass --db PATH, set PEERHUB_DB, or run from the main checkout; see the store-missing lesson for the recipe) | Do not create a substitute store when you intend to use existing data. |
| `store_unsettled` | 4 | Store sidecar files did not settle: a program may be using the store, or a crash left them. | `peerhub update --plan` (List the PeerHub processes, also when the store read fails) | Do not delete -wal or -journal files; they can hold committed data. |
| `stream_claimed` | 0 | Queued follow-ups wait because a running ask holds the stream claim. | `peerhub diag health --stream STREAM` (Check whether the stream's newest turn already carries the batch prompt or reply) | Do not bypass the claim or queue duplicates; run the drain after the turn ends. |
| `stream_generation_changed` | 0 | Queued follow-ups hold because their stream was deleted and created again. | `peerhub followup show QUEUE_ID --full` (Read the entry's anchor, revision, hold reason and prompt) | Do not edit queue tables or the stream to force delivery. This hold started no provider work. |
| `stream_heavy` | 2 | The ask would resume a session at or above its resumed-turn budget, so it was refused before any provider call. | `peerhub diag health --stream STREAM` (Read the session's verdict, resumed turns and drift) | Do not pass --allow-heavy by habit; it is for a short final follow-up on the same diff, and it is recorded. |
| `stream_not_found` | 1 | The selected stream does not exist in this store. | `peerhub stream list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `truncated` | 1 | The reply of an API peer (ca, oa, ga) was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE` (Ask again on a new stream with a narrower question or a request for a shorter answer, the text inlined) | Do not treat the cut text as a complete reply, and do not ask again on the same stream (it is refused: one ask per stream). |
| `unknown_id` | 1 | The selected scope returned no ask evidence for this ID. | `peerhub result ID` (Check the ID against the original receipt and verify the selected store. Use the prompt ID for show ask.) | Do not guess IDs or treat a lookup miss as proof that the ask never ran. |

### Detailed Recovery Advice by Outcome Code

#### `abandoned`

- **Exit Code**: 1
- **Meaning**: An operator closed the stranded ask and recorded the queue decision.
- **Why**: Execution started and its effects can be incomplete. The closure preserves that certainty and its cause.
- **Safe Recovery Actions**:
  1. `peerhub monitor abandon --stream STREAM_ID --ask RECORD_ID`: Read the workspace evidence, queued prompts and any recorded closure (Prerequisites: Use the prompt record ID from stream health. After inspection, apply with --apply --cause TEXT and either --queue keep or --queue cancel.)
- **Avoid**: Do not apply before inspecting the evidence. Do not use closure as permission to retry the abandoned delivery.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `account_invalid`

- **Exit Code**: 1
- **Meaning**: Account binding or launch validation failed before provider execution.
- **Why**: The peer identity, immutable registry entry or protected root boundary is invalid.
- **Safe Recovery Actions**:
  1. `peerhub account show --peer PEER_ID --show-root`: Inspect the binding and correct the reported validation problem (Prerequisites: Use the intended peer and selected store.)
- **Avoid**: Do not overwrite or reuse a binding for another login; bind a new peer and root.
- **Documentation**: [docs/accounts.md](accounts.md)

#### `ag_sandbox_bypass`

- **Exit Code**: 1
- **Meaning**: agy ran a granted command outside its sandbox (BypassSandbox) during a read-only ask; the reply is withheld.
- **Why**: Under --sandbox (ag.sandbox_read_only, ag.sandbox_writable) an agy model can set the run_command argument BypassSandbox, and agy runs that granted command outside the sandbox without approval, with the caller's environment and network. PeerHub reads agy's own conversation record after the ask and names each such command in ag_sandbox_bypass (redacted, up to 200 characters). It detects after the fact and does not block. A writable ask keeps its reply and reports the same evidence. ag_bypass_check states whether the check could read agy's record. An unverified check alone never withholds a reply, but a bypass it still found does, and so does a subagent (ag_subagent_unverified).
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID`: Rerun the question on a new stream after checking what the named commands could have touched outside the workspace (Prerequisites: Inspect ag_sandbox_bypass; for the workspace itself, use workspace_changes from this ask.)
- **Avoid**: Do not treat the withheld reply as a sandboxed answer, and do not resume this stream.
- **Documentation**: [docs/permissions.md#ag-sandbox-bypass-gap](permissions.md#ag-sandbox-bypass-gap)

#### `ag_subagent_unverified`

- **Exit Code**: 1
- **Meaning**: agy ran a subagent in a read-only ask's conversation under --sandbox (in this ask or an earlier one); PeerHub cannot check its commands for a sandbox bypass, so the reply is withheld.
- **Why**: agy's subagent tools (invoke_subagent, browser_subagent, manage_subagents, run_workflow, send_message, swarm) run another agent in its own conversation. That agent's run_command calls, a BypassSandbox run included, are recorded only in its own conversation database, not in the asking conversation or its stream, so the bypass check would see none of them. A stream step or a conversation record that names another conversation counts as a subagent whatever the tool is called (linked_conversation). A read-only ask withholds its reply instead of reporting a clean check; a writable ask keeps its reply with ag_bypass_check unverified and the subagents named. The subagent still obeys the ask's per-ask settings (measured on agy 1.6.0). An earlier subagent may still run, so every later read-only turn of a conversation that delegated is withheld too. PeerHub remembers each ask's delegation signals in its stored result, so a delegation an earlier ask saw only in its stream counts as well; an earlier ask of the conversation without that record counts as a subagent (earlier_turns_unknown).
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID`: Rerun the question on a new stream with a prompt that asks agy to work without subagents (Prerequisites: Use workspace_changes from this ask for the workspace; effects outside it are unknown.)
- **Avoid**: Do not treat the withheld reply as a sandboxed answer, and do not resume this stream.
- **Documentation**: [docs/permissions.md#ag-sandbox-bypass-gap](permissions.md#ag-sandbox-bypass-gap)

#### `ancestry_unbounded`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds: more than 64 turns separate its anchor from the newest turn.
- **Why**: The ancestry walk is bounded, so an older anchor cannot be proven without a newer verified frontier.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `ask_blocked_uncertain`

- **Exit Code**: 1
- **Meaning**: New request on this stream is blocked because an earlier record on the stream ended in an uncertain state.
- **Why**: Stream ordering requires resolving or abandoning uncertain prior work before appending new turns on the stream. Inspect stream health and uncommitted evidence before deciding whether to retry or start a new stream.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect the blocked stream and review uncommitted evidence (Prerequisites: Provide the affected stream identifier.)
  2. `peerhub monitor abandon --stream STREAM_ID --ask RECORD_ID`: Preview the stranded STARTED ask and queued prompts (Prerequisites: Use the record ID from stream health. Applying requires --apply, --cause TEXT and --queue keep or cancel.)
- **Avoid**: Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. For the stranded STARTED ask, review the closure preview before deciding how to continue. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds for new work (long reviews: 1800 or more).
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_cas_conflict`

- **Exit Code**: 3
- **Meaning**: A compare-and-swap revision check failed.
- **Why**: The stored revision changed before the guarded update could commit.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect current stream state before retrying the original request (Prerequisites: Provide the affected stream identifier.)
- **Avoid**: Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_claim_held`

- **Exit Code**: 1
- **Meaning**: A concurrent ask operation or active lease currently holds the delivery claim for this peer and stream.
- **Why**: Only one caller can execute an ask turn per peer and stream at a time to prevent concurrent dispatch races. Wait for the active turn to finish, or use a distinct --stream for genuinely separate parallel work. If your earlier ask looked cut off, check diag running and diag health --stream ID --peer PEER in the same store. An identical command with the same --request-id replays a settled reply. If execution is unresolved, follow peerhub explain writes-and-uncertain. See peerhub explain caller-timeout-claim-held.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect store connectivity and stream activity (note: diag health checks store and stream records, not active in-memory leases or claims) (Prerequisites: Wait for the active turn or lease timeout to expire.)
- **Avoid**: Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs.
- **Documentation**: [docs/design/a2a-inbound-server.md](design/a2a-inbound-server.md)

#### `ask_delivery_failed`

- **Exit Codes** (context-dependent):
  - `1`: Adapter invocation failure, rejected pre-spawn execution policy, or general execution error (failed_not_started status or adapter exception).
  - `4`: Storage layer failure (StorageReadOnlyError, StorageFullError, StorageCorruptError).
- **Meaning**: Adapter invocation failed before execution started or failed critically during delivery.
- **Why**: The adapter failed pre-spawn validation or encountered a storage/delivery error.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect peer adapter status and diagnostic health (Prerequisites: None.)
- **Avoid**: Do not loop blind retries or pass --fresh without verifying adapter flags and availability. After a proven pre-spawn failure, retry the unchanged request with the same request-id before another ask arrives on the stream; any later ask closes a prompt that never started, so a corrected prompt or binding takes a new request-id. Uncertain execution still requires stopping that stream.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_denied_empty`

- **Exit Code**: 1
- **Meaning**: The turn ended with an empty response after the provider denied tool action(s); this is not a usable answer.
- **Why**: In headless mode, a tool denial can end the turn with no reply. Task effects are unverified. For ag, denied_actions reports tool names. When a stream identifies a denied command, ag_command_denial shows the redacted command (up to 200 characters). It also says whether the command falls outside the PeerHub grant. For other causes, check the user's deny rules or `peerhub explain ag-recipe`. For cc, each entry is `Tool: detail`, or just `Tool` when the detail is absent. Secrets are redacted before the detail is cut to 120 characters with a truncation marker appended.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID`: Start a new stream and inline the needed content via --query-file (say "no tools"); do not resume this stream (Prerequisites: Put the content the task needs into the query file; one task per ask; check the workspace for partial effects first.)
- **Avoid**: Do not resume this stream (a resumed turn may fabricate paths), and do not treat the empty response as a completed answer or assume the denied action ran.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_downstream_unavailable`

- **Exit Code**: 2
- **Meaning**: The requested downstream stream is unavailable for this ask.
- **Why**: The predecessor lacks a stopped, blocked or tainted invocation, or the child name is occupied or reserved.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect the predecessor and its suggested downstream stream (Prerequisites: Use the same store and name the predecessor. Wait for an active or unverified predecessor to settle before scheduling a continuation.)
- **Avoid**: Do not schedule a downstream continuation while the predecessor is active or unverified.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

#### `ask_idempotency_conflict`

- **Exit Code**: 2
- **Meaning**: An idempotency key was reused with conflicting request data.
- **Why**: The stored request identity differs from the request supplied with the same key.
- **Safe Recovery Actions**:
  1. `peerhub record read --stream STREAM_ID`: Inspect the original request and reuse its prompt, binding, and session selector for a retry (Prerequisites: Provide the affected stream identifier.)
- **Avoid**: Do not change request IDs to bypass a conflict or retry uncertain execution blindly.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_launch_failed`

- **Exit Code**: 1
- **Meaning**: Provider CLI executable could not be found or failed to spawn before execution started.
- **Why**: The configured provider binary (codex, claude, or agy) is missing from PATH or the OS rejected process creation before any turn started.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect peer adapter availability and PATH configuration (Prerequisites: Ensure the provider CLI is installed and on PATH.)
- **Avoid**: Do not loop retries or pass --fresh until the provider CLI executable is installed and reachable on PATH.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_not_found`

- **Exit Code**: 1
- **Meaning**: The ask ID does not exist in the selected store.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub monitor --snapshot`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `ask_prompt_too_large`

- **Exit Code**: 1
- **Meaning**: The prompt exceeds the provider inline byte limit; no provider process started.
- **Why**: Every provider has a 1,000,000-byte inline maximum and receives the prompt on stdin. Only ag on the argv transport (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) has a lower limit: 28,000 bytes on Windows, 120,000 bytes on POSIX. The byte count includes injected catch-up history.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --request-id NEW_REQUEST_ID`: split the prompt into parts under the limit (one ask each); for an ag argv limit (old agy or PEERHUB_AG_TRANSPORT=argv), send it to a stdin peer permitted by this workspace instead (1,000,000-byte maximum) on a separate stream, since a stream belongs to one peer; if the prompt itself is under the limit, catch-up history pushed it over, so start a new --stream; a changed prompt needs a new request-id (Prerequisites: Use the byte count and limit in the error detail; switching providers does not help above the shared 1,000,000-byte maximum.)
- **Avoid**: Do not retry an unchanged over-limit prompt or reuse its request-id for a changed prompt.
- **Documentation**: [docs/adapters/ag.md](adapters/ag.md)

#### `ask_read_only_refused`

- **Exit Code**: 1
- **Meaning**: The read-only ask was refused before the provider ran.
- **Why**: PeerHub could not complete the baseline check for the files the peer could read.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER -w COPY --query-file BRIEF.md`: Review a copy of the needed files in a folder outside any Git repository (Prerequisites: Copy the files needed for the review into COPY.)
- **Avoid**: Do not include unrelated files in the review copy.
- **Documentation**: [docs/permissions.md](permissions.md)

#### `ask_refusal`

- **Exit Code**: 1
- **Meaning**: The provider explicitly refused execution before performing any tool calls (task outcome NOT_EXECUTED).
- **Why**: The provider reported quota exhaustion, invalid model selection, authentication failure, or another refusal before start.
- **Safe Recovery Actions**:
  1. `peerhub diag quota`: Inspect provider quota pools and reset times (Prerequisites: None.)
  2. `peerhub profile list`: Review available model profiles and configured bindings (Prerequisites: None.)
- **Avoid**: Do not blindly retry the prompt with a new request ID without resolving the quota, auth, or model configuration issue.
- **Documentation**: [docs/adapters/README.md](adapters/README.md)

#### `ask_reply_withheld`

- **Exit Code**: 1
- **Meaning**: PeerHub withheld the reply because the read-only workspace changed or could not be verified.
- **Why**: PeerHub cannot tell whether the peer or another process wrote the changes. The provider ran and used quota.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER -w COPY --query-file BRIEF.md`: Check the changed paths; keep logs and reply files outside -w and every --add-dir, then ask again (Prerequisites: Check the listed paths and stop other processes from writing to the workspace before asking again.)
- **Avoid**: Do not let other processes write to the workspace during the read-only ask.
- **Documentation**: [docs/permissions.md](permissions.md)

#### `ask_schema_version_error`

- **Exit Code**: 6
- **Meaning**: The selected store uses an unsupported schema version.
- **Why**: This PeerHub version cannot read the selected store schema.
- **Safe Recovery Actions**:
  1. `peerhub --version`: Check the installed version and use a PeerHub version compatible with this store (Prerequisites: Verify the selected --db path is the intended store.)
- **Avoid**: Do not edit schema version metadata or downgrade the store to bypass this check.
- **Documentation**: [docs/migrations.md](migrations.md)

#### `ask_selector_error`

- **Exit Codes** (context-dependent):
  - `1`: Session lost error (SessionLostError) when retained session continuity is broken.
  - `2`: Selector syntax error, unsupported selector, conflicting flags, or session handle not found (session_unavailable status or invalid_arguments).
- **Meaning**: Session selector or handle validation failed before invocation could begin.
- **Why**: The specified session handle is invalid, tombstoned, incompatible with the runtime binding, or flags like --fresh and --session conflict.
- **Safe Recovery Actions**:
  1. `peerhub session list`: List available valid sessions and check session handles (Prerequisites: None.)
- **Avoid**: Do not invent session handles, do not combine --fresh with --session, and do not retry without correcting the session selector.
- **Documentation**: [docs/implementation/RETAINED_SESSIONS.md](implementation/RETAINED_SESSIONS.md)

#### `ask_stream_peer_mismatch`

- **Exit Code**: 2
- **Meaning**: The target stream is already bound to a different ask target peer.
- **Why**: Each ask stream maintains ordered single-peer session continuity and cannot be retargeted to another peer mid-stream.
- **Safe Recovery Actions**:
  1. `peerhub stream list`: Inspect existing streams and select or create a stream for this peer (Prerequisites: Use a distinct --stream per target peer.)
- **Avoid**: Do not mix multiple target peers on the same ask stream or force --fresh to override stream peer binding.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_uncertain`

- **Exit Code**: 1
- **Meaning**: Request started execution on the peer adapter but ended without terminal certainty (e.g. timeout or abort).
- **Why**: The provider or process exceeded timeout or was interrupted before producing terminal truth. Execution state remains uncertain.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect stream health and check for uncommitted or partial activity (Prerequisites: Provide the affected stream identifier.)
  2. `peerhub diag health`: Check overall store and peer health (Prerequisites: None.)
- **Avoid**: Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. Continuing work on this stream is blocked to prevent split-brain execution; start a new stream for subsequent work. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds (long reviews: 1800 or more).
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_unexpected_failure`

- **Exit Code**: 1
- **Meaning**: An unclassified or unexpected error occurred during ask dispatch.
- **Why**: An unhandled exception or internal error interrupted the ask command.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect diagnostic evidence and stream state (Prerequisites: None.)
- **Avoid**: Do not retry destructive actions or invent unverified recovery commands.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `binding_changed`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds: a turn since its anchor ran under another peer binding.
- **Why**: The session, model or account binding changed on the stream after the entry was queued.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `cas_conflict`

- **Exit Code**: 3
- **Meaning**: The offset revision changed before the update.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub offset get --peer PEER --stream STREAM`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `cx_sandbox_start_failed`

- **Exit Code**: 1
- **Meaning**: Codex repeatedly failed to start sandboxed commands near the end of a Windows ask.
- **Why**: A verified read-only workspace permits settlement as incomplete with a partial reply. A writable ask holds its stream.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect the affected stream and check for a hold. Follow the cause-specific advice in the ask error. (Prerequisites: Provide the affected stream identifier.)
- **Avoid**: Do not treat the partial reply as a delivered answer, retry during a Win32 1909 lockout, or resubmit writable work before checking the workspace.
- **Documentation**: [docs/adapters/cx.md](adapters/cx.md)

#### `delivered_outside_reservation`

- **Exit Code**: 0
- **Meaning**: Another ask delivered a batch prompt outside the batch's own invocation.
- **Why**: The stored batch prompt was an earlier pending record when another ask ran, so its invocation was adopted.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically.
- **Documentation**: [docs/commands.md](commands.md)

#### `delivery_failed`

- **Exit Code**: 1
- **Meaning**: The command failed before returning a usable result.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `diag_unavailable`

- **Exit Codes** (context-dependent):
  - `4`: A storage or read fault prevented a complete diagnostic result.
  - `5`: The requested store is unavailable.
- **Meaning**: Diagnostic evidence is unavailable or incomplete.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `dispatch_excluded`

- **Exit Code**: 2
- **Meaning**: Owner policy excluded the resolved adapter kind before dispatch.
- **Why**: A models.toml named in the error lists this adapter kind under dispatch.exclude_peers.
- **Safe Recovery Actions**:
  1. `peerhub diag --plan`: Choose an eligible peer (Prerequisites: Use the calling workspace and the intended store.)
- **Avoid**: Do not switch profiles of the same peer to try to bypass its dispatch exclusion.
- **Documentation**: [docs/config-hierarchy.md#dispatch-exclusions](config-hierarchy.md#dispatch-exclusions)

#### `download_refused`

- **Exit Codes** (context-dependent):
  - `2`: No server was contacted and nothing was saved.
  - `1`: A file or the receipt could not be saved; the result names each reason.
- **Meaning**: peerhub download refused before it contacted a server, or a file in its result failed. Refusals: unsupported_platform (saving works on Windows only), roots (download-roots.toml in the PeerHub config folder is missing, unsafe or invalid. The owner writes version = 1 and roots = ['D:\Refs'] in it. When other accounts can change it or a folder above it, the message lists up to three paths and three accounts per path, with separate counts for any omitted accounts and paths. Remove that right, or set PEERHUB_CONFIG_HOME to a folder that no other account can change), folder (DIR exists, is not a plain local path, is not below a listed root, or is in a Git checkout, the store or the config folder), request (the reply has no list in the right form), host (the list needs a host that --host does not name). Reasons of a file: address (no public address), connect, tls, status (the HTTP status is not 200), redirect (to a host that --host does not name, or more than 5), too_large (100 MiB per file, 500 MiB together, counting body bytes after transfer decoding), timeout (5 minutes per file, 15 together, 30 s without data), incomplete, encoding, html (an HTML signature in the first 1 KiB of a file whose name does not end in .html), write.
- **Why**: A model that read the web wrote the list. PeerHub saves only from hosts the caller named, into a new folder below a root the owner listed.
- **Safe Recovery Actions**:
  1. `peerhub download ID`: Read the full URLs, including any signed queries (Prerequisites: The ask's prompt or reply ID, in the original store and as the original caller.)
  2. `peerhub download ID --to NEW_DIR --host HOST`: Try again, with a redirect's host if you trust it (Prerequisites: NEW_DIR is a full path that does not exist yet, below a folder the owner listed.)
  3. `peerhub ask PEER_ID --web --query-file BRIEF.md`: Get a list in the right form (Prerequisites: The brief contains this text: End with one block that starts with the line ```peerhub-download and holds only a JSON list of {"url": "https://...", "name": "short-name.pdf"} (ASCII letters, digits, Hangul, space and ._()&,'- only in names): direct links to files, at most 20. Do not download them yourself.)
- **Avoid**: Do not name a host only because the list has it, and do not run a saved file.
- **Documentation**: [docs/permissions.md](permissions.md)

#### `exclusive_root_refused`

- **Exit Codes** (context-dependent):
  - `2`: The ask was refused before the prompt was stored.
  - `1`: A refusal found at delivery ended the ask failed_not_started with its reason.
- **Meaning**: An ask with --exclusive-writable-root DIR could not promise that the peer writes only in DIR. Reasons: unsupported_peer (only Windows cx), not_writable, workspace_differs, add_dir, keep_rules (PEERHUB_CX_KEEP_RULES=1), checks_unavailable (--expect-paths, --host-check), path (not a folder on a local drive with access control lists, a drive root, holds the temp folder, or has a link), git (DIR is a checkout or inside one), protected_path (the store, config, peer home, PeerHub or peer program), local_settings (DIR/.peerhub or DIR/.codex), system_config (ProgramData/OpenAI/Codex), hard_link, scan, and at delivery proof_failed. A clone made with git clone --local can share object files through hard links. For a clone inside DIR, use git clone --shared SOURCE DIR/REPO. The clone reads objects from SOURCE, which must stay readable and keep the objects the clone uses.
- **Why**: Stated limits of a turn that is accepted: a folder that grants Everyone write access, and likely a volume without ACLs, stay writable; the peer writes its own state in its home; there is no workspace_changes report; your config.toml does not apply (only the login), so choose -p, --model or --effort and no custom provider, and instructions in the peer home are expected to load still (not measured); a command can open a TCP connection; two asks on one DIR can change each other's files.
- **Safe Recovery Actions**:
  1. `peerhub ask cx --writable --exclusive-writable-root DIR --dry-run --stream NEW_STREAM_ID --query-file BRIEF.md`: Fix what the message names, then run every static check without starting anything (Prerequisites: DIR is an existing folder outside Git checkouts, not an owner-only one. A new stream keeps earlier work on the default stream out of the preview.)
  2. `peerhub ask cx --capabilities --json`: Read whether a peer has the option on this platform (Prerequisites: Use the intended peer and selected store.)
- **Avoid**: Do not drop the option to get past a refusal when the caller relies on the single writable folder.
- **Documentation**: [docs/adapters/cx.md](adapters/cx.md)

#### `followup_unavailable`

- **Exit Code**: 5
- **Meaning**: The follow-up command could not load the queue extension.
- **Why**: The follow-up queue extension failed to import.
- **Safe Recovery Actions**:
  1. `peerhub --version`: Identify the active installation and use one with the follow-up queue extension. (Prerequisites: Use the same shell that reported the error.)
- **Avoid**: Do not change the run worker switch to try to fix a missing queue extension.
- **Documentation**: [docs/commands.md#follow-up-queue](commands.md#follow-up-queue)

#### `frontier_unrelated`

- **Exit Code**: 0
- **Meaning**: The queue's dispatch frontier is not an ancestor of the newest turn, so the stream holds.
- **Why**: A turn outside the verified chain replaced the turn the previous batch was delivered after.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `generation_changed`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds: a turn since its anchor ran in another workspace generation.
- **Why**: The workspace was restored or replaced, so the recorded lineage crosses a generation boundary.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `host_check`

- **Exit Codes** (context-dependent):
  - `2`: The ask was refused before the prompt was stored.
  - `0`: The reply was delivered; host_check carries the check outcome.
- **Meaning**: A host check (`peerhub ask cx --writable --host-check ID`, Windows) was refused before the ask, or after the cx turn it was skipped, refused, failed or uncertain (ask JSON host_check). Refusals: unsupported_platform, not_cx, not_writable, expect_paths_required, single_ask_only, allowlist_missing, allowlist_invalid, allowlist_unsafe, not_approved, allowlist_changed, unknown_check, repo_mismatch, program_unsafe, program_in_writable_root, git_dir_writable, add_dir_contains_workspace, slot_invalid, base_unverified, host_check_running, lock_unavailable. Skips: peer_not_delivered, peer_tree_not_exited, host_check_busy, cx_ask_live, lock_unavailable, tree_unverified, tree_link, exec_config_changed, tree_changed_outside_expected, untracked_outside_expected, scratch_unsafe, spawn_failed, deadline, replay.
- **Why**: A host check runs peer-written code outside the Codex sandbox, so it runs only an entry the owner wrote and approved, at Low integrity in a contained job, on a tree that differs from the launch HEAD only inside --expect-paths, while no other writable cx ask is live. A delivered reply keeps exit 0; read host_check.status (pass, fail, skipped, refused, uncertain) before using the result.
- **Safe Recovery Actions**:
  1. `peerhub host-check verify ID -w WORKSPACE --host-check-arg NAME=VALUE`: Run every static check of the entry for the workspace without running it (Prerequisites: The owner's host-checks.toml in the user config folder.)
  2. `peerhub host-check approve`: Owner only: approve the allowlist and program digests after reviewing an edit (Prerequisites: Review the file first; allowlist_changed follows every edit until it is approved.)
- **Avoid**: Do not copy slot values from a peer reply, widen --expect-paths to pass the tree gate, or move an interpreter into the workspace. A skipped or uncertain check is not a pass.
- **Documentation**: [docs/adapters/cx.md](adapters/cx.md)

#### `idempotency_conflict`

- **Exit Code**: 2
- **Meaning**: The request conflicts with an existing idempotency key.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `incomplete`

- **Exit Code**: 1
- **Meaning**: The reply of an API peer (ca, oa, ga) ended for a reason other than the token limit, or a provider usage limit ended an ag turn after tool steps; the ask is not delivered.
- **Why**: The provider ended the reply without completing it (for example ca stop_reason refusal, an oa status other than completed, or a ga finishReason other than STOP or a blocked prompt). The call may have incurred a charge. The error names the reason, and any text is kept in partial_response (--json). For ag, refusal_reason and reset_time name the limit: its tools may have run, so check workspace_changes, and later asks on that quota pool are refused until the reset (#1226).
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE`: Read the reason, then rephrase or use another profile or peer on a new stream (Prerequisites: A ca, oa or ga stream takes one ask only. For a writable ag ask, inspect the workspace before starting a new stream.)
- **Avoid**: Do not count the partial text as a reply (for example as a vote), and do not ask again on the same stream.
- **Documentation**: [docs/api-credits.md](api-credits.md)

#### `invalid_arguments`

- **Exit Code**: 2
- **Meaning**: The command arguments were rejected.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub guide`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `invalid_manifest`

- **Exit Code**: 1
- **Meaning**: Batch validation failed before any worker was launched.
- **Why**: The manifest, peer resolution, workspace boundaries or batch options are invalid.
- **Safe Recovery Actions**:
  1. `peerhub batch run tasks.json --batch-id BATCH_ID --max-parallel 1 --dry-run`: Correct the reported validation error and validate the manifest (Prerequisites: Use the intended manifest and batch identifier.)
- **Avoid**: Do not change the batch identifier to bypass an uncertain earlier execution.
- **Documentation**: [docs/batch.md](batch.md)

#### `invalid_session_cursor`

- **Exit Code**: 2
- **Meaning**: Monitor could not read the requested session page in the selected scope.
- **Why**: The session scope is unavailable or changed, the cursor does not match the store or session scope, or an older version wrote it.
- **Safe Recovery Actions**:
  1. `peerhub monitor --snapshot --json`: Get a fresh snapshot without a page cursor and use a cursor from that snapshot if available. (Prerequisites: Keep the same store and the context group when requesting another page.)
- **Avoid**: Do not reuse a cursor after the store, the session scope or the PeerHub version changes.
- **Documentation**: [docs/monitor.md#commands-and-output](monitor.md#commands-and-output)

#### `invalid_web_grant`

- **Exit Code**: 2
- **Meaning**: The requested web grant was refused before launch.
- **Why**: Web tools are available only for read-only asks to CLI peers that support the grant.
- **Safe Recovery Actions**:
  1. `peerhub explain invalid_web_grant`: Omit --web for edits or API asks. For research, use --web without --writable on cx, cc or ag. (Prerequisites: None.)
- **Avoid**: Do not combine --web and --writable in the same ask.
- **Documentation**: [docs/permissions.md](permissions.md)

#### `legacy_import_claimed`

- **Exit Code**: 0
- **Meaning**: An imported legacy follow-up holds: the old store had already claimed it.
- **Why**: A legacy claim may have started a provider, and import has no proof that it did not.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically.
- **Documentation**: [docs/commands.md](commands.md)

#### `legacy_import_unknown_state`

- **Exit Code**: 0
- **Meaning**: An imported legacy follow-up holds: the old store recorded an unknown state.
- **Why**: Import keeps unknown states held rather than guessing whether the entry ran.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically.
- **Documentation**: [docs/commands.md](commands.md)

#### `legacy_import_unproven`

- **Exit Code**: 0
- **Meaning**: An imported legacy follow-up holds: the old store recorded no caller, binding or anchor proof.
- **Why**: The legacy queue predates these facts, and import never fills missing history from today's defaults.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit imported rows; owner reconciliation keeps the original auditable.
- **Documentation**: [docs/commands.md](commands.md)

#### `monitor_efficiency_unavailable`

- **Exit Code**: 1
- **Meaning**: The actor reference could not be resolved in the current monitor sample.
- **Why**: The reference may be invalid or stale, or the selected snapshot may lack actor evidence.
- **Safe Recovery Actions**:
  1. `peerhub monitor --snapshot --expand`: Copy the actor reference from the expanded snapshot for monitor inspect-efficiency (Prerequisites: Use the same store for the snapshot and the inspection.)
- **Avoid**: Do not reuse a reference from a different store or an older snapshot.
- **Documentation**: [docs/monitor.md](monitor.md)

#### `peer_changes`

- **Exit Code**: 0
- **Meaning**: Queued follow-ups for this peer wait behind an earlier entry queued for another peer.
- **Why**: FIFO order is per stream, so a batch stops at an entry for a different peer; that peer's drain delivers it first.
- **Safe Recovery Actions**:
  1. `peerhub run work`: Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory (Prerequisites: Set PEERHUB_RUN_WORKER=1; the drain starts providers for eligible entries only.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not cancel the other peer's entry to jump the queue; run the drain again.
- **Documentation**: [docs/commands.md](commands.md)

#### `peer_not_found`

- **Exit Code**: 1
- **Meaning**: The selected peer does not exist in this store, or ask was given a peer with no adapter (register it with --adapter).
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub peer list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `predecessor_uncertain`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds because a turn on the stream ended uncertain or unclean.
- **Why**: Dispatching after a turn that may still be running or failed could answer the wrong context.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `predecessor_unproven`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds: no recorded turn lineage links its anchor to the newest turn.
- **Why**: The newest turn has no verified predecessor link, or the stream gained turns after the entry anchored an empty stream.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `predecessor_unrelated`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds: its anchor is not an ancestor of the newest turn.
- **Why**: The recorded lineage from the newest turn ends without reaching the turn the entry was queued behind.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `probe_unavailable`

- **Exit Code**: 5
- **Meaning**: PeerHub could not load its launch probe extension. No provider CLI was started.
- **Why**: The extensions may be disabled, or the PeerHub installation may be incomplete.
- **Safe Recovery Actions**:
  1. `peerhub probe --live --only ag.read_only_tools`: Retry the read-only ag check. For a different check, use its name from peerhub probe --help. (Prerequisites: Restore a PeerHub installation with extensions enabled. The check can use provider quota.)
- **Avoid**: Do not treat a prior saved result as evidence that the requested check would pass now.
- **Documentation**: [docs/commands.md#launch-option-checks](commands.md#launch-option-checks)

#### `profile_check_failed`

- **Exit Code**: 1
- **Meaning**: A model, effort, fallback or installed CLI version disagrees with the profile configuration.
- **Why**: The effective binding or the packaged observed version disagrees with the check's evidence.
- **Safe Recovery Actions**:
  1. `peerhub profile check --json`: Read the failing profile and evidence (Prerequisites: Run from the workspace whose profile configuration you want to check.)
- **Avoid**: Do not change the observed version or card evidence without a fresh check.
- **Documentation**: [docs/model-profiles/README.md#profile-change-checklist](model-profiles/README.md#profile-change-checklist)

#### `profile_config_error`

- **Exit Code**: 1
- **Meaning**: The model profile configuration contains invalid TOML. Correct the models.toml syntax and retry.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub profile list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `prompt_appended_unreserved`

- **Exit Code**: 0
- **Meaning**: A claimed follow-up batch holds: its prompt was stored but no invocation was reserved.
- **Why**: The worker stopped between storing the batch prompt and reserving the invocation; a later ask may deliver it.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically.
- **Documentation**: [docs/commands.md](commands.md)

#### `prompt_too_large`

- **Exit Code**: 0
- **Meaning**: A queued follow-up holds because its prompt exceeds the 65,536-byte batch limit.
- **Why**: Imported or older entries can predate the limit; later entries wait behind the held head.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then split its text into smaller follow-ups behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not raise the follow-up batch limit locally.
- **Documentation**: [docs/commands.md](commands.md)

#### `queued_worker_unavailable`

- **Exit Code**: 0
- **Meaning**: The follow-up is durably queued and has not been delivered.
- **Why**: No detached worker runs. An ask with --deliver-followups on the same stream, or a foreground drain, delivers it.
- **Safe Recovery Actions**:
  1. `peerhub run work`: Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory (Prerequisites: Set PEERHUB_RUN_WORKER=1; the drain starts providers for eligible entries only.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not resend the prompt with ask while the entry is open; cancel it first.
- **Documentation**: [docs/commands.md](commands.md)

#### `quota_blocked`

- **Exit Code**: 2
- **Meaning**: The provider refused this profile's quota pool and its reset has not passed, so the ask was refused before any provider call.
- **Why**: A provider quota refusal (`Individual quota reached (Resets in 50m)`) is recorded as a zero-remaining reading of the pool until its reset; every ask sent there before the reset would be refused again. Nothing was stored or started.
- **Safe Recovery Actions**:
  1. `peerhub diag --plan`: Pick a profile on a pool that is not blocked, or read when this one resets (Prerequisites: None.)
  2. `peerhub observation refresh --peers PEER`: Read the pool again; a newer probe reading replaces the refusal (Prerequisites: The provider's quota probe works for the peer.)
- **Avoid**: Do not retry the same profile before the reset; it spends nothing but delays the work.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

#### `quota_exhausted`

- **Exit Code**: 1
- **Meaning**: The provider reported that the ask's quota or credits were exhausted.
- **Why**: The account reached a usage or spending limit. The provider's message may identify the limit or its reset time.
- **Safe Recovery Actions**:
  1. `peerhub diag quota`: Check recorded quota and resets. For API peers, check credits and spending limits in the provider account. (Prerequisites: Read the provider's message from the failed ask. Wait for quota or credits before retrying against the same limit.)
- **Avoid**: Do not resubmit against the same limit while quota or credits are exhausted.
- **Documentation**: [docs/api-credits.md](api-credits.md)

#### `read_dir_refused`

- **Exit Codes** (context-dependent):
  - `2`: The ask was refused before the prompt was stored.
  - `1`: A refusal found at delivery ended the ask failed_not_started with its reason.
- **Meaning**: An ask with --read-dir DIR was refused before a peer started. Reasons: unsupported_peer (only cc, on Windows), not_writable (a read-only ask uses --add-dir), path (not an existing, readable folder in the plain form below), overlap (DIR contains or lies in the workspace, an --add-dir folder, or a temp, store or settings folder), version (a Claude Code version below 2.1.357, including prereleases of 2.1.357, or an unknown version; found at delivery only).
- **Why**: An accepted ask gives Claude Code two rules for DIR: Read, Grep and Glob are allowed, and Edit, Write and NotebookEdit are refused. Use DIR's full path. The file-tool guarantee excludes 8.3 aliases. Other user or managed rules can block the reads, and managed rules can switch both off. It is not a sandbox: scripts and tests can still read and change DIR, and PeerHub does not report that.
- **Safe Recovery Actions**:
  1. `peerhub ask cc --writable --read-dir DIR --dry-run --query-file BRIEF.md`: Fix what the message names, then check the options without starting anything; the Claude Code version is checked at delivery (Prerequisites: Claude Code 2.1.357 or later. DIR is a full local path without links, at most 247 UTF-16 code units, with ASCII letters and digits, precomposed Hangul syllables, spaces and . _ - ( ) & , ' only (NFC), not below a case-sensitive folder.)
  2. `peerhub ask cc --add-dir DIR --query-file BRIEF.md`: Read the folder in a read-only ask, where --add-dir gives no edits (Prerequisites: A read-only ask.)
- **Avoid**: Do not switch to --add-dir under --writable to get past a refusal: it also opens DIR to edits.
- **Documentation**: [docs/adapters/cc.md](adapters/cc.md)

#### `read_only_workspace_contains_store`

- **Exit Code**: 2
- **Meaning**: A read-only ask was refused because its workspace contains the active PeerHub store.
- **Why**: The active store changes during an ask, so a read-only workspace baseline comparison can never pass when the store lives inside -w or --add-dir.
- **Safe Recovery Actions**:
  1. `peerhub --db OUTSIDE_STORE ask PEER_ID -w WORKSPACE --query-file BRIEF.md`: Select a store outside the workspace with global --db / PEERHUB_DB (Prerequisites: The resolved workspace roots (-w, default current directory, and --add-dir) must not contain or sit inside the store's paths (database dir/.peerhub, scratch, quota lock) or Git metadata.)
  2. `peerhub --db ORIGINAL_DB ask PEER_ID -w EXPORT_DIR --query-file BRIEF.md`: Or pass a workspace (for example a Git-free export of the files under review) outside the store, keeping --db ORIGINAL_DB (the database the failed ask used) (Prerequisites: The resolved workspace roots (-w, default current directory, and --add-dir) and their Git worktree/metadata must not contain or sit inside the store's paths (database dir/.peerhub, scratch, quota lock).)
- **Avoid**: Do not run a read-only ask with the active store inside its workspace.
- **Documentation**: [docs/config-hierarchy.md#store](config-hierarchy.md#store)

#### `reply_incomplete`

- **Exit Code**: 1
- **Meaning**: PeerHub could not verify the completeness of the reply and withheld it.
- **Why**: The reply_issue codes identify the proof gap. turn_unattributed. The events could not be assigned to one completed turn. capture_gap. A capture limit prevented PeerHub from verifying the whole reply. unsupported_event. The stream used an unsupported event, item or phase. invalid_record. The stream contained a damaged JSON event. non_json_output. Provider stdout contained a line outside the JSON event stream. invalid_reply_item. A reply item had missing, invalid or conflicting fields. open_reply_item. A reply item started and did not complete. commentary_only. The stream contained commentary or analysis without a final reply. detail_unavailable. No complete reply was verified. The specific cause is unavailable. The stored text finding is one of these sentences. No reply text was found. Reply text was found and withheld. Whether reply text was found is unavailable.
- **Safe Recovery Actions**:
  1. `peerhub result PROMPT_ID`: Inspect with peerhub result PROMPT_ID or replay the original request with --json in the original scope. Neither returns the withheld text. (Prerequisites: For non_json_output, fix the stdout wrapper before asking again. For unsupported_event, check the provider CLI version first.)
  2. `peerhub monitor open PROMPT_ID`: Use evidence_ref as PROMPT_ID to inspect the retained prompt and recorded unknown names (Prerequisites: To ask about prior work, send a report-only prompt as a new turn on the retained stream with its own new request ID.)
- **Avoid**: Do not use replay to try to retrieve the withheld reply.
- **Documentation**: [docs/commands.md](commands.md)

#### `request_rejected`

- **Exit Code**: 2
- **Meaning**: An ask to an API peer (ca, oa, ga) was refused before anything was stored or sent.
- **Why**: ca, oa and ga take a model that matches their pattern (from --profile or --model), no --effort and no --writable, and one ask per stream; this request broke one of those rules. The message names the rule.
- **Safe Recovery Actions**:
  1. `peerhub explain PROFILE`: Correct the command named in the message: a ca/oa/ga profile or a valid --model, no --effort, no --writable, a new stream for a new ask (Prerequisites: PROFILE is ca.standard, ca.effort, ca.deepthink, oa.standard, oa.effort, oa.deepthink, ga.standard or ga.effort.)
- **Avoid**: Do not retry the same command unchanged; nothing was sent, so no provider work needs recovery.
- **Documentation**: [docs/adapters/README.md](adapters/README.md)

#### `response_output_failed`

- **Exit Code**: 1
- **Meaning**: PeerHub could not deliver the requested output.
- **Why**: The requested output needs a verified reply for the requested record and, for file output, a writable destination.
- **Safe Recovery Actions**:
  1. `peerhub explain reply_incomplete`: Check the cause before sending another ask. For cause=reply_incomplete, read the reply proof diagnostics. (Prerequisites: For a file-write failure with a verified reply, replay with the same request ID and a writable destination.)
- **Avoid**: Do not send another ask before identifying why output failed.
- **Documentation**: [docs/commands.md](commands.md)

#### `review_sha_unverified`

- **Exit Code**: 2
- **Meaning**: A scoring review lacks a Reviewed-SHA line that matches the expected head.
- **Why**: The review frame omits the Reviewed-SHA line or names a different commit.
- **Safe Recovery Actions**:
  1. `peerhub review summary --expect-sha SHA PATH`: Verify a saved review against the current PR head (Prerequisites: Get a review of the current PR head, then rerun with its full 40-digit SHA and the saved review file path.)
- **Avoid**: Do not reuse a prior review after the PR head changes.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

#### `run_ack_rejected`

- **Exit Code**: 2
- **Meaning**: The run inbox acknowledgement was rejected.
- **Why**: The cursor did not resolve to a settled inbox row for this caller and workspace generation.
- **Safe Recovery Actions**:
  1. `peerhub run inbox --json`: Read the inbox and use a cursor from a settled row you have processed. (Prerequisites: Use the same caller and store for the read and acknowledgement.)
- **Avoid**: Do not acknowledge a cursor that does not come from a settled inbox row.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_await_rejected`

- **Exit Code**: 2
- **Meaning**: The run completion wait was rejected.
- **Why**: The wait can fail validation for an invalid timeout or a cursor outside the current settled inbox scope.
- **Safe Recovery Actions**:
  1. `peerhub run inbox --json`: Read the current inbox. Use a timeout from 0 to 30 seconds and a cursor from this scope, or omit --after. (Prerequisites: Use the same caller and store.)
- **Avoid**: Do not reuse cursors from another caller or store generation.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_caller_unidentified`

- **Exit Code**: 2
- **Meaning**: PeerHub could not identify the caller for a detached run command.
- **Why**: Caller detection returned neither a session nor an owner token.
- **Safe Recovery Actions**:
  1. `peerhub explain caller-ownership`: Use a detectable session or owner identity and keep it consistent across run commands. (Prerequisites: Use the identity that owns the work.)
- **Avoid**: Do not rely on a caller label alone to authorize access to runs or the inbox.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_disabled`

- **Exit Code**: 2
- **Meaning**: Detached run commands are disabled in this process.
- **Why**: PEERHUB_RUN_WORKER is off by default and must equal 1 to enable run commands.
- **Safe Recovery Actions**:
  1. `peerhub run inbox --json`: Check the inbox after enabling the run worker. (Prerequisites: After the operator approves detached runs, set PEERHUB_RUN_WORKER=1 and use the intended caller and store.)
- **Avoid**: Do not enable detached runs before the operator approves them.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_generation_missing`

- **Exit Code**: 2
- **Meaning**: PeerHub could not read a nonempty workspace generation for the selected store.
- **Why**: The workspace.generation file beside the database is missing, empty or unreadable.
- **Safe Recovery Actions**:
  1. `peerhub --db PATH diag health`: Verify the selected store and ask its operator to check the generation file if the path is correct. (Prerequisites: PATH is the intended database.)
- **Avoid**: Do not alter the store's generation metadata or invent a replacement value.
- **Documentation**: [docs/config-hierarchy.md#store](config-hierarchy.md#store)

#### `run_inbox_rejected`

- **Exit Code**: 2
- **Meaning**: The run inbox command failed validation while reading or acknowledging rows.
- **Why**: The inbox reader or the automatic acknowledgement requested by --ack rejected the operation.
- **Safe Recovery Actions**:
  1. `peerhub run inbox --json`: Read the inbox without automatic acknowledgement and check the original error message. Confirm that acknowledgement succeeded before marking rows as acknowledged. (Prerequisites: Use the same caller and store.)
- **Avoid**: Do not treat rows as acknowledged before acknowledgement succeeds.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_submit_rejected`

- **Exit Code**: 2
- **Meaning**: The run submission was rejected before a run ID was returned.
- **Why**: The ask JSON was invalid or the request key already binds a different stream or ask snapshot.
- **Safe Recovery Actions**:
  1. `peerhub run submit STREAM --request-key KEY --ask-json ASK_JSON`: Correct the JSON before submitting. For a committed submission, use its original stream, snapshot and key. (Prerequisites: ASK_JSON is a JSON object. Check the original submission if KEY is already bound.)
- **Avoid**: Do not reuse an existing request key for a different submission.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `run_unavailable`

- **Exit Code**: 5
- **Meaning**: The detached run command could not load its required extensions.
- **Why**: The caller or run worker extension failed to import.
- **Safe Recovery Actions**:
  1. `peerhub --version`: Identify the active installation and use one with the caller and run worker extensions. (Prerequisites: Use the same shell that reported the error.)
- **Avoid**: Do not change the run worker switch to try to fix a missing extension.
- **Documentation**: [docs/commands.md#detached-runs](commands.md#detached-runs)

#### `schema_version_error`

- **Exit Code**: 6
- **Meaning**: The selected store uses an unsupported schema version.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub guide`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `scope_changed`

- **Exit Code**: 1
- **Meaning**: The workspace generation changed during a result read.
- **Why**: PeerHub discarded the read because the generation at the end differed from the one at the start.
- **Safe Recovery Actions**:
  1. `peerhub --db PATH diag health`: Verify the intended store and repeat the read once its workspace generation is stable. (Prerequisites: PATH is the intended database.)
- **Avoid**: Do not repeat a write to recover from a scope change during a read.
- **Documentation**: [docs/config-hierarchy.md#store](config-hierarchy.md#store)

#### `session_not_found`

- **Exit Code**: 1
- **Meaning**: The selected retained session does not exist.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub session list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `started_unreconciled`

- **Exit Code**: 0
- **Meaning**: A claimed follow-up batch holds: its invocation was reserved but no verified reply exists.
- **Why**: The worker exited or the ask ended without a clean terminal receipt, so the provider may have run.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
- **Avoid**: Do not queue the same text again until the stream shows it did not run. The batch may have reached the provider and is never replayed automatically.
- **Documentation**: [docs/commands.md](commands.md)

#### `storage_busy`

- **Exit Code**: 4
- **Meaning**: A locked or changing store stopped the command: any command without its own per-row or in-report status, except store retarget (store_retarget_failed). Retry after the lock clears; inspect the stream before replaying provider work.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `storage_corrupt`

- **Exit Code**: 4
- **Meaning**: The selected store could not complete a storage operation.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub diag integrity`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `store_missing`

- **Exit Code**: 5
- **Meaning**: The selected database does not exist.
- **Why**: A Git worktree may have no local store while the database lives in the main checkout; see lesson store-missing.
- **Safe Recovery Actions**:
  1. `peerhub explain store-missing`: Pass --db PATH, set PEERHUB_DB, or run from the main checkout; see the store-missing lesson for the recipe (Prerequisites: Identify the intended store before selecting it or explicitly creating a new one.)
- **Avoid**: Do not create a substitute store when you intend to use existing data.
- **Documentation**: [docs/config-hierarchy.md#store](config-hierarchy.md#store)

#### `store_unsettled`

- **Exit Code**: 4
- **Meaning**: Store sidecar files did not settle: a program may be using the store, or a crash left them.
- **Why**: `update --plan` and `diag --stale-roots` do not read a store beside -wal, -shm or -journal files that they cannot read safely.
- **Safe Recovery Actions**:
  1. `peerhub update --plan`: List the PeerHub processes, also when the store read fails (Prerequisites: Select the same store with --db if you named it.)
- **Avoid**: Do not delete -wal or -journal files; they can hold committed data.
- **Documentation**: [docs/config-hierarchy.md#store](config-hierarchy.md#store)

#### `stream_claimed`

- **Exit Code**: 0
- **Meaning**: Queued follow-ups wait because a running ask holds the stream claim.
- **Why**: A live claim means the newest turn is still running; it is not treated as a failed predecessor.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Check whether the stream's newest turn already carries the batch prompt or reply (Prerequisites: Inspect the stream before queueing the same text again.)
  2. `peerhub run work`: Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory (Prerequisites: Set PEERHUB_RUN_WORKER=1; the drain starts providers for eligible entries only.)
- **Avoid**: Do not bypass the claim or queue duplicates; run the drain after the turn ends.
- **Documentation**: [docs/commands.md](commands.md)

#### `stream_generation_changed`

- **Exit Code**: 0
- **Meaning**: Queued follow-ups hold because their stream was deleted and created again.
- **Why**: Each entry records the stream's creation time; a recreated stream is a different conversation.
- **Safe Recovery Actions**:
  1. `peerhub followup show QUEUE_ID --full`: Read the entry's anchor, revision, hold reason and prompt (Prerequisites: Run as the caller that queued it, in the same workspace generation.)
  2. `peerhub followup cancel QUEUE_ID --expected-revision N`: Cancel the held entry at its shown revision, then queue its text as a new follow-up behind the newest turn (Prerequisites: N is the revision followup show reports; read the newest turn first.)
- **Avoid**: Do not edit queue tables or the stream to force delivery. This hold started no provider work.
- **Documentation**: [docs/commands.md](commands.md)

#### `stream_heavy`

- **Exit Code**: 2
- **Meaning**: The ask would resume a session at or above its resumed-turn budget, so it was refused before any provider call.
- **Why**: Every resume replays the session's history; past the budget ([stream_budget] resumed_turns, default 12) a fresh session with a short handoff costs less. Nothing was stored or started.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM`: Read the session's verdict, resumed turns and drift (Prerequisites: None.)
  2. `peerhub ask PEER --fresh --stream NEW_STREAM --query-file HANDOFF.md`: Start fresh with a handoff: goal, state, done, open, next (at most 2 KB) (Prerequisites: A handoff file.)
- **Avoid**: Do not pass --allow-heavy by habit; it is for a short final follow-up on the same diff, and it is recorded.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

#### `stream_not_found`

- **Exit Code**: 1
- **Meaning**: The selected stream does not exist in this store.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub stream list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `truncated`

- **Exit Code**: 1
- **Meaning**: The reply of an API peer (ca, oa, ga) was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered.
- **Why**: The provider stopped at the output limit (ca stop_reason max_tokens; oa status incomplete with reason max_output_tokens; ga finishReason MAX_TOKENS, where thinking counts against the limit, so the cut text can be empty). The call may have incurred a charge. The cut text is kept in partial_response (--json).
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE`: Ask again on a new stream with a narrower question or a request for a shorter answer, the text inlined (Prerequisites: A ca, oa or ga stream takes one ask only; read partial_response first to see where the reply stopped.)
- **Avoid**: Do not treat the cut text as a complete reply, and do not ask again on the same stream (it is refused: one ask per stream).
- **Documentation**: [docs/api-credits.md](api-credits.md)

#### `unknown_id`

- **Exit Code**: 1
- **Meaning**: The selected scope returned no ask evidence for this ID.
- **Why**: The ID did not match readable evidence in the selected store and workspace generation. An ask from another caller or an earlier session is one possible reason. Show ask exits 3 for an eligible held prompt.
- **Safe Recovery Actions**:
  1. `peerhub result ID`: Check the ID against the original receipt and verify the selected store. Use the prompt ID for show ask. (Prerequisites: Use the original caller identity when looking up a run ID.)
- **Avoid**: Do not guess IDs or treat a lookup miss as proof that the ask never ran.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

## Session Lifecycle & State Definitions

PeerHub manages durable session continuity for AI peer adapters (`cc`, `cx`, `ag`) via retained sessions in SQLite storage (`bridge_session_history`, `bridge_sessions`).

### Session States

- **`ACTIVE`**: The session record is in the active lifecycle state. Note that having `state = 'ACTIVE'` alone does not guarantee immediate turn reuse or resumption eligibility; actual eligibility also requires meeting retention age bounds (`0 <= now - last_seen <= MAX_AGE_S`), `resumable = 1`, bootstrap integrity, and valid native vendor session evidence (non-null `vendor_session_id` and `context_watermark`). A session remains `ACTIVE` across successful subsequent turns on the same stream, peer, and compatible binding.
- **`FRESH`**: A newly allocated session generation that has been created but has not yet completed a successful native vendor execution.
- **`LOST`**: Session continuity has been broken or tainted. This occurs when the adapter reports context loss, when a prior execution ends in an uncertain state (e.g. timeout or abort), or when a session resumption is rejected. A `LOST` session cannot be resumed. Note that marking a session `LOST` does not mean the next request automatically starts a new generation: an uncertain delivery can block the stream with `ask_blocked_uncertain`, and session selection during recovery can select another compatible retained session from history if available.
- **`TOMBSTONED`**: The session has been permanently retired because it exceeded the maximum retention age (`MAX_AGE_S` = 30 days) or the per-stream history capacity (`MAX_RETAINED` = 20 sessions). Tombstoned sessions cannot be resumed or resurrected.

### Resumability (`resumable`)

- **`resumable`**: A boolean flag (`0` or `1`) indicating whether the adapter and runtime target support multi-turn session resumption. CLI peers with native session continuation support (`cc`, `cx`, `ag`) operate with `resumable = 1`. If an adapter is not resumable, every turn executes in a fresh generation.

### Generation Semantics (`session_generation`)

The session generation counter (`session_generation`) tracks distinct conversation lineages within a stream and peer:

- **Generation Stays Constant (`gen = 1`)**: Within a retained session, the generation remains constant (e.g. `1`) across turns as long as the caller continues on the same stream and peer with compatible options. Subsequent asks on that stream automatically reuse the warm session without bumping the generation.
- **Generation Bumps (`gen -> gen + 1`)**: PeerHub allocates a new generation (incrementing `session_generation` via `bridge_session_counters`) in any of the following circumstances:
  1. **Binding Change**: When the effective runtime binding changes. For example, in Antigravity (`ag`), switching between read-only and `--writable` changes the CLI execution mode (`--mode accept-edits`), modifying the binding and bumping the generation.
  2. **No Eligible Compatible Retained Session**: When a prior session was marked `LOST` (e.g. context loss or resumption rejection) or tombstoned, and no other compatible retained session is eligible in history, the next eligible turn on an unblocked stream allocates a new generation. (Note: an uncertain delivery blocks subsequent turns on the stream with `ask_blocked_uncertain` rather than automatically bumping generations, and recovery can select another compatible retained session if available.)
  3. **Explicit `--fresh`**: When the caller explicitly requests `--fresh`, forcing a new session generation.
  4. **Expiration or Tombstoning**: When the retained session exceeds 30 days or is pruned due to quota.
  5. **Workspace or Fingerprint Mismatch**: When the workspace lineage or adapter binary fingerprint differs from the retained session.
  6. **Context Delta Overflow**: When the catch-up delta exceeds the context window budget (`delta_too_large`).
