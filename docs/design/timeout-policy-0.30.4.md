# Timeout policy and downstream streams for 0.30.4

Remaining scope of #536 at `d05ee2d6` (0.30.3). PeerHub reports limits, outcomes and available actions. The caller decides what to do.

## Current inventory

Times are in seconds. Paths are relative to `peerhub/`. A bare `:N` repeats the preceding path. “No” means the completed receipt omits the threshold.

| Clock | Current value and source | Override | Receipt today |
| --- | --- | --- | --- |
| CLI ask total | 600 `cli/ask_cmd.py:53`, `:356`. Help at `:54` gives advice (1800–3600, 7200). | `--timeout-seconds` | Dry-run JSON (`extensions/ask.py:635`), sometimes error text. |
| Python ask total | 60 `extensions/ask.py:416`. | `timeout_s` | Same as CLI. |
| Batch task total | 600 `extensions/batch.py:31`, `:49`, `:211`, `:392`. | Row `timeout_s` or `--to --timeout-seconds` (`cli/batch_cmd.py:47`, `:74–78`). | No. |
| Adapter/process total | 120 `extensions/adapters/process.py:18`, `:165`, `:507`, `extensions/adapters/cli_runtime.py:56`, `extensions/adapters/api.py:193`. Exec confirmation uses remaining total (`extensions/adapters/process.py:288–291`). | Python `timeout_s` or ask policy (`extensions/ask.py:512`). | No. |
| Pipe silence | Off `cli/ask_cmd.py:55`, `extensions/ask.py:417`, `extensions/adapters/cli_runtime.py:55`, `extensions/adapters/api.py:192`, `extensions/adapters/process.py:166`, `:508`. Both pipes reset it (`:221`, `:329`, `:443`). | Ask `--silence-timeout-seconds` or `silence_timeout_s`. No batch override. | Dry-run JSON (`extensions/ask.py:636`), native error text or `ca` flag (`extensions/adapters/cli_runtime.py:461–463`, `extensions/adapters/api.py:349–352`). |
| HTTPS | Whole call uses total. Socket limit is min(total, silence), or total if off (`extensions/adapters/api.py:443`, `:449`, `:462–466`). | Ask/constructor options above. | No. Both events report total (`:252–254`). |

`runtime_timeout` can store the limit (`extensions/bridge_delivery.py:330–339`). Text receipts show wall time (`cli/profile_stats.py:84–87`). Blocked receipts can read old cause payloads (`extensions/ask.py:268–305`).

Operational clocks on ask and batch paths. Fixed means no task override.

| Clock | Current value and source | Override | Receipt today |
| --- | --- | --- | --- |
| Batch watchdog | Total + 30 from launch (`extensions/batch.py:500`, `:537–543`). | Python `grace_s`. | Reason only (`:302–308`, `:550–551`). |
| Admission | Ask 120/poll 3 (`cli/ask_cmd.py:225–226`, `:251–265`). Batch poll 3/sample age 1, unbounded queue (`extensions/batch.py:32–33`, `:605–628`). | Fixed. | No, ask warning can show 120. |
| Lease | Total + 60 (`extensions/ask.py:666`), bare Bridge 30 (`extensions/bridge.py:14`), renewable (`extensions/bridge_claims.py:235–244`). | Total or bare Bridge `lease_sec`. | No. |
| Native teardown | Windows tree-kill 10 (`extensions/process_tree.py:14`, `:138–143`). Reap 10 or 0.2 after failed kill, shared drain/stdin 5 or 0.2 if alive, display join 0.1, runtime poll 0.02 (`extensions/adapters/process.py:268`, `:401`, `:425`, `:446–477`). | Kill helper `timeout`, others fixed. | Failure evidence only. |
| Batch teardown | Same kill helper, confirmation 5, poll 0.05, reader joins 5 each, exception reap 5 (`extensions/batch.py:462–476`, `:537–547`, `:589`). | Helper `wait_s`, others fixed. | Failure reason only. |
| `ag` probes | Version/help 10 each, ×2 at CPU ≥80%, one help retry, version lock ≤20, help lock ≤40 (`extensions/adapters/ag_transport.py:13`, `:39–51`, `:73`, `:99–115`, `core/load_limits.py:13–15`, `:66–68`). Lock poll 0.1, version timeout backoff 300 (`extensions/adapters/common.py:29`, `:400–417`, `:485`). | Fixed. | Probe error can cite duration. |
| Native discovery | Version/lock/help 20 (`extensions/adapters/cli_runtime.py:188`, `:205–207`, `:223`). | `discover(timeout_s=…)`. | Discovery only. |
| Quota pre-dispatch | Wait 1, advisory lock no-wait (`cli/monitor_refresh.py:24`, `:115`, `:123`). Probe 15 × load factor, version 3 × factor, account join margin 1 (`extensions/quota_capture.py:35`, `:62`, `:142`, `:272`, `:291–292`, `:317–334`). | Fixed on ask. | No. |
| Workspace/storage | Git snapshot 10 (`extensions/workspace_changes.py:19`, `:34`). SQLite busy waits 30 (`core/store.py:125`, `extensions/bridge_claims.py:84`, `:104`, `:162`, `extensions/bridge_ledger.py:86`, `extensions/ask.py:323`) or library default 5 (`extensions/ask.py:83`, `:103`, `:342`, `:461`, `:690`, `:778`, `:792`). | Core `busy_timeout_ms`, other waits fixed. | No. |

