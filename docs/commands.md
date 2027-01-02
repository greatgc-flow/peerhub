# PeerHub commands

Use `peerhub COMMAND --help` for the current flags and defaults. Put the global `--db PATH` before the command. See [store selection](config-hierarchy.md#store).

## Temp folders

| Command | Purpose |
| --- | --- |
| `temp` | List matching temporary names. Use `--json` for machine-readable output. |

`peerhub temp [--json]` lists names that match PeerHub's temp prefixes in the current candidate folders. It reports size, age, and scan state without selecting a store. The scan is bounded by 200,000 directory records and a cooperative 30-second limit. Text groups entries beneath their roots and states why each skipped root was not searched. Entries there, if any, are not listed or counted. JSON reports these roots in `roots_skipped` with their paths and state codes. Totals cover the searched roots: a skipped root does not make them lower bounds, a root left unfinished by a limit does. A partial entry makes its label total a lower bound. Text marks these totals with `>=` and JSON sets `complete: false`. Exit 0 includes partial listings. Exit 4 means candidates were found but none opened for enumeration.

Listed by name only: a name does not prove PeerHub made it or that it is unused. Nothing was removed.

See `peerhub temp --help` for the locations outside the search and the limits of detecting network mounts.
If the ag probe's temporary home or denial-test directory is under a searched root, it appears with the `ag` label.

## Launch option checks

| Command | Purpose |
| --- | --- |
| `probe` | Verify selected provider CLI launch options. |

`peerhub probe --live --only PEER.OPTION` runs a live provider CLI check and can spend quota. Repeat
`--only` to select multiple checks. The command uses the PeerHub config home and needs no store.
Set `--ag-workspace` to the trusted parent for disposable ag workspaces. It defaults to the current directory.
With `--json`, stdout contains one object with a `checks` array. Each distinct selected check has a row with
`name`, `status` (`PASS`, `FAIL`, or `INCONCLUSIVE`), `evidence`, and `saved` (whether that result was persisted).
With only `ag.read_only_tools` selected, repeat `--clear-breach ID` for each active record to clear and supply
`--reason`. A complete PASS saves the clears. A plain check stops before launch when a breach applies.
The JSON row includes `command` when the probe can provide a clear command. A saved PASS exits 1 when an
applicable breach remains. See the [ag recovery procedure](adapters/ag.md#read-only-probe-pass).
Read progress and diagnostic messages from stderr. A check can pass while a save error makes the command exit 2.
See [launch option verification](adapters/cli-options.md#lead-verification) for the checks and exit codes.

## Status line

| Command | Purpose |
| --- | --- |
| `statusline` | Print Claude Code session, host and quota rows or manage the installation. See [statusline](statusline.md). |
| `statusline install` | Add `statusLine` to Claude Code's user settings, with an optional `--max-lines` for quota rows. |
| `statusline uninstall` | Remove `peerhub statusline` from the user-level Claude `settings.json`. |
| `statusline status` | Show user-level `statusLine` state and any project overrides. |

## Refused lookups and busy stores

- An ID that does not exist is an error: `[stream_not_found]` or `[peer_not_found]`, exit 1. With `--json`, `followup list`, `record read`, `record append`, `offset` and `stream create` print `{"status": "NOT_FOUND", "error": {"code": ..., "message": ...}}` on stdout. A list filter such as `session list --stream` stays empty.
- Without `--json`, a refused `result` or `diag health --stream` lookup writes only to stderr. Reports whose status is the answer (`update --plan`, `diag quota`) keep stdout, and `show ask` always answers in JSON.
- An argument the parser rejects names the `--help` of the command.
- A locked or changing store is `storage_busy` (exit 4); sidecar files that stay are `store_unsettled` (exit 4); `storage_corrupt` means a read failed. `run work` and the report sections of `diag` and `monitor` keep their own per-row statuses, and `store retarget` answers a lock with `store_retarget_failed`.

## Core primitives

The [Core contract](m1_spec/01_M1/CORE_CONTRACT.md) defines the data model. Try the [Core recipe](#core-recipe) without contacting a provider.

| Command | Purpose |
|---|---|
| `peer` | Manage peer identities. |
| `peer register` | Register `--peer ID` with an optional `--adapter ADAPTER`. |
| `peer get` | Read the identity named by `--peer ID`. |
| `peer show` | Alias of `peer get`. |
| `peer list` | Page through peers with `--limit` and `--cursor`. |
| `stream` | Manage ordered streams. |
| `stream create` | Create `--stream ID` with optional `--members PEER ...`. |
| `stream show` | Read the stream named by `--stream ID`. |
| `stream list` | Page through streams with `--limit` and `--cursor`. |
| `record` | Work with immutable entries. |
| `record append` | Append a record to a stream. |
| `record read` | Read from `--stream ID` using `--after POSITION` and `--limit N`. An unknown stream is `stream_not_found`. |
| `offset` | Inspect or advance a peer's progress. |
| `offset get` | Read the position and revision for `--peer ID --stream STREAM`. |
| `offset advance` | Set `--position N` for `--peer ID --stream STREAM` using `--revision REV`. |

### Core recipe

These commands create a `core-demo` Stream in `.peerhub/core.db` without calling a provider.

```powershell
peerhub --db .peerhub/core.db peer register --peer reader --name "Demo reader"
peerhub --db .peerhub/core.db stream create --stream core-demo --members reader
peerhub --db .peerhub/core.db record append --stream core-demo --author-peer reader --kind message --body '"Hello"' --idempotency-key core-demo-001 --created-at 2026-10-10T00:00:00Z
peerhub --db .peerhub/core.db record read --stream core-demo --after 0 --limit 10
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
peerhub --db .peerhub/core.db offset advance --peer reader --stream core-demo --position 1 --revision 1
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
```

On an existing Stream, advance to the position you actually read and pass the
revision returned by `offset get` as the compare-and-swap guard.
Keep the same body, timestamp, and idempotency key when retrying an append.

## Ask

| Command | Purpose |
|---|---|
| `ask` | Send a prompt to a peer or preview it with `--dry-run`. |
| `show` | Look up retained job evidence in the selected store. |
| `show ask` | Read a verified reply or check whether a scoped prompt is held with `show ask PROMPT_ID --full`. |
| `result` | Read a verified ask result by prompt ID, reply ID, `STREAM@POSITION` or run ID. Use `--full` for the reply and `--json` for attempt usage when recorded. |
| `download` | Show the files a verified reply lists; with `--to DIR --host HOST[,HOST]` save them in a new folder (Windows). |
| `review` | Inspect framed scoring reviews. |
| `review summary` | Print verdicts, scores, finding counts and available reviewed SHAs for UTF-8 review files in input order. Use `--json` for an array of summaries and `--expect-sha SHA` to verify each review against the expected head. |
| `outcome` | Record whether an ask was accepted, rejected, or retried. |

Use `peerhub review summary --expect-sha SHA PATH [PATH ...]` with the current
full PR head SHA. Each review must end its report body with an unindented
`Reviewed-SHA: SHA` line immediately before `END REPORT`. The comparison ignores
hexadecimal case and requires the entire value to match. A missing or different
SHA yields exit 2, a reason on stderr, and no summaries, including with `--json`.
The SHA check is optional for historical and non-commit reviews.

`peerhub ask PEER "prompt"` accepts positional text or UTF-8 files supplied with `--query-file PATH`, `--prompt-file`, `--brief-file` or `--delta-file`. Repeat or mix these options to join files in command-line order with one blank line between them. When the last file is eligible, the monitor uses it for its prompt link. Use `--dry-run` to inspect the resolved ask without writing or contacting a provider; read-only CLI asks still refuse with `read_only_workspace_contains_store` when any checked workspace root (`-w`, default current directory, `--add-dir`, or an ancestor `.git` entry/repo root) overlaps a store-owned path (the database file, its `.peerhub` directory, scratch directory, or quota refresh lock).

```powershell
peerhub ask <peer> --query-file NOW.md --query-file task.md --writable --stream handoff --request-id handoff-1
```

- **Profiles.** Use a qualified `--profile PEER.NAME` to choose a [configured profile](config-hierarchy.md#model-profiles). `--model` and `--effort` override the binding. See [batch planning](batch.md) for choosing a tier and [API peers](api-credits.md) for provider-specific constraints.
- **Research.** Use [`--web`](permissions.md#web-access) to grant web tools for one read-only CLI ask. Repeat the grant on any turn that needs those tools.
- **Streams and retries.** Choose a dedicated `--stream` for each new task and target one peer per stream. CLI peers default to `peer:<id>:chat`; API peers default to `peer:<id>:<request-id>`. Leave `--stream` out to select that default; scripts that pass an explicit blank value now get a usage error. Join a shell variable to the option (`--stream="$NAME"`) so an empty value stays attached for validation. Use a new `--request-id` for each new ask and reuse it for retries of the same ask. A changed prompt, binding or session selector can conflict. An uncertain execution blocks the stream pending reconciliation. Check `peerhub diag running` in the same store and inspect stream health before new work; replay a settled result with the same request ID. Use a new stream only for genuinely separate work after the old ask stopped. A settled Codex ask can replay across packaged model or effort changes for the same profile and execution scope.
- **Unstarted prompts.** An ask runs only its own prompt. A prompt whose ask stopped before the provider started (`failed_not_started`, `paused`, `deferred`, `session_unavailable`, `pending_earlier_record` or a killed process) is kept only until another ask arrives on the stream. That ask closes it without a provider call, prints one stderr line with its record and request ID (`--json` also lists `closed_unstarted`) and runs its own prompt. The closed request ID then returns `failed_not_started`, so send that prompt again with a new one, with two exceptions. A queued follow-up batch's prompt is not sent as a new ask (see `followup list`), and a detached run's prompt is checked with its run first; the closing message says which. To run the stored record instead, retry the same request ID before another ask. A paused stream closes nothing; the first ask after the resume does. An ask never runs another ask's attempt: behind a failed retry of an uncertain ask it returns `pending_earlier_record` (`processed_status: blocked_uncertain`) with its prompt queued. The ways on are a retry of that request ID or a new stream; `control.cancel` does not release a turn that may have run, and it blocks the retry too. A prompt added with `record append` under an `ask:` idempotency key counts as an ask's and is closed the same way; any other appended record is not closed, and the next ask delivers it.
- **Dry run on a stream with earlier work.** `--dry-run` answers what the ask would answer now and writes nothing. A clear preview exits 0. A refusal exits 1 with the ask's `status` and `processed_status`: the stream is paused or cancelled, an earlier turn is uncertain, or a stored result would be settled first. A claimed stream arrives as the `ask_claim_held` error, as from the ask. `processed_status: would_run_earlier` comes only from a preview: the ask would settle or run a record without an `ask:` key first, and the message says what to send. `replay: true` means the ask would return this request's stored result and run nothing. The preview cannot know later changes or how an earlier record ends, and it releases no dead claim holder or finished job, so it may refuse where the ask goes on. To check only the options, use a new `--stream`.
- **Sessions.** CLI peers reuse the latest compatible retained session for the peer and stream or start fresh with bounded catch-up. Use `--fresh` to force a new generation with catch-up, or `--session HANDLE` to select exactly one retained session. See the [retained session contract](implementation/RETAINED_SESSIONS.md) for compatibility, replay and receipts.
- **One writable folder.** On Windows, `--writable --exclusive-writable-root DIR` lets cx write only in DIR, and `peerhub ask PEER --capabilities --json` says whether a peer has the option. See [the cx limits](adapters/cx.md#one-writable-folder).
- **Read-only input folder.** On Windows, `--writable --read-dir DIR` adds Claude Code file-tool rules for an input folder outside the workspace, subject to managed policy: read allowed, edits refused (scripts are not limited); see [the cc promise and its limits](adapters/cc.md#read-only-input-folder).
- **Execution.** `--workspace` (or `-w`) sets the provider's working directory. `--writable` is off by default. A read-only `ag` ask runs in agy's plan mode (#512). Repeat `--add-dir DIR` for additional existing workspace roots on cc, ag or cx asks. Under `--writable`, eligible roots enter the provider's writable scope, subject to provider policy/deny rules and filesystem permissions: cc passes `--add-dir` with `--permission-mode acceptEdits`, ag passes `--add-dir` with `--mode accept-edits`, and cx passes `--add-dir` on fresh turns or `sandbox_workspace_write.writable_roots` on resumes (on Windows, cx drops roots under `PEERHUB_TEST_SCRATCH`). Without `--writable`, added roots stay read-only (cc and ag pass `--add-dir` in read-only mode; cx lists the roots as inputs and verifies their contents under the existing read-only grant). On Windows, `peerhub sandbox grant-read DIR` can grant access to a venv base interpreter directory. The prompt record lists the roots as `add_dirs` and the session binding includes them (#517). A writable native ask reports `workspace_changes` in JSON (`status`, `count`, `files` with `path` and `change`, `head_changed`, `partial`, `summary`) and a `changed:` line on stderr: the Git differences observed in its workspace, not their author; a replay with the same request ID reports `unavailable` (#515). Every cc, cx and ag delivery process gets `PEERHUB_PEER` (its CLI kind) and `PEERHUB_STREAM`, so project hooks can tell it from the owner's session; version, help, transport and quota probes do not (#514). CLI ask JSON carries the selected `launch_options` when delivery evidence exists. See [adapter limits](adapters/peer-cli-reference.md#sandbox-and-event-limits). See [guidance](guidance-reference.md#ask_uncertain) before retrying after a timeout. `--max-output-bytes` defaults to 1,000,000. `--author-peer` sets the recorded prompt author.
- **Queued follow-ups.** `--deliver-followups` sends this caller's [queued follow-ups](#follow-up-queue) for the stream as one more turn after a successful one, with the same options (a read-only ask's follow-up is read-only). It spends quota only when something is queued, and only one batch (up to 32 entries and 64 KiB) per ask. The first reply is printed first; then one `FOLLOWUP-RESULT` line reports `delivered`, `unsettled`, `held`, `busy`, `refused`, `skipped` or `error`, with a `next` command that reads the follow-up reply after a delivery and lists the queue otherwise. The follow-up never changes the exit code. It gets the time left of the ask's total and is skipped (`time_limit`) below 600 s or half the total, whichever is less. Resource admission can add up to 120 s per turn outside that limit, so allow 240 s more in the calling tool's own limit. It is also skipped for a no-tools review, a vote, an entry queued behind a turn under another binding, another peer's entry and a failed ask. The flag cannot be combined with `--json`, `--final-only`, `--receipt-only`, `--quiet`, `--dry-run` or `--host-check`, and needs a session or owner token.
- **Waiting.** Set `PEERHUB_TERMINAL_MARKER=1` for a background ask whose human log needs a final `DONE` or `STOP` line on stderr. An ask waits for the peer to finish and prints one line with the job ID, status, and stored reply locator (`STREAM@POSITION`) or failure class. Use `--verbose` for the reply text and session line. The [timeout policy](config-hierarchy.md#ask-timeouts) sets total and silence limits by task class. Override them with `--timeout-seconds` or `--silence-timeout-seconds` (positive seconds or `off`). The receipt shows `timeout_policy`, and `timeout_event` records the trigger and termination evidence when available. For an ask you detach, have the wrapper [record that it ended](collaboration.md#a-detached-ask-learn-that-it-ended). After losing the caller, follow the [interrupted ask procedure](monitor.md#recover-an-interrupted-ask).
- **Downstream streams.** For a blocked or tainted stream whose invocation has stopped, `diag health --stream OLD` shows an unused `OLD~N` with `N` starting at 2. Use `ask PEER PROMPT --downstream-of OLD --stream OLD~N --fresh --request-id NEW_ID` to start an independent stream and record its predecessor. For a dash-leading stream, use `--downstream-of=-OLD` or `--stream=-OLD~N`. A live or unverified invocation sends the caller to `diag running`.
- **Receipt.** `ask --verbose` prints a receipt to stderr on a terminal unless `PEERHUB_NO_RECEIPT=1`. Use `--json` for fields such as `requested_record_id`, `session` and `error`. Follow the [marking rule](feedback-loop.md#the-loop). The receipt's `mark if unusable:` part and `outcome_command` in `--json` give the command `peerhub outcome <id> <rejected|retried>`. Explicit `accepted` marks are also recorded. `--class C` (vote, review, lookup, plan, implement, other) records the kind of work so `profile stats --class C` compares like with like. A resume of a session at or above its resumed-turn budget (`[stream_budget] resumed_turns`, default 12) is refused before any provider call with `stream_heavy`; start fresh with a handoff, or pass `--allow-heavy` (recorded). When a provider refuses for quota with a relative reset (`Resets in 50m`), the ask records a zero-remaining reading of the profile's shortest covering pool; until the reset or a newer probe reading, an ask to a profile on that pool is refused before any provider call with `quota_blocked` (exit 2; pick another pool from `diag --plan`). A new ask on a stream whose earlier turn is uncertain returns `pending_earlier_record` (`processed_status: blocked_uncertain`, `prompt_stored: false`) and stores no prompt. The turn that reaches the budget reports `stream_budget` in JSON and a notice with `--verbose`. With `--writable`, `--expect-paths GLOB` (repeatable, shell-style, `*` also crosses `/`) checks changed files outside the globs, including both ends of a rename. Observed breaches appear as `breach=N` in the summary, a notice with `--verbose`, or `scope_breach` in JSON. A replay reports `unavailable` in JSON.
- **Final result.** Add `--final-only` to print one compact JSON object when the ask finishes, with `response`, `status`, `requested_record_id` and the `session` handle (plus `response_output_cause` when no reply could be delivered, and `response_output_code` when the reply file could not be written). Unavailable values are null. This mode skips live reply output and the terminal receipt. Warnings and recovery hints still go to stderr. It takes precedence over `--json` and requires an executing ask.
- **Compact receipt.** `--quiet` prints one `ASK-RESULT` line followed by the settled reply when available. `--response-out FILE` writes the reply as UTF-8 to that file and prints only the receipt in text mode. Failed asks without replies omit `out`. When the file cannot be written (`cause=write_error`), `response_output_code` names the error as a short code such as `winerror_32` or `errno_13`, here and in `--json` and `--final-only` output; the delivery's `reason` is not changed and an earlier file stays as it was. The system's own message, which can contain paths, is in `response_output_error` of `--json`. On Windows, a replace of the reply file that fails with error 5 or 32 is tried again, with no new attempt after two seconds. The receipt includes `rc`, `state`, `class`, `peer`, `started_at` (when this call started, UTC), `ms`, `chars` and `changed` (`?` when unobserved). `ask`, `request`, `profile`, `stream`, `pool`, `reset_in`, `resets_at`, `held_by`, `outside`, `denied`, `denied_outside_roots`, `scratch_unavailable`, `transport` and `next` appear when available. `denied_outside_roots` (cc) repeats the `denied` entries whose file path certainly lies outside `-w`, every `--add-dir` and the ask's scratch; it says where the path is, not why it was refused, and shell commands and search patterns are never classified. `scratch_unavailable` gives the reason a writable Windows cx ask had no test scratch. Values containing spaces or special characters use JSON string quoting. `--json` emits one JSON object with the reply, the original error evidence, dispatch notices in `stderr`, and for an executed ask `started_at` and `ms` of this call (a replay shows its own). It carries the same facts as `denied_outside_roots` and `test_scratch`; batch rows carry `test_scratch` only. Outcome classes include `quota`, `tool_denied`, `claim_held`, `transport`, `timeout` and `empty_response`.
- **Failure details.** CLI errors and failed asks that already carry an error or have certainty `NOT_STARTED` include `error.code`, `error.message` and `error.next` in `--json` and `--final-only`. Other outcomes keep their existing fields, including incomplete replies without a delivery error. The latter also includes `reason` when set. The `next` text matches the recovery hint on stderr. A refused read-only baseline reports the reason `read_only_baseline_partial` and guidance `ask_read_only_refused`. A reply withheld after the workspace check reports guidance `ask_reply_withheld`. For those errors, `--receipt-only` rows include the reason and may include `message` (up to 400 characters) and `next` (up to 200 characters). To fit 1,000 bytes, the receipt shortens the message first. If fewer than 120 message characters would fit with the hint, it omits the hint and keeps as much of the message as possible.
- **Workspace evidence when a reply is missing.** If a writable native ask may have run and ended without a reply, inspect the workspace before starting new work. The `changed:` line lists up to five observed paths relative to the Git root and reports a moved HEAD or incomplete coverage. A scoped zero covers Git's scan in `-w`. Ignored files and other folders are outside that scan. Missing HEAD, incomplete evidence or a writable added root that resolves outside `-w` prevents a scoped zero. With `--host-check-retries`, the result includes workspace evidence from every turn that started. A missing comparison marks the merged result partial and preserves any observed edits. A settled replay runs no new comparison. In JSON, `workspace_changes.count` can be null or absent when no turn was compared. Default, verbose, final-only and receipt-only output put the line on stderr. Full JSON carries it in `stderr` alongside `workspace_changes` and its `comparison_complete` flag when a comparison was saved. The receipt row's `workspace` is `changed`, `none_seen` or `unknown`. Compact output reports the observed file count as `changed=N` or shows `changed=?` when unavailable.
- **Local SQLite failures.** Ask diagnostics include the extended SQLite code and name when SQLite supplies them, the selected store, and a send state of `not_sent`, `sent` or `unknown`. With `--json` or `--final-only` these fields appear under `error.storage`. An exception during dispatch can leave the send state `unknown`.
- **Incomplete reply.** An attributed ask whose reply fails proof exits 1 with `class=response_output_failed` and `cause=reply_incomplete`. The default summary and `--quiet` include `reply_issue` on the result line. Text modes explain the issue and list any recorded unknown names on stderr. The default summary and `--verbose` print the next step on stderr, and `--quiet` includes it as `next=` on the result line. `--json` and `--final-only` carry `response_output_error`, `reply_issue`, any `unknown_event_types` and `next_action`. `--receipt-only` keeps the code, the prompt ID in `evidence_ref` and `next_action` within its 1,000-byte limit. For `non_json_output`, fix the stdout wrapper first (`fix_stdout_wrapper`). Other incomplete replies use `resume_report_only`. See `peerhub explain reply_incomplete`. When unknown CX items start and parsing fails without a completed item, their names are included in the parse error available through `ask` and `result`.
- **Codex sandbox startup failure.** An ask with reason `cx_sandbox_start_failed` exits 1 and carries `worker_exit.exit_code=0`. A verified read-only workspace settles as `incomplete`. Full JSON carries the sanitized `partial_response`, and the default summary and verbose mode show it on stderr. Exact request replay returns the saved result and the stream accepts later asks. A writable ask stays `uncertain`, holds the stream and preserves no partial reply. Verbose stdout can contain provisional text before a failure. Check the ask exit code and stderr for the final outcome. The `response` in `--final-only` and full JSON, and the file written by `--response-out`, require delivered success. The 1,000-byte receipt prioritizes status, reason, `next_action=inspect_output`, the full cause-specific `next` advice and any `evidence_ref`. See `peerhub explain cx_sandbox_start_failed`.
- **Pre-dispatch warnings.** Ask prints warnings about inlined queries over 64 KB, Python site imports, an unreadable `.venv` base interpreter, paths outside readable roots, nested Git repositories and stale pool readings on stderr before dispatch. With `--quiet` or `--response-out` it does not print them, except with `--final-only`. The `stderr` field of `--json` output always holds them; `--final-only` and `--receipt-only` output has no such field.
- **Receipt only.** `--receipt-only` prints one compact JSON object with status, scope, review verdict, score, report and an exact stored reply locator when available. It requires execution and is exclusive with other output options. For review and vote classes, ask the peer to return `VERDICT: AGREE` or `VERDICT: OBJECT`, then `SCORE: N/100`, `REPORT`, the report body and `END REPORT`, each on its own line. When `inspect` is true, check the stored evidence before using the result. Run `peerhub result ID --full` in the same store. Use `rows[0].response_record_id` or, if absent, `rows[0].evidence_ref` (the retained prompt ID). Review scores and report bodies are omitted when `inspect` is true.
- **Role files.** Use `--role-file PATH` with one or more `--query-file PATH` arguments. PeerHub inserts the resolved CLI adapter's tools advice between the role and task. Put the explicit grant in the brief and reserve the `TOOLS:` header for PeerHub. Name the delivery path in the brief as an absolute path. When a writable ask has its own temp folder, PeerHub also tells the turn that requested files go where the brief says, otherwise into the workspace, and that the temp folder is for disposable files.
- **Retrieve a reply.** Run `peerhub --db DB result ID --full` in the original store and matching caller/workspace generation (where `ID` is the prompt ID, reply ID, `STREAM@POSITION` or run ID). By default `result` prints a summary. Pass `--full` for the reply body (or `--json --full` for structured output with `response` and attempt usage). A held prompt or run lookup exits 3, while an unverified reply ID returns `unknown_id` (exit 1). Held delivery JSON includes `reply_issue`, and text output explains it. Exact replay of a linked historical reply with legacy `unverified` proof can display it with a warning in verbose text, `--final-only` or `--json`. An `incomplete` reply stays withheld on replay. For low-level inspection of raw stream records, `peerhub --db DB record read --stream ID --after N --limit 1 --json` remains available.
- **Detached run results.** A run's receipt must match its reserved invocation, generated request key, stream, workspace generation, and submitted peer and prompt. If that binding is unproven, the hold shows only the run ID, stream and state. Historical runs may lack enough retained intent or bridge evidence to verify that binding, even when a reply was saved. The worker caller and complete reply must also be verified before the reply is shown.
  Use the prompt ID or `STREAM@POSITION` to see the recorded cause of an ask that belongs to you; without caller evidence the lookup gives `unknown_id`. For those lookups, a held result reports `certainty` (`not_started`, `started` or `unknown`), the stored `reason` and bounded `error` text, and any `next_action`. Missing reason, error and action are `null` in JSON. To look up your prompt IDs after a session restart, keep one `PEERHUB_OWNER` value unique to you as a lead and reuse it in the restarted session. See [caller ownership](lessons.md#identify-your-sessions-running-asks-caller-ownership).
- **Inspect a prompt.** `peerhub --db DB show ask PROMPT_ID --full --json` exits 0 for a verified reply. In the original caller and workspace scope, it now returns exit 3 where polling previously got exit 1 if the latest attempt has a committed terminal result with explicit false reply proof and no error or unresolved hold. Its JSON has `status=held`, `reason=reply_incomplete`, `reply_issue` and `response=null`. This works even before a response record or acknowledgement exists. Other lookup misses still return `unknown_id` (exit 1).
- **Save listed files.** `peerhub download ID` prints the files and hosts that a reply lists and connects to nothing. With `--to DIR --host HOST[,HOST]` (repeatable) it saves them in the new folder DIR on Windows and writes `00-receipt.json` there last. It takes the same IDs as `result` and answers for a missing or held reply as `result` does. Exit 0: all saved; 1: a file or the receipt was not; 2: refused before a server was contacted (`peerhub explain download_refused`). `--json` prints the content of the receipt: `status` (`listed`, `saved`, `partial`, `failed`), `to`, `roots_file`, `hosts`, `receipt`, times and per file `status`, `reason`, `detail`, `final_host`, `bytes` and `sha256`. The brief text, the owner's folder list and the limits: [files that a web ask found](permissions.md#files-that-a-web-ask-found).
- **Quota preflight.** A new ask to a mapped pool with fresh zero reserve is refused before launch, as is an outstanding provider refusal. `--probe-quota` bypasses the cached quota gate for that call. The gate uses observations for the ambient login, so isolated account bindings do not use them.
- **Expected scope.** Repeat `--expect-paths GLOB` or `--expect-glob GLOB`, or pass a comma-separated list. A literal directory also covers its descendants. Include the test and doc paths for the task, for example `--expect-paths src/core.py,tests/unit --expect-glob "docs/component*.md"`. Scope is checked after a writable ask.
- **Interrupted callers.** An ask can reclaim a lease when local process evidence proves the wrapper and any recorded provider process tree have stopped, even if the launching shell is still alive. Uncertain work keeps its existing recovery status. Killing only the ask process does not stop a writable turn (see [Follow-up queue](#follow-up-queue)). Inspect the workspace and use the receipt's `next` command before dispatching again.

CLI dispatch for default ag, cx and cc accounts also attempts to refresh quota when evidence is missing or older than 15 minutes. It waits at most one second for the refresh.

## Sandbox access on Windows

| Command | Purpose |
|---|---|
| `sandbox` | Manage Codex sandbox access. Use `--json` for a machine-readable receipt. |
| `sandbox grant-read` | Grant inheritable read and execute access to the local `CodexSandboxUsers` group and built-in `Users` on `DIR`. Use `--json` to record the directory and granted permissions. |

`DIR` must be an absolute path to an existing local directory below the drive
root, with no symlinks or junctions in the path. A path through a file returns
`invalid_arguments` and exits with code 2. See the [Windows sandbox workflow](adapters/cx.md#windows-sandbox-workflow).

## Host checks on Windows

| Command | Purpose |
|---|---|
| `host-check` | Inspect and approve the owner's host checks for writable cx asks (`peerhub ask cx --host-check ID`). Use `--json` for machine-readable output. |
| `host-check list` | List the repos and check IDs of `<config home>/host-checks.toml` and whether the file is approved. |
| `host-check show` | Print one entry: its root, argv, slots, env names, timeout and scratch options. |
| `host-check verify` | Run every static check of an entry for `-w WORKSPACE`, `--host-check-arg NAME=VALUE` and `--expect-paths GLOB` without running it; prints the launch HEAD and the argv. |
| `host-check approve` | Record the digest of the allowlist and the fingerprint of each program, venv base and site-packages hooks; every later edit refuses with `allowlist_changed`. |

The allowlist lives only in the user config folder. See [host checks](adapters/cx.md#host-checks) and `peerhub explain host_check`.

## Detached runs

These commands require `PEERHUB_RUN_WORKER=1`, a caller identity and a workspace generation beside the selected store.

| Command | Purpose |
|---|---|
| `run` | Submit detached work and read the caller's completion inbox. |
| `run submit` | Save `STREAM` and the immutable ask parameters from `--ask-json OBJECT`. Reuse `--request-key KEY` to retry the same submission. |
| `run inbox` | List unread completions and holds. Use `--ack` to acknowledge every row shown. |
| `run await` | Read completions past `--after CURSOR` and wait up to `--timeout SECONDS` if none are ready. |
| `run ack` | Advance the durable inbox cursor to `CURSOR`. |
| `run work` | Deliver this caller's pending runs and queued follow-ups once in the foreground, then exit. It reconciles batches whose owner exited and never replays a possibly started one. Follow-ups keep FIFO order per stream, so a batch stops at an entry queued for another peer. A failure on one stream is reported and the drain continues; any failure exits 1. No scheduler or detached mode exists. A run or follow-up never closes another ask's prompt, and a run whose prompt a later ask closed starts nothing and is held on a following drain. |

Use `--json` for a `run_id` or `cursor` object from submit or ack, or an array of completion rows from inbox or await. `run work --json` returns `runs_settled`, `runs_error` and one `followups` row per stream and peer with its recovery counts and batch outcomes.

Detached runs still use their original session-first caller scope. When a session is present it supplies the run's caller key. Otherwise the owner token supplies it. Use the original caller scope and workspace generation when reading a run by ID.

## Follow-up queue

Queue prompts behind a stream's newest turn. These commands touch only the follow-up tables in the selected store and never start a provider. They resolve the same caller and workspace generation as `run`; an unknown queue ID and another caller's queue ID return the same `followup_not_found` error.

| Command | Purpose |
|---|---|
| `followup` | Queue, inspect, revise, cancel and import follow-ups. `followup STREAM ...` is short for `followup enqueue STREAM ...`; use the long form for a stream named like an action, such as `list`. |
| `followup enqueue` | Snapshot `--prompt-file F` behind the newest turn of `STREAM`, or behind no turn on an empty stream. Reuse `--request-id ID` to retry the same submission. `--peer PEER` names the answering peer when the stream has no single delivered peer. A stream with open entries for another peer refuses with `followup_peer_conflict`; `--allow-heavy` consents to a HEAVY stream for this entry. |
| `followup list` | List `STREAM`'s pending, claimed and held entries in FIFO order with IDs, states, revisions, reasons and locators, never prompts. `--all` adds delivered and cancelled history; `--after SEQ` reads the next page. A stream with no row and no entry of this caller is `stream_not_found`. |
| `followup show` | Show one entry, its hold reason and next action. `--full` adds the current prompt text. |
| `followup revise` | Replace a pending entry's prompt from `--prompt-file F` at `--expected-revision N`. `--request-id ID` makes the revision idempotent; `--allow-heavy` is this revision's HEAVY consent. |
| `followup cancel` | Cancel a pending or held entry at `--expected-revision N`. An entry whose invocation was reserved cannot be cancelled. |
| `followup import` | Import a legacy dedicated follow-up store `SOURCE` read-only and print the import report. Entries without current proof are held; a repeated import creates nothing. |

A follow-up never closes an earlier ask's unstarted prompt; its queue stays busy until a direct ask on the stream does. An entry queued behind a prompt that is then closed is held, because what it was to follow never ran. Under another binding, `ask --deliver-followups` reports `skipped binding_changed`; only `run work` holds the entry.

A pending entry reports `queued_worker_unavailable` until an ask with `--deliver-followups` on its stream, or `PEERHUB_RUN_WORKER=1 peerhub run work`, delivers it. Held entries keep their text and name a reason; `peerhub explain REASON` gives the recovery. `diag health --stream STREAM` adds a `followups` line with the caller's queue count, head state and next action.

**Delivery by the running ask.** `run work` sends entries with default options: read-only, the default model and the current directory. `peerhub ask --deliver-followups` sends them with that ask's own workspace, model, effort, profile, grants and limits, so the session can resume (see [Ask](#ask)). A pending entry's `next` still names `run work`; following it can deliver the entry before the flagged ask does.

- Entries are visible only to the session that queued them. An owner token identifies the caller only without a session, so a restarted lead with a new session ID does not reach them.
- The follow-up takes the entry's HEAVY consent, not the ask's: enqueue with `--allow-heavy` if the ask needs it.
- A follow-up that started and did not settle cleanly leaves its entries `held`, even if the provider then failed to start. They cannot be cancelled and they block this caller's queue on this stream, so queue further work on a new stream.
- After Ctrl-C or a kill during the follow-up, the first reply is already out. The next opted-in ask on the stream, or `run work`, recovers the batch before anything else: an ask reports `held` if that left the head held, and `skipped` means the entries are pending or a live owner has them. Delivery on the stream waits until the killed follow-up's claim ends: Ctrl-C normally frees it at once. After a hard kill it lasts up to 180 s if the follow-up turn had not yet renewed it, else up to that turn's time limit plus about 9 minutes. An `ask` in the same store, or `peerhub monitor repair`, frees it sooner if it can prove the killed processes are gone; `run work` does not check this itself. Killing only the ask process does not stop a writable turn, first or follow-up: the provider can go on writing until it ends or until the [stored total deadline](config-hierarchy.md#ask-timeouts) is enforced (one live cc follow-up on Windows, Claude Code 2.1.357, `cc.standard`, 2026-12-25, wrote for about 3 minutes after a hard kill). PeerHub has no command that stops it sooner: wait, or end that provider's process tree with the operating system's tools. On Windows, `peerhub diag running` shows the ask as `orphan running` while the provider is alive; a missing row is no proof that it ended. Do not trust or change the workspace until you have confirmed the end ([interrupted ask procedure](monitor.md#recover-an-interrupted-ask)). A successful `ASK-RESULT` without a `DONE` marker must not be rerun as new work.

## Diagnostics and observation

`peerhub diag` reads the store and committed evidence once. See [session setup](collaboration.md#before-the-first-ask) for when to read the plan. When asks finished in the last 24 hours, the plan's text ends with `usable 24h (failed/asks, in/ok): ...`. It shows usable rate, failed over finished asks and input tokens per usable reply by profile in at most 200 bytes, cut at a profile boundary with `+N`. For a read-only human view, use `peerhub monitor --snapshot`. For a live TTY watch with probes, use [monitor](monitor.md).

| Command | Reads |
|---|---|
| `diag` | Read committed evidence. With `--plan`, show per-pool `spend` (PACE <= -10), `hold`, `rest` (PACE > +20 or forecast exhausts before reset) or `blocked`, with quota, pace, budget per hour, exhaustion/reset and live machine load. Decisions use unrounded PACE. Repeat `--peer PEER` to match observation subjects exactly. Built-in aliases and adapters registered in the selected store determine which policies and profiles apply. The plan supports plain text and JSON. |
| `diag quota` | Stored quota and rate-limit evidence, filtered by `--peer`, `--pool` or `--max-age-seconds`. Missing evidence is `UNKNOWN`. Failed quota rows show their age, recorded reason code and a refresh command. |
| `diag health` | Store selection and health, or a stream's health. Without `--stream`, an `OK` or `PARTIAL` result also has `snapshot.last_record_at`, the time the last record was appended (quota readings and other writes do not count; `null`, shown as `-`, if there is none or it cannot be read), and `store_selection.hidden_store`. The latter is a best-effort hint: when `PEERHUB_DB` selects the store, PeerHub looks for another one in the current folder, its parents, and the main checkout of a linked worktree and that checkout's parents, without running Git, so normal discovery can disagree. It is `null`, with no text line, when nothing else is found. With `--stream ID`, `health` judges the session of the stream's latest peer (or `--peer PEER`): verdict `OK`, `HEAVY` (resumed turns at the budget), `DRIFTED` (the workspace HEAD moved since the session's last turn), `TAINTED` (the session was lost) or `UNKNOWN`, with reasons, an action (`resume`, `delta`, `handoff+fresh`, `fresh`) and the facts, including the last model call's context where the peer reports it (ag). Text adds one `health:` line. |
| `diag permissions` | Static check of each peer CLI's tool rules (chainable agy command rules, readers that open any path, workspace outside agy `trustedWorkspaces`, network in writable Codex lanes, on Windows a Codex `[windows] sandbox` that is `unelevated` or unknown, broad Claude allow rules). Never runs a provider; exit 4 when a peer has a finding. `--json` adds a `fixes` list per peer (replacement rule, deny rule, setting or rule to remove); `update --plan` runs it after an upgrade. See [permissions](permissions.md). |
| `diag readiness` | Cached profile readiness. `READY` requires fresh positive verified quota and a matching terminal delivery. Legacy account-scope readings are historical. A pool's remaining value expires at its reset even when its observation is still fresh. The text shows a scoped pool's own remaining quota and any effective parent limit. |
| `diag running` | Lease-active asks, with caller relation `mine`, `other` or `unknown`. The peer filter applies before the limit. A lease can outlast the process. JSON `claims` and the text CLAIMS section also list lease-active claim holders whose delivery already settled. See [caller ownership](lessons.md#identify-your-sessions-running-asks-caller-ownership). |
| `diag integrity` | Full SQLite integrity check, which may take time. |
| `store` | Maintain a settled store. |
| `store retarget` | Run `peerhub store retarget --from OLD --to NEW` to preview stored path changes. Use absolute roots and add `--json` for structured output. |

Stop all store users before adding `--apply`. Use native absolute paths, with the old root absent and the new directory present. The command requires a supported store and Bridge registry schema and verifies a backup beside the database before changing paths.
Tombstoned sessions, hashed bindings and digests retain their original values. Exact resume can still reject moved sessions. Restore by copying the backup over the settled database while all store users are stopped.

`peerhub diag --stale-roots` counts current, stale and foreign stored paths by field and lists the ten most frequent missing root prefixes. Add `--json` for structured output. It never reads beside SQLite sidecar files (`store_unsettled`) and reports a change during the read as `storage_busy`; `--json` adds `error_code`.
The current root is the workspace containing the selected `.peerhub` directory, or the caller's working directory for other store locations. Override it with `--workspace PATH`.
The dry run reads a settled store or a consistent offline copy and exits 0 when it finds stale paths.

The dashboard's **Instruction files** section shows startup path evidence for the caller's working directory. Use `peerhub diag --instructions` for just that section or when there is no store. Use `--workspace PATH` to select another working directory and `--json` for the `instruction_files` object. `--cc-account PEER` and `--cx-account PEER` select an account-bound peer from the selected store.

Codex reports exact paths from a local ephemeral app-server handshake with no model turn. Claude reports paths captured by the `InstructionsLoaded` hook on a matching fresh ask. Its coverage is partial because the hook can miss direct AGENTS.md loads. Later Claude loads are shown separately. PeerHub reuses path metadata from its local probe cache for up to five minutes. Antigravity scans documented candidate locations each time and labels the results unverified. The diagnostic leaves dispatch decisions to the lead. [Codex protocol change](https://github.com/openai/codex/pull/17506), [Claude hook reference](https://code.claude.com/docs/en/hooks#instructionsloaded), [Antigravity CLI discovery](https://antigravity.google/docs/rules#antigravity-cli)

Read `confidence` and `coverage` together. An exact path can establish presence
even with partial coverage. `comparison.result` is `yes` when a complete peer
report establishes absence of an exact path another peer loaded. `no` requires
complete, exact, equal startup sets from all peers. Coverage gaps without a
confirmed difference yield `unknown`. The report includes collection time and
the path level (`user`, `plugin`, `ancestor`, `repo`, `nested`, `cwd`, or `other`).
An explicit empty Codex list reports zero startup files. Missing or malformed
Codex evidence yields `unknown`. See the [instruction-file design record](history/design/peer-environment-parity.md).

Use `--observation-db PATH` with `diag --plan` or `diag quota` to read observations from another store. These commands exit 5 if the observation store is missing. Without an override, the selected store supplies observations. With an existing observation store and a missing selected store, `diag --plan` still reports the observations and shows the active ask count as unknown (`load.active: null` in JSON). See [parallel planning](batch.md#choosing-profiles-and-concurrency-manual) for pool ranking and launch sizing.

`diag --plan --pick --by pace` prints one line with a candidate profile, its limiting pool and the observed reserve. It considers profiles with verified mappings and eligible measured pools, skips omitted windows, and honors the workspace exclusions. An aged pool with a positive reserve in the current scope still qualifies, ranks after fresh evidence, and is marked `evidence=aged`. Candidates are ordered by freshness, lowest limiting PACE, class-specific usable rate, limiting reserve and profile ID. An empty PICK lists the blockers and affected profile counts, including unverified mappings when the pools have fresh readings. Use the full plan for task fit and machine load.

Use `diag --plan --pick --by value` to apply a benchmark score bar after the
usual eligibility checks. `--min-score PCT` sets the bar from 0 to 100 and
defaults to 100. PICK takes the first qualifying pool family and unit in pace
order, then chooses the lowest measured cost per task, breaking ties by measured
seconds and profile ID. It reports skipped counts and reasons. An empty result
shows the best score among eligible profiles with a benchmark. Add `--json` for
the same facts as fields. Default `--pick` uses the plan's recommendation.
Use `--by pace` to select purely by pace. All PICK modes accept `--json` and
return `by`, `pick`, `reason` and `skipped`. When no candidate qualifies, `pick`
is null and `reason` explains why.
Pact deferrals include the workspace admission reason. Invalid rate or benchmark
configuration produces a `profile_config_error` for value PICK.

Quota collection and diagnostics match Codex and Claude readings by the local authenticated account fingerprint when the CLI state supplies an account ID. Two config roots for the same account can share measurements. If the ID is unavailable, PeerHub uses the config-root fingerprint. When a reader switches to an account fingerprint, previous root-scoped readings are historical. The plan shows them as aged with unknown reserve until a scoped refresh records new evidence.

`diag --plan` prints the budgeted decision view. `--plan --all` prints a compact pool summary including n/a pools. In the decision view, `START` lines follow `RUN`, and the last line is always `USABLE`. When PICK names a profile and others were skipped, a `SKIP` line gives the counts by reason. [Quota words](#quota-words) explains the `POOL` table; scripts read the JSON instead ([For scripts](#for-scripts)). With a workspace pact, `RUN` shows used/cap for the host and each capped peer, and a peer at its cap gets an `ALERT` that uses the same ranking as `--pick` to suggest an eligible peer with room. PICK skips compatibility aliases and considers top-tier profiles (the effective `top_tier` field) with `--tier top`. For Codex deepthink, use `--profile cx.effort --effort high`. The `HOST` line shows a cached latest release only when it is newer than the installed version. Use `--monitor summary` for a decision summary of about 2,000 bytes or `--monitor all` for the full embedded snapshot.

`RUN 5/8 (mine 2)` shows five running asks, a cap of eight, and two asks matching the caller identity
used by `diag running`. The count is in `running.mine` in full JSON and `run_mine` in the summary.
The text omits it when the caller or load is unknown. The status line uses the Claude session from stdin
for its own `(mine N)` count. Compact token and byte displays use `K`, `M`, `G` and `T`.

`diag --json` reports stream totals, counts by state and up to five stream IDs in `streams`. Use `diag --json --all` to include the full list at `sections.streams.data.streams`.

`diag --plan --brief` shows peer, pool, effective LEFT and action for up to four eligible pools, followed by a single blocked-pool line. Eligible pools paced from a refill show its time and starting reserve, as in the full plan. The read-only `python -m tools.quota_report` uses that baseline for open-window PACE. If neither group has rows, the brief shows the omitted pool groups or indicates that there are no pool rows in scope. Use the full plan's PICK line for profile availability, including unverified mappings and top-tier exclusions.

The full `diag --plan` prints one DECIDE line per CLI family before PICK.
The line shows the default-bar value pick (`*`) or the best measured candidate and
its blocker. It includes effective effort, benchmark score, cost per task, duration,
pool, reserve and pace. Quota and pace select the first family. Within that
family, PICK uses the value winner or falls back to the first eligible profile.
Default `--pick`, brief JSON, the monitor summary, the full plan and monitor NEXT
use this recommendation.
In JSON, `decision.families[].candidates` lists each quota-capable profile's state
and reason. The profile ID looks up its facts in `profiles`. When present, the
candidate's pool ID matches `pools[].resource_pool_ref` for quota evidence. An
eligible profile can have reason `no bench` or `below score bar`.
Read `decision.host` for CPU, free RAM and whether to hold new lanes, and `decision.lead`
for the latest measured lead context size and the cache-expiry cue (`cache_line`) when a Claude lead qualifies.
`decision.next` is the recommended profile.
Published rates and benchmark evidence remain in `profiles[].rate` and
`profiles[].bench` (keyed by profile ID). Text shows `?` for unavailable measurements.

Use `--max-pace-pp 20` to block profiles with a routing pace above 20 percentage
points in `diag --plan` and the human monitor. Repeat with peer-specific overrides
such as `--max-pace-pp CX=20`. Use `--pace-until 2026-12-22T21:00:00+09:00`
to expire all supplied ceilings at that time. Both pace and value PICK honor the
ceiling until expiry. Unknown routing pace blocks the profile while the ceiling
is active. A seat at the ceiling remains eligible under the usual rules.

When `diag --plan` can pick nothing, `next` can say when to try again. `next.not_before`
is the earliest time PeerHub's `PICK` rules would choose a profile if a fresh reading
then shows the same use. It is an ISO 8601 UTC timestamp with fractional seconds when
needed. The text rounds the clock time up to the next minute when needed. More use
makes the real time later.
If the retry needs a ceiling to expire, the plan names that condition even when a quota pool resets at the same time.
`next.pool` names the pool waited for. The reason reads `resets ...` when that pool's
reset is enough, and `not before ... if nothing more is used` otherwise. `diag` reads
stored readings, so at that time run `peerhub observation refresh --peers PEER` and read
the plan again. No retry time is predicted from aged, unknown or missing readings.
`not_before` follows PeerHub's `PICK` rules. A caller's pace ceiling can clear in
two hours while the forecast still calls for rest for 16 hours.

There is no wait command. A script that waits for quota runs this loop, here for
Codex with a ceiling of 15:

1. `peerhub observation refresh --peers cx`
2. `peerhub diag --plan --json --monitor summary --peer cx --max-pace-pp cx=15`.
   Without `--peer`, other peers are picked with no ceiling.
3. If `pick` is not null, launch. Else, if `next.not_before` is there, sleep until
   then, at least 60 seconds. Else sleep 5 minutes: `refresh`, `unknown` and a
   plain reset wait carry no `not_before`. Go to step 1, up to your retry limit.

Scripts that wait for the same pool wake at the same time. Add a random delay of some minutes to each sleep, so that one
script's launch shows in the pool reading before the next script checks it.

The first refresh is needed because the summary `pick` does not say when it comes
from an aged reading. `not_before` is PeerHub's time; a ceiling tests the routing
pool's PACE, so your own limit can clear sooner.

Scripts read the JSON, not the text table: see [For scripts](#for-scripts). JSON preserves numeric precision. `load.ram_free_gb` and `load.ram_min_gb` are binary GiB despite their historical names; `host.ram_free_gib` is the same reading.
The [monitor field catalog](monitor-fields.md) lists the plan's top-level keys and every `monitor --json` path.
Each pool reports its own `left_pct`, `pace_pt`, `target_pct_per_hour` and
`resets_in_seconds`. A scoped weekly parent can cap quota and shorten the
effective reset. `limited_by` identifies that parent when it limits the pool.
`effective_left_pct` reports the resulting reserve, and `health` reflects
the pool's state after any scoped weekly cap. `remaining_step` and
`effective_remaining_step` report the respective source steps when known
(as fractions, for example 0.01 for whole percentages).
In `pace_inputs`, an effective measurement can reference `"own"` in the same
row or the pool ID of another row's `own` measurement. A distinct measurement
appears inline.

The plan's `action` reflects the most restrictive applicable window for the
same profile and account, from `spend` through `hold`, `rest` and `blocked`.
`binding` identifies the pool driving that action, which may be the row's
own pool. A fresh shared zero can gate another configured pool on the same
account even when another reporter supplied the reading. An exhausted gate reports
`gate: <pool> out`. A stale, reset, unknown or absent window keeps its own
reason and contributes no gate to another window. An omitted window stays
`n/a` after it ages. A provider-disabled window stays `n/a` until its TTL.
An UNKNOWN or ERROR probe keeps the last conclusive reading (#504).

Plan text uses [the shared LEFT format](monitor.md#pools) and lists each
displayed pool with a reporting step. The displayed target to reset (%/h)
uses effective reserve and time to reset. `exhaust_margin_seconds` uses the
effective reset for a parent-limited pool. It and `exhaust_before_reset` are
null when the plan has no forecast. Plan text marks early exhaustion with
`!early`. The top-level `load` includes lease-active asks and machine resources.

The bare diagnostic dashboard shows a threat summary, pool usage, reset
countdown, conditional forecasts and freshness, followed by credits, latest
asks and probe health. Positive PACE means faster than even. Forecasts require
at least five percentage points of use. Windows of at least one day also
require 20% elapsed or 25 percentage points of use. Shorter windows require
10% elapsed. Projected reset use of at least 105% is a threat. Below those
gates the dashboard says “not enough data”. Forecasts with inferred anchors
remain conditional.

Bare `diag --json` preserves the observation payload's reporting step and relative reset when supplied. Text diagnostics label an elapsed exhaustion estimate `past est.`.

| Command | Purpose |
|---|---|
| `observation` | Collect provider evidence. |
| `observation refresh` | Write refreshed quota and account evidence. This may contact providers. |

Naming a peer and its alias in one refresh collects quota once for the account
and reports the result under both names. A failed quota row shows `age=`, the
recorded reason code and a command to retry.

Claude quota collection isolates `/usage` from project start hooks and keeps the selected login. When
`diag --plan` recommends a refresh for stale Claude quota, run `peerhub observation refresh --peers cc`
to collect it. `PEERHUB_CLAUDE_CONFIG_DIR` can select a different login from the session's
`CLAUDE_CONFIG_DIR`. Refresh using the displayed account to update its quota.

Observation refresh defaults to `cx`, `cc`, and `ag`. Refresh only the stale pool that would change your decision. Use the refresh command printed in the plan, such as `peerhub observation refresh --peers <peer>`, then reread `peerhub diag --plan`. A pool marked `not reported by the last refresh` has no refresh command: the newest refresh answered without it, so another would most likely omit it again. `--system-dir PATH` points to a portable provider installation. The probe timeout defaults to 15 seconds and doubles at 80% CPU load or higher. See [what each probe consumes](implementation/OBSERVATION_PROBES.md).

### For scripts

Run `peerhub diag --plan --json --brief`; the columns of the text table may
change. Check `v`, then read each `pools` row by the names in `pool_cols`:
`state` is the text table's STATE. `action` is its DO, except for an aged, unknown
or reset reading ([Quota words](#quota-words)): check `state` first. An n/a pool may
have no row, `pools_omitted` counts rows over the list cap, and a field dropped for
size is named in `omitted_fields`.

```python
import json, subprocess
run = subprocess.run("peerhub diag --plan --json --brief".split(), capture_output=True, text=True)
plan = json.loads(run.stdout)
assert plan["v"] == "2.0"
pools = {row[0]: dict(zip(plan["pool_cols"], row)) for row in plan["pools"]}
print(pools["quota:cx:X-7D"]["state"])
```

### Pace after a refill

PACE compares use with an even line from 100% at the window start to 0% at the reset. A pool that is
filled up again before its reset (its stored remaining share rises by more than 3 points between two
readings of one window) is paced from that reading instead: PACE, even-left, the forecast, the margin and
the rules that read them then use the line from the refill to the reset. `diag --plan` says so under the row
(`paced from 03-20 01:20Z refill (100% left)`). The JSON field `pace_since` holds the same facts: in
`diag --plan` pool rows, in the `window` of a `diag quota` item and in the monitor capacity measurements.
It is absent when no refill is seen. The plan and utilization report use the refill reading's measurement timestamp,
so its first post-refill PACE is zero even when collection finishes later. The baseline is read from the stored readings each time; nothing new is
stored. A rise of 3 points or less, and use between the last reading before a refill and the first one after
it, are not seen.

### Quota words

The `DO` column of the plan text:

| DO | Means |
|---|---|
| use | PACE at or under -10: behind even use. |
| ok | No advice. |
| hold | The reading is aged; the value is the last one known. |
| rest | PACE above +20, or the forecast runs out before the reset, on this window or one that gates it. PICK skips the pool; PeerHub refuses no ask for it. |
| wait | Empty, unknown, an aged zero, or gated by an empty window. |

STATE `fast` is narrower than `rest`: the forecast runs out early with two or
more samples, so a `rest` row often has STATE `ok`. Plan JSON `action` is
`spend`, `hold`, `rest` or `blocked`. Monitor actions are `use`, `ok`, `rest`,
`wait` and `refresh` (aged, unknown or reset). In the `--monitor summary` rows,
`action` is the plan row's unless the monitor's is `refresh`. Summary rows built
without a monitor frame (no `parent` in `pool_cols`) never say `refresh`: read
`state` there, because an aged row can say `ok`.

LEFT in a `POOL` row is the usable share: the pool's own share, lowered by a
fresh scoped parent (`cc C-7D` over `cc F-7D`) when the row itself is fresh; an
aged row is not capped. A note under the row names the
parent, or says that an aged parent's lower share is not applied. It is not all a
caller can use: a short window under an empty or unknown weekly pool shows its own
share, and `DO` and PICK carry that. When a child's profiles are not all among
the parent's, the plan and monitor apply no cap, and `diag quota`, which has no
profiles, still caps. `diag quota` also matches a parent only from the same
reporter, while the plan and monitor match it by pool.

The footer of `diag quota` counts reset credits: spare window restarts, not quota
left.

| JSON key | Meaning | Null or absent |
|---|---|---|
| plan `pools[].left_pct` | Own share; a reset or parent-unknown row keeps its last one. | No measured reading. |
| plan `pools[].effective_left_pct` | Usable share. | No measured reading. |
| plan `pools[].own_left_pct`, `limited_by` | Set when a parent lowers the share or worsens the state. The monitor's `decision.pools[].own_left_pct` is always the own share. | Neither applies. |
| summary and brief `pools[][2]` | Usable share, with or without a monitor frame. | No measured reading. |
| `diag quota` `items[].effective` | Present only when the share is lowered. | Key absent. |

## Monitor

| Command | Purpose |
|---|---|
| `monitor` | Watch the dashboard or read one frame with `--snapshot`. See the [monitor guide](monitor.md). |
| `monitor open` | Read a stored prompt with the short ID from RUNNING, e.g. `peerhub monitor open ID`. |
| `monitor inspect-efficiency` | Read context evidence for a lead or retained peer session. Pass the actor ref from `monitor --expand`. Add `--json` for structured detail. |
| `monitor repair` | Release dead leases and rebuild monitor projections from durable evidence. |
| `monitor abandon` | With `--stream STREAM_ID --ask RECORD_ID`: preview the stranded ask, recorded and current HEAD, changed files and queued prompts. The store needs a readable generation marker and confirmed process cleanup. Claim expiry alone does not prove cleanup. Add `--apply --cause TEXT` and choose `--queue keep` or `--queue cancel` to record closure. A kept ask prompt runs only on a retry of its own request ID; an ask with another ID closes it ([unstarted prompts](#ask)). |
| `monitor orphan-override` | Preview a fenced orphan hold with `--delivery DELIVERY --invocation INVOCATION`. Review the outstanding effect risk and use the returned command with `--apply --expect-fence DIGEST --reason TEXT` to release only that hold. |

Above POOLS, monitor DECIDE shows profile costs and marks default-bar value picks
with `*`. Expand to see benchmark evidence and published input, cached input,
and output rates with their sources and dates. Short frames fold the expanded
details and retain the family rows when they fit alongside POOLS. Invalid cost
configuration appears as a notice below the pools.

## Accounts, profiles, and sessions

| Command | Purpose |
|---|---|
| `account` | Manage [account-bound peers](accounts.md). |
| `account bind` | Bind a new peer to a Claude Code or Codex account root. |
| `account list` | List account bindings. |
| `account show` | Inspect one account binding. |
| `profile` | Inspect [configured profiles and measurements](config-hierarchy.md#model-profiles). |
| `profile check` | Check models, efforts, fallback seats and measurement age. Report installed CLI versions with local and packaged profile revisions. Version drift alone warns and exits successfully. `--offline` skips provider CLI probes. |
| `profile list` | List effective profiles with published CLI model rates, sources, checked dates, and recorded benchmarks. |
| `profile show` | Display one profile's resolved values, source layers, rate and benchmark evidence. |
| `profile stats` | Read stored ask measurements by profile, including pool points per usable reply. `OK%` uses usable + failed + unverified finished asks and excludes refused and open asks. Otherwise usable replies from asks older than reply proof show as `UNV`. `--class C` counts only asks of that class. `--since DURATION` keeps asks recorded at or after the UTC cutoff, including for JSON launch-option cohorts. Use a positive whole number with `m`, `h` or `d`, such as `90m`, `24h` or `7d`. Text and JSON report `since` when set. `BENCH` shows the latest benchmark regardless of the ask period. `last_measured_at` and `STALE` use the latest measurement among qualifying asks and the latest benchmark with a recorded model and effort. A matching measurement from either source can change `measurement` from `unmeasured` to `measured`. |
| `session` | Inspect retained sessions. |
| `session list` | List retained sessions, optionally filtered by peer or stream. |
| `session show` | Show the retained session for one handle. |

## Compatibility

PeerHub keeps these forms for existing callers. Use the canonical forms in new
commands, code, and documentation.

| Compatibility form | Canonical form | Why it stays |
|---|---|---|
| Short profile IDs such as `standard` | Qualified `<profile>` for the selected `<peer>` | Existing asks and batch manifests can keep their provider-relative profile names. |
| Profile alias `cx.deepthink` | `--profile cx.effort --effort high` with packaged defaults | Existing commands can keep the alias. A terminal text ask using it can print a deprecation notice. |
| Hidden `--format` on `peer list`, `profile list`, `profile show`, `session list`, `session show`, and `stream list` | `--json` for `--format json`, or the default human output for `--format auto` and `--format table` | Existing scripts can keep their output selection. |
| Python export `peerhub.cli.app.with_writable` | `peerhub.cli.ask_cmd.with_writable` | Existing Python callers can keep their import. The helper inserts `--writable` before the `--` separator or appends it when there is no separator. |

Pass `--effort xhigh` to opt in for a review after a verified miss at `high`.

## Batch

| Command | Purpose |
|---|---|
| `batch` | Manage [parallel asks](batch.md). |
| `batch run` | Run a flat manifest or validate it with `--dry-run`. Execution spends quota. `--prompt-file F --to PEER[:PROFILE]` (repeatable) starts one fresh read-only task per target in an empty folder under the store. It defaults to `review` and accepts `--class`, `--timeout-seconds`, and `--silence-timeout-seconds`. Manifest rows can override either clock with `timeout_s` or `silence_timeout_s`. Use `"off"` to disable silence in a row. |

By default, `batch run` prints one line per task with its ID, status, and stored reply locator or failure class. `--verbose` shows the detailed report. `--responses` includes every completed reply in that report. Dry runs show no replies.
A dry run prints one `shared configured model: MODEL (task ids)` line per model that tasks of at least two different peer kinds are configured with (`shared_configured_models` with `--json`). Only exact model IDs of the pinned packaged CLI profiles count, and tasks of one peer kind alone are not reported.
`batch run --receipt-only` emits the same bounded receipt format as ask, with one row per task in manifest order and a limit of eight tasks.
For up to eight tasks, launch one `peerhub batch run MANIFEST --batch-id ID --max-parallel n --receipt-only` in the host background. Set `n` to the number of asks allowed to run at once. For larger manifests, omit `--receipt-only` for the normal summary or use `--responses` to include the replies.
`batch run MANIFEST --chain --batch-id ID --max-parallel 1` runs a [single-use read-only chain](batch.md#dependent-read-only-tasks).

## Guide and explain

| Command | Purpose |
|---|---|
| `guide` | Print the offline quick reference and an index of starting topics. |
| `explain` | Look up lessons, profiles, or outcome codes offline. |

Both commands support `--json`. See the [lookup order and lesson catalog](lessons.md). Run `peerhub explain exit-codes` for process exit codes and stdout/stderr behavior.

## Update

| Command | Purpose |
|---|---|
| `update` | Check for a release or plan an upgrade. |

`update --plan` reads the store up to four times when it is locked or changing, and reports `READY` only from a consistent read. A script that waits for an upgrade should test `status == "READY"`; other results carry `error_code` in `--json`.

See [upgrading PeerHub](windows.md#upgrade) for the installed-package procedure.
