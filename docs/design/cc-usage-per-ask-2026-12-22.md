# cc usage counts one ask (2026-12-22, scored 95)

Status: **ACTIVE**.

## Finding

The lead measured neighbouring asks of one session (newest 1,500 deliveries per kind, copy of the live store; output and cache_read; one tally per counter, a pair where it did not move is left out): cc rose 13 times and fell 89, cx 290 and 0, ag 14 and 0. So `cc.result.usage` counts one ask. cx and ag count the session (one ag fall in 2026-11, cause not checked). `PROVIDER_USAGE_CONTRACT` says session for all three. A resumed cc ask therefore shows no count when a counter fell, and too small a count when it rose.

The whole store says the same, by month (output tokens only). So no stored cc row is known to hold a session total:

| | 2026-10 | 2026-11 | 2026-12 |
|---|---|---|---|
| cc rises / falls | none stored | 6 / 18 | 20 / 95 |
| cx rises / falls | 89 / 0 | 408 / 0 | 1,675 / 0 |
| ag rises / falls | 41 / 0 | 125 / 1 | 30 / 0 |

## Decision

1. The contract says `"cc": ("delivery", "cc.result.usage")`.
2. **One rule for stored rows**, in `usage_normalization.py`. It works one way: only a stored session label is read again.

```python
def usage_scope(kind, stored):  # stored: a receipt's scope label
    if stored == "session_cumulative" and PROVIDER_USAGE_CONTRACT.get(kind, ("",))[0] == "delivery":
        return "delivery"
    return stored
```

A stored `delivery` label stays, for every kind. A change the other way takes a new source name. Until cc is flipped the rule changes nothing.

3. `read_receipt(usage, kind)`, beside it, returns a stored receipt in today's terms, or `None`:
   - Copy the receipt. Set `scope = usage_scope(kind, scope)`, and `attribution` to `delivery` for that scope, else `unattributed`.
   - Return `None` unless the stored attribution matched the stored scope by the same formula, and `validate_provider_usage(usage_candidate_from_receipt(copy), kind) == copy`. Otherwise return the copy.
   - Callers take the coverage state and the public fields from the returned receipt, never from the stored one. Nothing is written back.

The store is not rewritten. No reader names cc for this.

## Writers and readers

| Site | Change |
|---|---|
| `usage_normalization.py` contract; `adapters/telemetry.py` | Flip cc. The parser already follows the contract. |
| `validate_provider_usage` | Stays strict. A new cc candidate that says session is a mismatch. |
| `bridge_ledger.py` `_commit_native_terminal` | Second writer, hardcoded. Scope is `usage_scope(kind, "session_cumulative")` for every kind, also one outside the contract (the fake runtime); attribution follows from it. Keep today's conditions for attaching usage; only the two labels change to come from `usage_scope`. |
| `ask_budgets.py` | Read every scope through `usage_scope` (factors, `ask_tokens` current and previous, `ask_delivery_tokens`, both cohort checks). |
| `ask_tokens` cc component branch; cc `cumulative_input_components` | Delete. Dead. ag keeps its own. |
| `delivery_projections.telemetry_coverage_state`, `monitor_sessions.public_telemetry` | Both re-validate and compare. Use `read_receipt`. Without it, every old cc row turns UNKNOWN. |
| Monitor USAGE and the sessions `tok` column (`monitor_sessions`, `monitor_sections`) | A receipt is no session total here. For a per-ask peer, sum the receipts of the session's asks (newest 200), read in the session query. A running ask (the newest delivery under a live claim) is left out. A missing receipt or a longer session marks the sum partial, shown as a lower bound (`>=`). A store whose deliveries name no session keeps the latest receipt. |
| `repair_latest_telemetry_pointers` (SQL) | Stays. It accepts both scopes. |
| `billing.py`, `adapters/api.py` | Stay. API peers, source name only. |
| `ask.py` replay of Record `usage_scope` | Stays. It prints history as written. No number is computed from it. |

**Mixed rows.** Old and new cc rows both read as `delivery`, so no cc ask needs a baseline. A session has one provider, so cx and ag pairs are unchanged. An older PeerHub reading new cc rows counts tokens correctly, but its monitor rejects the usage.

## Numbers users see (cc only)

| Where | Change |
|---|---|
| Ask receipt, `ask --json` phase meter, monitor last ask, profile stats coverage and totals | Missing or too-small values become full values. Up. |
| `diag health --stream` last-turn input; `peer resume budget` advice (`resume_costly`, `review_resume_advised`) | Up. Advice fires more often. Thresholds and the turn guard stay. |
| Monitor USAGE per peer tokens, cache share and heaviest sessions (cc and the API peers) | The last ask of each session becomes the sum of its asks. Up. |
| Cache-read %, tokens per ask, `input_per_usable` (monitor, `diag --plan`) | Either direction: more asks are measured. |
| `tools/collaboration_score.py` cohorts | Coverage and sums up. Fresh cc asks enter too (they are `no_baseline` today). Per-stream totals may change from null to a number. |
| Labels in JSON: `scope` and `attribution` of **old** cc rows in `monitor --json` and session inspect; `usage_scope` and `usage_attribution` of new cc asks in `ask --json` and Record metadata | `session_cumulative`/`unattributed` become `delivery`/`delivery`. Old Records still replay the old label. A script that filters on the label sees this. |
| Money billing, quota pool deltas, `bench` cards | No change. |