## Policy and starting values

Use `[ask_timeouts.<class>]` in `peerhub/config_data/model-defaults.toml`, with `total_seconds`, `silence_seconds` and optional `silence_by_adapter.<kind>`. Within a layer, adapter silence wins over class silence. Higher layers win per field, including `"off"` for silence. Before writes or dispatch, reject unknown classes, kinds, keys, booleans and times that are nonfinite or nonpositive. Identify the source and bad key.

Resolve once per attempt in order of precedence, CLI flags or Python arguments > workspace `.peerhub/config/models.toml` > global `${PEERHUB_CONFIG_HOME}/models.toml` (default `~/.peerhub/config/models.toml`) > packaged. Follow profile discovery (#533) from the execution workspace. Omitted class selects `other` for policy and remains unclassified in history. `batch --to` defaults to `review` and accepts both flags. Manifest `timeout_s` and new `silence_timeout_s` are explicit overrides. Accept `--silence-timeout-seconds off` and explicit Python `None` for off.

| Class | Total | Silence for `cc`/`cx` |
| --- | ---: | ---: |
| vote | 300 | 120 |
| review | 1800 | 600 |
| lookup | 600 | 300 |
| plan | 1800 | 600 |
| implement | 3600 | 1200 |
| other | 600 | off |

Class-wide silence defaults to off, including ag, ca and HTTPS. Read-only `python -m peerhub profile stats` showed standard ag/cc/cx P50s of 12–54 s and longer profiles up to 13m04s (cx.deepthink, 550 asks). Carbon review P50 was 16m12s (`docs/adapters/ag.md:39`). Store P50s mix classes. Per-class JSON was unavailable here, as were tail durations and output gaps. Vote and lookup give headroom above standard P50s. Review and plan take #350's low long-work value, implement its high value. `other` keeps the CLI/batch total. Silence windows are provisional for streaming cc/cx. See `docs/lessons.md:20`, `:48–54`, `:69–75` for silent ag, partial work and caller waits (#350/#312).

Replace the 600/600/60/120 and omitted-silence defaults. Direct built-in constructors and process helpers use packaged `other` if no resolved policy or explicit deadline is supplied. Custom runtimes own execution limits. Report unknown for opaque limits and use the resolved total for the claim budget.

Resolve batch rows before any launch. Pass values and provenance in the private child launch payload. The child uses them at dispatch. The parent watchdog uses the same total plus allowances for admission, probes and teardown. Give each operational clock one named constant in its owning module and derive lease/watchdog margins from those bounds. Keep claim fencing and bounded teardown outside user TOML. A successful kill alone leaves execution uncertain.

## Detection, receipt and settlement

- `cc`, `cx`, both `ag` transports and `ca` measure monotonic total from launch and silence since launch or last nonempty stdout/stderr read, including partial lines. Stdin and local notices leave silence unchanged. `oa` and `ga` bound the whole HTTPS exchange and use min(total, silence) per socket operation when armed, total otherwise. A shorter socket timeout is silence. Ignore late HTTP results. Drips leave the total deadline in force. The earlier deadline wins, with total winning ties.
- JSON `timeout_policy` has `class`, `total_seconds`, `silence_seconds` (null when off), `silence_mode` (`off`, `pipe_activity`, `socket_operation`, `unknown`), HTTPS `socket_timeout_seconds`, and `sources` for total and silence (layer, file/key or argument). Text shows limits and layers. Persist applied policy per delivery before invocation outside request identity. Replay stored values, with unknown for legacy/opaque limits. Batch rows use the same fields. Preview and blocked asks show planned limits. Report the earlier timeout under `blocked_by`.
- On expiry record `runtime_timeout` and a readable cause. Return `timeout_event` with `kind` (`total`, `silence`, `batch_watchdog`), `limit_seconds` and `termination_confirmed` (true/false/null). Proven pre-launch failure keeps `failed_not_started`. Possible execution keeps `STARTED` or `MAY_HAVE_STARTED`, offset held, session tainted where applicable and `uncertain`. An expired watchdog alone yields batch `UNCERTAIN`. Preserve `R-ag-invalid-model-refusal`.
- First `next` for timeout uncertainty or blockage is `peerhub --db <store> diag health --stream <old>` with `--peer` as needed. Health offers `monitor abandon` preview only for a stranded turn. For caller-wait expiry (#312), show `diag running` and identical-request replay after settlement. Preserve error, exit status and audit trail.

## Downstream stream names

For blocked or TAINTED state, suggest the smallest unused `<old>~N` from 2 in the selected store, counting closed streams. Append to the immediate predecessor (`lane~2` yields `lane~2~2`). Health, preview and receipts use the same read-only lookup and show `downstream` with `from_stream`, `suggested_stream` and reason. Health lists recorded children. Check blockage independently of abandon eligibility. Preserve blocking record/cause and health action. Render commands from argv with explicit `--db`, shell quoting and `--flag=VALUE` for leading hyphens.

The caller opts in with `ask --downstream-of <old> --stream <suggested> --fresh`, a new request ID and its own prompt. Validate the name as `<old>~N` (integer N ≥ 2) and require blocked/tainted evidence in that store. Atomically create a Stream with predecessor metadata bound to the scoped initial request identity. On collision, stop before append or launch and recalculate the candidate. Only an identical reserving request can resume creation or replay. Read `from_stream` in the child health/receipt from metadata. Preserve same-stream selectors and guards. The child starts with empty history and independent claims/offsets.

## Proposed requirement rows and pins

Use fake clocks, fake processes and an offline store. Keep existing owner pins.

| Row | Required behavior and pinning test |
| --- | --- |
| `R-ask-timeout-policy` | `test_timeout_layers_and_batch_worker_agree` pins all classes, omitted class, layering with `off`, identical parent/child/preview limits and zero writes/launches for invalid policy. |
| `R-ask-timeout-detection` | `test_timeout_clocks_and_settlement` pins stderr/partial reads, silence, ties, HTTPS socket/drip expiry, evidence, held offsets, taint and no second launch. |
| `R-ask-timeout-receipt` | `test_timeout_receipt_survives_overlay_change` pins applied values, legacy unknown, blocked cause and quoted recovery argv. `test_batch_watchdog_preserves_uncertainty` pins missing child receipt and unconfirmed kill. |
| `R-stream-downstream-name` | `test_downstream_collision_and_replay` pins equal read-only suggestions for blocked/tainted state, closed/nested IDs, one winner/no loser launch, durable predecessor and identical-request replay with old history intact. |

## Rejected alternatives and owner questions

Reject one universal silence window, caller-wait expiry as delivery evidence, and automatic fork/retry. Approve the provisional cc/cx silence values and the change to direct Python defaults. Confirm `~N` and the explicit creation flag, and confirm the owner wants to keep operational clocks outside the layered task policy.
