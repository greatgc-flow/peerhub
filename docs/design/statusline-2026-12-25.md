# `peerhub statusline`: the monitor's facts as a Claude Code status line (2026-12-25, rewritten 12-26, fitting order 12-27)

This note replaces the earlier designs, including every snapshot and refresher variant.

## What it does

One command, `peerhub statusline`, reads Claude Code's JSON on stdin and prints what `peerhub monitor` knows:
this terminal (model, effort, context), running asks, host load, and the quota pools. `install`, `uninstall` and
`status` manage the `statusLine` entry. No pool or peer name appears in the code.

## Decisions and the conflicts they settle

| Conflict | Decision |
|---|---|
| Speed or one source | One source. The draw reads the store and builds its rows with the monitor's own functions. No snapshot file, no background refresher, no second entry script, no cached pool data |
| Fresh pool values or a cheap draw | The draw cannot make a reading newer and probes no provider |
| Complete host fields or a bounded draw | CPU and RAM are read directly. GPU has a short limit of its own and is left out when late or absent |
| Show everything or fit the terminal | Pools wrap onto more lines before anything is cut |
| Safe settings edit or no lock that Claude Code honors | Compare immediately before an atomic replace. **The instant between that compare and the replace cannot be closed.** |

## Read path

- Store: the CLI's `select_store` with files only (`allow_process=False`), from the session's folder; `--db` wins.
  A missing store is never created.
- Rows: `render_monitor_frame(capacity, activity, human=True, sample_system=False)`, `prepare_payload`,
  `frame_facts`, `store_profiles`, `ordered_pools(pending=True)`, `pool_display_names`, `pool_bar`,
  `format_pace`, `paint_pool_cell`, `running_counts` and the monitor's context cell. The renderer uses the
  monitor's pool order, families, pace sign, colors and thresholds with compact statusline formatting.
  The pace is derived at read time.
- **Attention** applies to a fresh pool with `reserve` of `low` or `out` or `pace_band` of `rest`.
  It gets a leading `!` and can get a bar with the monitor's even-burn tick.
- **Freshness:** Dim stale values and ages in color mode and append `*` in both color modes. A stale reading
  for a verified account and current window keeps its last-known low or exhausted warning and reserve-only bar
  until reset, replacement or invalidation of the scope or window. At reset the pool shows `?`.
- **Host:** `host_readings()` (psutil, its 0.25 s CPU sample) and `probe_gpus(timeout=0.5)` each run in a thread
  beside the store read. `probe_gpus` gets a new optional `timeout` (default: today's 2.0 s, so the monitor is
  unchanged) and kills its own child when it passes. The draw waits at most 0.6 s for it; a probe still draining
  then only loses the GPU section.
- **One limit:** 2.5 s from the start of the command (after imports), 0.15 s of it kept for writing. If the rows
  are not ready by 2.35 s the draw writes the fitted `peerhub: busy` cue in the time kept. The cue fits before
  collection starts. If writing itself stalls or fails, nothing
  more is written to that pipe. Both end with `os._exit(0)`. It always exits 0 and prints no traceback.

## Width and lines

How the width is known, from the Claude Code `statusline` page (read 12-26): stdout is captured, so the script cannot
ask the terminal; "Claude Code puts the width in the `COLUMNS` environment variable and the height in `LINES`" on
each run; lines too long are cut with `…`, so use `COLUMNS - 4`; each printed line is its own row. The page states
no limit on the number of rows. The JSON on stdin carries no width.

So: budget = `COLUMNS - 4`. Without a usable `COLUMNS` (a run by hand) it is the terminal's size minus 4, else 76,
and then nothing claims to fit. The setting `padding` is not visible to the command: a user who sets it gets lines
that many columns wider than the space (follow-up).

One format: line 1 is terminal and host, then the pools on up to `--max-lines` lines (default 2, at least 1).

- A **group** is a top-level pool and the pools listed under it (a 5-hour window with its weekly pool). A line
  breaks only between groups. Lines are filled in the monitor's order.
