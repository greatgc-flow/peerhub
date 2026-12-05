# Timeout policy and downstream streams for 0.30.4

> Historical design and implementation record. See [ask timeout policy](../../config-hierarchy.md#ask-timeouts) and [interrupted ask recovery](../../monitor.md#recover-an-interrupted-ask) for current operations.

#536 from 0.30.3 (`d05ee2d6`). PeerHub reports facts. The caller decides.

## Current inventory

Seconds. Paths are relative to `peerhub/`. Bare line numbers repeat the last path. “No” means no receipt limit.

| Clock | Value and source | Override | Receipt today |
| --- | --- | --- | --- |
| CLI ask total | 600 (`cli/ask_cmd.py:53`). | `--timeout-seconds` | Dry run (`extensions/ask.py:635`), sometimes error text. |
| Python ask total | 60 (`extensions/ask.py:416`). | `timeout_s` | Same as CLI. |
| Batch total | 600 (`extensions/batch.py:31`, `:211`, `:392`). | Row `timeout_s` or `--to --timeout-seconds` (`cli/batch_cmd.py:47`, `:74–78`). | No. |
| Adapter/process total | 120 (`extensions/adapters/process.py:18`, `:165`, `:507`, `extensions/adapters/cli_runtime.py:56`, `extensions/adapters/api.py:193`). Exec confirmation min(5, remaining) (`extensions/adapters/process.py:288–291`). | `timeout_s` or ask. | No. |
| Pipe silence | Off (`cli/ask_cmd.py:55`, `extensions/ask.py:417`, `extensions/adapters/cli_runtime.py:55`, `extensions/adapters/api.py:192`, `extensions/adapters/process.py:166`, `:508`). | Ask flag or `silence_timeout_s`. | Dry run (`extensions/ask.py:636`) or error text. |
| HTTPS | Total for call, min(total, armed silence) per operation (`extensions/adapters/api.py:443`, `:462–466`). | Same options. | Both triggers report total (`:252–254`). |

Lease and watchdog inputs. Fixed means no task override.

| Clock | Value and source | Override | Receipt today |
| --- | --- | --- | --- |
| Lease/watchdog | Ask total + 60 (`extensions/ask.py:666`), batch total + 30 (`extensions/batch.py:500`, `:537`). | Total, Python batch `grace_s`. | Watchdog reason. |
| Admission/quota | 120 (`cli/ask_cmd.py:225`, `:251`), 1 quota head start (`cli/monitor_refresh.py:24`, `:123`). | Fixed. | Admission warning. |
| ag probes | 10 each, ×2 at CPU ≥80%, one help retry, locks ≤20/40 (`extensions/adapters/ag_transport.py:13`, `:39–51`, `:73`, `:99–105`, `core/load_limits.py:13–15`, `:66–68`). | Fixed. | Probe error. |
| Native/probe teardown | Kill 10 (`extensions/process_tree.py:14`), reap 10 or 0.2, drain 5 or 0.2, display 0.1, poll 0.02 (`extensions/adapters/process.py:446–477`). | Kill helper `timeout`, others fixed. | Failure evidence. |
| Snapshots/storage | Git ≤3 × 10 per snapshot (`extensions/workspace_changes.py:19`, `:117–126`). SQLite 30 per lock (`core/store.py:125`, `extensions/bridge_claims.py:84`, `extensions/ask.py:323`). | Core `busy_timeout_ms`, others fixed. | No. |

## Policy, inputs and compatibility

One source, `[ask_timeouts.<class>]` in `peerhub/config_data/model-defaults.toml`, with `total_seconds`, `silence_seconds` and optional `silence_by_adapter.<kind>`. Per field, flags/Python > execution workspace `.peerhub/config/models.toml` > global `${PEERHUB_CONFIG_HOME}/models.toml` (default `~/.peerhub/config/models.toml`) > packaged. Follow #533 profile discovery. Adapter silence wins within a layer. An omitted class uses `other` for policy only. `batch --to` defaults to `review` and accepts both flags.

`ask()` defaults both durations to `UNSET`. In `ask_cmd.py:55`, use a custom converter for silence that parses positive seconds or maps `off` to `None`. Preserve `UNSET` as the default for both omitted flags. Manifest omission inherits and `"silence_timeout_s": "off"` disables. JSON null is invalid. Python `None` disables silence. Reject zero for either clock, `None` for total, booleans, nonfinite/negative times and unknown classes, adapter kinds and keys before writes or dispatch. At `ask.py:436`, check `silence_timeout_s is not UNSET` before resolution. A supplied runtime owns silence, including off.

| Class | Total |
| --- | ---: |
| vote, review, plan | 1800 |
| lookup, other | 600 |
| implement | 3600 |

Silence defaults to off for every class and adapter. Config and CLI can arm it. Calibrate later from tail output gaps, including buffered cx calls and censored timeouts. Read-only `profile stats` showed standard P50s of 12–54 s and cx.deepthink P50 of 784 s (550 mixed-class asks). Carbon review P50 was 972 s (`docs/adapters/ag.md:39`). Vote uses the review total until per-class P90 exists. Lookup allows for slower runs. Review/plan and implement use #350’s low/high values.

**Python callers.** Unclassified direct `ask` (60 s), CLI/API targets, `BoundedProcess` and `run_bounded` (120 s) use packaged `other`. In-tree paths are `run_ask`, batch child/preview and adapter delivery. `common.probe_cli`, `cli/update.py`, `tools/model_ping.py` and `tools/cli_option_probe.py` pass explicit budgets. Reject zero before low-level spawn.

**Test impact.** No fake-clock pins found for implicit 60/120 runtime limits. `test_ask_resource_gate.py` pins 120 s admission. `test_store_efficiency.py::test_reap_rechecks_dead_wrapper_at_snapshot_time` seeds lease expiry. `test_t1_adapters.py`, `test_ag_stdin_stream.py` and `test_native_terminate.py` omit 120 without duration assertions. ca/oa/ga fixtures pass 120 explicitly. Update `test_batch_cli.py:333`, `test_cli_ask_dry_run.py`, generated `--help`, `docs/lessons.md:20` and `:53` and packaged lessons in the same PR.

## Batch transport and deadlines

Resolve before batch launch. Pass bounded, versioned JSON via child-only `PEERHUB_BATCH_TIMEOUT_POLICY` in `Popen(env=…)`, with values, provenance and batch/task, store, stream/request and peer/workspace scope. Child pops it at entry and rejects bad scope or conflicts. Scrub case-insensitively after merges in `cli_runtime.py:112` and `api.py:331`, including probes and nested asks. Document per `docs/co-change.md`. Parent and child share the snapshot.

Use named bounds. One shared native teardown budget is ceil(10 kill + 10 reap + 5 drain + 0.1 display + 0.02 poll) = 26. Cold busy ag setup is 20 + 40 lock waits + 3 × (20 probe + 26 teardown) = 198. Count pre-call time because `api.py:248–251` calls before yielding `started`.

- Lease = max(resolved total, runtime-reported total) + 345 (quota 1 + ag 198 + snapshots 60 + teardown 26 + storage/settlement 60). Use the resolved total alone if the runtime limit is unknown. Use one storage deadline across waits. Refresh before invocation and bound advisory work. Expiry fences writes. Process death requires separate evidence.
- Batch watchdog from spawn = total + 495 (lease margin + admission 120 + startup/pre-claim 30). Exclude parent queue and post-watchdog cleanup. Python `grace_s` cannot shrink the built-in worker allowance. Fake-clock test the cold busy path. Without durable terminal proof watchdog expiry yields `UNCERTAIN`.

## Detection, receipts and storage

Shared code reads `silence_mode` from `ProviderTraits`/`RuntimeTarget`. cc/cx/ag/ca `pipe_activity` starts at launch and resets on nonempty stdout/stderr reads, including partial lines. Total starts at launch. HTTP `socket_operation` uses min(total, armed silence) per operation and total for the exchange. Socket expiry is silence only if armed, silence < total and total has yet to expire. Total wins ties. Ignore late results.

In `cli_runtime.py:461–463` and `api.py:350–353`, emit or return `timeout` for silence, carrying the `silence` trigger, limit, confirmation and any `background_cause`. Bridge settlement still treats a timed-out invocation as uncertain.

JSON `timeout_policy` carries `class`, `total_seconds`, `silence_seconds` (null if off), `silence_mode` (`off`, `pipe_activity`, `socket_operation`, `unknown`), HTTPS `socket_timeout_seconds` and `sources` (layer and key/file or argument). Text shows limits, mode and layer. Preview/blocked show planned policy. `timeout_event` has `kind` (`total`, `silence`, `batch_watchdog`), `limit_seconds`, `termination_confirmed` (true/false/null). Preserve `background_cause`. A timeout after possible invocation keeps `STARTED` or `MAY_HAVE_STARTED`, with `uncertain`, offset held and session tainted where applicable. Preserve proven pre-start failures and `R-ag-invalid-model-refusal`.

Persist applied policy in `bridge_evidence.detail.timeout_policy` on `about_to_invoke`. Store trigger/cause in `runtime_timeout` detail. Replay stored values outside request identity. A new reader shows unknown for missing or malformed policy, with no backfill. Keep Core schema 4 and `refuse_future_schema` as-is. The additive JSON permits older writers. They ignore the `Stream.metadata` reservation digest and can append to a reserved zero-record stream. Accept that limit until the shared venv is upgraded.

`blocked_by` includes Record, delivery, certainty, cause and nullable `timeout_event`. Read legacy `runtime_timeout` limit, confirmation and cause when present. Use null for unknown fields and evidence kind for unreadable cause. Include available fields in batch.

## Caller-wait expiry and recovery

There is no `caller_wait_expired` outcome. Use `diag running` in the same store first, including when a second ask returns `ask_claim_held`. Wait for settlement, then send the identical command and request ID. A killed ask emits no receipt itself.

- **C1. Reply committed.** Identical request replays it. A closed caller pipe after settlement yields a nonzero CLI exit for printing alone. The stored delivery stays valid and replayable.
- **C2. Peer finished, reply lost before commit.** The reply is unrecoverable. Preserve uncertainty and hold the offset. Use `diag health --stream OLD` to inspect the block and workspace effects, and offer a downstream name once the old invocation is stopped. The caller prepares the new prompt.
- **Killed caller in 0.30.4.** Reaping leaves a surviving provider's claim alone. Diagnostics report orphan running, `UNCERTAIN` and `termination_confirmed=null`. Once the tree is verified gone, later receipts show `processes_dead`, `UNCERTAIN` and `termination_confirmed=null`. `monitor repair` can reap stale claims, then health offers `monitor abandon` preview for eligible stranded `STARTED` turns. HTTPS wrapper death ends the local worker. Remote completion stays unknown.

## Downstream stream names and reservation

Require blocked/TAINTED evidence and no live claim or live/unverified local invocation on the predecessor. `preview_gate` can report `blocked_uncertain` during live execution. Suppress suggestions then and show `diag running`. Otherwise show `diag health --stream OLD` with the same `--db` and `--peer` as needed. Recheck under the launch fence. Predecessor and initial downstream claims exclude each other at admission.

Health, preview and receipt show read-only `downstream` with `from_stream`, `suggested_stream` and reason. Pick smallest unused `<old>~N` from 2, counting closed IDs. Check `startswith(old + "~")` and full suffix `^[1-9][0-9]*$`, N ≥2. `lane~2` yields `lane~2~2`. List recorded children. Render PowerShell and Git Bash argv with literal `~` and one token for `--stream=-lane~2` or `--downstream-of=-lane~2`.

Opt in with `ask --downstream-of OLD --stream CHILD --fresh` and a new request ID/prompt. Reject `--session` with `--downstream-of`. Atomically create the child with `Stream.metadata.from_stream` and request digest (lineage, child, old, author, key, target, body and immutable ask options). While empty, `prompt_guard` verifies the digest for every ask, including plain asks. Collision returns a new candidate before launch. Only the identical request can adopt an interrupted reservation. `--downstream-of` is immutable on replay. Later new requests can omit it. Child history, claims and offsets are independent.

## Proposed requirement rows and pins

Use fake clocks, fake processes and an offline store. Keep existing owner pins.

| Row | Pinning test |
| --- | --- |
| `R-ask-timeout-policy` | `test_timeout_layers_and_batch_worker_agree` pins UNSET/off/zero/null, all packaged silence off, custom runtimes, and parent/child/preview parity with scrub. Fake a 1500 s deepthink vote (9th of 10 sorted fixture times, nearest-rank P90) and assert delivery within 1800 s. |
| `R-ask-timeout-detection` | `test_timeout_clocks_and_settlement` pins partial/buffered reads, timeout event mapping, HTTP silence conditions, ties/drip, background cause and held offset. `test_worker_and_claim_budget` injects admission, cold probes, API before `started`, a runtime total above resolved total and teardown. |
| `R-ask-timeout-receipt` | `test_timeout_receipt_survives_overlay_change` pins replay, older writer tolerated with `unknown` in the new reader, legacy blockers, missing child receipt and unconfirmed kill. `test_caller_loss_recovery` pins nonzero pipe exit and C1 replay, C2 downstream recovery and live-provider reaper refusal. |
| `R-stream-downstream-name` | `test_downstream_collision_and_replay` covers live-claim suppression, taint/blocked parity, closed/nested IDs, PowerShell and Git Bash argv round trips, concurrent predecessor/child launch, plain-ask theft before first append and identical replay. |

## Orphan deadlines (0.30.5, #563)

The native launch gate also covers Windows and `ca`. Windows assigns the gate
process to a private named Job Object before approval. The reaper starts
detached and requests breakaway from an enclosing job. If that job forbids
breakaway, the reaper and launch remain subject to the enclosing job's
lifetime. On POSIX the reaper and provider use separate sessions. The reaper
checks the provider session against its recorded leader identity and uses
pidfds for signals when available. An unverifiable session keeps its claim.

The launch reservation records the process tree and monotonic total deadline.
The reaper and `reap_dead_asks` both verify the workspace generation, claim and
invocation before affecting the tree. They persist the deadline decision before
signalling, record a total `runtime_timeout` after a recorded deadline signal and
verified cleanup, and record `processes_dead` when exit is the only evidence.
The claim expires after verified cleanup. The offset and uncertainty survive.

## Rejected alternatives

Per-profile precedence waits for tail data. Requiring an explicit total for all custom runtimes would break existing callers. Caller expiry alone supplies no execution evidence. Automatic fork or retry can duplicate partial effects.
