# Clear outcomes: one answer says what happened and what to do next
Status: Active. Covers parts of #1267, #1325, #1328, #1289, #997, #551, #1279 and #1291.
Checked on `fix/clear-outcomes-1267` at `864769a5`.

## Problem
A caller cannot always tell whether a command failed, why, and what to do: a mistyped stream looks like an empty
queue, a busy store is called corrupt. "Ran" below: the CLI ran in-process on a temporary store. "Read": code only.

## State of every item
| Item | Checked | State | Decision |
|---|---|---|---|
| #1267.8 `followup list` unknown stream | ran | open: rc 0, no output | R1 |
| #1267.9 error on stdout and stderr | ran | open: `result`, `diag health --stream` | R2; `show ask` rejected |
| #1267.11 usage error points to `explain` | ran | open; a bad subcommand name already names `--help` | R3; optional `--full` rejected |
| #1267.12 `--stale-roots` on a live store | ran | refusal is right; its code is `diag_unavailable` | R4, code only |
| #1267.b, .e internal "row 101", `sandbox` summary | read, ran | open | R6 |
| #1267.d `check()` tests ignore exit codes | read | open | Tests |
| #1325 retry and closed-prompt texts | read | open | R6 |
| #1325 `commands.md` wording, missing test | read | open | Documents, Tests |
| #1328 `update --plan` says `storage_corrupt` | ran | open: rc 4 | R4 |
| #1289.4 start and end time | read | open: only `ms` | R5 |
| #1289.5 name `--json` as the script interface | read | `commands.md:247` says it; help does not | R6 |
| #997.5 denial reason | read | open; cc reports no reason | R5, location only |
| #997.6 why cx has no scratch | read | open: stored, not shown | R5 |
| #997.7 warn when a worktree commit cannot work | read | open, documented (`adapters/cx.md:154`) | not built, last table |
| #551.5 seats with the same model | read | done (`batch_cmd.py:273-293`) | drop |
| #1279.6, #1291.1, #1291.8 | read | open | Documents |
Also found (ran): a locked store or unknown `offset get` stream is `delivery_failed`; `record read` says `(no results)`.

## Rules
- **R1. An unknown ID is an error**, `<kind>_not_found`, rc 1, printed by one `not_found()` in `cli/support.py`.
  `app.main` sends `UnknownReferenceError` (given a `kind`) there for every command except `ask`, which keeps its
  JSON envelope and receipt (a claim raises it too, `bridge_claims.py:283`). `followup list` reads `streams` first,
  with or without follow-up tables; with no row it lists only if this caller and generation has an entry in any
  state, ignoring `--all` and `--after`. `record read` requires the row. List filters (`session list --stream`)
  stay empty: no match is a true answer.
- **R2. Without `--json`, a refused lookup writes nothing to stdout.** Reports whose status is the answer
  (`update --plan`, `diag quota`) keep stdout. `show ask` always answers in JSON and stays.
- **R3. A usage error names `COMMAND --help`.** `ArgumentParser.error` with no explicit hint uses the deepest
  subcommand chosen in this parse (reset per parse; each nested parser uses its own `prog`). The option checks at
  `diag_cmd.py:473-506` concern `diag` itself and pass `peerhub diag --help`. JSON ask errors do not change.
- **R4. The store code says what a caller can do.** A lock is `storage_busy` (`is_storage_busy` moves to
  `core/store.py`, still importable from `recovery_classification`). Sidecar files that stay are
  `store_unsettled`, a new code: they may be in use or left by a crash. `storage_corrupt` stays for a failed read.
- **R5. A receipt states facts it already has:** when the call started, why test scratch is missing, and which
  denied file paths lie outside the granted roots.
- **R6. A message is true in every state that prints it, and has no internal references.**

