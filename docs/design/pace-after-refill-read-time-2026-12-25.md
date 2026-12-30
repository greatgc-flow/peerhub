# Pace after a refill inside a window (#1368)

Status: approved (review by ag.effort: 82, then 93/100 with no major; its two wording minors are applied). Goal: PACE, margin and exhaustion follow the stored readings when a pool is filled up again before its reset. Without such a refill every output stays byte-identical.

## Today

`project_exhaustion` (`extensions/quota_projection.py`), the only place with the formulas, draws one even line from (`window_started_at`, 100%) to (`resets_at`, 0%). A refill that keeps the reset time breaks it: in an invented example, a pool that went 3% -> 100% mid-window and is now at 88% shows PACE -32.8, while it burns ahead of an even line from the refill (+4).

A reading used here carries numeric `resets_at` and `window_started_at`; the query is bounded by the window's rows of one subject, pool and source.

## Decision: derive at read time, store nothing

A **refill** is a rise of more than 0.03 (compared after rounding to 9 decimals) in `remaining_fraction` between two neighbouring steps of one chain. The **baseline** (T, L0) of a current reading is the later step of its latest refill. No refill: today's line, unchanged.

For a current reading `c` (kind quota, `MEASURED`, numeric `window_started_at` S and `resets_at` R) the chain is every stored row with:

- the same subject, pool, source and account scope (a missing scope equals the empty one), `state = MEASURED`;
- `effective_at_us` in [S, `c.effective_at_us`];
- numeric `resets_at` within 60 s of R, and `remaining_fraction` in [0, 1].

A **step** is all chain rows with one `effective_at_us`; its value is the lowest remaining. Steps are ordered by `effective_at_us`. T is the step's `effective_at_us` in seconds, L0 its value.

**Order of arrival is never an input.** The result is a function of the set of stored rows: no `capture_seq`, row id, storage time or stored derivation. A late row, two writers or an older PeerHub version need no handling: the next read sees what is stored.

JSON is read only under a `json_valid` guard, so a malformed row never aborts a query. S is compared in microseconds (`S * 1000000`).

A restart that moves the window start removes the older readings through the lower bound S. A stray reading of another window is not in the chain (its reset differs).

### Where

One SQL fragment, `quota_refill_sql(alias)` in `extensions/quota_refill.py`, a correlated scalar on the pattern of `QUOTA_PROJECTION_SAMPLE_COUNT_SQL`; it uses the partial index `idx_obs_quota_source`. Each loader of current quota readings selects it beside the row and puts the result into the payload it hands on, as `pace_since`:

- monitor capacity (`monitor_queries._CAPACITY_SQL`): one more column, no new statement;
- monitor retained prior (`monitor_queries.quota_evidence_rows`, also used for rollup re-reads): two columns, one for the current row `o` (`last_measurements`) and one for the prior row `m` (`_prior_measurement`);
- `diag` report observations (used by `diag`, `diag --plan`, `quota_read_model` users): one statement per current quota reading it returns, including conclusive priors. A failed derivation is not caught apart from the loader's own error handling.

A stored payload key of that name is always dropped first; only the loader sets it.

Two places copy a payload through a list of allowed keys and must pass this one, or the old PACE returns:

- `diag_read_model._scrub_payload` for `quota` (before `_serialize_obs_item` projects: `diag --json` items and threats): `_payload_fields` keeps scalars only, so a validated `pace_since` dict is kept after it, as `reset_credit` keeps `credits`;
- `monitor_quota.py`: `measurements` copies numbers only in its loop over `MEASUREMENT_KEYS`, so `pace_since` is added after the loop (the key is not added to that set, which validates stored evidence); `last_measurements` and `_prior_measurement` take the `o` and `m` columns after dropping any stored `pace_since`.

`PoolHealth` gets an optional `pace_since`, set when the reading's PACE came from a baseline; `limit_pool_health` takes it from the same health as `pace_pt`.

