# `peerhub statusline`: the monitor's facts as a Claude Code status line (2026-12-25, revised 12-26)

## Purpose

A user who installed PeerHub gets, with one command, a correct status line in Claude Code that looks like
`peerhub monitor` and never slows the terminal. It shows this terminal (model, effort, context) and the shared
resources (quota pools with percent left and pace, running asks per peer, host CPU, RAM, GPU and VRAM).

## Root decision: the draw reads a snapshot

Reading the store and probing the host are too slow and too variable for a line that is redrawn after every
answer: the store read grows with the store and can wait on a lock, and the monitor's modules alone cost
several times the Python start. So the two halves are separate processes.

| | Draw (`peerhub statusline`) | Refresher (detached, `statusline refresh`) |
|---|---|---|
| Does | reads stdin and one snapshot file, fits the width, prints, starts a refresher when due | selects the store, reads it with the monitor's functions, samples the host, writes the snapshot |
| May import | standard library, `monitor_layout`, the small statusline modules | anything |
| Never | SQLite, `pydantic`, `psutil`, the monitor's read model, a host probe, a wait on the refresher | print; write to a store |

`peerhub.cli` imports the command tree only when it is needed. `main()` sends a plain draw (first argument
`statusline`, then only draw flags) to the statusline module without building that tree; every other command line
takes today's path, so help, errors and exit codes do not change.

Budget: median wall time of a draw at most 0.3 s on a desktop computer, cold processes, warm file cache. Python's
own start is the floor. A test holds the cause, not the clock: after a draw the modules `sqlite3`, `pydantic`,
`psutil`, `peerhub.cli.app`, `peerhub.core.store` and `peerhub.extensions` are not loaded.

## Snapshot

`<config home>/cache/statusline/<key>.json`, key = hash of the session's folder, `PEERHUB_DB` and `--db`, because
those three choose the store. It holds the time it was written and, already formatted by the shared functions in
both glyph sets with their colours: each pool (name, bar in two widths, LEFT, PACE, age, needs-attention mark),
the running asks as a total and ordered per-peer fields, and the host fields. The draw only chooses fields, strips
colour when it is off, and fits. The session's own values are never stored.

- Due: no snapshot, or one older than `GPU_WATCH_CACHE_SECONDS` (5 s). The draw starts the refresher and does
  not wait; it shows what the file has. A snapshot older than 30 s carries `(age 2m)` at the end of line 1, one
  older than 1 h is not shown. So the first draw in a folder shows only the session fields.
- One launch: before starting a refresher the draw takes the key's gate (a non-blocking OS file lock), and only if
  the key's `claim` file is missing or older than 10 s does it rewrite the claim and start the process; then it
  releases the gate. A gate that is busy means another draw is doing it. So draws during a slow read start nothing,
  and a crashed refresher is retried after 10 s. A finished refresher removes the claim.
- One refresher at work per key: a second non-blocking OS file lock, released by the system when the process ends;
  the holder checks again that the snapshot is still due. The file is
  written to a temporary file and replaced, so a reader sees the old or the new snapshot.
- Each part (store, CPU and RAM, GPU) is computed on its own. A failed part is left out, the others are written.
  After a failed GPU probe the next one waits `GPU_WATCH_RETRY_SECONDS` (30 s).
- A broken, oversized (over 1 MiB) or wrong-shaped snapshot counts as none. Snapshots untouched for a day are
  deleted by the refresher.
- The refresher is started through `core/helper_python.py` (no `PYTHONPATH`, start-up hooks or current-folder
  code), with null handles and no console window.

## Shared with the monitor, not copied

| Fact | Source |
|---|---|
| Store choice | `select_store(..., cwd=current_dir, allow_process=False)`; a missing store is never created |
| Read | `render_monitor_frame(db, ["capacity","activity"], human=True, sample_system=False)`, profiles by the monitor's rule, then `prepare_payload(..., links=False)` |
| Pools, order, names | `frame_facts`, `ordered_pools(pending=True)`, `account_qualifiers` |
| Bar, LEFT, PACE, colour | `pool_bar`, `format_pool_left`, `format_pool_pace`, `paint_pool_cell`; no pace is computed here |
| Running asks | `running_counts`, `run_line` |
| Host | `host_readings`, `probe_gpus`, `gpu_readings` (MiB to GiB), `cpu_ram_fields`, `gpu_fields` |
| Context, widths | `context_cell`, `paint_context_cell`, `cell_width`, `fit_text` (the context functions and their meter move to a light module that the monitor imports from; the mark threshold comes from `core.monitor_groups`) |

Monitor and `diag` output stays byte-identical. **Needs attention** is the monitor's own thresholds: a reading that
is not stale and has `reserve` `low` or `out`, or `pace_band` `rest`. No pool or peer name appears in the code.

## Input