## Exact outputs
A `next:` command that reads a store carries `--db PATH` when `--db` was explicit. The two commands in the
closed-prompt texts (R6) always carry it: the text is stored and read later. rc is "before -> after".
### R1 and R2
| Command | Before | After |
|---|---|---|
| `followup list NOSUCH` | rc 0, empty | rc 0 -> 1 |
| `record read --stream NOSUCH` | rc 0, `(no results)` | rc 0 -> 1 |
| `offset get`/`advance`, `record append`, `stream create`: unknown stream or peer | rc 1, `delivery_failed` (`get` ran; others read) | rc 1, `stream_not_found` or `peer_not_found` |
| `result` without `--json`: `unknown_id`, `scope_changed` | rc 1, stdout `{"reason": ..., "records_returned": 0}` + stderr | rc 1, stderr only |
| `diag health --stream NOSUCH` | rc 1, stdout status block + stderr | rc 1, stderr only |
```
[stream_not_found] stream NOSUCH does not exist in <store path>; next: peerhub --db <store path> stream list
[peer_not_found] peer NOSUCH does not exist in <store path>; next: peerhub --db <store path> peer list
```

With `--json`, `followup list` (today `{"stream": "NOSUCH", "entries": [], "next_after": null}`), `record read`,
`record append`, `offset` and `stream create` print this on stdout (`peer_not_found` has the same shape):
```json
{"status": "NOT_FOUND", "error": {"code": "stream_not_found", "message": "stream NOSUCH does not exist in <store path>"}}
```
`result --json`, `show ask`, `diag health --json`, `session show` and `stream show` keep their output.
### R3 (rc 2, unchanged)
```
before: [invalid_arguments] the following arguments are required: {list,show,stats,check}; next: peerhub explain invalid_arguments
after:  [invalid_arguments] the following arguments are required: {list,show,stats,check}; next: peerhub profile --help
after:  [invalid_arguments] unrecognized arguments: --afterr 1; next: peerhub followup list --help
after:  [invalid_arguments] --plan applies to diag without a subcommand; next: peerhub diag --help
```
### R4: every handler a locked store can reach (search of `except` clauses in `cli/`)
| Handler | Commands | Today on a lock | Change |
|---|---|---|---|
| `app.py:269`, the fallback | every command with no handler of its own: `peer`, `stream`, `record`, `offset`, `followup`, `run`, `account`, `observation`, `outcome`, `result`, `show`, `profile stats`, `monitor abandon`/`orphan-override`/watch | `delivery_failed` rc 1 (ask: `storage_busy`) | convert: `storage_busy` rc 4 |
| `monitor.py:967` | `monitor repair` | `storage_corrupt` rc 4 | convert |
| `session_cmd.py:226` | `session list`/`show` | `diag_unavailable` rc 4 | convert |
| `diag_cmd.py:777` | `diag integrity` | `storage_corrupt` rc 4 | convert |
| `update.py:488` | `update --plan` | `storage_corrupt` rc 4 | convert |
| `batch_cmd.py:148` | `batch run` dispatch check | `storage_busy` rc 4 | none |
| `store_cmd.py:39` | `store retarget` | `store_retarget_failed` rc 4, with SQLite's text | left out: a maintenance refusal |
| `run_cmd.py:130`, `followup_cmd.py:598` | `run work`, per run and per stream | reports the error type, rc 1 | left out: a per-row result |
| `monitor.py:1111,1128` | `monitor open` (alerts, stored prompt) | `diag_unavailable` rc 4 | convert; other failures keep it |
| report sections (`extensions/diag*.py`, `diag_cmd.py:371`, `monitor.py:920`) | `diag` reports, `monitor` snapshot, `inspect-efficiency` | a failed status inside the report | left out |
| best-effort reads (`ask_cmd.py:358`, `diag_cmd.py:575`, `followup_cmd.py:285,626`, `monitor.py:187,276,412`, `profile_cmd.py:91`, `monitor_refresh.py:118`) | side facts | ignored or defaulted | left out |

The converted line is `ask`'s, because `run work` also reaches the fallback and launches providers. In it, and so for
`ask` too, `peerhub diag health` gains `--db PATH` when `--db` was explicit:
```
[storage_busy] STORAGE BUSY: database is locked; retry after the lock clears, but inspect the stream (peerhub --db <store path> diag health) before replaying provider work; next: peerhub explain storage_busy
```

**Snapshot reads.** `update --plan` reads in one of three ways, at most 4 tries, 0.1 s apart, 500 ms busy timeout:
- `-wal` and `-shm` both exist: the normal read, in one transaction (as today).
- Any other sidecar (a lone `-wal` or `-shm`, or `-journal`): no read. Never READY from such a try.
- No sidecar: the immutable read, accepted only if the signature and sidecar check still pass (as today).

