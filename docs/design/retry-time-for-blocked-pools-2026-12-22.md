# Retry time for blocked pools (package P2, #1283, #1278)

Status: implemented. Line references and "Today" describe the code before this change.

## Problem
When `diag --plan` can pick nothing, its `next` step does not say when to try again.

- Ceiling only: the answer is `next: none known (over ceiling 10pp 1)`. An over-ceiling pool is still `pick_ready`, so `_profile_reset` finds no blocker (`peerhub/cli/diag_plan_view.py:742-759`).
- `rest` pool: the answer is the window reset (`:775`, `:785`), which can be days late.
- Empty short window plus weekly over ceiling: the answer is the short reset. The ceiling still blocks then, for the same reason as the first case.
- Field evidence: a caller slept 6 × 600 s on a refusal that could not clear within those sleeps (#1283); another polled every 300 s (#1279).

Not covered from #1283: `retry_after` and alternatives on ask refusals, the profile-to-pool listing, the all-rest summary line.

## Facts the design stands on
- PACE = used − elapsed, taken at the reading's own time (`peerhub/extensions/quota_projection.py:88-94`, `:191`). Window length is `resets_at − window_started_at`, not the pool name. A fresh reading can be up to 300 s old.
- With no more use, PACE falls by one point per 1% of the window.
- At the window-average rate, PACE = elapsed × (used₀ / elapsed₀ − 1). A positive PACE only grows. It never gets under a ceiling of 0 or more before the reset.
- Forecast `rest` has a formula. It lasts while 100 × used / elapsed ≥ 105 (`:218-228`), so it holds up to and including elapsed = used / 1.05.
- So on a supported window (`:214-223`), forecast `rest` outlasts any ceiling above about 4.8 pp.
- #1283 case: G-7D +11.17, 72% left. From the reading's time, PACE reaches +10 in 1h58m. The pool stays `rest` for about 16h31m (PACE +1.3).
- The ceiling tests the weekly PACE for child windows (`diag_read_model.py:768-779`). A scoped parent can also cap LEFT and the action, and sibling windows gate each other (`:617-688`).
- An aged reading loses `rest` (`diag_read_model.py:474-475`), so without a ceiling `PICK` may already take that pool, marked aged (`diag_plan_view.py:67`). This package does not change that.

## Requirements
1. When nothing is pickable, give the earliest time PeerHub's own rules would pick a profile if a fresh reading at that time shows the same use.
2. Apply every rule `PICK` applies: ceiling and its expiry, `rest`, empty windows, parent caps, sibling gates, profile filters.
3. No time from an aged, unknown or missing reading.
4. The words must not read as a promise.
5. No new command, flag or output line. JSON changes are additive keys.

## Design
Do not write a second formula for the rules. Ask the existing rules about later instants.

1. `plan_report_after(report, at)` in `peerhub/extensions/diag_read_model.py` returns a copy of the stored report. It changes only fresh measured quota readings (in `items` and `conclusive_priors`) that have a start and a reset. Freshness is `pool_health(...)["stale"]`.
   - For each, `shift = at − observed_at`. It writes `window_started_at` and `resets_at` as absolute values, moved back by `shift`. PACE at `observed_at` then equals PACE at `at`. Reading age, order and `report.read_at` stay the same.
   - If the original reset is ≤ `at`, the window becomes full: `remaining_fraction` 1, start = `report.read_at`, same length.
   - A window with `remaining_fraction` 1 is not moved, only replaced after its reset: a provisional start counts as nothing elapsed (`diag_read_model.py:459-460`, `quota_projection.py:183-186`). A running unused window then gives no threshold under a negative ceiling.
   - A used window whose start is later than the reading has no PACE and is not moved: moving it back would give it one. It too is only replaced after its reset, so its reset must be an instant to try (step 2).
2. `_not_before` in `diag_plan_view.py` collects these instants:
   - the reset of every row that is not stale and knows one, with or without PACE;
   - the reset of every fresh reading of a pool in the plan (`plan_reading_windows`), also one the row does not show. Several peers can report one account pool. The row shows one reading, but another one's zero still gates the pool, and it can be the one shown after the first resets;
   - for each such reading that step 1 moves, the first whole minute strictly after `start + length × share`, where `used` = 1 − `remaining_fraction`, `start` = `window_started_at`, `length` = `resets_at` − `start`, for share = `used − 0.20`, `used / 1.05`, and `used − ceiling/100` for the ceilings that test this pool's PACE: those of the peers whose profiles route on it. So a short window under a weekly one gets none. Keep it only if it is before the reset;
   - the `--pace-until` time, added once, whatever the rows hold.
3. It tries each distinct future instant once, in time order. Each try is `plan_data` on the moved report, with the data's `read_at` set to the instant for the ceiling check, then `plan_pick_scan`. The first instant with a candidate whose `aged` is false wins, and the first such candidate is the winning profile. Stale rows are candidates too (`diag_plan_view.py:61-67`). This also skips a moved window that reads as `reset` because its reset is nearer than the reading's age. A ceiling that has expired by then is ignored by the existing check.
4. `plan_decision` takes an optional callable that builds the data for an instant, and one that gives the readings of step 2. `diag_cmd.py` passes both. It runs only when there is no candidate and some profile passes the profile filters.

Named pool: the winning profile's blockers today are what `_profile_reset` collects (`diag_plan_view.py:742-754`: each not-ready row's `binding_ref`, and the row itself if `own_blocked`), plus, when over the ceiling, the pool whose PACE the ceiling tests (`:129-131`); when a ceiling applies and no PACE is known, the pools that PACE would be read from (each reading's routing parent, else itself), not the pool with the least left. Name the first by ref of the winning instant's pools that is a blocker; if none is, the first by ref of the blockers that have not reset by the winning instant (if all have, the first blocker by ref). With no blocker, name the winning candidate's `pool`. "Not pick-ready" alone is no test: a resting weekly pool makes its healthy sibling not ready. The constants 0.20 and 1.05 come from `PLAN_REST_PACE_PT` and `THREAT_PROJECTED_PERCENT`.

Order in `_plan_next`: use; aged refresh; elapsed refresh, when the pool is applicable or there is neither a timed reset nor a `not_before`; this time; today's reset answer; `none known`.

## Decisions
| Decision | Reason | Rejected |
|---|---|---|
| The time means "PeerHub would pick", not "under the ceiling" | a ceiling-only time names a moment when `PICK` is still empty | `(pace − ceiling) × window`: 1h58m instead of 16h31m |
| Re-run the rules at candidate instants | parents, gates and expiry stay in one place | a formula per blocker |
| Zero use only | at the forecast rate there is no earlier time than the reset | a second, forecast-rate time |
| One earliest time over all profiles that can be picked | it is the only one a caller can act on | a time per profile or a POOL column |
| A child capped or gated by another window waits for it, and that window is named | the same rules decide `PICK` | the child's own PACE |
| "not before … if nothing more is used" | states a floor and its condition | "in about", `retry_after`, `under_ceiling_at` |
| JSON: `next.not_before` | `next` is already in full, summary and brief JSON | a new top-level or per-pool key |
| No refusal of `rest`, no policy change | this package reports time only | relaxing the forecast rule here |

## Output
Threshold time (from 24 h on the date is added, `MM-DD HH:MMZ`, as `_reset_text` does):

```
USABLE 0/1 profiles; next: ag G-7D not before 03:16Z (in 16h28m) if nothing more is used; then peerhub observation refresh --peers ag
```

The refresh is needed: `diag` reads stored readings, and an old reading over the ceiling stays blocked. `--peers` names the named pool's peer.

```json
"next": {"action": "wait", "pool": "quota:ag:G-7D",
         "reason": "not before 03:16Z (in 16h28m) if nothing more is used",
         "not_before": "2026-11-09T03:16:00Z"}
```

`reason` is `resets <_reset_text of the instant>` only when the instant is the named pool's own reset and every other blocker has reset by then. Otherwise it is `not before …`. JSON `not_before` is the instant (for a reset, the exact reset). `_usable_line` appends `; then peerhub observation refresh …` only to a `not before` reason.

Size: at most one time per output, only when nothing is pickable. Text 2400 and summary 2000 bytes are test budgets on one fixture (`test_diag_plan_budget.py:27`). Only the brief 6000 is enforced at run time, by dropping whole fields (`diag_cmd.py:397-413`).

### Example arithmetic
Read 2026-11-08 10:48Z; reading 240 s old (10:44Z); 7 d = 10080 min. Threshold = 10:44 + (share − elapsed) × 10080 min.

| Case | Sum | Answer |
|---|---|---|
| "A" below | (0.10 − 0.08) × 10080 = 201.6 min; 14:05:36 | 14:06Z, in 3h18m |
| A, G-5H resets 14:08 | 14:06 is skipped: 14:08 − 14:06 − 4 min < 0. At 14:08 PACE = 20 − (8 + 204/100.8) = 9.98 | 14:08Z, in 3h20m |
| A, empty G-5H resets 14:48 | at 14:48 PACE = 20 − (8 + 244/100.8) = 9.58 | 14:48Z, in 4h00m |
| `--pace-until` | 10:48 + 1 h | 11:48Z, in 1h00m |
| Reset 11:48:30 | 11:48:30 − 10:48 = 3630 s | 11:48Z, in 1h00m |
| PACE +22 | (0.03 − 0.01) × 10080 = 201.6 min; 14:05:36 | 14:06Z, in 3h18m |
| PACE +22, gated G-5H resets 14:08 | 14:06 skipped as above; 23 − (1 + 204/100.8) = 19.98 | 14:08Z, in 3h20m |
| PACE +22 without `used − 0.20` | (0.23/1.05 − 0.01) × 10080 = 2107.2 min | 11-09 21:52Z |
| PACE +22 today | (1 − 0.01) × 10080 − 4 = 9975.2 min | in 6d22h |
| #1283 forecast | (0.28/1.05 − 0.1683) × 10080 = 991.54 min; 11-09 03:15:32 | 03:16Z, in 16h28m |
| #1283 ceiling 10 | (0.18 − 0.1683) × 10080 = 117.94 min; 12:41:56 | 12:42Z, still `rest`, so not the answer |
| #1283 today | (1 − 0.1683) × 10080 − 4 = 8379.5 min | in 5d19h |

## Error cases
| Case | Result |
|---|---|
| No instant gives a fresh candidate | today's answer, no `not_before` |
| Reading without start or reset | never moved; its row's reset, if known, is still tried |
| Ceiling, and a used window whose start is later than the reading | no PACE until the reset, so the time is the reset at the latest. A reading taken after that start has a PACE and can clear days sooner |
| Negative ceiling not reached before the reset | no threshold time; after a reset PACE is 0, still above it. With an empty short window, today's `resets in` can still show a reset that does not clear the ceiling |
| A window (even a healthy one) resets within the reading's age after an instant | that instant is skipped as aged and a later one wins, at the latest that reset. `not before` can be up to 300 s late, more if such resets follow each other |
| Every profile is top tier, alias, unverified, excluded or deferred | no time |
| Some other pool is aged or unknown | the time is about the named pool; the other may be free sooner. An aged row shows the refresh hint unless the last refresh left it out; an unknown row shows none |
| Use 21-25% on a long window, before 20% elapsed | PeerHub can pick at the time and `rest` again later. The time is still the earliest |
| More use, or a provider restarts a window early | the real time is later, or sooner |

## Existing users
- With nothing pickable, `next` can change from `unknown` with `pool: null` to `wait` with a pool.
- `refresh` for an elapsed pool that no profile uses can become `wait`.
- A `rest` pool now shows an earlier time than its reset, in different words.
- With an empty short window and the weekly pool over the ceiling, `next` can show a later time and name the weekly pool.
- `next.reason` then holds the time, not the skip counts. The `PICK` line keeps the counts, and full JSON keeps a reason per profile in `decision.families`. Summary and brief JSON no longer carry them.
- When something is pickable, output is byte for byte the same.
- The monitor, `--pick` and `--by value` (scripts parse that line), `--brief` text, `--all` text and ask refusals do not change.

## Tests
New file `tests/communication/diag/test_diag_plan_retry.py`. Every reading in it is 240 s old. Each ag case also has a healthy G-5H (80% left, resets 13:00Z) unless stated. "A" means: G-7D 80% left, 8% of the window elapsed (PACE +12, forecast not yet supported), ceiling 10. "PACE +22" means: G-7D 77% left, 1% elapsed, no ceiling.

| Test | Today | After |
|---|---|---|
| A | `none known` | `wait`, G-7D, 14:06Z |
| A, G-5H resets 14:08Z | `none known` | G-7D, `not before` 14:08Z |
| A, G-5H empty, resets 14:48Z | `resets in` 4 h | G-5H, `not before` 14:48Z |
| A, G-5H empty, resets 11:48Z | `resets in` 1 h | G-7D, 14:06Z |
| PACE +22 (`rest` by PACE, not by forecast) | `resets in` 6d22h | 14:06Z |
| PACE +22, G-5H resets 14:08Z | `resets in` 6d22h | G-7D (not the gated G-5H), `not before` 14:08Z |
| Through `main`: G-5H empty, resets 11:48:30Z; G-7D 50% left, 50% elapsed; no ceiling | `resets in` 1 h, no field | text `resets in 1h00m (11:48Z)`, JSON `not_before` 11:48:30Z |
| #1283 numbers, ceiling 10 | `resets in 5d19h` | 03:16Z |
| #1283 numbers, no ceiling | `resets in 5d19h` | same time |
| `--tier top`: `cc.fable` (F-7D 90% left, C-7D as G-7D in A, healthy C-5H) and a compatibility alias on C-5H and C-7D, without which F-7D gets no parent (`quota_windows.py:111-113`) | `none known` | names C-7D, 14:06Z |
| cx X-7D as in A, ag as in #1283 | ag reset | names cx X-7D, 14:06Z |
| A with `--pace-until` one hour ahead | `none known` | 11:48Z |
| A and the #1283 case, then the same use observed at `not_before` and two minutes earlier, each read 240 s later | no field | `PICK` has a profile; earlier it has none |
| A with one elapsed pool that no profile uses | refresh of that pool | 14:06Z |
| A in `--monitor summary` and `--brief --json`, with byte limits | no field | same `next`, inside the limits |
| A, G-5H empty, resets 11:00Z, `--pace-until` 11:48Z | `resets in` 12 min | G-7D (not the reset G-5H), `not before` 11:48Z |
| Only G-7D, its window start after the reading, ceiling 10, `--pace-until` one hour ahead | `none known` | G-7D, `not before` 11:48Z |
| G-7D unused, start at the reading's time, ceiling −6 | no field | no `not_before` (passes before the code) |
| G-7D 5% used, its window start after the reading, ceiling 10; G-5H resets 13:00Z | no field | G-7D, `resets` at its reset |
| G-5H empty, its window start after the reading; G-7D 50% left, 50% elapsed | `resets in` 4h57m | G-5H, `resets` 15:45Z |
| G-7D without PACE, G-5H 50% left, ceiling 10, `--pace-until` one hour ahead | `none known` | names G-7D, 11:48Z |
| Ceilings of other peers added to an unreachable ag ceiling | — | the same instants are tried |
| Two reporters of G-5H, both empty, resets 12:00Z and 13:00Z | `resets in` 1h12m | 13:00Z |
| Two reporters of G-5H, one empty to 12:00Z, one 50% left that then rests | `resets in` 1h12m | 12:37Z |

Guards that pass today and must still pass: aged G-7D over the ceiling gives no `not_before`; so does a fresh empty G-5H (reset in 1 h) with aged G-7D 50% left and no ceiling; an unknown pool gives none; 1% left with ceiling −6 gives none; the `resets in` text at `test_diag_plan_budget.py:436`, which runs the search.

## Documents to update
- `docs/commands.md`, after the ceiling paragraph (`:218-223`): meaning of the time, `next.not_before`, refresh at that time. `not_before` is when PeerHub's `PICK` would choose; a caller's own limit may clear earlier (#1283: 1h58m against 16h31m).
- Lesson `parallel-quota`: wait until `not_before`, then refresh and reread; profiles that share a pool add no quota. Regenerate `docs/lessons.md` (`test_cli_lessons.py:452`) and update the goldens of the lesson and its aliases.
- `changelog.d/`: one entry, with the `next` change above.
- `docs/design/README.md`: index this file.

## Order of work
Start after the POOL table change of #1278 (both edit `diag_plan_view.py` and the `USABLE` line) and the lesson `updated` stamp of #1287. Then: failing tests; `plan_report_after`; `_not_before`, `_plan_next`, `_usable_line` and the call in `diag_cmd.py`; documents and goldens. `decision_options.py` and `quota_windows.py` do not change.

## Not known
- Cost of the search: one plan build per distinct instant, so up to three per reading, one more for each ceiling that tests its PACE, and one for `--pace-until`. Each build also resolves account scopes from local files (`diag_read_model.py:582`, `peer_kinds.py:132-156`). Chosen limit: the search adds at most 500 ms. Measured with 16 windows on a SQLite store in a temporary folder, a default and three per-peer ceilings (only three peers take one), and no instant succeeding: 59 tries; `diag --plan --json` took 547 ms with and 153 ms without the search, and 483 ms and 70 ms on a second run (best of 4 each), so it adds about 400 ms. Host, alert and load sampling were stubbed. More windows or more reporters of an account add tries, and no cap holds the limit.
- Known limit: with a user profile that leaves out a pool which gates its other pool, the time can be early by at most the age of the reading (under 5 minutes). The packaged profiles list such pools together. Found by reading in the second review, not reproduced.
- Current byte size of the no-pick outputs.
- Providers report whole percents on some pools. Half a percent moves a 7-day forecast threshold by about 48 minutes (0.005 / 1.05 × 10080).
- Whether every provider starts a full window at reset. `docs/monitor.md:174-178` records one restart at the use of a reset credit and one unexplained restart.
