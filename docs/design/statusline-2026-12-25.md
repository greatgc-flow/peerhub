# `peerhub statusline`: the monitor's facts as a Claude Code status line (2026-12-25, rewritten 12-26)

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
  `format_pool_left`, `format_pool_pace`, `paint_pool_cell`, `running_counts`, the monitor's context cell. So
  order, names, the monitor's pace sign, colors and thresholds are the monitor's. The monitor's `POOLS` rows show
  no `paced from` mark (only `diag --plan` does), so neither does this line; the pace is the one derived at read time.
- **Attention** (`!` and a bar with the even-burn tick): not stale, and `reserve` is `low` or `out` or `pace_band`
  is `rest`. Other pools are numbers only.
- **Freshness** is the monitor's rule: a stale reading shows its age, dimmed, with no bar and no `!`; past the
  window reset there is no LEFT and no pace.
- **Host:** `host_readings()` (psutil, its 0.25 s CPU sample) and `probe_gpus(timeout=0.5)` each run in a thread
  beside the store read. `probe_gpus` kills its own child at that limit; the draw waits at most 0.6 s for it. The
  monitor keeps its own GPU limit.
- **One limit:** 2.5 s from the start of the command (after imports), 0.15 s of it kept for writing. On expiry the
  draw prints `peerhub` and ends with `os._exit(0)`, which also covers a stalled pipe. It always exits 0 and prints
  no traceback.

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
- Wrapping comes first. Only when the groups do not fit the allowed lines: bars 8 to 5 cells; pace of unmarked
  pools; unmarked pools from the end; bars of marked pools; their pace; marked pools from the start. Each step
  repacks. Dropped pools are counted as `+N` at the end of the last line. A group wider than a line cannot be
  placed, so these steps apply to it too.
- Line 1 removes, in order: context meter; peers with 0 running; token counts; per-peer counts; GPUs after the
  first; GiB decimals (`RAM 128G`, `GPU0 100% 24/24G`); effort; GPU; CPU and RAM; `RUN`; context percent; then cuts
  the model name. Effort goes before the GPU because Claude Code shows it itself.

Sample with invented values, `COLUMNS=80`:

```text
Fable 5.2/high  ctx 40% 80k/200k  RUN 3 cx 1 ag 1 cc 1  CPU 10%  RAM 8.0G free
! A-7D ███░│░░░ 10%! +40.00  A-5H 70% -5.00  B-7D 50% -5.00  C-7D 90% -20.00
D-7D 60% +2.00
```

(The build replaces this with the renderer's own output.) Flags: `--color auto|always|never` (`NO_COLOR` wins),
`--glyphs auto|unicode|ascii`, `--max-lines N`.

## Time

Measured on the first code with host probes stubbed, cold processes, on a large store: **about 1.1 s** to the
rendered line, more than the half second hoped for. About 0.04 s is the interpreter, about 0.5 s imports and about
0.6 s the monitor's store read, which grows with the store; rendering is under 0.01 s. The real CPU sample (0.25 s)
and GPU probe run beside the read. The build measures the final code and replaces these numbers.

Imports: leaving out the command tree was tried and saves nothing measurable, because the monitor's read path needs
almost all of it. Making `jsonschema` load lazily in the core modules would save a few hundredths of a second for
every command; it is a follow-up, not part of this change.

## Install, uninstall, status

- `install [--force] [--dry-run] [--max-lines N]` writes
  `<launcher> statusline --peerhub-entry --glyphs unicode [--max-lines N]`. The launcher is the absolute path of this
  installation's `peerhub` script, with forward slashes; if none exists, refuse. A path of only
  `A-Z a-z 0-9 _ . / : ~ -` is bare; otherwise single-quoted, with `& ` before it on Windows without Git Bash
  (Claude Code then uses PowerShell); a path with a single quote is refused.
- **Ours** = type `command` and a command ending in the marker form above, whatever the path. `uninstall` removes
  only ours. A foreign entry is refused without `--force`.
- `status`: `installed`, `not installed`, `foreign entry` or `unreadable`; for ours the command, and whether the
  recorded path still exists (else: run `install` again). It names a project settings file that takes precedence.
- **Write:** read; change only the `statusLine` member and check that the parsed result differs in that key only;
  backup with the file's own mode; temporary file in the same folder; compare the bytes with what was read
  immediately before the atomic replace and refuse if they changed; a new file is created without clobbering. An
  object holding only blank space keeps it: install then uninstall gives the same bytes. Invalid JSON, a non-object,
  a duplicate `statusLine` or an unreadable file: exit 2, untouched.

## What changes from the branch's first code, and what stays

Removed: the host cache, the detached refresher, `refresh-host`, `--format` and the three layouts. Changed: direct
host read, wrapping, the line 1 order, the recorded launcher and marker, blank-object splicing. **Monitor and `diag`
output stays byte-identical**; their goldens pass untouched.

## Tests first

An autouse fixture makes every real host probe (`psutil` sampling, running `nvidia-smi`) raise and record; a guard
test shows that a test reaching one fails.

1. Host: values appear without any cache file; a late or failing GPU probe leaves only that section out and the
   probe got the 0.5 s limit; a stalled store read and a stalled output end at the limit with exit 0.
2. Width: known `COLUMNS` and unknown; groups never split across lines; one, two and three allowed lines; `+N` only
   after wrapping; goldens at 120 and 80; widths 1 to 200 never exceed the budget; `--ascii`.
3. Line 1 at 80 columns with very large values keeps the GPU.
4. Install: recorded absolute launcher, quoting cases, `--max-lines`, ours at another path, foreign, blank object
   round trip, changed-before-replace; status for a path that no longer exists.
5. Shared source and freshness on a seeded store: order, names, LEFT, PACE as the monitor's; stale shows age
   without bar or `!`; past the reset no pace.

## Follow-ups (not here)

Other layouts (`--format`), `install --project`, `padding` in the width, lazy `jsonschema`, `rate_limits`, reset
times, links.
