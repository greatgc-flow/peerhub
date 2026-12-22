# Plan reads and quota history (#1299)

Status: approved for implementation. Scores: 66, then 92; the remaining points of the second review are in the text.

## Problem

`diag --plan --json` gets slower as quota history grows. Launchers call it before each dispatch. On a scratch copy of one lead
store (354,931 observations over 67 days, 11 quota pools) it took 7.2 s, 6.0 s of that in SQL. Two reads caused 5.8 s:

- **Early restarts.** `early_restart_sql` runs `SELECT DISTINCT source` over all quota rows of a pool older than 24 h
  (`quota_restarts.py:62-63`). The plan runs it in `read_early_restarts` (`diag.py:422`) and again in `capacity_rows`
  (`monitor_queries.py:67`).
- **Window sample count.** `QUOTA_PROJECTION_SAMPLE_COUNT_SQL` looks for two captures in the current reset window. It stops
  early only when it finds them. An idle 5-hour pool reports a new reset time at each capture, so it finds one, and a row
  without a reset finds none. Both then parse the JSON of the pool's whole history. The plan runs it three times per pool.

`plan_history` also reads by kind (`diag_quota.py:129-137`), but took 0.1 s here. It stays as it is.

## Measured (2026-12-22, busy host, the same copy)

| Version | `--plan --json` | SQL in it | `--plan --brief` |
| --- | --- | --- | --- |
| main | 7.2 s | 6.0 s | 2.8 s |
| with the restart change | 3.9 s | 2.2 s | 0.4 s |
| with both changes | 1.7 s | 0.4 s | not measured |

Same results on main and with the change: 132 restart reads at 12 read times, 26 of them with events; the sample count of 120
rows of every state and of 220 `MEASURED` rows spread over the history (22 with one capture, 198 with two).

| Restart SQL, 11 pools | without the new index | with it |
| --- | --- | --- |
| today | 2.6 to 3.3 s | 0.14 s |
| recursive lookup | 5.8 to 5.9 s | 0.06 s |

The new index took 1.2 s to build and 14 to 16 MiB. Inserts cost 45 to 62 us per row with and without it.

## Decisions

1. **One partial index**, added to `observation._DDL` only. The required-object check there creates it at the next
   `ObservationStore` open. `bridge_registry` keeps its own index text; it may not import from `observation`.

   ```sql
   CREATE INDEX IF NOT EXISTS idx_obs_quota_source ON observations(
     subject_ref, resource_pool_ref, source, effective_at_us DESC, capture_seq DESC) WHERE kind='quota'
   ```

2. **Look up each source once.** In `early_restart_sql` the source list becomes:

   ```sql
   FROM (WITH RECURSIVE walk(source) AS (
           SELECT min(source) FROM observations WHERE {scope}
           UNION ALL
           SELECT (SELECT min(source) FROM observations WHERE {scope} AND source > walk.source)
           FROM walk WHERE walk.source IS NOT NULL
         ) SELECT source FROM walk WHERE source IS NOT NULL) AS sources
   ```

   The walk has no time filter. A source without a capture before the cutoff has no predecessor, and the `CROSS JOIN` drops it.
   The index alone would leave a read that still grows with history.
3. **Count only where the window can be.** In `QUOTA_PROJECTION_SAMPLE_COUNT_SQL` a row without a reset answers 0 without a
   read. Otherwise the search starts at the earlier of the row's own capture time and one hour before its stored
   `window_started_at`; a capture of the same window cannot be older. A row without that field is searched as today.

   ```sql
   CASE WHEN ({reset of o}) IS NULL THEN 0 ELSE (SELECT COUNT(*) FROM (
     SELECT DISTINCT s.effective_at_us FROM observations s
     WHERE s.subject_ref=o.subject_ref AND s.kind='quota' AND s.resource_pool_ref IS o.resource_pool_ref
       AND s.state='MEASURED'
       AND s.effective_at_us >= COALESCE(CASE WHEN json_valid(o.payload_json) THEN
             CASE WHEN json_type(o.payload_json,'$.window_started_at') IN ('integer','real') THEN
               MIN(CAST((json_extract(o.payload_json,'$.window_started_at') - 3600) * 1000000 AS INTEGER), o.effective_at_us)
             END END, -9223372036854775807)
       AND ({reset of s}) = ({reset of o})
     ORDER BY s.effective_at_us DESC LIMIT 2)) END
   ```

   The measured version had the same bound without the row's own capture time.

## Not in this change

- **Sharing one restart read** between plan and monitor frame: the second read now costs under 0.1 s.
- **Retention of old observations.** #1299 keeps the question open; these two reads no longer need it.
- **The exit code contract** named in the issue gets its own change.

## Risks

| Risk | Handling |
| --- | --- |
| A store that is only read has no new index yet | Results are the same; the table above shows the cost. The next `ObservationStore` open builds it. A bridge write alone does not. |
| The first open builds the index | 1.2 s once per store, inside the existing schema step. Other writers wait on their busy timeout. The claim-refusal writer waits 0.25 s and is best effort (`ask.py:471`), so one such record can be lost or that refusal delayed. |
| SQLite ignores a partial index unless the query proves its condition | `kind='quota'` is a literal. Test 3 pins the index by name. |
| An older PeerHub opens the store | An extra index changes no table and no `user_version`. |
| A NULL source would end the walk early | The column is `NOT NULL` (`observation.py:59`); test 1 checks the schema. |
| The provider's or this host's clock is wrong by more than an hour | Captures before the bound are not counted; the row's own capture always is. The pool can show one sample where it showed two, so a `fast` warning can come one capture later. |

## Tests first

1. **Same events.** Literal expected events, read through `read_early_restarts` and through `capacity_rows`: three sources, one with
   only old and one with only recent captures, a pool without captures, and another peer and pool with other source names.
   Also run without the index. The schema has `source NOT NULL`.
2. **No growth.** Count progress-handler steps of `read_early_restarts` and of `capacity_rows(include_restarts=True)` with 2,000 and
   then 6,000 rows that are older than 24 h and older than the newest row's `window_started_at` minus one hour, for a pool whose
   newest row has a unique reset and a `window_started_at`, and for one without a reset. Each count grows by less than 10%.
3. **Plan.** `EXPLAIN QUERY PLAN` names `idx_obs_quota_source` for the source walk and the predecessor lookup, in both callers.
4. **Sample count.** 0 without a reset, 1 for a unique reset, 2 for a shared one, also when the older capture is at the window start
   and when `window_started_at` is missing. 1 for a `MEASURED` row captured more than an hour before its own start; no error
   for invalid JSON.
5. **Upgrade.** An `ObservationStore` open adds the index to a store without it, once.

Tests 2, 3 and 5 fail today. Tests 1 and 4 pass today and protect the result.

## Acceptance

The five tests pass. On the same copy the plan command takes at most half the time of main, and the plan JSON at a fixed
`read_at` is equal except for live host and load fields. `R-monitor-restart-history-work` names the new tests and says
that the source lookup, and the sample count of a row without a reset or with `window_started_at`, do not grow with history, in `docs/requirements.md` and in the December roadmap copy.