After an immutable read, whether it returned or raised, check signature and sidecars first. If either changed, discard
the result or the error and retry: today a read that raises skips this check (`update.py:433-439`). Only an error on an
unchanged file keeps today's code. Also retried: a lock, a sidecar, and an open that failed while the sidecar set
changed. Each try reads the `workspace.generation` marker again. Permission, disk and marker-file errors are not retried and keep today's code. The last try's cause picks the
message (rc 4): a sidecar gives `store_unsettled`, a lock or a change `storage_busy`.
```
[storage_busy] Store stayed busy through 4 reads; run the command again; next: peerhub explain storage_busy
[store_unsettled] Store sidecar files did not settle (core.db-wal). Stop the programs that use the store and run this again; if the file is still there, copy the store with its sidecars before changing anything; next: peerhub explain store_unsettled
```
`--stale-roots` stays as strict as today (no retry, never reads beside a sidecar); rc 4 and texts stay, codes change:
sidecars `diag_unavailable` -> `store_unsettled`, "Store changed during the read" -> `storage_busy`. Both commands'
`--json` keep their status (`UNAVAILABLE`, `FAILED`) and `error`, and add `"error_code"`.

New registry row `store_unsettled`. Meaning: `Store sidecar files did not settle: a program may be using the store, or a crash left them.`
argv: `peerhub update --plan` (lists PeerHub processes even when the read fails). Avoid: `Do not delete -wal or -journal files; they can hold committed data.`

### R5 (rc unchanged; before: read from code)
The full line (`--quiet`, `--response-out`), then `--json`:
```
ASK-RESULT rc=0 state=OK ... started_at=2026-12-23T02:38:23Z ms=81000 ... denied="Read: D:\\x\\a.md,Bash: ls" denied_outside_roots="Read: D:\\x\\a.md" scratch_unavailable="restricted_token_access" ...
```
```json
{"started_at": "2026-12-23T02:38:23Z", "ms": 81000, "denied_actions": ["Read: D:\\x\\a.md", "Bash: ls"],
 "denied_outside_roots": ["Read: D:\\x\\a.md"],
 "test_scratch": {"status": "unavailable", "reason": "restricted_token_access", "affected_tmp_path": "NOT RUN"}}
```

- `started_at`: on every full `ASK-RESULT` line that has `ms`, and on the `--json` result of an executed ask. The
  default one-line summary is unchanged. Take it where `ask_started_at` is set (`ask_cmd.py:788`), from `datetime`
  (tests replace `ask_cmd.time`). A replay shows its own call. `--json` also gains `ms`, computed as the line's is.
- `denied_outside_roots`: cc only. An entry of `denied_actions` whose `file_path`, `notebook_path` or `path` is, after
  resolving links and case, outside `-w`, every `--add-dir` and the ask scratch. Classify the raw `tool_input`, before
  redaction and the 120-character cut (`cli_runtime.py:1173`), and list the cut string. `pattern` and shell commands
  are never classified; any doubt, or an entry with the same cut string that is inside, leaves it out. It says where
  the path is, not why cc refused it.
- `notebook_path` joins `_CC_DENIAL_DETAIL_KEYS` (`cc.py:380`): today that entry is only `NotebookEdit`.
- `test_scratch` is stored today but not returned. The line shows `scratch_unavailable` only when it is unavailable;
  the notice already injected into the peer's prompt gains the reason. No launch line.
- Both new result keys join the three key lists in `ask.py` (207-211, 213-215, 229-231), so a replay has them.
  `--receipt-only` does not change. Batch rows gain `test_scratch`, not the path list (`batch.py:671`).

