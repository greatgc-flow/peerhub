# PeerHub Guidance & Session Reference

Reference documentation for PeerHub CLI outcome status codes, recovery guidance, and session lifecycle states.

## Execution Result Statuses

The table below maps actual result statuses (`result["status"]` returned by `peerhub ask`) to CLI exit codes, associated guidance codes, and safe recovery actions derived from `RESULT_STATUS_REGISTRY`.

| Status | Exit Code | Guidance Code | Meaning | Safe Action |
|---|---|---|---|---|
| `abandoned` | 1 | `abandoned` | An operator closed a STARTED ask with a recorded cause. | Review the closure and workspace evidence before continuing. |
| `blocked_uncertain` | 1 | `ask_blocked_uncertain` | New request on this stream is blocked because an earlier record on the stream ended in an uncertain state. | Run `peerhub diag health --stream STREAM_ID` for the scoped preview of a stranded STARTED ask. |
| `cancelled` | 1 | `abandoned (operator closure)` | The queued prompt was cancelled before invocation. | Review the queue decision recorded against the abandoned ask. |
| `delivered` | 0 | (none) | Request executed successfully and terminal response was committed to the stream. | None required. Continue subsequent turns on the same stream to reuse the active session. |
| `denied_empty` | 1 | `ask_denied_empty` | Turn ended (certainty TERMINAL) with an empty response after the provider denied tool action(s); not a usable answer and task effects are unverified. | Treat the reply as unusable; for ag, denied_actions names the denied tools, not the path or command (causes: `peerhub explain ag-recipe`). Do not resume the stream: start a new stream with the needed content inlined via --query-file, and verify the workspace. |
| `failed_not_started` | 1 | `ask_prompt_too_large / ask_launch_failed / ask_delivery_failed` | Provider execution failed before starting (prompt limit, missing executable, OS spawn rejection or pre-spawn policy check). | For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id; otherwise inspect peer adapter availability and PATH configuration via `peerhub diag health`. |
| `incomplete` | 1 | `incomplete` | An API peer (ca, oa, ga) reply ended for a reason other than the token limit (for example a refusal); the ask is not delivered, and any text is in partial_response. | Read the reason in the error message; rephrase, or use another profile or peer, on a new stream. Do not count the partial text as a reply. |
| `not_executed` | 1 | `ask_refusal` | Provider explicitly refused execution before performing tool calls (e.g. quota exhausted, auth failure, invalid model). | Inspect quota pools and reset times via `peerhub diag quota` or verify profile configuration via `peerhub profile list`. |
| `pending_earlier_record` | 1 | `context-dependent` | Cycle processed an earlier record on the stream rather than this prompt. Meaning and guidance depend on processed_status (earlier may have delivered, refused, failed, or ended uncertain). | Inspect processed_status: if earlier delivered, retry this queued prompt with the same request-id, prompt, binding and selector; check quota/health if refused/failed; abandon stream if uncertain. |
| `recovered_terminal` | 0 | (none) | Prior idempotent execution or replayed terminal response recovered. | None required. Prior committed result recovered. |
| `session_unavailable` | 2 | `ask_selector_error` | Session selector or handle validation failed before invocation could begin. | List valid sessions via `peerhub session list` or pass `--fresh` to allocate a fresh session. |
| `truncated` | 1 | `truncated` | An API peer (ca, oa, ga) reply was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered, and the partial text is in partial_response. | Ask again on a new stream with a narrower question or a request for a shorter answer; a ca, oa or ga stream takes one ask only. |
| `uncertain` | 1 | `ask_uncertain` | Request started execution but ended without terminal certainty (timeout or abort). | Inspect stream health via `peerhub diag health --stream STREAM_ID`. Do not retry or pass `--fresh` on this stream; abandon stream. |

### `pending_earlier_record` Case Matrix

