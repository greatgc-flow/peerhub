# Plan reads and quota history (#1299)

Status: draft for scoring. No code is written before the design scores 91 or more.

## Problem

`diag --plan` gets slower as quota history grows, because the early-restart projection reads each pool's whole history to
find which sources reported it. The plan runs that projection twice: in `read_early_restarts` for the observations
section and in `capacity_rows` for the monitor frame. Launchers that call the plan before each dispatch wait longer on
older stores.

## Measured (2026-12-22, scratch copies of one lead store, 354,931 observations, 11 quota pools, busy host)

Both functions at four read times (0, 1, 3 and 7 days back). Every result was identical before and after.

| Read | Before | After |
| --- | --- | --- |
| `read_early_restarts` | 1.31 to 1.62 s | 0.04 to 0.20 s |
| `capacity_rows` with restarts | 1.73 to 2.39 s | 0.58 to 0.71 s |
| `capacity_rows` without restarts | 0.47 to 0.53 s | 0.49 to 0.52 s |

| Candidate index | Size | Insert cost, 20,000 rows, two runs |
| --- | --- | --- |
| none added | 0 | 62 and 46 us per row |
| partial, `WHERE kind='quota'` | 14 to 16 MiB | 52 and 45 us per row |
| same columns with `kind`, all rows | 20 MiB | not measured |

The insert difference is inside the noise. The whole command was not measured with the change; it took 8 to 12 s before.

## Decision

1. **Add a partial index** beside the existing one:

   ```sql
   CREATE INDEX IF NOT EXISTS idx_obs_quota_source ON observations(
     subject_ref, resource_pool_ref, source, effective_at_us DESC, capture_seq DESC) WHERE kind='quota'
   ```

2. **Replace `SELECT DISTINCT source`** in `early_restart_sql` with a recursive `min(source)` lookup. It does one index
   seek per source, however long the history is. The rest of the projection, its parameters and its result format stay.
3. **Create the index where `idx_obs_session_quota` is created**: the observation schema and the bridge registry
   initialization, from one shared constant instead of today's two copies of the text.

## Not in this change

- **Sharing one restart read** between the plan and the monitor frame. After step 2 the second read costs at most about
  0.2 s, and sharing would couple two read models. Reopen if a profile shows it above 10% of the command.
- **Retention or rollup of old observations.** This read no longer depends on history length. Other readers may, so #1299
  keeps the question open.
- **The rest of `capacity_rows`**, about 0.5 s without restarts. Profile it after this change.
- **The exit code contract.** It needs no speed change and gets its own PR: exit 5 already means a missing store, and the
  JSON already carries `status`, `age_seconds`, `ttl_seconds` and `action` per pool. That PR documents and tests them.

## Risks

| Risk | Handling |
| --- | --- |
| A read-only reader opens a store that has no new index yet | Results stay correct, but each `min(source)` then scans the pool history, so it can be slower than today. The next writable open creates the index. A test covers the result; the PR records the time. |
| First open after the upgrade builds the index | 0.7 s for the larger all-rows variant on 354,931 rows, once per store. It runs inside the existing schema step, so a concurrent writer waits on the normal busy timeout. |
| SQLite ignores a partial index unless the query proves its condition | `kind='quota'` is a literal in the query, not a parameter. A query-plan test pins the index by name. |
| An older PeerHub opens the upgraded store | An extra index changes no table and no `user_version`; SQLite maintains it. |
| A NULL source | `source` must be `NOT NULL` for the `min` walk to end correctly. The first test checks the schema. |

## Tests first

1. `early_restart_sql` returns the same events as today on the existing fixtures, plus: two sources, a source with only old
   captures, a source with only recent captures, no captures, and a store without the new index.
2. A store with 300,000 generated quota rows: SQLite steps counted by a progress handler stay under a fixed bound, and
   tripling the old history raises them by less than 10%. No wall-clock assertion.
3. The query plan of both callers names `idx_obs_quota_source` for the source lookup.
4. Opening an existing store without the index for writing creates it once; opening it again changes nothing.

## Acceptance

All four tests pass, `R-monitor-restart-history-work` names the new ones, and the PR records the whole-command time before
and after on a copy of a real store, with three calls at once as well as one.