**Published benchmarks: no correction.** The matrix, helium, effort-review and 2026-11-08 runs are fresh. The hard and top repeats say fresh stream, and neither page has token counts. [v0.16.0 vs v0.18.2](../benchmarks/v0.16.0-vs-v0.18.2-2026-10-17.md) resumed cc but publishes only seconds. The 2026-10-09 [context bench](../benchmarks/context-bench-2026-10-09/bench.py) called the CLI directly and already took cc tokens per turn.

**Cost.** The store has no cost field: no product code reads `total_cost_usd`. Per ask or per session: **not measured**. An [old note](../history/implementation/CONTEXT_EFFICIENCY.md) says session. Measure again before storing it.

## Noticing the next change

Extend [`tools/event_shape_probe.py`](../../tools/event_shape_probe.py), which already runs before a new CLI version is accepted. No new command.

- The prompt asks for the numbers 1 to 300 first, then the table.
- The second ask says `OK`. It uses the same db, `-w`, `--class lookup` and `--stream`, a new `--request-id`, and no `--fresh`.
- Both results need a successful status and an integer `usage.output_tokens`; the second needs `effective_mode == "resumed"`. A miss is `FAIL usage_scope: ask failed`, `not resumed` or `no output_tokens`.
- The first `output_tokens` must be at least 300, which the numbers 1 to 300 always take, else `FAIL usage_scope: first ask output too small`.
- Contract `delivery`: the second `output_tokens` must be lower. `session_cumulative`: higher.
- The check that the executable did not change covers both asks.
- A wrong direction is `FAIL usage_scope: counts the ask` or `counts the session`. Cost: one small ask per family.

If a meaning changes again, do not only flip the contract: that would re-read history. Give the new meaning a new source name and key `usage_scope` on it.

## Tests that fail today

All paths are under `tests/`.

| Test | Today |
|---|---|
| `communication/e2e/test_ask_metrics.py`: old resumed cc row, counters fall, own counts | unknown |
| same file: old resumed cc row, counters rise, own counts | difference |
| `communication/unit/test_meter_delta.py`: old then new cc row, both measured | `no_baseline` |
| `communication/adapters/test_usm_telemetry_receipt_contract.py`: one stored old cc receipt: `telemetry_coverage_state` returns MEASURED and `public_telemetry` returns `delivery`/`delivery` | session |
| `communication/adapters/test_usm_provider_usage_contract.py`: cc row says `delivery` | session |
| `communication/bridge/test_native_resume.py`: cc response metadata says `delivery` | session |
| `tools/test_event_shape_probe.py`: scope verdict, both directions | missing |

New guard, written with the function: `usage_scope("cx", "delivery")` stays `delivery`.

Guards that pass today and must still pass: a terminal commit for a kind outside the contract succeeds; the existing cx rows with a `delivery` label in `test_meter_delta.py`, `test_collaboration_score.py` and `test_wait_job_views.py`.

Existing tests to edit:

- cc cases of `test_cumulative_usage_is_unattributed_and_never_differenced`, `test_terminal_candidate_and_explicit_binding`, `test_factor_partitions_by_provider_and_scope` and `test_input_component_reset`.
- cc literals in `test_retained_sessions.py`, `test_cc_telemetry_events.py` and the `diag` tests that write a new candidate.
- `provider_branch_allowlist.json`: drop the `ask_tokens` and `_commit_native_terminal` entries.
- `test_arch_extension_graph.py`: `ask_budgets` and `bridge_ledger` may import `usage_normalization`.
- `test_api_peers_wiring.py`: the ledger takes its kinds from `PROVIDER_USAGE_CONTRACT`, not from a written list.
- cc literals in `test_native_resume_adapters.py`; the probe's identity tests, which now see two asks.

cx and ag delta tests must pass unchanged.

## Documents

- `docs/config-hierarchy.md` (profile measurements): say which kinds are per ask.
- `docs/requirements.md`: add the old-row rule and its tests beside `R-stats-token-baseline`.
- `docs/release-workflow.md` and the probe docstring: the scope check.
- `changelog.d/cc-usage-per-ask.md`: which numbers rise, and which JSON labels change.

## Order

1. Red tests.
2. `usage_scope`, `read_receipt` and their callers. No behaviour change yet.
3. Flip the contract, fix the second writer, delete dead cc code, update tests. Ship with step 2.
4. Probe and documents. Run the probe live once before merge.

## Not known

- Whether `total_cost_usd` is per ask.