### R6
| Where | Text after |
|---|---|
| refusal when this request already has its own record (dry run, retry of an uncertain ask, cancelled retry; `ask.py:660`) | `This prompt is stored as record <id>; this call launched nothing.` plus, by the rule below, `An earlier attempt may have run: inspect the workspace before submitting it again.` The blocker, inspect and new-stream text stay. |
| the same refusal with nothing stored | `Nothing was stored or launched for this prompt.` (unchanged) |
| the refusal for a prompt queued behind an earlier turn | The queued-behind text (`queued_peer` set, `ask.py:662-663`, `2088`) is unchanged. |
| a later ask closes a follow-up batch's prompt (the store has that batch) | `It was a queued follow-up batch: do not send it as a new ask. The caller that queued it can see its entries with peerhub --db <store path> followup list <stream>. Do not queue text again while its entry is pending or claimed; cancel a held entry before queuing its text again.` |
| the same for a `run-` request whose run exists | `It was a detached run's prompt: check the run before submitting that work again. The caller that submitted it sees it in peerhub --db <store path> run inbox once it has finished or is held, until acknowledged (needs PEERHUB_RUN_WORKER=1).` |
| `run_disabled` line and its guidance entry (`recovery.py:739`) | `set PEERHUB_RUN_WORKER=1 to turn them on` (drop `after row 101 approval`) |
| `sandbox --help`, `grant-read` summary | `Grant Codex sandbox users and all local users inheritable read and execute access to a directory` |
| `diag --help`, `--plan` | add `Scripts read --plan --json; the text table is for people and may change.` |

"Stored" means `_request_record` finds this request's record, not `prompt_stored`, which is False at `ask.py:1882`
even then. `<id>` is that record, not the blocking one; the callers pass it to `_blocked_receipt`. Add "may have run"
if any delivery of it is not NOT_STARTED or has an open invocation (`open_invocation`: certainty stays NOT_STARTED
while one is open), or if this cannot be read. An ordinary retry while running raises `claim_held` and is unchanged, as
is the "held by delivery" receipt for a reserved job (`ask.py:634-645`), which the CLI gets and which says to inspect.
The two closed-prompt texts replace "Send it again with a new request ID" on stderr (`ask_cmd.py:819`) and in the
result stored for the closed ID (`bridge_delivery.py:353`). Results already stored keep the old words.

## Compatibility

| Change | Who may parse the old form | If they do nothing |
|---|---|---|
| R1 rc and `--json` | a loop draining `followup list` or `record read`; readers of `entries` | rc 1 and no `entries` key for a stream that does not exist |
| R2 | a script reading stdout without `--json` | empty stdout; rc unchanged |
| R3 | tools matching `peerhub explain invalid_arguments` | the match fails; code and rc stay |
| R4 | logic keyed on `delivery_failed` rc 1, `storage_corrupt` or `diag_unavailable` | new codes; a lock is now rc 4 |
| R5 | a reader taking `ASK-RESULT` values by position; a match on the entry `NotebookEdit` | keys are inserted, `key=value` readers are unaffected; the entry gains its path |

The changelog lists R1, R2 and R4 under "Changed" with old and new codes. `tools/event_shape_probe.py:280` checks
the `record read` return code, or it would save the NOT_FOUND object as records.

## Tests
Each fails today for the reason given.
| Test | Today |
|---|---|
| `followup list` unknown stream, on a store with and without follow-up tables; `record read` unknown stream | rc 0 |
| `offset get`, `record append` unknown stream and peer, text and `--json` | `delivery_failed` |
| `result` (`unknown_id`, `scope_changed`) and `diag health --stream NOSUCH` without `--json`: empty stdout | stdout has text |
| every parser node with an unknown option names that node; `diag --plan health` names `diag --help` | names `explain` |
| busy (a lock injected once as `OperationalError("database is locked")`; a real WAL writer does not block the read): `record append`, `session list`, `monitor repair`, `run work` before any launch: `storage_busy` rc 4, with the replay warning | `delivery_failed`, `diag_unavailable`, `storage_corrupt` |
| `update --plan` with a lock and with one change during the read returns the plan | `storage_corrupt` |
| immutable read raises `database disk image is malformed` while the file changes: the retry returns the plan | `storage_corrupt` |
| `update --plan` with `-wal` and no `-shm`: never READY, `store_unsettled` | `storage_corrupt` |
| `--stale-roots` beside sidecars: `error_code` `store_unsettled` | no key |
| uncertain retry and dry run of a stored request: says stored; with a started attempt adds "may have run" | "Nothing was stored" |
| `ask()` without orphan receipts retries a reserved job still NOT_STARTED: stored, and "may have run" | "Nothing was stored" |
| closed follow-up and run prompts: the new texts on stderr and on replay | "new request ID" |
| cc result with an outside `Read`, an inside one, an outside `Glob` path, a `NotebookEdit` and a `Bash` denial; a long path; also on replay | no key |
| failed scratch probe: line, `--json`, replay, batch row | not exposed |
| the full line and `--json` have `started_at`; `--json` has `ms` | no key |