One JSON object on stdin (Claude Code `statusline` page): `model.display_name` (else `model.id`), `effort.level`,
`context_window.used_percentage`, `.total_input_tokens` (the page defines it as the tokens now in the context
window: "`total_input_tokens` is the sum of `input_tokens`, `cache_creation_input_tokens`, and
`cache_read_input_tokens`" under "tokens currently in the context window"; read 12-26. It is not a session total),
`.context_window_size`, `workspace.current_dir` (else `cwd`). Each field is optional on its own. At most
1 MiB, read with a 0.5 s limit; a terminal on stdin is not read. `rate_limits` is not used: quota has one source,
the store. The draw always exits 0 and prints no traceback; with nothing to show it prints `peerhub`.

## Output: one format

Values invented. Line 1 is this terminal and the host, line 2 the pools, in the monitor's order.

```text
Fable 5.2/high  ctx [meter] 40% 80k/200k  RUN 3 cx 1 ag 1 cc 1  CPU 10%  RAM 8.0G free  GPU0 20% 2.0/16.0G
! A-7D █████░|░ 10% +40.00  B-7D 50% -5.00  C-5H 70% +1.00
```

A pool entry is `[! ]NAME [BAR ]LEFT PACE[ ~AGE]`; a bar (with the even-burn tick) only where attention is needed.
A section with no data is absent; no pool means no line 2.

**Width.** Available = `COLUMNS` (else the terminal size, else 80) minus 4. Fields are removed whole, in this order.
Line 1: age mark last to go; context meter; peers with 0 running; token counts; per-peer counts; GPU; CPU and RAM;
`RUN`; context percent; effort; only then a model name wider than the line is cut by `fit_text`. Line 2: bars to
5 cells; pace of unmarked pools; unmarked pools from the end; bars of marked pools; pace of marked pools; marked
pools from the start. Dropped pools are counted (`+2`); a count wider than the line leaves line 2 out, and `peerhub`
itself is cut by `fit_text`. Very large values can push the GPU field out at 80 columns:
that is this order, not a fault.

**Flags.** `--color auto|always|never` (`NO_COLOR` wins; `auto` is on under a terminal or a host that feeds stdin),
`--glyphs auto|unicode|ascii` (`install` writes `unicode`, which also sets stdout to UTF-8; `ascii` is ASCII only).

## Install, uninstall, status

`peerhub statusline install [--force] [--dry-run]`, `uninstall [--dry-run]`, `status`. User level only:
`$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude/settings.json`. Entry:
`"statusLine": {"type": "command", "command": "peerhub statusline --glyphs unicode"}`.

**Write rule: read, compare, write a temporary file, compare again, replace.** `install` and `uninstall` hold one
OS file lock (in the config home) from step 1 to step 4, so two PeerHub commands never interleave. Against other
writers (Claude Code, an editor) the guarantee is **best effort**: a change made before step 3 is detected and kept.

1. Read the bytes. Build the new bytes by changing only the `statusLine` member; parse them and require the old
   object plus or minus that one key.
2. Back up (`settings.json.bak-<time>`), write the new bytes to a temporary file beside the target.
3. Read the target again. If it differs from step 1 (or appeared or disappeared), delete the temporary file,
   write nothing, say to run the command again, exit 2.
4. `os.replace` on the resolved path (a link stays a link). A file that did not exist is created without
   clobbering (a create that fails if the name exists), so a file that appears meanwhile is never overwritten.

A program that writes between step 3 and step 4 is not excluded: no lock is shared with other writers. The backup
holds the bytes of step 1.

Refused with the file untouched, exit 2: invalid JSON, a top level that is not an object, a duplicated
`statusLine`, an unreadable or unwritable file, a foreign entry (`--force` replaces it). "Ours" = type `command`
and exactly `peerhub statusline` with flags `install` writes. `uninstall` removes only ours. `status` prints
`installed`, `not installed`, `foreign entry` or `unreadable`, and names a project settings file that takes
precedence. It writes nothing.

## Tests first

Temporary folders; a fixture blocks the real spawner and every real probe, and **a test fails if `psutil`
sampling, `nvidia-smi` or the real spawner is reached**.

1. Draw imports: the module list above stays unloaded, in a real subprocess.
2. Input: full, each field missing, invalid, huge, a terminal, an open pipe; exit 0.
3. Shared source: on one seeded store the refresher and `monitor` agree on order, names, LEFT, PACE, colour and
   RUN; a reset placeholder, a stale reading, two peers with one pool name; a new pool appears without a code change.
4. Snapshot: fresh, 31 s, over 1 h, missing, broken; due rule; one lock holder; a failed part; GPU retry.
5. Several due draws start one refresher; a stale claim starts one again. Seeded parity stubs the activity
   liveness and process probes too.
6. Width 1 to 200 with invented values: within budget, no field cut, marked pools outlast unmarked, `+N` adds up;
   exact goldens at 120 and 80; `NO_COLOR`, `--color`, ASCII bytes.
7. Install: create (a file appearing at the last moment survives), add, bytes kept, idempotent, foreign,
   uninstall only ours, changed-before-replace keeps the other writer's bytes and leaves no temporary file, a held
   lock refuses, dry run writes nothing.
8. Monitor tests and goldens pass untouched.

## Follow-ups (cut)

Named `bars` and `compact` formats and `--format`; `install --project`; keeping the inner space of a settings
object that holds only space; reading `rate_limits`; reset times; links; a resident refresher.

## Review

Rounds 1 and 2 of the first design scored 54 and 74: the draw did the store read, host cache, a deadline with
worker threads and three formats in one process. This revision removes that: snapshot draw, one format.
Round 3 (cx, on the revision): 80. Taken: the launch claim, the write lock, no-clobber create and "best effort",
the parity and RUN details. Refused with evidence: "`total_input_tokens` is cumulative" (the page says the
opposite, quoted under Input).

Round 4 (cx, on this text): 82, not passed, so building stopped. **This text is not implemented**: the code beside it
is the first design's (draw reads the store, three formats). Open, to be decided before any build:

1. Settings write: is best effort against other writers accepted as the criterion (there is no shared lock and no
   conditional replace)? If so, state it as the criterion and test an edit made just before the replace.
2. The installed command relies on Claude Code's `PATH`; a PeerHub in a virtual environment that Claude Code does
   not see gives no status line. Candidate: `install` records the launcher's absolute path, quoted per platform.
3. A refresh slower than the 10 s claim can start repeated launches. Candidate: under the gate, check freshness and
   the work lock, and let a launch clear only its own claim.

Minor: take the leading `--db PATH statusline` spelling on the light path; pass `view` to `prepare_payload`; use
`pool_display_names`; show from a real payload what `total_input_tokens` holds after compaction.