When `peerhub ask` processes an earlier record instead of the requested prompt, it returns `pending_earlier_record` with exit 1. This does not by itself mean earlier work remains unfinished or uncertain: `processed_status` reports what happened to that earlier record during this cycle. The requested prompt remains queued, except behind an uncertain earlier record, where a new request's prompt is not stored (`prompt_stored: false`). Guidance and safe recovery depend on that earlier outcome:

| Earlier `processed_status` | Guidance Code | Meaning | Safe Action |
|---|---|---|---|
| `delivered / recovered_terminal` | (none) | Earlier record delivered successfully; prompt was queued behind it and remains unexecuted in this cycle. | Retry peerhub ask on the same stream with the same request-id, prompt, binding and selector to advance the queued prompt; compatible retained sessions can be reused. |
| `not_executed` | `ask_refusal` | Earlier record was refused by the provider (quota, auth, invalid model). | Inspect quota via peerhub diag quota or verify profile configuration. |
| `failed_not_started` | `ask_prompt_too_large / ask_launch_failed / ask_delivery_failed` | Earlier record failed before execution started (prompt limit, missing executable or pre-spawn policy check). | For ask_prompt_too_large, split the prompt under the limit, or for an ag argv limit (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) use cc/cx on a separate stream, with a new request-id; otherwise inspect provider binary and PATH configuration via peerhub diag health. |
| `uncertain / blocked_uncertain` | `ask_blocked_uncertain` | Earlier record ended in an uncertain state, blocking further progress on this stream; a new request's prompt is not stored (prompt_stored: false). | Inspect the earlier ask via peerhub diag health --stream STREAM_ID and review its recovery action. |

## Guidance Registry & Outcome Codes

The table below is generated from the PeerHub guidance registry (`peerhub/cli/recovery.py`). A guidance code can cover several CLI exit codes; use the context lists below to interpret the actual process exit. Context-dependent explain JSON contains `exits` without a scalar `exit_code`.