Guards that pass today: an existing stream with no entries stays rc 0; entries without a stream row still list; a
damaged file stays `storage_corrupt`; `--deliver-followups` behind a closed prompt reports `held` under the same
binding and `skipped binding_changed` under another; the recovery `check()` helper asserts the exit code; the default
one-line summary has no `started_at` (`test_compact_ask.py:54-55` pins it).

`test_diag_roots.py::test_active_wal_is_left_untouched` and the `result --json` and `show ask` tests stay green. Update:
- `test_cli_recovery.py`: a `check()` call for `store_unsettled` (`--stale-roots` beside a sidecar) in
  `_standalone_validation_error_codes`; not a `DIRECT_CLI_ERRORS` row (keyed by exception name, set equality).
- `store_unsettled`: its row in the shared-code table (`recovery.py:893`); regenerate `docs/guidance-reference.md`.
- Goldens: `tests/golden/cli/help/sandbox.txt`, `help/diag.txt`, `explain/run_disabled.txt`, `explain/storage_busy.txt`,
  `explain/exit-codes.txt`, new `explain/store_unsettled.txt` (every registry code is captured, `cli_snapshot.py:78-87`).
- Part 2: `test_integration_manifest.py:316` strips `started_at` as well as `ms` from the `--quiet` line.

New rows in `docs/requirements.md`: `R-unknown-id-error` (R1, R2), `R-usage-error-help` (R3), `R-store-code` (R4),
`R-receipt-facts` (R5), `R-refusal-text-true` (R6). Update `R-followup-cli` and `R-ask-unstarted-closed`.

## Documents
- `docs/commands.md`: R1, R2, R4, the receipt keys; `update --plan` waiters test `status == "READY"`. Line 73 gets the
  follow-up and run exceptions; line 144, under another binding: `ask --deliver-followups` reports `skipped binding_changed`; only `run work` holds the entry.
- `lessons.toml` exit-codes lesson and the `storage_busy` meaning (`recovery.py:903`): every converted command.
- `docs/collaboration.md`: PROBE first checks the task's inputs exist (#1291.1); a review brief states the writer's
  grant, and a mandatory finding cites file and line or a failing input (#1279.6).
- `README.md` install: give PeerHub its own environment (#1291.8).

## Order of work
1. **Messages and exit codes:** R1-R4 and R6 with their rows, tests, goldens and documents.
2. **Receipt facts:** R5 with its row, tests and documents.

## Review points not taken as written
| Point | Instead | Evidence |
|---|---|---|
| warn when a git dir is outside `-w`, `--add-dir` and config roots (#997.7) | no warning; `adapters/cx.md:154` stays | roots can come from config layers `resume_roots` gives up on (`cx.py:535-576`); kept allow rules run outside the sandbox (`exclusive_root.py:175`) |
| classify only `file_path` and `notebook_path` | `path` too, never `pattern` | Glob and Grep name their folder in `path` (`cc.py:380`), the #997.5 case |
| "follow-ups are still in the queue"; "an entry not yet held is still queued" | "do not queue while pending or claimed" | an entry not held may be cancelled or delivered (`followup_queue.py:426,617`) |
| denial facts in batch rows | `test_scratch` only | rows carry no paths (`batch.py:671`) |
| "the caller can see it with `peerhub run inbox`" | adds when it is listed | the inbox has only finished or held runs not yet acknowledged (`run_worker.py:130-140`) |
| test the refusal with a reserved job | through `ask()` without orphan receipts | the CLI gets the "held by delivery" receipt first (`ask.py:634-645`) |

Also not built: a `diag` scratch line, `show ask` changes, a shared-environment warning, #1325's half-written cancel.

## Not known
- Whether a write probe under `codex sandbox` could decide the commit question; it would write into the git folder.
- How a leftover sidecar is best cleared. This change adds no `store_unsettled` lesson.
- Whether cc always gives an absolute `file_path`. A relative one resolves against `-w`, else it is left out.
- Whether a damaged file in other non-ask commands still answers `delivery_failed`. Not probed, not in this design.
