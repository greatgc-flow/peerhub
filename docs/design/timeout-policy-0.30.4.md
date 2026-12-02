# Timeout policy and downstream streams for 0.30.4

Remaining scope of #536 at `d05ee2d6` (0.30.3). PeerHub reports limits, outcomes and available actions. The caller decides.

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

`ask()` defaults both durations to `UNSET`. Missing CLI flags pass `UNSET`. Only `--silence-timeout-seconds off` passes `None`. Manifest omission inherits and `"silence_timeout_s": "off"` disables. JSON null is invalid. Python `None` disables silence. Reject `0` for either clock and `None` for total, also booleans, nonfinite/negative times and unknown classes, adapter kinds and policy keys before writes/dispatch. At `ask.py:436` check `silence_timeout_s is not UNSET` before resolution. A supplied runtime owns silence, including off. Explicit total still sizes its lease.

| Class | Total | Silence for cc/cx |
| --- | ---: | ---: |
| vote | 900 | off |
| review | 1800 | 600 |
| lookup | 600 | 300 |
| plan | 1800 | 600 |
| implement | 3600 | 1200 |
| other | 600 | off |

Default silence is off for other adapters. Read-only `profile stats` gave standard P50s of 12–54 s and cx.deepthink P50 784 s (550 asks, mixed classes). Carbon review P50 972 s (`docs/adapters/ag.md:39`). Vote covers deepthink. Lookup leaves headroom above standard P50. Review/plan and implement use #350’s low/high values. Per-class store data was unavailable. Calibrate provisional cc/cx silence with upper-tail durations and output gaps by class and adapter, including censored timeouts. A buffered cx tool can look silent.

**Python callers.** The 60 s ask and 120 s direct CLI/API target, `BoundedProcess` and `run_bounded` defaults become packaged `other` for unclassified direct calls. In-tree paths are `run_ask`, batch child/preview (`build_ask_target`), and adapter delivery. `common.probe_cli`, `cli/update.py`, `tools/model_ping.py` and `tools/cli_option_probe.py` keep explicit budgets. Reject zero before low-level spawn (previously it could expire at launch).

**Test impact.** No fake-clock pins found for implicit 60/120 runtime limits. `test_ask_resource_gate.py` pins 120 s admission. `test_store_efficiency.py::test_reap_rechecks_dead_wrapper_at_snapshot_time` seeds lease expiry. Omitted 120 is exercised, without duration assertions, by `test_t1_adapters.py` (output cap/redaction), `test_ag_stdin_stream.py` (stdin chunking) and `test_native_terminate.py` (unconfirmed kill). ca/oa/ga fixtures pass 120 explicitly. Update `test_batch_cli.py:333` and `test_cli_ask_dry_run.py`. Generate `--help` from packaged class defaults, explain overlays and update `docs/lessons.md:20` and `:53` and packaged lessons in the implementation PR.

## Batch transport and deadlines

Resolve before any worker launch. Pass bounded, versioned JSON in `Popen(env=…)` via child-only `PEERHUB_BATCH_TIMEOUT_POLICY` with values, provenance and batch/task, store, stream/request and peer/workspace scope. Child consumes and removes it at entry, rejecting bad scope or conflicts. Scrub case-insensitively after merges in `cli_runtime.py:112` and `api.py:331`, including for probes and nested asks. Document it per `docs/co-change.md`. Parent/child keep the same snapshot through overlay changes.

Use named bounds. One shared native teardown budget is ceil(10 kill + 10 reap + 5 drain + 0.1 display + 0.02 poll) = 26. Cold busy ag setup is 20 + 40 lock waits + 3 × (20 probe + 26 teardown) = 198. Count pre-call time because `api.py:248–251` calls before yielding `started`.

- Lease = total + 345 (quota 1 + ag 198 + snapshots 60 + teardown 26 + shared storage/settlement 60). Apply the shared storage deadline across waits. Refresh before invocation while fenced, and bound or skip advisory work. Expiry fences writes. Process death requires separate evidence.
- Batch watchdog from spawn = total + 495 (lease margin + admission 120 + startup/pre-claim 30). Exclude parent queue and post-watchdog cleanup. Python `grace_s` cannot shrink the built-in worker allowance. Fake-clock test the cold busy path. Without durable terminal proof watchdog expiry yields `UNCERTAIN`.

## Detection, receipts and storage

Expose `silence_mode` on `ProviderTraits`/`RuntimeTarget`. Shared code uses the trait. cc/cx/ag/ca `pipe_activity` starts at launch and resets on any nonempty stdout/stderr read, including partial lines. Total stays anchored to launch. HTTP `socket_operation` bounds each operation to min(total, armed silence) and bounds the whole exchange. Socket expiry is silence only when armed, silence < total and total has yet to expire. Total wins ties. Ignore late HTTP results.

JSON `timeout_policy` carries `class`, `total_seconds`, `silence_seconds` (null if off), `silence_mode` (`off`, `pipe_activity`, `socket_operation`, `unknown`), HTTPS `socket_timeout_seconds` and `sources` (layer and key/file or argument). Text shows limits, mode and layer. Preview/blocked show planned policy. `timeout_event` has `kind` (`total`, `silence`, `batch_watchdog`), `limit_seconds`, `termination_confirmed` (true/false/null). Preserve `background_cause`. A timeout after possible invocation keeps `STARTED` or `MAY_HAVE_STARTED`, with `uncertain`, offset held and session tainted where applicable. Preserve proven pre-start failures and `R-ag-invalid-model-refusal`.

