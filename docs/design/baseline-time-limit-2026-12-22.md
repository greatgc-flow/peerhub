# Read-only baseline: faster walk, named cause (#1298), 2026-12-22

## Problem
A read-only ask can fail before launch on a busy host. The error names no cause, and its advice (export the files) does not fit a time limit.
One store holds 32 `read_only_baseline_partial` failures, 27 of them `time_limit` (issue #1298). Three were on a linked worktree (about 400 tracked files, 12 MB) during a full test run at 100% CPU.
The issue comment measured two snapshots of a linked worktree (5,077 entries, about 85% CPU): 5.8 s and 3.6 s. A profiled third took 7.1 s: file reads 2.1 s, `pathlib` parent comparisons 3.3 s. Git calls were small. The profiler inflates call-heavy code, so the real share is unknown, and the failing worktree may differ. A `time_limit` failure was not reproduced.

## What the code does today
All paths are `peerhub/...`; `wc` is `extensions/workspace_changes.py`.
- One snapshot has a fixed 30 s limit (`_model_config.py:40-41`, `wc:579`). The walk checks it at each path (`wc:607-608`).
- `ignored()` calls `is_relative_to` for each ignored root on each path (`wc:519-525`). A linked worktree has five roots, a main checkout one (`wc:508-509`). `own_git_dir` paths skip it (`wc:611`).
- Python is 3.14 or 3.15 (`pyproject.toml:25`). Its `is_relative_to` compares against every parent path (stdlib knowledge; source not read here). Five roots x 5,091 paths x about 8 parents fits the measured 214,000 (arithmetic, not measured).
- `time_limit` is not retried (`wc:40`, `wc:566-568`). The baseline has its own 30 s deadline for retries (`wc:551-560`).
- The refusal is one fixed text for every cause (`extensions/ask.py:1075-1081`). Causes go only to evidence (`extensions/bridge_delivery.py:491-492`).
- A stored or compact cause is cut at 200 characters (`core/text.py:25`, `:34-37`). The fixed text is longer, so its advice can be lost.
- Two deadline hits get the wrong code. Listing a directory past the deadline raises "directory limit" (`wc:626-629`), recorded as `entry_limit` (`wc:43`). The virtualenv layout loop does the same (`wc:461-462`, `venv_entry_limit`).
- The lease margin counts one baseline (121 s) and one exit snapshot (30 s) (`_model_config.py:44-48`).

## Decisions
1. **Make `ignored()` cheap, by string prefix, inside `discover`.** Reason: it is the likely largest avoidable cost, and the change is a few lines. The rule stays the same.
   ```python
   def key(p): return str(p).lower() if os.name == "nt" else str(p)  # as pathlib compares
   exact = frozenset(key(r) for r in common_ignored)
   under = tuple(k + os.sep for k in exact)
   def ignored(path):
       text = key(path)
       if text not in exact and not text.startswith(under):
           return False
       return not path.is_relative_to(worktree_refs) and path not in head_refs and path not in ref_parents
   ```
   Use `str.lower`, not `os.path.normcase`: the two can differ for some Unicode names.
2. **Record a deadline as `time_limit`.** At `wc:461-462` and `wc:627-629`, test the deadline first and raise `TimeoutError("read-only workspace snapshot limit")`. Test the count second, with today's text. Reason: otherwise decision 3 tells a busy user to export. A HEAD check that times out (`wc:386-397`, `:563-564`) stays `head_unstable`; its advice covers load.
3. **Name the cause, its limit and one next step.** Add `baseline_refusal(causes) -> str` to `wc`; `ask.py:1076-1079` calls it. `evidence_detail` does not change. Read limits from the constants. Format seconds with `:g`.
   - Form: `Read-only baseline refused: <cause> (<limit>). <advice> See docs/permissions.md#read-only-reviews-of-a-checkout.` then ` Also: a, b.` if there are more causes.
   - Name the first cause present in the table order. Export causes come first, because a retry cannot clear them. A cut then loses only the `Also` tail.
   - No known cause: `unknown` with the `unreadable` row.

   | Cause | Limit shown | Advice |
   | --- | --- | --- |
   | `hash_budget` | 8 MiB a file, 256 MiB total | Export only the files to review. |
   | `pack_hash_budget` | 1 GiB of packs | Export only the files to review. |
   | `entry_limit` | 10000 entries | Export only the files to review. |
   | `venv_entry_limit` | 200000 virtualenv entries | Export without the virtualenv. |
   | `alias_path` | no links or junctions | Remove them or export the files. |
   | `special_file` | regular files only | Remove them or export the files. |
   | `alternates` | no alternate object stores | Export the files. |
   | `time_limit` | 30 s a snapshot | Retry when load drops; if it repeats, export. |
   | `head_unstable` | HEAD refs must read the same twice | Retry when load and Git work drop, or export. |
   | `unreadable` | every entry must be read | Retry; if it repeats, export. |
   | `baseline_deadline` | 30 s for retries | Retry when load and Git work drop, or export. |
   | `unstable_after_retries` | 4 attempts | Retry when writes stop, or export. |

   The last two rows are stop causes. `baseline_snapshot` adds one to whatever persisted (`wc:574`), so they must rank last. The listing loop also raises `entry_limit` at 210,000 names in one folder (`wc:627-629`); showing 10000 there is accepted.
4. **No load factor yet. Decide it by measurement.** Reason: a faster walk may be enough, and a factor lengthens the lease for every ask. This defers proposal 2 of the issue and its busy-host test, so the lead must agree.
   - Gate: after step 2 below, take 10 snapshots of a linked worktree of about 5,000 entries while a full test run holds the CPU near 100%.
   - Build the factor if the slowest is over 15 s (half the limit). Put the numbers in the PR. If a later report shows `time_limit`, open an issue for decision 5.
   - One run cannot prove the failure is gone. The three failures needed over 30 s, against 3.6 to 5.8 s at 85% CPU. The speed gain is not measured.
5. **If the gate fires, scale inside `snapshot()`.**
   - `limit = WORKSPACE_SNAPSHOT_SECONDS * probe_timeout_factor()` (`core/load_limits.py:67-69`: 2.0 at 80% CPU or more, else 1.0). Use it at `wc:579` and, for the retry deadline, at `wc:551`. Sample before setting each deadline. Head checks (`wc:383`) stay at 30 s.
   - Scaling in `snapshot()` also covers the exit comparison, where a timeout wastes a finished reply.
   - The two time rows state both values, as fixed text: "30 s a snapshot, 60 s on a busy host" and "30 s for retries, 60 s busy". So no limit is passed to the message.
   - Add `WORKSPACE_BUSY_SNAPSHOT_SECONDS = WORKSPACE_SNAPSHOT_SECONDS * BUSY_PROBE_TIMEOUT_FACTOR` (60).
   - `WORKSPACE_BASELINE_SECONDS = 2 * (WORKSPACE_BUSY_SNAPSHOT_SECONDS + WORKSPACE_SNAPSHOT_SECONDS) + 1` (181; snapshot plus head check, twice; 1 s covers pauses and CPU samples).
   - In `ASK_LEASE_MARGIN_SECONDS`, the exit term becomes the busy value. The margin grows by 90 s, and so does the batch margin (`_model_config.py:53`).

### Gate result (2026-12-22): fired, decision 5 is built
The lead ran the gate on the new walk: 5,982 entries, CPU 100%, other test suites running, snapshots in a row in one process: 30.0 s (partial, `time_limit`, as in #1298), 15.8, 7.7, 9.3, 7.9, 6.9, 7.1, 7.6, 7.6 s (complete).

Cause of the slow start, profiled in a fresh process on the same worktree (host load not recorded):

| Snapshot | Wall | CPU | In file digests | of which `open` | `lstat` | `scandir` open |
| --- | --- | --- | --- | --- | --- | --- |
| 1 (partial, `time_limit`) | 30.0 s | 4.8 s | 25.7 s | 2.7 s | 2.6 s | 0.3 s |
| 2 | 15.1 s | 4.9 s | 12.4 s | 1.2 s | 1.7 s | 0.1 s |
| 3 | 8.8 s | 4.7 s | 7.4 s | 1.0 s | 0.3 s | 0.0 s |

- The extra time is waiting on file reads (about 5,600 files), not computing. `snapshot()` calls no Git, and the 2 s of Git calls in `discover` are outside its limit.
- OS file cache and antivirus scanning on read are the likely reasons; the profile does not tell them apart. A copy written by the same run does not reproduce it (5.4, 5.5, 3.8 s for 2,787 entries).
- No cold-path change: the wait is in the reads the check needs. Parallel reads stay left out, and no tree unread by anyone was available to prove a gain.

### Tried and left out: reading files ahead in threads (2026-12-23)

Most of the first snapshot is waiting for cold file reads, so a pool of 8 threads read each directory's files ahead of the
walk. The entries, order and causes stayed the same. It is not built, because the gain did not hold and the cost did
(host at 100% CPU, one run per tree, each tree not snapshotted before by this test):

| Tree | Read ahead | Wall time | CPU time | Files |
|---|---|---|---|---|
| A | no | 20.7 s | 6.5 s | 6,056 |
| B | yes | 13.8 s | 10.8 s | 5,736 |
| C | no | 12.0 s | 5.1 s | 5,262 |
| D | yes | 12.9 s | 9.5 s | 5,261 |

Four runs on different trees cannot prove a small gain; they do show about 4 s more CPU time on a host whose limit is
the CPU. Reconsider it with repeated runs on a host with free CPU.

### Before and after (2026-12-23)

Same worktree of 5,694 files, files already cached, alternating runs, host at 100% CPU. CPU time is the steadier figure.

| | CPU time | Wall time |
|---|---|---|
| Before | 4.3, 5.4, 5.4 s | 15.8, 7.6, 7.0 s |
| After | 4.2, 4.2, 4.2 s | 6.2, 6.8, 6.6 s |

## Failure and race cases
- Every partial snapshot still refuses the launch (`ask.py:1075`). No cause becomes retryable, and no limit is skipped.
- Ignored paths must not change. A wrong prefix could hide a write. Test sibling names (`refs-old`), exact roots, head refs, ref parents, `refs/worktree` and, on Windows, other letter case.
- `own_git_dir` still skips `ignored()`. Alias checks still use `lstat` and `resolve` (`wc:613`, `wc:705`).
- Several roots (`-w` and `--add-dir`): causes are joined (`ask.py:1149`). The table order picks one.
- With a factor: load is sampled once per snapshot (0.25 s). Load that rises just after the sample gets 30 s and fails closed. The margin budgets one busy baseline and one busy exit snapshot.
- Not covered: a slow Git call in `discover` gives another message (`ask.py:1002`). AG probe snapshots do not raise this refusal (`ask.py:1016`).
- `before_release` takes a second baseline with its own text (`ask.py:1198-1208`), but `ask()` cannot reach it. It is set only when the store lies inside a walked root (`ask.py:1064-1074`), and `ask()` refuses that store first (`ask.py:1350`, `:1551-1552`). It stays as is.

## Tests first
In `tests/communication/unit/test_workspace_changes.py`. Both `ignored` tests use a linked worktree (five ignored roots).

| Test | Proves | Why it fails today |
| --- | --- | --- |
| `test_ignored_skips_parent_walk_outside_ignored_roots` | With `PurePath.is_relative_to` patched to raise after `discover`, `tree.ignored` returns False for ordinary paths. | It calls the method. |
| `test_ignored_matches_pathlib_rule` | For the paths listed under "Failure and race cases", `tree.ignored` returns the True or False the test states for each. | Passes today; it guards the rewrite. Write it first. |
| `test_deadline_during_listing_is_time_limit` | A fake clock passes the deadline when `os.scandir` opens a subfolder that has a child; the cause is `time_limit`. | Records `entry_limit`. |
| `test_deadline_in_venv_layout_is_time_limit` | `_venv_site_packages`, given a `pyvenv.cfg` with `home =`, a `lib/x` folder and a past deadline, raises the snapshot limit text. | Raises the layout limit. |
| `test_baseline_refusal_names_cause_limit_and_next_step` (each cause) | Cause, limit, advice and doc link are present; a single-cause text is at most 200 characters. | One fixed text. |
| `test_baseline_refusal_orders_causes` | `time_limit` with `hash_budget` advises export; `Also` names the other. | One fixed text. |
| `test_persistent_unreadable_is_named` | `_bounded_digest` always fails; the text for `baseline_snapshot()`'s causes names `unreadable`, not the stop cause. | No such function. |

Change two existing tests: `:747` also asserts `alternates` and `Also: unstable_after_retries`, which proves `ask.py` passes the causes; `:1640` expects `entry_limit` or `venv_entry_limit` by case, not the old words. Keep `:578` and `:692`. Only if the gate fires:

| Test | Proves | Why it fails today |
| --- | --- | --- |
| `test_busy_host_snapshot_gets_longer_limit` | Factor 2 and a 45 s fake walk: complete. Factor 1: `time_limit`. | Limit is fixed. |
| `test_lease_margin_covers_busy_baseline` | Extend `:658-687` with a (60, 30) case; the margin covers baseline plus a 60 s exit. | Budget is 121 + 30 s. |
| `test_busy_baseline_retries_to_60_s` | Factor 2, 20 s snapshots, samples 1, 2, 2: the third still runs and the result is complete. | Stops at 30 s with `baseline_deadline`. |
| `test_busy_baseline_never_settles_is_partial` | With factor 2, changing snapshots still refuse. | No factor to patch. |

Then patch `probe_timeout_factor` to 1.0 in an autouse fixture, so test results do not depend on host load.

## Order of work and what can run in parallel
1. Write the two `ignored` tests, then decision 1. Measure snapshot time before and after, same tree, same load, at least 3 runs each.
2. Run the gate of decision 4.
3. Decisions 2 and 3, with their tests. This can run in parallel with steps 1 and 2: it edits other lines of `wc`, so merge one branch after the other.
4. Decision 5, only if the gate fires. It needs step 3 (it edits two message rows).
5. Documents, then the full test suite and Pyright.

## Existing users
- The refusal text changes to the form above. It is always on; there is no flag. Scripts that match the old words will not match. The reason code `read_only_baseline_partial` stays.
- A deadline during listing now records `time_limit`, not `entry_limit` or `venv_entry_limit`.
- Snapshots should be faster. What is compared, and every limit, stays the same.
- Only if the gate fires: on a host at 80% CPU or more, a snapshot may take 60 s by default before refusal or withholding. All ask and batch leases get 90 s longer. On every host, each read-only snapshot and baseline first blocks 0.25 s to sample CPU (`core/load_limits.py:14`, `:57`).

## Left out
- A faster virtualenv branch, which also calls `is_relative_to` per file (`wc:670-677`): not in the profile. Measure first.
- Faster hashing, caching or parallel reads: file reads are real work, and caching could weaken the check.
- Retrying `time_limit` (repeats a full walk, needs a larger lease) and a setting or flag for the limit (no need shown).
- Narrowing the snapshot scope or full linked-worktree support (#1131, `docs/permissions.md:144`).
- Lease margin gaps: it does not count AG probe snapshots (`ask.py:1016`, `:1022`) or extra roots. This exists today; a factor doubles the uncounted time.

## Documents to update
- Guide, `docs/permissions.md:142`: list what the refusal names; `time_limit` means retry first, then export. If the gate fires, state 30 s, or 60 s when busy.
- `docs/requirements.md`: change `R-ro-baseline-export-hint` to "names the cause, its limit, a next step and the export section", with `test_baseline_refusal_names_cause_limit_and_next_step`, `test_baseline_refusal_orders_causes` and `test_persistent_unreadable_is_named`. Reword `R-ro-baseline-partial-causes` (`:248`): causes are no longer in evidence "only", they are also in the error text; add the two deadline tests. Add `R-ro-ignored-prefix` for the two `ignored` tests. If the gate fires, add `R-ro-baseline-load-limit` and update `R-ro-baseline-retry` (`:246`), the lease margin text (`:111`) and the `baseline_snapshot` docstring (`wc:540-548`).
- `changelog.d/read-only-baseline-cause.md`: "Read-only asks: the baseline refusal now names its cause, limit and next step, deadline hits are recorded as `time_limit`, and the workspace walk is faster." Claim "faster" only if step 1 shows it.