- **Importance** on line 1 is position, from the top left: model and effort, context, running asks, CPU, RAM, GPU.
  What is kept is always a prefix of that order (owner's rule, 12-27). Pools are drawn in the monitor's order, which
  is not an order of importance: there, attention decides what is removed first.
- Try packing families with two spaces between entries, then one space. If the groups still do not fit,
  remove healthy pools from the end and then attention pools from the end, repacking after each removal.
  A removed parent leaves its surviving children together. `+N` counts omitted entries and packs like
  one more group. At the smallest widths display just `+N` if it fits. A `COLUMNS` below 5 is unusable.
- When every pool fits, try adding eight-cell warning bars, then five-cell bars, within the same number of
  rows and spacing. A surviving entry keeps its LEFT, PACE and age at every width.
- **A warning does not hide:** no attention pool is counted in `+N` while a healthy pool is still shown.
- Line 1 fits by the steps below, applied in this order and only while the line is wider than the budget. The model
  name is first limited to 24 cells and the effort to 6, whatever the width. The last column is the width of the
  widest line that the **assumed maxima** can produce: model 24, effort 6, context 100% (`ctx 100%!` with a meter of
  5 cells), token counts `1M/1M`, running asks up to 999 in total, for the session and for each of three peers, CPU
  100%, RAM up to 999.9 GiB free, one GPU at 100% with up to 999.9/999.9 GiB. The longest compact memory cells use
  `999G`. Fields are joined by two spaces.

| Step | Cells saved (at the maxima) | Widest line after it |
|---|---|---|
| full form | | 140 |
| 1 GPUs after the first off | 20 for each further GPU | 140 |
| 2 RAM label shortened to `RAM 999G` | 5 | 135 |
| 3 peers with 0 running off | 0 (up to 15 when all three are 0) | 135 |
| 4 per-peer counts off (`RUN 999 (mine 999)`) | 21 | 114 |
| 5 session count off (`RUN 999`) | 11 | 103 |
| 6 GPU off | 20 | 83 |
| 7 RAM off | 10 | 73 |
| 8 CPU off | 10 | 63 |
| 9 `RUN` off | 9 | 54 |
| 10 context meter off (`ctx 100%!`) | 6 | 48 |
| 11 token counts off | 6 | 42 |
| 12 model name limited to 16 cells, then one cell less each time, down to the first character and the mark | 8, then 1 each | 20 (21 when the first character is wide) |

Steps 1 to 5 keep every field. Model, effort and context are never removed, so at 80 columns (76 usable) the
maxima lose GPU and RAM and keep the context meter and token counts. Below the width of the shortest form (20 cells
at the maxima, 21 when the first character of the model name is wide) the line is cut at the right end with the mark `…` (`~` in ASCII); no extra line is added, because
the pool rows own the other lines. A property test draws generated values up to the maxima (and some beyond) at
every budget from 1 cell up: no line is wider than the budget and the fields present are a prefix of the order.

## Quota formatting

Start with the monitor's qualified labels. Drop a terminal `-7D` and remove the hyphen before other window
suffixes, as in `G5H`. If any shortened labels collide, use all monitor labels for that draw. Width has
no effect on label selection.

Join LEFT and PACE as in `X 83%+12`. LEFT rounds to whole percent with ties up. The exact endpoints use
`0%` and `100%`; other values rounding there use `<1%` and `>99%`. The shared PACE formatter keeps its
two-decimal default and accepts whole-point precision for the statusline. It rounds ties away from zero
and preserves the spend and rest threshold decisions. The statusline displays rounded zero as `+0`.
Warning marks and colors use the original facts. Use `?` for missing pace in either glyph mode, and
just one `?` when both facts are missing or the window has reset.

Before fitting, find the oldest fresh reading's age. Show it once before the first displayed family if a
fresh reading with a known age survives. An omitted fresh pool can still set the maximum. Each old reading
shows its own age, as in `!C 6%?* ~15m`. A stale reading without a verified window shows `C ?* ~15m`.

Invented quota rows in ASCII mode with `--max-lines 1`:

```text
 60   ~2m X 83%+12 !C 6%+17 !F 3%+20 !G 16%+65 !3P 0%+45 +1
 80   ~2m  X 83%+12  !C 6%+17  !F 3%+20  !G 16%+65  G5H 80%-1  !3P 0%+45
120   ~2m  X 83%+12  !C :|...... 6%+17  !F :|...... 3%+20  !G #.....|. 16%+65  G5H 80%-1  !3P ...|.... 0%+45
160   ~2m  X 83%+12  !C :|...... 6%+17  !F :|...... 3%+20  !G #.....|. 16%+65  G5H 80%-1  !3P ...|.... 0%+45
```

Claude Code supplies the session ID on stdin. The activity read compares that session and its process
domain with the caller evidence already selected for each running row. The count costs one caller
evidence decode and comparison per running row for a known session, with no additional SQL or process starts.

Flags: `--color auto|always|never` (`NO_COLOR` wins),
`--glyphs auto|unicode|ascii`, `--max-lines N`, and `--peerhub-entry`, which does nothing but mark the
installed command.

## Time

On the same empty migrated scratch store, with host probes stubbed, the median cold draw
went from **0.661 s to 0.379 s** across seven runs per version. The first implementation previously took about
1.1 s on a large store, including about 0.6 s in the monitor read. Real CPU and GPU sampling runs beside the read.

`jsonschema` is imported on first validator construction. A draw loads only its parser and read dependencies.
The monitor's read functions expose the required activity and capacity facts together in one
`render_monitor_frame` call. Reading fewer queries would require duplicating or changing that read.

Result of that trimming, same store and method, whole command, host probes stubbed: about 1.3 s before and 1.2 s
after, now with CPU, RAM and GPU read in the draw. One `render_monitor_frame` call serves both groups; no query was
copied. The store read is the largest part.

## Install, uninstall, status

- `install [--force] [--dry-run] [--max-lines N]` writes
  `<launcher> statusline --peerhub-entry --glyphs unicode[ --max-lines N]`. `<launcher>` is the absolute path of
  this installation's `peerhub` script, with forward slashes (none found: refuse), in one of three forms: bare when
  the path has only `A-Z a-z 0-9 _ . / : ~ -`; `'path'`; or `& 'path'`. A path with a single quote is refused.
- **Which quoted form:** the Claude Code page says the command runs "through Git Bash when Git Bash is installed,
  or through PowerShell when Git Bash is absent". Only on Windows and only for a path that needs quotes, `& 'path'`
  is written when no Git Bash is found; Git Bash is found when `CLAUDE_CODE_GIT_BASH_PATH` names an existing file,
  or `bin/bash.exe` exists in the Git folder of the `git` on `PATH`, or under `Git/` in `ProgramFiles`,
  `ProgramFiles(x86)` or `LOCALAPPDATA/Programs`. A `bash.exe` found on `PATH` itself does not count (it may be
  WSL's). Elsewhere it is `'path'`. Each branch is tested with injected values.
- **Ours** = type `command` and the **whole** command is exactly the form above, with one of the three launcher
  forms, whatever the path. A command that adds anything before or after it (an environment assignment, another
  program) is foreign: `install` needs `--force` and `uninstall` refuses. `uninstall` removes only ours.
- `status`: `installed`, `not installed`, `foreign entry` or `unreadable`; for ours the command, and whether the
  path taken from the launcher token still exists (else: run `install` again). It names a project settings file that takes precedence.
- **Write:** read; change only the `statusLine` member and check that the parsed result differs in that key only;
  backup with the file's own mode; temporary file in the same folder; compare the bytes with what was read
  immediately before the atomic replace and refuse if they changed; a new file is created without clobbering. An
  object holding only blank space keeps it: install then uninstall gives the same bytes. Invalid JSON, a non-object,
  a duplicate `statusLine` or an unreadable file: exit 2, untouched.

## What changes from the branch's first code, and what stays

Removed: the host cache, the detached refresher, `refresh-host`, `--format` and the three layouts. Changed: direct
host read, the `timeout` argument of `probe_gpus`, wrapping, the line 1 order, the recorded launcher and marker, blank-object splicing. **Monitor and `diag`
output stays byte-identical**; their goldens pass untouched.

## Tests first

An autouse fixture makes every real host probe (`psutil` sampling, running `nvidia-smi`) raise and record; a guard
test shows that a test reaching one fails.

1. Host: values appear without any cache file; a late or failing GPU probe leaves only that section out and the
   probe got the 0.5 s limit; a stalled store read and a stalled output end at the limit with exit 0.
2. Width and formatting include ASCII one-row goldens at 60, 80, 120 and 160 columns, the host goldens
   at 80 and 120, both glyph modes, name collisions, endpoint and threshold rounding, and missing facts.
   Check display cells with and without ANSI from 1 to 200 and joined families with one, two and three
   allowed quota rows. Check a warning child surviving its parent, tiny-width omission counts, and five-cell bars.
3. Line 1: the property test above; each step is applied only when the line before it is too wide; below the
   shortest form the cut ends with the mark. Pools: at every width no attention
   pool is missing while a healthy one is shown, and within each class the ones shown are the first ones.
4. Install: recorded absolute launcher, each quoting branch, `--max-lines`, ours at another path, a wrapped command
   treated as foreign, foreign, blank object
   round trip, changed-before-replace; status for a path that no longer exists.
5. Compare compact labels, LEFT, PACE and ages to the same monitor facts on a seeded store. Cover shared,
   mixed and missing ages, a dimmed stale entry with `*`, and a reset entry showing `?`.
   See `test_shared_oldest_age_at_80_columns` and `test_old_warning_and_reset_boundaries`.
   [Renderer regressions](../../tests/communication/diag/test_statusline_view.py)
6. Exercise the verified stale warning and fitted busy cue through the command.
   See `test_draw_formats_verified_stale_store_warning` and `test_draw_deadline_and_stdout_failures_exit_zero`.
   [Command regressions](../../tests/communication/diag/test_statusline_fixes.py)

## Follow-ups (not here)

Other layouts (`--format`), `install --project`, `padding` in the width, `rate_limits`, reset
times, links.

## 2026-12-30 update

Claude quota collection runs `/usage` and `--version` with `--setting-sources=` from a temporary directory
outside project discovery. `auth status` tries the same flag and retries in that directory without it if the
command explicitly rejects it. This release was verified on Windows. POSIX verification was not run.
Status-line draws and `diag --plan` read stored quota.

The status line displays the oldest fresh quota age once and leaves each stale entry with its own age. A verified
current window keeps its last-known low warning and reserve bar until reset, replacement, or invalidation. A draw
that misses its collection deadline prints the fitted `peerhub: busy` cue. Runtime account selection governs
the stored quota view. Passive recording and replay remain deferred pending a trusted session-to-account binding.

## 2027-01-02 update

The account check shares one deadline across launcher construction, command discovery and both
possible auth attempts. Process-tree termination has a separate bounded grace period.
Unconfirmed native exit prevents a successful reading from that probe, retains its scratch directory
and blocks further launches from the same launcher.
Cancellation during launch setup leaves the prior account or quota reading in place.

## Review

Design: 78 and 86 (one major each round left to fix), then 92 with no major (reviewer: another model than the
author). Code: 92 with no major; its minor points on `monitor.py` and nested duplicate keys are fixed. Left as is: the
early dispatch does not set up tolerant output streams (doing so before the time limit starts could stall the draw); a GPU probe that is slow to start can outlive a very fast draw for a moment, and `--force`
replaces a foreign entry with its extra keys (the backup keeps them).