Persist applied policy as `bridge_evidence.detail.timeout_policy` on `about_to_invoke`, with the invocation marker. Record actual deadline and local process identity before provider effects. Store trigger/cause in `runtime_timeout` detail. Replay stored values outside request identity. Legacy absent/malformed policy reads unknown, with no backfill. No schema bump (lead decision 2026-12-03): the field is additive JSON, and a Core 4→5 stamp would fence every session still on an older PeerHub out of the shared store. An older writer does not arm the new guards; this is accepted until the shared venv is upgraded, and a later release may stamp 5 once no older writer remains.

`blocked_by` contains Record, delivery, certainty, cause and `timeout_event`. Non-timeout uses null. Legacy `runtime_timeout` recovers numeric limit and confirmation when present, preserves old cause and uses null for unknown fields, including ambiguous kind. Fall back to evidence kind if unreadable. Include available fields in batch rows.

## Caller-wait expiry and recovery

No `caller_wait_expired` outcome. A surviving ask settles normally. A killed ask emits no receipt. On a second ask, `ask_claim_held` leads to `diag running` in the same store first. Later receipts and diagnostics distinguish these cases.

- **Tree gone.** Reap verified death as `processes_dead`, `UNCERTAIN`, `termination_confirmed=null` unless PeerHub verified its kill. `monitor repair` can release stale claims, then `diag health --stream OLD` shows cause and workspace evidence. Offer `monitor abandon` preview only for eligible stranded `STARTED`. Hold offset and preserve certainty. Identical request replays committed terminal work.
- **Ask gone, peer survives.** Report orphan running, `UNCERTAIN`, `termination_confirmed=null`. Keep the fence even after lease expiry. Arm a local independent reaper before opening the provider launch gate, including ca. It survives ask-only death and kills the verified tree at the stored total deadline even on an idle store. Use an OS handle and recheck the invocation/generation before committing cleanup evidence. A sweep can repair missed evidence. Unverified cleanup keeps the blocker and `diag running` path. Once stopped, use the dead path. HTTPS wrapper death ends the local worker. Remote completion remains unknown.

## Downstream stream names and reservation

Blocked/TAINTED naming requires positively established blockage or taint and no live claim or live/unverified local invocation anywhere on the predecessor. `preview_gate` can say `blocked_uncertain` during live execution. Suppress suggestions then and show `diag running` first. Otherwise show `diag health --stream OLD` for the same `--db`, with `--peer` as needed. Recheck under the launch fence. Predecessor and initial downstream claims exclude one another at admission so a tainted predecessor cannot race the child.

Health, preview and receipt share read-only `downstream` with `from_stream`, `suggested_stream` and reason. Use smallest unused `<old>~N` from 2, including closed IDs. Validate `startswith(old + "~")` then full suffix `^[1-9][0-9]*$`, N ≥2. `lane~2` yields `lane~2~2`. Report children from metadata. Render argv for PowerShell and Git Bash, keeping `~` literal and `--stream=-lane~2` or `--downstream-of=-lane~2` one token.

Caller opts in with `ask --downstream-of OLD --stream CHILD --fresh` and a new request ID/prompt. Reject `--session` with `--downstream-of`. Atomically create the child with `Stream.metadata.from_stream` and a digest of scoped immutable request identity (lineage, child, old, author, key, target, body and immutable ask options). While zero records exist, `prompt_guard` checks the digest for every append by ask, including plain asks. Collision returns a new candidate before launch. Only the identical request can adopt its interrupted reservation. `--downstream-of` is immutable on replay and must be repeated. Later new requests can omit it. Child history, claims and offsets start independently.

## Proposed requirement rows and pins

Use fake clocks, fake processes and an offline store. Keep existing owner pins.

| Row | Pinning test |
| --- | --- |
| `R-ask-timeout-policy` | `test_timeout_layers_and_batch_worker_agree` covers UNSET/off/zero/null, custom runtime validation, deepthink vote at 784 s with 900 s total, and parent/child/preview parity including environment scrub. |
| `R-ask-timeout-detection` | `test_timeout_clocks_and_settlement` covers partial and buffered pipe reads, ties, all HTTP silence conditions, drip, background cause and held offset. `test_worker_and_claim_budget` injects admission, cold probes, blocked-before-start API and teardown. |
| `R-ask-timeout-receipt` | `test_timeout_receipt_survives_overlay_change` covers durable/replayed policy, v4 legacy, older writer refusal, non-timeout and old timeout blockers, missing child receipt and unconfirmed kill. |
| `R-ask-orphan-deadline` | `test_caller_loss_recovery` distinguishes live wrapper, tree gone, orphan alive past claim expiry and unconfirmed identity. Verify kill at stored deadline with no later caller and no dispatch on second ask. |
| `R-stream-downstream-name` | `test_downstream_collision_and_replay` covers live-claim suppression, taint/blocked parity, closed/nested IDs, PowerShell and Git Bash argv round trips, concurrent predecessor/child launch, plain-ask theft before first append and identical replay. |

## Rejected alternatives and owner questions

Reject per-profile precedence in favor of 900 s votes, universal silence because of buffering, caller expiry as execution evidence and automatic fork/retry because effects may persist. Owner review remains on provisional cc/cx silence.