| Outcome Code | Exit Code | Meaning | Safe Recovery Action | Avoid |
|---|---|---|---|---|
| `abandoned` | 1 | An operator closed the stranded ask and recorded the queue decision. | `peerhub monitor abandon --stream STREAM_ID --ask RECORD_ID` (Read the workspace evidence, queued prompts and any recorded closure) | Apply only after inspection, with --apply --cause TEXT and either --queue keep or --queue cancel. Closure never authorizes a retry of the abandoned delivery. |
| `account_invalid` | 1 | Account binding or launch validation failed before provider execution. | `peerhub account show --peer PEER_ID --show-root` (Inspect the binding and correct the reported validation problem) | Do not overwrite or reuse a binding for another login; bind a new peer and root. |
| `ask_blocked_uncertain` | 1 | New request on this stream is blocked because an earlier record on the stream ended in an uncertain state. | `peerhub diag health --stream STREAM_ID` (Inspect the blocked stream and review uncommitted evidence) | Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. For the stranded STARTED ask, review the closure preview before deciding how to continue. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds for new work (long reviews: 1800 or more). |
| `ask_cas_conflict` | 3 | A compare-and-swap revision check failed. | `peerhub diag health --stream STREAM_ID` (Inspect current stream state before retrying the original request) | Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first. |
| `ask_claim_held` | 1 | A concurrent ask operation or active lease currently holds the delivery claim for this peer and stream. | `peerhub diag health --stream STREAM_ID` (Inspect store connectivity and stream activity (note: diag health checks store and stream records, not active in-memory leases or claims)) | Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs. |
| `ask_delivery_failed` | 1 or 4 (context-dependent) | Adapter invocation failed before execution started or failed critically during delivery. | `peerhub diag health` (Inspect peer adapter status and diagnostic health) | Do not loop blind retries or pass --fresh without verifying adapter flags and availability. After a proven pre-spawn failure, retry unchanged binding with the same request-id; a corrected binding requires a new request-id and supersedes the failed request. Uncertain execution still requires stopping that stream. |
| `ask_denied_empty` | 1 | The turn ended with an empty response after the provider denied tool action(s); this is not a usable answer. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID` (Start a new stream and inline the needed content via --query-file (say "no tools"); do not resume this stream) | Do not resume this stream (a resumed turn may fabricate paths), and do not treat the empty response as a completed answer or assume the denied action ran. |
| `ask_downstream_unavailable` | 2 | The requested downstream stream is unavailable for this ask. | `peerhub diag health --stream STREAM_ID` (Inspect the predecessor and its suggested downstream stream) | Wait for an active or unverified predecessor before scheduling any downstream continuation. |
| `ask_idempotency_conflict` | 2 | An idempotency key was reused with conflicting request data. | `peerhub record read --stream STREAM_ID` (Inspect the original request and reuse its prompt, binding, and session selector for a retry) | Do not change request IDs to bypass a conflict or retry uncertain execution blindly. |
| `ask_launch_failed` | 1 | Provider CLI executable could not be found or failed to spawn before execution started. | `peerhub diag health` (Inspect peer adapter availability and PATH configuration) | Do not loop retries or pass --fresh until the provider CLI executable is installed and reachable on PATH. |
| `ask_not_found` | 1 | The ask ID does not exist in the selected store. | `peerhub monitor --snapshot` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `ask_prompt_too_large` | 1 | The prompt exceeds the provider inline byte limit; no provider process started. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --request-id NEW_REQUEST_ID` (split the prompt into parts under the limit (one ask each); for an ag argv limit (old agy or PEERHUB_AG_TRANSPORT=argv), send it to a stdin peer permitted by this workspace instead (1,000,000-byte maximum) on a separate stream, since a stream belongs to one peer; if the prompt itself is under the limit, catch-up history pushed it over, so start a new --stream; a changed prompt needs a new request-id) | Do not retry an unchanged over-limit prompt or reuse its request-id for a changed prompt. |
| `ask_refusal` | 1 | The provider explicitly refused execution before performing any tool calls (task outcome NOT_EXECUTED). | `peerhub diag quota` (Inspect provider quota pools and reset times) | Do not blindly retry the prompt with a new request ID without resolving the quota, auth, or model configuration issue. |
| `ask_schema_version_error` | 6 | The selected store uses an unsupported schema version. | `peerhub --version` (Check the installed version and use a PeerHub version compatible with this store) | Do not edit schema version metadata or downgrade the store to bypass this check. |
| `ask_selector_error` | 1 or 2 (context-dependent) | Session selector or handle validation failed before invocation could begin. | `peerhub session list` (List available valid sessions and check session handles) | Do not invent session handles, do not combine --fresh with --session, and do not retry without correcting the session selector. |
| `ask_stream_peer_mismatch` | 2 | The target stream is already bound to a different ask target peer. | `peerhub stream list` (Inspect existing streams and select or create a stream for this peer) | Do not mix multiple target peers on the same ask stream or force --fresh to override stream peer binding. |
| `ask_uncertain` | 1 | Request started execution on the peer adapter but ended without terminal certainty (e.g. timeout or abort). | `peerhub diag health --stream STREAM_ID` (Inspect stream health and check for uncommitted or partial activity) | Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims. Continuing work on this stream is blocked to prevent split-brain execution; start a new stream for subsequent work. If the ask used the default timeout, do not retry on the same stream; start a new stream with explicit --timeout-seconds (long reviews: 1800 or more). |
| `ask_unexpected_failure` | 1 or 2 (context-dependent) | An unclassified or unexpected error occurred during ask dispatch. | `peerhub diag health` (Inspect diagnostic evidence and stream state) | Do not retry destructive actions or invent unverified recovery commands. |
| `cas_conflict` | 3 | The offset revision changed before the update. | `peerhub offset get --peer PEER --stream STREAM` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `delivery_failed` | 1 | The command failed before returning a usable result. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `diag_unavailable` | 4 or 5 (context-dependent) | Diagnostic evidence is unavailable or incomplete. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `dispatch_excluded` | 2 | Owner policy excluded the resolved adapter kind before dispatch. | `peerhub diag --plan` (Choose an eligible peer) | Retrying another profile of the excluded peer applies the same exclusion. |
| `idempotency_conflict` | 2 | The request conflicts with an existing idempotency key. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `incomplete` | 1 | The reply of an API peer (ca, oa, ga) ended for a reason other than the token limit; the ask is not delivered. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE` (Read the reason, then rephrase or use another profile or peer on a new stream) | Do not count the partial text as a reply (for example as a vote), and do not ask again on the same stream. |
| `invalid_arguments` | 2 | The command arguments were rejected. | `peerhub guide` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `invalid_manifest` | 1 | Batch validation failed before any worker was launched. | `peerhub batch run tasks.json --batch-id BATCH_ID --max-parallel 1 --dry-run` (Correct the reported validation error and validate the manifest) | Do not change the batch identifier to bypass an uncertain earlier execution. |
| `invalid_web_grant` | 2 | The requested web grant was refused before launch. | `peerhub explain invalid_web_grant` (Omit --web for edits or API asks. For research, use --web without --writable on cx, cc or ag.) | Keep --web and --writable on separate asks. |
| `monitor_efficiency_unavailable` | 1 | The actor reference could not be resolved in the current monitor sample. | `peerhub monitor --snapshot --expand` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `peer_not_found` | 1 | The selected peer does not exist in this store, or ask was given a peer with no adapter (register it with --adapter). | `peerhub peer list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `profile_check_failed` | 1 | A model, effort, fallback or installed CLI version disagrees with the profile configuration. | `peerhub profile check --json` (Read the failing profile and evidence) | Keep the observed version and card evidence tied to a real check. |
| `profile_config_error` | 1 | The model profile configuration contains invalid TOML. Correct the models.toml syntax and retry. | `peerhub profile list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `quota_blocked` | 2 | The provider refused this profile's quota pool and its reset has not passed, so the ask was refused before any provider call. | `peerhub diag --plan` (Pick a profile on a pool that is not blocked, or read when this one resets) | Do not retry the same profile before the reset; it spends nothing but delays the work. |
| `request_rejected` | 2 | An ask to an API peer (ca, oa, ga) was refused before anything was stored or sent. | `peerhub explain PROFILE` (Correct the command named in the message: a ca/oa/ga profile or a valid --model, no --effort, no --writable, a new stream for a new ask) | Do not retry the same command unchanged; nothing was sent, so no provider work needs recovery. |
| `schema_version_error` | 6 | The selected store uses an unsupported schema version. | `peerhub guide` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `session_not_found` | 1 | The selected retained session does not exist. | `peerhub session list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `storage_busy` | 4 | The batch could not read a locked store to check dispatch policy. Retry after the lock clears. | `peerhub diag health` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `storage_corrupt` | 4 | The selected store could not complete a storage operation. | `peerhub diag integrity` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `store_missing` | 5 | The selected database does not exist. | `peerhub explain store-missing` (Pass --db PATH, set PEERHUB_DB, or run from the main checkout; see the store-missing lesson for the recipe) | Do not create a substitute store when you intend to use existing data. |
| `stream_heavy` | 2 | The ask would resume a session at or above its resumed-turn budget, so it was refused before any provider call. | `peerhub diag health --stream STREAM` (Read the session's verdict, resumed turns and drift) | Do not pass --allow-heavy by habit; it is for a short final follow-up on the same diff, and it is recorded. |
| `stream_not_found` | 1 | The selected stream does not exist in this store. | `peerhub stream list` (Inspect the reported state and correct the command or store selection) | Do not blindly replay provider work whose execution may already have begun. |
| `truncated` | 1 | The reply of an API peer (ca, oa, ga) was cut at its output limit (16,000 tokens for ca and oa; 32,000 for ga); the ask is not delivered. | `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE` (Ask again on a new stream with a narrower question or a request for a shorter answer, the text inlined) | Do not treat the cut text as a complete reply, and do not ask again on the same stream (it is refused: one ask per stream). |

### Detailed Recovery Advice by Outcome Code

#### `abandoned`

- **Exit Code**: 1
- **Meaning**: An operator closed the stranded ask and recorded the queue decision.
- **Why**: Execution started and its effects can be incomplete. The closure preserves that certainty and its cause.
- **Safe Recovery Actions**:
  1. `peerhub monitor abandon --stream STREAM_ID --ask RECORD_ID`: Read the workspace evidence, queued prompts and any recorded closure (Prerequisites: Use the prompt record ID from stream health.)
- **Avoid**: Apply only after inspection, with --apply --cause TEXT and either --queue keep or --queue cancel. Closure never authorizes a retry of the abandoned delivery.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `account_invalid`

- **Exit Code**: 1
- **Meaning**: Account binding or launch validation failed before provider execution.
- **Why**: The peer identity, immutable registry entry or protected root boundary is invalid.
- **Safe Recovery Actions**:
  1. `peerhub account show --peer PEER_ID --show-root`: Inspect the binding and correct the reported validation problem (Prerequisites: Use the intended peer and selected store.)
- **Avoid**: Do not overwrite or reuse a binding for another login; bind a new peer and root.
- **Documentation**: [docs/accounts.md](accounts.md)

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
- **Why**: Only one caller can execute an ask turn per peer and stream at a time to prevent concurrent dispatch races. Wait for the active turn to finish, or use a distinct --stream for genuinely separate parallel work. If your own earlier ask looked cut off because your tool stopped waiting, it may still be running: wait for the claim to end, then rerun the identical command with the same --request-id; a completed turn replays its stored reply; otherwise follow the returned uncertainty guidance (ask_uncertain or ask_blocked_uncertain) (lesson caller-timeout-claim-held).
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
- **Avoid**: Do not loop blind retries or pass --fresh without verifying adapter flags and availability. After a proven pre-spawn failure, retry unchanged binding with the same request-id; a corrected binding requires a new request-id and supersedes the failed request. Uncertain execution still requires stopping that stream.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_denied_empty`

- **Exit Code**: 1
- **Meaning**: The turn ended with an empty response after the provider denied tool action(s); this is not a usable answer.
- **Why**: The provider denied tool action(s) (headless cannot prompt), so the turn can end with no reply text. Task effects are unverified. For ag, denied_actions reports only the tool names (for example command or read_file): the path or command of a denied action is intentionally not read, because a command line can hold secrets, so PeerHub cannot show it. For cc, each entry is `Tool: detail`, or just `Tool` when the detail is absent; secrets are redacted before the detail is cut to 120 characters, and `...[truncated]` is appended when it is cut. For ag, find the cause with the order of causes in `peerhub explain ag-recipe`: the files named in the prompt, a -w outside trustedWorkspaces, binary or huge files, allow-list scope, quota.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID`: Start a new stream and inline the needed content via --query-file (say "no tools"); do not resume this stream (Prerequisites: Put the content the task needs into the query file; one task per ask; check the workspace for partial effects first.)
- **Avoid**: Do not resume this stream (a resumed turn may fabricate paths), and do not treat the empty response as a completed answer or assume the denied action ran.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `ask_downstream_unavailable`

- **Exit Code**: 2
- **Meaning**: The requested downstream stream is unavailable for this ask.
- **Why**: The predecessor lacks a stopped, blocked or tainted invocation, or the child name is occupied or reserved.
- **Safe Recovery Actions**:
  1. `peerhub diag health --stream STREAM_ID`: Inspect the predecessor and its suggested downstream stream (Prerequisites: Use the same store and name the predecessor.)
- **Avoid**: Wait for an active or unverified predecessor before scheduling any downstream continuation.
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
- **Why**: Every provider has a 1,000,000-byte inline maximum and receives the prompt on stdin. Only ag on the argv transport (an agy without stream-json input, or PEERHUB_AG_TRANSPORT=argv) has a lower limit: 30,000 bytes on Windows, 120,000 bytes on POSIX. The byte count includes injected catch-up history.
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --request-id NEW_REQUEST_ID`: split the prompt into parts under the limit (one ask each); for an ag argv limit (old agy or PEERHUB_AG_TRANSPORT=argv), send it to a stdin peer permitted by this workspace instead (1,000,000-byte maximum) on a separate stream, since a stream belongs to one peer; if the prompt itself is under the limit, catch-up history pushed it over, so start a new --stream; a changed prompt needs a new request-id (Prerequisites: Use the byte count and limit in the error detail; switching providers does not help above the shared 1,000,000-byte maximum.)
- **Avoid**: Do not retry an unchanged over-limit prompt or reuse its request-id for a changed prompt.
- **Documentation**: [docs/adapters/ag.md](adapters/ag.md)

#### `ask_refusal`

- **Exit Code**: 1
- **Meaning**: The provider explicitly refused execution before performing any tool calls (task outcome NOT_EXECUTED).
- **Why**: The provider reported quota exhaustion, invalid model selection, authentication failure, or another refusal before start.
- **Safe Recovery Actions**:
  1. `peerhub diag quota`: Inspect provider quota pools and reset times (Prerequisites: None.)
  2. `peerhub profile list`: Review available model profiles and configured bindings (Prerequisites: None.)
- **Avoid**: Do not blindly retry the prompt with a new request ID without resolving the quota, auth, or model configuration issue.
- **Documentation**: [docs/adapters/README.md](adapters/README.md)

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

- **Exit Codes** (context-dependent):
  - `1`: Unhandled exception or unexpected runtime error during ask dispatch.
  - `2`: Invalid CLI arguments or unrecognized ask options (ValueError other than selector/session errors and an unregistered peer).
- **Meaning**: An unclassified or unexpected error occurred during ask dispatch.
- **Why**: An unhandled exception or internal error interrupted the ask command.
- **Safe Recovery Actions**:
  1. `peerhub diag health`: Inspect diagnostic evidence and stream state (Prerequisites: None.)
- **Avoid**: Do not retry destructive actions or invent unverified recovery commands.
- **Documentation**: [docs/remote-ask.md](remote-ask.md)

#### `cas_conflict`

- **Exit Code**: 3
- **Meaning**: The offset revision changed before the update.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub offset get --peer PEER --stream STREAM`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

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
  - `4`: Diagnostic evidence is unavailable or incomplete.
  - `5`: Diagnostic evidence is unavailable or incomplete.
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
- **Avoid**: Retrying another profile of the excluded peer applies the same exclusion.
- **Documentation**: [docs/config-hierarchy.md#dispatch-exclusions](config-hierarchy.md#dispatch-exclusions)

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
- **Meaning**: The reply of an API peer (ca, oa, ga) ended for a reason other than the token limit; the ask is not delivered.
- **Why**: The provider ended the reply without completing it (for example ca stop_reason refusal, an oa status other than completed, or a ga finishReason other than STOP or a blocked prompt). The call may have incurred a charge. The error names the reason, and any text is kept in partial_response (--json).
- **Safe Recovery Actions**:
  1. `peerhub ask PEER_ID --query-file CONTENT_FILE --stream NEW_STREAM_ID --profile PROFILE`: Read the reason, then rephrase or use another profile or peer on a new stream (Prerequisites: A ca, oa or ga stream takes one ask only.)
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

#### `invalid_web_grant`

- **Exit Code**: 2
- **Meaning**: The requested web grant was refused before launch.
- **Why**: Web tools are available only for read-only asks to CLI peers that support the grant.
- **Safe Recovery Actions**:
  1. `peerhub explain invalid_web_grant`: Omit --web for edits or API asks. For research, use --web without --writable on cx, cc or ag. (Prerequisites: None.)
- **Avoid**: Keep --web and --writable on separate asks.
- **Documentation**: [docs/permissions.md](permissions.md)

#### `monitor_efficiency_unavailable`

- **Exit Code**: 1
- **Meaning**: The actor reference could not be resolved in the current monitor sample.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub monitor --snapshot --expand`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `peer_not_found`

- **Exit Code**: 1
- **Meaning**: The selected peer does not exist in this store, or ask was given a peer with no adapter (register it with --adapter).
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub peer list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `profile_check_failed`

- **Exit Code**: 1
- **Meaning**: A model, effort, fallback or installed CLI version disagrees with the profile configuration.
- **Why**: The effective binding or the packaged observed version disagrees with the check's evidence.
- **Safe Recovery Actions**:
  1. `peerhub profile check --json`: Read the failing profile and evidence (Prerequisites: Run from the workspace whose profile configuration you want to check.)
- **Avoid**: Keep the observed version and card evidence tied to a real check.
- **Documentation**: [docs/model-profiles/README.md#profile-change-checklist](model-profiles/README.md#profile-change-checklist)

#### `profile_config_error`

- **Exit Code**: 1
- **Meaning**: The model profile configuration contains invalid TOML. Correct the models.toml syntax and retry.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub profile list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `quota_blocked`

- **Exit Code**: 2
- **Meaning**: The provider refused this profile's quota pool and its reset has not passed, so the ask was refused before any provider call.
- **Why**: A provider quota refusal (`Individual quota reached (Resets in 50m)`) is recorded as a zero-remaining reading of the pool until its reset; every ask sent there before the reset would be refused again. Nothing was stored or started.
- **Safe Recovery Actions**:
  1. `peerhub diag --plan`: Pick a profile on a pool that is not blocked, or read when this one resets (Prerequisites: None.)
  2. `peerhub observation refresh --peers PEER`: Read the pool again; a newer probe reading replaces the refusal (Prerequisites: The provider's quota probe works for the peer.)
- **Avoid**: Do not retry the same profile before the reset; it spends nothing but delays the work.
- **Documentation**: [docs/commands.md#ask](commands.md#ask)

#### `request_rejected`

- **Exit Code**: 2
- **Meaning**: An ask to an API peer (ca, oa, ga) was refused before anything was stored or sent.
- **Why**: ca, oa and ga take a model that matches their pattern (from --profile or --model), no --effort and no --writable, and one ask per stream; this request broke one of those rules. The message names the rule.
- **Safe Recovery Actions**:
  1. `peerhub explain PROFILE`: Correct the command named in the message: a ca/oa/ga profile or a valid --model, no --effort, no --writable, a new stream for a new ask (Prerequisites: PROFILE is ca.standard, ca.effort, ca.deepthink, oa.standard, oa.effort, oa.deepthink, ga.standard or ga.effort.)
- **Avoid**: Do not retry the same command unchanged; nothing was sent, so no provider work needs recovery.
- **Documentation**: [docs/adapters/README.md](adapters/README.md)

#### `schema_version_error`

- **Exit Code**: 6
- **Meaning**: The selected store uses an unsupported schema version.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub guide`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `session_not_found`

- **Exit Code**: 1
- **Meaning**: The selected retained session does not exist.
- **Why**: The selected store, command arguments or persisted state did not satisfy the operation's requirements.
- **Safe Recovery Actions**:
  1. `peerhub session list`: Inspect the reported state and correct the command or store selection (Prerequisites: Use the intended store and inspect uncertain effects before retrying.)
- **Avoid**: Do not blindly replay provider work whose execution may already have begun.
- **Documentation**: [docs/config-hierarchy.md](config-hierarchy.md)

#### `storage_busy`

- **Exit Code**: 4
- **Meaning**: The batch could not read a locked store to check dispatch policy. Retry after the lock clears.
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