`project_quota_payload` passes `payload["pace_since"]` to `project_exhaustion`. It is used only if `0 < L0 <= 1` and S <= T <= t < R (t: the reading's observation time; a T later than t by under 60 s is clamped to t). Else the default line.

### Formulas

Reading (t, L), baseline (T, L0): burn `s = L0 - L` (signed), elapsed share `e = (t - T) / (R - T)`, share of the budget used `b = s / L0`; exact decimals as `exact_pace`.

| Value | Formula | With no refill (L0 = 1, T = S) |
| --- | --- | --- |
| PACE (pp) | `100 * (s - L0 * e)` | today's |
| projected at reset (% of budget) | `100 * b / e` | today's |
| exhaustion, only for `s > 0` | `t + L * (t - T) / s` | today's |
| even left | `left + PACE` | today's |

The no-refill case runs today's arithmetic, not these expressions, so no float changes. Support gates keep their limits and apply to `b` and `e`; long or short window is still judged by S and R. `left = 0` stays `exhausted`; then `s <= 0` is `insufficient` ("no usage since the refill"). So a just-refilled pool is judged like a new window.

## What the user sees

- The numbers that were wrong change: PACE, even left, exhaustion, margin, forecast, pace band, and the `action`/`pick`/`routing_pace_pt` derived from them.
- `diag --plan` text, under a pool row whose PACE comes from a baseline: `    paced from 03-20 01:20Z refill (100% left)`. The time and percent are those of the health that gave the row's PACE (the parent's when the row is `limited by` it).
- `--json`, additive, present only after a refill: `pace_since`: `{"at": <epoch seconds>, "remaining_fraction": <0..1>}` at `diag --plan` `pools[].pace_since`, `diag quota` `pools[].items[].window.pace_since`, and in monitor capacity `measurements.pace_since` / `last_measurements.pace_since`.
- Legend (`docs/monitor-fields.md`): "PACE(pp): percentage points ahead (+) or behind (-) even burn. After a refill inside the window the even line starts at the refill (`paced from`), not at the window start."
- `--pace-until` tests crossings using the refill time and the remaining share at the refill. The replay moves the window and `pace_since.at` back by `at - read_at` and evaluates the new sample at `read_at`. It drops the refill baseline once the real reset passes.
- Unchanged: monitor layout and text, `--brief` columns and keys, stored data and schema, `tools/quota_report.py`.

## Limits and cut scope

| Case | Result |
| --- | --- |
| Rise of 3 points or less (jitter) | not a refill |
| One wrong high reading, then back | taken as a refill until the reset: PACE errs towards `rest`. Accepted, tested |
| Readings only with a relative reset, or no window start | default line |
| Gap across the refill | T = first reading after it |
| The probe source changes | pairs are per source; the new source sees the refill only if it holds readings from both sides |
| Scoped child (F-7D) and parent | each pool's own chain; the parent limit applies as today |
| Older PeerHub sharing the store | reads and writes as before; shows the old numbers itself |

Not in this change: a burn rate from recent readings, use between the last reading before and the first after a refill, `tools/quota_report.py`.

## Tests first

Invented numbers: window S=1900000000, R=1900500000, refill reading 1.0 at T=1900200000 after 0.03.

Fail today:

1. Property test: for every permutation of the insert order of one set (0.07, 0.05, a late 1.00 between, 0.44, two rows with one time, a row of another source, one of another scope, one of another reset) the derived `pace_since` of the latest reading is the same value.
2. 0.88 at 1900224000: `pace_since` `{T, 1.0}`, PACE +4.00 (today -32.8).
3. 0.64 at that time: `threat`, exhaustion 42667 s later, margin -233333 s (today `on_pace`).
4. The refill reading itself: PACE 0, `insufficient`.
5. L0 = 0.5, L = 0.52: PACE `100 * (-0.02 - 0.5 e)`, `insufficient`; L = 0.30 with enough elapsed: `threat`.
6. `diag --plan` (text line and JSON), `diag quota` and `diag --json` items and monitor capacity JSON (current reading, and retained prior after a failed probe) show the same PACE and `pace_since` from one store; the monitor's statement count is unchanged.
7. `--pace-until` at a later instant of a refilled pool uses the moved baseline.

Controls, pass before and after: rises of 0.02 and exactly 0.03; a rise across another source, scope or reset; a rise before S; a store with no refill gives output identical to today's (existing projection, plan and monitor tests unchanged; no `pace_since` key).
